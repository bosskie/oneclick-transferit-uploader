<<<<<<< HEAD
# Transferit Zip & Upload → Discord

Right-click a file, a folder, or empty space inside a folder → it gets
zipped, uploaded to [transfer.it](https://transfer.it) (no account
needed), the link gets posted to your Discord channel, and the original
is deleted. Progress shows up as a native Windows notification near the
clock — no console window, ever.

## Install

1. **[Download the ZIP](../../archive/refs/heads/main.zip)** of this repo and extract it anywhere.
2. Double-click **`setup.bat`**.
3. Follow the prompts:
   - It checks for Python 3.11+ (offers to install it via `winget` if missing)
   - Installs the required packages automatically
   - Asks where to put the backend files (default: `C:\Tools\TransferitUploader`)
   - Asks for your **Discord webhook URL** (Server Settings → Integrations → Webhooks → New Webhook → Copy URL)
   - Asks sender email, link expiry, whether to auto-delete source files, and how long the final notification should stay visible
   - Installs the right-click context menu (no admin rights needed)
   - Drops an `uninstall.bat` into the install folder

No files need to be opened or edited by hand.

## Using it

One option, wherever you right-click:

- **Empty space inside a folder** → *"Zip & Upload to Transferit (this folder's contents)"* — every top-level item in that folder gets zipped and uploaded individually, one after another.
- **A specific file or folder** → *"Zip & Upload to Transferit"* — uploads just that one item.

Either way it runs silently in the background. Progress shows as a
native Windows notification (the same mechanism OneDrive/Windows Update
use) with a live progress bar — "Zipping...", then "Uploading... X / Y",
then a final "✅ Uploaded" or "❌ Failed" message that stays visible for
the duration you chose during setup (Short ~5s or Long ~25s).

## Troubleshooting

Every run is logged to `upload_log.txt` inside your install folder,
regardless of whether anything appeared on screen — check there first
if something seems off.

For a fully visible run (console window, no auto-dismiss), two scripts
are generated in your install folder but not wired into the right-click
menu, so they won't clutter it:
```cmd
run_upload_debug.bat "C:\path\to\folder"
run_upload_item_debug.bat "C:\path\to\file_or_folder"
```

To test just the Discord connection without doing a full upload:
```cmd
python zip_upload_discord.py --test-webhook
```

## Uninstalling

Open your install folder (default `C:\Tools\TransferitUploader`) and run
`uninstall.bat`. It removes the right-click menu and optionally deletes
the installed files.

## How it works

- Uses [`transferit-py`](https://github.com/viperadnan-git/transferit-py), a community client that talks to transfer.it's MEGA backend directly — no browser, no account.
- The right-click menu is installed per-user under `HKCU:\Software\Classes\...`, so no admin rights or UAC prompt are required.
- Progress notifications use [`windows-toasts`](https://pypi.org/project/windows-toasts/), a wrapper around the native WinRT toast API — the same system Windows itself uses for Action Center notifications. If it's ever unavailable for any reason, uploads continue normally; you just lose the live progress popup (everything's still in `upload_log.txt` and Discord).
- Your Discord webhook and other settings live in `config.json`, written **only** inside your chosen install folder at setup time — it's never part of this repo, so there's nothing sensitive to accidentally commit if you fork or modify this project.

## Notes / caveats

- Each run creates one zip per item, uploads it, then deletes both the
  zip and the original source item on success. Failed items are left
  untouched so nothing is lost.
- Link expiry defaults to 7 days — configurable during setup.
- Native Windows toast duration is limited to two OS presets — Short
  (~5s) or Long (~25s) — not arbitrary custom seconds. This is a
  Windows accessibility constraint, not a limitation of this tool.
- This relies on the community `transferit-py` project reverse-engineering
  transfer.it's client rather than an official API. If transfer.it changes
  something internally, uploads could break until the library updates.
=======
# oneclick-transferit-uploader
A zero-config Windows automation tool: right-click any file or folder, and it gets zipped, uploaded to transfer.it (no MEGA/transfer.it account needed), the link posted to your Discord channel, and the original deleted — all via native Windows notifications, no console windows.
>>>>>>> f78595bc06cc388ed312b321cdc458cd8e412c4f
