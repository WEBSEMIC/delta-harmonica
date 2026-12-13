"""
防篡改自校验（完整性校验 + 反调试）

为什么需要
----------
打包后的程序本质是一个自带 Python 运行时的可执行体。若不加固：
  · PyInstaller 产物里的 PYZ 可被 pyinstxtractor 原样抽出，字节码可反编译回源码；
  · 目录模式（onedir）下替换 _internal 里的任一 .dll/.pyd 即可劫持运行；
  · 把 exe 里的某个常量改掉再打回去，成本接近于零。

本模块做三件事，全部为「运行时自证」，不联网、不加驱动、不写注册表：
  1. 签名清单：打包后由 tools/make_integrity.py 生成 integrity.dat，
     内含自身 exe 与关键运行时文件的 SHA-256，整份清单再用 HMAC-SHA256 签名。
     任何人改一个字节，哈希对不上；拿不到密钥就伪造不出新签名。
  2. 快速校验（同步，约 10ms）：清单签名 + 自身 exe 哈希。
  3. 深度校验（同步，104MB 实测约 340ms）：逐个核对 _internal 下的 dll/pyd/zip。
     两条都硬性拦截——换掉 python313.dll 就能不改 exe 而注入代码，不能只告警。
  4. 反调试：IsDebuggerPresent / CheckRemoteDebuggerPresent，被附加即拒绝启动。

设计取舍
--------
· 硬校验 exe 自身 + 全部运行时库：这是「代码有没有被改」的判据，误报率最低。
· assets/ 目录**完全不纳入校验**：曲谱、图标属于用户可自定义内容，
  校验它会误伤正常使用（用户往 assets/scores 里放自己的曲子很常见）。
· 源码运行时（未打包）整体跳过：开发与调试不受任何影响。
· 弹窗用 ctypes MessageBoxW 而不是 QMessageBox：校验发生在 QApplication
  创建之前，此时 Qt 还不可用。

诚实边界
--------
本方案能挡住「解包→改代码→回填」这种零门槛篡改，也能挡住换 dll 劫持。
它挡不住专业的逆向工程：密钥在二进制里，持久化分析仍可提取并重签清单。

真正让「读源码」变难的是编译期那层：build_pyinstaller.py 默认先用 PyArmor
把模块加密成运行时解密的密文再打包（21 个模块中 20 个已覆盖，仅
ui/main_window.py 因试用版单文件体积上限保持明文），抽出来的 .pyc 只有密文，
反编译工具拿不到可读代码，HMAC 密钥也一并被包进密文。

再往上就是「改代码要动汇编」的级别，需要 Nuitka + MSVC 把 Python 编成机器码，
或购买商业壳（VMProtect / Themida）。当前机器没有 MSVC，Nuitka 4.4 也已不支持
Python 3.13 的 MinGW 后端，故暂未采用。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import sys

log = logging.getLogger(__name__)

MANIFEST_NAME = "integrity.dat"

# HMAC 密钥：拆成三段，避免以完整明文形式出现在字符串表里。
# 注意：它只能提高提取成本，不是密码学意义上的秘密（密钥必须随程序分发）。
_KEY_PARTS = (b"dlt-har", b"monica-2026", b"#guard-v1")
_KEY = b"".join(_KEY_PARTS)


# ---------------------------------------------------------------- 基础路径
def guard_base() -> str:
    """清单与待校验文件所在的根目录。

    PyInstaller onedir → _internal/
    PyInstaller onefile → 解包出来的临时目录（_MEIPASS）
    Nuitka standalone → exe 所在目录
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return meipass
    return os.path.dirname(os.path.abspath(sys.executable))


def manifest_path() -> str:
    return os.path.join(guard_base(), MANIFEST_NAME)


def is_frozen() -> bool:
    """是否为打包产物（源码直接运行时为 False）"""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


# ---------------------------------------------------------------- 哈希工具
def file_sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        while True:
            block = fp.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def sign(payload: bytes, key: bytes = _KEY) -> str:
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- 清单生成
def collect_targets(base: str) -> list[str]:
    """列出需要纳入校验的文件（相对 base 的路径，统一用 / 分隔）。

    只收运行时代码类文件：dll / pyd / exe / 内置 zip。
    数据文件（assets、使用说明.md、配置）一律跳过——它们本就允许被用户改。
    """
    exts = (".dll", ".pyd", ".exe", ".zip", ".so")
    out: list[str] = []
    for root, _dirs, files in os.walk(base):
        for name in files:
            if name.lower().endswith(exts) or name == MANIFEST_NAME:
                if name == MANIFEST_NAME:
                    continue
                rel = os.path.relpath(os.path.join(root, name), base).replace("\\", "/")
                out.append(rel)
    return sorted(out)


def build_manifest(base: str, exe: str | None = None) -> dict:
    """生成清单字典（未序列化）。desktop 打包脚本在产物落盘后调用。"""
    exe = exe or sys.executable
    files = {}
    for rel in collect_targets(base):
        path = os.path.join(base, rel.replace("/", os.sep))
        try:
            files[rel] = file_sha256(path)
        except OSError as exc:  # 文件被占用等情况：直接失败，避免生成残缺清单
            raise RuntimeError(f"无法读取 {rel}: {exc}") from exc
    payload = {
        "v": 1,
        "self": file_sha256(exe),
        "files": files,
    }
    return payload


def write_manifest(base: str, exe: str | None = None) -> str:
    """生成并写出 integrity.dat，返回清单路径。"""
    payload = build_manifest(base, exe)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    doc = {"payload": json.loads(raw), "mac": sign(raw)}
    path = os.path.join(base, MANIFEST_NAME)
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(doc, fp, sort_keys=True, ensure_ascii=False)
    return path


# ---------------------------------------------------------------- 校验
class Verdict:
    """校验结论。ok=False 时 reason 说明原因，detail 给出第一处不符的文件。"""

    __slots__ = ("ok", "reason", "detail")

    def __init__(self, ok: bool, reason: str = "", detail: str = "") -> None:
        self.ok = ok
        self.reason = reason
        self.detail = detail

    def __bool__(self) -> bool:  # 方便 if verdict:
        return self.ok

    def __repr__(self) -> str:
        return f"Verdict(ok={self.ok}, reason={self.reason!r}, detail={self.detail!r})"


def read_manifest() -> tuple[dict | None, str]:
    """读取并验签清单，返回 (payload, 错误说明)。"""
    path = manifest_path()
    if not os.path.isfile(path):
        return None, "缺少完整性清单"
    try:
        with open(path, "r", encoding="utf-8") as fp:
            doc = json.load(fp)
        payload = doc["payload"]
        mac = doc["mac"]
    except (OSError, ValueError, KeyError) as exc:
        return None, f"清单无法解析：{exc}"
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if not hmac.compare_digest(sign(raw), mac):
        return None, "清单签名不匹配"
    return payload, ""


def verify() -> Verdict:
    """启动前的快速校验：清单签名 + 自身 exe 哈希。

    未打包（源码运行）时恒返回通过，开发调试不受影响。
    """
    if not is_frozen():
        return Verdict(True)

    payload, err = read_manifest()
    if payload is None:
        return Verdict(False, "签名校验失败", err)

    try:
        actual = file_sha256(sys.executable)
    except OSError as exc:
        return Verdict(False, "无法读取主程序", str(exc))

    if actual != payload.get("self"):
        return Verdict(False, "主程序被修改", f"当前 {actual[:16]}… 期望 {str(payload.get('self'))[:16]}…")
    return Verdict(True)


def verify_deep() -> Verdict:
    """深度校验：逐个核对清单内的文件。

    放在后台线程里跑，失败时只记录并不退出——用户替换 Qt 运行库、
    或系统 DLL 被更新（如 VC 运行时）都可能造成误报，不宜一票否决。
    """
    if not is_frozen():
        return Verdict(True)
    payload, err = read_manifest()
    if payload is None:
        return Verdict(False, err)
    base = guard_base()
    files: dict[str, str] = payload.get("files") or {}
    missing: list[str] = []
    changed: list[str] = []
    for rel, want in files.items():
        path = os.path.join(base, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            missing.append(rel)
            continue
        try:
            if file_sha256(path) != want:
                changed.append(rel)
        except OSError:
            missing.append(rel)
    if changed or missing:
        log.warning("深度校验未通过：改动 %s，缺失 %s", changed[:5], missing[:5])
        return Verdict(False, "运行时文件与清单不符", (changed + missing)[0])
    return Verdict(True)


# ---------------------------------------------------------------- 反调试
def debugger_attached() -> bool:
    """检测当前进程是否被调试器附加（IsDebuggerPresent / CheckRemoteDebuggerPresent）。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if k32.IsDebuggerPresent():
            return True
        pid = k32.GetCurrentProcessId()
        handle = k32.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
        if not handle:
            return False
        try:
            present = ctypes.c_int(0)
            if k32.CheckRemoteDebuggerPresent(handle, ctypes.byref(present)):
                return bool(present.value)
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return False
    return False


# ---------------------------------------------------------------- 拦截响应
def _alert(title: str, text: str) -> None:
    """校验失败时的提示框。此时 Qt 尚未初始化，直接用 Win32 MessageBoxW。"""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, title, 0x00000010 | 0x00000000)
    except Exception:  # noqa: BLE001
        print(f"[{title}] {text}", file=sys.stderr)


def enforce() -> bool:
    """入口处调用。通过返回 True；不通过则提示并返回 False（调用方应退出）。

    两级校验都是硬性闸门：
      1. 清单签名 + 主程序哈希（约 10ms）——挡「改 exe」；
      2. 深度校验全部运行时文件（实测 75 个文件 / 104MB 约 340ms）——挡「换 dll 劫持」。
    深度校验之所以也做成硬拦截：换掉 python313.dll 或 Qt 核心库就能在不改 exe 的前提下
    注入代码，这是比改 exe 更省事的攻击方式，不能只记日志放行。
    """
    verdict = verify()
    if not verdict.ok:
        log.error("完整性校验失败：%s（%s）", verdict.reason, verdict.detail)
        _alert(
            "程序完整性校验失败",
            "检测到本程序文件被修改，已停止启动。\n\n"
            f"原因：{verdict.reason}\n"
            f"详情：{verdict.detail}\n\n"
            "如果您没有改动过程序文件，可能是安装不完整或被杀毒软件隔离，\n"
            "请重新运行安装包覆盖安装。",
        )
        return False

    if is_frozen():
        import time

        t0 = time.perf_counter()
        deep = verify_deep()
        cost = (time.perf_counter() - t0) * 1000
        if not deep.ok:
            log.error("深度校验失败：%s（%s），耗时 %.0fms", deep.reason, deep.detail, cost)
            _alert(
                "程序文件校验失败",
                "检测到程序运行时文件被替换或损坏，已停止启动。\n\n"
                f"异常文件：{deep.detail}\n\n"
                "这通常意味着有人替换了程序目录里的动态库，或文件被杀毒软件破坏。\n"
                "请重新运行安装包覆盖安装。",
            )
            return False
        log.info("深度完整性校验通过（%.0fms）", cost)

    # 反调试只在打包产物上生效：源码运行时多半本来就挂着调试器（IDE）。
    if is_frozen() and debugger_attached():
        log.error("检测到调试器，拒绝启动")
        _alert(
            "检测到调试器",
            "本程序当前正被调试器附加，已停止启动。\n\n"
            "这通常意味着有人试图分析或修改程序。请关闭调试器后重新运行。",
        )
        return False

    log.info("完整性校验通过")
    return True
