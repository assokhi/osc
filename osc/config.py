"""Load and validate osc.toml. This is the input trust boundary: bad values stop here."""
import datetime
import os
import tomllib
from pathlib import Path


class ConfigError(Exception):
    pass


def home() -> Path:
    """Folder holding osc.toml, osc.db and logs. OSC_HOME overrides it (tests)."""
    if os.environ.get("OSC_HOME"):
        return Path(os.environ["OSC_HOME"])
    return Path(os.environ.get("APPDATA", Path.home())) / "osc"


EXAMPLE = """tg_chat = "-1001234567890"   # private group id (run: tdl chat ls)
docs_topic = 3                 # id of the "Documents" topic
dry_run_until = 2026-10-05     # --free only reports until this date (optional)
"""


def load() -> dict:
    path = home() / "osc.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no config file at {path}. Create it with:\n{EXAMPLE}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None

    chat = str(raw.get("tg_chat", "")).strip()
    if not chat.lstrip("-").isdigit():
        raise ConfigError("tg_chat: must be the numeric group id, e.g. \"-1001234567890\" (see: tdl chat ls)")

    topic = raw.get("docs_topic")
    if not isinstance(topic, int) or isinstance(topic, bool) or topic <= 0:
        raise ConfigError("docs_topic: must be a positive whole number (the Documents topic id)")

    dry = raw.get("dry_run_until")
    if dry is not None and not isinstance(dry, datetime.date):
        raise ConfigError("dry_run_until: must be a date like 2026-10-05 (no quotes)")

    return {"tg_chat": chat, "docs_topic": topic, "dry_run_until": dry}


def in_dry_run(cfg: dict, today: datetime.date | None = None) -> bool:
    until = cfg.get("dry_run_until")
    return until is not None and (today or datetime.date.today()) <= until
