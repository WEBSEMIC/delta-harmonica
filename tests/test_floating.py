"""悬浮窗行为测试：任务栏资格、激活归位、曲目分页列表。

用离屏平台跑，不需要真实桌面；窗口 flags 与弹层高度都是可断言的量。
"""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import AppConfig  # noqa: E402
from ui import floating_widget as fw  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _make(scores=6):
    items = [(f"C:/scores/s{i}.json", f"测试曲目 {i:02d}") for i in range(scores)]
    return fw.FloatingWidget(AppConfig(), items)


class WindowFlagsTest(unittest.TestCase):
    def test_taskbar_eligible_flags(self):
        """必须是普通顶层窗口：Qt.Tool 会让它从任务栏和 Alt+Tab 消失"""
        w = _make()
        flags = w.windowFlags()
        # WindowType 是位域，& 的结果可能是别的组合值，必须先取掩码再比
        window_type = flags & Qt.WindowType_Mask
        self.assertEqual(window_type, Qt.Window,
                         "窗口类型必须是普通窗口：Qt.Tool 不占任务栏、不进 Alt+Tab")
        self.assertTrue(flags & Qt.WindowStaysOnTopHint, "必须保持置顶")
        self.assertTrue(flags & Qt.FramelessWindowHint)
        w.deleteLater()

    def test_show_without_activating(self):
        """显示时不能抢焦点，否则注入的按键会打进自己的窗口"""
        w = _make()
        self.assertTrue(w.testAttribute(Qt.WA_ShowWithoutActivating))
        w.deleteLater()


class CenterCursorTest(unittest.TestCase):
    def test_center_cursor_uses_window_center(self):
        w = _make()
        w.move(120, 240)
        w.show()
        _APP.processEvents()

        class FakeCursor:
            pos_value = QPoint(0, 0)
            calls: list = []

            @classmethod
            def pos(cls):
                return QPoint(cls.pos_value)

            @classmethod
            def setPos(cls, p):
                cls.calls.append(QPoint(p))
                cls.pos_value = QPoint(p)

        with mock.patch.object(fw, "QCursor", FakeCursor):
            w._center_cursor()

        self.assertTrue(FakeCursor.calls, "没有调用 setPos")
        self.assertEqual(FakeCursor.calls[-1], w.frameGeometry().center())
        w.deleteLater()

    def test_activation_skips_when_cursor_inside(self):
        """光标本来就在窗内时激活，不能把光标拽到中央（会把点击位置挪走）"""
        w = _make()
        w.move(60, 60)
        w.show()
        _APP.processEvents()

        class FakeCursor:
            pos_value = QPoint(0, 0)

            @classmethod
            def pos(cls):
                return QPoint(cls.pos_value)

            @classmethod
            def setPos(cls, p):  # pragma: no cover - 不应被调用
                raise AssertionError("光标在窗内时不该再挪动")

        FakeCursor.pos_value = w.frameGeometry().center() + QPoint(4, 3)
        with mock.patch.object(fw, "QCursor", FakeCursor):
            w._recenter_if_outside()
        w.deleteLater()

    def test_activation_recenters_when_cursor_outside(self):
        w = _make()
        w.move(60, 60)
        w.show()
        _APP.processEvents()

        class FakeCursor:
            pos_value = QPoint(0, 0)
            calls: list = []

            @classmethod
            def pos(cls):
                return QPoint(cls.pos_value)

            @classmethod
            def setPos(cls, p):
                cls.calls.append(QPoint(p))
                cls.pos_value = QPoint(p)

        FakeCursor.pos_value = QPoint(4000, 4000)
        with mock.patch.object(fw, "QCursor", FakeCursor):
            w._recenter_if_outside()
        self.assertTrue(FakeCursor.calls)
        self.assertEqual(FakeCursor.calls[-1], w.frameGeometry().center())
        w.deleteLater()

    def test_window_activate_event_schedules_recenter(self):
        w = _make()
        w.move(60, 60)
        w.show()
        _APP.processEvents()

        class FakeCursor:
            pos_value = QPoint(0, 0)
            calls: list = []

            @classmethod
            def pos(cls):
                return QPoint(cls.pos_value)

            @classmethod
            def setPos(cls, p):
                cls.calls.append(QPoint(p))
                cls.pos_value = QPoint(p)

        FakeCursor.pos_value = QPoint(4000, 4000)
        with mock.patch.object(fw, "QCursor", FakeCursor):
            w.event(QEvent(QEvent.WindowActivate))
            _APP.processEvents()  # 归位是通过 0ms 定时器异步执行的
            _APP.processEvents()
        self.assertTrue(FakeCursor.calls, "WindowActivate 未触发归位")
        w.deleteLater()


class ScorePagerTest(unittest.TestCase):
    """曲目选择从下拉框改成「每页 10 条」的分页列表"""

    def test_page_size_is_ten(self):
        self.assertEqual(fw.FloatingWidget.PAGE_SIZE, 10)

    def test_first_page_has_ten_rows(self):
        w = _make(25)
        w.show()
        _APP.processEvents()
        self.assertEqual(w.list.count(), 10)
        self.assertEqual(w.lbl_page.text(), "1 / 3")
        self.assertFalse(w.btn_prev.isEnabled(), "第一页不该能翻上一页")
        self.assertTrue(w.btn_next.isEnabled())
        w.deleteLater()

    def test_last_page_shows_remainder(self):
        w = _make(25)
        w.show()
        _APP.processEvents()
        w._turn_page(1)
        w._turn_page(1)
        _APP.processEvents()
        self.assertEqual(w.list.count(), 5)          # 25 - 20
        self.assertEqual(w.lbl_page.text(), "3 / 3")
        self.assertFalse(w.btn_next.isEnabled(), "最后一页不该能翻下一页")
        w.deleteLater()

    def test_page_turn_clamped(self):
        w = _make(12)
        w.show()
        _APP.processEvents()
        w._turn_page(-5)
        self.assertEqual(w.lbl_page.text(), "1 / 2")
        for _ in range(6):
            w._turn_page(1)
        self.assertEqual(w.lbl_page.text(), "2 / 2")
        w.deleteLater()

    def test_click_emits_score_changed_once(self):
        w = _make(25)
        w.show()
        _APP.processEvents()
        got = []
        w.scoreChanged.connect(got.append)
        w.list.itemClicked.emit(w.list.item(4))
        _APP.processEvents()
        self.assertEqual(got, [w.list.item(4).data(Qt.UserRole)])

    def test_current_score_kept_on_its_page(self):
        """恢复上次曲目时：要自动翻到它所在的那一页并选中"""
        items = [(f"C:/scores/s{i}.json", f"曲目 {i:02d}") for i in range(25)]
        w = fw.FloatingWidget(AppConfig(), items)
        w.set_scores(items, "C:/scores/s21.json")
        self.assertEqual(w.lbl_page.text(), "3 / 3")
        self.assertEqual(w.list.currentItem().data(Qt.UserRole), "C:/scores/s21.json")
        self.assertEqual(w.current_path, "C:/scores/s21.json")
        w.deleteLater()

    def test_no_play_button(self):
        """第二界面不能有播放按钮：演奏键必须从游戏里按"""
        w = _make(3)
        self.assertFalse(hasattr(w, "btn_play"), "第二界面不该再有播放按钮")
        w.deleteLater()

    def test_hotkey_hints_listed(self):
        """四个全局热键的当前键位都要显示出来"""
        cfg = AppConfig()
        w = fw.FloatingWidget(cfg, [("C:/a.json", "a")])
        shown = {action: label.text() for label, action in w._key_labels}
        for action in ("toggle", "stop", "boss", "panic"):
            self.assertIn(action, shown)
            self.assertTrue(shown[action].strip(), f"{action} 的键位没显示")
        w.deleteLater()


if __name__ == "__main__":
    unittest.main()
