"""Stand-in for tdl in tests. Implements `up` and `chat export` against a JSON file (FAKE_TDL_STATE).
Output shape matches a real tdl v0.20.4 export (tests/fixtures/export_real.json)."""
import argparse
import csv
import html
import json
import os
import sys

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
    state["messages"].append({
        "id": state["next_id"], "topic": a.topic, "file": os.path.basename(path),
        "size": os.path.getsize(path), "text": html.unescape(json.loads(a.caption)),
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
        {"id": m["id"], "type": "message", "file": m["file"], "date": 1790000000 + m["id"], "text": m["text"],
         "raw": {"ID": m["id"], "Media": {"Document": {"Size": m["size"]}}}} for m in msgs]}
    with open(a.o, "w", encoding="utf-8") as f:
        json.dump(out, f)
elif args[:2] == ["osc", "delete"]:  # osc's tdl extension
    state = load()
    gone = {int(i) for i in args[3:]}
    state["messages"] = [m for m in state["messages"] if m["id"] not in gone]
    save(state)
    print(f"deleted {len(gone)}")
else:
    sys.exit(f"tdl_fake: unsupported command {args}")
