"""安装器：覆盖安装替换旧文件 + 完成后自动关闭倒计时。"""

from __future__ import annotations

import argparse
import os
import stat
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _make_payload(path: str) -> None:
    # 与 build_installer.py 一致：payload.zip 用 LZMA 压缩
    with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as zf:
        zf.writestr("DeltaHarmonica.exe", b"v2-exe")
        zf.writestr("_internal/app.dat", b"new-data")
        zf.writestr("_internal/new.dll", b"new-dll")


class OverwriteInstallTest(unittest.TestCase):
    def test_overwrite_replaces_old_install_without_uninstall(self):
        from installer import installer_app as ia

        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "payload.zip")
            _make_payload(payload)
            target = os.path.join(tmp, "DeltaHarmonica")
            os.makedirs(os.path.join(target, "_internal"))
            # 旧版本文件：包含只读属性与旧版本独有残留
            old_exe = os.path.join(target, "DeltaHarmonica.exe")
            with open(old_exe, "wb") as fh:
                fh.write(b"v1-exe")
            os.chmod(old_exe, stat.S_IREAD)
            with open(os.path.join(target, "_internal", "app.dat"), "wb") as fh:
                fh.write(b"old-data")
            stale = os.path.join(target, "_internal", "stale.dll")
            with open(stale, "wb") as fh:
                fh.write(b"stale")
            os.chmod(stale, stat.S_IREAD)
            with open(os.path.join(target, "uninstall.exe"), "wb") as fh:
                fh.write(b"old-uninstaller")

            def fake_uninstaller(dest: str) -> None:
                with open(dest, "wb") as fh:
                    fh.write(b"new-uninstaller")

            with mock.patch.object(ia, "payload_path", return_value=payload), \
                    mock.patch.object(ia, "_write_uninstaller", side_effect=fake_uninstaller), \
                    mock.patch.object(ia.winapi, "write_uninstall_entry"):
                result = ia.install(target, with_driver=False, desktop_shortcut=False,
                                    startmenu_shortcut=False, launch_after=False)

            self.assertEqual(result["warnings"], [])
            with open(old_exe, "rb") as fh:
                self.assertEqual(fh.read(), b"v2-exe")
            with open(os.path.join(target, "_internal", "app.dat"), "rb") as fh:
                self.assertEqual(fh.read(), b"new-data")
            self.assertTrue(os.path.isfile(os.path.join(target, "_internal", "new.dll")))
            self.assertFalse(os.path.exists(stale), "旧版本 _internal 残留文件应被清理")
            with open(os.path.join(target, "uninstall.exe"), "rb") as fh:
                self.assertEqual(fh.read(), b"new-uninstaller")


class AutoCloseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_auto_close_timer_is_held_and_closes_window(self):
        from installer import installer_app as ia

        args = argparse.Namespace(dir="", no_desktop=True, no_startmenu=True,
                                  no_launch=True, no_driver=True)
        dlg = ia.InstallerDialog(False, args)
        try:
            dlg.show()
            self.app.processEvents()
            dlg._auto_close(1000, "安装完成，共 10.0 MB → C://Test")
            self.assertIsNotNone(dlg._close_timer)
            self.assertTrue(dlg._close_timer.isActive())
            self.assertIn("秒后自动关闭", dlg.lbl_status.text())
            self.assertIn("安装完成", dlg.lbl_status.text())
            deadline = time.time() + 3.0
            while time.time() < deadline and dlg.isVisible():
                self.app.processEvents()
                time.sleep(0.05)
            self.assertFalse(dlg.isVisible(), "倒计时结束后安装窗口应自动关闭")
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
