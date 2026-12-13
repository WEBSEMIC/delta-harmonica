"""
应用编排层（AppController）

把三块拼起来：
    主界面(MainWindow)  <->  悬浮窗(FloatingWidget)  <->  演奏线程(PlaybackWorker)
                                    |
                            全局热键(HotkeyManager)

线程规则（重要）：
    - 热键回调发生在 HotkeyManager 自己的线程里，绝不能直接碰 GUI，
      统一通过 Qt 信号（自动排队到 GUI 线程）转发。
    - 演奏线程只发信号，不直接改控件。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Dict, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from core import config as config_mod
from core.backends import BaseBackend, NullBackend, create_backend, InterceptionBackend
from core.config import AppConfig, save_config
from core.hotkeys import (
    ACTION_BOSS, ACTION_CONSOLE, ACTION_FIELDS, ACTION_LABELS, ACTION_ORDER,
    ACTION_PANIC, ACTION_STOP, ACTION_TOGGLE, HotkeyManager,
)
from core.score import Score, ScoreError, load_score
from engine.player import (
    STATE_FINISHED, STATE_IDLE, STATE_STOPPED, PlaybackWorker, PreviewEngine,
)

from .floating_widget import FloatingWidget
from .main_window import MainWindow
from .styles import apply_theme

log = logging.getLogger(__name__)


class AppController(QObject):
    """负责窗口切换、后端生命周期、热键分发、播放控制"""

    # 热键线程 -> GUI 线程 的桥
    _hotkeySignal = Signal(str)

    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self.app = app
        self.cfg: AppConfig = config_mod.load_config()
        self.main: Optional[MainWindow] = None
        self.floating: Optional[FloatingWidget] = None
        self.backend: Optional[BaseBackend] = None
        self.worker: Optional[PlaybackWorker] = None
        self.hotkeys: Optional[HotkeyManager] = None
        self._scores: Dict[str, Score] = {}
        self._boss_hidden = False
        self._auto_paused = False
        self._reset_on_stop = False
        self._current_path = ""
        # 控制台自动收起：只有「播放后自己收的」才允许自动弹回；
        # 用户按热键手动收起的不弹，否则老板键会被自动弹出打脸。
        self._console_auto_hidden = False
        self._console_user_hidden = False
        self._hide_console_timer = QTimer(self)
        self._hide_console_timer.setSingleShot(True)
        self._hide_console_timer.setInterval(900)
        self._hide_console_timer.timeout.connect(self._auto_hide_console)

        # 跨线程热键 -> 排队到 GUI 线程处理
        self._hotkeySignal.connect(self._handle_hotkey, Qt.QueuedConnection)
        app.aboutToQuit.connect(self._on_quit)

    # ==================================================================
    # 启动主界面
    # ==================================================================
    def bootstrap(self) -> None:
        self._seed_library()
        self.main = MainWindow(self.cfg)
        self.main.startRequested.connect(self._on_start_requested)
        self.main.selfTestRequested.connect(self._on_self_test)
        self.main.driverWizardRequested.connect(self._open_driver_wizard)
        self.main.themeChanged.connect(self._on_theme_changed)
        self.main.show()

        probe = InterceptionBackend.probe()
        log.info("Interception 探测：%s (%s)", probe[0], probe[1])
        log.info("配置目录：%s", config_mod.app_dir())

        # 首次进入且驱动未就绪时，主动把向导推到用户面前：
        # 少一次「为什么点了播放没反应」的困惑。（可关闭，不强制）
        if not probe[0]:
            QTimer.singleShot(600, self._maybe_offer_driver_setup)

    def _maybe_offer_driver_setup(self) -> None:
        """首次遇到「驱动没装」时引导一次，之后不再打扰（可随时点右上角按钮）"""
        if getattr(self, "_driver_offered", False):
            return
        self._driver_offered = True
        if self.cfg.driver_prompt_shown:
            return
        self.cfg.driver_prompt_shown = True
        self._save_quietly()
        try:
            from PySide6.QtWidgets import QMessageBox

            ok = QMessageBox.question(
                self.main,
                "内核驱动尚未就绪",
                "演奏需要 Interception 内核驱动，本机检测到它还没装。\n\n"
                "程序已内置官方安装器，可以在这里一键安装（装完需重启电脑）。\n"
                "驱动是机器级配置：同一台电脑装一次就长期生效，换电脑才需要重装。\n\n"
                "现在打开驱动向导吗？（之后也可随时点右上角【驱动向导】）",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if ok == QMessageBox.Yes:
                self._open_driver_wizard()
        except Exception:  # noqa: BLE001
            log.exception("弹出驱动引导失败")

    def _open_driver_wizard(self) -> None:
        from .driver_dialog import DriverDialog

        try:
            dlg = DriverDialog(self.main)
            dlg.statusChanged.connect(self.main.apply_driver_status)
            dlg.exec()
        except Exception:  # noqa: BLE001
            log.exception("打开驱动向导失败")
            self._warn("驱动向导打开失败，详情见日志。")
            return
        # 关闭后重新探测一次：用户可能刚装完并重启过
        self.main.apply_driver_status(None)  # 重新探测并回填状态条
        self._save_quietly()

    def _seed_library(self) -> None:
        """按内置曲谱包版本补齐曲库（首次运行 / 升级包都会走到这里）"""
        try:
            from core.builtin import ensure_builtin

            before = len(self.cfg.library)
            added = ensure_builtin(self.cfg)
            if added or len(self.cfg.library) != before:
                log.info("内置曲谱已同步：新增 %d 首，当前 %d 首", added, len(self.cfg.library))
                self._save_quietly()
        except Exception:  # noqa: BLE001
            log.exception("同步内置曲谱失败（不影响手动导入）")

    # ==================================================================
    # 启动悬浮窗（进入演奏模式）
    # ==================================================================
    def _on_start_requested(self, cfg: AppConfig) -> None:
        if self.main is None:
            return
        self.cfg = cfg

        # 1) 创建后端（失败会降级为空跑，不会抛异常）
        self.backend, note = create_backend(cfg.backend)
        log.info("输入后端：%s", note)
        if isinstance(self.backend, NullBackend) and cfg.backend != "null":
            QMessageBox.warning(
                self.main, "输入驱动未就绪",
                f"{note}\n\n"
                "程序会以「空跑」模式运行：界面、曲谱、热键都正常，但不会向游戏发送真实按键。\n\n"
                "解决办法：安装 interception 驱动（见《使用说明.md》），或改用手柄后端。")

        # 2) 悬浮窗
        items = self.main.library_items()
        if not items:
            QMessageBox.warning(self.main, "曲谱库为空", "请先导入至少一首曲谱。")
            self._dispose_backend()
            return
        current = cfg.current_score if cfg.current_score in [p for p, _ in items] else items[0][0]
        self._current_path = current
        self._console_auto_hidden = False
        self._console_user_hidden = False
        self.floating = FloatingWidget(cfg, items)
        self.floating.set_rate(cfg.rate)
        self.floating.playPauseRequested.connect(self._toggle_play)
        self.floating.stopRequested.connect(self._on_stop_clicked)
        self.floating.scoreChanged.connect(self._on_score_switched)
        self.floating.rateChanged.connect(self._on_rate_changed)
        self.floating.positionChanged.connect(self._on_position_changed)

        # 3) 全局热键
        bindings = {a: getattr(cfg, ACTION_FIELDS[a]) for a in ACTION_ORDER}
        self.hotkeys = HotkeyManager(lambda action: self._hotkeySignal.emit(action))
        errors = self.hotkeys.start(bindings)

        if errors and len(errors) == len([b for b in bindings.values() if b]):
            # 绝大多数热键都失败，基本是权限/环境问题，直接退回主界面
            detail = "\n".join(f"· {ACTION_LABELS.get(a, a)}：{m}" for a, m in errors.items())
            QMessageBox.critical(self.main, "热键注册失败",
                                 f"无法注册全局热键：\n{detail}\n\n"
                                 "常见原因：被其他程序占用（如 QQ/微信/录屏软件），或权限不足。\n"
                                 "建议改用 Ctrl+Alt+字母 组合或鼠标侧键后重试。")
            self._abort_launch()
            return

        if errors:
            detail = "\n".join(f"· {ACTION_LABELS.get(a, a)}：{m}" for a, m in errors.items())
            QMessageBox.warning(self.main, "部分热键不可用",
                                f"以下热键注册失败，对应功能只能用鼠标点击悬浮窗：\n{detail}")

        # 4) 切换窗口
        self.main.hide()
        self.floating.show()
        # 只置顶不抢焦点：此刻若把悬浮窗设为前台，注入的音阶键会打进
        # 本窗口而不是游戏，演奏就"没有声音"了。悬浮窗已经在任务栏和
        # Alt+Tab 列表里，用户需要操作时点它或 Alt+Tab 切过去即可，
        # 切过去的那一刻光标会自动归位到窗口中央。
        self.floating.raise_()
        self.floating.set_state(STATE_IDLE)
        log.info("进入演奏模式：曲谱=%s 速率=%.2f", self._current_path, cfg.rate)

    def _abort_launch(self) -> None:
        if self.hotkeys:
            self.hotkeys.stop()
            self.hotkeys = None
        if self.floating:
            self.floating.hide()
            self.floating.deleteLater()
            self.floating = None
        self._dispose_backend()
        if self.main:
            self.main.show()
            self.main.raise_()

    def _dispose_backend(self) -> None:
        if self.backend is not None:
            try:
                self.backend.release_all()
                self.backend.close()
            except Exception:  # noqa: BLE001
                log.exception("释放输入后端失败")
            self.backend = None

    # ==================================================================
    # 播放控制
    # ==================================================================
    def _toggle_play(self) -> None:
        """播放 / 暂停。暂停 = 停止并归零：不记进度，下次从头播。"""
        if self.worker is not None and self.worker.isRunning():
            self._reset_on_stop = True
            self._stop_playback()
            if self.floating is not None:
                self.floating.set_state("paused")
                self.floating.set_progress(0, 0)
            self._pop_console()
            log.info("演奏已暂停并回到曲目开头")
            return
        self._reset_on_stop = False
        self._start_playback()

    def _start_playback(self) -> None:
        if self.floating is None:
            return
        if self.backend is None:
            self.backend, note = create_backend(self.cfg.backend)
            log.info("重新创建后端：%s", note)

        path = self.floating.current_path or self._current_path or self.cfg.current_score
        if not path:
            self._warn("没有选中曲谱")
            return
        try:
            score = load_score(path, auto_fold=self.cfg.auto_fold)
        except ScoreError as exc:
            self._warn(f"曲谱解析失败：{exc}")
            return
        if not score.playable_count:
            self._warn("该曲谱没有可演奏的音符（全部超出口琴音域）")
            return

        self._scores[path] = score
        self._current_path = path
        self.cfg.current_score = path
        self._save_quietly()

        worker = PlaybackWorker(score, self.backend, self.cfg)
        worker.set_rate(self.cfg.rate)
        worker.sig_note.connect(self._on_note)
        worker.sig_progress.connect(self._on_progress)
        worker.sig_state.connect(self._on_player_state)
        worker.sig_error.connect(self._on_player_error)
        worker.finished.connect(self._on_worker_finished)
        self.worker = worker
        worker.start()
        log.info("开始演奏：%s（%d 音符，%.1fs）", score.name, score.note_count, score.duration)
        if self.cfg.auto_hide_on_play and self.floating is not None \
                and self.floating.isVisible():
            self._hide_console_timer.start()

    # ------------------------------------------------------------------
    # 控制台显隐
    # ------------------------------------------------------------------
    def _auto_hide_console(self) -> None:
        """演奏开始后自动收起控制台：挡着游戏画面没意义"""
        if self.floating is None or not self.floating.isVisible():
            return
        if self.worker is None or not self.worker.isRunning():
            return
        self.floating.hide()
        self._console_auto_hidden = True
        self._console_user_hidden = False
        log.info("控制台已随演奏自动收起")

    def _pop_console(self) -> None:
        """把自动收起的控制台弹回来；用户手动收起的不动它"""
        self._hide_console_timer.stop()
        if self.floating is None:
            return
        if not self._console_auto_hidden or self._console_user_hidden:
            return
        self._console_auto_hidden = False
        self.floating.show()
        self.floating.raise_()
        log.info("控制台已自动弹出")

    def _toggle_console(self) -> None:
        """只切显隐，不影响演奏（与老板键的唯一区别）"""
        if self.floating is None:
            return
        self._hide_console_timer.stop()
        if self.floating.isVisible():
            self.floating.hide()
            self._console_user_hidden = True
            self._console_auto_hidden = False
            self._boss_hidden = True
            log.info("控制台已手动收起")
        else:
            self.floating.show()
            self.floating.raise_()
            self._console_user_hidden = False
            self._console_auto_hidden = False
            self._boss_hidden = False
            log.info("控制台已手动唤出")

    def _stop_playback(self, release: bool = True) -> None:
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.request_stop()
            if not worker.wait(2000):
                log.warning("演奏线程未在 2s 内退出")
            try:
                worker.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        if release and self.backend is not None:
            try:
                self.backend.release_all()
            except Exception:  # noqa: BLE001
                log.exception("停止时释放按键失败")

    def _on_stop_clicked(self) -> None:
        self._stop_playback()
        self._exit_to_main()

    def _exit_to_main(self) -> None:
        """销毁悬浮窗、注销热键、显示主界面"""
        self._hide_console_timer.stop()
        if self.hotkeys:
            self.hotkeys.stop()
            self.hotkeys = None
        self._dispose_backend()
        if self.floating is not None:
            self.floating.hide()
            self.floating.deleteLater()
            self.floating = None
        self._boss_hidden = False
        self._auto_paused = False
        self._console_auto_hidden = False
        self._console_user_hidden = False
        if self.main is not None:
            self.main.cfg.library = [p for p in self.main.cfg.library if os.path.isfile(p)]
            self.main.refresh_library()
            self.main.show()
            self.main.raise_()
            self.main.activateWindow()
        log.info("已退出演奏模式，返回主界面")

    # ==================================================================
    # 演奏线程回调（全部在 GUI 线程执行）
    # ==================================================================
    def _on_note(self, index: int, text: str) -> None:
        if self.floating:
            self.floating.set_note_label(text)

    def _on_progress(self, percent: float, index: int, total: int) -> None:
        if self.floating:
            self.floating.set_progress(index, total)

    def _on_player_state(self, state: str) -> None:
        if state in (STATE_STOPPED, STATE_FINISHED):
            if self.backend:
                try:
                    self.backend.release_all()
                except Exception:  # noqa: BLE001
                    log.exception("演奏结束时释放按键失败")
            log.info("演奏结束：%s", state)
            # 「暂停」在语义上就是「停下并归零」：线程收尾时发的 stopped
            # 不要覆盖掉悬浮窗上的「已回到开头」提示
            if state == STATE_STOPPED and self._reset_on_stop:
                state = "paused"
        if self.floating:
            self.floating.set_state(state)
        if state in (STATE_STOPPED, STATE_FINISHED, "paused", "error"):
            self._pop_console()

    def _on_player_error(self, message: str) -> None:
        log.error("演奏线程报错：%s", message)
        if self.floating:
            self.floating.set_note_label(message)
            self.floating.set_state("error")
        self._pop_console()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if isinstance(worker, PlaybackWorker):
            worker.deleteLater()
        if self.sender() is self.worker:
            self.worker = None

    # ==================================================================
    # 悬浮窗交互
    # ==================================================================
    def _on_score_switched(self, path: str) -> None:
        """换曲：立刻停掉当前演奏并归零，等用户按快捷键从新曲开头开始"""
        if not path:
            return
        if self.worker is not None and self.worker.isRunning():
            self._stop_playback()
        self._current_path = path
        self.cfg.current_score = path
        self._save_quietly()
        if self.floating:
            self.floating.set_note_label(f"已切换：{os.path.basename(path)}")
            self.floating.set_state("idle")
            self.floating.set_progress(0, 0)

    def _on_rate_changed(self, rate: float) -> None:
        self.cfg.rate = rate
        if self.worker is not None and self.worker.isRunning():
            self.worker.set_rate(rate)
        self._save_quietly()

    def _on_position_changed(self, x: int, y: int) -> None:
        self.cfg.fx, self.cfg.fy = x, y
        self._save_quietly()

    # ==================================================================
    # 主题切换（浅色 / 深色）
    # ==================================================================
    def _on_theme_changed(self, name: str) -> None:
        theme = apply_theme(self.app, name)
        self.cfg.theme = theme.key
        if self.main is not None:
            self.main.refresh_theme()
        if self.floating is not None:
            self.floating.apply_theme(theme.key)
        self._save_quietly()
        log.info("配色主题切换为：%s", theme.label)

    def _warn(self, message: str) -> None:
        if self.floating:
            self.floating.set_note_label(message)
            self.floating.set_state("error")

    # ==================================================================
    # 热键分发（GUI 线程）
    # ==================================================================
    def _handle_hotkey(self, action: str) -> None:
        log.info("收到热键：%s", action)
        if action == ACTION_TOGGLE:
            self._toggle_play()
        elif action == ACTION_STOP:
            self._stop_playback()
            self._exit_to_main()
        elif action == ACTION_BOSS:
            self._toggle_boss()
        elif action == ACTION_CONSOLE:
            self._toggle_console()
        elif action == ACTION_PANIC:
            self._panic()

    def _toggle_boss(self) -> None:
        if self.floating is None:
            return
        self._hide_console_timer.stop()
        if self.floating.isVisible():
            # 隐藏：按用户设置决定是否暂停
            if self.cfg.pause_on_hide and self.worker is not None and self.worker.isRunning() \
                    and not self.worker.is_paused():
                self.worker.set_paused(True)
                self._auto_paused = True
            self.floating.hide()
            self._boss_hidden = True
            self._console_user_hidden = True
            self._console_auto_hidden = False
            log.info("老板键：悬浮窗已隐藏%s", "（演奏已暂停）" if self._auto_paused else "")
        else:
            self.floating.show()
            self.floating._force_topmost()
            self._boss_hidden = False
            self._console_user_hidden = False
            self._console_auto_hidden = False
            if self._auto_paused and self.worker is not None and self.worker.isRunning():
                self.worker.set_paused(False)
            self._auto_paused = False
            log.info("老板键：悬浮窗已恢复")

    def _panic(self) -> None:
        """紧急终止：立刻停线程并清空所有按键状态"""
        self._stop_playback()
        if self.backend is not None:
            try:
                self.backend.release_all()
            except Exception:  # noqa: BLE001
                log.exception("紧急终止时释放按键失败")
        if self.floating:
            self.floating.set_state(STATE_STOPPED)
            self.floating.set_note_label("已紧急终止，所有按键已释放")
        log.warning("紧急终止已执行")

    # ==================================================================
    # 键位自检
    # ==================================================================
    def _on_self_test(self) -> None:
        if self.main is None:
            return
        backend, note = create_backend(self.cfg.backend)
        try:
            if isinstance(backend, NullBackend) and self.cfg.backend != "null":
                QMessageBox.warning(self.main, "键位自检",
                                    f"{note}\n\n未检测到可用驱动，自检只会在日志里模拟按键。")
                return
            PreviewEngine(backend).play_fingering(PreviewEngine.demo_fingering())
            QMessageBox.information(
                self.main, "键位自检",
                f"已通过「{backend.description}」发送一次 C4（Z 键，约 220ms）。\n\n"
                "如果游戏内口琴发声，说明驱动链路正常；若无反应，请检查驱动安装与游戏窗口焦点。")
            self.main.set_backend_status(f"内核驱动：{backend.description}", "ok")
        except Exception as exc:  # noqa: BLE001
            log.exception("键位自检失败")
            QMessageBox.critical(self.main, "键位自检失败", f"{exc}")
            self.main.set_backend_status("驱动自检失败", "bad")
        finally:
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass

    # ==================================================================
    # 收尾
    # ==================================================================
    def _save_quietly(self) -> None:
        try:
            save_config(self.cfg)
        except Exception:  # noqa: BLE001
            log.exception("保存配置失败")

    def _on_quit(self) -> None:
        log.info("程序退出，清理资源")
        if self.hotkeys:
            self.hotkeys.stop()
            self.hotkeys = None
        self._stop_playback(release=False)
        self._dispose_backend()
        time.sleep(0.05)
