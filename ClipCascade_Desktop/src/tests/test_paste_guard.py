"""Moonlight paste guard decision (fleet patch). Runs on any OS.

    cd ClipCascade_Desktop/src && python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipboard import paste_guard as pg  # noqa: E402


class ShouldHoldTest(unittest.TestCase):
    def hold(self, **kw):
        args = dict(vk=pg.VK_V, is_down=True, ctrl_down=True, foreground_exe="Moonlight.exe",
                    aqua_owned=True, clip_age=0.1, already_sent=False)
        args.update(kw)
        return pg.should_hold(**args)

    def test_fresh_aqua_paste_into_moonlight_is_held(self):
        self.assertTrue(self.hold())

    def test_other_window_passes(self):
        self.assertFalse(self.hold(foreground_exe="notepad.exe"))
        self.assertFalse(self.hold(foreground_exe=None))

    def test_not_aqua_passes(self):
        self.assertFalse(self.hold(aqua_owned=False))

    def test_stale_or_unknown_dictation_passes(self):
        self.assertFalse(self.hold(clip_age=pg.FRESH_SECONDS + 0.1))
        self.assertFalse(self.hold(clip_age=None))

    def test_already_delivered_passes(self):
        self.assertFalse(self.hold(already_sent=True))

    def test_only_ctrl_v_keydown(self):
        self.assertFalse(self.hold(ctrl_down=False))
        self.assertFalse(self.hold(is_down=False))
        self.assertFalse(self.hold(vk=0x43))  # C


if __name__ == "__main__":
    unittest.main()
