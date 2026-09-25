#import "template.typ": *
#show: doc.with(title: "CI/CD, Release & Operations", number: "07", owner: "DevOps / release manager")

= Repository setup (start of M1)

+ `git init` in `D:\projects\osc`, then push to a *private* GitHub repository.
+ `main` is always releasable. Work happens on short branches (git worktrees for parallel work), merged by pull request once CI passes.
+ `.gitignore`: `osc.toml`, `*.db`, the temp, watch and log folders, and anything from tdl's data folder. *No session or config ever enters git.*
+ On a fresh clone, "run the tests" works first try: `py -3.12 -m unittest`, with ffmpeg taken from `tools.lock`.

= Continuous integration (GitHub Actions)

Runs on every push and pull request, on `windows-latest`.

#table(
  columns: (auto, 1fr),
  [Step], [Check],
  [1 Setup], [Python 3.12; ffmpeg at the `tools.lock` version, SHA-256 verified.],
  [2 Lint], [`ruff check .`],
  [3 Delete guard], [Fails if a delete call appears outside `free_local()` and the temp/watch cleanup.],
  [4 Tests], [`python -m unittest discover -s tests` (fake tdl, real ffmpeg on tiny clips).],
  [5 Coverage gate], [100% branches on `free_local()`, the playback `try/finally` and the store states.],
  [6 Audit], [`pip-audit` on the development dependencies.],
)

#note[CI never touches your Telegram account: no secrets in CI and no ban risk. The real-account E2E runs on your PC before a release.]

= Release

+ The doc-06 release checklist is green.
+ Bump the version in `pyproject.toml` (`0.x` until v1.0) and add to `CHANGELOG.md`.
+ Tag `vX.Y.Z`. A release workflow builds the wheel and attaches it to a GitHub Release.
+ Install: `py -3.12 -m pip install --user <wheel>`. tdl, ffmpeg, mpv and fzf are installed from `tools.lock` (see `docs/runbook-manual.md`).
+ Run `osc doctor`, then `osc sync --dry-run`, before re-enabling the schedule.

*Rollback:* reinstall the previous wheel. Schema migrations back up the index first (`index.pre-vN.db`). The index can be rebuilt anyway (`osc rebuild`).

= Deployment on the PC

#table(
  columns: (auto, 1fr),
  [Item], [Setting],
  [Schedule (optional)], [Task Scheduler: `osc sync --free --yes` daily at 02:00, "only if network available", "don't start a new instance". Without `--free` during the dry-run week.],
  [Firewall], [The inbound block rule for `tdl.exe` (doc 05 §2). *Re-check after every tdl upgrade* if the install path changes.],
  [mpv], [Optional in `%APPDATA%\mpv\mpv.conf`: `cache-secs=120` and `demuxer-max-bytes=500M` for smoother streaming.],
  [Logs], [`%LOCALAPPDATA%\osc\logs`, keeping the last 30.],
  [Alerts], [Two failed scheduled runs in a row trigger a Windows notification with the fix command.],
)

= Operations calendar

#table(
  columns: (auto, 1fr),
  [When], [Task],
  [Weekly], [Glance at `osc status`: nothing stuck, no pile-up of `TOO_BIG` files.],
  [Quarterly], [Check tdl, ffmpeg and mpv releases. Upgrade on a branch, re-capture the export fixtures, and run all tests and E2E before merging.],
  [When needed], [Telegram → Settings → Devices: remove sessions you don't recognize.],
)

= Incident runbooks

#table(
  columns: (auto, 1fr),
  [Incident], [Response],
  [Telegram account lost or banned], [Accepted risk: stored content is gone. Stop `--free`. Create a new account and group, update `tg_chat`, then `osc rebuild` (empty) and `osc sync` re-uploads whatever is still local.],
  [Group or messages deleted by mistake], [Files still local are re-uploaded on the next `osc sync` (T-03). Freed files are gone. Accepted, as they were throwaway or can be downloaded again.],
  [Index corrupted or lost], [`osc rebuild`.],
  [tdl upgrade breaks parsing], [The contract test catches it in CI. Pin back to the old version in `tools.lock`.],
  [osc bug in daily use], [Disable the scheduled task, file it as S1–S3 (doc 05), and roll back if S1.],
)

#gate[CI green on `main`; the release checklist signed off per version; the first quarterly upgrade check logged.]
