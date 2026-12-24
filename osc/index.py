"""SQLite catalog of what's on Telegram. Disposable: rebuilt from the topic exports (docs/plan 09, G-4)."""
import re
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
    season  integer,  -- a series episode (kind 'series'; in a Stream folder)
    episode integer,
    enc     integer not null default 0,  -- a document encrypted on the PC (its caption too)
    taken   integer  -- a photo (kind 'photo'; in a documents folder): when it was taken, Unix time
);
create index if not exists items_by_folder on items (kind, folder, name);
"""
PAGE = 50


def connect(path: Path, check: bool = False) -> sqlite3.Connection:
    """The catalog. A damaged one is set aside (osc.db.damaged) and starts empty: the next refresh fills it from
    Telegram. check: also read through the whole file for damage (osc does once, when it starts)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        if check and db.execute("pragma quick_check(1)").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("damaged")
        return _prepare(db)
    except sqlite3.OperationalError:  # locked, or the disk is full: not damage
        db.close()
        raise
    except sqlite3.DatabaseError:
        db.close()
        path.replace(path.with_name(path.name + ".damaged"))
        return _prepare(sqlite3.connect(path))


def _prepare(db: sqlite3.Connection) -> sqlite3.Connection:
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


def keep_topics(db, topics: list[int]) -> None:
    """Forget everything from topics no longer in the Library (their files stay on Telegram)."""
    with db:
        db.execute(f"delete from items where topic not in ({','.join('?' * len(topics))})", topics)


def get(db, msg_id: int) -> sqlite3.Row | None:
    try:
        return db.execute("select * from items where msg_id = ?", (msg_id,)).fetchone()
    except OverflowError:  # a number too big to be any message
        return None


def group(db, row: sqlite3.Row) -> list[sqlite3.Row]:
    """Every message of the item `row` is: its parts in order for a big movie, else just itself. The same file
    uploaded twice has the same grp: then this copy's parts are those with its folder and caption, and if even those
    are equal, the first part 1 goes with the first part 2 (and so on: the copies are the same bytes)."""
    if not row["grp"]:
        return [row]
    rows = db.execute("select * from items where kind = ? and grp = ? order by part, msg_id", (row["kind"], row["grp"])).fetchall()
    if len({r["part"] for r in rows}) == len(rows):
        return rows
    by_part: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        if all(r[c] == row[c] for c in ("topic", "name", "title", "year", "tags", "season", "episode")):
            by_part.setdefault(r["part"], []).append(r)
    copy = [r["msg_id"] for r in by_part[row["part"]]].index(row["msg_id"])
    return [same[copy] for same in by_part.values() if copy < len(same)]


def _in(topic: int | None) -> tuple[str, tuple]:
    """The extra condition that keeps a query to one Library folder (topic), or none for all of them."""
    return ("", ()) if topic is None else (" and topic = ?", (topic,))


def _like(search: str) -> str:
    """The pattern for `like ? escape '\\'`: what was typed, with % and _ meaning just themselves."""
    return "%" + re.sub(r"([\\%_])", r"\\\1", search) + "%"


def docs(db, folder: str, search: str, page: int, topic: int | None = None) -> tuple[list[sqlite3.Row], int]:
    """One page of documents: in `folder` (not its subfolders), or matching `search` anywhere in the topic."""
    t, ta = _in(topic)
    if search:
        where, args = "kind = 'doc' and (name like ? escape '\\' or folder like ? escape '\\')" + t, (*[_like(search)] * 2, *ta)
    else:
        where, args = "kind = 'doc' and folder = ?" + t, (folder, *ta)
    total = db.execute(f"select count(*) from items where {where}", args).fetchone()[0]
    rows = db.execute(f"select * from items where {where} order by lower(folder), lower(name) limit ? offset ?",
                      (*args, PAGE, (max(page, 1) - 1) * PAGE)).fetchall()
    return rows, total


def subfolders(db, folder: str, topic: int | None = None) -> list[str]:
    """Direct subfolders of `folder` ('' = top level), from every document's folder path."""
    prefix = f"{folder}/" if folder else ""
    out = set()
    t, ta = _in(topic)
    for (f,) in db.execute("select distinct folder from items where kind = 'doc' and folder like ?" + t, (f"{prefix}%", *ta)):
        rest = f[len(prefix):]
        if rest and f.startswith(prefix):  # LIKE treats '_' as a wildcard; check the prefix exactly
            out.add(prefix + rest.split("/")[0])
    return sorted(out, key=str.lower)


def folder_info(db, folder: str, topic: int | None = None) -> dict:
    """A folder row's summary, subfolders included: {'n': files, 'bytes': total size, 'date': newest}."""
    rows = in_folder(db, folder, topic)
    return {"n": len(rows), "bytes": sum(r["size"] or 0 for r in rows), "date": max((r["date"] or 0 for r in rows), default=0)}


def all_folders(db, _folder="", topic: int | None = None) -> list[str]:
    """Every documents folder path, parents included ('A/B' also gives 'A')."""
    t, ta = _in(topic)
    paths = {f[:i] for (f,) in db.execute("select distinct folder from items where kind = 'doc' and folder != ''" + t, ta)
             for i in [*(i for i, c in enumerate(f) if c == "/"), len(f)]}
    return sorted(paths, key=str.lower)


def movies(db, search: str, category: str | None = None, topic: int | None = None) -> list[sqlite3.Row]:
    """Newest first, one row per movie (a movie in parts is listed by its part 1). category: a name ('Anime'),
    '' for movies without one, None for all."""
    # ponytail: parts whose part 1 is gone don't list; only if part 1 is deleted outside osc
    where, args = "kind = 'movie' and part < 2 and (title like ? escape '\\' or name like ? escape '\\')", [_like(search)] * 2
    if category == "":
        where += " and tags = ''"
    elif category is not None:
        where, args = where + " and instr(tags, ?) > 0", [*args, f"|{category}|"]
    t, ta = _in(topic)
    return db.execute(f"select * from items where {where}{t} order by msg_id desc", [*args, *ta]).fetchall()


def episodes(db, show: str | None = None, search: str = "", topic: int | None = None) -> list[sqlite3.Row]:
    """Series episodes (one row each, by part 1), by show, season, episode. show: exactly one show, or None."""
    where, args = "kind = 'series' and part < 2 and (title like ? escape '\\' or name like ? escape '\\')", [_like(search)] * 2
    if show is not None:
        where, args = where + " and title = ?", [*args, show]
    t, ta = _in(topic)
    where, args = where + t, [*args, *ta]
    return db.execute(f"select * from items where {where} order by lower(title), season, episode, msg_id", args).fetchall()


def categories(db, topic: int | None = None) -> list[dict]:
    """Every movie category with how many movies have it, by name."""
    count: dict[str, int] = {}
    t, ta = _in(topic)
    for (tags,) in db.execute("select tags from items where kind = 'movie' and part < 2 and tags != ''" + t, ta):
        for c in tags.strip("|").split("|"):
            count[c] = count.get(c, 0) + 1
    return [{"name": c, "count": n} for c, n in sorted(count.items(), key=lambda x: x[0].lower())]


def in_folder(db, folder: str, topic: int | None = None) -> list[sqlite3.Row]:
    """Every document in a folder and its subfolders."""
    t, ta = _in(topic)
    return [r for r in db.execute("select * from items where kind = 'doc' and (folder = ? or folder like ?)" + t,
                                  (folder, f"{folder}/%", *ta)) if r["folder"] == folder or r["folder"].startswith(f"{folder}/")]


def forget(db, ids: list[int]) -> None:
    with db:
        db.executemany("delete from items where msg_id = ?", [(i,) for i in ids])


def plain_docs(db) -> list[sqlite3.Row]:
    """Documents and photos uploaded before encryption was turned on (or by other apps): Telegram can read them."""
    return db.execute("select * from items where kind in ('doc', 'photo') and enc = 0 order by msg_id").fetchall()


def photos(db) -> list[sqlite3.Row]:
    """Every photo, the newest upload first (by Telegram's date, not the file's)."""
    return db.execute("select * from items where kind = 'photo' order by date desc, msg_id desc").fetchall()


def by_topic(db) -> dict:
    """Each topic's files (a movie in parts counts once) and total size: {topic: {'n', 'bytes'}}."""
    return {t: {"n": n, "bytes": b or 0} for t, n, b in
            db.execute("select topic, sum(part < 2), sum(size) from items group by topic")}


def recent(db, search: str = "", limit: int = 50) -> list[sqlite3.Row]:
    """The newest files of every folder (a movie in parts once); with search, those whose name, title or folder has it.
    Home's search uses it."""
    where, args = "part < 2", []
    if search:
        where, args = where + " and (name like ? escape '\\' or title like ? escape '\\' or folder like ? escape '\\')", [_like(search)] * 3
    return db.execute(f"select * from items where {where} order by date desc, msg_id desc limit ?", [*args, limit]).fetchall()


def counts(db) -> dict:
    return {k: {"n": n, "bytes": b or 0} for k, n, b in
            db.execute("select kind, sum(part < 2), sum(size) from items group by kind")}
