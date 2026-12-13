"""
热键录制输入框

交互：
    点击 -> 进入录制态（边框变黄铜色，占位提示“请按下按键组合”）
    按下组合键 -> 立即写入并退出录制（走 QKeyEvent.nativeVirtualKey，拿到真实 VK）
    Esc -> 取消录制并还原原值
    Backspace / Delete -> 清空
    右键 -> 菜单里可直接选鼠标侧键 Mouse4 / Mouse5（RegisterHotKey 支持）
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QLineEdit, QMenu

from core.hotkeys import MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, binding_to_text


class HotkeyEdit(QLineEdit):
    """只读输入框，点击后录制物理按键"""

    recordingChanged = Signal(bool)
    bindingChanged = Signal(str)

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setPlaceholderText("点击后按下按键")
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        self._recording = False
        self._value_before = text

        # 控件尺寸：紧凑但不局促
        self.setMinimumHeight(24)
        self.setToolTip("点击后按下按键组合录制；Esc 取消，Backspace 清空；右键可选鼠标侧键")

    # ------------------------------------------------------------------
    @property
    def binding(self) -> str:
        return self.text().strip()

    def set_binding(self, text: str) -> None:
        self.setText((text or "").strip())
        self._set_recording(False)

    # ------------------------------------------------------------------
    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        self._value_before = self.text()
        self._set_recording(True)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._set_recording(False)
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        super().mousePressEvent(event)
        if not self._recording:
            self.setFocus(Qt.MouseFocusReason)
            self._set_recording(True)
        event.accept()

    def _set_recording(self, on: bool) -> None:
        if self._recording == on:
            return
        self._recording = on
        self.setProperty("recording", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.setPlaceholderText("请按下按键组合…" if on else "点击后按下按键")
        self.recordingChanged.emit(on)

    # ------------------------------------------------------------------
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self._recording:
            self.setFocus(Qt.MouseFocusReason)
            self._set_recording(True)
            return

        key = event.key()
        if key == Qt.Key_Escape:
            self.setText(self._value_before)
            self._set_recording(False)
            self.clearFocus()
            return
        if key in (Qt.Key_Backspace, Qt.Key_Delete):
            self.setText("")
            self.bindingChanged.emit("")
            return
        if key in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta,
                   Qt.Key_AltGr, Qt.Key_CapsLock, Qt.Key_Super_L, Qt.Key_Super_R):
            return  # 等真正的主键

        mods = 0
        qm = event.modifiers()
        if qm & Qt.ControlModifier:
            mods |= MOD_CONTROL
        if qm & Qt.AltModifier:
            mods |= MOD_ALT
        if qm & Qt.ShiftModifier:
            mods |= MOD_SHIFT
        if qm & Qt.MetaModifier:
            mods |= MOD_WIN

        vk = event.nativeVirtualKey()
        if not vk:  # 极端情况（部分输入法/远程桌面）
            if 0x41 <= key <= 0x5A or 0x30 <= key <= 0x39:
                vk = key
            else:
                return
        # 纯修饰键被按下时 nativeVirtualKey 会给出 Shift/Ctrl 等，过滤掉
        if vk in (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
            return

        text = binding_to_text(mods, vk)
        self.setText(text)
        self.bindingChanged.emit(text)
        self._set_recording(False)
        self.clearFocus()
        event.accept()

    # ------------------------------------------------------------------
    def _show_menu(self, pos) -> None:
        menu = QMenu(self)
        act4 = menu.addAction("使用鼠标侧键 4（Mouse4）")
        act5 = menu.addAction("使用鼠标侧键 5（Mouse5）")
        menu.addSeparator()
        act_clear = menu.addAction("清空")
        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen is act4:
            self._commit("Mouse4")
        elif chosen is act5:
            self._commit("Mouse5")
        elif chosen is act_clear:
            self._commit("")

    def _commit(self, text: str) -> None:
        self.setText(text)
        self.bindingChanged.emit(text)
        self._set_recording(False)
        self.clearFocus()
