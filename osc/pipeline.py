"""Upload and catalog: what osc puts on Telegram, and the list it keeps of it (docs/plan 09)."""
import os
import re
import unicodedata
from pathlib import Path

from osc import index, tools

TG_LIMIT = 2000 * 1024 * 1024  # Telegram's per-file limit on a free account
VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts", ".wmv", ".flv", ".mpg", ".mpeg"}
SENSITIVE = re.compile(r"\b(passport|aadhaa?r|pan[ _-]?card|bank|statement|password)", re.IGNORECASE)
TDL_CAPTION = re.compile(r" - [\w.+-]+/[\w.+-]+$")  # tdl's own default caption: "<name> - <mime type>"
YEAR = re.compile(r"(?<!\d)(19[2-9]\d|20[0-4]\d)(?!\d)")
RELEASE_JUNK = re.compile(r"\b(2160p|1080p|720p|480p|4k|web[- ]?dl|webrip|bluray|brrip|bdrip|hdrip|dvdrip|x26[45]|"
                          r"h\.?26[45]|hevc|hdr|aac|ddp?5\.1|hindi|english|dual audio|esubs?)\b", re.IGNORECASE)


class UploadError(Exception):
    pass


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def parse_title(filename: str) -> tuple[str, int | None]:
    """'The.Wolf.Of.Wall.Street.2013.720p.BRRip.mkv' -> ('The Wolf Of Wall Street', 2013). Falls back to the name."""
    stem = Path(filename).stem
    s = re.sub(r"[._]+", " ", stem)
    m = YEAR.search(s, 1)  # not at position 0: '1917 2019 1080p' is the film 1917
    if m:
        title, year = s[:m.start()], int(m.group())
    else:
        j = RELEASE_JUNK.search(s)
        title, year = (s[:j.start()] if j else s), None
    title = title.strip(" -([{")
    return (title or stem), year


def kind_for(path: str) -> str:
    return "movie" if Path(path).suffix.lower() in VIDEO else "doc"


def clean_folder(folder: str) -> str:
    """Trust boundary: a folder typed in the page becomes 'A/B', made only of safe names (no '..', no drive)."""
    parts = [tools.safe_name(p, "") for p in re.split(r"[\\/]+", folder or "")]
    return "/".join(p for p in parts if p)


def clean_category(name) -> str:
    """Trust boundary: a category typed in the page. Letters (with their accents and vowel signs, e.g. Hindi),
    digits and single spaces, at most 30 characters."""
    kept = "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in str(name or ""))
    return " ".join(kept.split())[:30].strip()


def caption(kind: str, name: str, folder: str = "", title: str = "", year: int | None = None,
            tags: tuple[str, ...] = ()) -> str:
    """Documents: 'Folder/Sub/name.ext' ('/name.ext' at the top). Movies: 'Title (Year)', a line with the file name,
    and optionally a line of hashtags ('#Web_Series'): searchable in the Telegram app too (docs/plan 09, G-11)."""
    if kind == "doc":
        return f"{folder}/{name}" if folder else f"/{name}"
    head = f"{title} ({year})\n{name}" if year else f"{title}\n{name}"
    return head + ("\n" + " ".join("#" + t.replace(" ", "_") for t in tags) if tags else "")


def describe(kind: str, msg_id: int, m: dict) -> dict:
    """Read osc's caption back; anything uploaded another way still gets a sensible name and title."""
    text = (m["text"] or "").strip()
    fallback = m["name"] or f"telegram-{msg_id}"
    if kind == "doc":
        if "/" in text and "\n" not in text and not TDL_CAPTION.search(text):
            folder, _, name = text.rpartition("/")
            return {"folder": folder.strip("/"), "name": name or fallback}
        return {"folder": "", "name": fallback}
    first, _, rest = text.partition("\n")
    if rest:
        name, _, tagline = rest.partition("\n")
        m2 = re.fullmatch(r"(.+?) \((\d{4})\)", first.strip())
        tags = list(dict.fromkeys(t.replace("_", " ") for t in re.findall(r"#([^\s#]+)", tagline)))
        return {"title": m2[1] if m2 else first.strip(), "year": int(m2[2]) if m2 else None, "name": name.strip(),
                "tags": tags}
    name = TDL_CAPTION.sub("", first).strip() or fallback
    title, year = parse_title(name)
    return {"title": title, "year": year, "name": name, "tags": []}


def refresh(db, cfg: dict, wait: float = tools.LONG) -> None:
    """Rebuild the catalog from both topics' exports."""
    for kind, topic in (("doc", cfg["docs_topic"]), ("movie", cfg["movies_topic"])):
        remote = tools.export(cfg["tg_chat"], topic, wait=wait)
        index.replace_topic(db, topic, kind, [{**describe(kind, mid, m), "msg_id": mid, "size": m["size"],
                                               "date": m["date"]} for mid, m in remote.items()])


def plan(path: str) -> dict:
    """What the upload sheet shows for a picked file, before anything is sent."""
    p = Path(path)
    size = p.stat().st_size
    kind = kind_for(path)
    title, year = parse_title(p.name) if kind == "movie" else ("", None)
    problem = ("It's over 2 GB, Telegram's limit." if size > TG_LIMIT else "It's empty." if size == 0 else None)
    return {"path": str(p), "name": p.name, "bytes": size, "size": human(size), "kind": kind, "title": title,
            "year": year, "sensitive": bool(SENSITIVE.search(p.name)), "problem": problem}


def _find(remote: dict[int, dict], text: str, size: int) -> int | None:
    hits = [mid for mid, m in remote.items() if m["text"] == text and m["size"] == size]
    return max(hits) if hits else None


def upload(cfg: dict, job: dict) -> None:
    """One file: upload, confirm it on Telegram, then (if asked) remove the PC copy. Moves job['state'] along."""
    path, size, mtime, cap = job["path"], job["bytes"], job["mtime_ns"], job["caption"]
    chat, topic = cfg["tg_chat"], cfg["docs_topic"] if job["kind"] == "doc" else cfg["movies_topic"]
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise UploadError("The file isn't on this PC any more.") from None
    if (st.st_size, st.st_mtime_ns) != (size, mtime):
        raise UploadError("The file changed after you picked it. Pick it again.")
    # ponytail: the last 50 messages cover a retry after a crash or a busy group; export all if that ever misses
    mid = _find(tools.export(chat, topic, last=50), cap, size)  # already there (a retry): no duplicate
    if mid is None:
        job["state"] = "uploading"
        tools.upload(chat, topic, path, cap, on_start=lambda pid: job.update(pid=pid))
        job["state"] = "confirming"
    remote = tools.export(chat, topic, last=50)
    mid = _find(remote, cap, size)
    if mid is None:
        raise UploadError("Telegram didn't confirm the upload. Try again.")
    job["msg_id"] = mid
    if job["remove_local"]:
        job["state"] = "removing"
        job["kept"] = free_local(path, size, mtime, remote.get(mid), cap)


def free_local(path: str, size: int, mtime_ns: int, remote: dict | None, cap: str) -> str | None:
    """The ONLY function that deletes a user file. Returns None if deleted, else why it was kept.
    Checked right before the delete: Telegram has this caption and size, and the file is unchanged since picked."""
    if remote is None or remote["size"] != size or remote["text"] != cap:
        return "the Telegram copy is missing or different"
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return "it was already gone from this PC"
    if (st.st_size, st.st_mtime_ns) != (size, mtime_ns):
        return "it changed during the upload"
    os.remove(path)
    return None
