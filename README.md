# osc

A Windows app that keeps your documents, photos, movies and series in your own private Telegram group, and opens or streams them from there. There is no server: your group is the storage, and osc runs only while its window is open.

## See it in a minute

<a href="docs/demo.mp4"><img src="docs/demo.gif" width="840" alt="Demo of osc: sign in by scanning a code, pick a Telegram group and its folders, upload a document and a movie, open a document, browse photos, play a movie, pick an episode, and search everything."></a>

Everything in the demo is made up. For a sharper copy, open [the video](docs/demo.mp4) (1 minute, no sound).

## Install

You need 64-bit Windows 10 or 11 and a Telegram account. You don't need admin rights to install.

1. Press Start, type **PowerShell** and open it.
2. Paste this line and press Enter:

   ```powershell
   irm https://github.com/assokhi/osc/releases/latest/download/install.ps1 | iex
   ```

3. osc opens by itself. Next time, type **osc** in the Start menu.

The installer also downloads [tdl](https://github.com/iyear/tdl) (talks to Telegram) and [mpv](https://mpv.io) (plays videos). Every download is checked against a SHA-256 before anything is installed. You can read the script first: [release/install.ps1](release/install.ps1).

## First run

1. **Sign in.** In Telegram on your phone, open Settings → Devices → **Link Desktop Device** and scan the code osc shows.
2. **Pick your group.** It has to be a group with **Topics** turned on. If you don't have one, osc shows you how to make it.
3. **Pick your folders.** Each topic in the group can be a folder in osc. New topics are made in the Telegram app, not in osc. Turn **Stream** on for folders of movies or series, and leave it off for documents and photos.
4. **Turn on encryption** in Settings → Encryption, before you upload documents or photos. Write the recovery code on paper: if this PC breaks, it is the only way to open your encrypted files.

If osc asks to add a Windows Firewall rule, accept it. Without the rule, other devices on your Wi-Fi could reach osc while it plays a video, so osc won't open files until it is in place. This is the one step that needs admin.

## Good to know

- After an upload is confirmed on Telegram, osc removes the copy on your PC. You can turn this off in the upload window.
- With encryption on, documents and photos are encrypted on your PC before upload, and Telegram can't read them. Movies and series are never encrypted.
- Documents and photos can be up to 2 GB each. Larger movies and episodes are uploaded in parts and play as one.

## Update

Close osc and run the install line again. Your settings and Telegram sign-in stay as they are.

## Uninstall

Run `osc uninstall` in PowerShell. It asks before deleting your settings and encryption key, and never touches your files on Telegram.

## Development

You need Python 3.12 or newer on Windows. The tests use a fake Telegram, so they need no account.

```powershell
python -m pip install telethon==1.46.0 ruff==0.16.9
python -m unittest discover -s tests -t .
python -m ruff check .
```

To release, change `version` in `pyproject.toml` and push to `main`. GitHub Actions then runs the tests, builds the zip and publishes it under [Releases](https://github.com/assokhi/osc/releases). The design docs are in [docs/plan](docs/plan).
