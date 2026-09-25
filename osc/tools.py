"""The only place external commands are built. Always argument lists, never a shell string."""
import html
import json
import os
import subprocess
import tempfile
from pathlib import Path


class ToolError(Exception):
    pass


def _tdl() -> list[str]:
    # OSC_TDL lets tests swap in the fake: '["python", "tests/fakes/tdl_fake.py"]'
    return json.loads(os.environ["OSC_TDL"]) if os.environ.get("OSC_TDL") else ["tdl"]


def _run(args: list[str]) -> str:
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except FileNotFoundError:
        raise ToolError(f"{args[0]} not found. Is it installed and on PATH? (see tools.lock)") from None
    if p.returncode != 0:
        tail = "\n".join((p.stderr or p.stdout).strip().splitlines()[-5:])
        raise ToolError(f"{' '.join(args[:3])} ... failed (exit {p.returncode}):\n{tail}")
    return p.stdout


def caption_expr(text: str) -> str:
    """tdl evaluates --caption as an expression, then parses the result as HTML.
    So: escape for HTML first, then wrap as a quoted string literal."""
    return json.dumps(html.escape(text, quote=False), ensure_ascii=False)


def upload(chat: str, topic: int, path: str, caption: str) -> None:
    # No --rm (osc alone decides deletes) and no --photo (keep original bytes).
    # ponytail: one tdl process per file; batch several -p per call if M0 shows startup cost matters
    # tdl parses -p as CSV, so a comma would split the path; Windows paths can't contain '"'.
    _run(_tdl() + ["up", "-c", chat, "--topic", str(topic), "-p", f'"{path}"', "--caption", caption_expr(caption)])


def export(chat: str, topic: int) -> dict[int, dict]:
    """Every media message in the topic -> {msg_id: {"name", "size", "text"}}."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "export.json"
        _run(_tdl() + ["chat", "export", "-c", chat, "--topic", str(topic),
                       "-T", "last", "-i", "1000000", "--with-content", "--raw", "-o", str(out)])
        data = json.loads(out.read_text(encoding="utf-8"))
    return {m["id"]: {"name": m.get("file", ""), "size": raw_size(m.get("raw")), "text": m.get("text", "")}
            for m in data.get("messages", []) if m.get("type") == "message"}


def raw_size(raw) -> int | None:
    """File size from tdl's --raw message (gotd tg.Message as JSON).
    Unknown shape -> None, which osc treats as 'not verified' (never deletes on a guess)."""
    # Verified against a real export (docs/runbook-manual.md); locked by tests/fixtures/export_real.json.
    try:
        size = raw["Media"]["Document"]["Size"]
    except (KeyError, TypeError):
        return None
    return size if isinstance(size, int) else None
