"""Drives a built browser engine over its socket: does a pop-up keep its opener and its form data?

    python3 popup_probe.py ENGINE_BINARY

A page opens a "sign-in" window with a click. The window must reach its opener and close itself, a
form that posts to a new window must arrive with its data, and a blank window must take the address
that the page gives it later. For CI only (Linux needs a display, macOS and Linux only)."""
import json, os, socket, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><title>shop</title><body style="margin:0">
<button style="position:absolute;left:0;top:0;width:200px;height:100px" onclick="window.open('/login','signin','width=500,height=600')">in</button>
<form action="/post" method="post" target="_blank"><input type="hidden" name="order" value="42">
<button style="position:absolute;left:0;top:100px;width:200px;height:100px">post</button></form>
<button style="position:absolute;left:0;top:200px;width:200px;height:100px" onclick="const w=window.open('');setTimeout(()=>{w.location='/late'},300)">late</button>
<button style="position:absolute;left:0;top:300px;width:200px;height:100px" onclick="window.open('/help','help')">help</button>
<script>onmessage = e => fetch('/got?' + e.data)</script>"""
LOGIN = "<!doctype html><title>login</title><script>opener.postMessage('token-7', '*'); setTimeout(() => window.close(), 300)</script>"
seen = []


class Site(BaseHTTPRequestHandler):
    def reply(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append(f"{self.command} {self.path} {self.rfile.read(n).decode()}".strip())
        body = {"/": PAGE, "/login": LOGIN}.get(self.path, "<title>ok</title>ok").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = reply

    def log_message(self, *a):
        pass


class Engine:
    def __init__(self, binary, home):
        self.log, self.lock = [], threading.Lock()
        path = os.path.join(home, "e.sock")
        env = {**os.environ, "HOME": home, "OPENCODE_BROWSER_PROFILE": os.path.join(home, "profile")}
        self.proc = subprocess.Popen([binary, "--socket", path, "--cpu-frames"], env=env)
        self.sock = socket.socket(socket.AF_UNIX)
        for _ in range(300):
            try:
                self.sock.connect(path)
                break
            except OSError:
                assert self.proc.poll() is None, f"the engine ended with {self.proc.returncode}"
                time.sleep(0.1)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.sock.makefile("rb"):
            m = json.loads(line)
            if m["type"] not in ("cpu_frame", "cpu_shm_frame"):
                with self.lock:
                    self.log.append(m)

    def send(self, kind, **fields):
        self.sock.sendall(json.dumps({"type": kind, **fields}).encode() + b"\n")

    def wait(self, what, test, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            with self.lock:
                hit = next((m for m in self.log if test(m)), None)
            if hit:
                return hit
            time.sleep(0.05)
        self.fail(what)

    def fail(self, what):
        for m in self.log[-40:]:
            print(json.dumps(m)[:300])
        print("requests:", seen)
        sys.exit(f"FAIL: {what}")

    def open(self, tab, url):
        self.send("open_tab", tab_id=tab, url=url, width_pt=640, height_pt=480, scale=1, focused=True)
        self.send("set_visible_tabs", tab_ids=[tab])
        self.wait(f"tab {tab} did not load {url}", lambda m: m["type"] == "tab_update" and m["tab"]["tab_id"] == tab and not m["tab"]["loading"])

    def click(self, tab, y):
        self.send("set_visible_tabs", tab_ids=[tab])
        self.send("focus_tab", tab_id=tab)
        time.sleep(0.5)
        self.send("mouse_move", tab_id=tab, x=50, y=y, mods=0, leave=False)
        for up in (False, True):
            self.send("mouse_button", tab_id=tab, x=50, y=y, button="primary", up=up, clicks=1, mods=0)

    def popup(self, y, url):
        with self.lock:
            self.log.clear()
        self.click(1, y)
        got = self.wait(f"no pop-up for {url}", lambda m: m["type"] == "popup_open")
        if got["url"] != url:
            self.fail(f"the pop-up is at {got['url']}, not {url}")

    def request(self, line, seconds=20):
        end = time.time() + seconds
        while line not in seen:
            if time.time() > end:
                self.fail(f"the site did not get: {line}")
            time.sleep(0.05)


def main():
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{site.server_port}"
    with tempfile.TemporaryDirectory(dir="/tmp", ignore_cleanup_errors=True) as home:
        e = Engine(sys.argv[1], home)
        try:
            e.send("hello", pid=os.getpid(), prompts=True)
            e.open(1, base + "/")

            e.popup(50, base + "/login")
            time.sleep(1)
            if "GET /login" in seen:
                e.fail("the pop-up sent a request before it had a tab")
            e.open(2, base + "/login")
            e.request("GET /got?token-7")
            e.wait("the sign-in window did not close", lambda m: m["type"] == "tab_closed" and m["tab_id"] == 2)
            print("ok: the sign-in window reached its opener and closed")

            e.popup(150, base + "/post")
            e.open(3, base + "/post")
            e.request("POST /post order=42")
            print("ok: the form arrived with its data")

            blank = "https://blank-popup.invalid/1"
            e.popup(250, blank)
            e.open(6, "about:blank")
            time.sleep(1)
            if "GET /late" in seen:
                e.fail("a blank tab of the app took the pop-up")
            e.open(4, blank)
            e.request("GET /late")
            e.wait("the blank window kept its address", lambda m: m["type"] == "tab_update" and m["tab"]["tab_id"] == 4 and m["tab"]["url"] == base + "/late")
            print("ok: the blank window took its address")

            e.popup(350, base + "/help")
            e.open(5, base + "/help")
            with e.lock:
                e.log.clear()
            e.click(1, 350)
            e.wait("a second click did not show the named window", lambda m: m["type"] == "popup_open" and m["tab_id"] == 5 and not m["url"])
            print("ok: a second click shows the named window")
        finally:
            e.proc.kill()


main()
