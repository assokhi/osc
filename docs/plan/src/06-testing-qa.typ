#import "template.typ": *
#show: doc.with(title: "Testing & QA", number: "06", owner: "QA engineer")

= Strategy

#table(
  columns: (auto, 1fr, 1fr, auto),
  [Level], [What], [How], [Where],
  [Unit], [Config validation, scan, caption parsing, catalog ordering, next-episode logic, states, export parsing, `free_local()` checks], [stdlib `unittest`, temporary folders], [CI],
  [Integration], [Store pipeline and playback life cycle with a *fake* tdl (upload/export/download/serve over a local folder) and a fake mpv], [`tests/fakes/tdl_fake.py` serves files over `http.server` with seeking; `mpv_fake.py` requests a byte range, then exits], [CI],
  [Contract], [Our parser matches *real* tdl export JSON and serve URLs], [Fixtures captured in M0; re-captured on every upgrade], [CI + upgrades],
  [End-to-end], [A real test group on your account; real serve + mpv], [`python -m tests.e2e` on your PC. Never in CI.], [Before release],
  [Manual], [Watching experience, LAN exposure], [Checklist below], [Before release],
)

#note[*Rule:* tests are written with the code in the same milestone. Every bug fix starts with a failing test that reproduces it.]

= Critical test cases

#table(
  columns: (auto, 1fr, auto),
  [ID], [Case and expected result], [Covers],
  [T-01], [A file not in `TG_OK` is never freed, even with `--free --yes`.], [NFR-1],
  [T-02], [A file modified after upload is not freed; it's re-uploaded.], [NFR-1],
  [T-03], [Message deleted in Telegram before `--free`: the fresh-export check fails, nothing is deleted, and it's re-uploaded next run.], [NFR-1],
  [T-04], [Dry-run: nothing deleted; the list is printed; exit code 3 if `--free` was asked for.], [FR-5],
  [T-05], [Kill at *each* store state, then rerun: consistent state, *no duplicate uploads*.], [NFR-2],
  [T-06], [Network dropped mid-upload: exit code 1; the next run completes.], [NFR-2],
  [T-07], [The same name and size already in the topic is skipped.], [FR-2],
  [T-08], [Dropped with D-8 (no remux). Instead: an MKV and an MP4 are uploaded byte-identical (same size in the export).], [FR-6],
  [T-09], [Over 2 GB: `TOO_BIG`, kept, and the options are listed.], [FR-6],
  [T-10], [Caption parsing: `Dune.2021.1080p.mkv` gives `Dune (2021)`; `Dark.S01E03.mkv` gives `Dark S01E03`; unparseable names fall back to the file name.], [FR-7],
  [T-11], [Catalog: episodes ordered by season and episode; "next" after S01E10 is S02E01; there's no "next" after the last episode.], [FR-8, FR-11],
  [T-12], [Playback: serve starts, mpv gets a working URL (seeking works: a range request returns 206), and the server is *stopped* after mpv exits.], [FR-10],
  [T-13], [Ctrl+C during playback, or a crash followed by a new `osc` start: no `tdl.exe` left holding the port.], [NFR-2],
  [T-14], [Serve doesn't answer within 20 s: clean error with the `--download` hint; tdl is stopped.], [FR-10],
  [T-15], [Firewall rule missing: playback refused, exit code 3, and the command is shown.], [NFR-3],
  [T-16], [Resume: quitting mid-way shows the item under Continue with its time; finishing marks it done.], [FR-11],
  [T-17], [fzf missing, or `--plain`: numbered menus work end to end.], [NFR-6],
  [T-18], [Document download: saved to Downloads; never overwrites (adds a suffix).], [FR-12],
  [T-19], [Delete the index, then `osc rebuild`: catalog and `TG_OK` states restored; nothing re-uploaded.], [NFR-4],
  [T-20], [Unicode, emoji, quotes, `&` and 260+ character names work in store, menus and mpv titles.], [FR-1],
  [T-21], [A second concurrent `osc sync` is blocked by the lock file; a second `osc` player doesn't start a second server.], [NFR-2],
  [T-22], [Bad config (overlapping folders, bad chat id, port out of range): exit code 2 with the field named.], [trust boundary],
)

= Coverage

- `free_local()`, the playback `try/finally` and the store states: *100% of branches*.
- Everything else: every FR and NFR maps to at least one T-case above.

= Manual release checklist

+ `osc` → Series → a show → an episode starts within 5 s; seek forward 20 minutes and back; it plays.
+ Quit mid-way: it appears in Continue; `osc -c` resumes at the same time.
+ Finish an episode: the after-play menu offers the next one, which plays.
+ *LAN test:* during playback, open `http://<pc-ip>:8765/` from your phone on the same Wi-Fi. It *must fail*.
+ After quitting, Task Manager shows no `tdl.exe`.
+ `osc sync --free` on a new MKV: uploaded as-is, local deleted, and it plays via `osc`.

= Test data

Test files are created by the tests themselves (a few bytes each; the fake tdl and fake mpv never decode video): a fake series `Test/Test.S01E01…E03`, a fake movie, and PDF, 0-byte and emoji-named documents.

= QA process

- *Definition of Done:* tests added, all green, `ruff` clean, docs updated, and a `CHANGELOG.md` line.
- *Release:* CI green, E2E green, the manual checklist done, no open S1 or S2 bugs.
- *Dry-run week:* `--free` only reports for the first 7 days; review the list daily.

#gate[Each milestone's T-cases green; before v1.0, everything green plus the manual checklist (including the LAN test).]
