#import "template.typ": *
#show: doc.with(title: "Master Plan (SDLC)", number: "00", owner: "Project lead")

= What we are building

*osc* is an *ani-cli-style* terminal app for your Windows PC. Your private Telegram group *is* the library:

- *Watch:* type `osc`, fuzzy-search a movie or series with `fzf`, pick an episode, and it *streams straight into mpv*. Nothing is saved to disk. Afterward it offers next / replay / previous / episodes, and "Continue" picks up where you stopped.
- *Store:* new movies, episodes and documents are uploaded to the group (as-is: MKV and MP4 stream and seek directly, M0), and the *local copy is deleted once Telegram confirms it*.
- *Documents* (about 10 GB, throwaway): browse and download them back from the same menu.

#table(
  columns: (auto, 1fr),
  [Part], [Choice],
  [Storage], [One private Telegram group with topics: "Movies", "Series" and "Documents". Single copy, no encryption.],
  [Telegram engine], [`tdl`: uploads, exports the catalog, and *streams* with `tdl dl --serve` while mpv plays.],
  [Player / menus], [`mpv` (resumes where you stopped) and `fzf` (fuzzy search, like ani-cli).],
  [Media prep], [None. Video files are uploaded as-is (D-8); no ffmpeg.],
  [Brain], [osc: Python 3.12, standard library only.],
  [Runs how], [Only while you use it. tdl's stream server lives *only while mpv is playing*. Uploads run on demand or from Task Scheduler.],
)

*Out of scope:* photos, a second copy, encryption, delete-after-watching (every movie streams from Telegram instead), and any always-on server.

= Requirements

== Functional (FR)

#table(
  columns: (auto, 1fr, auto),
  [ID], [Requirement], [M],
  [FR-1], [Register folders: `osc add <folder> --kind docs|movies|series`.], [M1],
  [FR-2], [Scan for new or changed files; skip anything already in the group with the same name and size.], [M1],
  [FR-3], [Upload docs to "Documents", captioned with their relative path.], [M1],
  [FR-4], [Quick verify: the export shows the message with the same name and size; record the message id.], [M1],
  [FR-5], [Free space: delete the local file once FR-4 passes (docs *and* media). Typed confirmation; 7-day dry-run first.], [M1],
  [FR-6], [Media: video files uploaded as-is; over 2 GB is *refused* and kept local.], [M2],
  [FR-7], [Media upload to "Movies" or "Series", captioned `Title (Year)` or `Show S01E03`.], [M2],
  [FR-8], [*Library:* a local catalog built from `tdl chat export`, with show, season and episode parsed from captions. Refreshed on start and after uploads.], [M2],
  [FR-9], [*Browse:* `osc` opens an fzf menu (Continue · Movies · Series → show → episode · Documents · Upload new). `osc play "<search>"` jumps straight in.], [M2],
  [FR-10], [*Stream:* start `tdl dl --serve` for the chosen message, play `http://127.0.0.1:<port>/…` in mpv with seeking, and stop tdl when mpv exits.], [M2],
  [FR-11], [*After playback:* next / replay / previous / episodes / quit. mpv resumes the position; the history feeds "Continue".], [M3],
  [FR-12], [Documents: pick one in the menu and download it to your Downloads folder (never overwrite), or use `osc get <search> --to <dir>`.], [M3],
  [FR-13], [`osc status`, `osc doctor` (including the firewall check), `osc rebuild`; an optional daily upload task.], [M3],
)

== Non-functional (NFR)

#table(
  columns: (auto, 1fr),
  [ID], [Requirement],
  [NFR-1], [*Never delete a local file that isn't confirmed on Telegram.* One delete function re-checks a fresh export right before deleting.],
  [NFR-2], [*Crash-safe.* A kill or network loss at any point resumes cleanly, with no duplicate uploads and no orphaned tdl server.],
  [NFR-3], [*Nothing runs when idle.* No daemon. The stream server exists only while mpv plays, and its port is blocked from the network (doc 05).],
  [NFR-4], [*The index is disposable.* It can be rebuilt from the Telegram export.],
  [NFR-5], [*Snappy.* The menu opens in about 1 s from the cached catalog; playback starts in about 5 s or less.],
  [NFR-6], [*Small toolchain.* Standard library, plus pinned tdl, mpv and fzf. It still works with numbered menus if fzf is missing.],
  [NFR-7], [*Clear.* Every run is logged; every error gives the next command.],
)

= Decisions

#table(
  columns: (auto, 1fr, auto),
  [ID], [Decision], [Status],
  [D-1], [Python 3.12, standard library only.], [Decided],
  [D-2], [No encryption. Keep ID scans, bank statements and passwords *out* of the docs folders.], [Decided],
  [D-3], [Single copy on Telegram (throwaway or can be downloaded again).], [Decided],
  [D-4], [New movies: upload → confirm → delete → always stream. No delete-after-watching.], [Decided],
  [D-5], [ani-cli style with fzf menus; numbered menus as a fallback.], [Decided],
  [D-6], [Stream with `tdl dl --serve` (marked beta by tdl), plus a firewall rule blocking inbound connections to tdl.exe.], [Decided; verified in M0],
  [D-7], [Telegram Premium (4 GB files, faster downloads).], [Not needed: M0 streams at 2.33 MB/s vs 0.16 MB/s needed],
  [D-8], [No remux: video is uploaded as-is. M0: MKV streams and seeks through tdl + mpv; keeps every audio/subtitle track; no ffmpeg or temp space. MKV may not play inside Telegram's phone app.], [Decided 2026-09-26],
  [D-9], [One "Series" topic; osc groups episodes by show (the series folder's subfolder name). tdl can't create topics, so one topic per show would mean creating each by hand.], [Decided 2026-09-26],
)

= SDLC phases and gates

#table(
  columns: (auto, 1fr, 1fr),
  [Phase], [Work (doc)], [Exit gate],
  [1 Requirements], [This document], [Approved ✔ (2026-09-25)],
  [2 Design], [01, 02, 04, 05], [Design checklist; the M0 spike confirms every tool assumption],
  [3 Build], [03, milestone by milestone], [Each milestone's Definition of Done],
  [4 Test], [06], [All T-cases green; manual checklist done],
  [5 Deploy], [07], [`osc doctor` passes; 7 days of dry-run],
  [6 Maintain], [07], [Quarterly tool update check],
)

= Milestones

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Scope], [Definition of Done],
  [M0], [*Toolchain spike, no osc code.* ✔ tdl, ffmpeg, mpv, fzf installed. Next: `tdl login`; group + topics; the firewall rule; upload a doc and a movie by hand; record the export JSON; *`tdl dl --serve` + mpv plays with seeking*; check mpv's resume behavior on the served URL; measure speeds.], [Runbook with the real commands, JSON fields and speeds; the stream test passed (or D-7 triggered).],
  [M1], [*Docs end to end*: skeleton, config, index, scan, upload, verify, free, dry-run.], [About 10 GB of docs uploaded and freed.],
  [M2], [*Media + streaming*: movies/series folders, captions, catalog, the fzf menu, play via serve.], [`osc` → Series → show → episode plays with seeking; the tdl server is gone after mpv closes.],
  [M3], [After-play menu, Continue/history, document download, `status`, `doctor`, `rebuild`, scheduling.], [v1.0 release checklist passed.],
)

= Departments

#table(
  columns: (auto, 1fr, auto),
  [Doc], [Hat], [When],
  [01], [Architecture & Design], [Phase 2; on structural change],
  [02], [UI/UX (terminal)], [Phase 2; before each new screen],
  [03], [Backend engineering], [Every milestone],
  [04], [Networking], [Phase 2; M0 measurements],
  [05], [Security & Bug Hunting], [Phase 2; a red-team hour after each milestone],
  [06], [Testing & QA], [With the code; release pass],
  [07], [CI/CD, Release & Ops], [Repo setup in M1; releases; quarterly],
  [08], [App & Distribution (Windows)], [A0 spike next; A1 app + one-line install; A2 after M2],
  [09], [Drive & Movies (replaces folder sync, FR-1…FR-5)], [D1 drive + upload; D2 viewer; D3 movies gallery],
)

= Top risks

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Risk], [Mitigation],
  [R-1], [The Telegram account is lost, and all content goes with it.], [Accepted (D-3). Private group, personal use, normal pace.],
  [R-2], [A bug deletes a local file before it's on Telegram.], [One guarded delete function, fresh-export check, 100% branch tests, dry-run week.],
  [R-3], [*tdl's serve mode listens on all network interfaces with no password*, so while you watch, a device on your Wi-Fi could fetch media from *any* of your chats.], [Firewall rule blocking inbound connections to tdl.exe (you run it once, as admin); serve only runs during playback; `osc doctor` checks the rule exists.],
  [R-4], [Streaming too slow on a free account, or `--serve` (beta) is unreliable.], [Measured in M0. Fallback: download-then-play mode for that title. Premium is D-7.],
  [R-5], [tdl output or serve behavior changes between versions.], [Pinned versions; contract tests; M0 runbook re-run on every upgrade.],
  [R-6], [Movies over 2 GB.], [Refused with options; Premium raises the limit to 4 GB.],
)
