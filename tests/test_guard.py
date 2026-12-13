"""
防篡改模块的单元测试

覆盖点：
  · 清单能生成、能回读、签名一致
  · 改动任一被纳入校验的文件 → 签名仍合法但哈希不符（verify_deep 报错）
  · 篡改清单本身（改哈希但不重签）→ 签名失败
  · 缺失清单 → 明确报「缺少清单」而不是崩溃
  · 源码运行时（未打包）不拦截，避免影响开发调试
  · 数据文件（assets/曲谱）不纳入校验，用户自定义曲谱不应触发报警

注意：测试不碰真实打包产物，全部在临时目录里自造小型「假产物」。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import guard  # noqa: E402


def _make_fake_dist(base: str) -> str:
    """造一个最小可校验目录：两个伪 dll + 一个伪 pyd + 一个数据文件。"""
    os.makedirs(os.path.join(base, "assets"), exist_ok=True)
    for name, text in (
        ("python313.dll", b"MZ-fake-python"),
        ("Qt6Core.dll", b"MZ-fake-qt"),
        ("_ctypes.pyd", b"MZ-fake-pyd"),
        ("base_library.zip", b"PK-fake-zip"),
    ):
        with open(os.path.join(base, name), "wb") as fp:
            fp.write(text)
    # 数据文件：不应进入清单
    with open(os.path.join(base, "assets", "score.json"), "wb") as fp:
        fp.write(b'{"notes":[]}')
    exe = os.path.join(os.path.dirname(base), "Fake.exe")
    with open(exe, "wb") as fp:
        fp.write(b"MZ-fake-exe")
    return exe


class GuardManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dh_guard_")
        self.base = os.path.join(self.tmp, "dist")
        os.makedirs(self.base, exist_ok=True)
        self.exe = _make_fake_dist(self.base)
        self._orig_base = guard.guard_base
        guard.guard_base = lambda: self.base  # 让清单落到假产物里

    def tearDown(self):
        guard.guard_base = self._orig_base
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_collect_targets_only_code_files(self):
        """只收 dll/pyd/zip；assets 下的数据文件不纳入"""
        targets = guard.collect_targets(self.base)
        self.assertIn("python313.dll", targets)
        self.assertIn("_ctypes.pyd", targets)
        self.assertIn("base_library.zip", targets)
        self.assertNotIn("assets/score.json", targets)
        self.assertNotIn(guard.MANIFEST_NAME, targets, "清单自身不能纳入校验")

    def test_write_and_read_manifest(self):
        path = guard.write_manifest(self.base, self.exe)
        self.assertTrue(os.path.isfile(path))
        payload, err = guard.read_manifest()
        self.assertEqual(err, "")
        self.assertEqual(payload["self"], guard.file_sha256(self.exe))
        self.assertEqual(len(payload["files"]), 4)

    def test_tamper_file_detected_by_deep_check(self):
        """改一个 dll 的字节 → 深度校验必须报出具体文件"""
        guard.write_manifest(self.base, self.exe)
        with open(os.path.join(self.base, "Qt6Core.dll"), "wb") as fp:
            fp.write(b"MZ-hacked")
        orig = guard.is_frozen
        guard.is_frozen = lambda: True  # 伪装成打包态，让深度校验真正执行
        try:
            verdict = guard.verify_deep()
        finally:
            guard.is_frozen = orig
        self.assertFalse(verdict.ok, "改动 dll 未被发现")
        self.assertEqual(verdict.detail, "Qt6Core.dll")

    def test_tamper_exe_detected(self):
        guard.write_manifest(self.base, self.exe)
        with open(self.exe, "wb") as fp:
            fp.write(b"MZ-patched-exe")
        payload, _ = guard.read_manifest()
        self.assertNotEqual(guard.file_sha256(self.exe), payload["self"])

    def test_tamper_manifest_signature_rejected(self):
        """改清单里的哈希但不重签 → 签名失败"""
        path = guard.write_manifest(self.base, self.exe)
        with open(path, "r", encoding="utf-8") as fp:
            doc = json.load(fp)
        first = next(iter(doc["payload"]["files"]))
        doc["payload"]["files"][first] = "0" * 64
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(doc, fp)
        payload, err = guard.read_manifest()
        self.assertIsNone(payload)
        self.assertIn("签名", err)

    def test_missing_manifest_reports_clearly(self):
        payload, err = guard.read_manifest()
        self.assertIsNone(payload)
        self.assertIn("缺少", err)

    def test_source_mode_not_blocked(self):
        """源码运行时不得拦截（否则开发调试全废）"""
        verdict = guard.verify()
        self.assertTrue(verdict.ok)


class GuardDebugTest(unittest.TestCase):
    def test_debugger_probe_returns_bool(self):
        """反调试探测只要求返回布尔值，不能在无权限环境下抛异常"""
        self.assertIsInstance(guard.debugger_attached(), bool)

    def test_key_is_split_in_source(self):
        """密钥应分段拼接，源码里不该出现可直接搜到的完整字面量"""
        import inspect

        src = inspect.getsource(guard)
        self.assertNotIn('b"dlt-harmonica-2026#guard-v1"', src)
        self.assertEqual(len(guard._KEY), sum(map(len, guard._KEY_PARTS)))
        self.assertIn(b"-", guard._KEY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
