#import "template.typ": *
#show: doc.with(title: "Security & Bug Hunting", number: "05", owner: "Security reviewer / bug hunter")

= Assets

#table(
  columns: (auto, 1fr, 1.3fr),
  [Asset], [Where], [If lost or leaked],
  [Local files not yet uploaded], [Source folders], [*Real loss*. `free_local()` protects these.],
  [Your whole Telegram account's media], [Telegram, reachable through tdl's serve while it runs], [*Leak* if the serve port is reachable from the network. See §2.],
  [Stored movies and documents], [The private group], [Lost with the account (accepted, D-3); readable by Telegram (accepted, D-2).],
  [Telegram session], [`%USERPROFILE%\.tdl`], [Leaked: full account access. Treat it like a password.],
  [Index], [SQLite in `%LOCALAPPDATA%\osc`], [Lost: `osc rebuild`. Leaked: titles and file names.],
)

= The serve-port finding (read before the first playback)

Reading `app/dl/serve.go` in tdl v0.20.4 shows:

- It listens on `:<port>`, which means *every network interface*, not just this PC.
- There's *no authentication*.
- The route `/{peer}/{message}` resolves *any* chat and message on your account, not just the one being played.

*Effect:* while a movie is playing, any device on the same Wi-Fi could download media from any of your Telegram chats.

#table(
  columns: (auto, 1fr),
  [Control], [How],
  [1. Block inbound (required)], [You run this *once* in an *administrator* PowerShell. osc never changes firewall settings itself:
  `New-NetFirewallRule -DisplayName "osc: block tdl inbound" -Direction Inbound -Program "$env:LOCALAPPDATA\Programs\tdl\tdl.exe" -Action Block`
  Block rules override allow rules, and loopback traffic from mpv isn't affected.],
  [2. Never click "Allow"], [If Windows asks whether tdl may access networks, choose *Cancel*.],
  [3. Short exposure window], [Serve runs only while mpv plays and is always stopped afterward (T-12, T-13).],
  [4. Checked every time], [`osc doctor` and every playback check (read-only) that the block rule exists for the installed tdl path. If it's missing, playback is refused with exit code 3 and the command above.],
  [5. Upstream], [Optional: suggest a `--host 127.0.0.1` option to the tdl project, and drop control 1 once it ships.],
)

= Threat model

#table(
  columns: (auto, 1fr),
  [Threat], [Control],
  [LAN device fetches your Telegram media while you watch], [§2 controls 1–4.],
  [A bug deletes a file before it's on Telegram], [One `free_local()` with a fresh-export check; 100% branch tests; typed confirmation; dry-run week; CI delete-call guard.],
  [A leftover tdl server after a crash], [Orphan check on every `osc` start; `try/finally` stop; T-13.],
  [Sensitive documents stored unencrypted], [Keep them out of the docs folders (D-2); `osc sync` warns on names like `passport`, `aadhaar`, `pan`, `bank`, `password`.],
  [Telegram session stolen from the PC], [Windows Device Encryption if your hardware supports it; review Telegram → Settings → Devices; osc never copies the session.],
  [Tampered tool downloads], [Official sources only; SHA-256 checked against `tools.lock`; `osc doctor` re-checks.],
  [Command injection through file names or captions], [Argument lists with `shell=False`; captions passed to mpv as a single argument; config validated.],
  [Account banned], [Accepted (R-1): private group, personal use, normal pace.],
)

= Bug hunting program

== Automated (every commit)

- `ruff check`, including security rules (for example, `shell=True` fails the build).
- Delete-call guard: fails if a delete appears outside `free_local()` and the `temp_dir` cleanup.
- `pip-audit` on the development dependencies.

== Red-team hour (end of every milestone)

- Modify a file between upload and free; delete the Telegram message, then run `--free`.
- Kill osc at every store state, and kill it during playback: no orphan tdl, and no duplicate uploads.
- During playback, from another device on your Wi-Fi, try `http://<pc-ip>:8765/`. It *must* fail.
- Remove the firewall rule: playback must be refused.
- Captions or file names containing quotes, `;`, `&`, emoji, or 260+ characters.
- Two `osc` sessions at once: the second must not start a second server on the same port.
- Logged out of tdl, network off, fzf missing.

Every finding becomes a failing test in doc 06 *before* the fix.

== Severity

#table(
  columns: (auto, 1fr, 1fr),
  [Sev], [Meaning], [Rule],
  [S1], [Deleting a local file that isn't on Telegram; the serve port reachable from the network], [*Stop-ship.* Test first, fix now.],
  [S2], [Wrong state or verification, duplicate uploads, an orphaned server], [Fix within the milestone.],
  [S3], [Wrong output, UX, speed], [Backlog, triaged weekly.],
)

#gate[The firewall rule is in place and the LAN test fails as it should, *before* the first real playback. The red-team hour is logged per milestone. No open S1 or S2 bugs.]
