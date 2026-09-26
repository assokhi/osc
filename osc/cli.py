"""osc command line. Exit codes: 0 ok, 1 partial, 2 usage/config, 3 safety block, 130 interrupted."""
import argparse
import contextlib
import datetime
import logging
import msvcrt  # ponytail: Windows-only lock (the target platform); use fcntl if osc ever runs elsewhere
import subprocess
import sys
from pathlib import Path

from osc import config, index, pipeline, tools

log = logging.getLogger("osc")


def main(argv=None) -> int:
    # Piped/scheduled output uses the ANSI code page; one odd filename must not crash a sync.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="osc", description="Personal media & document store on Telegram.")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add a folder to store")
    a.add_argument("folder")
    a.add_argument("--kind", required=True, choices=["docs", "movies", "series"])
    s = sub.add_parser("sync", help="upload new files; --free deletes local copies confirmed on Telegram")
    s.add_argument("--free", action="store_true", help="delete local files that Telegram has confirmed")
    s.add_argument("--dry-run", action="store_true", help="show what --free would delete, delete nothing")
    s.add_argument("--yes", action="store_true", help="skip the typed confirmation (scheduled runs)")
    sub.add_parser("status", help="counts per state")
    r = sub.add_parser("remove", help="stop syncing a folder (files already on Telegram stay there)")
    r.add_argument("folder")
    sub.add_parser("uninstall", help="remove the app installed by the one-line installer")
    args = p.parse_args(argv)

    try:
        return {"add": cmd_add, "sync": cmd_sync, "status": cmd_status, "remove": cmd_remove,
                "uninstall": cmd_uninstall}[args.cmd](args)
    except config.ConfigError as e:
        print(f"x Config problem: {e}")
        return 2
    except KeyboardInterrupt:
        print("\nStopped safely. Resume with: osc sync")
        return 130


def _db():
    return index.connect(config.home() / "osc.db")


def cmd_add(args) -> int:
    folder = Path(args.folder).expanduser().resolve()
    if not folder.is_dir():
        print(f"x Not a folder: {folder}")
        return 2
    if args.kind != "docs":
        print("x Movies and series arrive in milestone M2. Only --kind docs works for now.")
        return 2
    db = _db()
    for s in index.sources(db):
        other = Path(s["path"])
        if folder == other or folder.is_relative_to(other) or other.is_relative_to(folder):
            print(f"x Overlaps an existing folder: {other}")
            return 2
        if folder.name.lower() == other.name.lower():  # captions start with the folder name, so it must be unique
            print(f"x Another folder is already called '{other.name}' ({other}). Rename one of them first.")
            return 2
    index.add_source(db, str(folder), args.kind)
    print(f"Added {folder} as {args.kind}. Next: osc sync")
    return 0


@contextlib.contextmanager
def _run_lock():
    path = config.home() / "osc.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("x Another osc sync is already running.") from None
        try:
            yield
        finally:
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _setup_log() -> None:
    logs = config.home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    for old in sorted(logs.glob("run-*.log"))[:-29]:  # keep the last 30 runs
        old.unlink()
    for h in log.handlers[:]:
        log.removeHandler(h)
        h.close()
    h = logging.FileHandler(logs / f"run-{datetime.datetime.now():%Y%m%d-%H%M%S}.log", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def cmd_sync(args) -> int:
    cfg = config.load()
    _setup_log()
    with _run_lock():
        db = _db()
        if not index.sources(db, "docs"):
            print("x No folders yet. Add one with: osc add <folder> --kind docs")
            return 2
        missing = [s["path"] for s in index.sources(db, "docs") if not Path(s["path"]).is_dir()]
        for path in missing:
            print(f"! Folder not found (renamed, moved or drive unplugged), skipped: {path}")
        changed, sensitive = pipeline.scan(db)
        print(f"Scanned: {changed} new or changed file(s).")
        for path in sensitive:
            print(f"! Looks sensitive, it will be stored UNENCRYPTED: {path}")

        try:
            remote = tools.export(cfg["tg_chat"], cfg["docs_topic"])
            pipeline.match(db, remote)
            uploaded, failed = pipeline.upload_new(db, cfg)
            if uploaded:
                remote = tools.export(cfg["tg_chat"], cfg["docs_topic"])  # fresh: verifies uploads, guards frees
                pipeline.match(db, remote)
        except tools.ToolError as e:
            log.error("%s", e)
            print(f"x {e}\n  Nothing was deleted. Check your login and network, then run: osc sync")
            return 1

        unverified = len(index.in_state(db, "NEW"))
        print(f"Uploaded {uploaded}. Confirmed on Telegram: {len(index.in_state(db, 'TG_OK'))}."
              + (f" Still pending: {unverified} (retried next run)." if unverified else ""))
        for state, why in (("TOO_BIG", "over 2 GB, kept local"), ("EMPTY", "0 bytes, kept local")):
            if n := len(index.in_state(db, state)):
                print(f"! {n} file(s) {why}. See: osc status")

        code = 1 if failed or unverified or missing else 0
        if args.free or args.dry_run:
            code = max(code, _free(db, remote, cfg, args))
        return code


def _free(db, remote, cfg, args) -> int:
    rows = index.in_state(db, "TG_OK")
    dry = args.dry_run or config.in_dry_run(cfg)
    if not rows:
        print("Nothing to free.")
        return 0
    total = sum(r["size"] for r in rows)
    if dry:
        print(f"Dry-run: would delete {len(rows)} local file(s), {pipeline.human(total)}:")
        for r in rows[:20]:
            print(f"  - {r['path']}")
        if len(rows) > 20:
            print(f"  ... and {len(rows) - 20} more")
        if config.in_dry_run(cfg):
            print(f"  (safety period until {cfg['dry_run_until']}; nothing is deleted before then)")
        return 3 if args.free else 0
    print(f"{len(rows)} file(s) are confirmed on Telegram. Deleting them frees {pipeline.human(total)}.")
    if not args.yes and input("Type FREE to continue, anything else to cancel: ").strip() != "FREE":
        print("Cancelled. Nothing was deleted.")
        return 0
    freed, kept = 0, 0
    for r in rows:
        why = pipeline.free_local(db, r, remote, dry_run=False)
        if why is None:
            freed += r["size"]
        else:
            kept += 1
            log.info("kept %s: %s", r["path"], why)
            print(f"  kept {r['path']}: {why}")
    print(f"Freed {pipeline.human(freed)}." + (f" Kept {kept} (see above)." if kept else ""))
    return 1 if kept else 0


def cmd_remove(args) -> int:
    folder = str(Path(args.folder).expanduser().resolve())
    if not index.remove_source(_db(), folder):
        print(f"x Not an osc folder: {folder}")
        return 2
    print(f"Removed {folder}. Files already on Telegram stay there; nothing was deleted.")
    return 0


def cmd_uninstall(args) -> int:
    script = Path(sys.executable).resolve().parent.parent / "uninstall.ps1"
    if not script.is_file():
        print("x osc wasn't installed with the one-line installer, so there's nothing to uninstall.")
        return 2
    # A running Python can't delete its own folder: hand over to PowerShell in its own window.
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                     creationflags=subprocess.CREATE_NEW_CONSOLE)
    return 0


def cmd_status(args) -> int:
    db = _db()
    rows = index.counts(db)
    if not rows:
        print("Nothing stored yet. Next: osc sync" if index.sources(db) else
              "Nothing stored yet. Start with: osc add <folder> --kind docs")
    labels = {"NEW": "waiting to upload", "TG_OK": "on Telegram, still local", "FREED": "on Telegram, freed",
              "TOO_BIG": "too big (kept local)", "EMPTY": "empty (kept local)"}
    for r in rows:
        print(f"  {labels.get(r['state'], r['state']):28} {r['n']:>7,}  {pipeline.human(r['bytes'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
