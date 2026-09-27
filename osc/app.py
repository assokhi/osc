"""The osc window: pages from a 127.0.0.1 server shown in Edge app mode (docs/plan 08, 09).

Every request needs the per-launch token and Host 127.0.0.1:<port>. API calls carry the token in an
X-Token header: other sites can't add custom headers without a CORS preflight, which is never answered.
"""
import codecs
import contextlib
import ctypes
import email.utils
import http.server
import json
import msvcrt
import re
import secrets
import statistics
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from osc import config, index, pipeline, tools

LOCAL = tools.LOCAL  # machine-local: lock, Edge profile, stream login copy, temporary copies
RANGE = re.compile(r"bytes=(\d*)-(\d*)")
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
    """tdl's stream server for one message at a time, on a copy of the login (docs/plan 09, G-6/G-8)."""

    def __init__(self, port: int):
        self.port, self.proc, self.msg = port, None, None
        self.login = LOCAL / "stream-login"
        self._lock = threading.Lock()
        self._firewall_ok = False

    def ensure(self, chat: str, msg_id: int) -> None:
        with self._lock:
            if self.proc and self.proc.poll() is None and self.msg == msg_id:
                return
            self._stop()
            if not self._firewall_ok:  # the stream server listens on every network interface
                tdl = tools.tdl_exe()
                self._firewall_ok = bool(tdl) and tools.firewall_blocks(tdl)
                if not self._firewall_ok:
                    raise tools.ToolError("osc won't open files until the firewall rule is in place, or other devices "
                                          "on your Wi-Fi could reach them. Settings → Run checks → Fix.")
            if self._answers():
                tools.stop_orphan_streams(self.login.name)  # left over from a crash
            tools.copy_login(self.login)
            self.proc, self.msg = tools.serve(chat, msg_id, self.port, self.login), msg_id
            deadline = time.time() + 20
            while time.time() < deadline and self.proc.poll() is None:
                if self._answers():
                    return
                time.sleep(0.3)
            self._stop()
            raise tools.ToolError("Telegram's stream didn't start within 20 seconds. Try again, or use Download.")

    def _answers(self) -> bool:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=2).close()
            return True
        except OSError:
            return False

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = self.msg = None
        tools.remove_own(self.login)

    def stop(self):
        with self._lock:
            self._stop()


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
        self.posters, self.watch_later = LOCAL / "posters", LOCAL / "watch_later"
        self.player: subprocess.Popen | None = None
        self.player_msg: int | None = None
        self.viewing = False  # a document is open in the viewer: the poster worker waits
        self._poster_worker: threading.Thread | None = None
        self._poster_failed: set[int] = set()
        self.poster_error: str | None = None
        if self.stream.login.exists():  # osc didn't close properly last time: its stream may still be running
            tools.stop_orphan_streams(self.stream.login.name)
            tools.remove_own(self.stream.login)
        tools.remove_own(LOCAL / "temp")  # copies opened last time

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
        subs = [] if search else index.subfolders(db, folder)
        info = {f: index.folder_info(db, f) for f in subs}
        return {"folder": folder, "search": search, "page": page, "pages": max(1, -(-total // index.PAGE)),
                "total": total, "subfolders": subs, "items": [_item(r) for r in rows],
                "folder_info": {f: {"files": i["n"], "size": pipeline.human(i["bytes"]), "date": i["date"]}
                                for f, i in info.items()}}

    def folder_count(self, q) -> dict:
        folder = pipeline.clean_folder(str(q.get("folder", "")))
        return {"folder": folder, "count": len(index.in_folder(self._db(), folder)) if folder else 0}

    def folders(self, q=None) -> dict:
        """Top-level documents folders; with all=1, every folder path (the upload dialog's suggestions)."""
        return {"folders": (index.all_folders if (q or {}).get("all") else index.subfolders)(self._db(), "")}

    def movies(self, q) -> dict:
        """The shelf: each movie with its poster, length, resume point and whether it's playing now."""
        chat, out = config.load()["tg_chat"], []
        cat = q.get("category")
        cat = None if cat is None else pipeline.clean_category(cat)
        for r in index.movies(self._db(), str(q.get("q", "")).strip()[:100], cat):
            mid, meta = r["msg_id"], self._meta(r["msg_id"])
            res = tools.resume_point(self.watch_later, self._url(chat, mid))
            out.append({**_item(r), "poster": (self.posters / f"{mid}.jpg").is_file(), "duration": meta.get("duration"),
                        "resume": res[0] if res else None, "resumed_at": res[1] if res else None,
                        "playing": self.player_msg == mid and self._playing()})
        return {"items": out, "categories": index.categories(self._db()),
                "posters_running": self._poster_worker is not None, "poster_error": self.poster_error}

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
                          "pct": _pct(j)} for j in self.uploads]}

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
        for r in rows:
            for ext in ("jpg", "json"):
                tools.remove_own(self.posters / f"{r['msg_id']}.{ext}")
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
            raise ValueError("Some of these aren't in the list any more. Press Refresh.")
        if "folder" in body:
            if any(r["kind"] != "doc" for r in rows):
                raise ValueError("Only documents go into folders.")
            folder = pipeline.clean_folder(str(body["folder"]))
            caps = {r["msg_id"]: pipeline.caption("doc", r["name"], folder) for r in rows}
        elif "category" in body:
            if any(r["kind"] != "movie" for r in rows):
                raise ValueError("Only movies have categories.")
            cat = pipeline.clean_category(body["category"])
            caps = {r["msg_id"]: pipeline.caption("movie", r["name"], title=r["title"] or r["name"], year=r["year"],
                                                  tags=(cat,) if cat else ()) for r in rows}
        else:
            raise ValueError("Choose where to move them.")
        chat, moved = config.load()["tg_chat"], 0
        try:
            for mid, cap in caps.items():
                tools.edit_caption(chat, mid, cap)
                moved += 1
        finally:
            if moved:  # the catalog follows the captions, even after a partial move
                with contextlib.suppress(tools.ToolError):  # else the next refresh catches up
                    self.refresh({"force": 1})
        return {"moved": moved}

    def _viewable(self, mid) -> tuple:
        row = index.get(self._db(), mid) if isinstance(mid, int) and not isinstance(mid, bool) else None
        if row is None:
            raise ValueError("That file isn't in the list any more. Press Refresh.")
        return row, VIEW.get(Path(row["name"]).suffix.lower().lstrip("."))

    def view(self, body) -> dict:
        """Start the stream for a file shown inside the window; the page then loads /view/<id>."""
        row, kind = self._viewable(body.get("id"))
        if not kind:
            raise ValueError("This kind of file opens in its own app. Use Open.")
        if self._playing():
            raise ValueError("A movie is playing. Close the player first, then open this file.")
        self.viewing = True
        self.stream.ensure(config.load()["tg_chat"], row["msg_id"])
        return {"ok": True, "kind": kind[0]}

    def view_close(self, _body) -> dict:
        self.viewing = False
        if not self._playing():
            self.stream.stop()
        return {"ok": True}

    def posters_start(self, _body=None) -> dict:
        """Make missing posters in the background, one movie at a time (the stream serves one movie)."""
        with self._queue:
            if self._poster_worker is None:
                self._poster_worker = threading.Thread(target=self._make_posters, daemon=True)
                self._poster_worker.start()
        return {"ok": True}

    def _make_posters(self):
        try:
            chat = config.load()["tg_chat"]
            while True:
                missing = [r["msg_id"] for r in index.movies(self._db(), "")
                           if r["msg_id"] not in self._poster_failed and not (self.posters / f"{r['msg_id']}.jpg").is_file()]
                if not missing:
                    break
                if self._playing() or self.viewing:  # the stream is in use: wait for it
                    time.sleep(2)
                    continue
                mid = missing[0]
                try:
                    self.stream.ensure(chat, mid)
                    duration = tools.grab_poster(self._url(chat, mid), self.posters / f"{mid}.jpg")
                    (self.posters / f"{mid}.json").write_text(json.dumps({"duration": duration}), encoding="utf-8")
                    self.poster_error = None
                except (tools.ToolError, OSError, subprocess.TimeoutExpired) as e:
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

    def play(self, body) -> dict:
        """Stream a movie into mpv's window. One at a time; resume points are mpv's own (osc picks the folder)."""
        mid = body.get("id")
        row = index.get(self._db(), mid) if isinstance(mid, int) and not isinstance(mid, bool) else None
        if row is None or row["kind"] != "movie":
            raise ValueError("That movie isn't in the list any more. Press Refresh.")
        if self._playing():
            raise ValueError("A movie is already playing. Close the player first.")
        self.viewing = False
        chat = config.load()["tg_chat"]
        self.stream.ensure(chat, mid)
        title = f"{row['title']} ({row['year']})" if row["year"] else (row["title"] or row["name"])
        self.player, self.player_msg = tools.play(self._url(chat, mid), title, self.watch_later), mid
        threading.Thread(target=self._after_play, args=(self.player,), daemon=True).start()
        return {"ok": True}

    def _after_play(self, proc: subprocess.Popen):
        proc.wait()
        if self.player is proc:
            self.player_msg = None
            if not self.viewing:
                self.stream.stop()

    def open_copy(self, body) -> dict:
        """Word, PowerPoint and the rest: a temporary copy opened in its Windows app; osc removes it later."""
        row, _ = self._viewable(body.get("id"))
        path = tools.download(config.load()["tg_chat"], row["msg_id"], row["name"], LOCAL / "temp" / str(row["msg_id"]))
        tools.open_with_default_app(path)
        return {"ok": True, "name": path.name}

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
        """Window closed: stop logging in and streaming; cancel queued uploads but let the current one finish.
        A movie that's playing keeps playing until its player closes (the stream must stay up for it)."""
        if self.login_job and self.login_job.running:
            self.login_job.p.kill()
        if self._playing():
            self.player.wait()
        self.stream.stop()
        tools.remove_own(LOCAL / "temp")  # a copy still open in Word stays; the next start removes it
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
            "date": r["date"], "view": VIEW.get(Path(r["name"]).suffix.lower().lstrip("."), (None,))[0],
            "tags": [c for c in r["tags"].split("|") if c]}


def _pct(job) -> int:
    """How far one upload is, 0-100. While tdl sends, the bytes it has read of the file (capped at 99:
    Telegram still has to confirm)."""
    if job["state"] in ("confirming", "removing", "done"):
        return 100
    if job["state"] != "uploading" or not job.get("pid"):
        return 0
    return min(99, tools.bytes_read(job["pid"]) * 100 // job["bytes"])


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
        cat = pipeline.clean_category(f.get("category"))
        cap = pipeline.caption("movie", p.name, title=title, year=year, tags=(cat,) if cat else ())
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
        "/api/move": App.move, "/api/delete":App.delete, "/api/view": App.view, "/api/view/close": App.view_close,
        "/api/open": App.open_copy, "/api/play": App.play, "/api/posters": App.posters_start,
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
        if self.command == "GET" and url.path.startswith("/poster/"):
            mid = url.path.removeprefix("/poster/").removesuffix(".jpg")
            f = self.server.app.posters / f"{mid}.jpg" if mid.isdigit() else None
            if f and f.is_file():
                return self._send(200, f.read_bytes(), "image/jpeg")
            return self._send(404, b'{"error": "no poster"}')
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
            chat = config.load()["tg_chat"]
            app.stream.ensure(chat, row["msg_id"])
        except (ValueError, tools.ToolError, OSError, config.ConfigError):
            return self._send(404, b'{"error": "This file can\'t be shown."}')
        size, m = row["size"], RANGE.fullmatch(self.headers.get("Range", "").strip())
        if m and not (m[1] or m[2]) or not size:
            m = None  # 'bytes=-', a list of ranges, or an unknown size: send the whole file
        if m:
            first, last = (int(m[1]), min(int(m[2] or size - 1), size - 1)) if m[1] else (max(0, size - int(m[2])), size - 1)
            if first > last:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                return self.end_headers()
        else:
            first, last = 0, (size or 0) - 1
        url = f"http://127.0.0.1:{app.stream.port}/{chat}/{row['msg_id']}"
        try:
            up = urllib.request.urlopen(urllib.request.Request(url, headers={"Range": f"bytes={first}-"}), timeout=60)
        except OSError:
            return self._send(502, b'{"error": "Telegram\'s stream stopped."}')
        with up:
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", kind[1])
            self.send_header("Content-Disposition", "inline")
            self.send_header("X-Content-Type-Options", "nosniff")  # the type above, never a guess from the bytes
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            if size:
                self.send_header("Content-Length", str(last - first + 1))
            if m:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            left = last - first + 1 if size else None
            with contextlib.suppress(ConnectionError):  # the viewer seeks or closes mid-transfer
                while left is None or left > 0:
                    chunk = up.read(65536 if left is None else min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    if left is not None:
                        left -= len(chunk)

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
