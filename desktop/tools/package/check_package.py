"""Checks an installed Linux or Windows package on a CI machine (stdlib only).

    check_package.py --exe APP --backend MARIONETTE_CHECKOUT --out DIR \
        [--feed DIR] [--version-file FILE] [--steps speech,cards,turn,window,update]

`--exe` is the AppImage, or marionette.exe in the install folder. The script starts the shipping
backend with a stub model, then runs these steps:

  speech  the dictation helper of the package loads the model and reads two seconds of noise.
  cards   a snapshot with the Terminal and the Browser card. The page that the browser engine of
          the package draws must be in the picture.
  turn    a typed prompt with a streamed answer.
  window  a real window: it opens, it draws, and a close ends the process. Linux runs
          tools/package/linux_window.sh (it needs DISPLAY).
  update  the app reads the feed in `--feed` (served on the loopback address), and "Restart now"
          installs the newer package and starts it.

Each step writes its picture and its log to `--out`. The exit status is 0 only when each step passes.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import json
import os
import platform
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import zlib
from pathlib import Path

WINDOWS = os.name == "nt"
HERE = Path(__file__).resolve().parent
TOKEN = "packagecheck0123456789abcdef0123"
BACKEND_PORT, STUB_PORT, SITE_PORT, FEED_PORT = 8899, 8901, 8903, 8905
# The test page (tools/package/site/index.html): the app UI has neither color.
PAGE_COLORS = {"header": (0x2F, 0x5D, 0x50), "body": (0xF6, 0xF4, 0xEF)}


OPEN_FOLDER = r"""
Add-Type -TypeDefinition @'
using System; using System.Text; using System.Runtime.InteropServices;
public static class W {
  public delegate bool Each(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(Each e, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
  [DllImport("user32.dll")] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr h, ref P p);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int x, int y, uint d, IntPtr e);
  public struct P { public int X, Y; }
  public static bool Dialog(uint pid) {
    bool found = false;
    EnumWindows((h, l) => { uint p; GetWindowThreadProcessId(h, out p); var s = new StringBuilder(64); GetClassName(h, s, 64);
      if (p == pid && IsWindowVisible(h) && s.ToString() == "#32770") found = true; return true; }, IntPtr.Zero);
    return found;
  }
}
'@
Add-Type -AssemblyName System.Windows.Forms
$h = (Get-Process -Id PID).MainWindowHandle
$null = [W]::SetForegroundWindow($h); Start-Sleep 1
[System.Windows.Forms.SendKeys]::SendWait('{ESC}'); Start-Sleep 2
$p = New-Object W+P; $p.X = 75; $p.Y = 84; $null = [W]::ClientToScreen($h, [ref]$p)
$null = [W]::SetCursorPos($p.X, $p.Y); Start-Sleep -Milliseconds 300
[W]::mouse_event(2, 0, 0, 0, [IntPtr]::Zero); [W]::mouse_event(4, 0, 0, 0, [IntPtr]::Zero)
$found = $false
for ($i = 0; $i -lt 20 -and -not $found; $i++) { Start-Sleep -Milliseconds 500; $found = [W]::Dialog(PID) }
"dialog=$found at $($p.X),$($p.Y)"
[System.Windows.Forms.SendKeys]::SendWait('{ESC}'); Start-Sleep 2
"""


class Failed(Exception):
    pass


def pixels(png: Path):
    """Width, height and RGB rows of an 8-bit RGB or RGBA PNG with no interlace."""
    data, pos, idat, head = png.read_bytes(), 8, b"", None
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, color, _, _, lace = head
    if depth != 8 or color not in (2, 6) or lace:
        raise Failed(f"{png}: PNG kind {head} is not read here")
    ch = 3 if color == 2 else 4
    raw, stride, prev, rows = zlib.decompress(idat), w * ch, bytearray(w * ch), []
    for y in range(h):
        f, row = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(ch, stride):
                row[i] = (row[i] + row[i - ch]) & 255
        elif f == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                row[i] = (row[i] + ((row[i - ch] if i >= ch else 0) + prev[i]) // 2) & 255
        elif f == 4:
            for i in range(stride):
                a, b, c = (row[i - ch] if i >= ch else 0), prev[i], (prev[i - ch] if i >= ch else 0)
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(row)
        prev = row
    return w, h, ch, rows


def page_drawn(png: Path) -> None:
    _, _, ch, rows = pixels(png)
    found = dict.fromkeys(PAGE_COLORS, 0)
    for row in rows:
        for i in range(0, len(row), ch):
            for name, c in PAGE_COLORS.items():
                if all(abs(row[i + k] - c[k]) <= 14 for k in range(3)):
                    found[name] += 1
    print(f"page pixels: {found}")
    if min(found.values()) < 5000:
        raise Failed("the Browser card did not draw the test page")


def serve(folder: Path, port: int) -> None:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            print("feed/site:", self.path, flush=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()


class Check:
    def __init__(self, a):
        self.a, self.out = a, Path(a.out).resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        self.home = self.out / "home"
        self.work = self.home / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / "README.md").write_text("# package check\n")
        self.session = ""
        self.children = []

    def api(self, path, body=None, timeout=60):
        req = urllib.request.Request(f"http://127.0.0.1:{BACKEND_PORT}{path}", headers={"X-Harness-Token": TOKEN, "Content-Type": "application/json"},
                                     data=None if body is None else json.dumps(body).encode())
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def backend(self):
        self.children.append(subprocess.Popen([sys.executable, str(HERE / "stub_model.py"), str(STUB_PORT), "0.02"], stdout=open(self.out / "stub.log", "wb"), stderr=subprocess.STDOUT))
        co = Path(self.a.backend).resolve()
        py = co / (".venv/Scripts/python.exe" if WINDOWS else ".venv/bin/python")
        env = dict(os.environ) if WINDOWS else {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "SHELL": "/bin/bash"}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONUNBUFFERED="1", HARNESS_TOKEN=TOKEN,
                   HARNESS_STATE_DIR=str(self.home / ".pmharness" / "state"), HARNESS_REPO=str(self.work))
        self.children.append(subprocess.Popen([str(py), "-m", "harness.cli", "gui", "--port", str(BACKEND_PORT)], cwd=co, env=env, stdout=open(self.out / "backend.log", "wb"), stderr=subprocess.STDOUT))
        for _ in range(120):
            try:
                self.api("/api/sessions", timeout=5)
                break
            except OSError:
                time.sleep(1)
        else:
            raise Failed("the backend did not start")
        # The Python server looks its name up before it listens, which can take seconds on a Mac.
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", STUB_PORT), timeout=5).close()
                break
            except OSError:
                time.sleep(1)
        else:
            raise Failed("the stand-in model did not start")
        self.api("/api/local-models", {"type": "save_external", "url": f"http://127.0.0.1:{STUB_PORT}/v1", "model": "stub-1"})
        self.session = json.loads(self.api("/api/sessions/create", {}))["id"]
        self.api(f"/api/pilot?model=local:openai-compatible-127-0-0-1-{STUB_PORT}/stub-1&session_id={self.session}")
        print(f"backend ready, session {self.session}")

    def env(self, **more):
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENCODE_BROWSER")}
        env.update(MARIONETTE_URL=f"http://127.0.0.1:{BACKEND_PORT}", MARIONETTE_TOKEN=TOKEN,
                   MARIONETTE_RUNE_STORAGE=str(self.out / "storage.json"), RUST_BACKTRACE="1", **more)
        return env

    def snap(self, name, at, limit, script=None, storage=None, **more):
        """One headless run of the package. Returns its log."""
        png, log = self.out / f"{name}.png", self.out / f"{name}.log"
        cmd = [self.a.exe, "--session", self.session, "--snap", str(png), "--size", "1280x820", "--scale", "1", "--at", str(at), "--realtime", "--async"]
        if script:
            f = self.out / f"{name}.script.json"
            f.write_text(json.dumps([*script, {"t": at, "type": "mark", "name": "end"}]))
            cmd += ["--script", str(f)]
        if storage:
            cmd += ["--storage", json.dumps(storage)]
        with open(log, "wb") as f:
            try:
                code = subprocess.run(cmd, env=self.env(**more), stdout=f, stderr=subprocess.STDOUT, timeout=limit).returncode
            except subprocess.TimeoutExpired:
                raise Failed(f"{name}: no end in {limit} s\n{log.read_text(errors='replace')[-3000:]}")
        text = log.read_text(errors="replace")
        print(f"--- {name}: exit {code}\n{text[-1500:]}")
        return code, png, text

    def step_speech(self):
        exe = Path(self.a.exe).resolve()
        if exe.suffix == ".AppImage":
            subprocess.run([exe, "--appimage-extract", "usr/bin/speech-local"], cwd=self.out, check=True, stdout=subprocess.DEVNULL)
            exe = self.out / "squashfs-root/usr/bin/marionette"
        exe = exe.with_name("speech-local.exe" if WINDOWS else "speech-local")
        # The address of the model that the app downloads. Two seconds of noise go through the whole engine.
        url = re.search(r'const URL: &str = "(.+)"', (HERE.parents[1] / "apps/desktop/src/speech_model.rs").read_text()).group(1)
        model = self.out / "home" / "speech.gguf"
        got = subprocess.run(["curl", "-fsSL", "--retry", "3", "--max-time", "300", "-o", model, url]).returncode == 0
        if not got:
            print("::warning::speech: no model, so only the start of the helper is checked", flush=True)
        noise = random.Random(1).randbytes(64000)
        r = subprocess.run([exe, "--model", model], input=noise if got else b"", capture_output=True, timeout=120)
        want = (0, b'"type":"done"') if got else (1, b'"speech_failed"')
        print(r.stdout.decode(errors="replace")[-600:], flush=True)
        if r.returncode != want[0] or want[1] not in r.stdout:
            raise Failed(f"speech: exit {r.returncode}: {r.stdout[-300:]} {r.stderr[-600:]}")

    def step_cards(self):
        serve(HERE / "site", SITE_PORT)
        # The graphics card of GitHub's Intel Mac ends the engine two times before the app starts it without one.
        at = 60 if platform.machine() == "x86_64" and sys.platform == "darwin" else 20
        code, png, log = self.snap("cards", at, 240, storage={
            "pmharness.rightOpen": "1", "pmharness.board.openCards": '["terminal","browser"]',
            "pmharness.board.columns.v1": '[["terminal"],["browser"]]', "parity.openUrl": f"http://127.0.0.1:{SITE_PORT}/"})
        if code or not png.is_file():
            raise Failed(f"cards: exit {code}")
        page_drawn(png)

    def step_turn(self):
        code, png, _ = self.snap("turn", 22, 180, script=[
            {"t": 3, "type": "key", "name": "l", "cmd": True}, {"t": 4, "type": "type", "text": "Say hello"}, {"t": 7, "type": "key", "name": "Enter"}])
        if code or not png.is_file():
            raise Failed(f"turn: exit {code}")
        rows = json.loads(self.api(f"/api/sessions/transcript?session={self.session}"))["display"]
        if not any(r.get("role") == "user" and "Say hello" in str(r.get("text")) for r in rows) or not any(r.get("role") == "assistant" for r in rows):
            raise Failed(f"turn: the backend has no turn: {json.dumps(rows)[:600]}")

    def step_window(self):
        if not WINDOWS:
            out = self.out / "window"
            env = self.env(SESSION=self.session)
            if subprocess.run(["bash", str(HERE / "linux_window.sh"), str(out), self.a.exe], env=env, timeout=400).returncode:
                raise Failed("window: linux_window.sh failed")
            return
        log = open(self.out / "window.log", "wb")
        app = subprocess.Popen([self.a.exe, "--session", self.session], env=self.env(), stdout=log, stderr=subprocess.STDOUT)
        try:
            ps = lambda script: subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], capture_output=True, text=True).stdout.strip()
            for _ in range(60):
                title = ps(f"(Get-Process -Id {app.pid} -ErrorAction SilentlyContinue).MainWindowTitle")
                if title:
                    break
                if app.poll() is not None:
                    raise Failed(f"window: the app ended with {app.returncode}")
                time.sleep(1)
            else:
                raise Failed("window: no window in 60 s")
            print(f"window title: {title}")
            time.sleep(10)
            shot = self.out / "window.png"
            print(ps("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
                     "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height; $g=[System.Drawing.Graphics]::FromImage($i); "
                     f"$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); $i.Save('{shot}'); \"screen $($b.Width)x$($b.Height)\""))
            kids = ps(f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={app.pid}' | ForEach-Object {{ $_.Name }}")
            print(f"children: {kids!r}")
            if app.poll() is not None:
                raise Failed(f"window: the app ended with {app.returncode}")
            # Escape closes the first-run dialog, then "Open folder" of the rail must show the
            # folder dialog of Windows (class #32770). Escape closes that one too.
            dialog = ps(OPEN_FOLDER.replace("PID", str(app.pid)))
            print(f"open folder: {dialog}")
            if "dialog=True" not in dialog:
                raise Failed("window: \"Open folder\" showed no dialog")
            ps(f"$null=(Get-Process -Id {app.pid}).CloseMainWindow()")
            try:
                app.wait(20)
            except subprocess.TimeoutExpired:
                raise Failed("window: a close did not end the app")
            print(f"window: closed, exit {app.returncode}")
        finally:
            if app.poll() is None:
                app.kill()

    def installed(self):
        if self.a.version_file:
            return Path(self.a.version_file).read_text().strip()
        return hashlib.sha256(Path(self.a.exe).read_bytes()).hexdigest()

    def step_update(self):
        feed_name = "feed-windows-x64.json" if WINDOWS else "feed-linux-x64.json"
        feed = json.loads((Path(self.a.feed) / feed_name).read_text())
        want = feed["version"] if self.a.version_file else feed["sha256"]
        before = self.installed()
        if before == want:
            raise Failed("update: the installed app is the new one already")
        serve(Path(self.a.feed), FEED_PORT)
        url = f"http://127.0.0.1:{FEED_PORT}/{feed_name}"
        # A package with one changed byte does not install.
        bad = Path(self.a.feed) / "bad.json"
        bad.write_text(json.dumps({**feed, "sha256": ("0" if feed["sha256"][0] != "0" else "1") + feed["sha256"][1:]}))
        _, _, log = self.snap("update-refused", 30, 180, MARIONETTE_UPDATE_FEED=url.replace(feed_name, "bad.json"))
        if "SHA-256" not in log or self.installed() != before:
            raise Failed("update: a package with a wrong SHA-256 was not refused")
        # "Restart now" in the banner. The run ends when the app quits for the update.
        self.snap("update-ready", 45, 240, MARIONETTE_UPDATE_FEED=url)
        print("update: pressing Restart now")
        self.snap("update", 90, 240, script=[{"t": t, "type": "click", "x": 1190, "y": 19} for t in (40, 50, 60)], MARIONETTE_UPDATE_FEED=url)
        for _ in range(120):
            try:
                if self.installed() == want:
                    break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise Failed(f"update: the app is still {self.installed()}, not {want}")
        print(f"update: installed {feed['version']}")
        # The new app starts by itself.
        for _ in range(60):
            if self.running():
                print("update: the new app runs")
                time.sleep(8)
                if not self.running():
                    raise Failed("update: the new app ended")
                self.stop()
                return
            time.sleep(1)
        raise Failed("update: the new app did not start")

    def running(self):
        if WINDOWS:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq marionette.exe", "/NH"], capture_output=True, text=True).stdout
            return "marionette.exe" in out
        return subprocess.run(["pgrep", "-f", re.escape(self.a.exe) + "|usr/bin/marionette"], capture_output=True).returncode == 0

    def stop(self):
        if WINDOWS:
            subprocess.run(["taskkill", "/IM", "marionette.exe", "/T", "/F"], capture_output=True)
        else:
            subprocess.run(["pkill", "-f", "usr/bin/marionette"], capture_output=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--backend", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--feed")
    ap.add_argument("--version-file")
    ap.add_argument("--steps", default="speech,cards,turn,window,update")
    c = Check(ap.parse_args())
    bad = []
    try:
        for step in ["backend", *(s for s in c.a.steps.split(",") if s)]:
            print(f"=== {step}", flush=True)
            try:
                getattr(c, "backend" if step == "backend" else f"step_{step}")()
                print(f"ok - {step}", flush=True)
            except Exception as e:
                if not isinstance(e, Failed):
                    traceback.print_exc()
                print(f"::error::{step}: {e}", flush=True)
                bad.append(step)
                if step == "backend":
                    break
    finally:
        # The backend and the stub model are children of this process: end them.
        if WINDOWS:
            for child in c.children:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True)
        else:
            subprocess.run(["pkill", "-f", f"harness.cli gui --port {BACKEND_PORT}"], capture_output=True)
            subprocess.run(["pkill", "-f", "stub_model.py"], capture_output=True)
        # The next step deletes the home folder, and an end that still runs writes files there.
        for child in c.children:
            try:
                child.wait(20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    print("PACKAGE CHECK " + (f"FAIL: {', '.join(bad)}" if bad else "PASS"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
