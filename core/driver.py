"""
Interception 内核驱动管家（纯逻辑，不依赖 Qt）

为什么需要它
------------
Interception 的按键注入走的是**内核过滤驱动**（keyboard.sys / mouse.sys），
驱动必须在本机安装并重启后才会加载。这是「一次装机、全机所有程序受益」
的机器级配置，不是本程序私有的东西：

    - 同一台电脑：装一次，以后每次开机都自动加载，无需再装
    - 换电脑 / 重装系统：需要在新系统上重新装一次

本模块把这件事从「翻文档找 exe、手敲命令、猜错误码」变成三步：
    1. detect()   —— 探测 5 个维度，说清现在卡在哪一层
    2. install()  —— 一键提权执行安装器（UAC 弹窗由系统负责）
    3. 重启后 detect() 再验一次，用 probe_context() 确认真的能建上下文

本模块只调用官方 install-interception.exe，不自己写驱动、不碰系统服务表。
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 安装器文件名（与 assets/driver 内一致）
INSTALLER_NAME = "install-interception.exe"
DLL_NAME = "interception.dll"

#: 设备类 GUID → 过滤驱动名。官方安装器把服务名写进对应类的 UpperFilters，
#: 而不是创建名字叫 interception 的服务（这点很容易想当然搞错）。
CLASS_FILTERS = {
    "keyboard": (r"SYSTEM\CurrentControlSet\Control\Class\{4d36e96b-e325-11ce-bfc1-08002be10318}", "keyboard"),
    "mouse": (r"SYSTEM\CurrentControlSet\Control\Class\{4d36e96f-e325-11ce-bfc1-08002be10318}", "mouse"),
}

#: 官方发布页（v1.0.1）
OFFICIAL_RELEASE_URL = "https://github.com/oblitum/Interception/releases/tag/v1.0.1"
OFFICIAL_REPO_URL = "https://github.com/oblitum/Interception"


# ---------------------------------------------------------------------------
# 状态模型
# ---------------------------------------------------------------------------

LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_ERROR = "error"


@dataclass
class DriverStatus:
    """一次完整探测的结果，UI 直接按字段渲染状态灯"""

    # 1) 用户态 DLL
    dll_path: Optional[str] = None
    dll_ok: bool = False
    dll_message: str = ""

    # 2) 内核驱动服务是否登记在注册表
    service_installed: bool = False
    service_missing: List[str] = field(default_factory=list)

    # 3) 驱动设备能否打开（\\\\.\\interception00）
    device_openable: bool = False
    device_error: int = 0

    # 4) 能否创建注入上下文（最终判定）
    context_ok: bool = False
    context_message: str = ""

    # 5) 系统环境：这三项决定「装完能不能立刻用」
    is_admin: bool = False
    secure_boot: Optional[bool] = None
    hvci: Optional[bool] = None
    test_signing: Optional[bool] = None

    # 安装器是否在位（内置 or 用户自备）
    installer_path: Optional[str] = None
    installer_verified: Optional[bool] = None

    # -- 汇总 -----------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self.dll_ok and self.context_ok

    @property
    def level(self) -> str:
        if self.ready:
            return LEVEL_OK
        return LEVEL_ERROR if self.dll_ok else LEVEL_WARN

    def headline(self) -> str:
        """一行结论（放主界面状态条）"""
        if self.ready:
            return "内核驱动：就绪"
        if not self.dll_ok:
            return "内核驱动：缺 DLL"
        if not self.service_installed:
            return "内核驱动：未安装"
        if not self.context_ok:
            return "内核驱动：已装但未加载"
        return "内核驱动：未就绪"

    def next_action(self) -> str:
        """下一步该干什么（放向导顶部的大白话提示）"""
        if self.ready:
            return "驱动已就绪，可以点「键位自检」发一个 C4 验证，然后启动演奏器。"
        if not self.dll_ok:
            return ("缺少 interception.dll。程序目录下的 assets/driver 里应当自带，"
                    "若被杀毒软件删了，请恢复隔离区或重新解压程序。")
        if not self.service_installed:
            return "驱动尚未安装。点下方【一键安装驱动】即可，装完必须重启电脑。"
        if not self.context_ok:
            if self.test_signing is False and (self.secure_boot or self.hvci):
                return ("驱动已安装但系统拒绝加载。你的机器开启了"
                        f"{'安全启动' if self.secure_boot else ''}"
                        f"{'、' if self.secure_boot and self.hvci else ''}"
                        f"{'内存完整性(HVCI)' if self.hvci else ''}，"
                        "需按【排查建议】里的步骤处理，或改用硬件 HID 方案。")
            return ("驱动已安装但还没生效。若刚装完请先重启；重启后仍如此，"
                    "看下方【排查建议】的签名/虚拟化检查项。")
        return "状态正常。"

    def diagnostics(self) -> List[str]:
        """排查建议：只列当前真正相关的项"""
        tips: List[str] = []
        if self.ready:
            tips.append("当前一切正常。若游戏里口琴没声音，请确认游戏内按键绑定仍是 Z X C V B N M 与逗号。")
            return tips

        if not self.dll_ok:
            tips.append("检查 assets\\driver\\interception.dll 是否存在；杀软常把它当风险文件隔离。")
        if not self.service_installed:
            tips.append("点【一键安装驱动】。以管理员运行的打包版会直接执行（约 3 秒，无弹窗）；源码版由 Python 启动、权限不足时会弹 UAC，选「是」即可。")
            tips.append("安装完必须重启电脑，驱动才会加载。")

        if self.service_installed and not self.context_ok:
            tips.append("已装但未生效：先重启一次。重启后仍不行，按下面顺序排查。")
            if self.secure_boot:
                tips.append("安全启动(Secure Boot)为开启：部分机器需要关闭它才能加载该未通过微软 WHQL 的内核驱动。"
                            "关闭方式在 BIOS/UEFI 里，注意关闭后部分游戏（如要求安全启动的反作弊）可能拒绝启动。")
            if self.hvci:
                tips.append("内存完整性(HVCI)为开启：Windows 安全中心 → 设备安全性 → 内核隔离 → "
                            "内存完整性 → 关闭，然后重启。这会让不兼容的驱动无法加载。")
            if self.test_signing is False:
                tips.append("若上面都关了还是报错 577/1275，可临时开测试签名模式（管理员 CMD）："
                            "bcdedit /set testsigning on 然后重启，桌面右下角会出现「测试模式」水印。"
                            "用完想恢复：bcdedit /set testsigning off。")
            tips.append("以上都不接受的话，硬件方案更稳：树莓派 Pico / Arduino 做 USB HID 键盘，"
                        "物理层面敲键，系统里看不到任何注入痕迹。")
        return tips


# ---------------------------------------------------------------------------
# 底层探测
# ---------------------------------------------------------------------------


def is_admin() -> bool:
    """当前进程是否已提权"""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _read_reg(path: str, name: str):
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return value
    except Exception:  # noqa: BLE001
        return None


def detect_secure_boot() -> Optional[bool]:
    value = _read_reg(r"SYSTEM\CurrentControlSet\Control\SecureBoot\State", "UEFISecureBootEnabled")
    return None if value is None else bool(value)


def detect_hvci() -> Optional[bool]:
    value = _read_reg(
        r"SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity",
        "Enabled",
    )
    return None if value is None else bool(value)


def detect_test_signing() -> Optional[bool]:
    """
    读 BCD 的 testsigning 开关。

    bcdedit 需要管理员权限，普通权限下返回 None（UI 显示「未知」而不是瞎猜）。
    """
    if sys.platform != "win32" or not is_admin():
        return None
    try:
        proc = subprocess.run(
            ["bcdedit", "/enum", "{current}"],
            capture_output=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # bcdedit 在中文系统输出 GBK，强制 utf-8 解码会炸；按 ANSI 兜底
        raw = proc.stdout or b""
        try:
            out = raw.decode("utf-8")
        except UnicodeDecodeError:
            out = raw.decode("mbcs", errors="ignore")
        out = out.lower()
    except Exception:  # noqa: BLE001
        return None
    if "testsigning" not in out:
        return False
    tail = out.split("testsigning", 1)[1][:40]
    return "yes" in tail


def detect_services() -> Tuple[bool, List[str]]:
    """
    过滤驱动是否已登记（普通权限可读）。

    官方 install-interception.exe 做两件事，缺一不可：
      1. 把 keyboard / mouse 追加进对应设备类的 UpperFilters；
      2. 把 keyboard.sys / mouse.sys 放进 System32\\drivers。
    只查 1 会漏掉「登记了但驱动文件被删」，只查 2 会漏掉「文件在但没登记」，
    两者都满足才会真正挂到设备栈上，所以两个都要验。

    历史教训：早先这里查的是 Services\\keyboard 的 ImagePath，而这两个注册表
    项根本没有 ImagePath 值，于是无论驱动装得多好都报「未登记」——纯误报。
    """
    if sys.platform != "win32":
        return False, list(CLASS_FILTERS)
    drivers = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "drivers")
    missing: List[str] = []
    for label, (class_key, filter_name) in CLASS_FILTERS.items():
        filters = _read_reg(class_key, "UpperFilters")
        if isinstance(filters, str):
            filters = [filters]
        registered = any(str(f).strip().lower() == filter_name for f in (filters or []))
        if not registered or not os.path.isfile(os.path.join(drivers, f"{filter_name}.sys")):
            missing.append(label)
    return not missing, missing


def find_dll() -> Tuple[Optional[str], str]:
    """按优先级找 interception.dll；返回 (路径, 说明)"""
    from .backends import _dll_candidates  # 复用同一套搜索顺序

    last = "未找到任何 interception.dll"
    for path in _dll_candidates():
        if not os.path.isabs(path):
            continue
        if os.path.isfile(path):
            try:
                import ctypes as _ct

                dll = _ct.WinDLL(path)
                dll.interception_create_context.restype = _ct.c_void_p
                dll.interception_create_context.argtypes = []
                dll.interception_destroy_context.argtypes = [_ct.c_void_p]
                return path, "DLL 可加载"
            except Exception as exc:  # noqa: BLE001
                last = f"{path} 加载失败：{exc}"
                continue
    return None, last


def probe_device() -> Tuple[bool, int]:
    """直接打开驱动设备对象，判断驱动是否已加载"""
    if sys.platform != "win32":
        return False, -1
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
        OPEN_EXISTING = 3
        handle = kernel32.CreateFileW("\\\\.\\interception00", GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        invalid = ctypes.c_void_p(-1).value
        if handle and handle != invalid:
            kernel32.CloseHandle(handle)
            return True, 0
        return False, ctypes.get_last_error()
    except Exception:  # noqa: BLE001
        return False, -2


def probe_context() -> Tuple[bool, str]:
    """最终判定：能否创建注入上下文"""
    if sys.platform != "win32":
        return False, "仅支持 Windows"
    try:
        from .backends import InterceptionBackend

        return InterceptionBackend.probe()
    except Exception as exc:  # noqa: BLE001
        return False, f"探测异常：{exc}"


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def driver_dir() -> str:
    from .paths import assets_dir

    return os.path.join(assets_dir(), "driver")


def find_installer(user_path: str = "") -> Tuple[Optional[str], Optional[bool]]:
    """
    定位安装器；返回 (路径, 校验结果)。
    校验结果：True=与内置哈希一致，False=不一致（可能是别处拷来的版本），None=无内置清单无法校验。
    """
    candidates = [p for p in (user_path, os.path.join(driver_dir(), INSTALLER_NAME)) if p]
    sums_file = os.path.join(driver_dir(), "SHA256SUMS.txt")
    expected: dict = {}
    if os.path.isfile(sums_file):
        try:
            with open(sums_file, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    digest, name = line.split(maxsplit=1)
                    expected[os.path.basename(name.strip().lstrip("*"))] = digest.lower()
        except Exception:  # noqa: BLE001
            log.exception("读取 SHA256SUMS.txt 失败")

    for path in candidates:
        if not os.path.isfile(path):
            continue
        want = expected.get(os.path.basename(path))
        if not want:
            return path, None
        try:
            return path, sha256_of(path) == want
        except Exception:  # noqa: BLE001
            return path, None
    return None, None


def verify_bundle() -> List[Tuple[str, str, bool]]:
    """校验 assets/driver 内每个文件；返回 [(名称, 期望或实际摘要, 是否一致)]"""
    results: List[Tuple[str, str, bool]] = []
    sums_file = os.path.join(driver_dir(), "SHA256SUMS.txt")
    if not os.path.isfile(sums_file):
        return results
    with open(sums_file, encoding="utf-8") as fh:
        lines = list(fh)
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, name = line.split(maxsplit=1)
        base = os.path.basename(name.strip().lstrip("*"))
        path = os.path.join(driver_dir(), base)
        if not os.path.isfile(path):
            results.append((base, "缺失", False))
            continue
        try:
            actual = sha256_of(path)
        except Exception:  # noqa: BLE001
            results.append((base, "读取失败", False))
            continue
        results.append((base, actual[:16] + "…", actual == digest.lower()))
    return results


# ---------------------------------------------------------------------------
# 探测入口
# ---------------------------------------------------------------------------


def detect(installer_path: str = "") -> DriverStatus:
    st = DriverStatus()
    st.is_admin = is_admin()

    st.dll_path, st.dll_message = find_dll()
    st.dll_ok = st.dll_path is not None

    st.service_installed, st.service_missing = detect_services()

    st.device_openable, st.device_error = probe_device()

    st.context_ok, st.context_message = probe_context()

    st.secure_boot = detect_secure_boot()
    st.hvci = detect_hvci()
    st.test_signing = detect_test_signing()

    st.installer_path, st.installer_verified = find_installer(installer_path)
    return st


# ---------------------------------------------------------------------------
# 安装 / 卸载
# ---------------------------------------------------------------------------


@dataclass
class InstallResult:
    launched: bool
    exit_code: Optional[int] = None
    message: str = ""
    output: str = ""

    @property
    def ok(self) -> bool:
        return self.launched and (self.exit_code in (0, 3010))


#: ShellExecuteEx 常见失败码 → 人话
_SHELL_ERRORS = {
    2: "找不到安装器文件（可能被杀软隔离）",
    3: "找不到安装器所在目录",
    5: "拒绝访问：被安全软件或系统策略拦截。请先关闭/放行杀软，或以「管理员身份运行」本程序再试",
    32: "文件被占用：请关闭其它正在使用该文件的程序",
    1223: "已取消 UAC 提权，未做任何改动",
    193: "不是可执行的 Win32 程序（文件可能已损坏，请重新解压）",
}

#: 安装器返回码 → 人话
_EXIT_HINTS = {
    0: "安装器报告成功",
    3010: "安装器报告成功（系统要求重启）",
    1: "安装器返回 1：通常是权限不足或驱动安装被拒绝",
    2: "安装器返回 2：通常是驱动文件写入失败（检查杀软与磁盘权限）",
    5: "安装器返回 5：拒绝访问，驱动服务注册被系统拒绝",
}


def _decode(raw: bytes) -> str:
    """安装器是 32 位老程序，中文系统输出 GBK"""
    if not raw:
        return ""
    for enc in ("utf-8", "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("latin-1", errors="replace")


def _run_direct(exe: str, args: list[str], timeout: int = 180) -> InstallResult:
    """
    已提权时直接同步执行安装器。

    打包版 main.exe 的清单声明了 requireAdministrator，启动即管理员，
    所以正常用户路径根本不会弹 UAC —— 这条分支就是给打包版用的，
    顺带能拿到安装器的标准输出（里面有 "successfully installed. You must reboot..."）。
    """
    cmd = [exe] + [a for a in args if a]
    try:
        proc = subprocess.run(
            cmd, cwd=os.path.dirname(exe), capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return InstallResult(False, message=f"安装器超过 {timeout} 秒未退出，已放弃等待")
    except Exception as exc:  # noqa: BLE001
        return InstallResult(False, message=f"执行失败：{exc}")

    out = _decode(proc.stdout) + _decode(proc.stderr)
    hint = _EXIT_HINTS.get(proc.returncode, f"安装器返回码 {proc.returncode}")
    msg = hint + (f"｜{out.strip()[:300]}" if out.strip() else "")
    log.info("安装器直接执行：code=%s out=%r", proc.returncode, out[:300])
    return InstallResult(True, proc.returncode, msg, out)


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_ulong),
        ("hIcon", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _run_elevated(exe: str, args: list[str], wait_seconds: int = 180) -> InstallResult:
    """
    以管理员身份运行并等待退出（UAC 取消时返回 launched=False）。

    用 ShellExecuteExW 而不是 subprocess：只有它能触发 UAC 并拿回进程句柄。
    """
    if sys.platform != "win32":
        return InstallResult(False, message="仅支持 Windows")

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NOASYNC = 0x00000100
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = " ".join(args) if args else None
    info.lpDirectory = os.path.dirname(exe)
    info.nShow = 1  # SW_SHOWNORMAL，让用户看见安装器输出

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = ctypes.c_int

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        return InstallResult(False, message=_SHELL_ERRORS.get(err, f"启动失败（系统错误 {err}）"))

    if not info.hProcess:
        return InstallResult(True, None, "已启动（无法取得退出码）")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    wait_ms = wait_seconds * 1000
    kernel32.WaitForSingleObject(info.hProcess, wait_ms)
    code = ctypes.c_ulong(0)
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(info.hProcess)
    return InstallResult(True, int(code.value),
                         _EXIT_HINTS.get(int(code.value), f"安装器返回码 {code.value}"))


def _run(installer: str, args: list[str]) -> InstallResult:
    """
    统一入口：已提权就直接跑（无 UAC 弹窗），否则用 runas 触发 UAC。

    打包版因清单声明 requireAdministrator，正常路径走的是「直接跑」分支；
    源码运行 python main.py 时是普通权限，走「提权」分支。
    """
    if is_admin() and sys.platform == "win32":
        return _run_direct(installer, args)
    return _run_elevated(installer, args)


def install(installer_path: str = "") -> InstallResult:
    """执行 install-interception.exe /install"""
    path, verified = find_installer(installer_path)
    if not path:
        return InstallResult(False, message="找不到 install-interception.exe")
    if verified is False:
        return InstallResult(False, message="安装器哈希与内置清单不一致，已拒绝执行（可能被篡改或替换）")
    log.info("开始安装 interception 驱动：%s（admin=%s）", path, is_admin())
    result = _run(path, ["/install"])
    log.info("安装返回：launched=%s code=%s msg=%s", result.launched, result.exit_code, result.message)
    return result


def uninstall(installer_path: str = "") -> InstallResult:
    path, _ = find_installer(installer_path)
    if not path:
        return InstallResult(False, message="找不到 install-interception.exe")
    log.info("开始卸载 interception 驱动：%s", path)
    return _run(path, ["/uninstall"])


def open_driver_folder() -> bool:
    """
    在资源管理器里打开安装器所在目录。

    打包版目录在 程序目录\\_internal\\assets\\driver，源码版在 项目目录\\assets\\driver，
    用户不需要记这个路径。
    """
    if sys.platform != "win32":
        return False
    folder = driver_dir()
    if not os.path.isdir(folder):
        return False
    try:
        os.startfile(folder)  # noqa: S606 - 只在用户点了按钮时打开目录
        return True
    except Exception:  # noqa: BLE001
        log.exception("打开驱动目录失败")
        return False


def open_official_page() -> None:
    """打开官方发布页（浏览器），供用户自行下载"""
    if sys.platform != "win32":
        return
    try:
        os.startfile(OFFICIAL_RELEASE_URL)  # noqa: S606
    except Exception:  # noqa: BLE001
        log.exception("打开官方页面失败")


def restart_computer() -> bool:
    """请求重启（需要管理员；被拒绝时返回 False，由 UI 提示手动重启）"""
    if sys.platform != "win32":
        return False
    try:
        subprocess.run(["shutdown", "/r", "/t", "15", "/c", "DeltaHarmonica: 正在重启以加载内核驱动"],
                       check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":  # pragma: no cover - 手动排查用
    logging.basicConfig(level=logging.INFO)
    s = detect()
    print("ready:", s.ready, "| level:", s.level)
    print("headline:", s.headline())
    print("action:", s.next_action())
    print("dll:", s.dll_path, "|", s.dll_message)
    print("services:", s.service_installed, s.service_missing)
    print("device:", s.device_openable, s.device_error)
    print("context:", s.context_ok, s.context_message)
    print("admin:", s.is_admin, "| secureboot:", s.secure_boot, "| hvci:", s.hvci, "| testsign:", s.test_signing)
    print("installer:", s.installer_path, "verified:", s.installer_verified)
    for line in s.diagnostics():
        print("  -", line)
    print("bundle:", verify_bundle())
