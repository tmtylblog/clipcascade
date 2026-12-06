"""Linux monitor wiring of the fleet patch, with xclip / wl-paste faked. Runs on any OS.

    cd ClipCascade_Desktop/src && python -m unittest discover -s tests -v
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipboard import clipboard_monitor_linux as monitor  # noqa: E402
from clipboard.private_clipboard import LINUX_PASSWORD_HINT_TARGET  # noqa: E402


class FakeClipboard:
    """Answers xclip / wl-paste calls from a settable (targets, values) state."""

    def __init__(self):
        self.lock = threading.Lock()
        self.set("")

    def set(self, text, secret=None):
        with self.lock:
            self.values = {"UTF8_STRING": text.encode(), "text/plain;charset=utf-8": text.encode()}
            if secret is not None:
                self.values[LINUX_PASSWORD_HINT_TARGET] = secret.encode()

    def execute(self, *args):
        with self.lock:
            targets = list(self.values)
            if args[0] == "xclip":
                target = args[args.index("-t") + 1]
                if target == "TARGETS":
                    return True, ("TARGETS\n" + "\n".join(targets)).encode()
            else:  # wl-paste
                if "-l" in args:
                    return True, "\n".join(targets).encode()
                target = args[args.index("-t") + 1]
            if target in self.values:
                return True, self.values[target]
            return False, f"target {target} not available"


class LinuxMonitorTest(unittest.TestCase):
    def run_poll(self, x_mode, steps):
        fake = FakeClipboard()
        sent = []
        with mock.patch.object(monitor, "execute_command", fake.execute), \
                mock.patch.object(monitor, "LINUX_CLIPBOARD_POLL_INTERVAL_SEC", 0.02):
            monitor._callback_update = lambda kind, content: sent.append(content)
            monitor._run_poll.set()
            thread = threading.Thread(
                target=monitor._monitor_x_wl_clipboard, args=(x_mode, False, False), daemon=True)
            thread.start()
            try:
                for text, secret in steps:
                    fake.set(text, secret)
                    time.sleep(0.2)
            finally:
                monitor._run_poll.clear()
                thread.join(2)
                monitor._callback_update = None
        return sent

    def check(self, x_mode):
        sent = self.run_poll(x_mode, [
            ("hello", None),            # normal copy: sent
            ("hunter2", "secret"),      # password manager copy: never sent
            ("visible", "public"),      # hint present but not "secret": sent
            ("hello", None),            # same text as before the private copy: sent again
        ])
        self.assertEqual(sent, ["hello", "visible", "hello"])

    def test_xclip_polling(self):
        self.check(x_mode=True)

    def test_wl_paste_polling(self):
        self.check(x_mode=False)

    def test_deliver_rechecks_after_read(self):
        fake = FakeClipboard()
        sent = []
        with mock.patch.object(monitor, "execute_command", fake.execute):
            monitor._callback_update = lambda kind, content: sent.append(content)
            try:
                fake.set("hunter2", "secret")  # clipboard replaced after the text was read
                monitor._deliver(True, "text", "old normal text")
                fake.set("normal", None)
                monitor._deliver(True, "text", "normal")
            finally:
                monitor._callback_update = None
        self.assertEqual(sent, ["normal"])

    def test_gtk_owner_change_path(self):
        """The GTK (X11 owner-change) path, with a fake Gtk.Clipboard and Gdk."""

        class Atom:
            def __init__(self, name):
                self._name = name

            def name(self):
                return self._name

        class Data:
            def __init__(self, value):
                self.value = value

            def get_data(self):
                return self.value

        class FakeGtkClipboard:
            def __init__(self, text, secret=None):
                self.text, self.secret = text, secret

            def wait_for_targets(self):
                names = ["TARGETS", "UTF8_STRING"] + ([LINUX_PASSWORD_HINT_TARGET] if self.secret else [])
                return True, [Atom(n) for n in names]

            def wait_for_contents(self, atom):
                return Data(self.secret.encode()) if atom.name() == LINUX_PASSWORD_HINT_TARGET else None

            def wait_for_uris(self):
                return None

            def wait_for_text(self):
                return self.text

        gdk = mock.MagicMock()
        gdk.Atom.intern = lambda name, only_if_exists: Atom(name)
        repo = mock.MagicMock(Gdk=gdk)
        sent = []
        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(repository=repo), "gi.repository": repo}):
            monitor._callback_update = lambda kind, content: sent.append(content)
            try:
                monitor._on_clipboard_changed(FakeGtkClipboard("hello"))
                monitor._on_clipboard_changed(FakeGtkClipboard("hunter2", "secret"))
                monitor._on_clipboard_changed(FakeGtkClipboard("visible", "public"))
            finally:
                monitor._callback_update = None
        self.assertEqual(sent, ["hello", "visible"])


class XclipOwnerTest(unittest.TestCase):
    """An empty clipboard must keep xclip mode; only an unreachable X display falls back to wl-clipboard."""

    def check(self, result):
        with mock.patch.object(monitor, "execute_command", return_value=result):
            return monitor.is_x_clipboard_owner()

    def test_clipboard_has_content(self):
        self.assertTrue(self.check((True, b"TARGETS\nUTF8_STRING")))

    def test_empty_clipboard_stays_on_xclip(self):
        self.assertTrue(self.check((False, "Error: target TARGETS not available\n")))

    def test_no_x_display_falls_back(self):
        self.assertFalse(self.check((False, "Error: Can't open display: :9\n")))


if __name__ == "__main__":
    unittest.main()
