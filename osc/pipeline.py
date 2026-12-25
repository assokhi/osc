"""Upload and catalog: what osc puts on Telegram, and the list it keeps of it (docs/plan 09)."""
import contextlib
import hashlib
import os
import re
import secrets
import unicodedata
from pathlib import Path

from osc import config, crypt, index, tools

THUMB = 360  # a photo thumbnail's short side, in pixels: sharp in the grid at 150% scaling
TG_LIMIT = 2000 * 1024 * 1024  # Telegram's per-file limit on a free account
# A bigger movie goes up as byte-for-byte parts; each caption ends with this line, so the catalog can join them.
PART = re.compile(r"\nosc-part (\d+)/(\d+) ([0-9a-f]{8}) (\d+)$")
EP = re.compile(r"\nosc-ep (\d{1,3}) (\d{1,4})$")  # a series episode, in a Stream folder's topic
PHOTO = re.compile(r"\nosc-photo (-?\d{1,12})$")  # a photo (in a documents folder's topic) and when it was taken
IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".avif", ".tif", ".tiff"}
PREVIEW_MAX = 20 << 20  # ponytail: a bigger document shows its type instead; its preview would cost that much download
VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts", ".wmv", ".flv", ".mpg", ".mpeg"}
SENSITIVE = re.compile(r"\b(passport|aadhaa?r|pan[ _-]?card|bank|statement|password)", re.IGNORECASE)
TDL_CAPTION = re.compile(r" - [\w.+-]+/[\w.+-]+$")  # tdl's own default caption: "<name> - <mime type>"
# A year right before another one belongs to the title: 'Blade Runner 2049 2017'
YEAR = re.compile(r"(?<!\d)(19[2-9]\d|20[0-4]\d)(?!\d)(?![\s(\[]+(?:19[2-9]\d|20[0-4]\d)(?!\d))")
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
    """What the upload sheet suggests: a picture is a photo; a video named like an episode ('S02E05', '2x05') is a
    series episode."""
    if Path(path).suffix.lower() in IMAGE:
        return "photo"
    if Path(path).suffix.lower() not in VIDEO:
        return "doc"
    return "series" if _sxe(re.sub(r"[._]+", " ", Path(path).stem)) else "movie"


def _sxe(s: str):
    return re.search(r"(?i)\bs(\d{1,2})[ -]?e(\d{1,3})", s) or re.search(
        r"(?i)\b(\d{1,2})x(?!26[45]\b)(\d{2,3})\b", s)  # not 'DDP5.1x264'



def parse_episode(filename: str) -> tuple[str, int, int]:
    """'Friends.S02E05.720p.mkv' -> ('Friends', 2, 5); '1x05' works too, and 'Episode 5' means season 1.
    Unrecognised names give the name as the show, season 1, episode 1: the sheet lets the person fix it."""
    s = re.sub(r"[._]+", " ", Path(filename).stem)
    m = _sxe(s)
    if m:
        return _show(s[:m.start()]) or Path(filename).stem, int(m[1]), int(m[2])
    m = re.search(r"(?i)\b(?:episode|ep)[ -]?(\d{1,4})\b", s)
    if m:
        return _show(s[:m.start()]) or Path(filename).stem, 1, int(m[1])
    return _show(s) or Path(filename).stem, 1, 1


def _show(s: str) -> str:
    s = re.sub(r"[\s(\[-]*(19|20)\d\d[)\]]?\s*$", "", s.strip())  # 'Doctor Who 2005' -> 'Doctor Who'
    return s.strip(" -([{")


def clean_show(name) -> str:
    """Trust boundary: a show name typed in the page. Any printable text (apostrophes, colons...) on one line,
    at most 80 characters: it becomes the first line of a caption, so no line breaks or control characters."""
    kept = "".join(c if unicodedata.category(c)[0] not in "CZ" or c == " " else " " for c in str(name or ""))
    return " ".join(kept.split())[:80].strip()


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
            tags: tuple[str, ...] = (), season: int = 1, episode: int = 1, taken: int = 0) -> str:
    """Documents: 'Folder/Sub/name.ext' ('/name.ext' at the top). Movies: 'Title (Year)', a line with the file name,
    and optionally a line of hashtags ('#Web_Series'): searchable in the Telegram app too (docs/plan 09, G-11).
    Series episodes: the show, the file name, and 'osc-ep <season> <episode>' (they share a Stream folder with movies).
    Photos: the file name and 'osc-photo <when taken, Unix time>' (they share a folder with documents)."""
    if kind == "photo":
        return f"{name}\nosc-photo {taken}"
    if kind == "doc":
        return f"{folder}/{name}" if folder else f"/{name}"
    if kind == "series":
        return f"{title}\n{name}\nosc-ep {season} {episode}"
    head = f"{title} ({year})\n{name}" if year else f"{title}\n{name}"
    return head + ("\n" + " ".join("#" + t.replace(" ", "_") for t in tags) if tags else "")


def too_long(cap: str) -> bool:
    """Telegram takes captions of at most 1024 UTF-16 units (an emoji counts as two)."""
    return len(cap.encode("utf-16-le")) // 2 > 1024


def part_line(part: int, parts: int, grp: str, total: int) -> str:
    return f"\nosc-part {part}/{parts} {grp} {total}"


def split(size: int) -> list[int]:
    """Part sizes for a file: one part up to Telegram's limit, else as few near-equal parts as fit."""
    n = -(-size // TG_LIMIT)
    return [size // n + (1 if i < size % n else 0) for i in range(n)]


def locked_name(msg_id: int) -> str:
    """How an encrypted document is listed when this PC's key can't read its name."""
    return f"Locked document {msg_id}"


def describe(kind: str, msg_id: int, m: dict, key: bytes | None = None) -> dict:
    """Read osc's caption back; anything uploaded another way still gets a sensible name and title. An encrypted
    document's caption is decrypted with this PC's key; without it the document is listed as locked."""
    text = (m["text"] or "").strip()
    if kind == "doc" and text.startswith(crypt.HIDDEN):
        try:
            text = crypt.reveal(key, text) if key else ""
        except crypt.CryptError:
            text = ""
        return {**(describe(kind, msg_id, {**m, "text": text, "name": text.rpartition("/")[2]}) if text else
                   {"folder": "", "name": locked_name(msg_id)}), "enc": 1}
    fallback = m["name"] or f"telegram-{msg_id}"
    p = PART.search(text) if kind == "movie" else None
    if p:  # one part of a big movie: the rest of the caption reads like any movie's
        text = text[:p.start()]
        return {**describe(kind, msg_id, {**m, "text": text}), "part": int(p[1]), "parts": int(p[2]), "grp": p[3],
                "total": int(p[4])}
    e = EP.search(text) if kind == "movie" else None
    if e:  # a series episode: the first line is the show
        show, _, rest = text[:e.start()].partition("\n")
        return {"kind": "series", "title": show.strip(), "year": None, "name": rest.strip() or fallback, "tags": [],
                "season": int(e[1]), "episode": int(e[2])}
    ph = PHOTO.search(text) if kind == "doc" else None
    if ph:
        return {"kind": "photo", "folder": "", "name": text[:ph.start()].strip() or fallback, "taken": int(ph[1])}
    if kind == "doc":
        folder, slash, name = text.rpartition("/")
        # osc's caption ends with the file's own name. A caption typed in Telegram ("Bill due 12/2025") or tdl's
        # default ("Scan - application/pdf") doesn't; the same extension is enough if the name isn't exactly equal.
        ext = Path(name).suffix.lower()
        if slash and "\n" not in text and (name == m["name"] or (
                ext and ext == Path(m["name"] or "").suffix.lower() and not TDL_CAPTION.search(text))):
            return {"folder": folder.strip("/"), "name": name}
        return {"folder": "", "name": fallback}
    first, _, rest = text.partition("\n")
    if rest:
        name, _, tagline = rest.partition("\n")
        m2 = re.fullmatch(r"(.+?) \((\d{4})\)", first.strip())
        tags = list(dict.fromkeys(t.replace("_", " ") for t in re.findall(r"#([^\s#]+)", tagline)))
        return {"title": m2[1] if m2 else first.strip(), "year": int(m2[2]) if m2 else None, "name": name.strip(),
                "tags": tags}
    name = TDL_CAPTION.sub("", first).strip() or fallback
    ep = next((c for c in (m["name"] or "", name) if _sxe(re.sub(r"[._]+", " ", Path(c).stem))), None)
    if ep:  # sent from the Telegram app, named like an episode (Friends.S01E02.mkv): sorted into its show
        show, season, episode = parse_episode(ep)
        return {"kind": "series", "title": show, "year": None, "name": name, "tags": [], "season": season,
                "episode": episode}
    title, year = parse_title(name)
    return {"title": title, "year": year, "name": name, "tags": []}


def refresh(db, cfg: dict, wait: float = tools.LONG) -> None:
    """Rebuild the catalog from every Library folder's topic. A folder with Stream on is read as movies and series,
    one with it off as documents and photos. Folders removed from the Library leave the catalog."""
    try:
        key = crypt.load_key()
    except crypt.CryptError:
        key = None  # encrypted documents show as locked until the recovery code is entered
    index.keep_topics(db, [f["topic"] for f in cfg["folders"]])
    for f in cfg["folders"]:
        kind, topic = "movie" if f["stream"] else "doc", f["topic"]
        remote = tools.export(cfg["tg_chat"], topic, wait=wait)
        index.replace_topic(db, topic, kind, [{**describe(kind, mid, m, key), "msg_id": mid, "size": m["size"],
                                               "date": m["date"]} for mid, m in remote.items()])


def plan(path: str) -> dict:
    """What the upload sheet shows for a picked file, before anything is sent."""
    p = Path(path)
    size = p.stat().st_size
    kind = kind_for(path)
    title, year = parse_title(p.name) if kind != "doc" else ("", None)
    show, season, episode = parse_episode(p.name)  # used if the person switches it to Series
    problem = ("It's over 2 GB, Telegram's limit for a document." if size > TG_LIMIT and kind in ("doc", "photo")
               else "It's empty." if size == 0 else None)
    return {"path": str(p), "name": p.name, "bytes": size, "size": human(size), "kind": kind, "title": title,
            "year": year, "show": show, "season": season, "episode": episode,
            "sensitive": bool(SENSITIVE.search(p.name)), "problem": problem, "parts": len(split(size)) if size else 1}


def _find(remote: dict[int, dict], text: str, size: int, after: int = 0) -> int | None:
    """The newest message with this caption and size (and an id above `after`)."""
    hits = [mid for mid, m in remote.items() if m["text"] == text and m["size"] == size and mid > after]
    return max(hits) if hits else None


def previewable(name: str, size: int) -> bool:
    """A document whose picture osc can show in Documents: a PDF's first page, or a picture."""
    return Path(name).suffix.lower() in {".pdf", *IMAGE} and size <= PREVIEW_MAX


def preview(src, out: Path) -> None:
    if Path(src).suffix.lower() == ".pdf":
        tools.pdf_jpeg(src, out)
    else:
        tools.to_jpeg(src, out, THUMB)


def upload(cfg: dict, job: dict) -> None:
    """One file: upload, confirm it on Telegram, then (if asked) remove the PC copy. Moves job['state'] along."""
    path, size, mtime, cap = job["path"], job["bytes"], job["mtime_ns"], job["caption"]
    chat, topic = cfg["tg_chat"], config.topic_for(cfg, job["kind"], job.get("topic"))
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise UploadError("The file isn't on this PC any more.") from None
    if (st.st_size, st.st_mtime_ns) != (size, mtime):
        raise UploadError("The file changed after you picked it. Pick it again.")
    sizes = split(size)
    if len(sizes) > 1:
        return _upload_parts(chat, topic, job, sizes)
    sent = crypt.sealed_size(size) if job.get("enc") else size  # what Telegram holds
    # ponytail: the last 50 messages cover a retry after a crash or a busy group; export all if that ever misses
    before = tools.export(chat, topic, last=50)
    mid, old = _find(before, cap, sent), 0  # already there (a retry): no duplicate
    # Same name and size doesn't mean same content: a file changed since Telegram got its copy is a new version.
    # (_reencrypt's downloaded copy always looks new, but it compares the content itself.)
    if mid and not job.get("replaces") and mtime // 10**9 > (before[mid]["date"] or 0):
        mid, old = None, mid
    retry = mid is not None
    if not retry:
        tmp = tools.LOCAL / "sealed" / job["id"]
        try:
            if job.get("enc"):  # encrypted on this PC first, under a random name: Telegram sees neither
                job["state"] = "encrypting"
                key = crypt.load_key()
                if key is None:
                    raise UploadError("Encryption was turned off on this PC. Pick the file again.")
                path = tmp / f"{secrets.token_hex(8)}.osc"
                crypt.encrypt_file(key, job["path"], path)
                if os.stat(job["path"]).st_mtime_ns != mtime:
                    raise UploadError("The file changed while it was being encrypted. Pick it again.")
            job["state"] = "uploading"
            tools.upload(chat, topic, str(path), cap, on_start=lambda pid: job.update(pid=pid))
        finally:
            tools.remove_own(tmp)
        job["state"] = "confirming"
    remote = tools.export(chat, topic, last=50)
    mid = _find(remote, cap, sent, after=old)
    if mid is None:
        raise UploadError("Telegram didn't confirm the upload. Try again.")
    job["msg_id"] = mid
    if job["kind"] == "photo" or job["kind"] == "doc" and previewable(job["name"], size):
        with contextlib.suppress(tools.ToolError):  # while the file is still here (else made later from Telegram)
            preview(job["path"], tools.LOCAL / "thumbs" / f"{mid}.jpg")
    if retry and not job.get("replaces"):  # never compared byte for byte, so never a reason to delete the PC copy
        job["kept"] = ("Telegram already had a file with this name and size, so nothing was sent. If yours is "
                       "different, rename it and upload it again")
    elif job["remove_local"]:
        job["state"] = "removing"
        there = remote[mid] if not job.get("enc") else {**remote[mid], "size": crypt.plain_size(remote[mid]["size"])}
        job["kept"] = free_local(job["path"], size, mtime, there, cap)


def _upload_parts(chat: str, topic: int, job: dict, sizes: list[int]) -> None:
    """A movie over Telegram's limit: consecutive byte ranges, each written to a temporary file, uploaded, confirmed
    and removed before the next, so at most one part (<= 2 GB) of extra disk is used. The group id comes from the
    file itself, so a retry finds the parts already sent instead of sending them twice."""
    path, size, mtime, cap = job["path"], job["bytes"], job["mtime_ns"], job["caption"]
    grp = hashlib.sha1(f"{job['name']}|{size}|{mtime}".encode()).hexdigest()[:8]
    caps = [cap + part_line(k, len(sizes), grp, size) for k in range(1, len(sizes) + 1)]
    tmp = tools.LOCAL / "parts" / grp
    job["done"], offset = 0, 0
    try:
        for k, (part_cap, n) in enumerate(zip(caps, sizes, strict=True), 1):
            job["part"] = f"{k} of {len(sizes)}"
            if _find(tools.export(chat, topic, last=50), part_cap, n) is None:
                job["state"] = "preparing"
                part = tmp / f"{job['name']}.part{k}"
                _write_range(path, part, offset, n)
                if os.stat(path).st_mtime_ns != mtime:
                    raise UploadError("The file changed during the upload. Pick it again.")
                job["state"] = "uploading"
                tools.upload(chat, topic, str(part), part_cap, on_start=lambda pid: job.update(pid=pid))
                tools.remove_own(part)
            job["done"] += n
            offset += n
    finally:
        tools.remove_own(tmp)
    job["state"], job["part"] = "confirming", None
    remote = tools.export(chat, topic, last=50)
    mids = [_find(remote, c, n) for c, n in zip(caps, sizes, strict=True)]
    if None in mids:
        raise UploadError(f"Telegram didn't confirm part {mids.index(None) + 1}. Try again: parts already sent aren't "
                          "sent twice.")
    job["msg_id"] = mids[0]
    if job["remove_local"]:
        job["state"] = "removing"
        # every part is there with its exact size, so together they are the whole file: free_local checks that sum
        whole = {"size": sum(remote[m]["size"] for m in mids), "text": caps[0]}
        job["kept"] = free_local(path, size, mtime, whole, caps[0])


def _write_range(src: str, dst: Path, offset: int, length: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(src, "rb") as f, open(dst, "wb") as out:
        f.seek(offset)
        while length:
            chunk = f.read(min(8 << 20, length))
            if not chunk:
                raise UploadError("The file got shorter during the upload. Pick it again.")
            out.write(chunk)
            length -= len(chunk)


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
