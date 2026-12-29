"""OpenAI-compatible stub model for offline Marionette turns.

First call of a turn: streams reasoning, then one tool call (list_dir on ".").
Call after a tool result: streams reasoning, then a Markdown answer.

With a third argument `story`, a turn has three steps: a message and one tool call, a message
and two tool calls, then the answer. It gives a turn with text between its tool calls.

With a third argument `command`, a turn runs one shell command of about 8 s, then answers. It
gives a running command for the Processes card.

With a third argument `shell`, a turn runs seven commands of the kinds that real chats have. With a third argument
`background`, a turn starts a background command of 6 s and ends. The
backend then gives its result and asks the client to resume the pilot.

With a third argument `nested`, a turn starts two child sessions, each with a command of 5 s. The
workspace must be a git repository. `nested:NAME` starts them in the project NAME, which the app
opened before.

With a third argument `work`, a turn makes a plan, reads and edits README.md, writes a new file,
runs a command of about 3 s, and ends with an open plan step. It gives edit diffs, the changed
files of a turn, the plan card and the Run button.

With a third argument `tools`, a turn uses the tools that `work` does not: a file search, a batch of
commands, a picture, a wait, a memory, and calls that fail. With `fail:CODE`, the call after the first
tool gives the HTTP error CODE. With `cut`, the answer stops in the middle with no end frame. With
`secret`, the turn asks for a secret.
"""
from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "stub-1"
DELAY = float(sys.argv[2]) if len(sys.argv) > 2 else 0.03
MODE, _, PROJECT = (sys.argv[3] if len(sys.argv) > 3 else "").partition(":")
STORY = MODE in ("story", "command", "background", "work", "shell", "nested", "tools", "fail", "cut", "secret")
# The steps of a `story` turn before the answer: (message, [(tool, arguments)]).
STEPS = [
    ("I read the README first.", [("read_file", {"path": "README.md"})]),
    ("Now I list the folder and read the README again.", [("list_dir", {"path": "."}), ("read_file", {"path": "README.md"})]),
]
if MODE == "command":
    STEPS = [("I run a slow command.", [("run_command", {"command": "for i in 1 2 3 4 5 6 7 8; do echo tick $i; sleep 1; done"})])]

if MODE == "background":
    STEPS = [("I start a background command.", [("run_command", {"command": "sleep 6; echo background done, see README.md:1 and http://127.0.0.1:9/a.", "background": True})])]

if MODE == "work":
    STEPS = [
        ("I make a plan and read the file.", [("todo", {"op": "init", "items": ["Read the file", "Edit the file", "Run the checks", "Write the notes"]}), ("read_file", {"path": "README.md"})]),
        ("Now I edit it and add a module.", [("todo", {"op": "advance"}), ("edit_file", {"path": "README.md", "old_str": "# probe", "new_str": "# probe\n\nA short note.\nIt has two lines."}), ("write_file", {"path": "app/main.py", "content": "def main():\n    print(\"hello\")\n\n\nmain()\n"})]),
        ("I run the checks.", [("todo", {"op": "advance"}), ("run_command", {"command": "python3 app/main.py; sleep 3; echo checks passed"})]),
    ]


if MODE == "shell":
    sh = lambda c, note="": ("run_command", {"command": c, **({"description": note} if note else {})})
    STEPS = [
        ("I look at the project first.", [sh("date; pwd; env | grep -i path | cut -d= -f1; find . -maxdepth 3 -name '*.md' -print 2>/dev/null | head -60", "Look at the project"), sh("cd . && grep -rnIiE 'pro[- ]?be' README.md . | head -5", "Find the probe text in the README"), sh("rm -rf build && mkdir -p build && echo ok > build/out.txt")]),
        ("Then I check it with a script.", [("run_ipython", {"code": "print(sum(range(10)))"}), sh("python3 - <<'PY'\nprint('hello')\nPY"), sh("ls missing-folder")]),
        ("One slow check is left.", [sh("sleep 6; grep -n probe README.md", "Check the README one more time")]),
    ]


if MODE == "nested":
    # The tool is on demand, so the pilot finds it first.
    start = lambda name: ("nested_session", {"action": "start", "name": name, "title": f"Check the {name}", "brief": f"Look at the {name} and report.", **({"project": PROJECT} if PROJECT else {})})
    STEPS = [
        ("I find the tool first.", [("search_tools", {"query": "nested session child"})]),
        ("I start two child sessions.", [start("readme"), start("tests")]),
    ]
if MODE == "tools":
    STEPS = [
        ("I search first.", [("search_files", {"pattern": "probe"}), ("search_files", {"pattern": "nothing-has-this"}), ("list_dir", {"path": "no-such-folder"})]),
        ("Then a batch and a picture.", [("run_command_batch", {"commands": ["echo one", "echo two; exit 3", "sleep 2; echo three"]}), ("view_image", {"path": "shot.png"}), ("view_image", {"path": "gone.png"})]),
        ("I write a file with other letters.", [("write_file", {"path": "caf\u00e9/\u65e5\u672c.txt", "content": "\u3053\u3093\u306b\u3061\u306f\n\U0001f600 ok\n"}), ("edit_file", {"path": "README.md", "old_str": "not in the file", "new_str": "x"}), ("read_file", {"path": "missing.md"})]),
        ("Last I wait for a moment.", [("wait", {"seconds": 2, "reason": "The build needs a moment"}), ("web_fetch", {"url": "http://127.0.0.1:9/none"}), ("no_such_tool", {"a": 1})]),
    ]
if MODE in ("fail", "cut"):
    STEPS = STEPS[:1]
if MODE == "secret":
    STEPS = [("I need a key for this.", [("request_secret", {"label": "Demo token", "connector": "demo", "field": "token", "description": "The deploy step needs it."})])]

CHILD_STEPS = [("I check my part.", [("run_command", {"command": "ls -la; sleep 5; git status -sb"})])]


def steps_for(msgs: list) -> list:
    """A child session and a report turn of `nested` have steps of their own."""
    if MODE != "nested":
        return STEPS
    last = next((str(m.get("content")) for m in reversed(msgs) if m.get("role") == "user"), "")
    if "You are the nested session" in last:
        return CHILD_STEPS
    return [] if "nested-session-event" in last else STEPS


def step_of(msgs: list) -> int:
    """The number of tool steps after the last user message."""
    n = 0
    for m in reversed(msgs):
        if m.get("role") == "user":
            break
        if m.get("role") == "assistant" and m.get("tool_calls"):
            n += 1
    return n


def chunk(delta: dict, finish: str | None = None) -> bytes:
    body = {
        "id": "chatcmpl-stub",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return b"data: " + json.dumps(body).encode() + b"\n\n"


ANSWER = (
    "Here is what I found in the workspace.\n\n"
    "- The **Rune** client attaches to the Python backend over HTTP.\n"
    "- Events arrive as SSE frames and land in the timeline.\n\n"
    "```rust\nfn main() {\n    println!(\"hello from the stub\");\n}\n```\n\n"
    "That is the end of this stub turn."
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_a) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            data = json.dumps({"object": "list", "data": [{"id": MODEL, "object": "model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length) or b"{}")
        msgs = req.get("messages") or []
        has_tools = bool(req.get("tools"))
        after_tool = bool(msgs) and msgs[-1].get("role") == "tool"
        if not req.get("stream"):
            text = "Stub summary."
            data = json.dumps({
                "id": "chatcmpl-stub", "object": "chat.completion", "model": MODEL,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if MODE == "fail" and after_tool:
            data = json.dumps({"error": {"message": "The stub model refused this call.", "code": int(PROJECT or 400)}}).encode()
            self.send_response(int(PROJECT or 400))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        w = self.wfile
        w.write(chunk({"role": "assistant"}))
        for word in "Let me look at the workspace before I answer.".split(" "):
            w.write(chunk({"reasoning_content": word + " "}))
            w.flush()
            time.sleep(DELAY)
        step, steps = step_of(msgs), steps_for(msgs)
        if STORY and has_tools and step < len(steps):
            text, tools = steps[step]
            for word in text.split(" "):
                w.write(chunk({"content": word + " "}))
                w.flush()
                time.sleep(DELAY)
            for i, (name, args) in enumerate(tools):
                call = {"index": i, "id": f"call_stub_{step}_{i}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)}}
                w.write(chunk({"tool_calls": [call]}))
            w.write(chunk({}, "tool_calls"))
        elif not STORY and has_tools and not after_tool:
            call = {"index": 0, "id": "call_stub_1", "type": "function",
                    "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}}
            w.write(chunk({"tool_calls": [call]}))
            w.write(chunk({}, "tool_calls"))
        else:
            for i in range(0, len(ANSWER), 6):
                w.write(chunk({"content": ANSWER[i:i + 6]}))
                w.flush()
                time.sleep(DELAY)
                if MODE == "cut" and i > len(ANSWER) // 2:
                    return
            w.write(chunk({}, "stop"))
        usage = {"id": "chatcmpl-stub", "object": "chat.completion.chunk", "model": MODEL, "choices": [],
                 "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280}}
        w.write(b"data: " + json.dumps(usage).encode() + b"\n\n")
        w.write(b"data: [DONE]\n\n")
        w.flush()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8901
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
