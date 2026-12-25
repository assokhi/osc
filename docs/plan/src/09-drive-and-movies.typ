#import "template.typ": *
#show: doc.with(title: "Drive & Movies (replaces folder sync)", number: "09", owner: "Product")

= Why this changes

Folder sync (FR-1…FR-5: `osc add`, `osc sync`, a watched folder, a 7-day dry-run) keeps a special folder on the PC in step with Telegram. The owner doesn't want files gathering on the PC at all. So osc becomes a *Telegram drive with a movie shelf*: you put files into Telegram when you choose, browse them there, and view or stream them from there. Decided 2026-09-26.

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Decision], [Why / rejected],
  [G-1], [*Remove folder sync* from the app and the CLI. The CLI keeps `osc` (opens the app) and `osc uninstall`.], [One way of doing things; less code. Files already on Telegram appear in the new views.],
  [G-2], [*Upload on demand* from the app: pick files; `.mp4`/`.mkv`/other video → Movies (title parsed from the file name, editable), everything else → Documents (choose or type a folder). Over 2 GB is refused.], [The owner's workflow.],
  [G-3], [After upload, *"Remove from this PC after upload"* (ticked by default) deletes the local copy only after a fresh export shows the same caption and size, and the file is unchanged since it was picked. `free_local()` stays the only delete (doc 05).], [Frees space without trusting an upload blindly.],
  [G-4], [*osc keeps a catalog* (SQLite `items`: message id, topic, folder, name, title, year, size, date), rebuilt from the Telegram export. Browsing reads only the catalog, with *pagination*.], [Instant pages; the export stays the source of truth (`osc` can always rebuild).],
  [G-5], [*Folders live in captions*: documents are captioned `Folder/Sub/name.ext` (root: `/name.ext`); movies `Title (Year)` + a second line with the original file name (M0/D1: two-line captions round-trip exactly).], [Telegram has no folders; captions survive reinstalls and other PCs.],
  [G-6], [*View without downloading* (D2): the app relays tdl's stream and marks it inline (tdl sends `Content-Disposition: attachment`); PDFs, images, text, audio and MP4 show in the window; HTML/SVG never do (they could run scripts beside osc's buttons). Word/PowerPoint open from a temporary copy that osc deletes. The relay always asks tdl for an open byte range: tdl 0.20.4 returns no body for closed ranges (runbook D2). No stream without the firewall rule.], [Spike and D2, 2026-09-26.],
  [G-7], [*Movies shelf* (D3): Netflix-style hero, *Continue watching* row (progress from mpv's resume files) and a poster grid; posters are a frame grabbed by mpv at 10% with the length, made in the background and cached; click plays in mpv with resume. The installer pins mpv 0.41.0 stable from the official SourceForge project: Smart App Control blocks daily builds (runbook D3).], [Spike 2026-09-26 and D3: no ffmpeg or poster service needed.],
  [G-8], [Streams run from a *copy of the tdl login* (`--storage path=…`), deleted after, so browsing and uploads keep working while a movie plays.], [Spike 2026-09-26: serve on the copy and `chat ls` on the original ran together.],
  [G-10], [*Delete from Telegram* in the app (files, a folder with its subfolders, a movie), after a confirmation that says it can't be undone. tdl can't delete, so `osc/tg.py` does it with Telethon (pure Python, bundled by `release.ps1`) and tdl's saved login, read into memory only: no bot, no setup. It can build two requests, delete messages and change a caption (moves), and only for ids in osc's catalog (guard tests).], [Rejected: a helper bot (setup friction for new users). Until 0.11.2 this was a tdl extension (`tdl-osc.exe`, Go); Smart App Control began blocking that unsigned file in December 2026, so 0.11.3 replaced it. A new tdl version may change how the login is stored: test move and delete after any upgrade.],
  [G-11], [*Movie categories* (Anime, Hollywood, Documentaries… any name): picked or created in the upload sheet, stored as a hashtag line in the caption (`#Web_Series`, also searchable in the Telegram app). The Movies page has no banner: Continue watching, then one row per category and "Other"; categories also appear under Movies in the sidebar.], [Owner, 2026-09-27: the banner was too much. Rejected: one Telegram topic per category (slower refresh, one category per movie).],
  [G-9], [Mac-style look: sidebar (Documents with folders, Movies, Settings), toolbar with search and *Upload*, sheets for dialogs; Segoe UI Variable (Apple's font can't ship on Windows). Google Material Symbols (Rounded) icons, inlined as SVG (nothing fetched at run time; Apache 2.0). Appearance: System / Light / Dark (Settings and a sidebar toggle), remembered per PC; the Movies page follows it.], [Owner's brief, 2026-09-27.],
)

= Milestones

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Scope], [Definition of Done],
  [D1], [Mac-style redesign; catalog + Documents browser (folders, search, pagination); Upload sheet and queue (route by type, verify, optional remove); Movies list; setup picks the Movies topic too; folder sync removed.], [Upload a PDF into a new folder and a movie, remove the PC copies, see both listed; tests green.],
  [D2], [Viewer: stream relay (inline), login copy, temporary copies for Office files.], [A PDF and an image open in the window without a download; the temp copy is gone after closing.],
  [D3], [Movies gallery: posters, streaming in mpv, resume, Continue watching; mpv in the installer.], [Click a poster → it plays with seeking; the tdl server and login copy are gone after mpv closes.],
)

Series (D-9) comes after D3. Deleting/renaming on Telegram and drag-and-drop uploads are out of scope until asked for.
