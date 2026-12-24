"""Documents are encrypted on this PC before they go to Telegram, so Telegram only ever holds bytes it can't read.

AES-256-GCM comes from Windows' own cipher library (bcrypt.dll) and the key is kept with DPAPI (crypt32.dll): nothing
extra to install, nothing for Smart App Control to block. The key lives in %APPDATA%\\osc, which `osc uninstall` only
deletes when asked; the recovery code on paper is its only other copy.
"""
import base64
import binascii
import ctypes
import functools
import hashlib
import hmac
import os
import re
import secrets
from ctypes import wintypes as wt
from pathlib import Path

from osc import config

NONCE, TAG = 12, 16
# A file: MAGIC + 8 random bytes, then 1 MB chunks, each sealed (+16) with nonce = those 8 bytes + its number and the
# header + "is this the last chunk" as associated data: chunks can't be swapped, dropped or cut off unnoticed.
MAGIC, HEAD, CHUNK = b"osc1", 12, 1 << 20
SEALED = CHUNK + TAG
HIDDEN = "osc-enc "  # a caption that is an encrypted 'folder/name'
_bc = ctypes.WinDLL("bcrypt")
_c32 = ctypes.WinDLL("crypt32")
_k32 = ctypes.WinDLL("kernel32")
_k32.LocalFree.argtypes = [ctypes.c_void_p]
_AUTH_FAILED = 0xC000A002 - (1 << 32)  # STATUS_AUTH_TAG_MISMATCH, as the signed NTSTATUS bcrypt returns


class CryptError(ValueError):  # a ValueError, so the page shows the message
    pass


class _AuthInfo(ctypes.Structure):  # BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO
    _fields_ = [("cbSize", wt.ULONG), ("dwInfoVersion", wt.ULONG), ("pbNonce", ctypes.c_void_p), ("cbNonce", wt.ULONG),
                ("pbAuthData", ctypes.c_void_p), ("cbAuthData", wt.ULONG), ("pbTag", ctypes.c_void_p), ("cbTag", wt.ULONG),
                ("pbMacContext", ctypes.c_void_p), ("cbMacContext", wt.ULONG), ("cbAAD", wt.ULONG),
                ("cbData", ctypes.c_ulonglong), ("dwFlags", wt.ULONG)]


class _Blob(ctypes.Structure):  # DATA_BLOB
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.c_void_p)]


def _ok(status: int, what: str) -> None:
    if status:
        raise CryptError(f"Windows couldn't {what} (0x{status & 0xFFFFFFFF:08X}).")


@functools.cache
def _aes() -> ctypes.c_void_p:
    h = ctypes.c_void_p()
    _ok(_bc.BCryptOpenAlgorithmProvider(ctypes.byref(h), "AES", None, 0), "start AES")
    mode = ctypes.create_unicode_buffer("ChainingModeGCM")
    _ok(_bc.BCryptSetProperty(h, "ChainingMode", mode, ctypes.sizeof(mode), 0), "switch AES to GCM")
    return h


def _gcm(encrypt: bool, key: bytes, nonce: bytes, data: bytes, aad: bytes, tag: bytes = bytes(TAG)) -> tuple[bytes, bytes]:
    if len(key) != 32 or len(nonce) != NONCE:
        raise CryptError("Bad key or nonce.")
    hk = ctypes.c_void_p()
    _ok(_bc.BCryptGenerateSymmetricKey(_aes(), ctypes.byref(hk), None, 0, key, 32, 0), "load the key")
    try:
        n, a, t = (ctypes.create_string_buffer(b, len(b) or 1) for b in (nonce, aad, tag))
        info = _AuthInfo(cbSize=ctypes.sizeof(_AuthInfo), dwInfoVersion=1, pbNonce=ctypes.addressof(n), cbNonce=NONCE,
                         pbAuthData=ctypes.addressof(a) if aad else None, cbAuthData=len(aad),
                         pbTag=ctypes.addressof(t), cbTag=TAG)
        out, got = ctypes.create_string_buffer(len(data) or 1), wt.ULONG()
        status = (_bc.BCryptEncrypt if encrypt else _bc.BCryptDecrypt)(
            hk, data, len(data), ctypes.byref(info), None, 0, out, len(data), ctypes.byref(got), 0)
        if status == _AUTH_FAILED:
            raise CryptError("This file was changed or damaged on Telegram, or it was encrypted with another key.")
        _ok(status, "encrypt" if encrypt else "decrypt")
        return out.raw[:got.value], t.raw
    finally:
        _bc.BCryptDestroyKey(hk)


def seal(key: bytes, nonce: bytes, data: bytes, aad: bytes = b"") -> bytes:
    """AES-256-GCM: the ciphertext with its 16-byte tag after it. A nonce must never repeat under one key."""
    ct, tag = _gcm(True, key, nonce, data, aad)
    return ct + tag


def unseal(key: bytes, nonce: bytes, sealed: bytes, aad: bytes = b"") -> bytes:
    """seal() undone; raises CryptError if a single bit differs (data, tag, nonce, aad or key)."""
    if len(sealed) < TAG:
        raise CryptError("This file was cut short.")
    return _gcm(False, key, nonce, sealed[:-TAG], aad, sealed[-TAG:])[0]


def _dpapi(protect: bool, data: bytes) -> bytes:
    """Windows DPAPI: only this Windows account (on this PC) can unprotect what it protected."""
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.addressof(buf)), _Blob()
    fn = _c32.CryptProtectData if protect else _c32.CryptUnprotectData
    if not fn(ctypes.byref(src), "osc key" if protect else None, None, None, None, 1, ctypes.byref(out)):  # 1: no UI
        raise CryptError("Windows couldn't open this PC's key. Enter your recovery code in Settings.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _k32.LocalFree(out.pbData)


@functools.cache
def _keys(key: bytes) -> tuple[bytes, bytes, bytes]:
    """Separate keys from the one key: caption nonces, captions, files."""
    return tuple(hmac.digest(key, label, "sha256") for label in (b"osc name nonces", b"osc names", b"osc files"))


def hide(key: bytes, text: str) -> str:
    """A caption Telegram can't read. The same text always hides the same way (the nonce comes from the text), so a
    retried upload or a move still finds its caption; it shows Telegram only that two captions are equal."""
    data = text.encode()
    nonce = hmac.digest(_keys(key)[0], data, "sha256")[:NONCE]
    return HIDDEN + base64.urlsafe_b64encode(nonce + seal(_keys(key)[1], nonce, data)).decode()


def reveal(key: bytes, caption: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(caption.removeprefix(HIDDEN))
    except (binascii.Error, ValueError):
        raise CryptError("This caption isn't one osc encrypted.") from None
    return unseal(_keys(key)[1], raw[:NONCE], raw[NONCE:]).decode()


def _chunks(plain: int) -> int:
    return max(1, -(-plain // CHUNK))


def sealed_size(plain: int) -> int:
    return HEAD + _chunks(plain) * TAG + plain


def plain_size(sealed: int) -> int:
    n = -(-(sealed - HEAD) // SEALED)
    return sealed - HEAD - n * TAG


def _nonce(head: bytes, idx: int) -> bytes:
    return head[4:] + idx.to_bytes(4, "big")


def encrypt_file(key: bytes, src: str | Path, dst: Path) -> None:
    """src encrypted into dst. Then dst is decrypted again and compared with what was read: a file only goes to
    Telegram once osc has proved it opens back to the same bytes (the PC copy may be deleted after)."""
    fk, head = _keys(key)[2], MAGIC + secrets.token_bytes(8)
    size, digest = os.path.getsize(src), hashlib.sha256()
    n = _chunks(size)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(src, "rb") as f, open(dst, "wb") as out:
        out.write(head)
        for idx in range(n):
            pt = f.read(CHUNK)
            if len(pt) != min(CHUNK, size - idx * CHUNK):
                raise CryptError("The file changed while it was being encrypted. Pick it again.")
            digest.update(pt)
            out.write(seal(fk, _nonce(head, idx), pt, head + bytes([idx == n - 1])))
        if f.read(1):
            raise CryptError("The file changed while it was being encrypted. Pick it again.")
    check = hashlib.sha256()
    for piece in plain_range(key, _file_reader(dst), dst.stat().st_size, 0, size - 1):
        check.update(piece)
    if check.digest() != digest.digest():
        raise CryptError("The encrypted copy didn't open back to the same file, so nothing was uploaded.")


def _file_reader(path: Path):
    def read(first: int, last: int):
        with open(path, "rb") as f:
            f.seek(first)
            left = last - first + 1
            while left > 0 and (chunk := f.read(min(8 << 20, left))):
                yield chunk
                left -= len(chunk)
    return read


def plain_range(key: bytes, read, sealed: int, first: int, last: int):
    """Plain bytes first..last of an encrypted file, from read(a, b): its sealed bytes a..b in pieces (Telegram's
    stream, or a local file). Only the chunks that hold the range are fetched and checked."""
    if sealed < HEAD + TAG:  # no whole chunk: it would read as an empty file
        raise CryptError("This file was cut short on Telegram.")
    fk, n = _keys(key)[2], -(-(sealed - HEAD) // SEALED)
    head = b"".join(read(0, HEAD - 1))
    if len(head) != HEAD or head[:4] != MAGIC:
        raise CryptError("This isn't a file osc encrypted.")
    c0, c1 = first // CHUNK, last // CHUNK
    buf, idx = bytearray(), c0

    def plain(sealed_chunk: bytes) -> bytes:
        pt = unseal(fk, _nonce(head, idx), sealed_chunk, head + bytes([idx == n - 1]))
        return pt[max(first - idx * CHUNK, 0):last - idx * CHUNK + 1]

    for piece in read(HEAD + c0 * SEALED, min(sealed, HEAD + (c1 + 1) * SEALED) - 1):
        buf += piece
        while len(buf) >= SEALED:
            yield plain(bytes(buf[:SEALED]))
            del buf[:SEALED]
            idx += 1
    if buf:
        yield plain(bytes(buf))
        idx += 1
    if idx != c1 + 1:
        raise CryptError("This file was cut short on Telegram.")


def decrypt_file(key: bytes, src: Path, dst: Path) -> None:
    """src decrypted into dst. Raises on damage with dst incomplete, so dst belongs in osc's own temporary folder
    (removed by the caller) and is moved to where the person sees it only after this returns."""
    size = src.stat().st_size
    with open(dst, "wb") as out:
        out.writelines(plain_range(key, _file_reader(src), size, 0, plain_size(size) - 1))


# --- the key and its recovery code ------------------------------------------------------------------------------
def key_path() -> Path:
    return config.home() / "key.dpapi"


def load_key() -> bytes | None:
    """This PC's key, or None if encryption was never set up. Raises CryptError if the key file can't be opened
    (another Windows account, or a password reset by an administrator)."""
    try:
        blob = key_path().read_bytes()
    except FileNotFoundError:
        return None
    key = _dpapi(False, blob)
    if len(key) != 32:
        raise CryptError("This PC's key file is damaged. Enter your recovery code in Settings.")
    return key


def status() -> str:
    """'on', 'off', or 'locked' (a key file this Windows account can't open)."""
    try:
        return "on" if load_key() else "off"
    except CryptError:
        return "locked"


def save_key(key: bytes) -> None:
    """Keep the key on this PC. Never replaces a different working key: documents encrypted with it would be lost.
    A key file this account can't open is kept aside (it may open again), not deleted."""
    path = key_path()
    try:
        old = load_key()
    except CryptError:
        os.replace(path, path.with_name("key.dpapi.unreadable"))
        old = None
    if old is not None and old != key:
        raise CryptError("This PC already has a different key. osc won't replace it.")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("key.dpapi.tmp")
    tmp.write_bytes(_dpapi(True, key))
    os.replace(tmp, path)  # all or nothing: a crash never leaves half a key


def code_of(key: bytes) -> str:
    """The recovery code: the key plus a 3-byte check, as 14 groups of 4 (base32: no 0/1/8/9 to misread)."""
    s = base64.b32encode(key + hashlib.sha256(key).digest()[:3]).decode()  # 35 bytes -> 56 letters, no padding
    return "-".join(s[i:i + 4] for i in range(0, 56, 4))


def letters(typed: str) -> str:
    """What was typed, as recovery-code letters: spaces, dashes and case don't matter; 0/1/8 read as O/I/B."""
    return re.sub(r"[^A-Z0-9]", "", typed.upper()).translate(str.maketrans("018", "OIB"))


def key_of(code: str) -> bytes:
    """The key back from a typed recovery code."""
    s = letters(code)
    if len(s) != 56 or not re.fullmatch(r"[A-Z2-7]+", s):
        raise CryptError("A recovery code has 14 groups of 4 letters and digits. Check it against your paper.")
    raw = base64.b32decode(s)
    if hashlib.sha256(raw[:32]).digest()[:3] != raw[32:]:
        raise CryptError("That code has a typo. Check each group against your paper.")
    return raw[:32]
