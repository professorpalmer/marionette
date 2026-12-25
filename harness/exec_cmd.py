"""`harness exec`: run one task through the normal pilot loop with no UI.

This is the turn a GUI user gets (same tools, prompts and compaction),
driven from a shell for benchmarks and scripts. It ends when the pilot ends
its turn. Commands run without approval, as in an interactive session.

An OpenAI-compatible endpoint can be given on the command line. It is saved
as an external endpoint and becomes the pilot (``local:<id>/<model>``).
A native Gemini API root (``--gemini-base-url``) becomes the pilot
``gemini:<model>`` on generateContent / streamGenerateContent.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from typing import Iterator, Optional

from .child_env import register_secret_name
from .config import default_state_dir
from .reasoning_effort import (
    ENDPOINT_REASONING_EFFORT_ENV,
    REASONING_EFFORT_LEVELS,
    SWARM_REASONING_EFFORT_ENV,
)

POLL_SECONDS = 2.5  # the GUI's idle poll interval
WORKER_EFFORTS = ("low", "medium", "high", "xhigh")  # what PUPPETMASTER_WORKER_EFFORT accepts


def _parse(argv) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="harness exec", description=__doc__.splitlines()[0])
    ap.add_argument("task", nargs="?", help="the task text, or - to read it from stdin (or use --task-file)")
    ap.add_argument("--task-file", help="read the task text from this file")
    ap.add_argument("--stdin", action="store_true",
                    help="add stdin to the task as a <stdin> block (close the pipe: the run waits for its end)")
    ap.add_argument("--repo", default=os.getcwd(), help="workspace directory (default: cwd)")
    ap.add_argument("--pilot", default=None, help="pilot spec (default: HARNESS_DRIVER)")
    ap.add_argument("--endpoint", default=None, help="OpenAI-compatible base URL to use as the pilot")
    ap.add_argument("--gemini-base-url", default=None,
                    help="native Gemini API root (with or without /v1beta) to use as the pilot")
    ap.add_argument("--model", default=None, help="model id at --endpoint or --gemini-base-url")
    ap.add_argument("--api-key-env", default="",
                    help="environment variable that holds the key (--gemini-base-url default: GEMINI_API_KEY)")
    ap.add_argument("--context-window", type=int, default=None, help="the model's context window in tokens")
    ap.add_argument("--events", default=None, help="write every event as JSONL to this file")
    ap.add_argument("--image-input", action="store_true",
                    help="the pilot model takes image input: view_image and attachments "
                         "send pixels to it, not to a separate vision model")
    ap.add_argument("--reasoning-effort", default=None, choices=REASONING_EFFORT_LEVELS,
                    help="reasoning effort for the pilot and its workers; an --endpoint pilot "
                         "sends it as reasoning_effort on every call, a --gemini-base-url pilot "
                         "as thinkingLevel (xhigh and max: XHIGH)")
    return ap.parse_args(argv)


def _set_reasoning_effort(effort: str) -> None:
    """Apply one effort to the pilot, the endpoint wire and the workers."""
    os.environ["HARNESS_CODEX_REASONING_EFFORT"] = effort
    os.environ[ENDPOINT_REASONING_EFFORT_ENV] = effort
    os.environ[SWARM_REASONING_EFFORT_ENV] = effort
    if effort in WORKER_EFFORTS:
        os.environ["PUPPETMASTER_WORKER_EFFORT"] = effort


@contextmanager
def _own_model_list() -> Iterator[None]:
    """Keep the Models list of this run (``_pin_workers``) out of the user's file."""
    from . import model_visibility

    user_path = model_visibility._store_path
    with tempfile.TemporaryDirectory(prefix="pmh-exec-models-") as folder:
        model_visibility._store_path = lambda: os.path.join(folder, "models.json")
        try:
            yield
        finally:
            model_visibility._store_path = user_path


def _pin_workers(model: str) -> None:
    """Route every Puppetmaster worker to the endpoint model.

    Workers reach the endpoint as OpenRouter (the caller sets
    OPENROUTER_BASE_URL and OPENROUTER_API_KEY). The Models allowlist holds
    only this model, so the registry sync makes one agentic row and the
    router has no other model to pick.
    """
    from . import model_visibility

    if not os.environ.get("PUPPETMASTER_MODELS_PATH"):
        from .marionette_registry import marionette_models_path
        os.environ["PUPPETMASTER_MODELS_PATH"] = str(marionette_models_path().with_name("exec-models.json"))
    model_visibility.set_enabled(["openrouter:%s" % model])


def _endpoint_spec(url: str, model: str, key_env: str, context_window: Optional[int]) -> str:
    from . import task_container
    from .local_model_manager import get_manager

    if not model:
        raise SystemExit("--endpoint needs --model")
    _pin_workers(model)
    register_secret_name(key_env)
    snapshot = get_manager().save_external(
        url,
        api_key=os.environ.get(key_env, "") if key_env else "",
        model=model,
        context_length=context_window,
        accept_lan=True,
        accept_remote=True,
        fixed_by_host=task_container.active(),
    )
    saved = [e for e in snapshot.get("externals") or [] if e.get("selected_model") == model]
    if not saved:
        raise SystemExit("harness exec: the endpoint did not save: %s" % url)
    return "local:%s/%s" % (saved[-1]["id"], model)


def _gemini_spec(url: str, model: str, key_env: str) -> str:
    from pmharness.drivers.gemini import GEMINI_BASE_URL_ENV

    if not model:
        raise SystemExit("--gemini-base-url needs --model")
    key_env = key_env or "GEMINI_API_KEY"
    register_secret_name(key_env)
    key = os.environ.get(key_env, "").strip()
    if not key:
        raise SystemExit("harness exec: no key in %s" % key_env)
    # The gemini provider reads GEMINI_API_KEY.
    os.environ["GEMINI_API_KEY"] = key
    os.environ[GEMINI_BASE_URL_ENV] = url
    _pin_workers(model)
    return "gemini:%s" % model


def _attach_task_mcp(session) -> None:
    """Connect the task's MCP servers (mcp.json) before the first turn.

    The desktop server attaches its MCP manager to each session. A headless
    run has no server, so a task's application servers would stay invisible.
    """
    from .mcp_manager import McpManager

    mcp = McpManager()
    if not mcp.effective_config():
        return
    for name, result in mcp.start_all().items():
        if isinstance(result, str):
            print("mcp %s: %s" % (name, result), file=sys.stderr, flush=True)
    session._mcp = mcp


def _new_report():
    """The evidence collector for the end-of-run report, or None. Never raises."""
    try:
        from . import exec_report

        return exec_report.ExecReport() if exec_report.enabled() else None
    except Exception:
        return None


def _observe(collector, ev) -> None:
    if collector is None:
        return
    try:
        collector.observe(ev.kind, ev.data)
    except Exception:
        pass


def _note_turn(collector, session) -> None:
    if collector is None:
        return
    try:
        collector.note_turn(session)
    except Exception:
        pass


def _finish_report(collector, session, events_path, cfg, state) -> None:
    """Write report.json and report.md and print the verdict line. Never raises."""
    if collector is None:
        return
    try:
        from . import exec_report

        exec_report.finish(
            collector, session,
            events_path=events_path,
            state_dir=getattr(cfg, "state_dir", None),
            # A SIGTERM exit (143) does not reach the end of the loop.
            exit_code=(1 if state["failed"] else 0) if state["ended"] else None,
            stderr=sys.stderr,
        )
    except Exception:
        pass


def _task_text(args: argparse.Namespace, stdin) -> str:
    """The task: the positional text, --task-file, or stdin. Raises ValueError."""
    task = args.task
    if args.task_file:
        with open(args.task_file, encoding="utf-8") as fh:
            task = fh.read()
    # stdin is read only when asked: an inherited pipe that never closes
    # would otherwise hold a headless run forever.
    elif task == "-":
        if args.stdin:
            raise ValueError("- already reads the task from stdin")
        task = stdin.read()
    if args.stdin:
        piped = stdin.read()
        if piped.strip():
            block = "<stdin>\n%s\n</stdin>" % piped.rstrip("\n")
            head = (task or "").rstrip()
            task = "%s\n\n%s" % (head, block) if head.strip() else block
    if not (task or "").strip():
        raise ValueError("no task text")
    return task


def run_exec(argv) -> int:
    args = _parse(argv)
    try:
        task = _task_text(args, sys.stdin)
    except (OSError, ValueError) as exc:
        print("harness exec: %s" % exc, file=sys.stderr)
        return 2
    if not (args.endpoint or args.gemini_base_url):
        return _run(args, task)
    with _own_model_list():
        return _run(args, task)


def _run(args: argparse.Namespace, task: str) -> int:
    # The per-turn tool budget and the step ceiling hand control back to a
    # person who can say "continue". A headless run has no person, so they
    # only cut the work short. The caller's time limit bounds the run.
    for name in ("HARNESS_PILOT_TOOL_BUDGET", "HARNESS_MAX_PILOT_STEPS"):
        os.environ.setdefault(name, "0")
    # A 429 in the GUI ends the turn so the person can wait or switch models.
    # Here it ended the whole run (a per-minute token quota on Vertex AI), so
    # each request waits out rate limits for up to 30 minutes.
    from pmharness.drivers.retry import RATE_LIMIT_WAIT_ENV

    os.environ.setdefault(RATE_LIMIT_WAIT_ENV, "1800")
    # No person waits on a long command here, so the model can ask for a long
    # limit (a simulation of 20 minutes or more) and get the result in one call.
    from .command_policy import EXEC_MODEL_TIMEOUT_MAX, MODEL_TIMEOUT_MAX_ENV

    os.environ.setdefault(MODEL_TIMEOUT_MAX_ENV, str(EXEC_MODEL_TIMEOUT_MAX))
    if args.context_window:
        os.environ["HARNESS_MAX_CONTEXT_TOKENS"] = str(args.context_window)
    if args.reasoning_effort:
        _set_reasoning_effort(args.reasoning_effort)
    if args.image_input:
        from .vision import PILOT_IMAGE_INPUT_ENV

        os.environ[PILOT_IMAGE_INPUT_ENV] = "1"

    from . import task_container
    from .config import HarnessConfig
    from .conversation import ConversationalSession

    cfg = HarnessConfig.from_env()
    cfg.repo = os.path.abspath(args.repo)
    if task_container.active():
        import signal

        # The caller stops the run with SIGTERM before its deadline. Exit
        # through the finally block so the last edits reach the task.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        # The host reports cost from the usage ledger: one row per model call.
        # install() leaves out the boot-time rate fetch (no network here).
        from .usage_ledger.recorder import install as install_ledger
        from .usage_ledger.store import ledger_for

        install_ledger(ledger_for(cfg.state_dir or default_state_dir()))
        mirror = task_container.mirror()
        mirror.pull_all()
        cfg.repo = mirror.local_workdir
        task = "%s\n\n%s" % (mirror.summary(), task)
    if args.endpoint and args.gemini_base_url:
        print("harness exec: give --endpoint or --gemini-base-url, not both", file=sys.stderr)
        return 2
    if args.endpoint:
        cfg.driver = _endpoint_spec(args.endpoint, args.model, args.api_key_env, args.context_window)
    elif args.gemini_base_url:
        cfg.driver = _gemini_spec(args.gemini_base_url, args.model, args.api_key_env)
    elif args.pilot:
        cfg.driver = args.pilot

    session = ConversationalSession(cfg)
    if task_container.active():
        _attach_task_mcp(session)
    sink = open(args.events, "a", encoding="utf-8") if args.events else None
    state = {"failed": False, "ended": False}
    collector = _new_report()

    def consume(events) -> bool:
        """Print and log events. True when the pilot must resume."""
        resume = False
        for ev in events:
            _observe(collector, ev)
            if sink is not None:
                sink.write(json.dumps({"kind": ev.kind, "data": ev.data}, default=str) + "\n")
                sink.flush()
            if ev.kind == "message":
                text = (ev.data or {}).get("text") or ""
                if text:
                    print(text, flush=True)
            elif ev.kind == "error":
                state["failed"] = True
                print("error: %s" % ((ev.data or {}).get("error") or ev.data), file=sys.stderr, flush=True)
            elif ev.kind == "pilot_resume":
                resume = True
        _note_turn(collector, session)
        return resume

    try:
        resume = consume(session.send(task))
        # Background workers finish after the turn that started them. The GUI
        # polls drain_swarm_results and resumes the pilot on pilot_resume. Do
        # the same until no work is left.
        while True:
            if resume:
                resume = consume(session.send("", resume=True))
                continue
            if not session.has_pending_swarms():
                resume = consume(session.drain_swarm_results())
                if not resume:
                    break
                continue
            time.sleep(POLL_SECONDS)
            resume = consume(session.drain_swarm_results())
        state["ended"] = True
    finally:
        if task_container.active():
            # File-tool edits after the last command still have to reach the task.
            try:
                task_container.mirror().sync_up()
            except Exception as exc:
                state["failed"] = True
                print("error: final sync to the task container failed: %s" % exc, file=sys.stderr, flush=True)
        if sink is not None:
            sink.close()
        _finish_report(collector, session, args.events, cfg, state)
    return 1 if state["failed"] else 0
