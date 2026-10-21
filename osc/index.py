"""SQLite catalog of what's on Telegram. Disposable: rebuilt from the topic exports (docs/plan 09, G-4)."""
import sqlite3
from pathlib import Path

SCHEMA = """
drop table if exists files;
drop table if exists sources;
create table if not exists items (
    msg_id  integer primary key,
    topic   integer not null,
    kind    text not null check (kind in ('doc', 'photo', 'movie', 'series')),
    folder  text not null default '',
    name    text not null,
    title   text,
    year    integer,
    size    integer,
    date    integer,
    tags    text not null default '',
    grp     text not null default '',  -- a movie stored in parts: the id its parts share
    part    integer not null default 0,
    parts   integer not null default 0,
    total   integer,
    season  integer,  -- a series episode (kind 'series'; stored in the movies topic)
    episode integer,
    enc     integer not null default 0,  -- a document encrypted on the PC (its caption too)
    taken   integer  -- a photo (kind 'photo'; stored in the documents topic): when it was taken, Unix time
);
create index if not exists items_by_folder on items (kind, folder, name);
"""
PAGE = 50


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    cols = {r[1] for r in db.execute("pragma table_info(items)")}
    if cols and "taken" not in cols:  # catalog from before photos (or older): it's rebuilt from Telegram anyway
        db.execute("drop table items")
    db.executescript(SCHEMA)
    return db


def replace_topic(db, topic: int, kind: str, rows: list[dict]) -> None:
    """The export of one topic replaces what the catalog had for it (messages deleted in Telegram go too)."""
    with db:
        db.execute("delete from items where topic = ?", (topic,))
        db.executemany(
            "insert or replace into items (msg_id, topic, kind, folder, name, title, year, size, date, tags, grp, part, "
            "parts, total, season, episode, enc, taken) values (:msg_id, :topic, :kind, :folder, :name, :title, :year, "
            ":size, :date, :tags, :grp, :part, :parts, :total, :season, :episode, :enc, :taken)",
            [{"folder": "", "title": None, "year": None, "size": None, "date": None, "grp": "", "part": 0, "parts": 0,
              "total": None, "season": None, "episode": None, "enc": 0, "taken": None, **r, "topic": topic, "kind": r.get("kind", kind),
              "tags": "".join(f"|{c}" for c in r.get("tags", [])) + ("|" if r.get("tags") else "")}
             for r in rows])


def get(db, msg_id: int) -> sqlite3.Row | None:
    return db.execute("select * from items where msg_id = ?", (msg_id,)).fetchone()


def group(db, row: sqlite3.Row) -> list[sqlite3.Row]:
    """Every message of the item `row` is: its parts in order for a big movie, else just itself."""
    if not row["grp"]:
        return [row]
    return db.execute("select * from items where kind = ? and grp = ? order by part", (row["kind"], row["grp"])).fetchall()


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


def folder_info(db, folder: str) -> dict:
    """A folder row's summary, subfolders included: {'n': files, 'bytes': total size, 'date': newest}."""
    rows = in_folder(db, folder)
    return {"n": len(rows), "bytes": sum(r["size"] or 0 for r in rows), "date": max((r["date"] or 0 for r in rows), default=0)}


def all_folders(db, _folder="") -> list[str]:
    """Every documents folder path, parents included ('A/B' also gives 'A')."""
    paths = {f[:i] for (f,) in db.execute("select distinct folder from items where kind = 'doc' and folder != ''")
             for i in [*(i for i, c in enumerate(f) if c == "/"), len(f)]}
    return sorted(paths, key=str.lower)


def movies(db, search: str, category: str | None = None) -> list[sqlite3.Row]:
    """Newest first, one row per movie (a movie in parts is listed by its part 1). category: a name ('Anime'),
    '' for movies without one, None for all."""
    # ponytail: parts whose part 1 is gone don't list; only if part 1 is deleted outside osc
    where, args = "kind = 'movie' and part < 2 and (title like ? or name like ?)", [f"%{search}%", f"%{search}%"]
    if category == "":
        where += " and tags = ''"
    elif category is not None:
        where, args = where + " and instr(tags, ?) > 0", [*args, f"|{category}|"]
    return db.execute(f"select * from items where {where} order by msg_id desc", args).fetchall()


def episodes(db, show: str | None = None, search: str = "") -> list[sqlite3.Row]:
    """Series episodes (one row each, by part 1), by show, season, episode. show: exactly one show, or None."""
    where, args = "kind = 'series' and part < 2 and (title like ? or name like ?)", [f"%{search}%", f"%{search}%"]
    if show is not None:
        where, args = where + " and title = ?", [*args, show]
    return db.execute(f"select * from items where {where} order by lower(title), season, episode, msg_id", args).fetchall()


def categories(db) -> list[dict]:
    """Every movie category with how many movies have it, by name."""
    count: dict[str, int] = {}
    for (tags,) in db.execute("select tags from items where kind = 'movie' and part < 2 and tags != ''"):
        for c in tags.strip("|").split("|"):
            count[c] = count.get(c, 0) + 1
    return [{"name": c, "count": n} for c, n in sorted(count.items(), key=lambda x: x[0].lower())]


def in_folder(db, folder: str) -> list[sqlite3.Row]:
    """Every document in a folder and its subfolders."""
    return [r for r in db.execute("select * from items where kind = 'doc' and (folder = ? or folder like ?)",
                                  (folder, f"{folder}/%")) if r["folder"] == folder or r["folder"].startswith(f"{folder}/")]


def forget(db, ids: list[int]) -> None:
    with db:
        db.executemany("delete from items where msg_id = ?", [(i,) for i in ids])


def recent(db, n: int) -> list[sqlite3.Row]:
    """The newest uploads of every kind, one row per file (a movie in parts by its part 1)."""
    return db.execute("select * from items where part < 2 order by date desc, msg_id desc limit ?", (n,)).fetchall()


def plain_docs(db) -> list[sqlite3.Row]:
    """Documents and photos uploaded before encryption was turned on (or by other apps): Telegram can read them."""
    return db.execute("select * from items where kind in ('doc', 'photo') and enc = 0 order by msg_id").fetchall()


def photos(db) -> list[sqlite3.Row]:
    """Every photo, the newest taken first (one without a taken time by when it was uploaded)."""
    return db.execute("select * from items where kind = 'photo' order by coalesce(nullif(taken, 0), date) desc, "
                      "msg_id desc").fetchall()


def counts(db) -> dict:
    return {k: {"n": n, "bytes": b or 0} for k, n, b in
            db.execute("select kind, sum(part < 2), sum(size) from items group by kind")}
