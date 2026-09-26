"""Store pipeline for documents: scan -> match/upload -> verify -> free."""
import logging
import os
import re
from pathlib import Path

from osc import index, tools

log = logging.getLogger("osc")

TG_LIMIT = 2000 * 1024 * 1024  # Telegram's per-file limit on a free account
JUNK = {"desktop.ini", "thumbs.db", ".ds_store"}
SENSITIVE = re.compile(r"\b(passport|aadhaa?r|pan[ _-]?card|bank|statement|password)", re.IGNORECASE)


def caption_for(path: str, source: str) -> str:
    """'D:/Scans/2019/a.pdf' in source 'D:/Scans' -> 'Scans/2019/a.pdf' (searchable in Telegram)."""
    return f"{Path(source).name}/{Path(path).relative_to(source).as_posix()}"


def _skipped(name: str) -> bool:
    return name.lower() in JUNK or name.startswith("~$")


def survey(folder: str) -> dict:
    """What a sync would take from a folder, shown before anything uploads."""
    files = size = empty = 0
    big, sensitive = [], []
    for root, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(root, name)
            if _skipped(name) or not os.path.isfile(path):
                continue
            s = os.stat(path).st_size
            files, size, empty = files + 1, size + s, empty + (s == 0)
            if s > TG_LIMIT:
                big.append(os.path.relpath(path, folder))
            if SENSITIVE.search(name):
                sensitive.append(os.path.relpath(path, folder))
    return {"files": files, "size": human(size), "empty": empty, "too_big": big, "sensitive": sensitive}


def scan(db) -> tuple[int, list[str]]:
    """Record new or changed files. Returns (count, names that look sensitive)."""
    changed, sensitive = 0, []
    for src in index.sources(db, "docs"):
        for root, _dirs, names in os.walk(src["path"]):
            for name in names:
                if _skipped(name):
                    continue
                path = os.path.join(root, name)
                try:
                    st = os.stat(path)
                except OSError as e:
                    log.warning("cannot read %s: %s", path, e)
                    continue
                row = index.get_file(db, path)
                if row and row["state"] != "FREED" and (row["size"], row["mtime_ns"]) == (st.st_size, st.st_mtime_ns):
                    continue
                state = "EMPTY" if st.st_size == 0 else "TOO_BIG" if st.st_size > TG_LIMIT else "NEW"
                index.upsert_file(db, path, src["path"], "docs", st.st_size, st.st_mtime_ns, state)
                changed += 1
                if SENSITIVE.search(name):
                    sensitive.append(path)
    return changed, sensitive


def match(db, remote: dict[int, dict]) -> None:
    """Reconcile the index with a full topic export.
    NEW files already on Telegram -> TG_OK (covers a crash after upload: no duplicate).
    TG_OK files whose message vanished or changed size -> NEW (re-upload next run)."""
    by_key = {(m["text"], m["size"]): mid for mid, m in remote.items() if m["size"] is not None}
    claimed = {r["tg_msg_id"] for r in index.in_state(db, "TG_OK")}
    for row in index.in_state(db, "TG_OK"):
        m = remote.get(row["tg_msg_id"])
        if not m or m["size"] != row["size"]:
            index.set_state(db, row["path"], "NEW")
            claimed.discard(row["tg_msg_id"])
    for row in index.in_state(db, "NEW"):
        mid = by_key.get((caption_for(row["path"], row["source"]), row["size"]))
        if mid is not None and mid not in claimed:
            index.mark_uploaded(db, row["path"], mid)
            claimed.add(mid)


def upload_new(db, cfg: dict) -> tuple[int, int]:
    """Upload every NEW doc. Returns (uploaded, failed). Verification happens in match()."""
    uploaded = failed = 0
    rows = index.in_state(db, "NEW")
    if rows:
        print(f"Uploading {len(rows)} file(s):", flush=True)
    for row in rows:
        cap = caption_for(row["path"], row["source"])
        try:
            tools.upload(cfg["tg_chat"], cfg["docs_topic"], row["path"], cap)
            uploaded += 1
            print(f"  up  {cap}  ({human(row['size'])})", flush=True)
        except tools.ToolError as e:
            failed += 1
            log.error("upload failed for %s: %s", row["path"], e)
            print(f"  x   {cap}: {str(e).splitlines()[-1].strip()}")
    return uploaded, failed


def free_local(db, row, remote: dict[int, dict], dry_run: bool) -> str | None:
    """The ONLY function that deletes a user file. Returns None if deleted, else why it was kept.
    Every check runs here, right before the delete, against a fresh export (remote)."""
    if row["state"] != "TG_OK":
        return "not confirmed on Telegram"
    m = remote.get(row["tg_msg_id"])
    if m is None or m["size"] != row["size"] or m["text"] != caption_for(row["path"], row["source"]):
        return "Telegram copy missing or different"
    try:
        st = os.stat(row["path"])
    except FileNotFoundError:
        return "already gone from disk"
    if (st.st_size, st.st_mtime_ns) != (row["size"], row["mtime_ns"]):
        return "changed since upload"
    if dry_run:
        return "dry-run"
    os.remove(row["path"])
    index.mark_freed(db, row["path"])
    return None


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
