"""Documents are encrypted on this PC before they go to Telegram, so Telegram only ever holds bytes it can't read.

AES-256-GCM comes from Windows' own cipher library (bcrypt.dll) and the key is kept with DPAPI (crypt32.dll): nothing
extra to install, nothing for Smart App Control to block. The key lives in %APPDATA%\\osc, which `osc uninstall` only
deletes when asked; the recovery code on paper is its only other copy.
"""
import base64
import ctypes
import functools
import hashlib
import os
import re
from ctypes import wintypes as wt
from pathlib import Path

from osc import config

NONCE, TAG = 12, 16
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
