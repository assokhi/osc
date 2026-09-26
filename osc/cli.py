"""osc command line: `osc` opens the app; `osc uninstall` removes it (docs/plan 09, G-1)."""
import argparse
import subprocess
import sys
from pathlib import Path

from osc import tools


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="osc", description="Your files and movies, kept in your own Telegram group.")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("uninstall", help="remove the app installed by the one-line installer")
    args = p.parse_args(argv)
    if args.cmd == "uninstall":
        return cmd_uninstall()
    tools.open_app()
    print("Opening osc…")
    return 0


def cmd_uninstall() -> int:
    script = Path(sys.executable).resolve().parent.parent / "uninstall.ps1"
    if not script.is_file():
        print("x osc wasn't installed with the one-line installer, so there's nothing to uninstall.")
        return 2
    # A running Python can't delete its own folder: hand over to PowerShell in its own window.
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                     creationflags=subprocess.CREATE_NEW_CONSOLE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
