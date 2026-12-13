"""
驱动安装向导（Interception 内核驱动）

把「翻文档 → 找 exe → 管理员 CMD → 敲 /install → 重启 → 猜错误码」
压缩成：打开对话框 → 看状态灯 → 点【一键安装】→ 重启 → 再打开确认。

对话框本身不改系统：所有写入动作都交给官方 install-interception.exe，
由 Windows 的 UAC 弹窗征求用户同意。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from core import driver
from .styles import get_theme
from .widgets import HLine, badge, hint_label

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 后台安装线程：UAC 弹窗最长可能等几十秒，绝不能卡住 UI
# ---------------------------------------------------------------------------


class InstallWorker(QThread):
    """在后台等待提权安装器退出"""

    done = Signal(object)  # driver.InstallResult

    def __init__(self, action: str = "install", parent=None) -> None:
        super().__init__(parent)
        self._action = action

    def run(self) -> None:
        try:
            if self._action == "install":
                result = driver.install()
            else:
                result = driver.uninstall()
        except Exception as exc:  # noqa: BLE001
            result = driver.InstallResult(False, message=f"执行异常：{exc}")
            log.exception("驱动%s失败", self._action)
        self.done.emit(result)


# ---------------------------------------------------------------------------
# 状态行：一个灯 + 名称 + 详情
# ---------------------------------------------------------------------------


class _StatusRow(QWidget):
    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(8)

        self.dot = QLabel("●")
        self.dot.setFixedWidth(12)
        lay.addWidget(self.dot, 0, Qt.AlignTop)

        self.name = QLabel(title)
        self.name.setFixedWidth(100)
        lay.addWidget(self.name, 0, Qt.AlignTop)

        self.detail = QLabel("—")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.detail, 1)

    def set_state(self, state: str, detail: str) -> None:
        """state: ok / warn / error / muted"""
        t = get_theme()
        color = {"ok": t.ok, "warn": t.warn, "error": t.danger}.get(state, t.muted)
        self.dot.setStyleSheet(f"color:{color};")
        self.detail.setText(detail)


class DriverDialog(QDialog):
    """驱动状态 + 一键安装 + 排查建议"""

    statusChanged = Signal(object)  # driver.DriverStatus，主界面据此刷新状态条

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("内核驱动向导 · Interception")
        self.setModal(True)
        self.resize(600, 596)
        self.setMinimumSize(560, 500)

        self._status = None
        self._worker: InstallWorker | None = None
        self._restart_offered = False

        self._build()
        self.refresh()

    # -- 构建 -----------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # 顶部大字结论
        self.lbl_head = QLabel("正在检测…")
        self.lbl_head.setObjectName("CardTitle")
        root.addWidget(self.lbl_head)

        self.lbl_action = QLabel("")
        self.lbl_action.setWordWrap(True)
        self.lbl_action.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.lbl_action)

        root.addWidget(HLine())

        # 五层检查
        self.row_dll = _StatusRow("用户态 DLL")
        self.row_svc = _StatusRow("驱动服务")
        self.row_dev = _StatusRow("驱动设备")
        self.row_ctx = _StatusRow("注入上下文")
        self.row_inst = _StatusRow("安装器")
        for row in (self.row_dll, self.row_svc, self.row_dev, self.row_ctx, self.row_inst):
            root.addWidget(row)

        root.addWidget(HLine())

        # 系统环境 chips
        self.env_box = QHBoxLayout()
        self.env_box.setSpacing(6)
        self.chips: dict[str, QLabel] = {}
        for key, label in (("admin", "管理员"), ("secureboot", "安全启动"),
                           ("hvci", "内存完整性"), ("testsign", "测试签名")):
            chip = badge(f"{label} …")
            self.chips[key] = chip
            self.env_box.addWidget(chip)
        self.env_box.addStretch(1)
        root.addLayout(self.env_box)

        # 按钮行
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_install = QPushButton("一键安装驱动")
        self.btn_install.setObjectName("Primary")
        self.btn_install.setMinimumHeight(34)
        self.btn_install.clicked.connect(lambda: self._run("install"))
        btns.addWidget(self.btn_install, 1)

        self.btn_uninstall = QPushButton("卸载驱动")
        self.btn_uninstall.setMinimumHeight(34)
        self.btn_uninstall.clicked.connect(lambda: self._run("uninstall"))
        btns.addWidget(self.btn_uninstall)

        self.btn_refresh = QPushButton("重新检测")
        self.btn_refresh.setMinimumHeight(34)
        self.btn_refresh.clicked.connect(self.refresh)
        btns.addWidget(self.btn_refresh)
        root.addLayout(btns)

        # 安装结果是异步的，这里给一行进度文字
        self.lbl_progress = QLabel("")
        self.lbl_progress.setObjectName("Hint")
        self.lbl_progress.setWordWrap(True)
        root.addWidget(self.lbl_progress)

        # 排查建议（可滚动）
        tip_title = QLabel("排查建议")
        tip_title.setObjectName("GroupTitle")
        root.addWidget(tip_title)

        self.tip_area = QScrollArea()
        self.tip_area.setWidgetResizable(True)
        self.tip_area.setFrameShape(QFrame.NoFrame)
        self.tip_area.setMinimumHeight(96)
        holder = QWidget()
        self.tip_layout = QVBoxLayout(holder)
        self.tip_layout.setContentsMargins(2, 0, 8, 0)
        self.tip_layout.setSpacing(6)
        self.tip_layout.addStretch(1)
        self.tip_area.setWidget(holder)
        root.addWidget(self.tip_area, 1)

        # 底部：重启 + 关闭
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.btn_restart = QPushButton("立即重启电脑")
        self.btn_restart.clicked.connect(self._on_restart)
        self.btn_restart.hide()
        foot.addWidget(self.btn_restart)

        self.btn_open = QPushButton("打开驱动目录")
        self.btn_open.setToolTip("手动安装时用：这里就是 install-interception.exe 所在位置")
        self.btn_open.clicked.connect(driver.open_driver_folder)
        foot.addWidget(self.btn_open)

        self.btn_copy = QPushButton("复制排查命令")
        self.btn_copy.setToolTip("把测试签名相关的 bcdedit 命令复制到剪贴板")
        self.btn_copy.clicked.connect(self._on_copy_commands)
        foot.addWidget(self.btn_copy)
        foot.addStretch(1)

        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

        self.lbl_footer = hint_label("")
        root.addWidget(self.lbl_footer)

    # -- 刷新状态 -------------------------------------------------------
    def refresh(self) -> None:
        try:
            st = driver.detect()
        except Exception as exc:  # noqa: BLE001
            log.exception("驱动探测失败")
            self.lbl_head.setText("检测失败")
            self.lbl_action.setText(str(exc))
            return

        self._status = st
        t = get_theme()

        self.lbl_head.setText(st.headline())
        color = {"ok": t.ok, "warn": t.warn, "error": t.danger}.get(st.level, t.muted)
        self.lbl_head.setStyleSheet(f"color:{color};")
        self.lbl_action.setText(st.next_action())

        # DLL
        if st.dll_ok:
            self.row_dll.set_state("ok", f"{st.dll_path}")
        else:
            self.row_dll.set_state("error", st.dll_message)

        # 服务
        if st.service_installed:
            self.row_svc.set_state("ok", "keyboard / mouse 均已登记")
        else:
            self.row_svc.set_state("error", "未登记：" + "、".join(st.service_missing))

        # 设备
        if st.device_openable:
            self.row_dev.set_state("ok", r"\\.\interception00 可打开（驱动已加载）")
        else:
            extra = f"（系统错误 {st.device_error}）" if st.device_error not in (0, -1, -2) else ""
            self.row_dev.set_state("error", f"打不开{extra}")

        # 上下文
        if st.context_ok:
            self.row_ctx.set_state("ok", st.context_message)
        else:
            self.row_ctx.set_state("error", st.context_message)

        # 安装器
        if st.installer_path and st.installer_verified is True:
            self.row_inst.set_state("ok", "内置副本，哈希校验通过")
        elif st.installer_path:
            self.row_inst.set_state("warn", f"存在但哈希不匹配：{st.installer_path}")
        else:
            self.row_inst.set_state("error", "未找到 install-interception.exe")

        # 环境 chips
        self._chip("admin", "管理员", st.is_admin, need=True)
        self._chip("secureboot", "安全启动", st.secure_boot, need=False)
        self._chip("hvci", "内存完整性", st.hvci, need=False)
        self._chip("testsign", "测试签名", st.test_signing, need=False)

        # 按钮可用性
        self.btn_install.setEnabled(bool(st.installer_path) and not st.ready)
        self.btn_install.setText("重新安装驱动" if st.service_installed and not st.ready else "一键安装驱动")
        self.btn_uninstall.setEnabled(bool(st.installer_path) and st.service_installed)
        self.btn_restart.setVisible(self._restart_offered and not st.ready)

        # 建议
        self._fill_tips(st.diagnostics())

        self.lbl_footer.setText(
            "驱动是机器级配置：同一台电脑装一次即可长期生效；换电脑或重装系统时需要在新系统上重装一次。"
            "本程序随包内附官方安装器（v1.0.1，已校验哈希），无需你自己去找。"
        )
        self.statusChanged.emit(st)

    def _chip(self, key: str, label: str, value, need: bool) -> None:
        chip = self.chips[key]
        t = get_theme()
        border = t.border
        if value is None:
            text, color = f"{label} 未知", t.muted
        elif value is True:
            if key in ("secureboot", "hvci"):
                text, color, border = f"{label} 开", t.danger, t.danger_bd
            else:
                text, color, border = f"{label} 开", t.ok, t.ok_bd
        else:
            if key in ("secureboot", "hvci"):
                text, color, border = f"{label} 关", t.ok, t.ok_bd
            else:
                text, color = f"{label} 关", t.muted
        if key == "admin":
            text = f"{label} 已提权" if value else f"{label} 普通"
            color, border = (t.ok, t.ok_bd) if value else (t.warn, t.warn_bd)
        chip.setText(text)
        chip.setStyleSheet(
            f"color:{color};border:1px solid {border};border-radius:9px;"
            f"padding:1px 8px;font-size:11px;background:{t.card};"
        )

    def _fill_tips(self, tips: list[str]) -> None:
        while self.tip_layout.count() > 1:
            item = self.tip_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        for idx, text in enumerate(tips, 1):
            lbl = QLabel(f"{idx}. {text}")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lbl.setObjectName("Hint")
            self.tip_layout.insertWidget(self.tip_layout.count() - 1, lbl)

    # -- 动作 -----------------------------------------------------------
    def _run(self, action: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.btn_install.setEnabled(False)
        self.btn_uninstall.setEnabled(False)
        self.btn_refresh.setEnabled(False)
        self.lbl_progress.setText(
            "正在提权执行安装器…如弹出 UAC 请选择「是」。" if action == "install"
            else "正在提权执行卸载…"
        )
        self._worker = InstallWorker(action, self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, result) -> None:
        self.btn_refresh.setEnabled(True)
        t = get_theme()
        if not result.launched:
            self.lbl_progress.setText(f"未执行：{result.message}")
            self.lbl_progress.setStyleSheet(f"color:{t.warn};")
            self.refresh()
            return

        if result.exit_code is None:
            self.lbl_progress.setText(f"{result.message}。请点【重新检测】确认结果。")
            self.lbl_progress.setStyleSheet(f"color:{t.warn};")
        elif result.ok:
            self._restart_offered = True
            self.lbl_progress.setText(
                f"{result.message}\n系统要求重启后驱动才会加载 —— 点下面【立即重启电脑】，或稍后自己重启。"
            )
            self.lbl_progress.setStyleSheet(f"color:{t.ok};")
        else:
            self.lbl_progress.setText(
                f"{result.message}\n若反复失败，请看下方排查建议（安全启动 / 内存完整性 / 测试签名）。"
            )
            self.lbl_progress.setStyleSheet(f"color:{t.danger};")
        self.refresh()

    def _on_restart(self) -> None:
        if driver.restart_computer():
            self.lbl_progress.setText("已请求 15 秒后重启，请先保存其它工作。")
        else:
            self.lbl_progress.setText("重启请求被系统拒绝，请自己手动重启电脑。")
            self.lbl_progress.setStyleSheet(f"color:{get_theme().warn};")

    def _on_copy_commands(self) -> None:
        text = (
            ":: 仅在上面所有方案都无效时使用（会关闭驱动强制签名）\n"
            ":: 管理员身份运行 CMD，逐行执行，最后重启\n"
            "bcdedit /set testsigning on\n"
            "shutdown /r /t 0\n"
            "\n"
            ":: 用完想恢复（再重启一次）\n"
            "bcdedit /set testsigning off\n"
        )
        QGuiApplication.clipboard().setText(text)
        self.lbl_progress.setText("命令已复制到剪贴板。")
        self.lbl_progress.setStyleSheet(f"color:{get_theme().muted};")

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(3000)
        super().closeEvent(event)
