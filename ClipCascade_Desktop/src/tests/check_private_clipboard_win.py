"""End-to-end dry run of the fleet patch on Windows (no server connection).

Runs the real clipboard monitor and the real ClipboardManager send pipeline, with the
"send to server" step replaced by a recorder. It overwrites the clipboard of the PC it
runs on (and restores plain text that was there before), so it is not part of the
unit-test discovery. Run it by hand:

    cd ClipCascade_Desktop/src && python tests/check_private_clipboard_win.py
"""
import io
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import win32clipboard  # noqa: E402
import win32con  # noqa: E402
from PIL import Image  # noqa: E402

from clipboard.clipboard_manager import ClipboardManager  # noqa: E402
from clipboard import clipboard_monitor_win  # noqa: E402
from clipboard.clipboard_monitor_win import _open_clipboard  # noqa: E402
from clipboard.private_clipboard import (  # noqa: E402
    SKIP_LOG_MESSAGE,
    WIN_CLOUD_FORMAT,
    WIN_EXCLUDE_FORMAT,
    WIN_HISTORY_FORMAT,
)

SETTLE = 2.0  # monitor sleeps 0.5 s before reading; the worker then prepares the send


class StubConfig:
    data = {
        "send_clipboard": True,
        "receive_clipboard": True,
        "enable_image_sharing": True,
        "enable_file_sharing": False,
        "maxsize": None,
        "max_clipboard_size_local_limit_bytes": None,
        "clipboard_notifications": False,
    }


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def dib_bytes(color):
    with io.BytesIO() as out:
        Image.new("RGB", (8, 8), color).save(out, format="BMP")
        return out.getvalue()[14:]


def set_clipboard(text=None, dib=None, markers=None):
    _open_clipboard()
    try:
        win32clipboard.EmptyClipboard()
        if text is not None:
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        if dib is not None:
            win32clipboard.SetClipboardData(win32con.CF_DIB, dib)
        for name, data in (markers or {}).items():
            win32clipboard.SetClipboardData(win32clipboard.RegisterClipboardFormat(name), data)
    finally:
        win32clipboard.CloseClipboard()


def get_clipboard_text_and_marker():
    _open_clipboard()
    try:
        text = None
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
        marker = win32clipboard.IsClipboardFormatAvailable(
            win32clipboard.RegisterClipboardFormat(WIN_EXCLUDE_FORMAT))
        return text, bool(marker)
    finally:
        win32clipboard.CloseClipboard()


def main():
    capture = LogCapture()
    logging.getLogger().addHandler(capture)
    logging.getLogger().setLevel(logging.DEBUG)

    try:
        saved, _ = get_clipboard_text_and_marker()
    except Exception:
        saved = None

    sent = []
    manager = ClipboardManager(StubConfig())
    manager.on_copy(lambda payload, kind, **kw: sent.append((kind, payload)))
    time.sleep(1.0)  # let the monitor window start

    D0, D1 = (0).to_bytes(4, "little"), (1).to_bytes(4, "little")
    results = []

    def case(name, expect_sent, **clip):
        before_skips = sum(line.startswith(SKIP_LOG_MESSAGE) for line in capture.lines)
        sent.clear()
        set_clipboard(**clip)
        time.sleep(SETTLE)
        got = len(sent) > 0
        skipped = sum(line.startswith(SKIP_LOG_MESSAGE) for line in capture.lines) > before_skips
        ok = got == expect_sent and skipped == (not expect_sent)
        results.append(ok)
        what = f"sent {sent[0][0]}" if got else "not sent"
        if not ok:
            print("    recent log:", [line for line in capture.lines[-5:]])
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {what}; skip logged: {skipped}")

    case("normal text", True, text="fleet test: normal text")
    case("text + ExcludeClipboardContentFromMonitorProcessing", False,
         text="fleet test: PRIVATE-1", markers={WIN_EXCLUDE_FORMAT: b""})
    case("text + CanIncludeInClipboardHistory=0", False,
         text="fleet test: PRIVATE-2", markers={WIN_HISTORY_FORMAT: D0})
    case("text + CanUploadToCloudClipboard=0", False,
         text="fleet test: PRIVATE-3", markers={WIN_CLOUD_FORMAT: D0})
    case("text + both DWORDs=1", True,
         text="fleet test: history allowed", markers={WIN_HISTORY_FORMAT: D1, WIN_CLOUD_FORMAT: D1})
    case("normal image", True, dib=dib_bytes("red"))
    case("image + ExcludeClipboardContentFromMonitorProcessing", False,
         dib=dib_bytes("blue"), markers={WIN_EXCLUDE_FORMAT: b""})
    case("same normal text again after a private copy", True, text="fleet test: normal text")

    # Local clipboard untouched: a private copy stays pasteable on this PC, marker intact.
    set_clipboard(text="fleet test: PRIVATE-4", markers={WIN_EXCLUDE_FORMAT: b""})
    time.sleep(SETTLE)
    text, marker = get_clipboard_text_and_marker()
    ok = text == "fleet test: PRIVATE-4" and marker
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] private copy still on local clipboard with marker: {ok}")

    # Receiving is unaffected: content from another device lands on the local clipboard
    # and is not echoed back.
    sent.clear()
    manager.content_to_clipboard("fleet test: from another device", "text")
    time.sleep(SETTLE)
    text, _ = get_clipboard_text_and_marker()
    ok = text == "fleet test: from another device" and not sent
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] received text pasted locally, not echoed: {ok}"
          f" (local clipboard matches: {text == 'fleet test: from another device'}, echoed: {[k for k, _ in sent]})")

    leaked = [line for line in capture.lines if "PRIVATE" in line]
    ok = not leaked
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] private text never appears in the log: {ok}")

    clipboard_monitor_win.stop()
    if saved is not None:
        set_clipboard(text=saved)

    print(f"{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
