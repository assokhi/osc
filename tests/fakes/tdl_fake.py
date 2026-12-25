"""Stand-in for tdl in tests: `up`, `chat export` and `dl` (to a folder, or --serve with byte ranges), against a JSON file (FAKE_TDL_STATE) plus a copy of each uploaded file.
Output shape matches a real tdl v0.20.4 export (tests/fixtures/export_real.json)."""
import argparse
import csv
import html
import json
import os
import re
import shutil
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

state_path = os.environ["FAKE_TDL_STATE"]


def load():
    try:
        with open(state_path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"next_id": 1, "messages": []}


def save(state):
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)


args = sys.argv[1:]
if os.path.exists(state_path + ".signed_out") and args[:1] != ["login"]:  # word for word, tdl 0.20.4
    sys.exit("Error: callback:\n    github.com/gotd/td/telegram.(*Client).Run.func3\n"
             "        github.com/gotd/td@v0.140.0/telegram/connect.go:180\n  - not authorized. please login first")
if args[:1] == ["up"]:
    p = argparse.ArgumentParser()
    p.add_argument("-c")
    p.add_argument("--topic", type=int)
    p.add_argument("-p")
    p.add_argument("--caption")
    a = p.parse_args(args[1:])
    path = next(csv.reader([a.p]))[0]  # real tdl reads -p as CSV: an unquoted comma splits the path
    if not os.path.isfile(path):
        sys.exit(f"GetFileAttributesEx {path}: The system cannot find the file specified.")
    if os.environ.get("FAKE_TDL_FAIL_UP") and os.environ["FAKE_TDL_FAIL_UP"] in path:
        sys.exit("upload failed: simulated network error")
    state = load()
    shutil.copy(path, f"{state_path}.{state['next_id']}")  # what dl and --serve hand back
    state["messages"].append({
        "id": state["next_id"], "topic": a.topic, "file": os.path.basename(path),
        "size": os.path.getsize(path), "text": html.unescape(json.loads(a.caption)),
        "date": int(time.time()),
    })
    state["next_id"] += 1
    save(state)
elif args[:2] == ["chat", "export"]:
    p = argparse.ArgumentParser()
    p.add_argument("-c")
    p.add_argument("--topic", type=int)
    p.add_argument("-T")
    p.add_argument("-i")
    p.add_argument("-o")
    p.add_argument("--with-content", action="store_true")
    p.add_argument("--raw", action="store_true")
    a = p.parse_args(args[2:])
    msgs = [m for m in reversed(load()["messages"]) if m["topic"] == a.topic][:int(a.i)]  # newest first, like tdl
    out = {"id": 1234567890, "messages": [
        {"id": m["id"], "type": "message", "file": m["file"], "date": m.get("date", 1790000000 + m["id"]), "text": m["text"],
         "raw": {"ID": m["id"], "Media": {"Document": {"Size": m["size"]}}}} for m in msgs]}
    with open(a.o, "w", encoding="utf-8") as f:
        json.dump(out, f)
elif args[:1] == ["dl"]:
    p = argparse.ArgumentParser()
    p.add_argument("-u", action="append")
    p.add_argument("-d")
    p.add_argument("--template")
    p.add_argument("--serve", action="store_true")
    p.add_argument("--port", type=int)
    p.add_argument("--storage")
    p.add_argument("--restart", action="store_true")
    a = p.parse_args(args[1:])
    if a.storage and not os.path.isdir(a.storage.split("path=", 1)[1]):
        sys.exit("storage: login copy missing")
    if not a.serve:
        there = {m["id"] for m in load()["messages"]}
        with open(state_path + ".dl", "a", encoding="utf-8") as f:  # one line per run, for tests that count them
            f.write(f"{len(a.u)}\n")
        for msg in (int(u.rsplit("/", 1)[1]) for u in a.u):
            if msg in there:  # real tdl 0.20.4: a deleted message is skipped, exit 0
                part = os.path.join(a.d, f"{msg}.tmp")
                shutil.copy(f"{state_path}.{msg}", part)
                os.rename(part, part.removesuffix(".tmp"))  # --template "{{ .MessageID }}"
        time.sleep(float(os.environ.get("FAKE_TDL_LINGER", "0")))
        sys.exit(0)
    files = {}  # like real tdl 0.20.4: every -u message at /<chat>/<msg id>
    for u in a.u:
        chat, mid = u.rsplit("/", 2)[1:]
        with open(f"{state_path}.{mid}", "rb") as f:
            files[f"/{chat}/{mid}"] = f.read()

    class Serve(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                self.send_response(200)
                self.end_headers()
                return self.wfile.write(b"tdl serve")
            data = files.get(self.path)
            if data is None:
                self.send_response(404)
                self.end_headers()
                return None
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            lo, hi = (int(m[1]), int(m[2]) if m[2] else len(data) - 1) if m else (0, len(data) - 1)
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="x"')  # like real tdl
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(hi - lo + 1))
            if m:
                self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(data)}")
            self.end_headers()
            if m and m[2] and hi < len(data) - 1:
                return  # real tdl 0.20.4: a closed range gets headers and no body (D2 finding)
            self.wfile.write(data[lo:hi + 1])

        def log_message(self, *_):
            pass

    HTTPServer(("127.0.0.1", a.port), Serve).serve_forever()
else:
    sys.exit(f"tdl_fake: unsupported command {args}")
