"""osc.tg without Telegram: reading tdl's sign-in, what is sent, and every failure. Real Telethon, except its network."""
import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import socket
import struct
import tempfile
import threading
import types as pytypes
import unittest
import warnings
import zlib
from pathlib import Path
from unittest import mock

from telethon import errors, types

from osc import tg, tools

KEY = bytes(range(256))


def session(key=KEY, dc=5) -> bytes:
    b64 = lambda b: base64.b64encode(b).decode()
    return json.dumps({"Version": 1, "Data": {"DC": dc, "Addr": "", "AuthKey": b64(key),
                                              "AuthKeyID": b64(hashlib.sha1(KEY).digest()[-8:])}}).encode()


def page(flags: int, items: list, page_id=0) -> bytes:
    """One bbolt page. Leaf (2) items: (kind, key, value). Branch (1) items: (key, page id)."""
    head, body = b"", b""
    for i, item in enumerate(items):
        pos = 16 * (len(items) - i) + len(body)
        if flags == 1:
            head += struct.pack("<IIQ", pos, len(item[0]), item[1])
            body += item[0]
        else:
            head += struct.pack("<IIII", item[0], pos, len(item[1]), len(item[2]))
            body += item[1] + item[2]
    return struct.pack("<QHHI", page_id, flags, len(items), 0) + head + body


def fnv(b):
    h = 0xcbf29ce484222325
    for c in b:
        h = (h ^ c) * 0x100000001b3 % 2 ** 64
    return h


def bolt(entries: dict, inline=False, size=4096, newest=1) -> bytes:
    """A bbolt file with the bucket 'default': inside its parent, or as a two-level tree. The older header points at
    an empty page, so reading the wrong one shows."""
    items = [(0, k, v) for k, v in sorted(entries.items())]
    half = len(items) // 2
    pages = [b"", b"", page(2, []),
             page(2, [(1, b"default", struct.pack("<QQ", 0, 0) + page(2, items) if inline else struct.pack("<QQ", 4, 0))]),
             page(1, [(items[0][1], 5), (items[half][1], 6)]), page(2, items[:half]), page(2, items[half:])]
    for i in (0, 1):
        meta = struct.pack("<IIIIQQQQQ", 0xED0CDAED, 2, size, 0, 3 if i == newest else 2, 0, 0, 7, 10 + (i == newest))
        pages[i] = struct.pack("<QHHI", i, 4, 0, 0) + meta + struct.pack("<Q", fnv(meta))
    return b"".join(p.ljust(size, b"\0") for p in pages)


GOOD = {b"app": b"desktop", b"session": session(), b"peers:1": b"x", b"zz": b""}


class TgCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "default"
        self.file.write_bytes(bolt(GOOD))
        for p in (mock.patch.object(tools, "TDL_DATA", Path(tmp.name)), mock.patch.dict("os.environ", OSC_HOME=tmp.name)):
            p.start()
            self.addCleanup(p.stop)

    def fails(self, text, *args):
        with self.assertRaises(tools.ToolError) as e:
            tg.delete(*(args or (123, [1])))
        self.assertIn(text, str(e.exception))
        self.assertNotIn("\n", str(e.exception), "the app shows only the last line")


class LoginTest(TgCase):
    def test_reads_every_layout_of_the_file(self):
        for kw in ({}, {"inline": True}, {"newest": 0}, {"size": 16384}):
            self.file.write_bytes(bolt(GOOD, **kw))
            self.assertEqual(tg._login(), (5, KEY), kw)

    def test_a_half_written_header_is_skipped(self):
        data = bytearray(bolt({**GOOD, b"session": session(dc=2)}))
        data[16 + 20] ^= 1  # the older header (page size 4096 stays readable)
        self.file.write_bytes(data)
        self.assertEqual(tg._login()[0], 2)

    def test_signed_out_or_damaged_says_so(self):
        good = bolt(GOOD)
        loop = bytearray(good)
        struct.pack_into("<Q", loop, 4 * 4096 + 16 + 8, 4)  # a page that leads to itself
        bad = [b"", b"\0" * 9000, good[:8192], good[:5 * 4096], bytes(loop), bolt({b"app": b"desktop", b"x": b""})]
        bad += [bolt({**GOOD, **x}) for x in ({b"app": b"other"}, {b"session": b"{"}, {b"session": b"[]"},
                                              {b"session": session(dc=9)}, {b"session": session(KEY[:-1] + b"x")},
                                              {b"session": session(b"short")})]
        for i, data in enumerate(bad):
            with self.subTest(i):
                self.file.write_bytes(data)
                self.fails("signed out")
        self.file.unlink()
        self.fails("signed out")

    def test_login_file_held_by_another_program(self):
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.fails("busy")


class SendTest(TgCase):
    """What reaches Telegram, with only the network calls of the real client replaced."""

    def run_with(self, call, *answers):
        """Run call() and return (requests sent, the key the connection would use). answers: errors to raise, in turn."""
        sent, answers, used = [], list(answers), []

        async def connect(client):
            used.append(client._sender.auth_key.key)

        async def dialogs(client):
            for id_ in (7, 123):
                yield pytypes.SimpleNamespace(entity=types.Channel(id=id_, title="g", photo=None, date=None, access_hash=id_ * 2))

        async def send(client, request):
            sent.append(request)
            if answers and (e := answers.pop(0)):
                raise e(request) if isinstance(e, type) and issubclass(e, errors.RPCError) else e

        async def bye(client):
            used.append("closed")
        with mock.patch.multiple(tg.TelegramClient, connect=connect, iter_dialogs=dialogs, __call__=send, disconnect=bye):
            try:
                call()
            finally:
                self.assertEqual(used, [KEY, "closed"], "uses tdl's sign-in, and always closes the connection")
        return sent

    def test_deletes_go_a_hundred_at_a_time(self):
        ids = list(range(1, 251))
        sent = self.run_with(lambda: tools.delete_messages("123", ids))
        self.assertEqual([len(r.id) for r in sent], [100, 100, 50])
        self.assertEqual([i for r in sent for i in r.id], ids)
        self.assertEqual({(r.channel.channel_id, r.channel.access_hash) for r in sent}, {(123, 246)})

    def test_edit_sends_the_caption_as_it_is(self):
        [r] = self.run_with(lambda: tools.edit_captions("123", {9: "R&D <b>/ünï 📄.pdf"}, id))
        self.assertEqual((r.peer.channel_id, r.peer.access_hash, r.id, r.message), (123, 246, 9, "R&D <b>/ünï 📄.pdf"))

    def test_a_move_is_one_connection_and_knows_how_far_it_got(self):
        done, caps = [], {i: f"New/{i}.pdf" for i in range(1, 6)}
        sent = self.run_with(lambda: tools.edit_captions("123", caps, done.append), errors.MessageNotModifiedError)
        self.assertEqual({r.id: r.message for r in sent}, caps, "one that already has the caption doesn't stop the rest")
        self.assertEqual(done, [1, 2, 3, 4, 5])
        done.clear()
        self.run_with(lambda: self.assertRaisesRegex(tools.ToolError, "2 minutes", tools.edit_captions, "123", caps, done.append),
                      None, None, errors.FloodWaitError(None, 90))
        self.assertEqual(done, [1, 2])

    def test_failures_say_what_to_do(self):
        for e, text in ((errors.FloodWaitError(None, 21), "again in 1 minute."), (errors.FloodWaitError(None, 3601), "in 61 minutes."),
                        (errors.AuthKeyUnregisteredError, "signed out"), (errors.SessionRevokedError, "signed out"),
                        (errors.AuthKeyDuplicatedError, "signed out"), (errors.AuthKeyNotFound(), "signed out"),
                        (errors.MediaCaptionTooLongError, "refused: The caption is too long"),
                        (errors.MessageDeleteForbiddenError, "refused: "), (ConnectionError("x"), "internet"),
                        (TimeoutError(), "internet"), (asyncio.CancelledError(), "internet")):
            with self.subTest(repr(e)):
                self.run_with(lambda e=e, text=text: self.fails(text), e)

    def test_a_failed_batch_stops_the_rest(self):
        sent = []
        with self.assertRaises(tools.ToolError):
            sent = self.run_with(lambda: tg.delete(123, list(range(300))), None, errors.ChatAdminRequiredError)
        self.assertEqual(sent, [])

    def test_group_that_is_gone(self):
        self.run_with(lambda: self.fails("can't see osc's group", 999, [1]))

    def test_a_new_key_is_refused(self):
        async def connect(client):  # what Telethon does when it has no key
            client.session.auth_key = tg.AuthKey(KEY[::-1])
        with mock.patch.multiple(tg.TelegramClient, connect=connect, disconnect=mock.AsyncMock()):
            self.fails("signed out")


class NetworkTest(TgCase):
    """Telethon's own network code against a server on this PC."""

    def setUp(self):
        super().setUp()
        logging.disable()  # Telethon reports each lost connection, and leaves its socket to Python to close
        warnings.simplefilter("ignore", ResourceWarning)
        self.addCleanup(logging.disable, logging.NOTSET)

    def server(self, answer: bytes):
        s = socket.create_server(("127.0.0.1", 0))

        def serve():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                with c, contextlib.suppress(OSError):
                    c.recv(4096)
                    c.sendall(answer)
                    while answer and c.recv(4096):  # keep it open until osc hangs up
                        pass
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(s.close)
        return s.getsockname()[1]

    def ask(self, port, text):
        real = tg.MemorySession.set_dc
        with mock.patch.object(tg, "STEP", 8), mock.patch.object(tg.MemorySession, "set_dc", lambda s, dc, _ip, _port: real(s, dc, "127.0.0.1", port)):
            self.fails(text)

    def test_offline(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        self.ask(port, "internet")

    def test_a_connection_that_keeps_dropping_does_not_hang(self):
        self.ask(self.server(b""), "internet")

    def test_telegram_forgot_the_key(self):
        body = struct.pack("<iii", 16, 0, -404)
        self.ask(self.server(body + struct.pack("<I", zlib.crc32(body))), "signed out")

    def test_too_many_connections(self):
        self.ask(self.server(struct.pack("<iii", -429, -429, -429)), "slow down")


if __name__ == "__main__":
    unittest.main()
