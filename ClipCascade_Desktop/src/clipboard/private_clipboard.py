"""Detect clipboard content that its source app marked as private (password managers).

Fleet patch (tmtylblog/clipcascade, branch `fleet`): such content is never sent to other
devices. Only the outgoing path is filtered; the local clipboard is never read beyond the
marker formats, never modified, and content received from other devices is untouched.

Windows markers (documented by Microsoft, set by 1Password, KeePass, Bitwarden, ...):
  * "ExcludeClipboardContentFromMonitorProcessing": present at all -> private
  * "CanIncludeInClipboardHistory": DWORD 0 -> private
  * "CanUploadToCloudClipboard":    DWORD 0 -> private
Trusted sources (Freddie, 2026-12-06): Aqua Voice marks every dictation with
"ExcludeClipboardContentFromMonitorProcessing", but dictations must sync. Content whose
clipboard owner is Aqua's own bridge program, installed in the user's profile, is not
treated as private. Aqua puts the previous clipboard back about a second later; that
restore has no owner and keeps the marker, so it stays local as before.
Linux marker (KDE convention, set by 1Password for Linux, KeePassXC, ...):
  * target "x-kde-passwordManagerHint" with value "secret" -> private

The decision functions are pure so they can be unit tested on any platform.
"""
import logging
import struct

WIN_EXCLUDE_FORMAT = "ExcludeClipboardContentFromMonitorProcessing"
WIN_HISTORY_FORMAT = "CanIncludeInClipboardHistory"
WIN_CLOUD_FORMAT = "CanUploadToCloudClipboard"
WIN_PRIVATE_FORMATS = (WIN_EXCLUDE_FORMAT, WIN_HISTORY_FORMAT, WIN_CLOUD_FORMAT)

LINUX_PASSWORD_HINT_TARGET = "x-kde-passwordManagerHint"

SKIP_LOG_MESSAGE = "skipped private clipboard content"

_MISSING = object()


# (exe name, folder under %LOCALAPPDATA% it must live in), compared case-insensitively.
TRUSTED_WINDOWS_OWNERS = (("aquawindowsbridge.exe", "aqua-voice"),)


def is_trusted_windows_owner(owner_path, local_appdata) -> bool:
    """True if the clipboard owner is a trusted program (see TRUSTED_WINDOWS_OWNERS).
    The full path must sit inside the named folder under the user's %LOCALAPPDATA%, so
    another program with the same file name elsewhere is not trusted."""
    import ntpath

    if not owner_path or not local_appdata:
        return False
    path = ntpath.normcase(ntpath.normpath(owner_path))
    for exe, folder in TRUSTED_WINDOWS_OWNERS:
        root = ntpath.normcase(ntpath.normpath(ntpath.join(local_appdata, folder))) + "\\"
        if ntpath.basename(path) == exe and path.startswith(root):
            return True
    return False


def windows_clipboard_owner_path():
    """Full path of the program that owns the clipboard now, or None if unknown."""
    import ctypes
    import ctypes.wintypes as w

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardOwner.restype = w.HWND
    kernel32.OpenProcess.restype = w.HANDLE
    hwnd = user32.GetClipboardOwner()
    if not hwnd:
        return None
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = w.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def _dword_is_zero(data) -> bool:
    """True if `data` encodes the DWORD 0. Unreadable data counts as 0 (fail closed)."""
    if isinstance(data, int):
        return data == 0
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 4:
        return True
    return struct.unpack_from("<I", bytes(data[:4]))[0] == 0


def is_private_windows(formats: dict) -> bool:
    """Decide from the marker formats found on the clipboard.

    `formats` maps a marker format name to its data (bytes, or an int, or None if the
    data could not be read). Absent formats are simply not in the dict.
    """
    if WIN_EXCLUDE_FORMAT in formats:
        return True
    for name in (WIN_HISTORY_FORMAT, WIN_CLOUD_FORMAT):
        data = formats.get(name, _MISSING)
        if data is not _MISSING and _dword_is_zero(data):
            return True
    return False


def is_private_linux(targets, read_hint=None) -> bool:
    """Decide from the clipboard targets (MIME types / X11 atoms).

    `read_hint` is a callable returning the hint target's value (bytes/str, or None if it
    could not be read). A hint that cannot be read counts as secret (fail closed).
    """
    targets = [str(t).strip() for t in (targets or [])]
    if LINUX_PASSWORD_HINT_TARGET not in targets:
        return False
    if read_hint is None:
        return True
    try:
        value = read_hint()
    except Exception:
        return True
    if value is None:
        return True
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    return value.strip().strip("\x00").lower() == "secret"


def read_windows_private_formats() -> dict:
    """Read the marker formats from the Windows clipboard. The clipboard must already be
    open (win32clipboard.OpenClipboard) so the markers match the content read with them."""
    import win32clipboard

    found = {}
    for name in WIN_PRIVATE_FORMATS:
        fmt = win32clipboard.RegisterClipboardFormat(name)
        if not win32clipboard.IsClipboardFormatAvailable(fmt):
            continue
        if name == WIN_EXCLUDE_FORMAT:
            found[name] = b""  # presence is enough; don't read it
            continue
        try:
            found[name] = win32clipboard.GetClipboardData(fmt)
        except Exception:
            found[name] = None  # unreadable -> treated as DWORD 0 (fail closed)
    return found


def log_skip(markers=None):
    """One debug line naming the marker(s) found; never the content."""
    if markers:
        logging.debug("%s (%s)", SKIP_LOG_MESSAGE, ", ".join(sorted(markers)))
    else:
        logging.debug(SKIP_LOG_MESSAGE)
