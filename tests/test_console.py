"""控制台显隐（老板键）/ 自动收起 / 主界面老板键：配置、控制台展示、控制器状态机。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import AppConfig, load_config  # noqa: E402
from core.hotkeys import (  # noqa: E402
    ACTION_BOSS, ACTION_FIELDS, ACTION_LABELS, ACTION_ORDER, parse_binding,
)
from ui.controller import AppController  # noqa: E402
from ui.floating_widget import FloatingWidget  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class FakeFloating:
    def __init__(self, visible=True):
        self.visible = visible
        self.shown = 0
        self.hidden = 0
        self.state = "idle"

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

    def set_state(self, state):
        self.state = state

    def set_progress(self, index, total):
        pass


class FakeMain:
    def __init__(self, visible=True, minimized=False):
        self.visible = visible
        self.minimized = minimized

    def isVisible(self):
        return self.visible

    def isMinimized(self):
        return self.minimized

    def hide(self):
        self.visible = False

    def showNormal(self):
        self.visible = True
        self.minimized = False

    def raise_(self):
        pass

    def activateWindow(self):
        pass


class FakeWorker:
    def __init__(self, paused=False):
        self.paused = paused
        self.stopped = False

    def isRunning(self):
        return not self.stopped

    def is_paused(self):
        return self.paused

    def set_paused(self, value):
        self.paused = bool(value)

    def request_stop(self):
        self.stopped = True

    def wait(self, timeout=0):
        return True

    def deleteLater(self):
        pass


class BossConfigTest(unittest.TestCase):
    def test_hotkey_registered_and_parseable(self):
        self.assertIn(ACTION_BOSS, ACTION_ORDER)
        self.assertEqual(ACTION_FIELDS[ACTION_BOSS], "hotkey_boss")
        parse_binding(AppConfig().hotkey_boss)

    def test_single_console_action_no_duplicate(self):
        """老板键与控制台合并成同一个动作，不再有两个切同一扇窗的热键"""
        self.assertEqual(len(ACTION_ORDER), 4)
        self.assertNotIn("console", ACTION_ORDER)
        self.assertFalse(hasattr(AppConfig(), "hotkey_console"))
        self.assertIn("控制台", ACTION_LABELS[ACTION_BOSS])

    def test_auto_hide_default_on(self):
        self.assertTrue(AppConfig().auto_hide_on_play)

    def test_auto_hide_delay_default_and_clamp(self):
        self.assertEqual(AppConfig().auto_hide_delay_ms, 900)
        self.assertEqual(AppConfig(auto_hide_delay_ms=50).clamp().auto_hide_delay_ms, 200)
        self.assertEqual(AppConfig(auto_hide_delay_ms=99999).clamp().auto_hide_delay_ms, 5000)
        self.assertEqual(AppConfig(auto_hide_delay_ms="bad").clamp().auto_hide_delay_ms, 900)

    def test_hint_does_not_repeat_hotkeys(self):
        cfg = AppConfig()
        w = FloatingWidget(cfg, [("C:/a.json", "a")])
        text = w.lbl_hint.text()
        self.assertIn("自动收起", text)
        self.assertNotIn(cfg.hotkey_toggle, text)
        self.assertNotIn(cfg.hotkey_boss, text)
        w.deleteLater()

    def test_hint_falls_back_when_disabled(self):
        cfg = AppConfig(auto_hide_on_play=False)
        w = FloatingWidget(cfg, [("C:/a.json", "a")])
        self.assertNotIn("自动收起", w.lbl_hint.text())
        self.assertIn("不设播放按钮", w.lbl_hint.text())
        w.deleteLater()

    def test_four_hotkey_rows_listed(self):
        w = FloatingWidget(AppConfig(), [("C:/a.json", "a")])
        actions = [a for _, a in w._key_labels]
        self.assertEqual(len(actions), 4)
        self.assertIn(ACTION_BOSS, actions)
        w.deleteLater()

    def test_topmost_poll_interval_relaxed(self):
        self.assertGreaterEqual(FloatingWidget.TOPMOST_REFRESH_MS, 5000)
        w = FloatingWidget(AppConfig(), [("C:/a.json", "a")])
        self.assertEqual(w._topmost_timer.interval(), FloatingWidget.TOPMOST_REFRESH_MS)
        w.deleteLater()


class LegacyConfigTest(unittest.TestCase):
    def test_legacy_hotkey_console_dropped_and_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"hotkey_console": "Ctrl+Alt+W", "hotkey_boss": "Ctrl+Alt+B",
                           "rate": 1.2, "auto_hide_delay_ms": 1500}, fh)
            cfg = load_config(path)
            self.assertFalse(hasattr(cfg, "hotkey_console"))
            self.assertEqual(cfg.hotkey_boss, "Ctrl+Alt+B")
            self.assertEqual(cfg.auto_hide_delay_ms, 1500)
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertNotIn("hotkey_console", saved)
            self.assertEqual(saved["hotkey_boss"], "Ctrl+Alt+B")
            self.assertEqual(saved["auto_hide_delay_ms"], 1500)

    def test_clean_config_not_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"rate": 1.1}, fh)
            before = os.path.getmtime(path)
            cfg = load_config(path)
            self.assertEqual(cfg.rate, 1.1)
            self.assertEqual(os.path.getmtime(path), before)


class ConsoleVisibilityTest(unittest.TestCase):
    def _ctrl(self, **cfg_kw):
        c = AppController(_APP)
        c.cfg = AppConfig(**cfg_kw)
        c._sync_auto_hide_delay()
        c.floating = FakeFloating()
        return c

    def test_auto_hide_requires_running_worker(self):
        c = self._ctrl()
        c._auto_hide_console()
        self.assertTrue(c.floating.visible)
        self.assertFalse(c._console_auto_hidden)

    def test_auto_hide_then_pop(self):
        c = self._ctrl()
        c.worker = FakeWorker()
        c._auto_hide_console()
        self.assertFalse(c.floating.visible)
        self.assertTrue(c._console_auto_hidden)
        c.worker = None
        c._pop_console()
        self.assertTrue(c.floating.visible)
        self.assertTrue(c._console_auto_hidden is False)

    def test_pop_skips_manual_hide(self):
        c = self._ctrl()
        c.floating.visible = False
        c._console_auto_hidden = True
        c._console_user_hidden = True
        c._pop_console()
        self.assertFalse(c.floating.visible)
        self.assertEqual(c.floating.shown, 0)

    def test_boss_toggle_hides_and_restores_console(self):
        c = self._ctrl(pause_on_hide=False)
        worker = FakeWorker()
        c.worker = worker
        c._toggle_console()
        self.assertFalse(c.floating.visible)
        self.assertTrue(c._console_user_hidden)
        self.assertFalse(c._boss_paused)
        self.assertFalse(worker.paused)          # 不勾暂停时不碰演奏
        c._toggle_console()
        self.assertTrue(c.floating.visible)
        self.assertFalse(c._console_user_hidden)
        self.assertFalse(worker.paused)

    def test_boss_toggle_pauses_and_resumes_when_enabled(self):
        c = self._ctrl(pause_on_hide=True)
        worker = FakeWorker()
        c.worker = worker
        c._toggle_console()
        self.assertFalse(c.floating.visible)
        self.assertTrue(worker.paused)
        self.assertTrue(c._boss_paused)
        c._toggle_console()
        self.assertTrue(c.floating.visible)
        self.assertFalse(worker.paused)
        self.assertFalse(c._boss_paused)

    def test_play_key_resumes_boss_paused_and_shows_console(self):
        """老板键暂停后按播放键：继续演奏并唤出控制台，而不是停曲归零"""
        c = self._ctrl(pause_on_hide=True)
        worker = FakeWorker()
        c.worker = worker
        c._toggle_console()
        self.assertTrue(worker.paused)
        self.assertFalse(c.floating.visible)
        c._toggle_play()
        self.assertIs(c.worker, worker)
        self.assertFalse(worker.paused)
        self.assertFalse(c._boss_paused)
        self.assertTrue(c.floating.visible)
        self.assertFalse(c._console_user_hidden)

    def test_play_key_pauses_and_resets_when_running(self):
        c = self._ctrl(pause_on_hide=True)
        worker = FakeWorker()
        c.worker = worker
        c._toggle_play()
        self.assertIsNone(c.worker)
        self.assertTrue(worker.stopped)
        self.assertEqual(c.floating.state, "paused")

    def test_auto_hide_delay_from_config(self):
        c = self._ctrl(auto_hide_delay_ms=1500)
        self.assertEqual(c._hide_console_timer.interval(), 1500)

    def test_boss_hotkey_routes_to_single_toggle(self):
        c = self._ctrl(pause_on_hide=False)
        c._handle_hotkey(ACTION_BOSS)
        self.assertFalse(c.floating.visible)
        self.assertTrue(c._console_user_hidden)

    def test_hide_timer_single_shot(self):
        c = self._ctrl()          # 持有引用，否则 QTimer 随控制器一起被回收
        self.assertTrue(c._hide_console_timer.isSingleShot())


class MainWindowBossTest(unittest.TestCase):
    def _ctrl(self):
        c = AppController(_APP)
        c.cfg = AppConfig()
        c.main = FakeMain()
        c.floating = None
        return c

    def test_boss_hotkey_hides_and_restores_main(self):
        c = self._ctrl()
        self.assertEqual(c._main_bindings(), {ACTION_BOSS: c.cfg.hotkey_boss})
        c._handle_hotkey(ACTION_BOSS)
        self.assertFalse(c.main.visible)
        c._handle_hotkey(ACTION_BOSS)
        self.assertTrue(c.main.visible)

    def test_minimized_main_is_restored(self):
        c = self._ctrl()
        c.main.visible = False
        c.main.minimized = True
        c._toggle_main_window()
        self.assertTrue(c.main.visible)
        self.assertFalse(c.main.minimized)


class HotkeyWarnOnlyTest(unittest.TestCase):
    """热键被占用只提醒，不再禁用【启动演奏器】"""

    def test_occupied_hotkeys_only_warn_and_keep_start_enabled(self):
        from unittest import mock
        from ui.main_window import MainWindow

        cfg = AppConfig()
        w = MainWindow(cfg)
        try:
            with mock.patch("ui.main_window.probe_registration",
                            return_value=(False, "Ctrl+Alt+P 已被其他程序占用")):
                ok, errors = w._validate_hotkeys()
            self.assertTrue(ok)
            self.assertEqual(errors, {})
            self.assertTrue(w.btn_start.isEnabled())
            text = w.lbl_hotkey_state.text()
            self.assertIn("仅提醒", text)
            self.assertIn("仍可启动", text)
        finally:
            w.deleteLater()

    def test_invalid_hotkey_still_reported(self):
        from ui.main_window import MainWindow

        w = MainWindow(AppConfig())
        try:
            w._loading = True
            w._hotkey_edits[ACTION_BOSS].set_binding("")
            w._loading = False
            ok, errors = w._validate_hotkeys()
            self.assertFalse(ok)
            self.assertIn(ACTION_BOSS, errors)
            self.assertFalse(w.btn_start.isEnabled())
        finally:
            w.deleteLater()


class MainWindowLayoutTest(unittest.TestCase):
    def test_version_and_update_beside_tutorial_in_footer(self):
        from ui.main_window import MainWindow

        w = MainWindow(AppConfig())
        try:
            w.show()
            _APP.processEvents()
            self.assertIs(w.lbl_version.parentWidget(), w.btn_tutorial.parentWidget())
            self.assertEqual(w.lbl_version.y(), w.btn_tutorial.y())
            self.assertEqual(w.btn_update.y(), w.btn_tutorial.y())
            self.assertLess(w.lbl_version.x(), w.btn_tutorial.x())
            self.assertLess(w.btn_update.x(), w.btn_tutorial.x())
            self.assertGreaterEqual(w.btn_update.x(), w.lbl_version.x() + w.lbl_version.width())
            self.assertLessEqual(w.btn_start.geometry().right(), w.width())
        finally:
            w.close()
            w.deleteLater()

    def test_about_removed_free_channel_sentence(self):
        from PySide6.QtWidgets import QLabel
        from ui.help_dialogs import AboutDialog

        dlg = AboutDialog()
        try:
            texts = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
            self.assertNotIn("永久免费", texts)
            self.assertNotIn("那不是我的渠道", texts)
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
