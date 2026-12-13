"""控制台显隐 / 自动收起：配置、悬浮窗展示、控制器状态机。"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import AppConfig  # noqa: E402
from core.hotkeys import (  # noqa: E402
    ACTION_CONSOLE, ACTION_FIELDS, ACTION_ORDER, parse_binding,
)
from ui.controller import AppController  # noqa: E402
from ui.floating_widget import FloatingWidget  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class FakeFloating:
    def __init__(self, visible=True):
        self.visible = visible
        self.shown = 0
        self.hidden = 0

    def isVisible(self):
        return self.visible

    def show(self):
        self.visible = True
        self.shown += 1

    def hide(self):
        self.visible = False
        self.hidden += 1

    def raise_(self):
        pass

    def _force_topmost(self):
        pass


class ConsoleConfigTest(unittest.TestCase):
    def test_hotkey_registered_and_parseable(self):
        self.assertIn(ACTION_CONSOLE, ACTION_ORDER)
        self.assertEqual(ACTION_FIELDS[ACTION_CONSOLE], "hotkey_console")
        parse_binding(AppConfig().hotkey_console)

    def test_auto_hide_default_on(self):
        self.assertTrue(AppConfig().auto_hide_on_play)

    def test_hint_mentions_auto_hide_and_key(self):
        cfg = AppConfig()
        w = FloatingWidget(cfg, [("C:/a.json", "a")])
        text = w.lbl_hint.text()
        self.assertIn("自动收起", text)
        self.assertIn(cfg.hotkey_console, text)
        w.deleteLater()

    def test_hint_falls_back_when_disabled(self):
        cfg = AppConfig(auto_hide_on_play=False)
        w = FloatingWidget(cfg, [("C:/a.json", "a")])
        self.assertNotIn("自动收起", w.lbl_hint.text())
        self.assertIn("不设播放按钮", w.lbl_hint.text())
        w.deleteLater()

    def test_five_hotkey_rows_listed(self):
        w = FloatingWidget(AppConfig(), [("C:/a.json", "a")])
        actions = [a for _, a in w._key_labels]
        self.assertEqual(len(actions), 5)
        self.assertIn(ACTION_CONSOLE, actions)
        w.deleteLater()


class ConsoleVisibilityTest(unittest.TestCase):
    def _ctrl(self):
        c = AppController(_APP)
        c.floating = FakeFloating()
        return c

    def test_auto_hide_requires_running_worker(self):
        c = self._ctrl()
        c._auto_hide_console()
        self.assertTrue(c.floating.visible)
        self.assertFalse(c._console_auto_hidden)

    def test_auto_hide_then_pop(self):
        c = self._ctrl()
        c.worker = type("W", (), {"isRunning": lambda self: True})()
        c._auto_hide_console()
        self.assertFalse(c.floating.visible)
        self.assertTrue(c._console_auto_hidden)
        c.worker = None
        c._pop_console()
        self.assertTrue(c.floating.visible)
        self.assertFalse(c._console_auto_hidden)

    def test_pop_skips_manual_hide(self):
        c = self._ctrl()
        c.floating.visible = False
        c._console_auto_hidden = True
        c._console_user_hidden = True
        c._pop_console()
        self.assertFalse(c.floating.visible)
        self.assertEqual(c.floating.shown, 0)

    def test_manual_toggle_does_not_touch_playback(self):
        c = self._ctrl()
        c._toggle_console()
        self.assertFalse(c.floating.visible)
        self.assertTrue(c._console_user_hidden)
        c._toggle_console()
        self.assertTrue(c.floating.visible)
        self.assertFalse(c._console_user_hidden)

    def test_hide_timer_single_shot(self):
        c = self._ctrl()          # 持有引用，否则 QTimer 随控制器一起被回收
        self.assertTrue(c._hide_console_timer.isSingleShot())


if __name__ == "__main__":
    unittest.main()
