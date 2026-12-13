"""
虚拟 HID 输入引擎（纯逻辑，不依赖 Qt）

设计要点
--------
1. 三种后端，统一接口 BaseBackend：
   - InterceptionBackend : 通过 interception 内核过滤驱动直接向系统注入
                           键盘扫描码与鼠标按键事件（推荐，内核级传递，
                           不经过 SendInput / keybd_event 等用户态 API）。
   - VGamepadBackend     : 通过 viGEmBus + vgamepad 创建虚拟 Xbox 手柄
                           （实验项：仅当游戏把口琴键位映射到手柄时可用）。
   - NullBackend         : 空跑，只写日志不做注入，用于无驱动环境试听节奏。

2. 全部按下状态集中登记，release_all() 可在任意异常/停止路径保证不残留按键。
3. 不注入进程、不读内存、不 Hook、不联网。
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from typing import Dict, Optional, Set, Tuple

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 通用
# ---------------------------------------------------------------------------


class BackendError(Exception):
    """输入后端初始化或注入失败"""


class BaseBackend:
    """虚拟输入后端接口"""

    name = "base"
    description = "抽象后端"
    ready = False

    #: 是否具备真实注入能力（False 时仅日志）
    injects = False

    def __init__(self) -> None:
        self._pressed_keys: Set[str] = set()
        self._pressed_mods: Set[str] = set()
        # 注入必须串行：演奏线程在按键，主线程可能在「停止/暂停/退出」路径上
        # 同时调 release_all()。interception 的 context 不是线程安全的，
        # 并发 send 会静默丢事件 —— 表现出来就是「键抬起事件丢了，鼠标永久卡住」。
        self._lock = threading.RLock()

    # -- 生命周期 ---------------------------------------------------------
    def open(self) -> None:
        """初始化设备，失败抛 BackendError"""

    def close(self) -> None:
        self.release_all()

    # -- 注入 -------------------------------------------------------------
    def press_key(self, key: str) -> None:
        raise NotImplementedError

    def release_key(self, key: str) -> None:
        raise NotImplementedError

    def press_mod(self, mod: str) -> None:
        raise NotImplementedError

    def release_mod(self, mod: str) -> None:
        raise NotImplementedError

    # -- 状态 -------------------------------------------------------------
    def release_all(self) -> None:
        """释放全部按下的键与修饰键（幂等、无条件、串行）"""
        with self._lock:
            try:
                self._release_everything()
            finally:
                # 无论释放过程是否报错，登记表都清空：宁可多按一次 up，
                # 也不能留下「以为已释放、其实还按着」的假账。
                self._pressed_keys.clear()
                self._pressed_mods.clear()

    def _release_everything(self) -> None:
        """按登记表逐个释放（子类可改为无条件全清）"""
        for key in list(self._pressed_keys):
            try:
                self.release_key(key)
            except Exception:  # noqa: BLE001 - 释放阶段绝不抛出
                log.exception("释放按键失败: %s", key)
        for mod in list(self._pressed_mods):
            try:
                self.release_mod(mod)
            except Exception:  # noqa: BLE001
                log.exception("释放修饰键失败: %s", mod)

    @property
    def pressed_count(self) -> int:
        return len(self._pressed_keys) + len(self._pressed_mods)


# ---------------------------------------------------------------------------
# 后端一：interception 内核级键盘/鼠标注入
# ---------------------------------------------------------------------------

# Windows 扫描码（Set 1 make code），对应 Z X C V B N M , 七个音阶键
SCANCODES: Dict[str, int] = {
    "Z": 0x2C,
    "X": 0x2D,
    "C": 0x2E,
    "V": 0x2F,
    "B": 0x30,
    "N": 0x31,
    "M": 0x32,
    ",": 0x33,
}

KEY_DOWN = 0x00
KEY_UP = 0x01

# 鼠标状态位（拦截驱动 interception.h）
MOUSE_LEFT_DOWN = 0x01
MOUSE_LEFT_UP = 0x02
MOUSE_RIGHT_DOWN = 0x04
MOUSE_RIGHT_UP = 0x08
MOUSE_MIDDLE_DOWN = 0x10
MOUSE_MIDDLE_UP = 0x20

MOUSE_BUTTON_BITS = {
    "LMB": (MOUSE_LEFT_DOWN, MOUSE_LEFT_UP),
    "RMB": (MOUSE_RIGHT_DOWN, MOUSE_RIGHT_UP),
    "MMB": (MOUSE_MIDDLE_DOWN, MOUSE_MIDDLE_UP),
}

#: 查询鼠标按钮物理状态的虚拟键（GetAsyncKeyState 用）
MOUSE_BUTTON_VK = {"LMB": 0x01, "RMB": 0x02, "MMB": 0x04}

#: 抬起确认预算（毫秒）。up 事件进内核流水线有 5~7ms 延迟，
#: 这段时间内它是「已发送但未生效」，不能算释放完成。
MOUSE_UP_BUDGET_MS = 12


class _KeyStroke(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("state", ctypes.c_ushort),
        ("information", ctypes.c_uint),
    ]


class _MouseStroke(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_ushort),
        ("flags", ctypes.c_ushort),
        ("rolling", ctypes.c_short),
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
        ("information", ctypes.c_uint),
    ]


def _dll_candidates() -> list[str]:
    """
    interception.dll 的搜索顺序。

    内置副本（assets/driver/）排在最前：这样程序自带 DLL，用户装完驱动后
    不需要再手动把 DLL 拷进 System32，也就不会因为「拷错位数（x86/x64）」
    或「UAC 虚拟化写进了 VirtualStore」而莫名其妙失败。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        from .paths import assets_dir

        bundled = os.path.join(assets_dir(), "driver", "interception.dll")
    except Exception:  # noqa: BLE001
        bundled = ""
    roots = [
        os.environ.get("INTERCEPTION_DLL", ""),
        bundled,
        os.path.join(here, "interception.dll"),
        os.path.join(os.path.dirname(here), "interception.dll"),
        os.path.join(os.getcwd(), "interception.dll"),
        os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "interception.dll"),
        os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "SysWOW64", "interception.dll"),
        "interception.dll",
    ]
    return [r for r in roots if r]


def _attached_devices(dll, ctx) -> Tuple[list[int], list[int]]:
    """
    枚举真正接入过滤链的键盘/鼠标设备号。

    为什么不用 interception_is_keyboard()/is_mouse()：
    这两个函数只看设备号是否落在 1~10 / 11~20 的区间，**不做任何硬件查询**，
    因此永远返回 1。用它来「挑设备」必然选中 1 号——而 1 号可能根本不存在，
    后果就是 interception_send 返回 0，表现为「键盘注入失败」。

    唯一可信的判据是 interception_get_hardware_id()：
    设备不存在时写入 0 字节（返回 0），存在时返回硬件 ID 字符串长度。
    """
    buf = ctypes.create_string_buffer(512)
    keyboards = [d for d in range(1, 11) if dll.interception_get_hardware_id(ctx, d, buf, 512)]
    mice = [d for d in range(11, 21) if dll.interception_get_hardware_id(ctx, d, buf, 512)]
    return keyboards, mice


class InterceptionBackend(BaseBackend):
    """基于 interception 过滤驱动的内核级注入（键盘 + 鼠标）"""

    name = "interception"
    description = "Interception 内核驱动（键盘 + 鼠标注入）"
    injects = True

    def __init__(self) -> None:
        super().__init__()
        self._ctx: Optional[int] = None
        self._dll = None
        self._kbd_device: Optional[int] = None
        self._mouse_device: Optional[int] = None

    # -- 探测 -------------------------------------------------------------
    @classmethod
    def probe(cls) -> Tuple[bool, str]:
        """不初始化设备，仅检查 DLL 与驱动上下文是否可用"""
        if sys.platform != "win32":
            return False, "仅支持 Windows"
        try:
            dll = cls._load_dll()
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        ctx = dll.interception_create_context()
        if not ctx:
            return False, "interception 驱动未安装或未启动（请以管理员身份运行 install-interception.exe /install）"
        try:
            keyboards, mice = _attached_devices(dll, ctx)
        finally:
            dll.interception_destroy_context(ctx)
        if not keyboards:
            return False, "驱动已加载，但没有键盘设备接入过滤链（刚装完驱动请重启电脑）"
        return True, f"驱动已就绪（键盘 {len(keyboards)} 个 / 鼠标 {len(mice)} 个）"

    @classmethod
    def _load_dll(cls):
        if sys.platform != "win32":  # pragma: no cover
            raise BackendError("仅支持 Windows")
        last_err = None
        for path in _dll_candidates():
            try:
                dll = ctypes.WinDLL(path)
            except OSError as exc:
                last_err = exc
                continue
            cls._bind(dll)
            return dll
        raise BackendError(
            "找不到 interception.dll，请先安装拦截驱动并把 interception.dll 放到程序目录或 System32。"
            f"（最后错误：{last_err}）"
        )

    @staticmethod
    def _bind(dll) -> None:
        dll.interception_create_context.restype = ctypes.c_void_p
        dll.interception_create_context.argtypes = []
        dll.interception_destroy_context.restype = None
        dll.interception_destroy_context.argtypes = [ctypes.c_void_p]
        dll.interception_send.restype = ctypes.c_int
        dll.interception_send.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
        dll.interception_get_hardware_id.restype = ctypes.c_uint
        dll.interception_get_hardware_id.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
        ]

    # -- 生命周期 ---------------------------------------------------------
    def open(self) -> None:
        self._dll = self._load_dll()
        self._ctx = self._dll.interception_create_context()
        if not self._ctx:
            raise BackendError("interception 驱动上下文创建失败：驱动未安装或需要管理员权限")

        # 设备号由驱动分配，不能假设从 1 开始：本机实测键盘在 2 号、鼠标在 12 号。
        keyboards, mice = _attached_devices(self._dll, self._ctx)
        if not keyboards:
            raise BackendError(
                "interception 驱动已加载，但没有任何键盘设备接入过滤链。\n"
                "刚装完驱动时如此，请先重启电脑；重启后仍如此请检查是否开启了安全启动/内存完整性。"
            )
        self._kbd_device = keyboards[0]
        self._mouse_device = mice[0] if mice else None
        self.ready = True
        log.info(
            "interception 已就绪：keyboard=%s（共 %d 个） mouse=%s（共 %d 个）",
            self._kbd_device, len(keyboards), self._mouse_device, len(mice),
        )

    def close(self) -> None:
        super().close()
        if self._ctx and self._dll:
            try:
                self._dll.interception_destroy_context(self._ctx)
            except Exception:  # noqa: BLE001
                log.exception("销毁 interception 上下文失败")
        self._ctx = None
        self.ready = False

    # -- 注入 -------------------------------------------------------------
    def _send_key(self, key: str, state: int) -> None:
        sc = SCANCODES.get(key)
        if sc is None:
            log.warning("未知音阶键：%r", key)
            return
        if not self._ctx:
            raise BackendError("interception 上下文未初始化")
        stroke = _KeyStroke(code=sc, state=state, information=0)
        with self._lock:
            ret = self._dll.interception_send(self._ctx, self._kbd_device, ctypes.byref(stroke), 1)
        if ret != 1:
            raise BackendError(f"键盘注入失败（interception_send 返回 {ret}）")

    def _send_mouse(self, mod: str, down: bool) -> None:
        bits = MOUSE_BUTTON_BITS.get(mod)
        if bits is None:
            log.warning("未知修饰键：%r", mod)
            return
        if not self._ctx:
            raise BackendError("interception 上下文未初始化")
        if self._mouse_device is None:
            raise BackendError("没有可用的鼠标设备：低八度/高八度/升半音依赖鼠标按键，请插入鼠标后重启程序")
        down_bit, up_bit = bits
        if down:
            state, flags = down_bit, 0
        else:
            # 释放必须把 DOWN|UP 两位一起放到 state 里。
            # 只给 UP 位（state=0, flags=UP）驱动照样返回 1，但系统不会抬起——
            # 表现就是左键永久按住：鼠标只能移动、点不动，桌面变拖拽。
            # 这是 Windows MOUSE_INPUT_DATA 的配对语义，实测三键均如此。
            state, flags = down_bit | up_bit, up_bit
        stroke = _MouseStroke(
            state=state,
            flags=flags,
            rolling=0,
            x=0,
            y=0,
            information=0,
        )
        with self._lock:
            ret = self._dll.interception_send(self._ctx, self._mouse_device, ctypes.byref(stroke), 1)
        if ret != 1:
            raise BackendError(f"鼠标注入失败（interception_send 返回 {ret}）")

    @staticmethod
    def _mouse_is_down(mod: str) -> bool:
        """按钮此刻是否仍处于按下（只看系统状态，不改任何东西）"""
        vk = MOUSE_BUTTON_VK.get(mod)
        if vk is None or sys.platform != "win32":
            return False
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)

    def _await_mouse_up(self, mod: str, budget_ms: int = MOUSE_UP_BUDGET_MS) -> bool:
        """
        确认 up 真的生效，没生效就补发。

        返回 True 表示已抬起。这是「鼠标卡住」的最后一道保险：
        interception_send 返回 1 只代表参数合法，事件还要走完内核流水线，
        若此刻程序停止/退出，事件可能根本没被系统应用。
        """
        if not self._mouse_is_down(mod):
            return True
        deadline = time.perf_counter() + budget_ms / 1000.0
        while self._mouse_is_down(mod) and time.perf_counter() < deadline:
            try:
                self._send_mouse(mod, False)  # 重复 up 幂等，不会出错
            except BackendError:
                return False
            time.sleep(0.002)
        ok = not self._mouse_is_down(mod)
        if not ok:
            log.debug("鼠标按键 %s 在 %dms 内未确认释放", mod, budget_ms)
        return ok

    def _release_everything(self) -> None:
        """
        无条件把全部键与鼠标按钮抬一遍，不看登记表。

        停止/退出路径专用：登记表只能记住「我们以为按下的」，
        一旦某次 send 被并发或流水线吞掉，登记表就成了假账，
        真卡住的键永远没人来释放。宁可多发 11 个无副作用的 up。
        """
        if not self._ctx:
            return
        for key in SCANCODES:
            try:
                self._send_key(key, KEY_UP)
            except BackendError:
                log.debug("全清时抬键失败: %s", key)
        for mod in MOUSE_BUTTON_BITS:
            try:
                self._send_mouse(mod, False)
            except BackendError:
                log.debug("全清时抬鼠标键失败: %s", mod)
        for mod in MOUSE_BUTTON_BITS:
            self._await_mouse_up(mod)

    def press_key(self, key: str) -> None:
        with self._lock:
            self._send_key(key, KEY_DOWN)
            self._pressed_keys.add(key)

    def release_key(self, key: str) -> None:
        with self._lock:
            self._send_key(key, KEY_UP)
            self._pressed_keys.discard(key)

    def press_mod(self, mod: str) -> None:
        with self._lock:
            self._send_mouse(mod, True)
            self._pressed_mods.add(mod)

    def release_mod(self, mod: str) -> None:
        with self._lock:
            self._send_mouse(mod, False)
            # 必须确认落地后再从登记表里划掉，否则「已登记释放」与
            # 「系统仍在按下」会分叉，之后没人再管这个键。
            self._await_mouse_up(mod)
            self._pressed_mods.discard(mod)


# ---------------------------------------------------------------------------
# 后端二：viGEmBus + vgamepad 虚拟手柄（实验）
# ---------------------------------------------------------------------------


class VGamepadBackend(BaseBackend):
    """
    虚拟 Xbox 360 手柄注入。

    注意：viGEmBus 是「虚拟手柄」驱动，vgamepad 无法生成键盘事件。若游戏里的
    口琴使用键盘键位（默认 Z~M 与逗号），手柄模式无法直接演奏；只有当玩家把
    口琴键位改绑到手柄按键，或用于映射测试时才使用本后端。默认映射：
        音阶键 Z X C V B N M , -> A B X Y LB RB BACK START
        修饰键 LMB/RMB/MMB      -> LT / RT / 右摇杆按下(RS)
    """

    name = "vgamepad"
    description = "viGEmBus 虚拟手柄（实验）"
    injects = True

    _BUTTON_MAP = {
        "Z": "XUSB_GAMEPAD_A",
        "X": "XUSB_GAMEPAD_B",
        "C": "XUSB_GAMEPAD_X",
        "V": "XUSB_GAMEPAD_Y",
        "B": "XUSB_GAMEPAD_LEFT_SHOULDER",
        "N": "XUSB_GAMEPAD_RIGHT_SHOULDER",
        "M": "XUSB_GAMEPAD_BACK",
        ",": "XUSB_GAMEPAD_START",
    }
    _MOD_MAP = {"LMB": "left_trigger", "RMB": "right_trigger", "MMB": "RS"}

    def __init__(self) -> None:
        super().__init__()
        self._pad = None
        self._vg = None
        self._button_enum = None

    @classmethod
    def probe(cls) -> Tuple[bool, str]:
        if sys.platform != "win32":
            return False, "仅支持 Windows"
        try:
            import vgamepad  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return False, f"未安装 vgamepad（pip install vgamepad）：{exc}"
        try:
            pad = vgamepad.VX360Gamepad()
            pad.reset()
            pad.update()
        except Exception as exc:  # noqa: BLE001
            return False, f"viGEmBus 驱动不可用：{exc}"
        return True, "虚拟手柄可用"

    def open(self) -> None:
        try:
            import vgamepad as vg
        except Exception as exc:  # noqa: BLE001
            raise BackendError(f"未安装 vgamepad：{exc}") from exc
        self._vg = vg
        try:
            self._pad = vg.VX360Gamepad()
            self._pad.reset()
            self._pad.update()
        except Exception as exc:  # noqa: BLE001
            raise BackendError(f"创建虚拟手柄失败（请确认已安装 ViGEmBus 驱动）：{exc}") from exc
        self.ready = True

    def close(self) -> None:
        super().close()
        if self._pad is not None:
            try:
                self._pad.reset()
                self._pad.update()
            except Exception:  # noqa: BLE001
                log.exception("重置虚拟手柄失败")
        self._pad = None
        self.ready = False

    def _set_button(self, key: str, down: bool) -> None:
        if self._pad is None:
            raise BackendError("虚拟手柄未初始化")
        name = self._BUTTON_MAP.get(key)
        if not name:
            log.warning("手柄模式不支持键位：%r", key)
            return
        btn = getattr(self._vg.XUSB_BUTTON, name, None)
        if btn is None:
            log.warning("当前 vgamepad 版本缺少按键常量 %s，已跳过", name)
            return
        if down:
            self._pad.press_button(button=btn)
        else:
            self._pad.release_button(button=btn)
        self._pad.update()

    def press_key(self, key: str) -> None:
        self._set_button(key, True)
        self._pressed_keys.add(key)

    def release_key(self, key: str) -> None:
        self._set_button(key, False)
        self._pressed_keys.discard(key)

    def _set_mod(self, mod: str, down: bool) -> None:
        if self._pad is None:
            raise BackendError("虚拟手柄未初始化")
        target = self._MOD_MAP.get(mod)
        if target == "left_trigger":
            self._pad.left_trigger(value=255 if down else 0)
        elif target == "right_trigger":
            self._pad.right_trigger(value=255 if down else 0)
        elif target == "RS":
            btn = getattr(self._vg.XUSB_BUTTON, "XUSB_GAMEPAD_RIGHT_THUMB", None)
            if btn is None:
                log.warning("当前 vgamepad 版本缺少 XUSB_GAMEPAD_RIGHT_THUMB，升半音修饰键不可用")
                return
            if down:
                self._pad.press_button(button=btn)
            else:
                self._pad.release_button(button=btn)
        self._pad.update()

    def press_mod(self, mod: str) -> None:
        self._set_mod(mod, True)
        self._pressed_mods.add(mod)

    def release_mod(self, mod: str) -> None:
        self._set_mod(mod, False)
        self._pressed_mods.discard(mod)


# ---------------------------------------------------------------------------
# 后端三：空跑（无注入，仅日志 / 节奏试听）
# ---------------------------------------------------------------------------


class NullBackend(BaseBackend):
    """不做任何注入，只记录动作，用于无驱动环境检查曲谱与节奏"""

    name = "null"
    description = "空跑（不注入，仅演示节奏）"
    injects = False

    @classmethod
    def probe(cls) -> Tuple[bool, str]:
        return True, "始终可用（不产生真实按键）"

    def open(self) -> None:
        self.ready = True
        log.info("空跑后端已启用：不会向系统发送任何按键")

    def press_key(self, key: str) -> None:
        self._pressed_keys.add(key)
        log.debug("DOWN %s", key)

    def release_key(self, key: str) -> None:
        self._pressed_keys.discard(key)
        log.debug("UP   %s", key)

    def press_mod(self, mod: str) -> None:
        self._pressed_mods.add(mod)
        log.debug("MOD DOWN %s", mod)

    def release_mod(self, mod: str) -> None:
        self._pressed_mods.discard(mod)
        log.debug("MOD UP   %s", mod)


# ---------------------------------------------------------------------------
# 工厂
# ---------------------------------------------------------------------------

BACKENDS = {
    "auto": None,
    "interception": InterceptionBackend,
    "vgamepad": VGamepadBackend,
    "null": NullBackend,
}

BACKEND_LABELS = {
    "auto": "自动（优先内核驱动）",
    "interception": "Interception 内核驱动（推荐）",
    "vgamepad": "ViGEmBus 虚拟手柄（实验）",
    "null": "空跑演示（不注入）",
}


def probe_all() -> Dict[str, Tuple[bool, str]]:
    """探测各后端可用性，用于界面状态提示"""
    result = {}
    for key in ("interception", "vgamepad", "null"):
        cls = BACKENDS[key]
        try:
            result[key] = cls.probe()
        except Exception as exc:  # noqa: BLE001
            result[key] = (False, f"探测异常：{exc}")
    return result


def create_backend(prefer: str = "auto") -> Tuple[BaseBackend, str]:
    """
    创建后端实例。返回 (backend, 实际说明)。
    优先顺序（auto）：interception -> vgamepad -> null。
    任何后端 open 失败都会降级并记录原因，绝不抛出到 UI 线程之外。
    """
    if prefer not in BACKENDS:
        prefer = "auto"

    if prefer == "auto":
        order = ["interception", "vgamepad", "null"]
    elif prefer == "null":
        order = ["null"]
    else:
        order = [prefer, "null"]

    reasons = []
    for name in order:
        cls = BACKENDS[name]
        backend = cls()
        try:
            backend.open()
            note = f"已启用：{backend.description}"
            if reasons:
                note += "（降级原因：" + "；".join(reasons) + "）"
            return backend, note
        except Exception as exc:  # noqa: BLE001
            msg = f"{name}: {exc}"
            log.warning("后端 %s 启用失败：%s", name, exc)
            reasons.append(msg)
            try:
                backend.close()
            except Exception:  # noqa: BLE001
                pass

    return NullBackend(), "所有输入后端均不可用，已退化为空跑模式：" + "；".join(reasons)
