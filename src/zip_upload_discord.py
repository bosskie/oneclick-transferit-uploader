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
import threading
import traceback
from datetime import datetime
from pathlib import Path

import httpx
from transferit import Transferit

# tkinter ships with the standard python.org / winget Python. Guarded so a
# stripped-down Python without it degrades to toast notifications instead of
# crashing.
try:
    import tkinter as tk
    from tkinter import ttk
    _TK_OK = True
except Exception:
    _TK_OK = False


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


# =================== PROGRESS DIALOG (tkinter) =====================
# A small always-on-top window, pinned bottom-right like a download
# manager: shows the current file, a live progress bar, and an
# "item X of Y" counter. Runs its event loop on the MAIN thread while
# the actual zip/upload work runs on a WORKER thread; they communicate
# through a lock-guarded state dict that the UI polls a few times a
# second. If tkinter is unavailable, everything routes to toasts.
class ProgressUI:
    def __init__(self, total_items: int):
        self.total = max(1, total_items)
        self.lock = threading.Lock()
        self.state = {
            "item": "Preparing...",
            "status": "Starting",
            "frac": 0.0,          # 0..1 for determinate; None = indeterminate
            "idx": 0,             # current item number (1-based)
            "final": None,        # final summary text, set when all done
        }
        self._closing = False

        self.root = tk.Tk()
        self.root.title("Transfer.it Uploader")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        try:
            self.root.configure(bg="#1e1e1e")
        except Exception:
            pass

        pad = {"padx": 16, "pady": 4}
        self.lbl_item = tk.Label(self.root, text="", anchor="w",
                                 font=("Segoe UI", 10, "bold"),
                                 fg="#ffffff", bg="#1e1e1e")
        self.lbl_item.pack(fill="x", **pad)

        self.bar = ttk.Progressbar(self.root, orient="horizontal",
                                    length=330, mode="determinate", maximum=100)
        self.bar.pack(padx=16, pady=6)

        self.lbl_status = tk.Label(self.root, text="", anchor="w",
                                   font=("Segoe UI", 9),
                                   fg="#c8c8c8", bg="#1e1e1e")
        self.lbl_status.pack(fill="x", **pad)

        self.lbl_count = tk.Label(self.root, text="", anchor="e",
                                  font=("Segoe UI", 8),
                                  fg="#8a8a8a", bg="#1e1e1e")
        self.lbl_count.pack(fill="x", padx=16, pady=(0, 8))

        self._bar_indeterminate = False
        self._place_bottom_right(370, 150)
        self.root.after(120, self._poll)

    def _place_bottom_right(self, w: int, h: int):
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = sw - w - 24
        y = sh - h - 64  # sit above the taskbar
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    # ---- called from the WORKER thread (thread-safe) ----
    def set(self, item=None, status=None, frac="keep", idx=None):
        with self.lock:
            if item is not None:
                self.state["item"] = item
            if status is not None:
                self.state["status"] = status
            if frac != "keep":
                self.state["frac"] = frac
            if idx is not None:
                self.state["idx"] = idx

    def finish(self, summary: str):
        with self.lock:
            self.state["final"] = summary

    # ---- runs on the MAIN thread ----
    def _poll(self):
        with self.lock:
            s = dict(self.state)

        self.lbl_item.config(text=s["item"])
        self.lbl_status.config(text=s["status"])
        self.lbl_count.config(text=f"{min(s['idx'], self.total)} of {self.total}")

        if s["frac"] is None:
            if not self._bar_indeterminate:
                self.bar.config(mode="indeterminate")
                self.bar.start(12)
                self._bar_indeterminate = True
        else:
            if self._bar_indeterminate:
                self.bar.stop()
                self.bar.config(mode="determinate")
                self._bar_indeterminate = False
            self.bar["value"] = max(0.0, min(1.0, s["frac"])) * 100

        if s["final"] is not None and not self._closing:
            self._closing = True
            self.lbl_item.config(text="Done")
            self.lbl_status.config(text=s["final"])
            if self._bar_indeterminate:
                self.bar.stop()
                self.bar.config(mode="determinate")
            self.bar["value"] = 100
            hold = 4000 if TOAST_DURATION == "long" else 2500
            self.root.after(hold, self.root.destroy)
            return

        if not self._closing:
            self.root.after(120, self._poll)

    def run(self):
        try:
            self.root.mainloop()
        except Exception as e:
            log(f"[WARN] Progress dialog error: {e}")


# Module-level handle set by main() before the worker starts.
_UI = None


def ui_start_item(name: str, idx: int = None) -> None:
    if _UI is not None:
        _UI.set(item=name, status="Preparing", frac=None, idx=idx)
    else:
        toast_start(name)


def ui_progress(status: str, fraction) -> None:
    if _UI is not None:
        _UI.set(status=status, frac=fraction)
    else:
        toast_progress(status, fraction if fraction is not None else 0.0)


def ui_item_result(title: str, message: str) -> None:
    if _UI is not None:
        _UI.set(status=f"{title} — {message}")
    else:
        toast_finish(title, message)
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


# Archive extensions that should NOT be re-zipped — uploaded raw instead.
ARCHIVE_EXTS = {
    ".zip", ".zipx", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2",
    ".tbz2", ".xz", ".txz", ".cab", ".iso", ".arj", ".lzh", ".z",
}
# Multi-part / split-archive suffix patterns (checked on the full filename,
# lowercased) so parts like .part1.rar, .r00, .z01, .001 count as archives.
import re as _re
_MULTIPART_PATTERNS = [
    _re.compile(r"\.part\d+\.rar$"),   # foo.part1.rar
    _re.compile(r"\.r\d{2,}$"),         # foo.r00, foo.r01
    _re.compile(r"\.z\d{2,}$"),         # foo.z01, foo.z02
    _re.compile(r"\.\d{3,}$"),          # foo.001, foo.002 (generic split)
    _re.compile(r"\.7z\.\d{3,}$"),      # foo.7z.001
]


def is_archive_file(path: Path) -> bool:
    name = path.name.lower()
    if path.suffix.lower() in ARCHIVE_EXTS:
        return True
    return any(p.search(name) for p in _MULTIPART_PATTERNS)


def collect_files(folder: Path) -> list:
    """All files inside a folder, recursively."""
    return [p for p in folder.rglob("*") if p.is_file()]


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
        ui_progress(f"Uploading  {human_size(sent)} / {human_size(total)}", sent / total)


def delete_source(item: Path) -> None:
    if item.is_file():
        item.unlink()
    else:
        shutil.rmtree(item)


def upload_one(path_to_upload: Path, display_name: str) -> tuple:
    """Upload a single already-on-disk file (no zipping). Returns (ok, url)."""
    log(f"Uploading (raw): {path_to_upload.name}")
    ui_progress("Uploading", 0.0)
    with Transferit(default_expiry=EXPIRY, default_sender=SENDER_EMAIL) as tx:
        result = tx.upload(
            str(path_to_upload),
            title=display_name,
            on_progress=progress_printer,
        )
    print()  # newline after progress bar
    return True, result.url


def process_item(item: Path, idx: int = 1, total: int = 1) -> bool:
    """Decide whether to zip, then upload, notify, and delete on success.

    Rules:
      - A single selected FILE            -> upload raw, no zip.
      - A FOLDER of only archive files    -> upload each archive raw (one
                                             link per file), no zip. Covers
                                             multi-part RAR/7z sets.
      - A FOLDER with any non-archive     -> zip the whole folder (recursively)
                                             into one archive, upload that.
    """
    log(f"=== Processing: {item.name} ===")
    ui_start_item(item.name, idx=idx)
    made_zip = None
    try:
        # ---- Case 1: a single file ----
        if item.is_file():
            ok, url = upload_one(item, item.name)
            size = item.stat().st_size
            log(f"Upload complete: {url}")
            notify_discord(f"📦 **{item.name}** uploaded ({human_size(size)})\n```{url}```")
            ui_item_result("✅ Uploaded", f"{item.name}  ({human_size(size)})")
            if DELETE_SOURCE_AFTER_UPLOAD:
                log(f"Deleting original: {item}")
                delete_source(item)
            return True

        # ---- Folder: inspect contents ----
        files = collect_files(item)
        if not files:
            log(f"Folder is empty, skipping: {item.name}")
            ui_item_result("Skipped", f"{item.name} is empty")
            return False

        all_archives = all(is_archive_file(f) for f in files)
        files = sorted(files, key=lambda p: p.name.lower())

        # ---- Case 2: folder of only archives -> upload each raw ----
        if all_archives:
            log(f"All {len(files)} file(s) are archives — uploading each raw, no zip.")
            all_ok = True
            for i, f in enumerate(files, 1):
                try:
                    ui_start_item(f"{f.name}  ({i}/{len(files)})", idx=idx)
                    ok, url = upload_one(f, f.name)
                    size = f.stat().st_size
                    log(f"Upload complete: {url}")
                    notify_discord(f"📦 **{f.name}** uploaded ({human_size(size)})\n```{url}```")
                    ui_item_result("✅ Uploaded", f"{f.name}  ({human_size(size)})")
                except Exception as e:
                    all_ok = False
                    log(f"[ERROR] {type(e).__name__}: {e}")
                    log(traceback.format_exc())
                    notify_discord(f"❌ Upload failed for **{f.name}**: `{e}`")
                    ui_item_result("❌ Failed", f"{f.name}: {e}")
            if all_ok and DELETE_SOURCE_AFTER_UPLOAD:
                log(f"Deleting original folder: {item}")
                delete_source(item)
            return all_ok

        # ---- Case 3: mixed / has non-archives -> zip whole folder ----
        log(f"Folder has non-archive content — zipping all into one archive.")
        ui_progress("Zipping...", None)  # None -> indeterminate bar
        made_zip = zip_item(item)
        zip_size = made_zip.stat().st_size

        ok, url = upload_one(made_zip, item.name)
        log(f"Upload complete: {url}")
        notify_discord(f"📦 **{item.name}** uploaded ({human_size(zip_size)})\n```{url}```")
        ui_item_result("✅ Uploaded", f"{item.name}  ({human_size(zip_size)})")

        if DELETE_SOURCE_AFTER_UPLOAD:
            log(f"Deleting original: {item}")
            delete_source(item)
        return True

    except Exception as e:
        log(f"[ERROR] {type(e).__name__}: {e}")
        log(traceback.format_exc())
        notify_discord(f"❌ Upload failed for **{item.name}**: `{e}`")
        ui_item_result("❌ Failed", f"{item.name}: {e}")
        return False

    finally:
        if made_zip and made_zip.exists() and DELETE_ZIP_AFTER_UPLOAD:
            try:
                made_zip.unlink()
            except Exception:
                pass


def run_items(items: list) -> None:
    """Process a list of top-level items sequentially (worker-thread body)."""
    total = len(items)
    succeeded, failed = 0, 0
    for idx, item in enumerate(items, 1):
        if process_item(item, idx=idx, total=total):
            succeeded += 1
        else:
            failed += 1
    log(f"Done. {succeeded} succeeded, {failed} failed.")
    if _UI is not None:
        if failed == 0:
            _UI.finish(f"All {succeeded} upload(s) complete")
        else:
            _UI.finish(f"{succeeded} done, {failed} failed — see log")


def drive(items: list) -> None:
    """Show the progress dialog (main thread) while items process on a worker.
    Falls back to plain sequential processing if tkinter is unavailable."""
    global _UI
    if _TK_OK:
        try:
            _UI = ProgressUI(total_items=len(items))
        except Exception as e:
            log(f"[WARN] Could not open progress dialog, using notifications: {e}")
            _UI = None

    if _UI is not None:
        worker = threading.Thread(target=run_items, args=(items,), daemon=True)
        worker.start()
        _UI.run()          # blocks on main thread until the dialog closes
        worker.join(timeout=2)
    else:
        run_items(items)


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--test-webhook":
        log("Sending test message to Discord...")
        notify_discord("✅ Test message from Transferit Uploader — webhook is working.")
        log(f"Check {LOG_PATH} above for the result.")
        return

    if len(sys.argv) >= 3 and sys.argv[1] == "--item":
        # Single-item mode: right-clicked directly on one specific file/folder.
        item_path = Path(sys.argv[2]).resolve()
        if not item_path.exists():
            log(f"Path does not exist: {item_path}")
            sys.exit(1)
        log(f"Single-item mode: {item_path}")
        drive([item_path])
        return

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
    drive(items)


if __name__ == "__main__":
    main()
