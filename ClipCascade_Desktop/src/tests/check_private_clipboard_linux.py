"""End-to-end dry run of the fleet patch on Linux / X11 (no server connection).

A tiny X11 clipboard owner (python-xlib) offers text, optionally with the password-manager
hint target "x-kde-passwordManagerHint" = "secret", the way 1Password and KeePassXC do. The
real xclip polling monitor reads it; the "send to server" step is a recorder.
Needs: xclip on PATH, python-xlib importable, an X display ($DISPLAY). Overwrites the
X clipboard. Run by hand:

    cd ClipCascade_Desktop/src && python3 tests/check_private_clipboard_linux.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from Xlib import X, Xatom, display  # noqa: E402
from Xlib.protocol import event  # noqa: E402

from clipboard import clipboard_monitor_linux as monitor  # noqa: E402
from clipboard.private_clipboard import LINUX_PASSWORD_HINT_TARGET  # noqa: E402


class Owner:
    def __init__(self):
        self.d = display.Display()
        self.win = self.d.screen().root.create_window(0, 0, 1, 1, 0, X.CopyFromParent)
        self.atom = lambda name: self.d.intern_atom(name)
        self.clipboard = self.atom("CLIPBOARD")
        self.values = {}
        self.lock = threading.Lock()
        threading.Thread(target=self.loop, daemon=True).start()

    def offer(self, text, secret=None):
        with self.lock:
            self.values = {"UTF8_STRING": text.encode(), "text/plain;charset=utf-8": text.encode()}
            if secret is not None:
                self.values[LINUX_PASSWORD_HINT_TARGET] = secret.encode()
            self.win.set_selection_owner(self.clipboard, X.CurrentTime)
            self.d.flush()

    def loop(self):
        while True:
            e = self.d.next_event()
            if e.type != X.SelectionRequest:
                continue
            target = self.d.get_atom_name(e.target)
            prop = e.property if e.property != X.NONE else e.target
            with self.lock:
                if target == "TARGETS":
                    atoms = [self.atom("TARGETS")] + [self.atom(n) for n in self.values]
                    e.requestor.change_property(prop, Xatom.ATOM, 32, atoms)
                elif target in self.values:
                    e.requestor.change_property(prop, self.atom(target), 8, self.values[target])
                else:
                    prop = X.NONE
            reply = event.SelectionNotify(time=e.time, requestor=e.requestor, selection=e.selection,
                                          target=e.target, property=prop)
            e.requestor.send_event(reply)
            self.d.flush()


def main():
    owner = Owner()
    owner.offer("fleet test: start")
    sent = []
    monitor._callback_update = lambda kind, content: sent.append(content)
    monitor._run_poll.set()
    threading.Thread(target=monitor._monitor_x_wl_clipboard, args=(True, False, False), daemon=True).start()
    time.sleep(1.0)

    steps = [
        ("normal text", "fleet test: hello", None, True),
        ("password manager copy (hint=secret)", "fleet test: PRIVATE", "secret", False),
        ("hint present, value not secret", "fleet test: visible", "public", True),
        ("same normal text after a private copy", "fleet test: hello", None, True),
    ]
    results = []
    for name, text, secret, expect in steps:
        sent.clear()
        owner.offer(text, secret)
        time.sleep(1.5)
        got = text in sent
        ok = got == expect and not any("PRIVATE" in s for s in sent if not expect)
        results.append(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {'sent' if got else 'not sent'}")
    monitor._run_poll.clear()
    print(f"{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
