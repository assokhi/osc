#import "template.typ": *
#show: doc.with(title: "App & Distribution (Windows)", number: "08", owner: "Product / release")

= Goal

Someone who never opens a terminal (a family member on Windows 10/11) can:

+ Paste *one line* into PowerShell. Everything installs.
+ Type "osc" in Start search. The app opens.
+ Scan a QR code with their Telegram, pick their group, add a folder, press *Sync*.

The app is a window on top of the *same engine* as the CLI (docs 01–03). Nothing about how osc stores, verifies or deletes changes. Watch (movies/series) joins the app after M2.

= Decisions

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Decision], [Why / rejected],
  [A-1], [Install with one line: \ `irm https://github.com/assokhi/osc/releases/latest/download/install.ps1 | iex`], [Same pattern as uv/Scoop. Rejected: MSI/setup wizard (too many screens for the job).],
  [A-2], [One public repo, `osc`: code, `README.md` with the install line, and GitHub Releases (`install.ps1`, the zip, `SHA256SUMS`). A push that changes the version builds and publishes it (`release.yml` runs `release.ps1`).], [`irm` can't log in, so the URL must be public. GitHub's own workflow token is enough: no stored secret. Until 0.11.1 releases were in a separate `osc-releases` repo, because the code was private.],
  [A-3], [Bundle the official *Python 3.14 embeddable zip* (\~12 MB, SHA-256 checked) in the release zip.], [osc is stdlib-only, so no pip and no Python install on family PCs. A0: 3.14.7 runs all tests; 3.12 gets no more Windows binaries.],
  [A-4], [The window is *Edge in app mode* (`msedge --app=http://127.0.0.1:<port>/…`) showing pages from a stdlib `http.server`.], [Looks like a normal app window; Edge ships with Windows; zero new dependencies. Rejected: tkinter (missing from embeddable Python, dated look), pywebview/Electron (dependencies, size).],
  [A-5], [The app runs the existing `osc` commands as child processes and streams their output lines to the page.], [One copy of the pipeline. `free_local()` stays the only delete (doc 05).],
  [A-6], [tdl is downloaded at install from its official GitHub release and checked against the pinned SHA-256 (`tools.lock`). mpv joins in A2 (no ffmpeg: D-8).], [We don't redistribute GPL/AGPL binaries inside our zip; the About page links their licences and sources.],
  [A-7], [*One* admin prompt, from the *Fix* button on the app's Checks screen: firewall rule for the `tdl.exe` osc runs, Windows Time set to automatic + resync.], [Both bit us in M0. Asked in context (the person sees why) and kept in one place (`tools.fix_admin`). If declined: Sync still works, Watch refuses without the firewall rule.],
  [A-8], [The window uses its own Edge profile, so it is its own process; the local server stops when that process exits.], [No background service (NFR-3 spirit). A0: closing the window ends the process cleanly. Rejected: page heartbeats (Edge throttles timers in minimised windows).],
  [A-9], [*Browse…* opens the native Windows folder dialog (from the server); a box also accepts a pasted path.], [A web page can't see full folder paths, so the picker must run on the server side.],
)

= What the install line does

+ Checks Windows 10/11 x64 and PowerShell 5.1+.
+ Downloads `osc-<version>.zip` from the latest release of `osc` and checks it against `SHA256SUMS`.
+ Unpacks to `%LOCALAPPDATA%\Programs\osc\app` (replaced on update). Your data stays put: `%APPDATA%\osc` (config, index, logs) and `%USERPROFILE%\.tdl` (Telegram session).
+ Downloads the pinned tdl to `%LOCALAPPDATA%\Programs\osc\tools\` and checks its SHA-256.
+ Adds a Start Menu shortcut *osc* (runs `pythonw.exe -m osc.app`, no console window) and an `osc` command on the user PATH.
+ Opens the app.

Running the same line again = update. `osc uninstall` hands over to `uninstall.ps1` (a running Python can't delete its own folder): it removes the app, shortcut, PATH entry and firewall rule, then asks *separately* before removing settings/history and the Telegram session.

#note[Your own PC today has tdl in `%LOCALAPPDATA%\Programs\tdl`. After installing, the firewall rule must point at the new `tools\tdl.exe`; `osc doctor` checks the rule matches the path osc actually runs.]

= Screens

== First run (setup)

+ *Checks.* Clock: compare the PC time with the median `Date` header of three HTTPS sites, warn above 60 s (NTP/UDP is blocked on some networks, M0). Firewall rule present. Each failed check says what it means and has a *Fix* button (admin prompt).
+ *Connect Telegram.* The QR from `tdl login -T qr` shown in the window, with "Telegram → Settings → Devices → Link Desktop Device". If the account has a Telegram password (two-step verification), a console window opens instead: scan again there and type the password (A0: tdl's password prompt needs a real console).
+ *Pick your group.* List from `tdl chat ls -o json`, only groups with Topics on. Documents topic preselected by title. None found: short illustrated steps to create a private group with Topics, then *Refresh*.
+ *Add a folder.* Browse or paste. Before anything uploads: file count, size, files over 2 GB, sensitive-looking names, and the plain line "Files are stored on Telegram *unencrypted*".

== Home (three folder tabs)

- *Header*: what osc is connected to (`Connected · Osm › Documents`), or that the login stopped working.
- *Overview*: a receipt of the counts (safe on Telegram · waiting · space freed · kept local), *Sync now* with readable progress ("Uploading 3 of 12", a bar; the raw lines under *Show details*), *Free up space* (dry-run period and typed `FREE`, like the CLI), and the folders osc keeps (add/remove).
- *Files on Telegram*: everything in the Documents topic, grouped by folder, with search, size and whether a copy is still on this PC. *Download* saves a copy to Downloads under its original name, never overwriting (T-18; pulled forward from M3). Names from captions are reduced to a plain file name (no paths, no reserved names).
- *Settings*: group, dry-run date, checks (with *Fix*), how to sign out (Telegram → Settings → Devices), licences.
- tdl allows one process at a time on its login database: every osc tdl call takes turns through a lock file; the app's quick lookups wait 20 s, then say Telegram is busy.
- A2 adds *Movies · Series · Continue*, playing in mpv.

*Accessible:* works with keyboard only, real labels on every control, no meaning by color alone, usable at 200% zoom.

= Security

- The server binds *127.0.0.1 only*, on a random port, with a random per-launch token in the URL. Every request must carry the token and a `Host` of `127.0.0.1:<port>` (blocks DNS rebinding). No CORS. Otherwise any website open in a browser could call "free up space".
- Folder paths from the page are checked on the server (exists, is a folder, no overlap), reusing `osc add`'s rules.
- The Telegram session in `%USERPROFILE%\.tdl` gives full access to that Telegram account to anyone using that Windows account. Setup says so; Settings has *Log out*.
- `install.ps1` is short and readable, served over HTTPS, and every download is checked against a pinned SHA-256.

= Milestones

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Scope], [Definition of Done],
  [A0], [*Spike, no app code.* (1) `tdl login -T qr` output can be captured from a child process, and how two-step passwords are asked; (2) the embeddable Python runs the test suite; (3) Edge app window + heartbeat shutdown; ✔ Done 2026-09-26, see `docs/runbook-manual.md`.], [QR ✔ via pipe; 2FA → console fallback; Python 3.14.7 ✔; Edge window ✔ (no heartbeat).],
  [A1], [`install.ps1`, `release.ps1`, setup screens, Home for docs (sync, status, free), `osc uninstall`.], [Clean install on a *second Windows user account* (Windows Home has no Sandbox); then a family member installs from the one line and syncs a folder while you watch without touching the keyboard.],
  [A2], [After M2: Watch in the app; mpv added to the installer.], [Movie plays with seeking from the app; tdl server gone after mpv closes.],
)

= Risks

#table(
  columns: (auto, 1fr, 1fr),
  [ID], [Risk], [Mitigation],
  [RA-1], [tdl's two-step password prompt needs a real console (A0 confirmed; the QR itself works through a pipe).], [Console-window fallback for those accounts only; the app waits for "Login successfully".],
  [RA-2], [Edge missing (debloated PCs).], [Fall back to the default browser tab; same pages.],
  [RA-3], [Antivirus flags `irm | iex` or `pythonw.exe`.], [Short documented "allow" step; the script stays readable so it can be checked.],
  [RA-4], [tdl's release asset changes or vanishes.], [Pinned version + SHA-256; the install stops with a clear message instead of running something unverified.],
  [RA-5], [Telegram limits or bans an account for unofficial-client use.], [Each person uses their own account; setup states the risk plainly.],
)
