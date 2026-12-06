"""Moonlight paste guard (Windows only, fleet patch).

Freddie dictates with Aqua Voice on CHAMELEON while controlling other PCs through Moonlight
(2026-12-06). Aqua puts the dictation on the local clipboard and immediately sends Ctrl+V;
Moonlight forwards that keystroke to the remote PC within milliseconds, before this client
has delivered the text, so the remote pastes its old clipboard.

The guard holds back only the V of Aqua's Ctrl+V while Moonlight is the foreground window
and the clipboard holds a fresh Aqua dictation, then replays a whole Ctrl+V once this client
has sent that dictation (plus a short margin for the remote to write it), or after a timeout.

Rules (from the design review):
  * The low-level hook never waits: it decides and returns at once. Replays happen on a
    separate thread.
  * Keys we replay carry REPLAY_MARKER in dwExtraInfo and always pass through, so the guard
    never catches its own replay. Aqua's keys are injected too, so "ignore injected keys"
    is not an option.
  * Only V is held back (down and up). Ctrl passes, so nothing is left stuck; the replay is
    a complete Ctrl down, V down, V up, Ctrl up.
Everything else passes through untouched.
"""
import ctypes
import ctypes.wintypes as w
import logging
import os
import threading
import time

from clipboard.private_clipboard import is_trusted_windows_owner, windows_clipboard_owner_path

MOONLIGHT_EXE = "moonlight.exe"
FRESH_SECONDS = 2.0  # a dictation older than this is treated as an ordinary clipboard
SEND_TIMEOUT = 2.0  # replay anyway if the send has not finished by then
REMOTE_MARGIN = 0.25  # time for the remote client to receive and write the text
REPLAY_MARKER = 0x43435047  # "CCPG"

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
VK_CONTROL, VK_LCONTROL, VK_RCONTROL, VK_V = 0x11, 0xA2, 0xA3, 0x56
INPUT_KEYBOARD, KEYEVENTF_KEYUP = 1, 0x0002


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("padding", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, w.WPARAM, w.LPARAM)


def should_hold(vk, is_down, ctrl_down, foreground_exe, aqua_owned, clip_age, already_sent):
    """Pure decision: hold back this V key? (unit tested)"""
    return (vk == VK_V and is_down and ctrl_down
            and (foreground_exe or "").lower() == MOONLIGHT_EXE
            and aqua_owned and clip_age is not None and clip_age <= FRESH_SECONDS
            and not already_sent)


class _State:
    lock = threading.Lock()
    clip_seq = None  # clipboard sequence of the latest Aqua dictation seen by the monitor
    clip_time = None
    sent_seq = None  # sequence whose send has completed
    holding = False  # a V keydown is held and a replay is pending
    swallow_up = False  # swallow the V keyup that belongs to a held keydown
    sent_event = threading.Event()


_hook = None
_proc_ref = None
_thread = None


def note_aqua_text(seq):
    """Monitor thread: an Aqua dictation with clipboard sequence `seq` is being sent."""
    with _State.lock:
        _State.clip_seq, _State.clip_time = seq, time.monotonic()
        _State.sent_event.clear()


def notify_sent():
    """Send path: the latest text send completed."""
    with _State.lock:
        if _State.clip_seq is not None:
            _State.sent_seq = _State.clip_seq
        _State.sent_event.set()


def _foreground_exe():
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel32.OpenProcess.restype = w.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = w.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(handle)


def _replay():
    """Separate thread: wait for the send (or time out), then replay a whole Ctrl+V."""
    _State.sent_event.wait(SEND_TIMEOUT)
    time.sleep(REMOTE_MARGIN)
    keys = [(VK_CONTROL, 0), (VK_V, 0), (VK_V, KEYEVENTF_KEYUP), (VK_CONTROL, KEYEVENTF_KEYUP)]
    arr = (INPUT * len(keys))()
    for i, (vk, flags) in enumerate(keys):
        arr[i].type = INPUT_KEYBOARD
        arr[i].u.ki = KEYBDINPUT(vk, 0, flags, 0, REPLAY_MARKER)
    ctypes.windll.user32.SendInput(len(keys), arr, ctypes.sizeof(INPUT))
    with _State.lock:
        _State.holding = False
    logging.info("Paste guard: replayed Ctrl+V into Moonlight (%s)",
                 "after send" if _State.sent_event.is_set() else "after timeout")


def _hook_proc(n_code, w_param, l_param):
    try:
        if n_code == 0:
            kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if kb.dwExtraInfo != REPLAY_MARKER and kb.vkCode == VK_V:
                is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                if not is_down and _State.swallow_up:
                    _State.swallow_up = False
                    return 1
                if is_down and _State.holding:
                    return 1  # key repeat of the held V
                if is_down:
                    user32 = ctypes.windll.user32
                    ctrl = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                    if ctrl and (_foreground_exe() or "").lower() == MOONLIGHT_EXE:
                        seq = user32.GetClipboardSequenceNumber()
                        with _State.lock:
                            age = (time.monotonic() - _State.clip_time) if _State.clip_seq == seq else None
                            sent = _State.sent_seq == seq
                        aqua = is_trusted_windows_owner(windows_clipboard_owner_path(),
                                                        os.environ.get("LOCALAPPDATA"))
                        if aqua and age is None:
                            age = 0.0  # the monitor has not seen it yet: it is brand new
                        if should_hold(VK_V, True, ctrl, MOONLIGHT_EXE, aqua, age, sent):
                            with _State.lock:
                                _State.holding = True
                                _State.swallow_up = True
                            threading.Thread(target=_replay, name="PasteGuardReplay", daemon=True).start()
                            return 1
    except Exception:
        logging.exception("Paste guard hook error")
    return ctypes.windll.user32.CallNextHookEx(None, n_code, w_param, l_param)


def _run():
    global _hook, _proc_ref
    user32 = ctypes.windll.user32
    user32.SetWindowsHookExW.restype = w.HHOOK
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD]
    user32.CallNextHookEx.argtypes = [w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    _proc_ref = HOOKPROC(_hook_proc)
    _hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, _proc_ref, None, 0)
    if not _hook:
        logging.error("Paste guard: could not install the keyboard hook")
        return
    logging.info("Paste guard active (Moonlight + Aqua Voice)")
    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def start():
    """Start once per process (idempotent)."""
    global _thread
    if _thread is None:
        _thread = threading.Thread(target=_run, name="PasteGuard", daemon=True)
        _thread.start()
