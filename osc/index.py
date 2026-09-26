"""SQLite catalog of what's on Telegram. Disposable: rebuilt from the topic exports (docs/plan 09, G-4)."""
import sqlite3
from pathlib import Path

SCHEMA = """
drop table if exists files;
drop table if exists sources;
create table if not exists items (
    msg_id  integer primary key,
    topic   integer not null,
    kind    text not null check (kind in ('doc', 'movie')),
    folder  text not null default '',
    name    text not null,
    title   text,
    year    integer,
    size    integer,
    date    integer
);
create index if not exists items_by_folder on items (kind, folder, name);
"""
PAGE = 50


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def replace_topic(db, topic: int, kind: str, rows: list[dict]) -> None:
    """The export of one topic replaces what the catalog had for it (messages deleted in Telegram go too)."""
    with db:
        db.execute("delete from items where topic = ?", (topic,))
        db.executemany(
            "insert or replace into items (msg_id, topic, kind, folder, name, title, year, size, date) "
            "values (:msg_id, :topic, :kind, :folder, :name, :title, :year, :size, :date)",
            [{"folder": "", "title": None, "year": None, "size": None, "date": None, **r, "topic": topic, "kind": kind}
             for r in rows])


def get(db, msg_id: int) -> sqlite3.Row | None:
    return db.execute("select * from items where msg_id = ?", (msg_id,)).fetchone()


def docs(db, folder: str, search: str, page: int) -> tuple[list[sqlite3.Row], int]:
    """One page of documents: in `folder` (not its subfolders), or matching `search` anywhere."""
    if search:
        where, args = "kind = 'doc' and (name like ? or folder like ?)", (f"%{search}%", f"%{search}%")
    else:
        where, args = "kind = 'doc' and folder = ?", (folder,)
    total = db.execute(f"select count(*) from items where {where}", args).fetchone()[0]
    rows = db.execute(f"select * from items where {where} order by lower(folder), lower(name) limit ? offset ?",
                      (*args, PAGE, (max(page, 1) - 1) * PAGE)).fetchall()
    return rows, total


def subfolders(db, folder: str) -> list[str]:
    """Direct subfolders of `folder` ('' = top level), from every document's folder path."""
    prefix = f"{folder}/" if folder else ""
    out = set()
    for (f,) in db.execute("select distinct folder from items where kind = 'doc' and folder like ?", (f"{prefix}%",)):
        rest = f[len(prefix):]
        if rest and f.startswith(prefix):  # LIKE treats '_' as a wildcard; check the prefix exactly
            out.add(prefix + rest.split("/")[0])
    return sorted(out, key=str.lower)


def movies(db, search: str) -> list[sqlite3.Row]:
    return db.execute("select * from items where kind = 'movie' and (title like ? or name like ?) "
                      "order by msg_id desc", (f"%{search}%", f"%{search}%")).fetchall()


def in_folder(db, folder: str) -> list[sqlite3.Row]:
    """Every document in a folder and its subfolders."""
    return [r for r in db.execute("select * from items where kind = 'doc' and (folder = ? or folder like ?)",
                                  (folder, f"{folder}/%")) if r["folder"] == folder or r["folder"].startswith(f"{folder}/")]


def forget(db, ids: list[int]) -> None:
    with db:
        db.executemany("delete from items where msg_id = ?", [(i,) for i in ids])


def counts(db) -> dict:
    return {k: {"n": n, "bytes": b or 0} for k, n, b in
            db.execute("select kind, count(*), sum(size) from items group by kind")}
