"""Load and validate osc.toml. This is the input trust boundary: bad values stop here."""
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


def load() -> dict:
    path = home() / "osc.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}. Open osc and finish setup.") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None

    chat = str(raw.get("tg_chat", "")).strip()
    if not chat.lstrip("-").isdigit():
        raise ConfigError('tg_chat: must be the numeric ID shown by: tdl chat ls (e.g. "3933153761")')
    out = {"tg_chat": chat}
    for key, what in (("docs_topic", "Documents"), ("movies_topic", "Movies")):
        topic = raw.get(key)
        if not isinstance(topic, int) or isinstance(topic, bool) or topic <= 0:
            raise ConfigError(f"{key}: must be a positive whole number (the {what} topic id)")
        out[key] = topic
    if out["docs_topic"] == out["movies_topic"]:
        raise ConfigError("docs_topic and movies_topic must be different topics")
    return out


def save(chat: int, docs_topic: int, movies_topic: int) -> None:
    path = home() / "osc.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'tg_chat = "{chat}"\ndocs_topic = {docs_topic}\nmovies_topic = {movies_topic}\n', encoding="utf-8")
