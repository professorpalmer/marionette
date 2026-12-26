from __future__ import annotations

"""Headless harness CLI: drive a task from the terminal, no browser.

  harness "Investigate auth across this repo and conclude"
  harness --driver glm-5.2 --budget 4 "Audit for the biggest risk"
  harness --image shot.png "What secret is in this screenshot?"
  harness --json "..."        # machine-readable event stream

Exit codes: 0 terminated cleanly (answer/stop), 1 error, 2 forced stop
(budget/turn cap). Keys load from the environment or HARNESS_KEY_FILE.
"""

import argparse
import json
import os
import sys

from .config import HarnessConfig, chats_in_install_root
from .session import Session


# ANSI helpers (plain words, no emoji/pictographs per house style)
def _c(code, s):
    return f"\033[{code}m{s}\033[0m" if sys.stdout.isatty() else s


def _render(ev) -> None:
    d = ev.data or {}
    if ev.kind == "vision":
        if d.get("error"):
            print(_c("31", f"  vision error ({d.get('path','?')}): {d['error']}"))
        elif "chars" in d:
            print(_c("36", f"  vision: transcribed {d['chars']} chars via {d['model']}"))
        else:
            print(_c("36", f"  vision: transcribing {d.get('count','?')} image(s)..."))
    elif ev.kind == "intent":
        rep = f" (repaired x{d['repairs_used']})" if d.get("repairs_used") else ""
        if d["action"] == "run_swarm":
            print(_c("35", f"[turn {ev.turn}] run_swarm{rep}: ") + (d.get("goal") or ""))
        else:
            print(_c("34", f"[turn {ev.turn}] {d['action']}{rep}: ") + (d.get("rationale") or ""))
    elif ev.kind == "executing":
        print(_c("33", "  -> Puppetmaster executing: ") + (d.get("goal") or ""))
    elif ev.kind == "artifacts":
        sub = "  [demo substrate -- not real codebase analysis]" if d.get("adapter") == "demo" else ""
        print(_c("32", f"  <- {d['num']} artifacts [{', '.join(d.get('types', []))}] "
                       f"job {d['job_id']}") + _c("33", sub))
        for a in d.get("artifacts", [])[:6]:
            print(f"       [{a['type']}] {a['headline']}")
    elif ev.kind == "final":
        forced = " (forced)" if d.get("forced") else ""
        print(_c("32;1", f"FINAL [{d['action']}]{forced}: ") + (d.get("rationale") or ""))
    elif ev.kind == "error":
        print(_c("31;1", "ERROR: ") + (d.get("error") or ""))


# These read no saved key, or (gui) can still get the master key.
_NO_SAVED_KEYS = ("artifact-bundle", "pm-exec", "import-selftest", "gui")


def _say_when_keys_are_locked() -> None:
    from . import private_files

    try:
        if private_files.status()["credentials_locked"]:
            print(private_files.LOCKED_NOTICE, file=sys.stderr)
    except Exception:
        pass  # A notice must not stop the command.


def _run_gui(argv) -> int:
    ap = argparse.ArgumentParser(prog="harness gui", description="Launch the harness GUI")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--force", action="store_true", help="Bypass the single-backend reuse check")
    ap.add_argument("--lifetime-receipt", help="Publish an external-owner receipt; run foreground under your supervisor")
    args = ap.parse_args(argv)
    if args.lifetime_receipt and (args.host != "127.0.0.1" or args.force):
        ap.error("--lifetime-receipt requires loopback and cannot be combined with --force")
    from pathlib import Path
    from .backend_lifetime import exclusive_startup
    state = os.environ.get("HARNESS_STATE_DIR", "").strip()
    if args.lifetime_receipt and (not state or not Path(state).is_absolute()):
        ap.error("--lifetime-receipt requires an explicit absolute HARNESS_STATE_DIR")
    if not state:
        root = Path.home() / ".pmharness"
        durable = root / "state"
        # Match server._state_home after its stable-state anchor: a custom
        # config state_dir leaves app files in the existing durable/legacy home.
        # Do not create durable here merely to select it for the lease.
        configured_state = HarnessConfig.from_env().state_dir
        state = str(root if chats_in_install_root() else durable if durable.is_dir() or not configured_state else root)
    ownership = exclusive_startup(Path(state), Path(args.lifetime_receipt) if args.lifetime_receipt else None)
    try:
        with ownership:
            from .seal import unlock_from_stdin

            seal_state = unlock_from_stdin()
            if seal_state in ("timeout", "rejected"):
                print(f"encrypted sessions stay locked: master key {seal_state}", file=sys.stderr)
            _say_when_keys_are_locked()
            # The startup lease means no job of this state dir runs now. A job
            # store a crash left in a sealed folder goes before any job starts.
            from .sealed_workers import sweep_job_stores

            sweep_job_stores()
            from .server import serve
            serve(host=args.host, port=args.port, force=args.force, lifetime_receipt=args.lifetime_receipt)
    except RuntimeError as exc:
        ap.error(str(exc))
    except KeyboardInterrupt:
        return 0
    return 0


def _run_auto(argv) -> int:
    """Fully-Auto (unattended) mode: pursue an objective under a budget governor.

    SAFETY: governor ceilings are ALWAYS on (tokens/time/swarms/stall) + a
    killswitch file. Real analysis on an unindexed repo is refused. Designed for
    overnight runs that cannot blow the budget or run blind.
    """
    import argparse
    from .config import HarnessConfig
    from .conversation import ConversationalSession
    from .autobudget import AutoBudget
    ap = argparse.ArgumentParser(prog="harness auto",
        description="Unattended autonomous run, bounded by a safety governor.")
    ap.add_argument("objective", help="what to pursue to completion")
    ap.add_argument("--repo", default=None)
    ap.add_argument("--swarm-adapter", default=None, choices=["demo", "openai"])
    ap.add_argument("--max-tokens", type=int, default=None)
    ap.add_argument("--max-seconds", type=int, default=None)
    ap.add_argument("--max-swarms", type=int, default=None)
    ap.add_argument("--killswitch", default=None, help="touch this file to stop")
    ap.add_argument("--allow-unindexed", action="store_true",
                    help="permit unattended analysis on a repo with no CodeGraph index")
    args = ap.parse_args(argv)

    cfg = HarnessConfig.from_env()
    if args.repo: cfg.repo = args.repo
    if args.swarm_adapter: cfg.swarm_adapter = args.swarm_adapter
    budget = AutoBudget.from_env()
    if args.max_tokens is not None: budget.max_tokens = args.max_tokens
    if args.max_seconds is not None: budget.max_seconds = args.max_seconds
    if args.max_swarms is not None: budget.max_swarms = args.max_swarms
    if args.killswitch: budget.killswitch_path = args.killswitch

    s = ConversationalSession(cfg)
    print(_c("36", f"AUTO: {args.objective}"))
    print(_c("90", f"governor: <= {budget.max_tokens} tok, {budget.max_seconds}s, "
                   f"{budget.max_swarms} swarms"
                   + (f", killswitch={budget.killswitch_path}" if budget.killswitch_path else "")))
    for ev in s.run_auto(args.objective, budget, require_codegraph=not args.allow_unindexed):
        if ev.kind == "message":
            print(_c("0", "  " + ev.data.get("text", "")))
        elif ev.kind == "action_start":
            print(_c("33", f"  -> swarm: {ev.data.get('goal','')[:80]}"))
        elif ev.kind == "action_result":
            n = ev.data.get("num", 0)
            print(_c("32", f"     {n} artifacts ({ev.data.get('adapter')})"))
        elif ev.kind == "auto_status":
            from .auto_receipts import format_auto_status_receipt
            print(_c("90", "  " + format_auto_status_receipt(
                ev.data.get("cycle"), ev.data.get("snapshot"))))
        elif ev.kind == "auto_halt":
            from .auto_receipts import format_auto_halt_receipt
            print(_c("35", "  " + format_auto_halt_receipt(
                ev.data.get("reason", ""), ev.data.get("snapshot"))))
            return 0
        elif ev.kind == "error":
            print(_c("31", f"  error: {ev.data.get('error','')}"))
    return 0


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in ("--version", "-V"):
        from . import __version__
        print(f"harness {__version__}")
        return 0
    if not raw or raw[0] not in _NO_SAVED_KEYS:
        _say_when_keys_are_locked()
    # Subcommand dispatch. Default (no subcommand) = run a task.
    if raw and raw[0] == "artifact-bundle":
        from .artifact_bundle_cli import main as bundle_main
        return bundle_main(raw[1:])
    if raw and raw[0] == "pm-exec":
        from puppetmaster.cli import main as _pm_main
        return _pm_main(raw[1:])
    if raw and raw[0] == "import-selftest":
        from .import_selftest import run_import_selftest
        return run_import_selftest(raw[1:])
    if raw and raw[0] == "gui":
        return _run_gui(raw[1:])
    if raw and raw[0] == "eval":
        from .eval_cmd import run_eval
        return run_eval(raw[1:])
    if raw and raw[0] == "doctor":
        from .doctor import run_doctor
        return run_doctor(raw[1:])
    if raw and raw[0] == "exec":
        from .exec_cmd import run_exec
        return run_exec(raw[1:])
    if raw and raw[0] == "auto":
        return _run_auto(raw[1:])
    if raw and raw[0] == "schedule":
        from .schedule_cli import _run_schedule
        return _run_schedule(raw[1:])

    ap = argparse.ArgumentParser(prog="harness",
        description="PM-native harness. Run a task, or `harness gui` for the UI.")
    ap.add_argument("prompt", help="the task to drive")
    ap.add_argument("--driver", default=None, help="driver name (default from config/env)")
    ap.add_argument("--reach", default=None, choices=["openrouter", "native"])
    ap.add_argument("--budget", type=int, default=None, help="orchestration budget")
    ap.add_argument("--image", action="append", default=[], dest="images",
                    help="attach an image (repeatable); transcribed via the vision sidecar")
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--repo", default=None,
                    help="target repo for REAL read-only analysis (sets HARNESS_REPO)")
    ap.add_argument("--swarm-adapter", default=None, choices=["demo", "openai"],
                    help="demo (free/safe substrate) | openai (real read-only code analysis)")
    ap.add_argument("--json", action="store_true", help="emit raw JSON events")
    depth = ap.add_mutually_exclusive_group()
    depth.add_argument(
        "--micro",
        action="store_const",
        const="micro",
        dest="task_profile",
        help="force MICRO task depth (skip wiki/codegraph/swarm-gate orchestration)",
    )
    depth.add_argument(
        "--standard",
        action="store_const",
        const="standard",
        dest="task_profile",
        help="force STANDARD task depth",
    )
    depth.add_argument(
        "--deep",
        action="store_const",
        const="deep",
        dest="task_profile",
        help="force DEEP task depth",
    )
    ap.set_defaults(task_profile=None)
    args = ap.parse_args(raw)

    cfg = HarnessConfig.from_env()
    if args.driver: cfg.driver = args.driver
    if args.reach: cfg.reach = args.reach
    if args.budget is not None: cfg.budget = args.budget
    if args.state_dir: cfg.state_dir = args.state_dir
    if args.repo: cfg.repo = args.repo
    if args.swarm_adapter: cfg.swarm_adapter = args.swarm_adapter
    if args.task_profile:
        cfg.task_profile = args.task_profile

    try:
        session = Session(cfg)
    except Exception as e:
        print(_c("31;1", f"failed to build session: {e}"), file=sys.stderr)
        return 1

    pre = session.preflight()
    if pre:
        print(_c("31;1", pre), file=sys.stderr)
        return 1

    if not args.json:
        print(_c("90", f"driver={cfg.driver} reach={cfg.reach} budget={cfg.budget}"))
        print(_c("90", f"task: {args.prompt}\n"))

    exit_code = 0
    final_action = None
    for ev in session.run(args.prompt, images=args.images or None):
        if args.json:
            print(json.dumps({"kind": ev.kind, "turn": ev.turn, "data": ev.data}))
        else:
            _render(ev)
        if ev.kind == "final":
            final_action = ev.data.get("action")
            if ev.data.get("forced"):
                exit_code = 1 if final_action == "error" else 2
        elif ev.kind == "error":
            exit_code = 1

    if exit_code == 0 and final_action is None:
        exit_code = 2
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
