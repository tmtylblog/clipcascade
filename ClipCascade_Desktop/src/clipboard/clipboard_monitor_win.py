import logging
import win32gui
import win32api
import win32con
import win32clipboard
import threading
import ctypes
import time
from PIL import ImageGrab

import os

from clipboard import paste_guard
from clipboard.private_clipboard import (
    is_private_windows,
    is_trusted_windows_owner,
    windows_clipboard_owner_path,
    log_skip,
    read_windows_private_formats,
)


_clipboard_thread = None
_hwnd = None  # Store the window handle
_callback_update = None
_block_image_once = False


def _open_clipboard(attempts=10, delay=0.05):
    """OpenClipboard, retrying briefly while another app (clipboard history, a password
    manager) holds it. Raises if it stays locked; nothing is sent then."""
    for attempt in range(attempts):
        try:
            win32clipboard.OpenClipboard()
            return
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def _read_trusted_text_now():
    """Text owned by a trusted program (Aqua Voice), read immediately; else None."""
    try:
        _open_clipboard()
    except Exception:
        return None
    try:
        if not is_trusted_windows_owner(windows_clipboard_owner_path(), os.environ.get("LOCALAPPDATA")):
            return None
        if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return None
        text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
        paste_guard.note_aqua_text(ctypes.windll.user32.GetClipboardSequenceNumber())
        return text
    except Exception:
        return None
    finally:
        win32clipboard.CloseClipboard()


def _get_clipboard_content(enable_image_monitoring=False, enable_file_monitoring=False):
    """
    Get the content of the clipboard.

    Image:
        PNG -> PngImagePlugin.PngImageFile
        DIB -> BmpImagePlugin.DibImageFile
        PNG, DIB, JPG, etc. -> [file_path1, file_path2, ...]

    Text:
        CF_UNICODETEXT, CF_TEXT -> str

    Files:
        CF_HDROP -> (file_path1, file_path2, ...)
    """
    # Fleet patch: Aqua Voice puts the user's previous clipboard back well under a second
    # after a dictation, so a dictation is read at once, before the usual settle delay.
    trusted = _read_trusted_text_now()
    if trusted is not None:
        return ("text", trusted)

    # sleep 0.5 to avoid clipboard not ready for read
    time.sleep(0.5)
    clipboard_type = None
    clipboard_content = None
    read_image = False
    # Fleet patch: remember the clipboard generation so the private-marker check and the
    # content read are known to refer to the same copy (see the check at the end).
    sequence = ctypes.windll.user32.GetClipboardSequenceNumber()

    _open_clipboard()
    try:
        # Fleet patch: never send content a password manager marked as private.
        markers = read_windows_private_formats()
        if is_private_windows(markers) and not is_trusted_windows_owner(
            windows_clipboard_owner_path(), os.environ.get("LOCALAPPDATA")
        ):
            log_skip(markers)
            return (None, None)

        if (
            enable_image_monitoring
            and win32clipboard.IsClipboardFormatAvailable(win32con.CF_BITMAP)
            and not (enable_file_monitoring and win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP))
        ):
            read_image = True
        elif enable_file_monitoring and win32clipboard.IsClipboardFormatAvailable(
            win32con.CF_HDROP
        ):
            clipboard_type = "files"
            clipboard_content = win32clipboard.GetClipboardData(win32con.CF_HDROP)
        elif win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            clipboard_type = "text"
            clipboard_content = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
        elif win32clipboard.IsClipboardFormatAvailable(win32con.CF_TEXT):
            clipboard_type = "text"
            # CF_TEXT uses the active Windows ANSI code page, not UTF-8.
            clipboard_content = win32clipboard.GetClipboardData(win32con.CF_TEXT).decode("mbcs")
    finally:
        win32clipboard.CloseClipboard()

    if read_image:
        clipboard_type = "image"
        clipboard_content = ImageGrab.grabclipboard()

    if ctypes.windll.user32.GetClipboardSequenceNumber() != sequence:
        # The clipboard changed while it was read, so the content may belong to a newer
        # copy than the one checked above. Drop it; that newer copy raises its own
        # WM_CLIPBOARDUPDATE and is checked and read then.
        return (None, None)

    return (clipboard_type, clipboard_content)


def _process_message(
    hwnd: int,
    msg: int,
    wparam: int,
    lparam: int,
    enable_image_monitoring=False,
    enable_file_monitoring=False,
):
    global _block_image_once
    WM_CLIPBOARDUPDATE = 0x031D
    if msg == WM_CLIPBOARDUPDATE:
        clip = _get_clipboard_content(enable_image_monitoring, enable_file_monitoring)

        try:
            if clip[0] == "text" and _callback_update:
                _callback_update(clip[0], clip[1])

            if enable_image_monitoring and clip[0] == "image" and _callback_update:
                if _block_image_once:
                    _block_image_once = False
                else:
                    _callback_update(clip[0], clip[1])

            if enable_file_monitoring and clip[0] == "files" and _callback_update:
                _callback_update(clip[0], clip[1])
        except Exception as e:
            logging.error(f"Error processing clipboard update: {e}")
    return 0


def _create_window(enable_image_monitoring=False, enable_file_monitoring=False):
    global _hwnd
    className = "ClipboardHook"
    wc = win32gui.WNDCLASS()
    wc.lpfnWndProc = lambda hwnd, msg, wparam, lparam: _process_message(
        hwnd, msg, wparam, lparam, enable_image_monitoring, enable_file_monitoring
    )
    wc.lpszClassName = className
    wc.hInstance = win32api.GetModuleHandle(None)
    class_atom = win32gui.RegisterClass(wc)
    _hwnd = win32gui.CreateWindow(
        class_atom, className, 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None
    )


def _runner(enable_image_monitoring=False, enable_file_monitoring=False):
    global _hwnd
    _create_window(enable_image_monitoring, enable_file_monitoring)
    ctypes.windll.user32.AddClipboardFormatListener(_hwnd)
    try:
        win32gui.PumpMessages()
    finally:
        ctypes.windll.user32.RemoveClipboardFormatListener(_hwnd)
        win32gui.DestroyWindow(_hwnd)
        win32gui.UnregisterClass("ClipboardHook", win32api.GetModuleHandle(None))


def _start(enable_image_monitoring=False, enable_file_monitoring=False):
    global _clipboard_thread
    if not _clipboard_thread:
        _clipboard_thread = threading.Thread(
            target=_runner,
            args=(enable_image_monitoring, enable_file_monitoring),
            daemon=True,
        )
        _clipboard_thread.start()
        paste_guard.start()  # fleet patch: Moonlight + Aqua Voice, see paste_guard.py


def stop():
    global _clipboard_thread, _hwnd, _callback_update, _block_image_once
    if _clipboard_thread and _hwnd:
        win32gui.PostMessage(
            _hwnd, win32con.WM_QUIT, 0, 0
        )  # Send WM_QUIT to the window
        _clipboard_thread.join()  # Wait for the thread to finish
        _clipboard_thread = None
        _hwnd = None
        _callback_update = None
        _block_image_once = False
        logging.info("Clipboard monitor stopped")


def wait():
    global _clipboard_thread
    if _clipboard_thread:
        _clipboard_thread.join()


def enable_block_image_once():
    global _block_image_once
    _block_image_once = True


def on_update(callback, enable_image_monitoring=False, enable_file_monitoring=False):
    global _callback_update
    _callback_update = callback
    _start(enable_image_monitoring, enable_file_monitoring)
