"""The only place external commands are built. Always argument lists, never a shell string."""
import base64
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# The installer puts tdl in <install>\tools, next to <install>\python\python.exe (docs/plan 08).
INSTALLED_TDL = Path(sys.executable).resolve().parent.parent / "tools" / "tdl.exe"
NO_WINDOW = subprocess.CREATE_NO_WINDOW  # no console flashes when the app (pythonw) runs tools


class ToolError(Exception):
    pass


def tdl_exe() -> str | None:
    return str(INSTALLED_TDL) if INSTALLED_TDL.is_file() else shutil.which("tdl")


def _tdl() -> list[str]:
    # OSC_TDL lets tests swap in the fake: '["python", "tests/fakes/tdl_fake.py"]'
    return json.loads(os.environ["OSC_TDL"]) if os.environ.get("OSC_TDL") else [tdl_exe() or "tdl"]


def _run(args: list[str]) -> str:
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                           creationflags=NO_WINDOW)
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


def groups() -> list[dict]:
    """Groups with Topics on: [{"id", "name", "topics": [{"id", "title"}]}]. ToolError if logged out/offline."""
    out = _run(_tdl() + ["chat", "ls", "-o", "json"])
    chats = json.loads(out[out.index("["):])
    return [{"id": c["id"], "name": c.get("visible_name", ""), "topics": c["topics"]}
            for c in chats if c.get("topics")]


def login_qr() -> subprocess.Popen:
    """QR login with output piped to the app (runbook A0: the QR is plain text, redrawn after ESC[A)."""
    return subprocess.Popen(_tdl() + ["login", "-T", "qr"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)


def login_console() -> subprocess.Popen:
    """tdl asks the two-step password with a prompt that needs a real console (runbook A0)."""
    return subprocess.Popen(_tdl() + ["login", "-T", "qr"], creationflags=subprocess.CREATE_NEW_CONSOLE)


def _ps(script: str) -> str:
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + script])


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"  # PowerShell single-quoted literal


def pick_folder() -> str | None:
    """Native folder dialog, on top of the app window (a web page can't see full paths)."""
    out = _ps("Add-Type -AssemblyName System.Windows.Forms\n"
              "$o = New-Object System.Windows.Forms.Form -Property @{TopMost = $true}\n"
              "$d = New-Object System.Windows.Forms.FolderBrowserDialog -Property "
              "@{Description = 'Choose a folder for osc'}\n"
              "if ($d.ShowDialog($o) -eq 'OK') { $d.SelectedPath }")
    return out.strip() or None


_BLOCK_RULE = ("Get-NetFirewallApplicationFilter -Program $p -ErrorAction SilentlyContinue | Get-NetFirewallRule | "
               "Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' }")


def firewall_blocks(program: str) -> bool:
    return _ps(f"$p = {_q(program)}\n[bool]({_BLOCK_RULE})").strip() == "True"


def fix_admin(program: str) -> bool:
    """One UAC prompt: inbound block rule for tdl + Windows Time on and resynced (runbook M0). False if declined."""
    inner = (f"$p = {_q(program)}\n"
             f"if (-not ({_BLOCK_RULE})) {{ New-NetFirewallRule -DisplayName 'osc: block tdl inbound' "
             "-Direction Inbound -Program $p -Action Block | Out-Null }\n"
             "Set-Service w32time -StartupType Automatic; Start-Service w32time; w32tm /resync /force | Out-Null")
    enc = base64.b64encode(inner.encode("utf-16-le")).decode()
    try:
        _ps(f"Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
            f"-ArgumentList '-NoProfile','-EncodedCommand','{enc}'")
    except ToolError:
        return False
    return True


def osc_process(*args: str) -> subprocess.Popen:
    """Run the osc CLI as a child (the app reuses it, docs/plan 08 A-5). python.exe: pythonw has no stdout."""
    return subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), "-m", "osc", *args],
                            cwd=Path(__file__).resolve().parent.parent, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=NO_WINDOW)


EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"


def open_window(url: str, profile: Path) -> subprocess.Popen | None:
    """Edge app window with its own profile, so it is its own process and ends when closed (runbook A0)."""
    if not EDGE.is_file():
        return None
    return subprocess.Popen([str(EDGE), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                             "--no-default-browser-check", "--window-size=980,760"])
