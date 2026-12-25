"""The two things tdl can't do on Telegram: delete messages and change a caption. Telethon does them with the sign-in
tdl already saved on this PC. That sign-in opens the whole account: it stays in memory, never printed or saved.
Call these through tools.delete_messages and tools.edit_captions, which wait for osc's turn to use the sign-in."""
import asyncio
import base64
import contextlib
import hashlib
import json
import struct

from telethon import TelegramClient, errors, functions, types
from telethon.crypto import AuthKey
from telethon.sessions import MemorySession

from osc import tools

# Telegram keeps each account on one of five servers; the sign-in gives only its number.
SERVERS = {1: "149.154.175.53", 2: "149.154.167.51", 3: "149.154.175.100", 4: "149.154.167.91", 5: "91.108.56.130"}
SIGNED_OUT = "This PC is signed out of Telegram, so osc can't change anything there."
OFFLINE = "osc couldn't reach Telegram. Check your internet connection, then try again."
STEP = 60  # seconds for each step: on a connection that keeps dropping, Telethon would try again forever


def delete(chat: int, ids: list[int]) -> None:
    _ask(chat, lambda g: [functions.channels.DeleteMessagesRequest(types.InputChannel(g.id, g.access_hash), ids[i:i + 100])
                          for i in range(0, len(ids), 100)])  # Telegram takes at most 100 per call


def edit(chat: int, captions: dict[int, str], done) -> None:
    """All over one connection: Telegram asks osc to wait after about ten in half a minute. done(id) after each."""
    _ask(chat, lambda g: [functions.messages.EditMessageRequest(types.InputPeerChannel(g.id, g.access_hash), i, message=c)
                          for i, c in captions.items()], lambda r: done(r.id))


def _bucket(data: bytes, name: bytes) -> dict[bytes, bytes]:
    """The entries of one bucket in a bbolt file (tdl's storage): pages in a tree, found from the newest of two headers."""
    def checksum(b):  # FNV-1a, 64 bit
        h = 0xcbf29ce484222325
        for c in b:
            h = (h ^ c) * 0x100000001b3 % 2 ** 64
        return h

    def walk(page, at=0):
        flags, count = struct.unpack_from("<HH", page, at + 8)
        for e in range(at + 16, at + 16 + 16 * count, 16):
            if flags & 1:  # a branch: each entry is another page
                yield from walk(data, struct.unpack_from("<IIQ", page, e)[2] * size)
            else:
                kind, pos, k, v = struct.unpack_from("<IIII", page, e)
                yield kind, page[e + pos:e + pos + k], page[e + pos + k:e + pos + k + v]

    size = struct.unpack_from("<I", data, 24)[0]
    roots = []
    for at in (16, 16 + size):  # tdl writes the headers in turn, so one is whole even after a crash
        magic, version, _, _, root, _, _, _, tx, check = struct.unpack_from("<IIIIQQQQQQ", data, at)
        if (magic, version) == (0xED0CDAED, 2) and checksum(data[at:at + 56]) == check:
            roots.append((tx, root))
    top = {k: v for kind, k, v in walk(data, max(roots)[1] * size) if kind & 1}[name]
    root = struct.unpack_from("<Q", top)[0]
    return {k: v for _, k, v in (walk(data, root * size) if root else walk(top, 16))}  # a small one sits in its parent


def _login() -> tuple[int, bytes]:
    """(server number, key) of tdl's sign-in."""
    try:
        data = (tools.TDL_DATA / "default").read_bytes()
    except FileNotFoundError:
        raise tools.ToolError(SIGNED_OUT) from None
    except OSError:  # a tdl outside osc holds it
        raise tools.ToolError(tools.BUSY) from None
    try:
        saved = _bucket(data, b"default")
        s = json.loads(saved[b"session"])["Data"]
        key = base64.b64decode(s["AuthKey"])
        if (saved[b"app"] == b"desktop" and s["DC"] in SERVERS and len(key) == 256
                and hashlib.sha1(key).digest()[-8:] == base64.b64decode(s["AuthKeyID"])):
            return s["DC"], key
    except (KeyError, ValueError, TypeError, struct.error, RecursionError):
        pass  # signed out, or damaged
    raise tools.ToolError(SIGNED_OUT)


async def _send(chat: int, requests, done) -> None:
    dc, key = _login()
    session = MemorySession()
    session.set_dc(dc, SERVERS[dc], 443)
    session.auth_key = AuthKey(key)  # before the client is made: it takes the key then
    # The app and device tdl signed in as, so Telegram sees the same one.
    client = TelegramClient(session, 2040, "b18441a1ff607e10a989891a5462e627", device_model="Desktop",
                            system_version="Windows 10", app_version="4.2.4 x64", lang_code="en",
                            system_lang_code="en-US", receive_updates=False, connection_retries=2, request_retries=2,
                            flood_sleep_threshold=20, raise_last_call_error=True)
    try:
        async with asyncio.timeout(STEP) as limit:
            await client.connect()
            if session.auth_key.key != key:  # Telethon made a new, signed-out one
                raise errors.AuthKeyNotFound
            async for d in client.iter_dialogs():
                if isinstance(d.entity, types.Channel) and d.entity.id == chat:
                    break
            else:
                raise tools.ToolError("Your Telegram account can't see osc's group any more. Are you still in it?")
            for r in requests(d.entity):
                limit.reschedule(asyncio.get_running_loop().time() + STEP)
                with contextlib.suppress(errors.MessageNotModifiedError):  # the same caption again: nothing to do
                    await client(r)
                done(r)
    finally:
        await client.disconnect()


def _ask(chat: int, requests, done=lambda r: None) -> None:
    """Send requests(group) one after another. Every failure is a ToolError that says what to do."""
    try:
        asyncio.run(_send(chat, requests, done))
    except (errors.UnauthorizedError, errors.AuthKeyError, errors.AuthKeyNotFound):
        raise tools.ToolError(SIGNED_OUT) from None
    except (errors.FloodError, errors.InvalidBufferError) as e:  # the second: 429, refused before it was read
        minutes = -(-getattr(e, "seconds", 60) // 60)
        raise tools.ToolError(f"Telegram asks osc to slow down. Try again in {minutes} minute{'s' * (minutes != 1)}.") from None
    except errors.RPCError as e:
        raise tools.ToolError(f"Telegram refused: {str(e).split(' (caused by')[0]}") from None
    except (OSError, asyncio.CancelledError):  # Telethon cancels what was waiting when the connection is lost
        raise tools.ToolError(OFFLINE) from None
