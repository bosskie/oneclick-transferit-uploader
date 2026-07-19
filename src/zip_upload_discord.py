"""
zip_upload_discord.py

For every file/folder directly inside a target directory:
  1. Zip it (each item becomes its own zip)
  2. Upload the zip to transfer.it (no account needed)
  3. Post the share link to a Discord webhook
  4. Delete the original file/folder from the target directory

All settings come from config.json, placed next to this script by the
installer (setup.ps1). Nothing needs to be edited by hand.

Usage:
    python zip_upload_discord.py "C:\\path\\to\\folder"
"""

import sys
import os
import json
import time
import shutil
import zipfile
import traceback
from datetime import datetime
from pathlib import Path

import httpx
from transferit import Transferit

# ============================= CONFIG =============================
SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "config.json"


def load_config() -> dict:
    defaults = {
        "discord_webhook_url": "",
        "sender_email": "me@example.com",
        "expiry": "7d",
        "delete_zip_after_upload": True,
        "delete_source_after_upload": True,
        "zip_output_dir": os.environ.get("TEMP", "."),
        "toast_duration": "short",
    }
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                user_cfg = json.load(f)
            for k, v in user_cfg.items():
                if v is not None:
                    defaults[k] = v
        except Exception as e:
            print(f"[WARN] Failed to read config.json ({e}); using defaults.")
    else:
        print(f"[WARN] No config.json found at {CONFIG_PATH}; using defaults. "
              f"Run setup again if this looks wrong.")
    return defaults


CFG = load_config()
DISCORD_WEBHOOK_URL = CFG["discord_webhook_url"]
SENDER_EMAIL = CFG["sender_email"]
EXPIRY = CFG["expiry"]
DELETE_ZIP_AFTER_UPLOAD = CFG["delete_zip_after_upload"]
DELETE_SOURCE_AFTER_UPLOAD = CFG["delete_source_after_upload"]
ZIP_OUTPUT_DIR = CFG["zip_output_dir"]
TOAST_DURATION = CFG["toast_duration"]  # "short" (~5s) or "long" (~25s)

LOG_PATH = SCRIPT_DIR / "upload_log.txt"


def log(msg: str) -> None:
    """Print AND persist to a log file — critical since the silent/vbs
    launcher has no visible console, so print() alone goes nowhere."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {msg}"
    print(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
# ====================================================================


# =================== WINDOWS TOAST NOTIFICATIONS ===================
# Native Action Center progress toasts (same mechanism OneDrive/Windows
# Update use). Every call here is wrapped defensively — if the toast
# subsystem is unavailable or its API shape changes, we log once and
# silently stop trying, never breaking the actual upload pipeline.
try:
    from windows_toasts import WindowsToaster, Toast, ToastProgressBar
    _TOAST_IMPORT_OK = True
except Exception:
    _TOAST_IMPORT_OK = False

_toaster = None
_toaster_broken = False
_current_toast = None
_last_toast_update = 0.0
_TOAST_MIN_INTERVAL = 1.0  # seconds between progress updates, keeps this cheap


def _get_toaster():
    global _toaster, _toaster_broken
    if _toaster_broken or not _TOAST_IMPORT_OK:
        return None
    if _toaster is None:
        try:
            _toaster = WindowsToaster("Transferit Uploader")
        except Exception as e:
            log(f"[WARN] Windows notifications unavailable, continuing without them: {e}")
            _toaster_broken = True
            return None
    return _toaster


def toast_start(item_name: str) -> None:
    global _current_toast
    toaster = _get_toaster()
    if not toaster:
        return
    try:
        bar = ToastProgressBar(status="Starting...", caption=item_name, progress=0.0)
        t = Toast(text_fields=["Zip & Upload to Transferit"])
        t.progress_bar = bar
        toaster.show_toast(t)
        _current_toast = t
    except Exception as e:
        log(f"[WARN] Toast start failed, continuing without live progress: {e}")
        _current_toast = None


def toast_progress(status: str, fraction: float) -> None:
    global _last_toast_update
    toaster = _get_toaster()
    if not toaster or _current_toast is None:
        return
    now = time.monotonic()
    if now - _last_toast_update < _TOAST_MIN_INTERVAL:
        return
    _last_toast_update = now
    try:
        _current_toast.progress_bar.status = status
        _current_toast.progress_bar.progress = max(0.0, min(1.0, fraction))
        toaster.update_toast(_current_toast)
    except Exception:
        pass  # non-fatal; live progress is a nice-to-have, not required


def toast_finish(title: str, message: str) -> None:
    toaster = _get_toaster()
    if not toaster:
        return
    try:
        t = Toast(text_fields=[title, message])
        if hasattr(t, "duration"):
            t.duration = "long" if TOAST_DURATION == "long" else "short"
        toaster.show_toast(t)
    except Exception as e:
        log(f"[WARN] Toast finish failed: {e}")
# ====================================================================


def notify_discord(message: str) -> None:
    if not DISCORD_WEBHOOK_URL:
        log("[WARN] Discord webhook not configured — skipping notification.")
        log(f"[INFO] Message that would have been sent:\n{message}")
        return
    try:
        r = httpx.post(DISCORD_WEBHOOK_URL, json={"content": message}, timeout=15)
        r.raise_for_status()
        log(f"[INFO] Discord notified successfully (HTTP {r.status_code}).")
    except httpx.HTTPStatusError as e:
        log(f"[ERROR] Discord webhook rejected the message: "
            f"HTTP {e.response.status_code} — {e.response.text}")
    except Exception as e:
        log(f"[ERROR] Failed to reach Discord webhook: {e}")


def human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:,.1f} {unit}"
        size /= 1024
    return f"{size:,.1f} PB"


def zip_item(item: Path) -> Path:
    """Zip a single top-level file or folder into its own zip file."""
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = item.stem if item.is_file() else item.name
    zip_path = Path(ZIP_OUTPUT_DIR) / f"{base_name}-{timestamp}.zip"

    log(f"Zipping '{item.name}' -> '{zip_path}'")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        if item.is_file():
            zf.write(item, arcname=item.name)
        else:
            for root, _, files in os.walk(item):
                for f in files:
                    full = Path(root) / f
                    arcname = full.relative_to(item.parent)
                    zf.write(full, arcname=str(arcname))
    return zip_path


def progress_printer(sent: int, total: int) -> None:
    if total:
        pct = sent / total * 100
        print(f"\rUploading: {pct:6.1f}%  ({sent:,} / {total:,} bytes)", end="", flush=True)
        toast_progress(f"Uploading... {human_size(sent)} / {human_size(total)}", sent / total)


def delete_source(item: Path) -> None:
    if item.is_file():
        item.unlink()
    else:
        shutil.rmtree(item)


def process_item(item: Path) -> bool:
    """Zip, upload, notify, delete. Returns True on full success."""
    log(f"=== Processing: {item.name} ===")
    toast_start(item.name)
    zip_path = None
    try:
        toast_progress("Zipping...", 0.0)
        zip_path = zip_item(item)
        zip_size = zip_path.stat().st_size

        log("Uploading to transfer.it ...")
        toast_progress("Uploading...", 0.0)
        with Transferit(default_expiry=EXPIRY, default_sender=SENDER_EMAIL) as tx:
            result = tx.upload(
                str(zip_path),
                title=item.name,
                on_progress=progress_printer,
            )
        print()  # newline after the progress bar

        url = result.url
        log(f"Upload complete: {url}")

        notify_discord(f"📦 **{item.name}** uploaded ({human_size(zip_size)})\n```{url}```")
        toast_finish("✅ Upload complete", f"{item.name} — {human_size(zip_size)}")

        if DELETE_SOURCE_AFTER_UPLOAD:
            log(f"Deleting original: {item}")
            delete_source(item)

        return True

    except Exception as e:
        log(f"[ERROR] {type(e).__name__}: {e}")
        log(traceback.format_exc())
        notify_discord(f"❌ Upload failed for **{item.name}**: `{e}`")
        toast_finish("❌ Upload failed", f"{item.name}: {e}")
        return False

    finally:
        if zip_path and zip_path.exists() and DELETE_ZIP_AFTER_UPLOAD:
            try:
                zip_path.unlink()
            except Exception:
                pass


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--test-webhook":
        log("Sending test message to Discord...")
        notify_discord("✅ Test message from Transferit Uploader — webhook is working.")
        log(f"Check {LOG_PATH} above for the result.")
        return

    if len(sys.argv) >= 3 and sys.argv[1] == "--item":
        # Single-item mode: right-clicked directly on one specific file or
        # folder. Zip/upload/notify/delete just that item, nothing else.
        item_path = Path(sys.argv[2]).resolve()
        if not item_path.exists():
            log(f"Path does not exist: {item_path}")
            sys.exit(1)
        log(f"Single-item mode: {item_path}")
        ok = process_item(item_path)
        sys.exit(0 if ok else 1)

    if len(sys.argv) < 2:
        print("Usage: zip_upload_discord.py <folder_path>")
        print("       zip_upload_discord.py --item <file_or_folder_path>")
        print("       zip_upload_discord.py --test-webhook")
        sys.exit(1)

    target_dir = Path(sys.argv[1]).resolve()
    if not target_dir.is_dir():
        log(f"Not a folder: {target_dir}")
        sys.exit(1)

    items = sorted(target_dir.iterdir())
    if not items:
        log(f"Folder is empty, nothing to do: {target_dir}")
        return

    log(f"Found {len(items)} item(s) in {target_dir}")

    succeeded, failed = 0, 0
    for item in items:
        if process_item(item):
            succeeded += 1
        else:
            failed += 1

    log(f"Done. {succeeded} succeeded, {failed} failed.")


if __name__ == "__main__":
    main()
