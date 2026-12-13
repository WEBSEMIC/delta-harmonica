"""
全局热键层（纯逻辑，不依赖 Qt）

只使用 Windows 官方 RegisterHotKey / GetMessageW 消息循环，
不使用全局键盘钩子（SetWindowsHookEx WH_KEYBOARD_LL），不注入、不联网。

为什么能盖住游戏：RegisterHotKey 是系统级热键，由 OS 在内核之后的窗口管理器
层面分发，即使游戏处于独占全屏也通常能收到（少数独占全屏 + 反作弊场景可能吞掉）。
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable, Dict, List, Tuple

log = logging.getLogger(__name__)

# --- Win32 常量 ------------------------------------------------------------
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

# 动作名（与 UI / 配置字段一一对应）
ACTION_TOGGLE = "toggle"   # 播放 / 暂停
ACTION_STOP = "stop"       # 停止演奏并返回主界面
ACTION_BOSS = "boss"       # 隐藏 / 显示悬浮窗（老板键，可连带暂停）
ACTION_CONSOLE = "console" # 只切悬浮窗显隐，不动演奏
ACTION_PANIC = "panic"     # 紧急终止：清空所有按键状态
ACTION_LABELS = {
    ACTION_TOGGLE: "播放 / 暂停",
    ACTION_STOP: "停止演奏",
    ACTION_BOSS: "隐藏 / 显示悬浮窗（老板键）",
    ACTION_CONSOLE: "隐藏 / 显示控制台",
    ACTION_PANIC: "紧急终止（清空按键）",
}
ACTION_ORDER = (ACTION_TOGGLE, ACTION_STOP, ACTION_BOSS, ACTION_CONSOLE, ACTION_PANIC)

# 配置字段名映射
ACTION_FIELDS = {
    ACTION_TOGGLE: "hotkey_toggle",
    ACTION_STOP: "hotkey_stop",
    ACTION_BOSS: "hotkey_boss",
    ACTION_CONSOLE: "hotkey_console",
    ACTION_PANIC: "hotkey_panic",
}

# --- 虚拟键名表 ------------------------------------------------------------
VK_NAMES: Dict[str, int] = {
    "SPACE": 0x20, "空格": 0x20, "TAB": 0x09, "ESC": 0x1B, "ESCAPE": 0x1B,
    "ENTER": 0x0D, "RETURN": 0x0D, "BACKSPACE": 0x08, "INSERT": 0x2D, "INS": 0x2D,
    "DELETE": 0x2E, "DEL": 0x2E, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21,
    "PAGEDOWN": 0x22, "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
    "PAUSE": 0x13, "CAPSLOCK": 0x14, "PRINTSCREEN": 0x2C, "APPS": 0x5D,
    "MOUSE4": 0x05, "MOUSE5": 0x06, "鼠标4": 0x05, "鼠标5": 0x06,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    "NUMPAD0": 0x60, "NUMPAD1": 0x61, "NUMPAD2": 0x62, "NUMPAD3": 0x63,
    "NUMPAD4": 0x64, "NUMPAD5": 0x65, "NUMPAD6": 0x66, "NUMPAD7": 0x67,
    "NUMPAD8": 0x68, "NUMPAD9": 0x69, "NUMPADDECIMAL": 0x6E,
}
for _i in range(1, 25):
    VK_NAMES[f"F{_i}"] = 0x6F + _i

#: 反查表，用于录制后展示
_VK_TO_NAME: Dict[int, str] = {}
for _name, _code in VK_NAMES.items():
    _VK_TO_NAME.setdefault(_code, _name)

#: 系统保留/不可注册组合，录制时直接提示
_RESERVED = {
    ("WIN", "L"), ("WIN", "D"), ("WIN", "E"), ("WIN", "R"), ("WIN", "TAB"),
    ("WIN", "M"), ("WIN", "S"), ("WIN", "A"), ("ALT", "TAB"), ("ALT", "F4"),
    ("ALT", "ESC"), ("CTRL", "ESC"), ("CTRL", "SHIFT", "ESC"),
    ("CTRL", "ALT", "DEL"), ("CTRL", "ALT", "DELETE"),
}


class HotkeyError(Exception):
    """热键解析/注册错误"""


def _norm_token(tok: str) -> str:
    t = tok.strip().upper().replace(" ", "")
    alias = {
        "CTRL": "CTRL", "CONTROL": "CTRL", "CONTROLKEY": "CTRL", "控制": "CTRL",
        "ALT": "ALT", "SHIFT": "SHIFT", "WIN": "WIN", "WINDOWS": "WIN", "META": "WIN",
        "鼠标左键": "MOUSE1", "鼠标右键": "MOUSE2", "鼠标中键": "MOUSE3", "鼠标侧键": "MOUSE4",
    }
    return alias.get(t, t)


def parse_binding(text: str) -> Tuple[int, int]:
    """
    把 "Ctrl+Alt+P" 解析为 (修饰位掩码, 虚拟键码)。
    支持：Ctrl/Alt/Shift/Win、A-Z、0-9、F1-F24、方向键、空格、Mouse4/Mouse5 等。
    """
    if not text or not str(text).strip():
        raise HotkeyError("热键为空")
    parts = [p for p in str(text).replace("＋", "+").split("+") if p.strip()]
    if not parts:
        raise HotkeyError("热键为空")

    mods = 0
    vk = None
    for idx, raw in enumerate(parts):
        tok = _norm_token(raw)
        if tok in ("CTRL", "ALT", "SHIFT", "WIN"):
            if idx == len(parts) - 1:
                raise HotkeyError(f"「{raw}」是修饰键，不能单独作为热键主体")
            mods |= {"CTRL": MOD_CONTROL, "ALT": MOD_ALT, "SHIFT": MOD_SHIFT, "WIN": MOD_WIN}[tok]
            continue
        if vk is not None:
            raise HotkeyError(f"「{text}」包含多个主键，只允许一个")
        if len(tok) == 1 and (tok.isalpha() or tok.isdigit()):
            vk = ord(tok)
        elif tok in VK_NAMES:
            vk = VK_NAMES[tok]
        else:
            raise HotkeyError(f"无法识别的按键：{raw}")

    if vk is None:
        raise HotkeyError(f"「{text}」缺少主键")
    return mods, vk


def binding_to_text(mods: int, vk: int) -> str:
    """(修饰位, 虚拟键) -> "Ctrl+Alt+P" """
    parts: List[str] = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & MOD_SHIFT:
        parts.append("Shift")
    if mods & MOD_WIN:
        parts.append("Win")
    if vk in (0x05,):
        parts.append("Mouse4")
    elif vk in (0x06,):
        parts.append("Mouse5")
    elif 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        parts.append(chr(vk))
    else:
        parts.append(_VK_TO_NAME.get(vk, f"VK{vk:02X}"))
    return "+".join(parts)


def vk_display(vk: int) -> str:
    """虚拟键 -> 展示名"""
    if vk == 0x05:
        return "Mouse4"
    if vk == 0x06:
        return "Mouse5"
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    return _VK_TO_NAME.get(vk, f"VK{vk:02X}")


def validate_binding(text: str) -> Tuple[bool, str]:
    """
    单条热键的合法性 + 冲突检查（与系统保留键、单键裸奔）。
    返回 (是否可用, 提示信息)。False 时提示信息即原因。
    """
    try:
        mods, vk = parse_binding(text)
    except HotkeyError as exc:
        return False, str(exc)

    tokens = [p.strip().upper() for p in str(text).split("+") if p.strip()]
    key_tokens = tuple(t for t in tokens if t in ("WIN", "ALT", "CTRL", "SHIFT"))
    norm = [t.replace("CONTROL", "CTRL") for t in tokens]
    for reserved in _RESERVED:
        if tuple(norm) == reserved or set(norm) == set(reserved):
            return False, f"{text} 是系统保留组合，无法注册"

    if mods == 0:
        return True, f"{text} 没有修饰键：正常打字/移动时会误触，建议改用 Ctrl+Alt+字母 或鼠标侧键"
    if mods == MOD_SHIFT:
        return True, f"{text} 只含 Shift：与游戏冲刺/疾跑易冲突，建议再加 Ctrl 或 Alt"
    if mods & MOD_ALT and vk == 0x73:  # Alt+F4
        return False, "Alt+F4 是系统关闭窗口组合，无法注册"
    del key_tokens
    return True, ""


def probe_registration(text: str) -> Tuple[bool, str]:
    """
    试注册一次（立即注销），用于在录制热键时即时发现「被其他程序占用」。
    只占用几毫秒，不会影响其他软件。
    """
    try:
        mods, vk = parse_binding(text)
    except HotkeyError as exc:
        return False, str(exc)
    if sys.platform != "win32":  # pragma: no cover
        return False, "仅支持 Windows"
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    scratch_id = 0x0DA7B
    ok = user32.RegisterHotKey(None, scratch_id, mods | MOD_NOREPEAT, vk)
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_HOTKEY_ALREADY_REGISTERED:
            return False, f"{text} 已被其他程序占用（如 QQ / 微信 / 录屏软件 / 游戏启动器）"
        return False, f"{text} 无法注册（系统错误码 {err}）"
    user32.UnregisterHotKey(None, scratch_id)
    return True, ""


class HotkeyManager:
    """
    全局热键管理器。

    RegisterHotKey 的注册与消息循环必须运行在同一线程，因此内部维护一个
    专用线程；start() 会等待注册结果返回，便于 UI 同步展示失败原因。
    """

    def __init__(self, callback: Callable[[str], None]) -> None:
        self._callback = callback
        self._thread: threading.Thread | None = None
        self._tid: int | None = None
        self._bindings: Dict[str, str] = {}
        self._ready = threading.Event()
        self._stop_flag = threading.Event()
        self._errors: Dict[str, str] = {}
        self._registered: List[int] = []
        self._user32 = None
        self._kernel32 = None

    # ------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------
    def start(self, bindings: Dict[str, str]) -> Dict[str, str]:
        """
        注册热键。返回 {动作: 错误信息}；空字典表示全部成功。
        重复调用会先停止旧线程。
        """
        self.stop()
        if sys.platform != "win32":  # pragma: no cover
            return {a: "仅支持 Windows" for a in bindings}

        self._bindings = dict(bindings)
        self._errors = {}
        self._ready.clear()
        self._stop_flag.clear()
        self._registered = []
        self._thread = threading.Thread(target=self._run, name="HotkeyThread", daemon=True)
        self._thread.start()
        if not self._ready.wait(3.0):
            self.stop()
            return {"*": "热键线程启动超时"}
        return dict(self._errors)

    def stop(self) -> None:
        """注销全部热键并结束消息循环"""
        if self._thread is None:
            return
        self._stop_flag.set()
        try:
            if self._tid:
                self._post_quit(self._tid)
        except Exception:  # noqa: BLE001
            log.exception("结束热键线程失败")
        self._thread.join(timeout=2.0)
        if self._thread.is_alive():
            log.warning("热键线程未能及时退出")
        self._thread = None
        self._tid = None

    # ------------------------------------------------------------------
    @staticmethod
    def _post_quit(tid: int) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                              wintypes.WPARAM, wintypes.LPARAM]
        user32.PostThreadMessageW.restype = wintypes.BOOL
        user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32, self._kernel32 = user32, kernel32

        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                       wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL

        self._tid = kernel32.GetCurrentThreadId()
        id_to_action: Dict[int, str] = {}

        try:
            for idx, action in enumerate(ACTION_ORDER, start=1):
                text = self._bindings.get(action)
                if not text:
                    continue
                try:
                    mods, vk = parse_binding(text)
                except HotkeyError as exc:
                    self._errors[action] = str(exc)
                    continue
                ok = user32.RegisterHotKey(None, idx, mods | MOD_NOREPEAT, vk)
                if not ok:
                    err = ctypes.get_last_error()
                    reason = "已被其他程序占用" if err == ERROR_HOTKEY_ALREADY_REGISTERED else f"系统拒绝（错误码 {err}）"
                    self._errors[action] = f"{text} 注册失败：{reason}"
                    log.warning("热键注册失败 %s -> %s (%s)", action, text, err)
                else:
                    id_to_action[idx] = action
                    self._registered.append(idx)
                    log.info("热键注册成功：%s = %s", action, text)
        finally:
            self._ready.set()

        if not id_to_action:
            self._cleanup()
            return

        msg = wintypes.MSG()
        try:
            while not self._stop_flag.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret in (0, -1):
                    break
                if msg.message == WM_HOTKEY:
                    action = id_to_action.get(int(msg.wParam))
                    if action:
                        self._dispatch(action)
        finally:
            self._cleanup()

    def _dispatch(self, action: str) -> None:
        try:
            self._callback(action)
        except Exception:  # noqa: BLE001 - 回调异常绝不能中断消息循环
            log.exception("热键回调异常：%s", action)

    def _cleanup(self) -> None:
        for hid in self._registered:
            try:
                self._user32.UnregisterHotKey(None, hid)
            except Exception:  # noqa: BLE001
                pass
        self._registered.clear()
        log.info("热键已全部注销")


def startup_probe() -> str:
    """探测当前进程是否有权限注册热键（快速自检，返回可读结论）"""
    if sys.platform != "win32":  # pragma: no cover
        return "非 Windows 环境，热键不可用"
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hid = 0xDA7A
    ok = user32.RegisterHotKey(None, hid, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x7B)  # Ctrl+Alt+F12
    if ok:
        user32.UnregisterHotKey(None, hid)
        return "系统热键可用"
    return f"系统热键受限（错误码 {ctypes.get_last_error()}），请尝试以管理员身份运行"


if __name__ == "__main__":  # pragma: no cover
    print(startup_probe())
    for t in ("Ctrl+Alt+P", "Alt+F1", "Mouse4", "Ctrl+Mouse5", "Shift"):
        print(t, "->", validate_binding(t))
    time.sleep(0.01)
