#import "template.typ": *
#show: doc.with(title: "Backend Engineering", number: "03", owner: "Backend engineer")

= Project layout

```
osc/
  pyproject.toml        # entry point  osc = "osc.cli:main"
  osc/  cli.py  config.py  index.py  tools.py  pipeline.py  player.py
  tests/  test_*.py  fakes/tdl_fake.py  data/
  docs/plan/  docs/runbook-manual.md
  tools.lock            # pinned tdl / python / mpv / fzf
```

Runtime dependencies: *none* beyond the standard library. Development: `ruff` and `unittest`.

= Configuration: osc.toml

Folders aren't listed here. `osc add <folder> --kind …` stores them in the index. The file lives at `%APPDATA%\osc\osc.toml`.

```
tg_chat       = "-100xxxxxxxxxx"         # private group, topics on
docs_topic    = 3                        # "Documents" topic id  (M1)
movies_topic  = 2                        # "Movies" topic id     (M2)
series_topic  = 4                        # "Series" topic id     (M2, D-9)
serve_port    = 8765                     # fixed so mpv resume works
temp_dir      = "D:/osc-temp"            # --download fallback (M3)
temp_max_gb   = 3
dry_run_until = "2026-10-05"
```

`config.py` validates on load: paths exist and don't overlap; the chat id is numeric; the port is between 1024 and 65535; the numbers are in range. Errors exit with code 2 and name the field. *This is the input trust boundary.*

= External tool contracts

`tools.py` builds every command as an argument list with `shell=False`. Exit codes are always checked. *M0 confirms each row* and records real output in the runbook.

#table(
  columns: (auto, 1fr, 1fr),
  [Action], [Command], [osc relies on],
  [Upload], [`tdl up -c <chat> --topic <id> -p <file> --caption <expr>` (no `--rm`, no `--photo`)], [Exit 0],
  [Export (catalog + verify)], [`tdl chat export -c <chat> --topic <id> --with-content -o <json>` (all, or `-T last -i N` for verify)], [Per message: id, file name, size, caption text. *Field names fixed by a contract test.*],
  [Stream], [`tdl dl -u https://t.me/c/<chat>/<msg> --serve --port <port>`], [HTTP on `<port>` at `/<peer>/<msg>`, with seeking. Found in tdl v0.20.4 `app/dl/serve.go`.],
  [Play], [`mpv --save-position-on-quit --watch-later-dir=%LOCALAPPDATA%\osc\watch_later --force-media-title=<title> <url>`], [Blocks until closed. A resume file (MD5 of the URL) means unfinished; M0 verified mpv deletes it at end of file. osc chooses the folder, so no guessing mpv's config dir.],
  [Menu], [`fzf --prompt <p> --with-nth 2.. --delimiter \t` (items on stdin)], [The chosen line on stdout; exit 130 on Esc],
  [Download], [`tdl dl -f <export filtered to msg> -d <dir>`], [The file in `<dir>` (docs, and the `--download` fallback)],
)

= Core algorithms

== Store: scan, upload, free

- *Scan:* walk the sources; new or changed means size or mtime differs from the index.
- *Upload:* before uploading, look up the name and size in the topic export. If it's already there, record it and skip. Media uses `-l 1`; docs `-l 2 -t 4`.
- *Captions:* media get two lines: the display name (`Title (Year)` or `Show S01E03`, parsed from the file name; the show is the series subfolder) and the relative path, which keeps captions unique, lets `osc rebuild` work, and survives tdl renaming the file (M0). Docs keep the one-line relative path. If parsing fails, the display line is the file name.

```
def free_local(row):
    # ponytail: one fresh export per batch; per-file if Telegram-side deletes ever race us
    assert row.state == TG_OK
    assert os.stat(row.path) matches row.size, row.mtime
    assert fresh_export(row.topic_id) has (row.tg_msg_id, row.name, row.size)
    assert not dry_run()
    os.remove(row.path); index.mark_freed(row)        # one transaction
```

CI fails if a delete call appears anywhere except `free_local()` and the `temp_dir` cleanup.

== Catalog

On `osc` start: if the catalog is older than 10 minutes, or a sync ran since the last refresh, re-export each topic and upsert. Parse `show`, `season`, `episode` and `year` from the caption, falling back to the file name. The menus read only SQLite, so they're instant.

== Playback

```
def play(item):
    stop_orphan_serve(port)                         # left over from a crash
    tdl = spawn(["tdl","dl","-u",link(item),"--serve","--port",str(port)])
    try:
        wait_http_ok(f"http://127.0.0.1:{port}/", timeout=20)
        run(["mpv","--save-position-on-quit", f"--force-media-title={item.caption}", url(item)])
        history.update(item, finished = not resume_file_exists(url(item)))
    finally:
        tdl.terminate(); tdl.wait(5)                # always, even on Ctrl+C
```

*`--download` fallback:* `tdl dl` into `temp_dir`, play the local file, then delete it from `temp_dir` after mpv exits (temp only, never a source folder).

= Error handling policy

- *Transient* (network, FLOOD_WAIT, 5xx): back off (1, 2, 4 … 60 s, 5 tries), then exit 1 with state kept.
- *Serve didn't start / stream failed:* stop tdl, show the fallback command, exit 1.
- *Permanent* (config, missing tool, logged out, firewall rule missing): stop with the fix.
- *Mismatch* (the export disagrees on size): re-upload; never free.
- Logs go to `%LOCALAPPDATA%\osc\logs`, keeping the last 30.

= Milestone tasks

#table(
  columns: (auto, 1fr),
  [M], [Tasks],
  [M0], [✔ tools installed. `tdl login`; group and topics; the firewall rule; manual upload and export (save the JSON); `--serve` + mpv with seeking; check the mpv resume file; measure upload and stream speeds; write `docs/runbook-manual.md`.],
  [M1], [pyproject; `config.py`; `index.py`; scan; docs upload; export parser plus contract test; `free_local()`; dry-run; `osc add`, `osc sync`.],
  [M2], [Movies/series folders (video files as-is, D-8); one Series topic (D-9); two-line captions; the catalog; fzf and numbered menus; `player.py` serve→mpv life cycle; `osc`, `osc play`.],
  [M3], [After-play menu; history and Continue; `osc -c`; doc download; `--download` fallback; `status`, `doctor` (with the firewall check), `rebuild`; scheduling.],
)

#gate[Per milestone: tasks done, doc-06 T-cases green, `ruff` clean, and a red-team hour with no open S1 or S2 bugs.]
