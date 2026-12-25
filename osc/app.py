"""The osc window: pages from a 127.0.0.1 server shown in Edge app mode (docs/plan 08, 09).

Every request needs the per-launch token and Host 127.0.0.1:<port>. API calls carry the token in an
X-Token header: other sites can't add custom headers without a CORS preflight, which is never answered.
"""
import codecs
import contextlib
import ctypes
import email.utils
import functools
import hashlib
import http.client
import http.server
import json
import msvcrt
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import threading
import time
import traceback
import types
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from osc import config, crypt, index, pipeline, tools

STALL = 120  # seconds without a byte before a preview download is given up. tdl itself needs about 70 to notice a
# dropped connection and make a new one
LOCAL = tools.LOCAL  # machine-local: lock, Edge profile, stream login copy, temporary copies
RANGE = re.compile(r"bytes=(\d*)-(\d*)")
MOVIE_PAGE = 24  # posters per page: a few screens of a category, fast however big the library gets
SERVE_PORT = 8765  # fixed, so a movie's stream URL (and mpv's resume point for it) stays the same
# Shown inside the osc window. Only types that can't run code: an HTML or SVG file from the group would run
# scripts next to osc's own buttons, so those (and Office files) open from a temporary copy instead.
VIEW = {"pdf": ("frame", "application/pdf"),
        **{e: ("frame", "text/plain; charset=utf-8") for e in ("txt", "md", "csv", "log", "json", "ini")},
        **{e: ("img", f"image/{m}") for e, m in (("png", "png"), ("jpg", "jpeg"), ("jpeg", "jpeg"),
                                                  ("gif", "gif"), ("webp", "webp"), ("bmp", "bmp"))},
        **{e: ("video", m) for e, m in (("mp4", "video/mp4"), ("m4v", "video/mp4"), ("webm", "video/webm"))},
        **{e: ("audio", m) for e, m in (("mp3", "audio/mpeg"), ("m4a", "audio/mp4"), ("wav", "audio/wav"),
                                         ("ogg", "audio/ogg"))}}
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


class Stream:
    """One file at a time from Telegram (docs/plan 09, G-6/G-8): tdl's stream server on a copy of the login, behind
    osc's join relay. Players use the relay's fixed address, so resume files stay valid, and a movie stored in parts
    plays as the one file it was: the relay serves their bytes back to back."""

    def __init__(self, port: int):
        self.port, self.tdl_port = port, port + 1
        self.proc, self.chat, self.parts = None, None, ()  # parts: ((msg_id, size), ...) in order
        self.login = LOCAL / "stream-login"
        self._lock = threading.Lock()
        self._firewall_ok = False
        self.relay: http.server.ThreadingHTTPServer | None = None

    def ensure(self, chat: str, parts: list[tuple[int, int]]) -> None:
        parts = tuple(parts)
        with self._lock:
            if self.proc and self.proc.poll() is None and (self.chat, self.parts) == (chat, parts):
                return
            self._stop()
            if not self._firewall_ok:  # tdl's stream server listens on every network interface
                tdl = tools.tdl_exe()
                self._firewall_ok = bool(tdl) and tools.firewall_blocks(tdl)
                if not self._firewall_ok:
                    raise tools.ToolError("osc won't open files until the firewall rule is in place, or other devices "
                                          "on your Wi-Fi could reach them. Settings → Run checks → Fix.")
            if self._answers(self.tdl_port):
                tools.stop_orphan_streams(self.login.name)  # left over from a crash
            self._relay_up()
            tools.copy_login(self.login)
            self.proc = tools.serve(chat, [m for m, _ in parts], self.tdl_port, self.login)
            self.chat, self.parts = chat, parts
            deadline = time.time() + 20
            while time.time() < deadline and self.proc.poll() is None:
                if self._answers(self.tdl_port):
                    return
                time.sleep(0.3)
            self._stop()
            raise tools.ToolError("Telegram's stream didn't start within 20 seconds. Try again, or use Download.")

    def _relay_up(self):
        if self.relay:
            return
        try:
            self.relay = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), JoinRelay)
        except OSError:  # a stream server from an older osc (it used this port) outlived a crash
            tools.stop_orphan_streams(self.login.name)
            time.sleep(1)
            self.relay = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), JoinRelay)
        self.relay.stream = self
        threading.Thread(target=self.relay.serve_forever, daemon=True).start()

    def read(self, first: int, last: int):
        """Bytes first..last of the joined file, in chunks. tdl answers a closed range ('bytes=0-99') with headers
        and no body, while open ranges ('bytes=N-') work (D2 finding): so each part is asked for an open range and
        read only as far as needed."""
        start = 0
        for mid, size in self.parts:
            lo, hi = max(first, start), min(last, start + size - 1)
            if lo <= hi:
                req = urllib.request.Request(f"http://127.0.0.1:{self.tdl_port}/{self.chat}/{mid}",
                                             headers={"Range": f"bytes={lo - start}-"})
                with urllib.request.urlopen(req, timeout=60) as up:
                    left = hi - lo + 1
                    while left:
                        chunk = up.read(min(65536, left))
                        if not chunk:
                            raise ConnectionError("Telegram's stream stopped.")
                        yield chunk
                        left -= len(chunk)
            start += size

    @staticmethod
    def _answers(port: int) -> bool:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).close()
            return True
        except (OSError, http.client.HTTPException):  # nothing there, or not an HTTP server
            return False

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc, self.chat, self.parts = None, None, ()
        tools.remove_own(self.login)

    def stop(self):
        with self._lock:
            self._stop()

    def close(self):
        self.stop()
        if self.relay:
            self.relay.shutdown()
            self.relay.server_close()
            self.relay = None


def _span(header: str, size: int) -> tuple[int, int, bool] | None:
    """(first, last, partial) for a Range header over `size` bytes; None if it can't be satisfied (416)."""
    m = RANGE.fullmatch(header.strip())
    if not m or not (m[1] or m[2]) or not size:
        return 0, size - 1, False  # no range, 'bytes=-', a list of ranges, or an unknown size: the whole file
    first, last = (int(m[1]), min(int(m[2] or size - 1), size - 1)) if m[1] else (max(0, size - int(m[2])), size - 1)
    return (first, last, True) if first <= last else None


def _send_span(h: http.server.BaseHTTPRequestHandler, stream: Stream, size: int, headers: dict) -> None:
    """Answer a GET for the stream's current file: the range asked for, straight from Telegram."""
    span = _span(h.headers.get("Range", ""), size)
    if span is None:
        h.send_response(416)
        h.send_header("Content-Range", f"bytes */{size}")
        h.send_header("Content-Length", "0")
        return h.end_headers()
    first, last, partial = span
    chunks = stream.read(first, last)
    try:
        head = next(chunks, b"")  # fail before the headers if Telegram's stream is down
    except OSError:
        return h.send_error(502, "Telegram's stream stopped.")
    except crypt.CryptError:  # an encrypted file that doesn't open (damaged, or another key)
        return h.send_error(422, "This file can't be decrypted.")
    h.send_response(206 if partial else 200)
    for k, v in {**headers, "Accept-Ranges": "bytes", "Content-Length": str(last - first + 1)}.items():
        h.send_header(k, v)
    if partial:
        h.send_header("Content-Range", f"bytes {first}-{last}/{size}")
    h.end_headers()
    try:
        h.wfile.write(head)
        for chunk in chunks:
            h.wfile.write(chunk)
    except (OSError, crypt.CryptError):  # the player seeks or closes mid-transfer, or Telegram's stream stopped
        h.close_connection = True  # the promised length can't be kept: hang up, or the player waits for the rest


class JoinRelay(http.server.BaseHTTPRequestHandler):
    """127.0.0.1 only: the file the stream is serving now, at /<chat>/<msg id of its first part>."""
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        s = self.server.stream
        parts, chat = s.parts, s.chat
        if self.path == "/":
            return self._plain(200, b"osc stream")
        if not parts or self.path != f"/{chat}/{parts[0][0]}":
            return self._plain(404, b"not streaming that")
        _send_span(self, s, sum(n for _, n in parts), {"Content-Type": "application/octet-stream"})

    def _plain(self, code: int, body: bytes):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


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
        self.stream = Stream(SERVE_PORT)
        self.posters, self.watch_later, self.thumbs = LOCAL / "posters", LOCAL / "watch_later", LOCAL / "thumbs"
        self.player: subprocess.Popen | None = None
        self.player_msg: int | None = None
        self.up_next: dict | None = None  # a series episode just finished: the page offers the next
        self.viewing = False  # a document is open in the viewer: the poster worker waits
        self._poster_worker: threading.Thread | None = None
        self._poster_failed: set[int] = set()
        self.poster_error: str | None = None
        self._thumb_worker: threading.Thread | None = None
        self._thumb_failed: set[int] = set()
        self._thumb_ids: list[int] | None = None  # the documents on screen, whose previews are wanted; None: every photo
        self._thumb_login, self._closing = LOCAL / "preview-login", False
        self._photo_lock = threading.Lock()
        self._new_key: tuple[bytes, int] | None = None  # (key, group to type back) until the person confirms it
        for login in (self.stream.login, self._thumb_login):
            if login.exists():  # osc didn't close properly last time: the tdl using it may still be running
                tools.stop_orphan_streams(login.name)
                tools.remove_own(login)
        tools.remove_own(LOCAL / "temp")  # copies opened last time
        index.connect(config.home() / "osc.db", check=True).close()

    def _db(self):
        return index.connect(config.home() / "osc.db")

    # --- reads -------------------------------------------------------------------------------

    def state(self, _body=None) -> dict:
        try:
            cfg = config.load()
            conf = {"chat": cfg["tg_chat"], "folders": cfg["folders"]}
        except config.ConfigError:
            conf = None
        db = self._db()
        counts = index.counts(db)
        return {"config": conf, "refreshed": self.refreshed, "encryption": crypt.status(),
                "plain_docs": len(index.plain_docs(db)),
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
            with contextlib.suppress(config.ConfigError):  # no settings yet: setup is still running
                out["renamed"] = self._follow_names(config.load(), out["groups"])
        except tools.ToolError as e:
            out = {"ok": False, "error": str(e).splitlines()[-1].strip(), "signed_out": str(e) == tools.SIGNED_OUT}
        self._account = (time.time(), out) if out["ok"] else None
        return out

    def docs(self, q) -> dict:
        """One page of a documents folder (or of a search across all of them)."""
        folder = pipeline.clean_folder(str(q.get("folder", "")))
        search = str(q.get("q", "")).strip()[:100]
        page = _int(q.get("page"), 1)
        db, topic = self._db(), _topic_q(q, stream=False)
        rows, total = index.docs(db, folder, search, page, topic)
        subs = [] if search else index.subfolders(db, folder, topic)
        info = {f: index.folder_info(db, f, topic) for f in subs}
        drawing = {r["msg_id"] for r in self._thumbless([r["msg_id"] for r in rows])}  # its preview is still to come
        keyless = crypt.status() != "on"
        return {"folder": folder, "search": search, "page": page, "pages": max(1, -(-total // index.PAGE)),
                "total": total, "subfolders": subs,
                "items": [{**_listed(r, keyless), "thumb": (self.thumbs / f"{r['msg_id']}.jpg").is_file(),
                           "drawing": r["msg_id"] in drawing} for r in rows],
                "thumbs_missing": bool(drawing),
                "folder_info": {f: {"files": i["n"], "size": pipeline.human(i["bytes"]), "date": i["date"]}
                                for f, i in info.items()}}

    def home(self, q=None) -> dict:
        """The start page: the Library's folders (and how many photos), and with q, the files in every folder whose
        name, title or folder has it."""
        q, cfg = q or {}, config.load()
        db, search = self._db(), str(q.get("q", "")).strip()[:100]
        name, keyless = {f["topic"]: f["name"] for f in cfg["folders"]}, crypt.status() != "on"

        def where(r) -> str:  # the folder a file is in, as the person knows it
            return ("Photos" if r["kind"] == "photo" else name.get(r["topic"], "") + (
                f" / {r['folder']}" if r["kind"] == "doc" and r["folder"] else f" / {r['title']}" if r["kind"] == "series" else ""))

        return {"library": cfg["folders"], "search": search,
                "results": [{**_listed(r, keyless), "topic": r["topic"], "where": where(r),
                             "size": pipeline.human(r["total"] or r["size"] or 0),
                             "thumb": r["kind"] == "photo" and (self.thumbs / f"{r['msg_id']}.jpg").is_file()}
                            for r in (index.recent(db, search) if search else [])]}

    def photos(self, _q=None) -> dict:
        """Every photo, the newest upload first, and whether its thumbnail is made yet. Also the pictures still in
        Documents (uploaded before Photos existed): the page offers to move them here."""
        db, keyless = self._db(), crypt.status() != "on"
        return {"items": [{**_listed(r, keyless), "thumb": (self.thumbs / f"{r['msg_id']}.jpg").is_file()} for r in index.photos(db)],
                "in_docs": [r["msg_id"] for r in db.execute("select * from items where kind = 'doc'")
                            if Path(r["name"]).suffix.lower() in pipeline.IMAGE],
                "thumbs_missing": bool(self._thumbless()), "thumbs_running": self._thumb_worker is not None}

    def folder_count(self, q) -> dict:
        folder = pipeline.clean_folder(str(q.get("folder", "")))
        return {"folder": folder, "count": len(index.in_folder(self._db(), folder, _topic_q(q, stream=False)))
                if folder else 0}

    def folders(self, q=None) -> dict:
        """Top-level documents folders; with all=1, every folder path (the upload dialog's suggestions). topic: only
        that Library folder's."""
        q = q or {}
        return {"folders": (index.all_folders if q.get("all") else index.subfolders)(self._db(), "",
                                                                                   topic=_topic_q(q, stream=False))}

    def movies(self, q) -> dict:
        """One page of movies (a category, '' = Other, or a search; all of them when neither), each with its poster,
        length, resume point and whether it's playing. Also the category folders and 'Continue watching'."""
        db, chat = self._db(), config.load()["tg_chat"]
        cat = q.get("category")
        cat = None if cat is None else pipeline.clean_category(cat)
        page, topic = _int(q.get("page"), 1), _topic_q(q, stream=True)
        rows = index.movies(db, str(q.get("q", "")).strip()[:100], cat, topic)
        pages = max(1, -(-len(rows) // MOVIE_PAGE))
        page = min(max(page, 1), pages)
        everything = index.movies(db, "", topic=topic)
        resumed = [(res, r) for r in everything if (res := tools.resume_point(self.watch_later, self._url(chat, r["msg_id"])))]
        return {"items": [self._movie(db, chat, r) for r in rows[(page - 1) * MOVIE_PAGE:page * MOVIE_PAGE]],
                "page": page, "pages": pages, "total": len(rows), "folders": self._categories(db, everything, topic),
                "continue": [self._movie(db, chat, r) for _, r in sorted(resumed, key=lambda x: -x[0][1])],
                "categories": index.categories(db, topic),
                "posters_missing": any(not (self.posters / f"{r['msg_id']}.jpg").is_file() for r in everything),
                "posters_running": self._poster_worker is not None, "poster_error": self.poster_error}

    def _categories(self, db, everything: list, topic: int | None = None) -> list[dict]:
        """A folder for each movie category ('' = movies without one): how many it has, and up to 4 posters for its cover."""
        folders = []
        for name in [c["name"] for c in index.categories(db, topic)] + [""]:
            inside = [r for r in everything if (f"|{name}|" in r["tags"] if name else not r["tags"])]
            if inside:
                folders.append({"name": name, "count": len(inside), "covers": [r["msg_id"] for r in inside
                                                                                if (self.posters / f"{r['msg_id']}.jpg").is_file()][:4]})
        return folders

    def _movie(self, db, chat: str, r) -> dict:
        mid, meta = r["msg_id"], self._meta(r["msg_id"])
        res = tools.resume_point(self.watch_later, self._url(chat, mid))
        return {**_item(r), "poster": (self.posters / f"{mid}.jpg").is_file(), "duration": meta.get("duration"),
                "size": pipeline.human(r["total"] or r["size"] or 0),
                "missing": bool(r["grp"]) and len(index.group(db, r)) != r["parts"],
                "resume": res[0] if res else None, "resumed_at": res[1] if res else None,
                "playing": self.player_msg == mid and self._playing()}

    def _url(self, chat: str, mid: int) -> str:
        return f"http://127.0.0.1:{self.stream.port}/{chat}/{mid}"  # fixed port: resume files stay valid

    def _meta(self, mid: int) -> dict:
        try:
            return json.loads((self.posters / f"{mid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _playing(self) -> bool:
        return self.player is not None and self.player.poll() is None

    def uploads_poll(self, _q=None) -> dict:
        return {"running": self._worker is not None,
                "jobs": [{**{k: j[k] for k in ("id", "name", "kind", "size", "state", "error", "kept", "remove_local")},
                          "pct": _pct(j), "part": j.get("part"), "migrate": bool(j.get("replaces"))}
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

    def login(self, body) -> dict:
        running = self.login_job and self.login_job.running
        if body.get("stop"):  # left the sign-in page: let go of the login file
            if running:
                self.login_job.p.kill()
                self.login_job.p.wait(10)
        elif not running:
            self.stream.stop()  # it would go on with a copy of the old sign-in
            self.login_job = Job(tools.login_qr())
        return {"ok": True}

    def login_console(self, _body) -> dict:
        tools.login_console()
        return {"ok": True}

    def key_new(self, _body) -> dict:
        """A new key, kept only in memory until one group of its recovery code is typed back from paper."""
        if crypt.status() != "off":
            raise ValueError("This PC already has a key. To use another, enter its recovery code.")
        self._new_key = (secrets.token_bytes(32), secrets.randbelow(14))
        return {"code": crypt.code_of(self._new_key[0]), "ask": self._new_key[1] + 1}

    def key_confirm(self, body) -> dict:
        if self._new_key is None:
            raise ValueError("Start again: Turn on encryption.")
        key, ask = self._new_key
        if crypt.letters(str(body.get("group", ""))) != crypt.code_of(key).split("-")[ask]:
            raise ValueError(f"That isn't group {ask + 1}. Check your paper: the code must be written down exactly.")
        crypt.save_key(key)
        self._new_key = None
        return {"ok": True}

    def key_restore(self, body) -> dict:
        crypt.save_key(crypt.key_of(str(body.get("code", ""))))
        self._new_key = None
        return {"ok": True}

    def save_group(self, body) -> dict:
        """First setup: the group, and which of its topics go in the Library, each with Stream on or off."""
        chat, picked = body.get("chat"), body.get("folders")
        group = next((g for g in tools.groups() if g["id"] == chat), None)
        title = {t["id"]: t["title"] for t in group["topics"]} if group else {}
        if (not isinstance(picked, list) or not picked or len(picked) > 100
                or not all(isinstance(f, dict) and _tid(f.get("topic")) and f["topic"] in title
                           and isinstance(f.get("stream"), bool) for f in picked)
                or len({f["topic"] for f in picked}) != len(picked)):
            raise ValueError("Pick your group, then tick at least one of its topics.")
        config.save(chat, [{"topic": f["topic"], "name": title[f["topic"]], "stream": f["stream"]} for f in picked])
        return {"ok": True}

    # --- the Library: each folder is a topic of the group, made in the Telegram app ----------------

    def library(self, _q=None) -> dict:
        """The Library's folders and what's in each, from this PC's catalog (no wait for Telegram)."""
        sizes = index.by_topic(self._db())
        return {"folders": [{**f, "files": n["n"], "size": pipeline.human(n["bytes"])} for f in config.load()["folders"]
                            for n in [sizes.get(f["topic"], {"n": 0, "bytes": 0})]]}

    def _group(self, cfg: dict) -> dict:
        """The group as Telegram has it now (its folder names followed, see _follow_names)."""
        groups = tools.groups()
        group = next((g for g in groups if str(g["id"]) == cfg["tg_chat"]), None)
        if group is None:
            raise ValueError("osc can't see your group. Check in the Telegram app that you're still in it.")
        self._follow_names(cfg, groups)
        return group

    @staticmethod
    def _follow_names(cfg: dict, groups: list[dict]) -> bool:
        """Each folder is named as its topic is in Telegram: renamed in the Telegram app, or still called
        'Documents' / 'Movies' from an osc 0.10 settings file. True if a name changed."""
        group = next((g for g in groups if str(g["id"]) == cfg["tg_chat"]), None)
        title = {t["id"]: config.clean_name(t["title"], t["id"]) for t in (group or {}).get("topics", [])}
        renamed = [{**f, "name": title.get(f["topic"], f["name"])} for f in cfg["folders"]]
        if renamed == cfg["folders"]:
            return False
        config.save(cfg["tg_chat"], renamed)
        return True

    def library_topics(self, _q=None) -> dict:
        """The group's topics that aren't in the Library yet, for 'Add to Library'."""
        cfg = config.load()
        group = self._group(cfg)
        have = {f["topic"] for f in cfg["folders"]}
        return {"group": group["name"], "topics": [{"id": t["id"], "title": t["title"]} for t in group["topics"]
                                                   if t["id"] not in have]}

    def library_add(self, body) -> dict:
        topic, stream = body.get("topic"), body.get("stream", False)
        if not _tid(topic) or not isinstance(stream, bool):
            raise ValueError("Bad request.")
        t = next((t for t in self._group(config.load())["topics"] if t["id"] == topic), None)
        if t is None:
            raise ValueError("That topic isn't in your group any more. Press Check again.")
        cfg = config.load()  # after _group, which may have renamed folders
        if config.folder(cfg, topic):
            raise ValueError(f"{t['title']} is already in the Library.")
        config.save(cfg["tg_chat"], [*cfg["folders"], {"topic": topic, "name": t["title"], "stream": stream}])
        return self._caught_up()

    def library_remove(self, body) -> dict:
        """Out of the Library on this PC only: the topic and its files stay in Telegram, and it can be added back."""
        cfg = config.load()
        f = config.folder(cfg, body.get("topic")) if _tid(body.get("topic")) else None
        if f is None:
            raise ValueError("That folder isn't in the Library any more.")
        if len(cfg["folders"]) == 1:
            raise ValueError("The Library needs at least one folder. Add another one first.")
        left = [x for x in cfg["folders"] if x is not f]
        config.save(cfg["tg_chat"], left)
        index.keep_topics(self._db(), [x["topic"] for x in left])
        return {"ok": True}

    def library_stream(self, body) -> dict:
        """Stream on: the folder's videos play without downloading, as movies and series. Only videos can stream,
        so a folder that holds documents, photos or encrypted files keeps Stream off (osc can't move files between
        topics: each one stays in the topic it was uploaded to)."""
        cfg, on = config.load(), body.get("stream")
        f = config.folder(cfg, body.get("topic")) if _tid(body.get("topic")) else None
        if f is None or not isinstance(on, bool):
            raise ValueError("That folder isn't in the Library any more.")
        if on and not f["stream"]:
            stuck = [r for r in self._db().execute("select * from items where topic = ?", (f["topic"],))
                     if r["kind"] == "photo" or r["enc"] or Path(r["name"]).suffix.lower() not in pipeline.VIDEO]
            if stuck:
                raise ValueError(f"Only videos can stream, and {f['name']} has {len(stuck)} other "
                                 f"{'file' if len(stuck) == 1 else 'files'} (documents, photos or encrypted files). "
                                 "Keep this folder for files, and make a new topic in the Telegram app for videos.")
        config.save(cfg["tg_chat"], [{**x, "stream": on} if x is f else x for x in cfg["folders"]])
        return self._caught_up()

    def _caught_up(self) -> dict:
        """After a Library change: read the folders again, so the pages show the change right away."""
        try:
            self.refresh({"force": 1})
        except tools.ToolError:
            return {"ok": True, "later": True}  # saved; the list catches up on the next refresh
        return {"ok": True}

    def refresh(self, body=None) -> dict:
        """Re-read both topics from Telegram into the catalog. Callers that arrive mid-refresh share its result."""
        with self._refreshing:
            if not (body or {}).get("force") and self.refreshed and time.time() - self.refreshed < 5:
                return {"ok": True}
            pipeline.refresh(self._db(), config.load(), wait=20)
            self.refreshed = time.time()
            if (body or {}).get("force"):  # the person pressed Refresh: try the previews that failed again
                self._thumb_failed = set()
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
        self._enqueue(jobs, "path")
        return {"ok": True}

    def encrypt_existing(self, _body) -> dict:
        """Every document Telegram can still read, replaced by an encrypted copy (one at a time, see _reencrypt).
        The jobs share the upload queue, so the Uploads panel shows their progress."""
        key, jobs = self._key(), []
        for r in index.plain_docs(self._db()):
            cap = crypt.hide(key, pipeline.caption(r["kind"], r["name"], r["folder"], taken=r["taken"] or 0))
            long = pipeline.too_long(cap)
            jobs.append({"id": secrets.token_hex(4), "path": None, "name": r["name"], "kind": r["kind"], "caption": cap,
                         "bytes": r["size"] or 1, "size": pipeline.human(r["size"] or 0), "mtime_ns": None,
                         "remove_local": False, "state": "failed" if long else "waiting", "kept": None, "msg_id": None,
                         "error": "the folder and name are too long to encrypt. Move it to a shorter folder." if long
                         else None, "enc": True, "replaces": r["msg_id"], "topic": r["topic"]})
        self._enqueue(jobs, "replaces")
        return {"queued": len(jobs)}

    def _enqueue(self, jobs: list[dict], same: str) -> None:
        """Queue jobs, except one already waiting or running for the same `same` (path, or document replaced)."""
        with self._queue:
            busy = {j.get(same) for j in self.uploads if j["state"] not in ("done", "failed", "cancelled")}
            self.uploads += [j for j in jobs if j[same] not in busy]
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, daemon=True)
                self._worker.start()

    def _reencrypt(self, cfg: dict, job: dict) -> None:
        """One readable document -> an encrypted copy. The readable one is deleted from Telegram only after the
        encrypted copy was downloaded back from Telegram and decrypted to the very same bytes. A retry after any
        failure finds the encrypted copy already there (pipeline.upload) instead of sending it twice."""
        chat, old, db = cfg["tg_chat"], job["replaces"], self._db()
        row = index.get(db, old)
        if row is None or row["enc"]:
            return  # deleted meanwhile, or already encrypted
        tmp = LOCAL / "temp" / f"reencrypt-{old}"
        try:
            job["state"] = "downloading"
            plain = tools.download(chat, old, row["name"], tmp)
            st = plain.stat()
            if row["size"] is not None and st.st_size != row["size"]:
                raise pipeline.UploadError("the download didn't match Telegram's size. The readable copy was kept.")
            job.update(path=str(plain), bytes=st.st_size, mtime_ns=st.st_mtime_ns)
            pipeline.upload(cfg, job)
            job["state"] = "verifying"
            back = self._fetch({"enc": 1, "msg_id": job["msg_id"], "name": "check"}, tmp / "check")
            if _sha256(back) != _sha256(plain):
                raise pipeline.UploadError("the encrypted copy didn't open back to the same file. The readable copy "
                                           "was kept.")
            job["state"] = "replacing"
            self.delete({"ids": [old]})  # the one door for Telegram deletes: only catalog messages
        finally:
            tools.remove_own(tmp)

    def clear_uploads(self, _body) -> dict:
        with self._queue:
            self.uploads = [j for j in self.uploads if j["state"] not in ("done", "failed", "cancelled")]
        return {"ok": True}

    def _work(self):
        while True:
            with self._queue:
                job = next((j for j in self.uploads if j["state"] == "waiting"), None)
                if job:
                    job["state"] = "checking"
            if job is None:
                try:  # refresh before saying "finished", so the lists already show the new files
                    self.refresh({"force": 1})
                except Exception:  # noqa: BLE001 - the list catches up on the next refresh; this thread must go on
                    _log_error()
                with self._queue:
                    if not any(j["state"] == "waiting" for j in self.uploads):
                        self._worker = None
                        return
                continue
            try:
                cfg = config.load()  # for each file: the Library may have changed since the last one
                self._reencrypt(cfg, job) if job.get("replaces") else pipeline.upload(cfg, job)
                job["state"] = "done"
            except Exception as e:  # noqa: BLE001 - one file's trouble must not leave the rest waiting forever
                known = isinstance(e, (pipeline.UploadError, tools.ToolError, config.ConfigError, OSError, ValueError))
                if not known:
                    _log_error()
                lines = str(e).strip().splitlines() if known else []
                job["error"] = lines[-1].strip() if lines else WENT_WRONG
                job["state"] = "failed"

    def delete(self, body) -> dict:
        """Delete from Telegram: listed files (ids), or a documents folder with its subfolders. Only messages that
        are in osc's catalog can be deleted, so topics and other messages in the group are never touched."""
        db = self._db()
        if "folder" in body:
            folder = pipeline.clean_folder(str(body["folder"]))
            if not folder:  # '' or something like '..' would mean every top-level document
                raise ValueError("Choose a folder to delete.")
            rows = index.in_folder(db, folder, _topic_q(body, stream=False))
        else:
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise ValueError("Choose files to delete.")
            rows = [r for r in (index.get(db, i) for i in dict.fromkeys(ids)) if r is not None]
            if len(rows) != len(set(ids)):
                raise ValueError("Some of these files aren't in the list any more. Press ⋯, then Refresh.")
            rows = [p for r in rows for p in index.group(db, r)]  # a movie in parts goes with all its parts
        if not rows:
            raise ValueError("Nothing to delete.")
        tools.delete_messages(config.load()["tg_chat"], [r["msg_id"] for r in rows])
        index.forget(db, [r["msg_id"] for r in rows])
        for r in rows:
            for f in (self.posters / f"{r['msg_id']}.jpg", self.posters / f"{r['msg_id']}.json",
                      self.thumbs / f"{r['msg_id']}.jpg"):
                tools.remove_own(f)
        return {"deleted": len(rows)}

    def move(self, body) -> dict:
        """Move listed documents to another folder, or listed movies to another category, by editing their
        captions on Telegram. Only catalog items, and folder/category names pass the same cleaning as uploads."""
        db = self._db()
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise ValueError("Choose what to move.")
        rows = [r for r in (index.get(db, i) for i in dict.fromkeys(ids)) if r is not None]
        if len(rows) != len(set(ids)):
            raise ValueError("Some of these aren't in the list any more. Press ⋯, then Refresh.")
        rows = [p for r in rows for p in index.group(db, r)]  # a movie in parts moves with all its parts
        if "folder" in body or body.get("to") == "photos":  # a photo moved to a folder becomes a document again
            photos = "folder" not in body
            if any(r["kind"] not in ("doc", "photo") for r in rows):
                raise ValueError("Only documents and photos go into folders.")
            if photos and any(Path(r["name"]).suffix.lower() not in pipeline.IMAGE for r in rows):
                raise ValueError("Only pictures go to Photos.")
            if any(_unread(r) for r in rows):
                raise ValueError("osc can't read this document's name, and moving it would lose the name for good. Press ⋯, then "
                                 "Refresh; if it's still locked, it was encrypted with another recovery code.")
            folder = pipeline.clean_folder(str(body.get("folder", "")))
            key = self._key() if any(r["enc"] for r in rows) else None  # an encrypted name stays encrypted
            caps = {r["msg_id"]: crypt.hide(key, c) if r["enc"] else c for r in rows
                    for c in [pipeline.caption("photo", r["name"], taken=r["taken"] or r["date"] or 0) if photos
                              else pipeline.caption("doc", r["name"], folder)]}
        elif "category" in body:
            if any(r["kind"] != "movie" for r in rows):
                raise ValueError("Only movies have categories.")
            cat = pipeline.clean_category(body["category"])
            caps = {r["msg_id"]: pipeline.caption("movie", r["name"], title=r["title"] or r["name"], year=r["year"],
                                                  tags=(cat,) if cat else ())
                    + (pipeline.part_line(r["part"], r["parts"], r["grp"], r["total"]) if r["grp"] else "")
                    for r in rows}
        elif isinstance(body.get("series"), dict):  # Edit details: show, season, and (for one episode) its number
            spec = body["series"]
            if any(r["kind"] != "series" for r in rows):
                raise ValueError("Only series episodes have a show and season.")
            if "episode" in spec and len(set(ids)) > 1:
                raise ValueError("Change episode numbers one episode at a time.")
            caps = {}
            for r in rows:
                show, season, episode = _episode_fields(spec, (r["title"], r["season"], r["episode"]))
                caps[r["msg_id"]] = (pipeline.caption("series", r["name"], title=show, season=season, episode=episode)
                                     + (pipeline.part_line(r["part"], r["parts"], r["grp"], r["total"]) if r["grp"] else ""))
        else:
            raise ValueError("Choose where to move them.")
        long = next((r["name"] for r in rows if pipeline.too_long(caps[r["msg_id"]])), None)
        if long:  # before the first edit, so nothing is half moved
            raise ValueError(f"{long}: the folder and name are too long for Telegram. Nothing was moved.")
        moved = []
        try:
            tools.edit_captions(config.load()["tg_chat"], caps, moved.append)
        finally:
            if moved:  # the catalog follows the captions, even after a partial move
                with contextlib.suppress(tools.ToolError):  # else the next refresh catches up
                    self.refresh({"force": 1})
        return {"moved": len(moved)}

    @staticmethod
    def _key() -> bytes:
        """This PC's key, for an encrypted document. Raises (with what to do) if it isn't here."""
        key = crypt.load_key()
        if key is None:
            raise ValueError("This document is encrypted and this PC has no key. Settings → Encryption → I have a code.")
        return key

    def _fetch(self, row, folder: Path | None = None) -> Path:
        """Save a document to `folder` (default: Downloads) under its name; an encrypted one is decrypted on the way."""
        chat = config.load()["tg_chat"]
        if not row["enc"]:
            return tools.download(chat, row["msg_id"], row["name"], folder)
        key, tmp = self._key(), LOCAL / "temp" / f"sealed-{row['msg_id']}"
        try:
            sealed = tools.download(chat, row["msg_id"], "sealed.osc", tmp)
            folder = folder or tools.downloads_dir()
            folder.mkdir(parents=True, exist_ok=True)
            crypt.decrypt_file(key, sealed, tmp / "plain")  # all or nothing: a damaged file never reaches `folder`
            target = tools.free_path(folder, tools.safe_name(row["name"], f"telegram-{row['msg_id']}"))
            shutil.move(tmp / "plain", target)
        finally:
            tools.remove_own(tmp)
        return target

    def _viewable(self, mid) -> tuple:
        row = index.get(self._db(), mid) if isinstance(mid, int) and not isinstance(mid, bool) else None
        if row is None:
            raise ValueError("That file isn't in the list any more. Press ⋯, then Refresh.")
        return row, VIEW.get(Path(row["name"]).suffix.lower().lstrip("."))

    def _parts(self, row) -> list[tuple[int, int]]:
        """(msg_id, size) of every message that makes up this file, in order. Raises if a part is missing."""
        rows = index.group(self._db(), row)
        if row["grp"] and [r["part"] for r in rows] != list(range(1, row["parts"] + 1)):
            have = {r["part"] for r in rows}
            gone = next(k for k in range(1, row["parts"] + 1) if k not in have)
            raise ValueError(f"Part {gone} of {row['parts']} of this movie is missing on Telegram, so it can't play.")
        if any(r["size"] is None for r in rows):
            raise ValueError("Telegram didn't report this file's size, so it can't stream. Use Download.")
        return [(r["msg_id"], r["size"]) for r in rows]

    def view(self, body) -> dict:
        """Start the stream for a file shown inside the window; the page then loads /view/<id>."""
        row, kind = self._viewable(body.get("id"))
        if not kind:
            raise ValueError("This kind of file opens in its own app. Use Open.")
        if self._playing():
            raise ValueError("A movie is playing. Close the player first, then open this file.")
        if row["enc"]:
            self._key()
        self.viewing = True
        self.stream.ensure(config.load()["tg_chat"], self._parts(row))
        return {"ok": True, "kind": kind[0]}

    def photo_file(self, mid) -> tuple[Path, str]:
        """A photo to show full size, decrypted into osc's temporary folder (removed when osc closes) and kept there
        for the session. One the window can't show (HEIC, TIFF...) becomes a JPEG of it."""
        row = index.get(self._db(), mid) if isinstance(mid, int) else None
        if row is None or row["kind"] != "photo":
            raise ValueError("That photo isn't in the list any more. Press ⋯, then Refresh.")
        view, ctype = VIEW.get(Path(row["name"]).suffix.lower().lstrip("."), (None, "image/jpeg"))
        folder = LOCAL / "temp" / "photos" / str(mid)
        out = folder / "photo"
        with self._photo_lock:  # ponytail: one photo at a time; the viewer asks for two at most (shown, next)
            if not out.is_file():
                try:
                    src = self._fetch(row, folder / "src")
                    if view == "img":
                        shutil.move(src, out)
                    else:
                        tools.to_jpeg(src, out, 2560, fill=False)
                finally:
                    tools.remove_own(folder / "src")
        return out, ctype if view == "img" else "image/jpeg"

    def view_close(self, _body) -> dict:
        self.viewing = False
        if not self._playing():
            self.stream.stop()
        return {"ok": True}

    def posters_start(self, _body=None) -> dict:
        """Make missing posters (movies and episodes) in the background, one at a time (the stream serves one movie)."""
        with self._queue:
            if self._poster_worker is None:
                self._poster_worker = threading.Thread(target=self._make_posters, daemon=True)
                self._poster_worker.start()
        return {"ok": True}

    def _make_posters(self):
        try:
            chat = config.load()["tg_chat"]
            while True:
                missing = [r for r in [*index.movies(self._db(), ""), *index.episodes(self._db())]
                           if r["msg_id"] not in self._poster_failed and not (self.posters / f"{r['msg_id']}.jpg").is_file()]
                if not missing:
                    break
                if self._playing() or self.viewing:  # the stream is in use: wait for it
                    time.sleep(2)
                    continue
                mid = missing[0]["msg_id"]
                try:
                    self.stream.ensure(chat, self._parts(missing[0]))
                    duration = tools.grab_poster(self._url(chat, mid), self.posters / f"{mid}.jpg")
                    (self.posters / f"{mid}.json").write_text(json.dumps({"duration": duration}), encoding="utf-8")
                    self.poster_error = None
                except (tools.ToolError, OSError, subprocess.TimeoutExpired, ValueError) as e:
                    if not (self._playing() or self.viewing):  # taken over by playback: just try again later
                        self._poster_failed.add(mid)  # don't retry in a loop; the next start tries again
                        self.poster_error = str(e).splitlines()[-1].strip()
            # ponytail: a viewer opening right here could lose its stream; add a stream owner if that ever bites
            if not (self._playing() or self.viewing):
                self.stream.stop()
        except config.ConfigError:
            pass
        finally:
            self._poster_worker = None

    def thumbs_start(self, body=None) -> dict:
        """Make missing thumbnails in the background: of the photos, or (ids) of these documents."""
        ids = (body or {}).get("ids")
        if ids is not None and (not isinstance(ids, list) or len(ids) > index.PAGE or any(type(i) is not int for i in ids)):
            raise ValueError("Which documents?")
        with self._queue:
            self._thumb_ids = ids  # what's on screen now: the worker leaves the rest of the last page
            if self._thumb_worker is None:
                self._thumb_worker = threading.Thread(target=self._make_thumbs, daemon=True)
                self._thumb_worker.start()
        return {"ok": True}

    def _thumbless(self, ids: list[int] | None = None) -> list:
        """Photos, or the documents in ids that can have a preview, with none yet that this PC can open (an encrypted
        one needs the key)."""
        db, keyed = self._db(), crypt.status() == "on"
        rows = index.photos(db) if ids is None else [r for r in (index.get(db, i) for i in ids)
                                                     if r is not None and r["kind"] == "doc" and pipeline.previewable(r["name"], r["size"] or 0)]
        return [r for r in rows if r["msg_id"] not in self._thumb_failed and (keyed or not r["enc"])
                and not (self.thumbs / f"{r['msg_id']}.jpg").is_file()]

    def _make_thumbs(self):
        """Pictures of photos and documents uploaded from another PC (or before osc made thumbnails). One tdl brings the
        whole page over one connection, on its own copy of the sign-in: uploads and opening a file don't wait for it,
        nor it for them."""
        tmp = LOCAL / "temp" / "previews"
        try:
            chat = config.load()["tg_chat"]
            while not self._closing:
                ids = self._thumb_ids
                rows = {r["msg_id"]: r for r in sorted(self._thumbless(ids)[:index.PAGE], key=lambda r: r["size"] or 0)}
                if not rows:
                    break
                tools.remove_own(tmp)
                tmp.mkdir(parents=True)
                try:
                    tools.copy_login(self._thumb_login)
                    proc = tools.download_all(chat, list(rows), tmp, self._thumb_login)
                except tools.ToolError:  # an upload has the sign-in right now: the page asks again in a moment
                    break
                except OSError:  # not signed in
                    self._thumb_failed |= rows.keys()
                    break
                left = self._draw_landed(proc, rows, tmp, ids)
                if left and (len(left) == len(rows) or not proc.returncode):  # none came, or tdl skipped these
                    self._thumb_failed |= left  # don't retry in a loop; Refresh or the next start tries again
        except config.ConfigError:
            pass
        finally:
            tools.remove_own(tmp)
            tools.remove_own(self._thumb_login)
            self._thumb_worker = None

    def _draw_landed(self, proc: subprocess.Popen, rows: dict, tmp: Path, ids: list[int] | None) -> set[int]:
        """Draw each file as soon as it's whole. Returns those that never came; none when the person went to another
        page (or closed osc), which stops the download. So does STALL seconds of nothing arriving."""
        left, seen, since = set(rows), None, time.monotonic()
        while left:
            ended = proc.poll() is not None  # asked before looking, so what landed last is still drawn
            for mid in [m for m in rows if m in left and (tmp / str(m)).is_file()]:
                if self._closing or self._thumb_ids != ids:
                    break
                left.discard(mid)
                self._draw(rows[mid], tmp / str(mid))
            if self._closing or self._thumb_ids != ids:
                left = set()
            elif ended:
                break
            else:
                try:
                    now = len(left), [(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in tmp.glob("*.tmp")]
                except OSError:
                    continue  # renamed just now: it's whole
                if now != seen:
                    seen, since = now, time.monotonic()
                elif time.monotonic() - since > STALL:
                    break
                time.sleep(0.1)
        proc.kill()  # nothing more to come from it (no effect if it ended by itself); its login copy goes next
        proc.wait()
        return left

    def _draw(self, row, got: Path) -> None:
        plain = got.with_name(f"{got.name}-plain{Path(row['name']).suffix.lower()}")
        try:
            if row["enc"]:
                crypt.decrypt_file(self._key(), got, plain)
            else:
                got.rename(plain)
            pipeline.preview(plain, self.thumbs / f"{row['msg_id']}.jpg")
        except (ValueError, tools.ToolError, OSError, crypt.CryptError):
            self._thumb_failed.add(row["msg_id"])
        finally:
            tools.remove_own(plain)
            tools.remove_own(got)

    def play(self, body) -> dict:
        """Stream a movie into mpv's window. One at a time; resume points are mpv's own (osc picks the folder)."""
        mid = body.get("id")
        row = index.get(self._db(), mid) if isinstance(mid, int) and not isinstance(mid, bool) else None
        if row is None or row["kind"] not in ("movie", "series"):
            raise ValueError("That movie isn't in the list any more. Press ⋯, then Refresh.")
        if self._playing():
            raise ValueError("A movie is already playing. Close the player first.")
        self.viewing, self.up_next = False, None
        chat = config.load()["tg_chat"]
        self.stream.ensure(chat, self._parts(row))
        title = (f"{row['title']} {_se(row)}" if row["kind"] == "series" else
                 f"{row['title']} ({row['year']})" if row["year"] else (row["title"] or row["name"]))
        url = self._url(chat, mid)
        try:
            self.player, self.player_msg = tools.play(url, title, self.watch_later), mid
        except (tools.ToolError, OSError):
            self.stream.stop()  # nobody is watching
            raise
        threading.Thread(target=self._after_play, args=(self.player, row, url, time.time()), daemon=True).start()
        return {"ok": True}

    def _after_play(self, proc: subprocess.Popen, row, url: str, started: float):
        proc.wait()
        if self.player is proc:
            self.player_msg = None
            # mpv deletes its resume point when a file plays to the end (and writes one on any other quit), so a
            # clean exit with none left, after more than a glance, means finished (checked on a real stream: a quit
            # 2 s into playback keeps start=2.04). ponytail: a stream still loading after 30 s and then closed also
            # leaves none, so it would count as watched; ask mpv for time-pos over its IPC pipe if that ever bites.
            if proc.returncode == 0 and time.time() - started >= 30 and tools.resume_point(self.watch_later, url) is None:
                self._mark_watched(row["msg_id"])
                nxt = self._next_episode(row) if row["kind"] == "series" else None
                if nxt:
                    self.up_next = {"finished": _se(row), "id": nxt["msg_id"], "label": _se(nxt), "show": nxt["title"]}
            if not self.viewing:
                self.stream.stop()

    def _watched(self) -> set[int]:
        try:
            return set(json.loads((LOCAL / "watched.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return set()

    def _mark_watched(self, mid: int) -> None:
        """Watched to the end, on this PC (like mpv's resume points)."""
        LOCAL.mkdir(parents=True, exist_ok=True)
        (LOCAL / "watched.json").write_text(json.dumps(sorted(self._watched() | {mid})), encoding="utf-8")

    def _next_episode(self, row):
        eps = index.episodes(self._db(), row["title"], topic=row["topic"])
        at = next((i for i, r in enumerate(eps) if r["msg_id"] == row["msg_id"]), None)
        return eps[at + 1] if at is not None and at + 1 < len(eps) else None

    def upnext_clear(self, _body=None) -> dict:
        self.up_next = None
        return {"ok": True}

    def series(self, q) -> dict:
        """Without show: one entry per show (episode count, seasons, size, cover, what's next). With show: its
        episodes in order with resume points and watched marks, and the episode 'Continue' should play."""
        db, chat = self._db(), config.load()["tg_chat"]
        watched, show, topic = self._watched(), q.get("show"), _topic_q(q, stream=True)
        base = {"up_next": self.up_next, "posters_running": self._poster_worker is not None,
                "posters_missing": any(not (self.posters / f"{r['msg_id']}.jpg").is_file()
                                       for r in index.episodes(db, topic=topic))}
        if show is None:
            shows: dict[tuple, list] = {}
            for r in index.episodes(db, None, str(q.get("q", "")).strip()[:100], topic):
                shows.setdefault((r["topic"], r["title"]), []).append(r)
            out = []
            for (folder, name), rows in sorted(shows.items(), key=lambda x: x[0][1].lower()):
                eps = [self._episode(db, chat, r, watched) for r in rows]
                cover = next((e["id"] for e in eps if e["poster"]), None)
                cont = _continue(eps)
                out.append({"name": name, "topic": folder, "count": len(eps), "seasons": len({e["season"] for e in eps}), "cover": cover,
                            "size": pipeline.human(sum(r["total"] or r["size"] or 0 for r in rows)),
                            "next": {**cont, "episode": next(e for e in eps if e["id"] == cont["id"])}, "playing": any(e["playing"] for e in eps)})
            return {**base, "shows": out}
        eps = [self._episode(db, chat, r, watched) for r in index.episodes(db, str(show), topic=topic)]
        return {**base, "show": str(show), "episodes": eps, "seasons": sorted({e["season"] for e in eps}),
                "continue": _continue(eps),
                "shows": sorted({r["title"] for r in index.episodes(db, topic=topic)}, key=str.lower)}

    def _episode(self, db, chat: str, r, watched: set[int]) -> dict:
        return {**self._movie(db, chat, r), "season": r["season"], "episode": r["episode"], "label": _se(r),
                "watched": r["msg_id"] in watched}

    def open_copy(self, body) -> dict:
        """Word, PowerPoint and the rest: a temporary copy opened in its Windows app; osc removes it later."""
        row, _ = self._viewable(body.get("id"))
        path = self._fetch(row, LOCAL / "temp" / str(row["msg_id"]))
        tools.open_with_default_app(path)
        return {"ok": True, "name": path.name}

    def download(self, body) -> dict:
        mid = body.get("id")
        row = index.get(self._db(), mid) if isinstance(mid, int) else None
        if row is None:
            raise ValueError("That file isn't in the list any more. Press ⋯, then Refresh.")
        if row["grp"]:  # part 1 alone would be a broken file
            raise ValueError("Movies stored in parts can't be downloaded yet. Play them in osc.")
        path = self._fetch(row)
        return {"path": str(path), "name": path.name}

    def reveal(self, body) -> dict:
        path = Path(str(body.get("path", "")))
        if path.parent != tools.downloads_dir() or not path.is_file():  # only what osc just saved
            raise ValueError("That file isn't in your Downloads folder any more.")
        tools.show_in_folder(path)
        return {"ok": True}

    def stop(self):
        """Window closed: stop logging in and streaming; cancel queued uploads but let the current one finish.
        A movie that's playing keeps playing until its player closes (the stream must stay up for it)."""
        if self.login_job and self.login_job.running:
            self.login_job.p.kill()
        if self._playing():
            self.player.wait()
        self.stream.close()
        self._closing = True
        if thumbs := self._thumb_worker:
            thumbs.join(10)
        with self._queue:
            for j in self.uploads:
                if j["state"] == "waiting":
                    j["state"] = "cancelled"
            worker = self._worker
        if worker:
            worker.join()
        tools.remove_own(LOCAL / "temp")  # last: the job above works there. A copy still open in Word stays; the
        # next start removes it


WENT_WRONG = r"Something went wrong. Details: %LOCALAPPDATA%\osc\app-error.log"


def _log_error() -> None:
    """The exception being handled, for a report. Only the last one is kept."""
    with contextlib.suppress(OSError):
        LOCAL.mkdir(parents=True, exist_ok=True)
        (LOCAL / "app-error.log").write_text(traceback.format_exc(), encoding="utf-8")


def _tid(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _topic_q(q: dict, stream: bool) -> int | None:
    """Trust boundary: the Library folder a page asks about (a topic id), or None for every folder of that kind."""
    t = q.get("topic")
    if t is None or t == "":
        return None
    f = config.folder(config.load(), int(t)) if _tid(t) or (isinstance(t, str) and t.isdigit()) else None
    if f is None or f["stream"] != stream:
        raise ValueError("That folder isn't in the Library any more. Press ⋯, then Refresh.")
    return f["topic"]


def _int(v, default: int) -> int:
    try:
        return min(max(1, int(v)), 10**9)  # more than SQLite can count would be an error
    except (TypeError, ValueError):
        return default


def _item(r) -> dict:
    return {"id": r["msg_id"], "name": r["name"], "folder": r["folder"], "title": r["title"], "year": r["year"],
            "size": pipeline.human(r["size"] or 0), "ext": Path(r["name"]).suffix.lower().lstrip("."),
            "date": r["date"], "view": VIEW.get(Path(r["name"]).suffix.lower().lstrip("."), (None,))[0],
            "tags": [c for c in r["tags"].split("|") if c]}


def _unread(r) -> bool:
    """An encrypted document whose name this PC's key couldn't read (no key, or another one) at the last refresh."""
    return bool(r["enc"]) and r["name"] == pipeline.locked_name(r["msg_id"])


def _listed(r, keyless: bool) -> dict:
    """A file in a list (Documents, Home): its kind, and whether it's encrypted, or locked (keyless: no key here)."""
    return {**_item(r), "kind": r["kind"], "enc": bool(r["enc"]), "locked": bool(r["enc"]) and (keyless or _unread(r)),
            "label": _se(r) if r["kind"] == "series" else None}


def _sha256(path: Path) -> bytes:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def _pct(job) -> int:
    """How far one upload is, 0-100. While tdl sends, the bytes it has read of the file (capped at 99:
    Telegram still has to confirm)."""
    if job["state"] in ("confirming", "removing", "verifying", "replacing", "done"):
        return 100
    sending = job["state"] == "uploading" and job.get("pid")
    return min(99, (job.get("done", 0) + (tools.bytes_read(job["pid"]) if sending else 0)) * 100 // max(job["bytes"], 1))


def _se(r) -> str:
    return f"S{r['season']} E{r['episode']}"


def _continue(eps: list[dict]) -> dict | None:
    """What a show's Continue button plays: the episode last stopped midway; else the one after the last
    watched; else the first. All watched: start again."""
    if not eps:
        return None
    started = [e for e in eps if e["resume"] is not None]
    if started:
        e = max(started, key=lambda e: e["resumed_at"])
        return {"id": e["id"], "label": f"Continue {e['label']}"}
    last = max((i for i, e in enumerate(eps) if e["watched"]), default=None)
    if last is None:
        return {"id": eps[0]["id"], "label": f"Play {eps[0]['label']}"}
    e = next((e for e in eps[last + 1:] if not e["watched"]), None)
    return {"id": e["id"], "label": f"Play {e['label']}"} if e else {"id": eps[0]["id"], "label": "Watch again from S1"}


def _episode_fields(f: dict, fallback: tuple[str, int, int]) -> tuple[str, int, int]:
    """Trust boundary: show, season and episode from the page; anything not sent keeps `fallback`'s value."""
    show = pipeline.clean_show(f["show"]) if "show" in f else fallback[0]
    if not show:
        raise ValueError("Give the show a name.")
    nums = []
    for key, default, top in (("season", fallback[1], 999), ("episode", fallback[2], 9999)):
        n = f.get(key, default)
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= top:
            raise ValueError(f"The {key} must be a whole number from 0 to {top}.")
        nums.append(n)
    return show, nums[0], nums[1]


def _job(f, remove_local: bool) -> dict:
    """Trust boundary: a file the page asks to upload. Only an existing, uploadable file gets a caption."""
    if not isinstance(f, dict):
        raise ValueError("Bad request.")  # noqa: TRY004 - ValueError is what maps to HTTP 400 here
    p = Path(str(f.get("path", "")))
    if not p.is_absolute() or not p.is_file():
        raise ValueError(f"{p.name or 'A file'} isn't on this PC any more. Choose it again.")
    st = p.stat()
    kind = f.get("kind")
    if not 0 < st.st_size <= (pipeline.TG_LIMIT if kind in ("doc", "photo") else 1 << 50):  # a big movie: in parts
        raise ValueError(f"{p.name} can't be uploaded: it's empty, or a document over 2 GB.")
    enc = False
    if kind in ("doc", "photo"):
        cap = (pipeline.caption("photo", p.name, taken=int(st.st_mtime)) if kind == "photo"  # the file's date is
               # kept, but the gallery goes by upload date (the owner's choice)
               else pipeline.caption("doc", p.name, pipeline.clean_folder(str(f.get("folder", "")))))
        key = crypt.load_key()  # raises if this PC's key can't be opened: never a plain upload by mistake
        if key:
            cap, enc = crypt.hide(key, cap), True
    elif kind == "movie":
        parsed_title, parsed_year = pipeline.parse_title(p.name)
        title = " ".join(str(f.get("title", "")).split())[:200] or parsed_title
        year = f.get("year", parsed_year)  # not sent: from the name; sent empty: the person cleared it
        year = year if isinstance(year, int) and not isinstance(year, bool) and 1880 <= year <= 2100 else None
        cat = pipeline.clean_category(f.get("category"))
        cap = pipeline.caption("movie", p.name, title=title, year=year, tags=(cat,) if cat else ())
    elif kind == "series":
        show, season, episode = _episode_fields(f, pipeline.parse_episode(p.name))
        cap = pipeline.caption("series", p.name, title=show, season=season, episode=episode)
    else:
        raise ValueError("Choose Documents, Photos, Movies or Series for each file.")
    if pipeline.too_long(cap):
        raise ValueError(f"{p.name}: the folder and name are too long for Telegram. Use a shorter folder.")
    topic = config.topic_for(config.load(), kind, f.get("topic"))  # the folder picked, else the first that fits
    return {"id": secrets.token_hex(4), "path": str(p), "name": p.name, "kind": kind, "caption": cap, "topic": topic,
            "bytes": st.st_size, "size": pipeline.human(st.st_size), "mtime_ns": st.st_mtime_ns,
            "remove_local": remove_local, "state": "waiting", "error": None, "kept": None, "msg_id": None, "enc": enc}


GET = {"/api/state": App.state, "/api/home": App.home, "/api/checks": App.checks, "/api/account": App.account, "/api/login": App.login_poll,
       "/api/docs": App.docs, "/api/folders": App.folders, "/api/folder_count": App.folder_count, "/api/movies": App.movies, "/api/series": App.series, "/api/photos": App.photos, "/api/uploads": App.uploads_poll,
       "/api/library": App.library, "/api/library/topics": App.library_topics}
POST = {"/api/fix": App.fix, "/api/login": App.login, "/api/login_console": App.login_console,
        "/api/group": App.save_group, "/api/account": App.account, "/api/refresh": App.refresh, "/api/pick": App.pick,
        "/api/upload": App.upload, "/api/uploads/clear": App.clear_uploads, "/api/download": App.download,
        "/api/move": App.move, "/api/upnext/clear": App.upnext_clear, "/api/delete":App.delete, "/api/view": App.view, "/api/view/close": App.view_close,
        "/api/open": App.open_copy, "/api/play": App.play, "/api/posters": App.posters_start, "/api/thumbs": App.thumbs_start,
        "/api/reveal": App.reveal,
        "/api/key/new": App.key_new, "/api/key/confirm": App.key_confirm, "/api/key/restore": App.key_restore,
        "/api/encrypt_existing": App.encrypt_existing,
        "/api/library/add": App.library_add, "/api/library/remove": App.library_remove,
        "/api/library/stream": App.library_stream}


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

    def _send(self, code: int, body: bytes, ctype="application/json", keep=False):
        """keep: a picture that never changes for its message id (until it's deleted), so the window may cache it."""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400" if keep else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")  # the type above, never a guess from the bytes
        self.send_header("Referrer-Policy", "no-referrer")  # the token is in the page URL
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(body)

    def _route(self, table: dict):
        url = urllib.parse.urlsplit(self.path)
        self.server.last_request = time.time()
        if not self._allowed(url.query):
            return self._send(403, b'{"error": "forbidden"}')
        if self.command == "GET" and url.path == "/":
            return self._send(200, UI.read_bytes(), "text/html; charset=utf-8")
        if self.command == "GET" and url.path.startswith("/view/"):
            return self._relay(url.path.removeprefix("/view/"))
        for prefix, folder in (("/poster/", self.server.app.posters), ("/thumb/", self.server.app.thumbs)):
            if self.command == "GET" and url.path.startswith(prefix):
                mid = url.path.removeprefix(prefix).removesuffix(".jpg")
                f = folder / f"{mid}.jpg" if mid.isdigit() else None
                if f and f.is_file():
                    return self._send(200, f.read_bytes(), "image/jpeg", keep=True)
                return self._send(404, b'{"error": "no picture"}')
        if self.command == "GET" and url.path.startswith("/photo/"):
            mid = url.path.removeprefix("/photo/")
            try:
                f, ctype = self.server.app.photo_file(int(mid) if mid.isdigit() else None)
            except (ValueError, tools.ToolError, OSError, config.ConfigError, crypt.CryptError):
                return self._send(404, b'{"error": "This photo can\'t be shown."}')
            return self._send(200, f.read_bytes(), ctype, keep=True)
        fn = table.get(url.path)
        if not fn:
            return self._send(404, b'{"error": "not found"}')
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > (4 << 20 if url.path == "/api/upload" else 65536):  # 500 files with long paths are ~200 KB
                raise ValueError("Request too large.")
            body = (json.loads(self.rfile.read(n) or b"{}") if self.command == "POST" else
                    {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items() if k != "t"})
            if not isinstance(body, dict):
                raise ValueError("Bad request.")  # noqa: TRY004 - ValueError is what maps to HTTP 400 here
            self._send(200, json.dumps(fn(self.server.app, body)).encode())
        except (ValueError, config.ConfigError) as e:
            self._send(400, json.dumps({"error": str(e)}).encode())
        except tools.ToolError as e:
            self._send(502, json.dumps({"error": str(e).splitlines()[-1].strip()}).encode())
        except Exception:  # noqa: BLE001 - one bad request must not take the window down
            _log_error()
            self._send(500, json.dumps({"error": WENT_WRONG}).encode())

    def _relay(self, mid: str):
        """Pass tdl's stream through, marked inline with a type osc chose (tdl sends 'Content-Disposition:
        attachment', which would make the window download instead of show). tdl answers a closed range
        ('bytes=0-99') with headers and no body, while open ranges ('bytes=N-') work (D2 finding), so osc always
        asks tdl for an open range and sends the viewer exactly the bytes it asked for."""
        app = self.server.app
        try:
            row, kind = app._viewable(int(mid) if mid.isdigit() else None)
            if not kind:
                raise ValueError("not viewable")
            parts = app._parts(row)
            source, size = app.stream, sum(n for _, n in parts)
            if row["enc"]:  # decrypted chunk by chunk as the viewer asks: the plain file is never on disk
                source = types.SimpleNamespace(read=functools.partial(crypt.plain_range, app._key(), app.stream.read, size))
                size = crypt.plain_size(size)
            app.stream.ensure(config.load()["tg_chat"], parts)
        except (ValueError, tools.ToolError, OSError, config.ConfigError):
            return self._send(404, b'{"error": "This file can\'t be shown."}')
        _send_span(self, source, size, {
            "Content-Type": kind[1], "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",  # the type above, never a guess from the bytes
            "Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN"})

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
        tools.trim_profile(LOCAL / "edge-profile")  # files a late Edge helper still holds go next time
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
