"""Load and validate osc.toml. This is the input trust boundary: bad values stop here.

The Library is a list of folders, each one Telegram topic of the group. A folder with Stream on holds movies and
series (played without downloading); with it off it holds documents and photos (encrypted on this PC)."""
import json
import os
import tomllib
from pathlib import Path


class ConfigError(Exception):
    pass


def home() -> Path:
    """Folder holding osc.toml and osc.db. OSC_HOME overrides it (tests)."""
    if os.environ.get("OSC_HOME"):
        return Path(os.environ["OSC_HOME"])
    return Path(os.environ.get("APPDATA", Path.home())) / "osc"


def _topic(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def clean_name(name, topic: int) -> str:
    """A folder's name as shown: the topic's title on one line, at most 64 characters."""
    name = " ".join("".join(c if c.isprintable() else " " for c in str(name or "")).split())[:64].strip()
    return name or f"Topic {topic}"


def load() -> dict:
    """{"tg_chat": "123", "folders": [{"topic": 3, "name": "Documents", "stream": False}, ...]}"""
    path = home() / "osc.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}. Open osc and finish setup.") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path} isn't saved as UTF-8. Open it in Notepad and save it with the encoding UTF-8.") from None

    chat = str(raw.get("tg_chat", "")).strip()
    if not chat.lstrip("-").isdigit():
        raise ConfigError('tg_chat: must be the numeric ID shown by: tdl chat ls (e.g. "3933153761")')
    if "folders" not in raw and "docs_topic" in raw:  # osc 0.10 and older: one documents and one movies topic
        raw["folders"] = [{"topic": raw.get("docs_topic"), "name": "Documents", "stream": False},
                          {"topic": raw.get("movies_topic"), "name": "Movies", "stream": True}]
    folders = raw.get("folders")
    if not isinstance(folders, list) or not folders:
        raise ConfigError("folders: the Library needs at least one folder (a topic of the group)")
    out, seen = [], set()
    for f in folders:
        if not isinstance(f, dict) or not _topic(f.get("topic")) or not isinstance(f.get("stream", False), bool):
            raise ConfigError("folders: each needs topic = <a positive whole number> and stream = true or false")
        if f["topic"] in seen:
            raise ConfigError(f"folders: topic {f['topic']} is listed twice")
        seen.add(f["topic"])
        out.append({"topic": f["topic"], "name": clean_name(f.get("name"), f["topic"]), "stream": f.get("stream", False)})
    return {"tg_chat": chat, "folders": out}


def save(chat: int, folders: list[dict]) -> None:
    """folders: [{"topic", "name", "stream"}], topics already checked against the group by the caller."""
    if not folders or len({f["topic"] for f in folders}) != len(folders) or not all(_topic(f["topic"]) for f in folders):
        raise ConfigError("folders: at least one, each a different topic")
    lines = [f'tg_chat = "{chat}"']
    for f in folders:  # a JSON string is a valid TOML basic string
        lines += ["", "[[folders]]", f"topic = {int(f['topic'])}",
                  f"name = {json.dumps(clean_name(f.get('name'), f['topic']), ensure_ascii=False)}",
                  f"stream = {'true' if f.get('stream') else 'false'}"]
    path = home() / "osc.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)  # never a half-written settings file


def folder(cfg: dict, topic) -> dict | None:
    return next((f for f in cfg["folders"] if f["topic"] == topic), None)


def topic_for(cfg: dict, kind: str, topic=None) -> int:
    """The topic an upload of `kind` goes to: the folder the person picked, else the first folder that fits.
    Documents and photos need a folder with Stream off; movies and episodes one with Stream on."""
    stream = kind in ("movie", "series")
    f = (folder(cfg, topic) if _topic(topic) else None) if topic is not None else next((f for f in cfg["folders"] if f["stream"] == stream), None)
    if f is None or f["stream"] != stream:
        raise ValueError("Movies and series go in a folder with Stream on; documents and photos in one with Stream "
                         "off. Add one in Library (make the topic in the Telegram app first)." if f is None and
                         topic is None else "That folder doesn't take this kind of file. Pick another folder.")
    return f["topic"]
