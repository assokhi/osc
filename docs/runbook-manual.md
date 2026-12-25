# M0 runbook — manual toolchain spike

Verified 2026-09-26 on Windows 11, tdl 0.20.4, mpv 0.41.0. Re-run after any tool upgrade (R-5).

## Setup (once)

| Step | Command / action | Notes |
|---|---|---|
| Clock sync | Admin PowerShell: `Set-Service w32time -StartupType Automatic; Start-Service w32time; w32tm /resync /force` | **Required.** With w32time stopped the clock drifted and every MTProto call failed with `retryUntilAck: retry limit reached after 5 attempts`, while plain TCP tests to Telegram passed. `tdl --ntp` is not a fallback here: this network blocks UDP 123. |
| Login | `tdl login -T qr` → Telegram app: Settings → Devices → Link Desktop Device | Session stored in `%USERPROFILE%\.tdl\data` (bolt). |
| Group | Private group, Topics on, topics `Movies` and `Documents` | `tdl chat ls` shows IDs: chat `3933153761`, Movies = `2`, Documents = `3`, General = `1`. |
| Firewall | Admin PowerShell: `New-NetFirewallRule -DisplayName "osc: block tdl inbound" -Direction Inbound -Program "$env:LOCALAPPDATA\Programs\tdl\tdl.exe" -Action Block` | Needed: serve binds `::` (all interfaces), confirmed with `Get-NetTCPConnection -LocalPort 8765`. |

## Upload

```
tdl up -c 3933153761 --topic 2 -p <file>
```

- Doc 92 KB: 1.6 s. Movie 597 MB: 2 m 58 s → **3.35 MB/s** upload.
- Without `--caption`, tdl sets the message text to `<filename without ext> - <mime>` and **renames the file**
  (sanitized + truncated, e.g. `Tom_And_Jerry_..._720P_Web.mkv`). osc must always pass `--caption` and must not
  rely on the stored file name.
- `--caption` is an expression: pass a quoted string literal (`tools.caption_expr`). Typed by hand in
  PowerShell 5.1, `'"a b"'` loses its inner quotes → `unexpected token Identifier`. Not an issue for osc
  (argv list, no shell).

## Export (catalog)

```
tdl chat export -c 3933153761 --topic 2 -T last -i 1000000 --with-content --raw -o out.json
```

Per message: `id`, `type` (`"message"`), `file` (tdl's renamed file), `text` (caption), `raw` (gotd `tg.Message`).
Size is at `raw.Media.Document.Size` (bytes) — locked by `tests/fixtures/export_real.json` (test_guards.py). Topic is `raw.ReplyTo.ReplyToMsgID`.

## Stream

```
tdl dl -u https://t.me/c/3933153761/<msg> --serve --port 8765
mpv --save-position-on-quit http://127.0.0.1:8765/3933153761/<msg>
```

- URL path is `/<chat>/<msg>`; index page at `/` lists it. Ready ~instantly (`(Beta) Serving on http://localhost:8765`).
- Range requests return `206` → seeking works (jumped to 51:02, 188 s buffered ahead).
- Stream speed **2.33 MB/s** vs 0.16 MB/s needed for this 720p file (1.26 Mbit/s) → ~15× headroom.
- Observed: serve sometimes ends a range response a few KB early (curl exit 18). mpv re-requests; playback unaffected.

## Resume / finished

- Resume file: `%LOCALAPPDATA%\mpv\watch_later\<MD5(url), uppercase hex>`.
- Quit with `q` mid-film → file written, next run prints `Resuming playback` at the same spot.
- Played to end of file → **file deleted**. So "resume file exists ⇒ unfinished" holds (as assumed in 03-backend, "Play").
- Fixed port 8765 keeps the URL, and therefore the resume file, stable across sessions.
- Stopping tdl frees the port immediately (checked with `Get-NetTCPConnection`).

## A0 — app spike (2026-09-26)

| Check | Result | Consequence for the app |
|---|---|---|
| QR login through a pipe | ✅ `tdl login -T qr` prints the QR as plain half-block text (`█▀▄`), no console needed. On expiry (~30 s) it prints `ESC[A` (cursor up) × lines and redraws. | Show the text after the last redraw in a monospace `<pre>`. Test with `-n spike` so the real session is untouched. |
| Two-step password | ❌ in-app: tdl asks via `survey` (`Enter 2FA Password:`), which needs a real console; piped stdin fails at once with `Incorrect function.` | If output mentions `2FA`, open a visible console window running `tdl login -T qr`: scan again, type the password there. |
| Embeddable Python | ✅ 3.14.7 (`python-3.14.7-embed-amd64.zip`, SHA-256 `d297e5ff…6ab1f15`, matches python.org). All 16 tests pass. | Ship 3.14 (3.12 gets no more Windows binaries). `python314._pth` lists `python314.zip`, `.` and the app folder. CI adds 3.14. |
| Edge app window | ✅ `msedge --app=<url> --user-data-dir=<own profile> --no-first-run` opens in 0.6 s; a separate profile = separate process that exits (rc 0) when the window closes; nothing left running. Profile ≈ 22 MB. | No heartbeat: the server waits for the Edge process. Token + `Host` check refused a request without the token. |
| Clock check without NTP | ✅ HTTPS `Date` header: telegram.org +0.2 s, google.com +0.6 s, api.github.com +7.8 s (cached). | Median of 3 sites; warn above 60 s (Telegram rejects beyond ~300 s). |
| install.ps1 on a clean account | Moved to A1: needs the real script. | A1 DoD includes a run on a second Windows user account. |

## D2 — viewing without downloading (2026-09-26)

- `tdl dl -u <link> --serve --port 8765 --storage type=bolt,path=<copy of %USERPROFILE%\.tdl\data>` runs on a
  **login copy**, so uploads and lists keep working. osc copies the login under the tdl turn lock, and deletes the
  copy when the viewer closes (and at the next start after a crash, together with any orphaned stream).
- tdl sends `Content-Disposition: attachment` → the osc relay (`/view/<id>`) resends as `inline`, with a type osc
  chooses (`X-Content-Type-Options: nosniff`). Only PDF, plain text, images, MP4/WebM, audio show in the window;
  HTML/SVG/Office open from a temporary copy in their Windows app (`%LOCALAPPDATA%\osc\temp`, cleaned up).
- **tdl 0.20.4 bug:** a closed range (`Range: bytes=0-99`) gets 206 headers and **no body**; open ranges
  (`bytes=N-`) work from any offset. mpv only sends open ranges (why M0 worked); Edge's PDF viewer sends closed
  ones. The relay always asks tdl for `bytes=N-` and forwards exactly the requested bytes. Re-check on tdl upgrades
  (the fake tdl reproduces the bug, so tests fail if the relay regresses).

## D3 — movie shelf (2026-09-27)

- **Posters:** osc streams the movie (login copy), then
  `mpv.com --no-config --quiet --no-audio --no-sub --start=10% --frames=1 --vo=image --vo-image-format=jpg
  --vf=scale=640:-2 --vo-image-outdir=<dir> --term-playing-msg=OSC-DURATION=${=duration} <url>`
  → one JPEG and the length (Tom & Jerry: 3981.141 s, matches ffprobe). ~2–5 s per movie. `--msg-level=all=no`
  also hides the length marker; `--quiet` doesn't. mpv.com (console) prints; mpv.exe (GUI) doesn't.
- **Play:** `mpv.exe --save-position-on-quit --watch-later-dir=%LOCALAPPDATA%\osc\watch_later
  --force-media-title=<title> --force-window=immediate --window-maximized=yes http://127.0.0.1:8765/<chat>/<msg>`.
  Continue watching reads `start=` from `<MD5(url) uppercase>` in that folder; mpv deletes it at end of file.
- **Smart App Control (on for this PC) blocks unsigned files with no reputation:** shinchiro's *daily* mpv build
  (GitHub, 2026-09-26) → "An Application Control policy has blocked this file" (CodeIntegrity events 3033/3077).
  The *stable* `mpv-0.41.0-x86_64.7z` from the official SourceForge project runs → that's what the installer pins.
  Windows' built-in `tar.exe` (bsdtar 3.8.8) unpacks `.7z`. Our own unsigned `tdl-osc.exe` was allowed at
  first and blocked from December 2026, so 0.11.3 dropped it: ship no unsigned `.exe` or `.dll` of our own.
