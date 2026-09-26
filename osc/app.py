"""The osc window: pages from a 127.0.0.1 server shown in Edge app mode (docs/plan 08, 09).

Every request needs the per-launch token and Host 127.0.0.1:<port>. API calls carry the token in an
X-Token header: other sites can't add custom headers without a CORS preflight, which is never answered.
"""
import codecs
import ctypes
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
        self.login_job: Job | None = None
        self.window_pid: int | None = None  # the Edge app window, owner of the file dialog
        self.picking = threading.Lock()
        self._account: tuple[float, dict] | None = None  # tdl chat ls, for the header
        self.refreshed: float | None = None
        self._refreshing = threading.Lock()
        self.uploads: list[dict] = []  # this session's upload queue, oldest first
        self._queue = threading.Lock()
        self._worker: threading.Thread | None = None

    def _db(self):
        return index.connect(config.home() / "osc.db")

    # --- reads -------------------------------------------------------------------------------

    def state(self, _body=None) -> dict:
        try:
            cfg = config.load()
            conf = {"chat": cfg["tg_chat"], "docs_topic": cfg["docs_topic"], "movies_topic": cfg["movies_topic"]}
        except config.ConfigError:
            conf = None
        counts = index.counts(self._db())
        return {"config": conf, "refreshed": self.refreshed,
                "counts": {k: {"n": v["n"], "size": pipeline.human(v["bytes"])} for k, v in counts.items()}}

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

    def docs(self, q) -> dict:
        """One page of a documents folder (or of a search across all of them)."""
        folder = pipeline.clean_folder(str(q.get("folder", "")))
        search = str(q.get("q", "")).strip()[:100]
        page = _int(q.get("page"), 1)
        db = self._db()
        rows, total = index.docs(db, folder, search, page)
        return {"folder": folder, "search": search, "page": page, "pages": max(1, -(-total // index.PAGE)),
                "total": total, "subfolders": [] if search else index.subfolders(db, folder),
                "items": [_item(r) for r in rows]}

    def folder_count(self, q) -> dict:
        folder = pipeline.clean_folder(str(q.get("folder", "")))
        return {"folder": folder, "count": len(index.in_folder(self._db(), folder)) if folder else 0}

    def folders(self, _q=None) -> dict:
        return {"folders": index.subfolders(self._db(), "")}

    def movies(self, q) -> dict:
        return {"items": [_item(r) for r in index.movies(self._db(), str(q.get("q", "")).strip()[:100])]}

    def uploads_poll(self, _q=None) -> dict:
        return {"running": self._worker is not None,
                "jobs": [{k: j[k] for k in ("id", "name", "kind", "size", "state", "error", "kept", "remove_local")}
                         for j in self.uploads]}

    def login_poll(self, _body=None) -> dict:
        job = self.login_job
        if not job:
            return {"running": False}
        text = job.text
        done, password = "Login successfully" in text, "2FA" in text
        if password and job.running:
            job.p.kill()
        return {"running": job.running, "qr": latest_qr(text), "done": done, "needs_password": password,
                "error": None if done or password or job.running else ANSI.sub("", text).strip()[-300:]}

    # --- actions -----------------------------------------------------------------------------

    def fix(self, _body) -> dict:
        tdl = tools.tdl_exe()
        return {"ok": bool(tdl) and tools.fix_admin(tdl)}

    def login(self, _body) -> dict:
        if not (self.login_job and self.login_job.running):
            self.login_job = Job(tools.login_qr())
        return {"ok": True}

    def login_console(self, _body) -> dict:
        tools.login_console()
        return {"ok": True}

    def save_group(self, body) -> dict:
        chat, docs, movies = body.get("chat"), body.get("docs_topic"), body.get("movies_topic")
        group = next((g for g in tools.groups() if g["id"] == chat), None)
        ids = {t["id"] for t in group["topics"]} if group else set()
        if docs not in ids or movies not in ids or docs == movies:
            raise ValueError("Pick a group, then two different topics: one for documents, one for movies.")
        config.save(chat, docs, movies)
        return {"ok": True}

    def refresh(self, body=None) -> dict:
        """Re-read both topics from Telegram into the catalog. Callers that arrive mid-refresh share its result."""
        with self._refreshing:
            if not (body or {}).get("force") and self.refreshed and time.time() - self.refreshed < 5:
                return {"ok": True}
            pipeline.refresh(self._db(), config.load(), wait=20)
            self.refreshed = time.time()
        return {"ok": True}

    def pick(self, _body) -> dict:
        if not self.picking.acquire(blocking=False):
            raise ValueError("The file window is already open.")
        try:
            paths = tools.pick_files(tools.window_of(self.window_pid) if self.window_pid else None)
        finally:
            self.picking.release()
        return {"files": [pipeline.plan(p) for p in paths]}

    def upload(self, body) -> dict:
        files = body.get("files")
        if not isinstance(files, list) or not 0 < len(files) <= 500:
            raise ValueError("Choose some files first.")
        jobs = [_job(f, body.get("remove_local") is True) for f in files]  # every file checked before any is queued
        with self._queue:
            busy = {j["path"] for j in self.uploads if j["state"] not in ("done", "failed", "cancelled")}
            self.uploads += [j for j in jobs if j["path"] not in busy]
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, daemon=True)
                self._worker.start()
        return {"ok": True}

    def clear_uploads(self, _body) -> dict:
        with self._queue:
            self.uploads = [j for j in self.uploads if j["state"] not in ("done", "failed", "cancelled")]
        return {"ok": True}

    def _work(self):
        cfg = config.load()
        while True:
            with self._queue:
                job = next((j for j in self.uploads if j["state"] == "waiting"), None)
                if job:
                    job["state"] = "checking"
            if job is None:
                try:  # refresh before saying "finished", so the lists already show the new files
                    self.refresh({"force": 1})
                except (tools.ToolError, config.ConfigError):
                    pass  # the list catches up on the next refresh
                with self._queue:
                    if not any(j["state"] == "waiting" for j in self.uploads):
                        self._worker = None
                        return
                continue
            try:
                pipeline.upload(cfg, job)
                job["state"] = "done"
            except (pipeline.UploadError, tools.ToolError, OSError) as e:
                job["state"], job["error"] = "failed", str(e).splitlines()[-1].strip()

    def delete(self, body) -> dict:
        """Delete from Telegram: listed files (ids), or a documents folder with its subfolders. Only messages that
        are in osc's catalog can be deleted, so topics and other messages in the group are never touched."""
        db = self._db()
        if "folder" in body:
            folder = pipeline.clean_folder(str(body["folder"]))
            if not folder:  # '' or something like '..' would mean every top-level document
                raise ValueError("Choose a folder to delete.")
            rows = index.in_folder(db, folder)
        else:
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise ValueError("Choose files to delete.")
            rows = [r for r in (index.get(db, i) for i in dict.fromkeys(ids)) if r is not None]
            if len(rows) != len(set(ids)):
                raise ValueError("Some of these files aren't in the list any more. Press Refresh.")
        if not rows:
            raise ValueError("Nothing to delete.")
        tools.delete_messages(config.load()["tg_chat"], [r["msg_id"] for r in rows])
        index.forget(db, [r["msg_id"] for r in rows])
        return {"deleted": len(rows)}

    def download(self, body) -> dict:
        mid = body.get("id")
        row = index.get(self._db(), mid) if isinstance(mid, int) else None
        if row is None:
            raise ValueError("That file isn't in the list any more. Press Refresh.")
        path = tools.download(config.load()["tg_chat"], mid, row["name"])
        return {"path": str(path), "name": path.name}

    def reveal(self, body) -> dict:
        path = Path(str(body.get("path", "")))
        if path.parent != tools.downloads_dir() or not path.is_file():  # only what osc just saved
            raise ValueError("That file isn't in your Downloads folder any more.")
        tools.show_in_folder(path)
        return {"ok": True}

    def stop(self):
        """Window closed: stop logging in; cancel queued uploads but let the current one finish."""
        if self.login_job and self.login_job.running:
            self.login_job.p.kill()
        with self._queue:
            for j in self.uploads:
                if j["state"] == "waiting":
                    j["state"] = "cancelled"
            worker = self._worker
        if worker:
            worker.join()


def _int(v, default: int) -> int:
    try:
        return max(1, int(v))
    except (TypeError, ValueError):
        return default


def _item(r) -> dict:
    return {"id": r["msg_id"], "name": r["name"], "folder": r["folder"], "title": r["title"], "year": r["year"],
            "size": pipeline.human(r["size"] or 0), "ext": Path(r["name"]).suffix.lower().lstrip("."),
            "date": r["date"]}


def _job(f, remove_local: bool) -> dict:
    """Trust boundary: a file the page asks to upload. Only an existing, uploadable file gets a caption."""
    if not isinstance(f, dict):
        raise ValueError("Bad request.")  # noqa: TRY004 - ValueError is what maps to HTTP 400 here
    p = Path(str(f.get("path", "")))
    if not p.is_absolute() or not p.is_file():
        raise ValueError(f"{p.name or 'A file'} isn't on this PC any more. Choose it again.")
    st = p.stat()
    if not 0 < st.st_size <= pipeline.TG_LIMIT:
        raise ValueError(f"{p.name} can't be uploaded: it's empty or over 2 GB.")
    kind = f.get("kind")
    if kind == "doc":
        cap = pipeline.caption("doc", p.name, pipeline.clean_folder(str(f.get("folder", ""))))
    elif kind == "movie":
        parsed_title, parsed_year = pipeline.parse_title(p.name)
        title = " ".join(str(f.get("title", "")).split())[:200] or parsed_title
        year = f.get("year", parsed_year)  # not sent: from the name; sent empty: the person cleared it
        year = year if isinstance(year, int) and not isinstance(year, bool) and 1880 <= year <= 2100 else None
        cap = pipeline.caption("movie", p.name, title=title, year=year)
    else:
        raise ValueError("Choose Documents or Movies for each file.")
    return {"id": secrets.token_hex(4), "path": str(p), "name": p.name, "kind": kind, "caption": cap,
            "bytes": st.st_size, "size": pipeline.human(st.st_size), "mtime_ns": st.st_mtime_ns,
            "remove_local": remove_local, "state": "waiting", "error": None, "kept": None, "msg_id": None}


GET = {"/api/state": App.state, "/api/checks": App.checks, "/api/account": App.account, "/api/login": App.login_poll,
       "/api/docs": App.docs, "/api/folders": App.folders, "/api/folder_count": App.folder_count, "/api/movies": App.movies, "/api/uploads": App.uploads_poll}
POST = {"/api/fix": App.fix, "/api/login": App.login, "/api/login_console": App.login_console,
        "/api/group": App.save_group, "/api/account": App.account, "/api/refresh": App.refresh, "/api/pick": App.pick,
        "/api/upload": App.upload, "/api/uploads/clear": App.clear_uploads, "/api/download": App.download,
        "/api/delete": App.delete,
        "/api/reveal": App.reveal}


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
            body = (json.loads(self.rfile.read(n) or b"{}") if self.command == "POST" else
                    {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items() if k != "t"})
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
