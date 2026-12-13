"""
罗技 Lua 宏「转换预览」对话框

作用：把 .lua 宏解析成音符序列后，先以表格摊开给用户逐条核对（键名 / 修饰 / 时长 / 间隙，
外加脚本注释里的简谱作为对照），确认无误再入库。这是「下载即用」链条上唯一的人工关卡 ——
社区脚本质量参差，直接入库后弹错音很难查，先看一眼成本极低。

本对话框只读文件文本，不加载、不执行任何 Lua，也不依赖 G HUB / LGS 运行时。
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from core import keymap
from core.lua_converter import ConversionResult, LuaConvertError, convert_file

from .widgets import GroupTitle, HLine, hint_label

log = logging.getLogger(__name__)

#: 修饰键的展示文案
MOD_TEXT = {
    "none": "—",
    "left_hold": "左键 · 降八度",
    "right_hold": "右键 · 升八度",
    "mid_hold": "中键 · 升半音",
    "left_hold+mid_hold": "左键 + 中键",
    "right_hold+mid_hold": "右键 + 中键",
}

#: 表格最多渲染多少行（再多就只入库不展示，避免卡 UI）
MAX_ROWS = 800


class LuaPreviewDialog(QDialog):
    """转换预览：可调速率、可导出 JSON、可入库"""

    def __init__(self, path: str, parent: Optional[QWidget] = None, speed: float = 1.0) -> None:
        super().__init__(parent)
        self._path = path
        self._result: Optional[ConversionResult] = None

        self.setWindowTitle("罗技 Lua 转换预览")
        self.setMinimumSize(720, 560)
        self.resize(760, 620)

        self._build(speed)
        self._reconvert()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build(self, speed: float) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(GroupTitle("转换预览"))
        head.addStretch(1)
        self.lbl_badge = QLabel("解析中…")
        self.lbl_badge.setObjectName("Badge")
        head.addWidget(self.lbl_badge)
        outer.addLayout(head)

        self.lbl_file = QLabel(os.path.basename(self._path))
        self.lbl_file.setObjectName("Hint")
        self.lbl_file.setWordWrap(True)
        self.lbl_file.setToolTip(self._path)
        self.lbl_file.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self.lbl_file)

        self.lbl_summary = QLabel("—")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self.lbl_summary)

        outer.addWidget(HLine())

        # ---- 工具条：速率 / 重转 / 导出
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("转换速率"))
        self.spin_speed = QDoubleSpinBox()
        self.spin_speed.setRange(0.5, 2.0)
        self.spin_speed.setSingleStep(0.05)
        self.spin_speed.setDecimals(2)
        self.spin_speed.setSuffix(" ×")
        self.spin_speed.setValue(max(0.5, min(2.0, float(speed))))
        self.spin_speed.setMinimumHeight(26)
        self.spin_speed.setToolTip("对音符时长与间隙同步乘算，变速不变调（1.0 = 原速）")
        bar.addWidget(self.spin_speed)

        self.btn_reconvert = QPushButton("重新转换")
        self.btn_reconvert.clicked.connect(self._reconvert)
        bar.addWidget(self.btn_reconvert)

        bar.addStretch(1)

        self.btn_export = QPushButton("导出 JSON…")
        self.btn_export.setToolTip("把内部标准音符序列另存为 .json，便于分享或二次加工")
        self.btn_export.clicked.connect(self._on_export)
        bar.addWidget(self.btn_export)
        outer.addLayout(bar)

        # ---- 音符表
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["#", "简谱", "按下键", "修饰键", "时长", "间隙", "音名"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        for col in (4, 5, 6):
            hh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        hh.setHighlightSections(False)
        outer.addWidget(self.table, 1)

        # ---- 提示 / 错误日志
        outer.addWidget(GroupTitle("解析日志"))
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(112)
        self.log_box.setMinimumHeight(72)
        outer.addWidget(self.log_box)

        outer.addWidget(hint_label(
            "核对方法：脚本注释里的简谱（简谱列）应与游戏内谱面一致；"
            "「按下键 + 修饰键」即引擎真正按下的组合。只做文本解析，不加载 G HUB。"
        ))

        # ---- 底部按钮
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_ok = QPushButton("加入曲谱库")
        self.btn_ok.setObjectName("Primary")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        btns.addWidget(self.btn_ok)
        outer.addLayout(btns)

    # ------------------------------------------------------------------
    # 转换
    # ------------------------------------------------------------------
    @property
    def result(self) -> Optional[ConversionResult]:
        return self._result

    def _reconvert(self) -> None:
        speed = float(self.spin_speed.value())
        try:
            res = convert_file(self._path, speed=speed)
            self._result = res
        except LuaConvertError as exc:
            self._result = None
            self._fill_error(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 任何异常都不该让对话框炸掉
            log.exception("Lua 转换失败")
            self._result = None
            self._fill_error(f"转换异常：{exc}")
            return

        self.lbl_badge.setText(f"{res.note_count} 音符")
        bpm = f"{res.bpm:g} BPM · " if res.bpm else ""
        total = res.total_ms / 1000.0
        self.lbl_summary.setText(
            f"{res.name or '未命名'} · {bpm}{res.note_count} 音符 · 约 {total:.1f}s · "
            f"速率 {res.speed:g}× · 修饰键映射：{res.button_map_text()}"
        )
        self._fill_table(res)
        self._fill_log(res)

        ok = res.ok
        self.btn_ok.setEnabled(ok)
        self.btn_export.setEnabled(ok)
        self.lbl_badge.setProperty("tone", "ok" if ok else "warn")
        self.lbl_badge.style().unpolish(self.lbl_badge)
        self.lbl_badge.style().polish(self.lbl_badge)

    def _fill_table(self, res: ConversionResult) -> None:
        rows = min(len(res.records), MAX_ROWS)
        self.table.setRowCount(0)
        self.table.setRowCount(rows)
        for i in range(rows):
            rec = res.records[i]
            pitch = res.pitches[i] if i < len(res.pitches) else None
            cells = [
                str(i + 1),
                (res.hints[i] if i < len(res.hints) else "") or "—",
                rec["note_key"],
                MOD_TEXT.get(rec["modifier"], rec["modifier"]),
                f"{rec['duration_ms']} ms",
                f"{rec['gap_ms']} ms",
                keymap.midi_to_name(pitch) if pitch is not None else "?",
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if col in (0, 4, 5, 6):
                    item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(i, col, item)
        self.table.scrollToTop()

    def _fill_log(self, res: ConversionResult) -> None:
        lines = []
        if not res.ok and not res.errors:
            # errors 里通常已带同一句话，避免重复显示两遍
            lines.append("✗ 未识别到有效口琴按键，可能为非口琴宏或格式过复杂")
        lines.extend(f"! {w}" for w in res.warnings)
        lines.extend(f"✗ {e}" for e in res.errors[:40])
        if len(res.errors) > 40:
            lines.append(f"… 另有 {len(res.errors) - 40} 条错误未显示")
        if len(res.records) > MAX_ROWS:
            lines.append(f"… 表格仅显示前 {MAX_ROWS} 个音符，入库不受影响")
        self.log_box.setPlainText("\n".join(lines) if lines else "解析正常，无告警。")

    def _fill_error(self, message: str) -> None:
        self.lbl_badge.setText("转换失败")
        self.lbl_summary.setText(message)
        self.table.setRowCount(0)
        self.log_box.setPlainText(f"✗ {message}")
        self.btn_ok.setEnabled(False)
        self.btn_export.setEnabled(False)

    # ------------------------------------------------------------------
    # 导出
    # ------------------------------------------------------------------
    def _on_export(self) -> None:
        if not self._result or not self._result.ok:
            return
        base = os.path.splitext(self._path)[0]
        path, _ = QFileDialog.getSaveFileName(self, "导出音符序列", base + ".notes.json",
                                             "JSON 音符序列 (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self._result.to_json())
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        self.log_box.appendPlainText(f"已导出：{path}")


def preview_lua(parent: QWidget, path: str, speed: float = 1.0) -> bool:
    """弹出预览对话框；返回 True 表示用户点「加入曲谱库」（样式随全局 QSS，无需单独设置）"""
    dlg = LuaPreviewDialog(path, parent, speed=speed)
    return dlg.exec() == QDialog.Accepted
