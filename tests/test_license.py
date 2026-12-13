"""软件管理器客户端：机器码 / 报到结论 / 拦截判定"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import license as lic  # noqa: E402


class MachineCodeTest(unittest.TestCase):
    def test_format_and_stability(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "device.json")
            with mock.patch.object(lic, "_device_file", return_value=path):
                first = lic.machine_code()
                second = lic.machine_code()
                self.assertEqual(first, second)          # 落盘复用，不会每次变
                self.assertTrue(os.path.isfile(path))
        self.assertEqual(len(first), 32)
        self.assertTrue(all(c in "0123456789ABCDEF" for c in first), first)

    def test_fallback_when_no_hardware(self):
        """采不到硬件分量（PE / 精简系统）也要给出稳定码，而不是空串"""
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(lic, "_device_file",
                                   return_value=os.path.join(tmp, "device.json")), \
                 mock.patch.object(lic, "_fingerprint_parts", return_value=[]):
                code = lic.machine_code()
        self.assertEqual(len(code), 32)

    def test_meta_has_key_and_version(self):
        meta = lic.client_meta()
        self.assertIn(f"app={lic.APP_VERSION}", meta)
        self.assertIn(f"k={lic.APP_KEY}", meta)
        self.assertLessEqual(len(meta), 200)


class VerdictTest(unittest.TestCase):
    def test_free_is_allowed(self):
        self.assertFalse(lic.Verdict(ok=True, code="FREE").blocked)

    def test_blocking_codes(self):
        for code in ("BANNED", "APP_DISABLED", "VERSION_MISMATCH"):
            self.assertTrue(lic.Verdict(ok=False, code=code).blocked, code)

    def test_non_blocking_refusals(self):
        # 这类错误只记日志，不该把用户挡在门外
        for code in ("BAD_REQUEST", "APP_NOT_FOUND", ""):
            self.assertFalse(lic.Verdict(ok=False, code=code).blocked, code)


class CheckInTest(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tmp = tmp
            self._patch = mock.patch.object(
                lic, "_device_file", return_value=os.path.join(tmp, "device.json"))
            self._patch.start()
            self.addCleanup(self._patch.stop)

    def test_offline_returns_none(self):
        with mock.patch.object(lic, "_post", return_value=None):
            self.assertIsNone(lic.check_in("activate"))

    def test_free_payload_parsed(self):
        payload = {"ok": True, "code": "FREE", "msg": "免费软件，无需卡密"}
        with mock.patch.object(lic, "_post", return_value=payload) as spy:
            verdict = lic.check_in("activate")
        self.assertTrue(verdict.ok)
        self.assertEqual(verdict.code, "FREE")
        self.assertFalse(verdict.blocked)
        body = spy.call_args[0][1]
        self.assertEqual(body["app"], lic.APP_KEY)
        self.assertEqual(body["ver"], lic.APP_VERSION)
        self.assertEqual(len(body["machine"]), 32)

    def test_force_update_block_is_stored_once(self):
        payload = {"ok": False, "code": "VERSION_MISMATCH", "msg": "发现新版本 9.9.9",
                   "latest": "9.9.9", "download_url": "https://example.invalid/dl"}
        with mock.patch.object(lic, "_post", return_value=payload):
            lic.check_in("activate")
        block = lic.take_block()
        self.assertIsNotNone(block)
        self.assertEqual(block.latest, "9.9.9")
        self.assertIsNone(lic.take_block())      # 只交付一次，不反复弹窗

    def test_free_payload_with_newer_app_version_blocks(self):
        """免费软件放行时版本在 app.version 里——之前没解析，强制更新形同虚设"""
        payload = {"ok": True, "code": "FREE", "app": {"key": "SJZ", "name": "x", "version": "9.9.9"}}
        with mock.patch.object(lic, "_post", return_value=payload):
            verdict = lic.check_in("verify")
        self.assertTrue(verdict.blocked)
        self.assertEqual(verdict.code, "VERSION_MISMATCH")
        self.assertEqual(verdict.latest, "9.9.9")
        lic.take_block()

    def test_update_block_from_nested_update_field(self):
        payload = {"ok": True, "code": "FREE",
                   "update": {"latest": "9.9.9", "download_url": "https://example.invalid/dl"}}
        with mock.patch.object(lic, "_post", return_value=payload):
            verdict = lic.check_in("verify")
        self.assertTrue(verdict.blocked)
        self.assertEqual(verdict.download_url, "https://example.invalid/dl")
        lic.take_block()

    def test_same_version_is_allowed(self):
        payload = {"ok": True, "code": "FREE", "app": {"version": lic.APP_VERSION}}
        with mock.patch.object(lic, "_post", return_value=payload):
            verdict = lic.check_in("verify")
        self.assertFalse(verdict.blocked)
        lic.take_block()

    def test_ban_blocks(self):
        with mock.patch.object(lic, "_post",
                              return_value={"ok": False, "code": "BANNED", "msg": "该设备已被封禁"}):
            verdict = lic.check_in("verify")
        self.assertTrue(verdict.blocked)
        lic.take_block()


if __name__ == "__main__":
    unittest.main()
