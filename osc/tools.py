"""The only place external commands are built. Always argument lists, never a shell string."""
import base64
import contextlib
import ctypes
import hashlib
import html
import json
import msvcrt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes as wt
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


BUSY = "Telegram is busy with another osc task (an upload or a video). Try again when it's done."
SIGNED_OUT = "This PC is signed out of Telegram. Open Settings and press Sign in again."
LONG = 6 * 3600  # a sync waits for its turn; the app's quick lookups pass a few seconds instead


@contextlib.contextmanager
def _one_tdl(wait: float):
    """tdl's login database admits one tdl at a time, so every osc process takes turns through this lock."""
    lock = Path(os.environ.get("OSC_HOME") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "osc") / "tdl.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a+") as f:
        f.seek(0)
        deadline = time.monotonic() + wait
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise ToolError(BUSY) from None
                time.sleep(0.5)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _run_tdl(args: list[str], wait: float, on_start=None) -> str:
    with _one_tdl(wait):
        return _run(_tdl() + args, on_start)


def _run(args: list[str], on_start=None) -> str:
    """Run to the end; on_start(pid) is told the process id first (upload progress reads it)."""
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                             errors="replace", creationflags=NO_WINDOW)
    except FileNotFoundError:
        raise ToolError(f"{args[0]} not found. Is it installed and on PATH? (see tools.lock)") from None
    if on_start:
        on_start(p.pid)
    out, err = p.communicate()
    if "used by another process" in out + err:  # a tdl outside osc holds the login database
        raise ToolError(BUSY)
    if p.returncode != 0 and "please login first" in out + err:  # never signed in, or ended from the phone
        raise ToolError(SIGNED_OUT)
    if p.returncode != 0:
        tail = "\n".join((err or out).strip().splitlines()[-5:])
        raise ToolError(f"{' '.join(args[:3])} ... failed (exit {p.returncode}):\n{tail}")
    return out


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOps", "WriteOps", "OtherOps", "Read", "Written", "Other")]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wt.HANDLE
_k32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
_k32.GetProcessIoCounters.argtypes = (wt.HANDLE, ctypes.POINTER(_IoCounters))
_k32.CloseHandle.argtypes = (wt.HANDLE,)


def bytes_read(pid: int) -> int:
    """Bytes a process has read from disk so far (0 if it's gone). tdl reads a file as it sends it, so this is
    upload progress without depending on tdl's console output."""
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return 0
    try:
        io = _IoCounters()
        return io.Read if _k32.GetProcessIoCounters(h, ctypes.byref(io)) else 0
    finally:
        _k32.CloseHandle(h)


def caption_expr(text: str) -> str:
    """tdl evaluates --caption as an expression, then parses the result as HTML.
    So: escape for HTML first, then wrap as a quoted string literal."""
    return json.dumps(html.escape(text, quote=False), ensure_ascii=False)


def upload(chat: str, topic: int, path: str, caption: str, on_start=None) -> None:
    # No --rm (osc alone decides deletes) and no --photo (keep original bytes).
    # ponytail: one tdl process per file; batch several -p per call if M0 shows startup cost matters
    # tdl parses -p as CSV, so a comma would split the path; Windows paths can't contain '"'.
    _run_tdl(["up", "-c", chat, "--topic", str(topic), "-p", f'"{path}"', "--caption", caption_expr(caption)], LONG,
             on_start)


def export(chat: str, topic: int, wait: float = LONG, last: int = 1000000) -> dict[int, dict]:
    """The topic's newest `last` media messages -> {msg_id: {"name", "size", "text", "date"}}."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "export.json"
        _run_tdl(["chat", "export", "-c", chat, "--topic", str(topic),
                  "-T", "last", "-i", str(last), "--with-content", "--raw", "-o", str(out)], wait)
        data = json.loads(out.read_text(encoding="utf-8"))
    return {m["id"]: {"name": m.get("file", ""), "size": raw_size(m.get("raw")), "text": m.get("text", ""),
                      "date": m.get("date")}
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


def groups(wait: float = 20) -> list[dict]:
    """Groups with Topics on: [{"id", "name", "topics": [{"id", "title"}]}]. ToolError if logged out/offline."""
    out = _run_tdl(["chat", "ls", "-o", "json"], wait)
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


_u32, _ole = ctypes.WinDLL("user32"), ctypes.WinDLL("ole32")
_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_u32.EnumWindows.argtypes = [_ENUM, wt.LPARAM]
_u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_u32.IsWindowVisible.argtypes = [wt.HWND]
_u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_ole.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_ole.CoCreateInstance.restype = ctypes.HRESULT
_ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_CANCELLED = 0x800704C7  # HRESULT_FROM_WIN32(ERROR_CANCELLED)


def window_of(pid: int, title: str = "osc") -> int | None:
    """The visible top-level window of a process (the Edge app window), preferring the one titled `title`."""
    found = []

    def each(h, _):
        p = wt.DWORD()
        _u32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and _u32.IsWindowVisible(h):
            buf = ctypes.create_unicode_buffer(64)
            _u32.GetWindowTextW(h, buf, 64)
            found.append((buf.value != title, h))
        return True

    _u32.EnumWindows(_ENUM(each), 0)
    return min(found)[1] if found else None


def _guid(s: str):
    g = (ctypes.c_byte * 16)()
    ctypes.oledll.ole32.CLSIDFromString(s, g)
    return g


def _com(obj, index: int, argtypes: list, *args):
    """Call method `index` of a COM object's vtable (IUnknown: 0-2)."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])(obj, *args)


def _item_path(item) -> str:
    text = ctypes.c_void_p()
    _com(item, 5, [wt.DWORD, ctypes.POINTER(ctypes.c_void_p)], 0x80058000, ctypes.byref(text))  # FILESYSPATH
    try:
        return ctypes.wstring_at(text.value)
    finally:
        _ole.CoTaskMemFree(text)


def pick_files(owner: int | None = None) -> list[str]:
    """Windows' Open dialog with multi-select (IFileOpenDialog), owned by the osc window so it opens in front of
    it and disables it while open. A web page can't see full paths, so the server shows this. [] = cancelled."""
    ctypes.oledll.ole32.CoInitializeEx(None, 2)  # apartment-threaded, required for shell dialogs
    try:
        dlg = ctypes.c_void_p()
        _ole.CoCreateInstance(_guid("{DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7}"), None, 1,
                              _guid("{d57c7288-d4ad-4768-be02-9d969532d960}"), ctypes.byref(dlg))
        try:
            opts = wt.DWORD()
            _com(dlg, 10, [ctypes.POINTER(wt.DWORD)], ctypes.byref(opts))              # GetOptions
            _com(dlg, 9, [wt.DWORD], opts.value | 0x200 | 0x40 | 0x1000)                  # MULTISELECT|FILESYSTEM|MUSTEXIST
            _com(dlg, 17, [wt.LPCWSTR], "Choose files to upload to Telegram")             # SetTitle
            _com(dlg, 18, [wt.LPCWSTR], "Choose")                                         # SetOkButtonLabel
            try:
                _com(dlg, 3, [wt.HWND], owner)                                            # Show (modal)
            except OSError as e:
                if (e.winerror or 0) & 0xFFFFFFFF == _CANCELLED:
                    return []
                raise
            items, n = ctypes.c_void_p(), wt.DWORD()
            _com(dlg, 27, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(items))         # GetResults
            try:
                _com(items, 7, [ctypes.POINTER(wt.DWORD)], ctypes.byref(n))              # IShellItemArray.GetCount
                paths = []
                for i in range(n.value):
                    item = ctypes.c_void_p()
                    _com(items, 8, [wt.DWORD, ctypes.POINTER(ctypes.c_void_p)], i, ctypes.byref(item))  # GetItemAt
                    try:
                        paths.append(_item_path(item))
                    finally:
                        _com(item, 2, [])                                                 # Release
                return paths
            finally:
                _com(items, 2, [])
        finally:
            _com(dlg, 2, [])
    finally:
        ctypes.oledll.ole32.CoUninitialize()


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


def open_app() -> None:
    """Start the osc window as its own process (pythonw: no console), independent of this terminal."""
    subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")), "-m", "osc.app"],
                     cwd=Path(__file__).resolve().parent.parent, creationflags=subprocess.DETACHED_PROCESS)


EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"


def open_window(url: str, profile: Path) -> subprocess.Popen | None:
    """Edge app window with its own profile, so it is its own process and ends when closed (runbook A0)."""
    if not EDGE.is_file():
        return None
    # Edge's own downloads (Wallet, entity extraction, component updates) grew the profile to ~480 MB and
    # doubled its RAM; osc needs none of them. Measured 128 -> 48 MB and 14 -> 8 processes.
    return subprocess.Popen([str(EDGE), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                             "--no-default-browser-check", "--window-size=980,760", "--disable-component-update",
                             "--disable-background-networking", "--disable-sync", "--no-pings",
                             ("--disable-features=msEdgeEntityExtraction,EdgeWallet,msWalletCheckout,msShoppingTrigger,"
                              "EdgeCollections,msEdgeSidebar,Translate,OptimizationHints,"
                              "OptimizationGuideModelDownloading,msEdgeProvenance"),
                             "--disk-cache-size=10000000"])


def trim_profile(profile: Path) -> None:
    """Empty the window's Edge profile except Local Storage (the theme); Edge rebuilds its caches next start."""
    for p in [*profile.glob("*"), *(profile / "Default").glob("*")]:
        if p.name not in ("Default", "Local Storage"):
            remove_own(p)


def downloads_dir() -> Path:
    """The user's Downloads folder (a known folder: it can be moved, e.g. to another drive)."""
    p = ctypes.c_wchar_p()
    ctypes.oledll.shell32.SHGetKnownFolderPath(_guid("{374DE290-123F-4565-9164-39C4925E467B}"), 0, None,
                                               ctypes.byref(p))
    try:
        return Path(p.value)
    finally:
        _ole.CoTaskMemFree(p)


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str, fallback: str) -> str:
    """A caption is text anyone in the group can write: keep only a plain, valid Windows file name."""
    name = "".join("_" if c in r'<>:"/\|?*' or ord(c) < 32 else c for c in name.replace("\\", "/").split("/")[-1])
    name = name.strip().rstrip(". ")
    return fallback if not name or name.split(".")[0].upper() in _RESERVED else name


def free_path(folder: Path, name: str) -> Path:
    """folder/name, or 'name (1).ext', 'name (2).ext'... : never overwrite (T-18)."""
    stem, ext = os.path.splitext(name)
    path, n = folder / name, 0
    while path.exists():
        n += 1
        path = folder / f"{stem} ({n}){ext}"
    return path


def download(chat: str, msg_id: int, name: str, folder: Path | None = None) -> Path:
    """Save one message's file to `folder` (default: Downloads) under `name`, never overwriting.
    tdl names it by message id; osc renames it."""
    with tempfile.TemporaryDirectory() as d:
        _run_tdl(["dl", "-u", f"https://t.me/c/{chat}/{msg_id}", "-d", d, "--template", "{{ .MessageID }}"], 20)
        got = next(Path(d).iterdir(), None)
        if got is None:  # tdl skips a deleted message without an error (0.20.4)
            raise ToolError("That file isn't on Telegram any more. Press ⋯, then Refresh.")
        folder = folder or downloads_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = free_path(folder, safe_name(name, f"telegram-{msg_id}"))
        shutil.move(got, target)
    return target


def show_in_folder(path: Path) -> None:
    subprocess.Popen(["explorer", f"/select,{path}"])


def open_with_default_app(path: Path) -> None:
    os.startfile(path)  # Word for .docx, PowerPoint for .pptx, … whatever Windows has set


# --- streaming (docs/plan 09, G-6/G-8) ---------------------------------------------------------------------------
LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "osc"  # machine-local things osc makes for itself
TDL_DATA = Path.home() / ".tdl" / "data"  # tdl's default login storage (`tdl --help`: --storage path)


def remove_own(path: Path) -> None:
    """Delete something osc made for itself (a login copy, temporary copies). Anything outside osc's own
    folder is refused, so this can never touch a user file."""
    path, own = Path(path).resolve(), LOCAL.resolve()
    if own not in path.parents:
        raise ValueError(f"refusing to delete {path}: not inside {own}")
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)  # a file still open in Word stays; the next start retries
    elif path.exists():
        with contextlib.suppress(OSError):
            path.unlink()


def copy_login(dest: Path) -> None:
    """A private copy of the tdl login for a stream, so the original stays free for uploads and lists."""
    with _one_tdl(20):  # never while another tdl is writing it
        for _ in range(20):  # the last stream's copy: a file just let go (tdl exiting, antivirus) stays locked a moment
            remove_own(dest)
            if not dest.exists():
                break
            time.sleep(0.25)
        shutil.copytree(TDL_DATA, dest, dirs_exist_ok=True)  # anything still left is overwritten, not an error


def serve(chat: str, msg_ids: list[int], port: int, login: Path) -> subprocess.Popen:
    """tdl's stream server for some messages, each at /<chat>/<msg id>. It runs on a login copy, so it doesn't take
    the shared tdl turn. It listens on every network interface: the caller checks the firewall rule first."""
    # ponytail: a comma in the login path would split tdl's --storage option; only if a Windows user name has one
    urls = [a for mid in msg_ids for a in ("-u", f"https://t.me/c/{chat}/{mid}")]
    return subprocess.Popen(_tdl() + ["dl", *urls, "--serve", "--port", str(port),
                                      "--storage", f"type=bolt,path={login}"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)


def download_all(chat: str, msg_ids: list[int], folder: Path, login: Path) -> subprocess.Popen:
    """Many messages' files over one connection, each saved as folder/<msg id> once it's whole (.tmp until then). On a
    login copy, like serve(). A deleted message is skipped. --restart: never a question about an unfinished download."""
    urls = [a for mid in msg_ids for a in ("-u", f"https://t.me/c/{chat}/{mid}")]
    return subprocess.Popen(_tdl() + ["dl", *urls, "-d", str(folder), "--template", "{{ .MessageID }}", "--restart",
                                      "--storage", f"type=bolt,path={login}"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)


def stop_orphan_streams(marker: str) -> None:
    """A stream server left over from a crash still holds the port: stop the tdl whose login copy is `marker`."""
    with contextlib.suppress(ToolError):
        _ps("Get-CimInstance Win32_Process -Filter \"Name='tdl.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like {_q('*' + marker + '*')} }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")


def delete_messages(chat: str, ids: list[int]) -> None:
    """Delete messages from the group with the tdl login (tdl has no delete).
    The ONLY place osc deletes anything on Telegram; the app passes only ids from its own catalog."""
    from osc import tg  # not at the top: Telethon is slow to load, and most sessions never need it
    with _one_tdl(60):
        tg.delete(int(chat), ids)


def edit_captions(chat: str, captions: dict[int, str], done) -> None:
    """Replace messages' captions (a move: folders and categories live in captions), calling done(id) after each.
    The files stay.
    The ONLY place osc edits anything on Telegram; the app passes only ids from its own catalog."""
    from osc import tg
    with _one_tdl(60):
        tg.edit(int(chat), captions, done)


# --- movies (docs/plan 09, G-7) ----------------------------------------------------------------------------------
INSTALLED_MPV = INSTALLED_TDL.parent / "mpv" / "mpv.exe"


def mpv_exe() -> Path | None:
    """The installer's mpv, else one on PATH, else a winget/installer copy in Program Files."""
    found = shutil.which("mpv")
    for p in (INSTALLED_MPV, Path(found) if found else None,
              Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "MPV Player" / "mpv.exe"):
        if p and p.with_name("mpv.exe").is_file():
            return p.with_name("mpv.exe")
    return None


def _need_mpv() -> Path:
    mpv = mpv_exe()
    if mpv is None:
        raise ToolError("mpv (the video player) is missing. Run the install line again.")
    return mpv


def grab_poster(url: str, out: Path) -> float | None:
    """One frame from 10% into a stream, saved as a JPEG poster. Returns the length in seconds (for resume bars).
    mpv.com is the console twin of mpv.exe: it prints the length marker (D3: 1.7 s on a real stream)."""
    mpv = _need_mpv()
    com = mpv.with_name("mpv.com")
    with tempfile.TemporaryDirectory() as d:
        p = subprocess.run([str(com if com.is_file() else mpv), "--no-config", "--quiet", "--no-audio", "--no-sub",
                            "--start=10%", "--frames=1", "--vo=image", "--vo-image-format=jpg", "--vo-image-jpeg-quality=85",
                            "--vf=scale=640:-2", f"--vo-image-outdir={d}", "--term-playing-msg=OSC-DURATION=${=duration}", url],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
                           creationflags=NO_WINDOW)
        img = next(Path(d).glob("*.jpg"), None)
        if img is None:
            raise ToolError("mpv couldn't take a frame from the stream.")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(img, out)
    m = re.search(r"OSC-DURATION=([\d.]+)", p.stdout)
    return float(m[1]) if m else None


def to_jpeg(src, out: Path, box: int, fill: bool = True) -> None:
    """A picture as a JPEG, upright by its EXIF (mpv decodes HEIC too). fill: the short side becomes `box` (a
    thumbnail cropped square in the grid); else the long side is at most `box` (a whole photo, to view)."""
    mpv = _need_mpv()
    com = mpv.with_name("mpv.com")
    with tempfile.TemporaryDirectory() as d:
        try:
            subprocess.run([str(com if com.is_file() else mpv), "--no-config", "--really-quiet", "--no-audio",
                            "--frames=1", "--vo=image", "--vo-image-format=jpg", "--vo-image-jpeg-quality=85",
                            f"--vf=scale=w={box}:h={box}:force_original_aspect_ratio={'increase' if fill else 'decrease'}",
                            f"--vo-image-outdir={d}", "--", str(src)],
                           capture_output=True, timeout=60, check=False, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise ToolError("mpv took too long to read the picture.") from None
        img = next(Path(d).glob("*.jpg"), None)
        if img is None:
            raise ToolError("mpv couldn't read this picture.")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(img, out)


# Windows' own PDF reader draws the page, so there's nothing to install. The paths go in as environment variables:
# a file name can hold any quote PowerShell knows.
PDF_PAGE = """$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapEncoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$as = [WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$op = $as | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }
$act = $as | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' }
$file = $op.MakeGenericMethod([Windows.Storage.StorageFile]).Invoke($null, @([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:OSC_SRC))).Result
$pdf = $op.MakeGenericMethod([Windows.Data.Pdf.PdfDocument]).Invoke($null, @([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file))).Result
$page = $pdf.GetPage(0)
$how = New-Object Windows.Data.Pdf.PdfPageRenderOptions
$how.DestinationWidth = 480
$how.BitmapEncoderId = [Windows.Graphics.Imaging.BitmapEncoder]::JpegEncoderId
$mem = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
$act.Invoke($null, @($page.RenderToStreamAsync($mem, $how))).Wait()
$to = [IO.File]::Create($env:OSC_OUT)
[IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($mem.GetInputStreamAt(0)).CopyTo($to)
$to.Close()"""


def pdf_jpeg(src, out: Path) -> None:
    """The first page of a PDF as a JPEG. One with a password, or damaged, is a ToolError."""
    with tempfile.TemporaryDirectory() as d:
        img = Path(d) / "page.jpg"
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PDF_PAGE], capture_output=True, timeout=60,
                               check=False, creationflags=NO_WINDOW, env={**os.environ, "OSC_SRC": str(Path(src).resolve()), "OSC_OUT": str(img)})
        except (subprocess.TimeoutExpired, OSError):
            raise ToolError("Windows couldn't draw this PDF.") from None
        if p.returncode or not img.is_file() or not img.stat().st_size:
            raise ToolError("Windows couldn't draw this PDF.")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(img, out)


def play(url: str, title: str, watch_later: Path) -> subprocess.Popen:
    """The movie in mpv's own window. osc picks where mpv keeps resume points, so it can read them back."""
    watch_later.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen([str(_need_mpv()), "--save-position-on-quit", f"--watch-later-dir={watch_later}",
                             f"--force-media-title={title}", "--force-window=immediate", "--window-maximized=yes", url])


def resume_point(watch_later: Path, url: str) -> tuple[float, float] | None:
    """(seconds, when saved) from mpv's resume file for `url`: the uppercase MD5 of the URL (runbook M0).
    mpv deletes it when a movie plays to the end, so None also means 'finished' or 'never started'."""
    f = watch_later / hashlib.md5(url.encode()).hexdigest().upper()
    try:
        text, saved = f.read_text(encoding="utf-8", errors="replace"), f.stat().st_mtime
    except OSError:
        return None
    m = re.search(r"^start=([\d.]+)", text, re.MULTILINE)
    return (float(m[1]), saved) if m else None
