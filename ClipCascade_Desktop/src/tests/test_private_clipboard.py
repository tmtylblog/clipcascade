"""Unit tests for the private-clipboard decision (fleet patch). Runs on any OS.

    cd ClipCascade_Desktop/src && python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipboard import private_clipboard as pc  # noqa: E402
from clipboard.private_clipboard import (  # noqa: E402
    LINUX_PASSWORD_HINT_TARGET,
    WIN_CLOUD_FORMAT,
    WIN_EXCLUDE_FORMAT,
    WIN_HISTORY_FORMAT,
    is_private_linux,
    is_private_windows,
)

DWORD_0 = (0).to_bytes(4, "little")
DWORD_1 = (1).to_bytes(4, "little")


class WindowsDecisionTest(unittest.TestCase):
    def test_no_markers_is_sent(self):
        self.assertFalse(is_private_windows({}))

    def test_exclude_format_present_is_private(self):
        self.assertTrue(is_private_windows({WIN_EXCLUDE_FORMAT: b""}))
        self.assertTrue(is_private_windows({WIN_EXCLUDE_FORMAT: DWORD_1}))
        self.assertTrue(is_private_windows({WIN_EXCLUDE_FORMAT: None}))

    def test_history_dword(self):
        self.assertTrue(is_private_windows({WIN_HISTORY_FORMAT: DWORD_0}))
        self.assertFalse(is_private_windows({WIN_HISTORY_FORMAT: DWORD_1}))

    def test_cloud_dword(self):
        self.assertTrue(is_private_windows({WIN_CLOUD_FORMAT: DWORD_0}))
        self.assertFalse(is_private_windows({WIN_CLOUD_FORMAT: DWORD_1}))

    def test_both_dwords_one_is_enough(self):
        self.assertFalse(is_private_windows({WIN_HISTORY_FORMAT: DWORD_1, WIN_CLOUD_FORMAT: DWORD_1}))
        self.assertTrue(is_private_windows({WIN_HISTORY_FORMAT: DWORD_1, WIN_CLOUD_FORMAT: DWORD_0}))
        self.assertTrue(is_private_windows({WIN_HISTORY_FORMAT: DWORD_0, WIN_CLOUD_FORMAT: DWORD_1}))

    def test_dword_with_trailing_bytes_and_int(self):
        self.assertTrue(is_private_windows({WIN_HISTORY_FORMAT: DWORD_0 + b"\xff\xff"}))
        self.assertFalse(is_private_windows({WIN_HISTORY_FORMAT: (256).to_bytes(4, "little")}))
        self.assertTrue(is_private_windows({WIN_CLOUD_FORMAT: 0}))
        self.assertFalse(is_private_windows({WIN_CLOUD_FORMAT: 1}))

    def test_unreadable_dword_fails_closed(self):
        self.assertTrue(is_private_windows({WIN_HISTORY_FORMAT: None}))
        self.assertTrue(is_private_windows({WIN_CLOUD_FORMAT: b"\x01"}))


class LinuxDecisionTest(unittest.TestCase):
    TEXT = ["TARGETS", "UTF8_STRING", "text/plain;charset=utf-8"]

    def test_no_hint_is_sent(self):
        self.assertFalse(is_private_linux(self.TEXT, lambda: b"secret"))
        self.assertFalse(is_private_linux([], None))

    def test_hint_secret_is_private(self):
        targets = self.TEXT + [LINUX_PASSWORD_HINT_TARGET]
        self.assertTrue(is_private_linux(targets, lambda: b"secret"))
        self.assertTrue(is_private_linux(targets, lambda: "secret\n"))

    def test_hint_other_value_is_sent(self):
        targets = self.TEXT + [LINUX_PASSWORD_HINT_TARGET]
        self.assertFalse(is_private_linux(targets, lambda: b"public"))

    def test_hint_unreadable_fails_closed(self):
        targets = self.TEXT + [LINUX_PASSWORD_HINT_TARGET]
        self.assertTrue(is_private_linux(targets, lambda: None))
        self.assertTrue(is_private_linux(targets, None))

        def boom():
            raise OSError("owner went away")

        self.assertTrue(is_private_linux(targets, boom))


class TrustedOwnerTest(unittest.TestCase):
    """Aqua Voice dictations sync even though Aqua marks them private (Freddie, 2026-12-06)."""

    LAD = r"C:\Users\fredd\AppData\Local"
    AQUA = r"C:\Users\fredd\AppData\Local\aqua-voice\app-0.22.38\resources\resources\win-x64\AquaWindowsBridge.exe"

    def test_aqua_bridge_in_profile_is_trusted(self):
        self.assertTrue(pc.is_trusted_windows_owner(self.AQUA, self.LAD))

    def test_case_insensitive(self):
        self.assertTrue(pc.is_trusted_windows_owner(self.AQUA.upper(), self.LAD.lower()))

    def test_same_name_elsewhere_is_not_trusted(self):
        self.assertFalse(pc.is_trusted_windows_owner(r"C:\Temp\aqua-voice\AquaWindowsBridge.exe", self.LAD))
        self.assertFalse(pc.is_trusted_windows_owner(
            r"C:\Users\fredd\AppData\Local\aqua-voice-evil\AquaWindowsBridge.exe", self.LAD))

    def test_other_programs_are_not_trusted(self):
        self.assertFalse(pc.is_trusted_windows_owner(r"C:\Users\fredd\AppData\Local\1Password\app\8\1Password.exe", self.LAD))
        self.assertFalse(pc.is_trusted_windows_owner(r"C:\Users\fredd\AppData\Local\aqua-voice\Update.exe", self.LAD))

    def test_unknown_owner_is_not_trusted(self):
        self.assertFalse(pc.is_trusted_windows_owner(None, self.LAD))
        self.assertFalse(pc.is_trusted_windows_owner(self.AQUA, None))


if __name__ == "__main__":
    unittest.main()
