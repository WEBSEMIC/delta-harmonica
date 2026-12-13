"""
演奏调度引擎（Qt 线程层）

职责：把 Score 变成「修饰键按下 -> 音阶键按下 -> 音阶键抬起 -> 修饰键抬起」的
真实时序，并保证：
    1. 所有 UI 更新只通过 Signal/Slot 抛回主线程，绝不在演奏线程碰 GUI；
    2. 任何异常/停止/暂停都在 finally 里释放所有虚拟按键，不留卡键；
    3. 每次按键之间插入 5~15ms 随机抖动（模拟人手，降低机械特征）；
    4. 支持运行中变速、暂停/继续、紧急终止。
"""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Optional

from PySide6.QtCore import QThread, Signal

from core import keymap
from core.backends import BaseBackend
from core.config import AppConfig
from core.score import Note, Score

log = logging.getLogger(__name__)

# 演奏状态（用字符串跨线程传递，避免枚举在信号里序列化的问题）
STATE_IDLE = "idle"
STATE_PLAYING = "playing"
STATE_PAUSED = "paused"
STATE_STOPPED = "stopped"
STATE_FINISHED = "finished"

# 时间精度：剩余时间大于该值时用 sleep，否则自旋，兼顾 CPU 与精度
_SPIN_THRESHOLD = 0.004


class _StopSignal(Exception):
    """内部用于打断等待的停止信号"""


class PlaybackWorker(QThread):
    """曲谱演奏线程（单实例，一个曲谱一次）"""

    sig_note = Signal(int, str)          # 音符序号, 展示文案
    sig_progress = Signal(float, int, int)  # 进度 0~1, 当前序号, 总数
    sig_state = Signal(str)              # playing / paused / stopped / finished
    sig_error = Signal(str)              # 注入失败等异常

    def __init__(self, score: Score, backend: BaseBackend, cfg: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._score = score
        self._backend = backend
        self._cfg = cfg
        self._rate = float(cfg.rate)
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._wall = 0.0
        self._current_index = -1

    # -- 外部控制 -------------------------------------------------------
    @property
    def score(self) -> Score:
        return self._score

    @property
    def current_index(self) -> int:
        return self._current_index

    def set_rate(self, rate: float) -> None:
        """运行中变速：对后续音符立即生效（当前音符不受影响）"""
        self._rate = min(2.0, max(0.5, float(rate)))

    def is_paused(self) -> bool:
        return self._paused.is_set()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._paused.set()
            self.sig_state.emit(STATE_PAUSED)
        else:
            self._paused.clear()
            self.sig_state.emit(STATE_PLAYING)

    def request_stop(self) -> None:
        """请求停止（由主线程调用），演奏线程会在下一个检查点退出"""
        self._stop.set()
        self._paused.clear()

    # -- 线程主体 -------------------------------------------------------
    def run(self) -> None:  # noqa: C901 - 演奏主循环，逻辑集中
        notes = self._score.notes
        total = len(notes)
        if not notes:
            self.sig_error.emit("曲谱为空")
            self.sig_state.emit(STATE_STOPPED)
            return

        rate = self._rate
        hold_ratio = self._cfg.hold_ratio
        hold_cap = self._cfg.hold_cap
        jmin = max(0, self._cfg.jitter_min_ms) / 1000.0
        jmax = max(jmin, self._cfg.jitter_max_ms) / 1000.0

        # 用「墙钟游标」调度：wall 表示当前音符起点的目标时刻
        self._wall = time.perf_counter()
        prev_t = notes[0].t
        self.sig_state.emit(STATE_PLAYING)

        try:
            for idx, ev in enumerate(notes):
                if self._stop.is_set():
                    break
                self._current_index = idx

                # 1) 走到本音符的起点
                if idx > 0:
                    rate = self._rate  # 每个音符都读取最新速率，实现实时变速
                    gap = max(0.0, ev.t - prev_t) / max(0.1, rate)
                    self._wall += gap
                    self._wall = self._wait_until(self._wall)
                prev_t = ev.t

                # 2) 演奏
                if ev.playable and ev.key:
                    self.sig_note.emit(idx, ev.label)
                    # 按住时长 = min(谱面时值*比例/速率, 长音上限, 到下一音符的空隙*0.85)
                    hold = min(max(ev.d * hold_ratio / max(0.1, rate), 0.04), max(0.04, hold_cap))
                    if idx + 1 < total:
                        next_gap = max(0.0, notes[idx + 1].t - ev.t) / max(0.1, rate)
                        if next_gap > 0:
                            hold = min(hold, max(0.035, next_gap * 0.85))
                    self._play_note(ev, hold=hold, jmin=jmin, jmax=jmax)
                else:
                    # 休止/超音域：只保留节奏
                    self.sig_note.emit(idx, ev.label)

                # 3) 上报进度
                self.sig_progress.emit(min(1.0, (idx + 1) / total), idx + 1, total)

            if self._stop.is_set():
                self.sig_state.emit(STATE_STOPPED)
            else:
                self.sig_progress.emit(1.0, total, total)
                self.sig_state.emit(STATE_FINISHED)
        except _StopSignal:
            self.sig_state.emit(STATE_STOPPED)
        except Exception as exc:  # noqa: BLE001 - 任何异常都必须让设备归零
            log.exception("演奏线程异常")
            self.sig_error.emit(f"演奏中断：{exc}")
            self.sig_state.emit(STATE_STOPPED)
        finally:
            # 最后一道保险：无论何种退出路径，清空全部按键状态
            try:
                self._backend.release_all()
            except Exception:  # noqa: BLE001
                log.exception("退出时释放按键失败")
            self._current_index = -1

    # -- 内部工具 -------------------------------------------------------
    def _play_note(self, ev: Note, hold: float, jmin: float, jmax: float) -> None:
        """
        严格时序：
            按下修饰键(带抖动) -> 按下音阶键(带抖动) -> 保持 -> 抬起音阶键
            -> 抬起修饰键(逆序)
        """
        backend = self._backend
        mods = ev.mods

        # 修饰键先按（顺序：八度键在前，升半音在后；释放时逆序）
        for mod in mods:
            backend.press_mod(mod)
            self._jitter(jmin, jmax)

        backend.press_key(ev.key)
        self._jitter(jmin, jmax)

        self._wall += max(0.02, hold)
        self._wall = self._wait_until(self._wall)

        backend.release_key(ev.key)
        self._jitter(jmin, jmax)
        for mod in reversed(mods):
            backend.release_mod(mod)
            self._jitter(jmin, jmax)

        # 若因抖动或卡顿落后于计划，直接把游标追到当前时刻，避免“越拖越慢”
        now = time.perf_counter()
        if now > self._wall:
            self._wall = now

    @staticmethod
    def _jitter(jmin: float, jmax: float) -> None:
        """5~15ms 随机延迟，模拟人手按键间隔"""
        if jmax <= 0:
            return
        time.sleep(random.uniform(jmin, jmax))

    def _wait_until(self, target: float) -> float:
        """
        等待到目标墙钟时刻，支持暂停（暂停期间不推进进度）与立即停止。
        暂停恢复时把暂停时长补偿到 target，保证剩余音符的间隔不被打乱。
        返回修正后的目标时刻，调用方应写回 self._wall。
        """
        while True:
            if self._stop.is_set():
                raise _StopSignal()

            if self._paused.is_set():
                pause_start = time.perf_counter()
                while self._paused.is_set() and not self._stop.is_set():
                    time.sleep(0.02)
                target += time.perf_counter() - pause_start
                if self._stop.is_set():
                    raise _StopSignal()
                continue

            remaining = target - time.perf_counter()
            if remaining <= 0:
                return target
            if remaining > _SPIN_THRESHOLD:
                time.sleep(remaining - _SPIN_THRESHOLD)
            else:
                # 最后几毫秒自旋，保证 5ms 级时序精度（Windows 系统 sleep 粒度约 15.6ms）
                while time.perf_counter() < target:
                    if self._stop.is_set():
                        raise _StopSignal()


class PreviewEngine:
    """轻量指法试听（主界面「试听」按钮用），不占用演奏线程"""

    def __init__(self, backend: BaseBackend) -> None:
        self._backend = backend

    def play_fingering(self, fing, hold_ms: int = 220) -> None:
        """按一次指法，便于战前确认键位是否正确"""
        self._backend.release_all()
        for mod in fing.mods:
            self._backend.press_mod(mod)
            time.sleep(0.012)
        self._backend.press_key(fing.key)
        time.sleep(hold_ms / 1000.0)
        self._backend.release_key(fing.key)
        for mod in reversed(fing.mods):
            self._backend.release_mod(mod)
            time.sleep(0.008)
        self._backend.release_all()

    @staticmethod
    def demo_fingering(pitch: Optional[int] = None):
        """默认试听 C4（Z 键）"""
        return keymap.resolve(pitch if pitch is not None else 60)
