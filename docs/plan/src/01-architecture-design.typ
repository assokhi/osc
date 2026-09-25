#import "template.typ": *
#show: doc.with(title: "Architecture & Design", number: "01", owner: "Architect")

#let box_(t) = box(stroke: 0.8pt + accent, fill: soft, inset: 6pt, radius: 3pt, text(9pt, t))
#let arr = text(fill: accent)[ #sym.arrow.r ]

= System context

osc has two jobs. Neither leaves anything running afterward.

*Store* (`osc sync`, on demand or scheduled):

#align(center, grid(
  columns: 7, align: horizon, column-gutter: 3pt,
  box_[Docs / Movies / \ Series folders], arr, box_[scan; probe + \ remux (media)], arr, box_[`tdl up` → \ group topic], arr, box_[verify in export \ → delete local],
))

*Watch* (`osc`, interactive):

#align(center, grid(
  columns: 7, align: horizon, column-gutter: 3pt,
  box_[fzf menu over \ cached catalog], arr, box_[`tdl dl --serve` \ (this title only)], arr, box_[`mpv http://` \ `127.0.0.1:<port>/…`], arr, box_[mpv exits → \ stop tdl → menu],
))

The Telegram group is the *only* store and the catalog source: topics "Movies", one per series, and "Documents". All connections to Telegram are outbound. The temporary stream server is reached only through `127.0.0.1`, and a firewall rule blocks it from the network (doc 05).

= Components

#table(
  columns: (auto, 1fr),
  [Module], [Responsibility],
  [`cli.py`], [Commands, the fzf/numbered menus, output and exit codes (doc 02).],
  [`config.py`], [Loads and validates `osc.toml`.],
  [`index.py`], [SQLite: files, catalog, history. All of it can be rebuilt.],
  [`tools.py`], [The *only* place `tdl`, `ffprobe`, `ffmpeg`, `mpv` and `fzf` commands are built.],
  [`pipeline.py`], [Store: scan, prepare, upload, verify, `free_local()`.],
  [`player.py`], [Watch: catalog refresh, caption parsing, the serve→mpv life cycle, after-play menu, history.],
)

= Data model

#table(
  columns: (auto, 1fr),
  [Table], [Columns],
  [`files`], [Local files being stored: `path` (unique), `kind`, `size`, `mtime`, `state`, `topic_id`, `tg_msg_id`, `freed_at`],
  [`catalog`], [What's on Telegram: `msg_id` (key), `topic_id`, `name`, `size`, `caption`, `show`, `season`, `episode`, `year`, `refreshed_at`],
  [`history`], [`msg_id`, `last_played_at`, `finished` (bool), `resume_sec`],
  [`runs`], [`id`, `started_at`, `finished_at`, `result`, `log_path`],
)

`catalog` comes entirely from `tdl chat export`, so `osc rebuild` recreates it and the `files` states. `history` is a convenience; losing it only empties "Continue".

= State machine (store)

#table(
  columns: (auto, 1fr, 1fr),
  [State], [Entered when], [On crash / rerun],
  [`NEW`], [Scan finds the file], [Rescan is harmless],
  [`READY`], [Docs: immediately. Media: probe passed, remuxed if needed, 2 GB or smaller.], [The temp remux file is deleted and redone],
  [`TG_OK`], [Upload done *and* the export shows the same name and size], [Look it up in the export *before* uploading, so no duplicates],
  [`FREED`], [Local file deleted], [Terminal],
  [`TOO_BIG`], [Media over 2 GB after remux], [Kept local and listed in status],
)

#warn[`free_local()` is the only function that deletes a user file. In one call, right before deleting, it checks: (1) the state is `TG_OK`; (2) the size and mtime on disk still match; (3) a *fresh* export still shows the message with the same name and size; (4) dry-run is off. If any check fails, nothing is deleted.]

= Playback life cycle

+ The user picks a catalog item. osc starts `tdl dl -u <message link> --serve --port <port>` as a child process.
+ osc polls `127.0.0.1:<port>` until it answers (timeout 20 s, then a clear error).
+ osc runs `mpv --save-position-on-quit http://127.0.0.1:<port>/<peer>/<msg>` and waits for it. The port is fixed (default 8765), so the URL is stable and mpv's resume works across sessions.
+ When mpv exits, osc *always* stops tdl (with `try/finally`, and also on Ctrl+C). If mpv saved a resume file for that URL, the item is unfinished; otherwise it's finished. osc updates `history`.
+ osc shows the after-play menu. "Next" means the next episode by season and episode number from the catalog.

#note[*Crash safety:* if osc dies mid-playback, the next `osc` start checks whether the port is held by a leftover `tdl.exe` child and stops it before continuing (NFR-2).]

= Architecture decisions (ADRs)

#table(
  columns: (auto, 1fr, 1fr),
  [ADR], [Decision], [Why / rejected alternative],
  [1], [Telegram only, single copy, no encryption], [The content is throwaway or can be downloaded again; plain files are what make streaming possible.],
  [2], [Stream with `tdl dl --serve`], [It already supports jumping to any point (seeking) over your authenticated session. Rejected: writing our own Telegram client (a big dependency) or downloading before play (waiting, plus disk use).],
  [3], [Serve lives only while mpv plays], [Keeps the no-server rule in spirit; the exposure window is minutes.],
  [4], [Firewall-block tdl.exe instead of patching tdl], [tdl binds `:port` on all interfaces with no password. A block rule is one command and survives upgrades. Rejected: maintaining a patched fork.],
  [5], [Upload → verify → delete; always stream], [Removes the watched-script, watch folder and their tests (you chose this, 2026-09-25).],
  [6], [fzf for menus, with a numbered fallback], [The ani-cli experience with zero UI code; the fallback keeps osc working without it.],
  [7], [Catalog cached in SQLite, refreshed from export], [Menus open instantly; the export is the source of truth.],
  [8], [Verify by name + size in the export], [This is exactly what Telegram exposes; no deep download needed for throwaway data.],
)

= Design review checklist

- Every FR and NFR maps to a component and to a test in doc 06.
- Every external command and every parsed field is listed in doc 03 and confirmed in M0.
- The playback life cycle stops tdl on every exit path (normal, error, Ctrl+C, crash-then-restart).
- The firewall rule is verified by `osc doctor` before the first playback.
