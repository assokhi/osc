"""SQLite state. Disposable: everything here can be re-derived from the Telegram export."""
import sqlite3
from pathlib import Path

# States: NEW -> TG_OK -> FREED.  EMPTY and TOO_BIG stay local and are only reported.
SCHEMA = """
create table if not exists sources (
    path text primary key,
    kind text not null check (kind in ('docs', 'movies', 'series'))
);
create table if not exists files (
    path      text primary key,
    source    text not null,
    kind      text not null,
    size      integer not null,
    mtime_ns  integer not null,
    state     text not null,
    tg_msg_id integer,
    freed_at  text
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def sources(db, kind: str | None = None) -> list[sqlite3.Row]:
    if kind:
        return db.execute("select * from sources where kind = ? order by path", (kind,)).fetchall()
    return db.execute("select * from sources order by path").fetchall()


def add_source(db, path: str, kind: str) -> None:
    with db:
        db.execute("insert into sources (path, kind) values (?, ?)", (path, kind))


def remove_source(db, path: str) -> bool:
    """Stop syncing a folder. Its rows stay: what's on Telegram is still recorded."""
    with db:
        return db.execute("delete from sources where path = ?", (path,)).rowcount > 0


def get_file(db, path: str) -> sqlite3.Row | None:
    return db.execute("select * from files where path = ?", (path,)).fetchone()


def upsert_file(db, path: str, source: str, kind: str, size: int, mtime_ns: int, state: str) -> None:
    with db:
        db.execute(
            """insert into files (path, source, kind, size, mtime_ns, state, tg_msg_id, freed_at)
               values (?, ?, ?, ?, ?, ?, null, null)
               on conflict (path) do update set source = excluded.source, kind = excluded.kind,
                 size = excluded.size, mtime_ns = excluded.mtime_ns, state = excluded.state,
                 tg_msg_id = null, freed_at = null""",
            (path, source, kind, size, mtime_ns, state),
        )


def mark_uploaded(db, path: str, msg_id: int) -> None:
    with db:
        db.execute("update files set state = 'TG_OK', tg_msg_id = ? where path = ?", (msg_id, path))


def set_state(db, path: str, state: str) -> None:
    with db:
        db.execute("update files set state = ?, tg_msg_id = null where path = ?", (state, path))


def mark_freed(db, path: str) -> None:
    with db:
        db.execute("update files set state = 'FREED', freed_at = datetime('now') where path = ?", (path,))


def in_state(db, state: str, kind: str = "docs") -> list[sqlite3.Row]:
    return db.execute("select * from files where state = ? and kind = ? order by path", (state, kind)).fetchall()


def counts(db) -> list[sqlite3.Row]:
    return db.execute(
        "select state, count(*) n, coalesce(sum(size), 0) bytes from files group by state order by state"
    ).fetchall()
