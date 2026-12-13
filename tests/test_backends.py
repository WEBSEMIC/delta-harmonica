"""
输入后端设备枚举测试

背景（真实故障，勿删）：
第一版用 interception_is_keyboard() 挑设备号，而该 API 只判断「设备号是否在
1~10 区间」，不查硬件，所以永远返回 1；本机真实键盘在 2 号、鼠标在 12 号，
于是 interception_send 打到不存在的 1 号设备上，返回 0，用户看到
「键盘注入失败（interception_send 返回 0）」。
下面的用例锁死「必须按 hardware_id 判存在性」这一行为。
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import backends  # noqa: E402


class _FakeDll:
    """最小替身：只有 hardware_id 非 0 的设备算存在"""

    def __init__(self, keyboards=(), mice=()):
        self.valid = set(keyboards) | set(mice)

    def interception_get_hardware_id(self, ctx, device, buf, size):
        return 128 if device in self.valid else 0


class AttachedDevicesTest(unittest.TestCase):
    def test_picks_real_devices_not_index_one(self):
        devices = backends._attached_devices(_FakeDll([2, 5], [12]), 1)
        self.assertEqual(devices, ([2, 5], [12]))

    def test_empty_when_driver_has_no_attached_device(self):
        self.assertEqual(backends._attached_devices(_FakeDll(), 1), ([], []))

    def test_mouse_only(self):
        self.assertEqual(backends._attached_devices(_FakeDll([], [14]), 1), ([], [14]))

    def test_boundary_devices(self):
        # 1 与 20 是区间端点，必须按 hardware_id 判定而非区间
        self.assertEqual(backends._attached_devices(_FakeDll([1], [20]), 1), ([1], [20]))


class OpenWithoutKeyboardTest(unittest.TestCase):
    def test_raises_instead_of_falling_back_to_device_one(self):
        class _CtxDll(_FakeDll):
            def interception_create_context(self):
                return 1

            def interception_destroy_context(self, ctx):
                pass

        backend = backends.InterceptionBackend()
        with mock.patch.object(
            backends.InterceptionBackend, "_load_dll",
            classmethod(lambda cls: _CtxDll()),
        ):
            with self.assertRaises(backends.BackendError) as ctx:
                backend.open()
        self.assertIn("重启", str(ctx.exception))
        self.assertFalse(backend.ready)


class MouseWithoutDeviceTest(unittest.TestCase):
    def test_send_mouse_reports_missing_device(self):
        backend = backends.InterceptionBackend()
        backend._ctx = 1
        backend._dll = _FakeDll([2], [])
        with self.assertRaises(backends.BackendError) as ctx:
            backend._send_mouse("LMB", True)
        self.assertIn("鼠标", str(ctx.exception))


class _SendDll:
    """记录所有注入事件的替身驱动"""

    def __init__(self, ret=1, delay=0.0):
        self.ret = ret
        self.delay = delay
        self.mice = []      # [(state, flags)]
        self.keys = []      # [(code, state)]
        self._active = 0
        self.max_active = 0
        self._guard = threading.Lock()

    def interception_send(self, ctx, device, ptr, count):
        with self._guard:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            if device == 12:  # 鼠标设备
                stroke = ctypes.cast(ptr, ctypes.POINTER(backends._MouseStroke)).contents
                self.mice.append((stroke.state, stroke.flags))
            else:
                stroke = ctypes.cast(ptr, ctypes.POINTER(backends._KeyStroke)).contents
                self.keys.append((stroke.code, stroke.state))
            if self.delay:
                time.sleep(self.delay)
            return self.ret
        finally:
            with self._guard:
                self._active -= 1


def _mouse_backend(dll, mouse=12, keyboard=2):
    backend = backends.InterceptionBackend()
    backend._ctx = 1
    backend._dll = dll
    backend._mouse_device = mouse
    backend._kbd_device = keyboard
    backend.ready = True
    return backend


class MouseReleaseEncodingTest(unittest.TestCase):
    """
    背景（真实故障，勿删）：第一版抬键发的是 state=0 / flags=UP。
    驱动照样返回 1，但系统根本不抬键 —— 症状是「鼠标只能移动、点不动」，
    而且必现，因为每个音符结尾都会漏一次。下面的用例锁死正确编码。
    """

    def test_release_puts_down_and_up_bits_in_state(self):
        dll = _SendDll()
        backend = _mouse_backend(dll)
        backend.press_mod("LMB")
        backend.release_mod("LMB")
        down_state, down_flags = dll.mice[0]
        up_state, up_flags = dll.mice[1]
        self.assertEqual((down_state, down_flags), (backends.MOUSE_LEFT_DOWN, 0))
        self.assertEqual(up_flags, backends.MOUSE_LEFT_UP)
        self.assertEqual(
            up_state,
            backends.MOUSE_LEFT_DOWN | backends.MOUSE_LEFT_UP,
            "抬键时 state 必须同时带 DOWN|UP 两位，只给 UP 位系统不会抬起",
        )

    def test_await_mouse_up_resends_until_clear(self):
        dll = _SendDll()
        backend = _mouse_backend(dll)
        # 前几次查询仍显示按下，之后才抬起：模拟内核流水线延迟
        calls = {"n": 0}

        def fake_is_down(_mod):
            calls["n"] += 1
            return calls["n"] <= 3

        with mock.patch.object(
            backends.InterceptionBackend, "_mouse_is_down", side_effect=fake_is_down,
        ):
            ok = backend._await_mouse_up("LMB")
        self.assertTrue(ok)
        self.assertGreaterEqual(len(dll.mice), 2, "未确认抬起时必须补发 up")


class ReleaseAllTest(unittest.TestCase):
    def test_release_all_ignores_registry(self):
        """登记表为空也要把全部键与鼠标按钮抬一遍（防假账）"""
        dll = _SendDll()
        backend = _mouse_backend(dll)
        with mock.patch.object(
            backends.InterceptionBackend, "_mouse_is_down", return_value=False,
        ):
            backend.release_all()
        self.assertEqual(len(dll.keys), len(backends.SCANCODES))
        self.assertTrue(all(state == backends.KEY_UP for _, state in dll.keys))
        self.assertEqual(len(dll.mice), 3)
        self.assertEqual(backend.pressed_count, 0)

    def test_release_all_never_raises_on_driver_failure(self):
        dll = _SendDll(ret=0)  # 驱动拒绝一切事件
        backend = _mouse_backend(dll)
        with mock.patch.object(
            backends.InterceptionBackend, "_mouse_is_down", return_value=False,
        ):
            backend.release_all()  # 不应抛异常
        self.assertEqual(backend.pressed_count, 0)


class SerializedSendTest(unittest.TestCase):
    def test_concurrent_press_release_never_overlaps_in_driver(self):
        """
        演奏线程与主线程会同时调注入（停止/退出路径）。interception 的
        context 不是线程安全的，并发 send 会静默丢事件 → 卡键。
        """
        dll = _SendDll(delay=0.003)
        backend = _mouse_backend(dll)

        def worker():
            for _ in range(6):
                backend.press_mod("LMB")
                backend.release_mod("LMB")

        with mock.patch.object(
            backends.InterceptionBackend, "_mouse_is_down", return_value=False,
        ):
            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(dll.max_active, 1, "同一时刻只能有一个 send 在驱动里")


if __name__ == "__main__":
    unittest.main()
