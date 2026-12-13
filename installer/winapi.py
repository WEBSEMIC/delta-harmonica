"""
安装器用到的 Windows 系统能力（纯 ctypes，不依赖 pywin32）

包含：
- 进程/权限：是否管理员、按名结束进程
- 快捷方式：用 COM 的 IShellLink + IPersistFile 生成 .lnk（不弹黑框、不依赖 PowerShell）
- 注册表：写入「控制面板 → 程序和功能」的卸载项
- 目录：带进度回调的整目录复制、可重试的整目录删除（文件被占用时会有残留）
- 启动项检查：目标程序是否正在运行

所有函数都只在 Windows 上使用；非 Windows 环境下调用会直接抛 RuntimeError，
方便单元测试用 skipUnless 跳过。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
import uuid
from typing import Callable, List, Optional, Tuple

IS_WINDOWS = sys.platform == "win32"

# ======================================================================
# 权限与进程
# ======================================================================


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def running_pids(image_name: str = "DeltaHarmonica.exe") -> List[int]:
    """列出正在运行的指定映像名进程（按 exe 文件名匹配，不区分路径）"""
    if not IS_WINDOWS:
        return []
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],
        capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    text = out.stdout.decode("mbcs", "ignore")
    pids: List[int] = []
    for line in text.splitlines():
        if not line.startswith('"'):
            continue
        parts = line.split('","')
        if len(parts) < 2:
            continue
        try:
            pids.append(int(parts[1]))
        except ValueError:
            continue
    return pids


def kill_processes(image_name: str = "DeltaHarmonica.exe") -> bool:
    if not IS_WINDOWS:
        return False
    subprocess.run(
        ["taskkill", "/IM", image_name, "/F"],
        capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    deadline = time.time() + 5
    while time.time() < deadline:
        if not running_pids(image_name):
            return True
        time.sleep(0.2)
    return not running_pids(image_name)


# ======================================================================
# 快捷方式（COM：IShellLink + IPersistFile）
# ======================================================================

_CLSID_SHELLLINK = "{00021401-0000-0000-C000-000000000046}"
_IID_ISHELLLINKW = "{000214F9-0000-0000-C000-000000000046}"
_IID_IPERSISTFILE = "{0000010B-0000-0000-C000-000000000046}"

# IShellLinkW 虚表下标（IUnknown 占 0~2）
_VT_GET_PATH = 3
_VT_GET_DESCRIPTION = 6
_VT_GET_WORKING_DIR = 8
_VT_GET_ICON_LOCATION = 16
_VT_SET_DESCRIPTION = 7
_VT_SET_WORKING_DIR = 9
_VT_SET_ARGUMENTS = 11
_VT_SET_ICON_LOCATION = 17
_VT_SET_PATH = 20
# IPersistFile：IUnknown 0~2，GetClassID 3，IsDirty 4，Load 5，Save 6
_VT_SAVE = 6


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    g = _GUID()
    ctypes.memmove(ctypes.byref(g), uuid.UUID(text).bytes_le, 16)
    return g


def _vtable(ptr: ctypes.c_void_p) -> int:
    """取 COM 对象的虚表地址（ptr 是对象自身的指针值）"""
    return ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]


def _method(ptr: ctypes.c_void_p, index: int, restype, *argtypes):
    """
    按虚表下标取方法并返回可直接调用的函数对象。
    调用时第一个参数必须是对象自身（即 ptr）。
    """
    fn_addr = ctypes.cast(_vtable(ptr), ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)


def create_shortcut(
    lnk_path: str,
    target: str,
    arguments: str = "",
    workdir: str = "",
    icon: str = "",
    description: str = "",
) -> None:
    """生成 Windows 快捷方式（.lnk）。失败抛 OSError / ctypes 异常。"""
    if not IS_WINDOWS:
        raise RuntimeError("仅支持 Windows")

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoInitializeEx(ctypes.c_void_p(0), 0x2)  # COINIT_APARTMENTTHREADED

    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    clsid = _guid(_CLSID_SHELLLINK)
    iid = _guid(_IID_ISHELLLINKW)
    link = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(link))
    if hr != 0 or not link:
        raise OSError(f"CoCreateInstance(ShellLink) 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    def _call(index, restype, *argtypes):
        return _method(link, index, restype, *argtypes)

    _call(_VT_SET_PATH, ctypes.c_long, ctypes.c_wchar_p)(link, target)
    if arguments:
        _call(_VT_SET_ARGUMENTS, ctypes.c_long, ctypes.c_wchar_p)(link, arguments)
    if workdir:
        _call(_VT_SET_WORKING_DIR, ctypes.c_long, ctypes.c_wchar_p)(link, workdir)
    if icon:
        _call(_VT_SET_ICON_LOCATION, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int)(link, icon, 0)
    if description:
        _call(_VT_SET_DESCRIPTION, ctypes.c_long, ctypes.c_wchar_p)(link, description)

    # 同一个 ShellLink 对象上 QueryInterface 出 IPersistFile 再 Save
    iid_pf = _guid(_IID_IPERSISTFILE)
    persist = ctypes.c_void_p()
    qi = _method(link, 0, ctypes.c_long, ctypes.POINTER(_GUID),
                 ctypes.POINTER(ctypes.c_void_p))
    hr = qi(link, ctypes.byref(iid_pf), ctypes.byref(persist))
    if hr != 0 or not persist:
        _method(link, 2, ctypes.c_ulong)(link)
        raise OSError(f"QueryInterface(IPersistFile) 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")
    save = _method(persist, _VT_SAVE, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int)
    hr = save(persist, lnk_path, 1)
    _method(persist, 2, ctypes.c_ulong)(persist)   # Release
    _method(link, 2, ctypes.c_ulong)(link)         # Release
    if hr != 0:
        raise OSError(f"IPersistFile::Save 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")


def read_shortcut(lnk_path: str) -> dict:
    """读回 .lnk 的目标 / 工作目录 / 图标 / 备注，用于安装后自检"""
    if not IS_WINDOWS:
        raise RuntimeError("仅支持 Windows")

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx(ctypes.c_void_p(0), 0x2)
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    clsid = _guid(_CLSID_SHELLLINK)
    iid = _guid(_IID_ISHELLLINKW)
    link = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(link))
    if hr != 0 or not link:
        raise OSError(f"CoCreateInstance(ShellLink) 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    iid_pf = _guid(_IID_IPERSISTFILE)
    persist = ctypes.c_void_p()
    qi = _method(link, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))
    hr = qi(link, ctypes.byref(iid_pf), ctypes.byref(persist))
    if hr != 0 or not persist:
        _method(link, 2, ctypes.c_ulong)(link)
        raise OSError(f"QueryInterface(IPersistFile) 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    load = _method(persist, 5, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_uint)
    hr = load(persist, lnk_path, 0)  # STGM_READ
    if hr != 0:
        _method(persist, 2, ctypes.c_ulong)(persist)
        _method(link, 2, ctypes.c_ulong)(link)
        raise OSError(f"IPersistFile::Load 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    def _text(index: int, size: int = 1024, extra: bool = False) -> str:
        buf = ctypes.create_unicode_buffer(size)
        if extra:  # GetPath 还要 WIN32_FIND_DATAW* 与 flags
            fn = _method(link, index, ctypes.c_long, ctypes.c_wchar_p,
                         ctypes.c_int, ctypes.c_void_p, ctypes.c_uint)
            fn(link, buf, size, None, 0)
        else:
            fn = _method(link, index, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int)
            fn(link, buf, size)
        return buf.value

    result = {
        "target": _text(_VT_GET_PATH, extra=True),
        "workdir": _text(_VT_GET_WORKING_DIR),
        "description": _text(_VT_GET_DESCRIPTION),
    }
    icon_buf = ctypes.create_unicode_buffer(1024)
    icon_index = ctypes.c_int()
    fn_icon = _method(link, _VT_GET_ICON_LOCATION, ctypes.c_long, ctypes.c_wchar_p,
                      ctypes.c_int, ctypes.POINTER(ctypes.c_int))
    fn_icon(link, icon_buf, 1024, ctypes.byref(icon_index))
    result["icon"] = icon_buf.value

    _method(persist, 2, ctypes.c_ulong)(persist)
    _method(link, 2, ctypes.c_ulong)(link)
    return result


def desktop_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Desktop")


def start_menu_dir() -> str:
    appdata = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs")


def public_desktop_dir() -> str:
    """所有用户桌面（安装器以管理员身份运行，写公共桌面更符合机器级安装语义）"""
    return os.path.join(os.environ.get("PUBLIC") or r"C:\Users\Public", "Desktop")


# ======================================================================
# 注册表：程序和功能里的卸载项
# ======================================================================

UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\DeltaHarmonica"


def write_uninstall_entry(
    display_name: str,
    version: str,
    install_dir: str,
    uninstall_string: str,
    icon: str,
    size_bytes: int = 0,
    publisher: str = "DeltaHarmonica",
) -> None:
    import winreg

    key = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY, 0, winreg.KEY_WRITE)
    with key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, display_name)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, publisher)
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, uninstall_string)
        winreg.SetValueEx(key, "QuietUninstallString", 0, winreg.REG_SZ,
                          uninstall_string + " --silent")
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, icon)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        if size_bytes:
            winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD,
                              max(1, size_bytes // 1024))


def remove_uninstall_entry() -> bool:
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def read_uninstall_value(name: str) -> Optional[str]:
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY)
    except OSError:
        return None
    with key:
        try:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value)
        except OSError:
            return None


# ======================================================================
# 目录操作
# ======================================================================


def dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def remove_tree(path: str, retries: int = 6) -> Tuple[bool, List[str]]:
    """
    删除整目录，返回 (是否删干净, 残留路径列表)。

    文件被占用时直接 rmtree 会失败，这里重试几次并逐个删，
    最后把删不掉的列出来交给 UI 提示，而不是抛异常中断卸载。
    """
    if not os.path.isdir(path):
        return True, []
    for attempt in range(retries):
        try:
            shutil.rmtree(path)
            return True, []
        except OSError:
            leftovers: List[str] = []
            for root, dirs, files in os.walk(path, topdown=False):
                for name in files:
                    full = os.path.join(root, name)
                    try:
                        os.chmod(full, 0o700)
                        os.remove(full)
                    except OSError:
                        leftovers.append(full)
                for name in dirs:
                    full = os.path.join(root, name)
                    try:
                        os.rmdir(full)
                    except OSError:
                        leftovers.append(full)
            if not os.path.isdir(path):
                return True, []
            if attempt < retries - 1:
                time.sleep(0.4 * (attempt + 1))
                continue
            return False, leftovers
    return False, [path]


def copy_with_progress(
    entries,
    dest_root: str,
    total_bytes: int,
    progress: Optional[Callable[[int, int, str], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> None:
    """
    逐条目写盘并回报进度。

    entries 为 (相对路径, 读取函数) 的序列，读取函数返回 bytes。
    相比 zipfile.extractall 的好处：能精确回报进度、能中途取消、能算出已写字节。
    """
    done = 0
    for rel, reader in entries:
        if should_cancel and should_cancel():
            raise InterruptedError("用户取消")
        target = os.path.join(dest_root, rel)
        parent = os.path.dirname(target)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        data = reader()
        with open(target, "wb") as fh:
            fh.write(data)
        done += len(data)
        if progress:
            progress(done, total_bytes, rel)
    return
