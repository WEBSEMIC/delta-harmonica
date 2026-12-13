"""驱动管家模块的单元测试（只读探测，不实际安装）"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

from core import driver
from core.driver import DriverStatus


class TestDriverBundle(unittest.TestCase):
    """随包分发的安装器与 DLL 必须完整且哈希一致"""

    def test_bundled_files_exist(self):
        d = driver.driver_dir()
        self.assertTrue(os.path.isdir(d), f"缺少驱动目录：{d}")
        for name in (driver.DLL_NAME, driver.INSTALLER_NAME, "LGPL-3.0.txt", "SHA256SUMS.txt"):
            path = os.path.join(d, name)
            self.assertTrue(os.path.isfile(path), f"缺少 {name}")
            self.assertGreater(os.path.getsize(path), 0, f"{name} 为空")

    def test_bundle_hash_matches(self):
        results = driver.verify_bundle()
        self.assertEqual(len(results), 2, "SHA256SUMS.txt 应覆盖 dll 与安装器")
        for name, digest, ok in results:
            self.assertTrue(ok, f"{name} 哈希不一致（{digest}）")

    def test_find_installer_verified(self):
        path, verified = driver.find_installer()
        self.assertIsNotNone(path)
        self.assertTrue(os.path.isfile(path))
        self.assertIs(verified, True)

    def test_tampered_installer_rejected(self):
        """哈希不匹配时必须拒绝执行，避免跑被替换过的安装器"""
        tmp = tempfile.mkdtemp(prefix="dh_drv_")
        try:
            fake = os.path.join(tmp, driver.INSTALLER_NAME)
            with open(fake, "wb") as fh:
                fh.write(b"MZ fake installer, definitely not the real one")
            path, verified = driver.find_installer(fake)
            self.assertEqual(path, fake)
            self.assertIs(verified, False)
            result = driver.install(fake)
            self.assertFalse(result.launched)
            self.assertIn("哈希", result.message)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_find_dll_bundled(self):
        """内置 DLL 应当被优先找到，用户无需手动拷进 System32"""
        path, msg = driver.find_dll()
        self.assertIsNotNone(path, msg)
        self.assertTrue(path.replace("\\", "/").endswith("assets/driver/interception.dll"))


class TestDriverStatus(unittest.TestCase):
    """状态汇总文案的分支逻辑"""

    def test_ready(self):
        st = DriverStatus(dll_ok=True, service_installed=True, context_ok=True)
        self.assertTrue(st.ready)
        self.assertEqual(st.level, driver.LEVEL_OK)
        self.assertEqual(st.headline(), "内核驱动：就绪")
        self.assertIn("键位自检", st.next_action())

    def test_missing_dll(self):
        st = DriverStatus(dll_ok=False)
        self.assertFalse(st.ready)
        self.assertEqual(st.level, driver.LEVEL_WARN)
        self.assertIn("缺 DLL", st.headline())
        self.assertIn("interception.dll", st.next_action())

    def test_not_installed(self):
        st = DriverStatus(dll_ok=True, service_installed=False)
        self.assertEqual(st.headline(), "内核驱动：未安装")
        self.assertIn("一键安装", st.next_action())
        tips = st.diagnostics()
        self.assertTrue(any("一键安装驱动" in t for t in tips))
        self.assertTrue(any("重启" in t for t in tips))

    def test_installed_but_not_loaded_mentions_secureboot(self):
        st = DriverStatus(dll_ok=True, service_installed=True, context_ok=False,
                          secure_boot=True, hvci=True, test_signing=False)
        self.assertEqual(st.headline(), "内核驱动：已装但未加载")
        action = st.next_action()
        self.assertIn("安全启动", action)
        self.assertIn("内存完整性", action)
        tips = " ".join(st.diagnostics())
        self.assertIn("testsigning", tips)

    def test_diagnostics_have_no_manual_numbering(self):
        """编号由 UI 统一加，模块里不应再手写 ①②③"""
        for seed in (True, False):
            st = DriverStatus(dll_ok=seed, service_installed=seed, context_ok=seed)
            for tip in st.diagnostics():
                for mark in "①②③④⑤⑥⑦⑧":
                    self.assertNotIn(mark, tip)


class TestEnvironmentProbes(unittest.TestCase):
    """环境探测不应抛异常（返回值可以是 None/False）"""

    def test_probes_are_exception_free(self):
        self.assertIsInstance(driver.detect_services(), tuple)
        self.assertIn(driver.detect_secure_boot(), (True, False, None))
        self.assertIn(driver.detect_hvci(), (True, False, None))
        self.assertIn(driver.detect_test_signing(), (True, False, None))
        ok, code = driver.probe_device()
        self.assertIsInstance(ok, bool)
        self.assertIsInstance(code, int)

    def test_detect_returns_status(self):
        st = driver.detect()
        self.assertIsInstance(st, DriverStatus)
        self.assertIn(st.level, (driver.LEVEL_OK, driver.LEVEL_WARN, driver.LEVEL_ERROR))
        self.assertIsInstance(st.is_admin, bool)


class TestInstallChannel(unittest.TestCase):
    """安装器执行通道：退出码、输出解码、分支选择"""

    def test_exit_codes_mapped(self):
        exe = sys.executable
        for code, expect_ok in ((0, True), (7, False), (3010, True)):
            r = driver._run_direct(exe, ["-c", f"import sys; sys.exit({code})"])
            self.assertTrue(r.launched)
            self.assertEqual(r.exit_code, code)
            self.assertEqual(r.ok, expect_ok)

    def test_stdout_captured_and_hinted(self):
        r = driver._run_direct(
            sys.executable,
            ["-c", "print('Interception successfully installed. You must reboot for it to take effect.'); "
                   "import sys; sys.exit(3010)"],
        )
        self.assertEqual(r.exit_code, 3010)
        self.assertIn("成功", r.message)
        self.assertIn("reboot", r.output)

    def test_missing_executable(self):
        r = driver._run_direct(r"C:\definitely\not\here\installer.exe", ["/install"], timeout=5)
        self.assertFalse(r.launched)
        self.assertIn("执行失败", r.message)

    def test_args_are_not_split_by_space(self):
        """参数必须以列表传递，含空格的参数不能被拆散"""
        r = driver._run_direct(sys.executable, ["-c", "print('a b c'); import sys; sys.exit(0)"])
        self.assertEqual(r.exit_code, 0)
        self.assertIn("a b c", r.output)

    def test_run_prefers_direct_when_admin(self):
        """已提权时走直接执行分支（打包版路径），不再弹 UAC"""
        original = driver.is_admin
        calls = []

        def fake_admin():
            return True

        def fake_direct(exe, args, timeout=180):
            calls.append(("direct", list(args)))
            return driver.InstallResult(True, 0, "ok")

        def fake_elevated(exe, args, wait_seconds=180):
            calls.append(("elevated", list(args)))
            return driver.InstallResult(True, 0, "ok")

        driver.is_admin = fake_admin
        driver._run_direct, old_direct = fake_direct, driver._run_direct
        driver._run_elevated, old_elevated = fake_elevated, driver._run_elevated
        try:
            driver._run("x.exe", ["/install"])
            self.assertEqual(calls, [("direct", ["/install"])])
        finally:
            driver.is_admin = original
            driver._run_direct = old_direct
            driver._run_elevated = old_elevated

    def test_run_elevates_when_not_admin(self):
        original = driver.is_admin
        calls = []

        def fake_direct(exe, args, timeout=180):
            calls.append("direct")
            return driver.InstallResult(True, 0)

        def fake_elevated(exe, args, wait_seconds=180):
            calls.append("elevated")
            return driver.InstallResult(True, 0)

        driver.is_admin = lambda: False
        driver._run_direct, old_direct = fake_direct, driver._run_direct
        driver._run_elevated, old_elevated = fake_elevated, driver._run_elevated
        try:
            driver._run("x.exe", ["/uninstall"])
            self.assertEqual(calls, ["elevated"])
        finally:
            driver.is_admin = original
            driver._run_direct = old_direct
            driver._run_elevated = old_elevated

    def test_error_messages_are_chinese(self):
        """错误码要翻成人话，不能只甩数字"""
        self.assertIn("UAC", driver._SHELL_ERRORS[1223])
        self.assertIn("杀软", driver._SHELL_ERRORS[5])
        for code, text in driver._EXIT_HINTS.items():
            self.assertRegex(text, r"[\u4e00-\u9fff]", f"返回码 {code} 缺少中文解释")


if __name__ == "__main__":
    unittest.main()
