"""The osc window: pages from a 127.0.0.1 server shown in Edge app mode (docs/plan 08).

Every request needs the per-launch token and Host 127.0.0.1:<port>. API calls carry the token in an
X-Token header: other sites can't add custom headers without a CORS preflight, which is never answered.
"""
import codecs
import ctypes
import datetime
import email.utils
import http.server
import json
import msvcrt
import os
import re
import secrets
import statistics
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from osc import config, index, pipeline, tools

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "osc"  # machine-local: lock + Edge profile
UI = Path(__file__).with_name("ui.html")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
QR_CHARS = set("█▀▄ ")
TDL_CAPTION = re.compile(r" - [\w.+-]+/[\w.+-]+$")  # tdl's own default caption: "<name> - <mime type>"
CLOCK_SITES = ("https://telegram.org", "https://www.google.com", "https://www.microsoft.com")


def latest_qr(text: str) -> str:
    """tdl redraws an expired QR after ESC[A x lines (runbook A0); the newest complete one wins."""
    for part in reversed(text.split("\x1b[A")):
        lines = [ln for ln in ANSI.sub("", part).splitlines() if ln.strip() and set(ln) <= QR_CHARS]
        if len(lines) > 10 and lines[-1].startswith("▀"):  # QR sizes are odd, so the last row is half-height
            return "\n".join(lines)
    return ""


def clock_skew() -> float | None:
    """PC time minus the median HTTPS Date header, in seconds (NTP can be blocked, runbook M0)."""
    skews = []
    for url in CLOCK_SITES:
        try:
            t0 = time.time()
            r = urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=5)
            skews.append((t0 + time.time()) / 2 - email.utils.parsedate_to_datetime(r.headers["Date"]).timestamp())
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return statistics.median(skews) if skews else None


class Job:
    """A child process whose output the page polls."""

    def __init__(self, popen):
        self.p, self.text = popen, ""
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        while chunk := self.p.stdout.read1(4096):
            self.text += dec.decode(chunk)

    @property
    def running(self) -> bool:
        return self.p.poll() is None


class App:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.window_pid: int | None = None  # the Edge app window, owner of the folder dialog
        self.picking = threading.Lock()
        self._remote: tuple[float, dict] | None = None   # docs topic export, for the Files tab
        self._account: tuple[float, dict] | None = None  # tdl chat ls, for the header

    def _db(self):
        return index.connect(config.home() / "osc.db")

    # --- reads -------------------------------------------------------------------------------

    def state(self, _body=None) -> dict:
        try:
            cfg = config.load()
            conf = {"chat": cfg["tg_chat"], "topic": cfg["docs_topic"], "in_dry_run": config.in_dry_run(cfg),
                    "dry_run_until": str(cfg["dry_run_until"] or "")}
        except config.ConfigError:
            conf = None
        db = self._db()
        logs = sorted((config.home() / "logs").glob("run-*.log"))
        return {
            "config": conf,
            "folders": [s["path"] for s in index.sources(db)],
            "counts": {r["state"]: {"n": r["n"], "size": pipeline.human(r["bytes"])} for r in index.counts(db)},
            "last_sync": time.strftime("%d %b %Y, %H:%M", time.localtime(logs[-1].stat().st_mtime)) if logs else None,
            "sync": {"running": "sync" in self.jobs and self.jobs["sync"].running},
        }

    def checks(self, _body=None) -> list[dict]:
        tdl = tools.tdl_exe()
        out = [{"id": "tdl", "ok": bool(tdl), "fix": False,
                "text": "Telegram helper (tdl) is installed." if tdl else "The Telegram helper (tdl) is missing. "
                "Run the install line again."}]
        skew = clock_skew()
        if skew is None:
            out.append({"id": "clock", "ok": False, "fix": False,
                        "text": "Couldn't check the clock: this PC seems to be offline."})
        else:
            ok = abs(skew) <= 60
            out.append({"id": "clock", "ok": ok, "fix": not ok,
                        "text": "The PC clock is correct." if ok else f"The PC clock is {abs(skew):.0f} seconds "
                        "off. Telegram refuses to connect when the clock is wrong."})
        if tdl:
            ok = tools.firewall_blocks(tdl)
            out.append({"id": "firewall", "ok": ok, "fix": not ok,
                        "text": "Other devices on your network can't reach osc." if ok else "Other devices on your "
                        "Wi-Fi could reach osc while it plays videos. Fix adds a Windows Firewall rule."})
        return out

    def account(self, body=None) -> dict:
        """Groups the login can see. Cached 5 min for the header; setup passes fresh=1."""
        if not (body or {}).get("fresh") and self._account and time.time() - self._account[0] < 300:
            return self._account[1]
        try:
            out = {"ok": True, "groups": tools.groups()}
        except tools.ToolError as e:
            out = {"ok": False, "error": str(e).splitlines()[-1].strip()}
        self._account = (time.time(), out) if out["ok"] else None
        return out

    def files(self, body=None) -> dict:
        """What's in the Documents topic, with where each file lives. The export is cached for a minute."""
        cfg = config.load()
        if (body or {}).get("fresh") or not self._remote or time.time() - self._remote[0] > 60:
            self._remote = (time.time(), tools.export(cfg["tg_chat"], cfg["docs_topic"], wait=20))
        on_pc = {r["tg_msg_id"] for r in index.in_state(self._db(), "TG_OK")}
        items = [dict(_describe(mid, m), id=mid, size=pipeline.human(m["size"] or 0), on_pc=mid in on_pc)
                 for mid, m in self._remote[1].items()]
        items.sort(key=lambda i: (i["folder"] == "", i["folder"].lower(), i["name"].lower()))
        return {"items": items}

    def login_poll(self, _body=None) -> dict:
        job = self.jobs.get("login")
        if not job:
            return {"running": False}
        text = job.text
        done, password = "Login successfully" in text, "2FA" in text
        if password and job.running:
            job.p.kill()
        return {"running": job.running, "qr": latest_qr(text), "done": done, "needs_password": password,
                "error": None if done or password or job.running else ANSI.sub("", text).strip()[-300:]}

    def job_poll(self, _body=None) -> dict:
        job = self.jobs.get("sync")
        return {"running": bool(job and job.running), "text": job.text if job else "",
                "code": job.p.returncode if job and not job.running else None}

    # --- actions -----------------------------------------------------------------------------

    def fix(self, _body) -> dict:
        tdl = tools.tdl_exe()
        return {"ok": bool(tdl) and tools.fix_admin(tdl)}

    def login(self, _body) -> dict:
        if not ("login" in self.jobs and self.jobs["login"].running):
            self.jobs["login"] = Job(tools.login_qr())
        return {"ok": True}

    def login_console(self, _body) -> dict:
        tools.login_console()
        return {"ok": True}

    def save_group(self, body) -> dict:
        chat, topic = body.get("chat"), body.get("topic")
        group = next((g for g in tools.groups() if g["id"] == chat), None)
        if not group or topic not in [t["id"] for t in group["topics"]]:
            raise ValueError("Pick a group and a topic from the list.")
        try:
            until = config.load()["dry_run_until"]
        except config.ConfigError:
            until = None
        until = until or datetime.date.today() + datetime.timedelta(days=7)  # 7-day dry-run (FR-5)
        path = config.home() / "osc.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'tg_chat = "{chat}"\ndocs_topic = {topic}\ndry_run_until = {until}\n', encoding="utf-8")
        return {"ok": True}

    def download(self, body) -> dict:
        mid = body.get("id")
        m = self._remote[1].get(mid) if self._remote and isinstance(mid, int) else None
        if m is None:
            raise ValueError("That file isn't in the list any more. Press Refresh.")
        path = tools.download(config.load()["tg_chat"], mid, _describe(mid, m)["name"])
        return {"path": str(path), "name": path.name}

    def reveal(self, body) -> dict:
        path = Path(str(body.get("path", "")))
        if path.parent != tools.downloads_dir() or not path.is_file():  # only what osc just saved
            raise ValueError("That file isn't in your Downloads folder any more.")
        tools.show_in_folder(path)
        return {"ok": True}

    def browse(self, _body) -> dict:
        if not self.picking.acquire(blocking=False):
            raise ValueError("The folder window is already open.")
        try:
            owner = tools.window_of(self.window_pid) if self.window_pid else None
            return {"path": tools.pick_folder(owner)}
        finally:
            self.picking.release()

    def preview(self, body) -> dict:
        return pipeline.survey(_folder(body))

    def add_folder(self, body) -> dict:
        return self._osc("add", _folder(body), "--kind", "docs")

    def remove_folder(self, body) -> dict:
        path = body.get("path")
        if path not in [s["path"] for s in index.sources(self._db())]:
            raise ValueError("That folder isn't in osc.")
        return self._osc("remove", path)

    def sync(self, body) -> dict:
        if "sync" in self.jobs and self.jobs["sync"].running:
            raise ValueError("A sync is already running.")
        mode = body.get("mode")
        if mode == "free" and body.get("confirm") != "FREE":
            raise ValueError("Type FREE to confirm.")
        args = {"sync": ["sync"], "preview_free": ["sync", "--dry-run"], "free": ["sync", "--free", "--yes"]}
        if mode not in args:
            raise ValueError("Unknown action.")
        self.jobs["sync"] = Job(tools.osc_process(*args[mode]))
        return {"ok": True}

    def _osc(self, *args) -> dict:
        p = tools.osc_process(*args)
        out = p.communicate()[0].decode("utf-8", "replace").strip()
        return {"ok": p.returncode == 0, "message": out.removeprefix("x ")}

    def stop(self):
        """Window closed: stop logging in, but let a sync finish (it resumes cleanly anyway, NFR-2)."""
        if "login" in self.jobs and self.jobs["login"].running:
            self.jobs["login"].p.kill()
        if "sync" in self.jobs:
            self.jobs["sync"].p.wait()


def _describe(mid: int, m: dict) -> dict:
    """osc's doc captions are the relative path ('docs/2019/a.pdf'); anything else was uploaded another way."""
    text = m["text"].strip()
    if "/" in text and "\n" not in text and not TDL_CAPTION.search(text):
        folder, _, name = text.rpartition("/")
        return {"folder": folder, "name": name}
    return {"folder": "", "name": m["name"] or text or f"telegram-{mid}"}


def _folder(body) -> str:
    """Trust boundary: the page sends a path; only an existing absolute folder gets through."""
    raw = str(body.get("path", "")).strip().strip('"').strip()
    p = Path(raw).expanduser()
    if not raw or not p.is_absolute() or not p.is_dir():
        raise ValueError("That isn't a folder on this PC. Use Browse… or paste a full path like D:\\Documents.")
    return str(p.resolve())


GET = {"/api/state": App.state, "/api/checks": App.checks, "/api/account": App.account, "/api/files": App.files,
       "/api/login": App.login_poll, "/api/sync": App.job_poll}
POST = {"/api/fix": App.fix, "/api/login": App.login, "/api/login_console": App.login_console,
        "/api/group": App.save_group, "/api/browse": App.browse, "/api/preview": App.preview,
        "/api/folders": App.add_folder, "/api/folders/remove": App.remove_folder, "/api/sync": App.sync,
        "/api/account": App.account, "/api/files": App.files, "/api/download": App.download, "/api/reveal": App.reveal}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "osc"
    sys_version = ""

    def _allowed(self, query: str) -> bool:
        s = self.server
        if self.headers.get("Host") != s.host:  # blocks DNS rebinding
            return False
        if self.headers.get("Origin") not in (None, f"http://{s.host}"):
            return False
        given = self.headers.get("X-Token") or urllib.parse.parse_qs(query).get("t", [""])[0]
        return secrets.compare_digest(given.encode(), s.token.encode())

    def _send(self, code: int, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")  # the token is in the page URL
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:")
        self.end_headers()
        self.wfile.write(body)

    def _route(self, table: dict):
        url = urllib.parse.urlsplit(self.path)
        self.server.last_request = time.time()
        if not self._allowed(url.query):
            return self._send(403, b'{"error": "forbidden"}')
        if self.command == "GET" and url.path == "/":
            return self._send(200, UI.read_bytes(), "text/html; charset=utf-8")
        fn = table.get(url.path)
        if not fn:
            return self._send(404, b'{"error": "not found"}')
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 65536:
                raise ValueError("Request too large.")
            body = json.loads(self.rfile.read(n) or b"{}") if self.command == "POST" else {}
            if not isinstance(body, dict):
                raise ValueError("Bad request.")  # noqa: TRY004 - ValueError is what maps to HTTP 400 here
            self._send(200, json.dumps(fn(self.server.app, body)).encode())
        except ValueError as e:
            self._send(400, json.dumps({"error": str(e)}).encode())
        except tools.ToolError as e:
            self._send(502, json.dumps({"error": str(e).splitlines()[-1].strip()}).encode())
        except Exception:  # noqa: BLE001 - one bad request must not take the window down
            (LOCAL / "app-error.log").write_text(traceback.format_exc(), encoding="utf-8")
            self._send(500, b'{"error": "Something went wrong. Details: %LOCALAPPDATA%\\\\osc\\\\app-error.log"}')

    def do_GET(self):
        self._route(GET)

    def do_POST(self):
        self._route(POST)

    def log_message(self, *_args):
        pass


def serve() -> http.server.ThreadingHTTPServer:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.host = f"127.0.0.1:{srv.server_address[1]}"
    srv.token = secrets.token_urlsafe(24)
    srv.app = App()
    srv.last_request = time.time()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main() -> int:
    LOCAL.mkdir(parents=True, exist_ok=True)
    lock = open(LOCAL / "app.lock", "a+")  # noqa: SIM115 - held for the app's lifetime
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        ctypes.windll.user32.MessageBoxW(None, "osc is already open.", "osc", 0x40)
        return 0
    srv = serve()
    url = f"http://{srv.host}/?t={srv.token}"
    window = tools.open_window(url, LOCAL / "edge-profile")
    if window:
        srv.app.window_pid = window.pid
        window.wait()
    else:
        # ponytail: no window process to wait for without Edge (RA-2); stop after 10 idle minutes.
        # Add a page heartbeat if this fallback gets real use.
        webbrowser.open(url)
        while time.time() - srv.last_request < 600:
            time.sleep(5)
    srv.app.stop()
    srv.shutdown()
    srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
