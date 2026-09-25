#import "template.typ": *
#show: doc.with(title: "UI/UX (Terminal, ani-cli style)", number: "02", owner: "UX designer")

= Principles

+ *Two keystrokes to a movie.* `osc`, type a few letters, Enter. Like ani-cli, with no extra screens.
+ *Safe by default.* Deleting local files needs an explicit flag and a typed confirmation; the first 7 days are dry-run.
+ *Errors are instructions.* What failed, why, and the exact next command.
+ *Quiet success, loud risk.* Anything that blocks a delete, or a failed firewall check, gets its own block.
+ *Accessible.* Menus work with the keyboard alone. Without fzf (or with `--plain`), osc shows numbered lists that work with screen readers. No meaning is carried by color alone.

= Watching: the main flow

```
> osc
  Continue: Dark S01E04  (stopped at 32:10)
  Movies
  Series
  Documents
  Upload new files
> Series ↵            (fzf: type to filter, arrows + Enter to pick)
> dar ↵               -> Dark
> S01E05 ↵
  Starting stream ... ▶ mpv
  (mpv closes)
  Dark S01E05 finished.
  [n]ext S01E06   [r]eplay   [p]revious   [e]pisodes   [m]enu   [q]uit
```

Shortcuts, like ani-cli's flags:

#table(
  columns: (auto, 1fr),
  [Command], [What it does],
  [`osc`], [The main menu above.],
  [`osc play "<search>"`], [Fuzzy-match a title or episode (`osc play "dark s01e05"`) and play it. With several matches, fzf opens with them.],
  [`osc -c`], [Continue the last unfinished item right away.],
  [`osc sync [--free] [--dry-run]`], [Store: scan, remux, upload, verify; `--free` deletes local copies Telegram has confirmed.],
  [`osc add <folder> --kind docs|movies|series`], [Adds a folder. For series, each subfolder becomes a topic ("D:/Series/Dark" becomes "Dark").],
  [`osc get "<search>" --to <dir>`], [Download documents (never overwrites; adds a suffix).],
  [`osc status` · `osc doctor` · `osc rebuild`], [Summary · health checks, including the firewall rule · rebuild the index from the export.],
  [`osc init`], [First run: checks tools, runs `tdl login`, picks the group, creates topics, writes `osc.toml`, and prints the firewall command to run.],
)

= Menu content rules

- *Movies:* `Title (Year)`, newest uploads first; size shown dimmed (`1.8 GB`).
- *Series:* show names; then `S01E01 · title if known`, in season and episode order; a `✓` marks finished episodes and `▸ 32:10` marks partly watched ones, with words beside the symbols (`watched`, `at 32:10`) for screen readers.
- *Documents:* grouped by original folder path; Enter downloads to your Downloads folder and opens the folder.
- *Continue:* only shown when history has an unfinished item; the newest first.

= Store output

```
> osc sync --free
Scanning 4 folders ... 1,910 new files (12.1 GB)
Remuxing "Dune.2021.mkv" -> mp4 (lossless) ... done
[##########----------]  51%  975/1910  5.8 MB/s  ETA 18m
Uploaded 1,910. Verified 1,910.
1,910 files are confirmed on Telegram. Deleting them frees 12.1 GB.
Type FREE to continue, anything else to cancel: FREE
Freed 12.1 GB. Watch any time with: osc
```

```
! Skipped "Dune Part Two (2024).mkv": 5.8 GB after remux, Telegram limit is 2 GB.
  Kept on disk. Options: a smaller release, Telegram Premium (4 GB), or re-encode.
```

```
x Stream did not start within 20 s (tdl serve).
  Check: osc doctor   Or play by download instead: osc play --download "dune"
```

= Interaction rules

- *Progress:* one line, redrawn at most every 500 ms; one line per file with `--plain` or non-terminal output.
- *Confirmations:* the typed word `FREE`; `--yes` exists for scheduled runs, only after dry-run ends.
- *Ctrl+C:* during playback it stops mpv and tdl; during sync it finishes the current step, saves, and exits 130.
- *Exit codes:* `0` ok · `1` partial · `2` usage/config · `3` a safety check blocked a delete or playback (e.g. no firewall rule) · `130` interrupted.

#gate[The main flow reaches playback in at most 3 inputs; the numbered fallback has been tested with `--plain`; every error message names a next command.]
