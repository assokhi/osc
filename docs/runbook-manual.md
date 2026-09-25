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
