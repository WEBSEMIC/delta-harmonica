"""
软件管理器（cardkey）客户端：版本闸门 / 公告 / 免费状态。

边界：
    - 只做 HTTPS GET，不碰卡密、不写注册表、不装任何东西。
    - 网络失败一律静默降级（返回 None），程序照常可用——
      免费软件不该因为服务器抖一下就启动不了。
    - 结果缓存 6 小时，避免每次开窗都打一次请求。

接口（服务端已部署在 https://websemic-cardkey.pages.dev）：
    GET /api/client/app?key=SJZ
        -> {ok, key, name, version, download_url, notice, notice_mode,
            paid, force_update, free_features}
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger(__name__)

#: 软件标识：在软件管理器里登记的 app_key
APP_KEY = "SJZ"
#: 软件正式名称（与管理端一致）
APP_NAME = "我不是琴神-航天乱不乱，鼠鼠说了算"
#: 短名：窗口标题、任务栏、日志前缀等窄位置用
APP_SHORT = "我不是琴神"
#: 本地版本，发版时与 installer_app.APP_VERSION 一起改
APP_VERSION = "0.2.9"
#: 一句免责：主界面常驻展示
FREE_NOTICE = "本程序完全免费，如果您是购买来的，那就代表您被骗了。"
#: 软件管理器站点（2026-12-18 起主站迁到 websemic-cardkey.pages.dev）
API_BASE = "https://websemic-cardkey.pages.dev"
#: 博客（反馈与建议按钮、关于页「项目主页」都指向它）
BLOG_HOME = "https://tensormz.pages.dev/"
#: 本软件的博客文章页
BLOG_POST = "https://tensormz.pages.dev/note/delta-harmonica/"

CACHE_TTL = 6 * 3600
#: 心跳间隔（秒）。免费软件不开登录窗，靠它维持「在线设备」与封禁下发
HEARTBEAT_SEC = 30 * 60
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


@dataclass
class AppInfo:
    """服务端返回的软件信息（字段缺失时给默认值）"""

    key: str = APP_KEY
    name: str = APP_NAME
    version: str = ""
    download_url: str = ""
    notice: str = ""
    notice_at: str = ""
    notice_mode: str = "normal"
    paid: bool = False
    force_update: bool = False
    free_features: tuple = ()

    @property
    def reachable(self) -> bool:
        return bool(self.version or self.notice)

    def newer_than_local(self, local: str = APP_VERSION) -> bool:
        return _ver_tuple(self.version) > _ver_tuple(local)

    def update_hint(self, local: str = APP_VERSION) -> str:
        """返回一句可展示的更新提示；没有更新时返回空串"""
        if not self.newer_than_local(local):
            return ""
        tail = "（此版本强制更新）" if self.force_update else "（可选更新）"
        return f"发现新版本 {self.version}{tail}"


def _ver_tuple(text: str) -> tuple:
    """"0.2.4" -> (0, 2, 4)；非数字段落按 0 处理，绝不抛异常"""
    parts = []
    for chunk in str(text).replace("-", ".").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def cache_path() -> str:
    try:
        from core import config as config_mod

        return os.path.join(config_mod.app_dir(), "app_info.json")
    except Exception:  # noqa: BLE001
        return os.path.join(os.path.expanduser("~"), ".delta_harmonica_info.json")


def _read_cache() -> Optional[dict]:
    try:
        path = cache_path()
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if time.time() - float(data.get("_ts", 0)) > CACHE_TTL:
            return None
        return data
    except Exception:  # noqa: BLE001
        return None


def _write_cache(payload: dict) -> None:
    try:
        path = cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = dict(payload)
        payload["_ts"] = time.time()
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        log.debug("写软件信息缓存失败", exc_info=True)


def _parse(payload: dict) -> AppInfo:
    feats = payload.get("free_features") or ()
    if isinstance(feats, str):
        feats = tuple(x for x in feats.replace("，", ",").split(",") if x.strip())
    return AppInfo(
        key=str(payload.get("key") or APP_KEY),
        name=str(payload.get("name") or APP_NAME),
        version=str(payload.get("version") or ""),
        download_url=str(payload.get("download_url") or ""),
        notice=str(payload.get("notice") or ""),
        notice_at=str(payload.get("notice_at") or ""),
        notice_mode=str(payload.get("notice_mode") or "normal"),
        paid=bool(payload.get("paid")),
        force_update=bool(payload.get("force_update")),
        free_features=tuple(feats),
    )


def fetch_app_info(timeout: float = 6.0, use_cache: bool = True) -> Optional[AppInfo]:
    """拉取软件信息；断网 / 404 / 服务器报错都返回 None（调用方照常启动）"""
    if use_cache:
        cached = _read_cache()
        if cached:
            return _parse(cached)

    url = f"{API_BASE}/api/client/app?key={APP_KEY}"
    req = urllib.request.Request(url, headers={"user-agent": _UA,
                                              "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        log.info("软件管理器不可达：%s", exc)
        return None
    if not isinstance(payload, dict) or not payload.get("ok"):
        log.info("软件管理器返回异常：%s", str(payload)[:120])
        return None
    info = _parse(payload)
    _write_cache(payload)
    return info


def register_payload(version: str = APP_VERSION) -> dict:
    """给管理端 /api/apps 用的登记内容（免费软件：paid = 0）"""
    return {
        "key": APP_KEY,
        "name": APP_NAME,
        "version": version,
        "paid": 0,
        "notice": "",
        "force_update": 0,
    }


# ---------------------------------------------------------------- 设备上报
#
# 免费软件没有卡密，管理端的「设备」列表原本只会出现付费卡激活过的机器——
# 于是打开软件后后台一台设备都看不到。这里补的就是这一环：
# 启动时 POST /api/client/activate、之后每 30 分钟 POST /api/client/verify，
# 服务端把 (app_key, 机器码) 记进 app_devices（打开次数 / 最后在线 / IP / meta）。
# 界面上一根红线也不加：不开登录窗、不要卡密、断网照常用。

#: 开源占位值（主板/BIOS 厂商偷懒时填的），一律不参与指纹
_PLACEHOLDERS = {
    "to be filled by o.e.m.", "to be filled", "default string", "none", "n/a", "na",
    "not applicable", "not specified", "unknown", "system serial number", "0",
    "00000000", "0000-0000", "invalid", "oem", "chassis serial number",
    "base board serial number",
}


def _reg(path: str, name: str) -> str:
    """读 HKLM 下的字符串值，读不到就返回空串（权限/精简系统都不该让程序挂）"""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            value, _ = winreg.QueryValueEx(key, name)
        return str(value).strip()
    except Exception:  # noqa: BLE001
        return ""


def _volume_serial(root: str = "C:\\") -> str:
    try:
        import ctypes

        serial = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial),
            None, None, None, 0)
        return f"{serial.value:08X}" if ok else ""
    except Exception:  # noqa: BLE001
        return ""


def _fingerprint_parts() -> list:
    """采集与 C# 客户端同一套硬件分量：CPU / 主板 / MachineGuid / BIOS / 卷序列号 / MAC"""
    cpu = _reg(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")
    board = _reg(r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardProduct")
    guid = _reg(r"SOFTWARE\Microsoft\Cryptography", "MachineGuid")
    bios = _reg(r"HARDWARE\DESCRIPTION\System\BIOS", "SystemSerialNumber")

    raw = [cpu, board, guid, bios, _volume_serial()]
    try:
        raw.append(f"{uuid.getnode():012X}")
    except Exception:  # noqa: BLE001
        pass

    parts = []
    for item in raw:
        v = str(item or "").strip()
        if not v or len(v) > 96:
            continue
        if v.lower() in _PLACEHOLDERS or len(set(v)) == 1:
            continue
        parts.append(v)
    return parts


def _device_file() -> str:
    try:
        from core import config as config_mod

        return os.path.join(config_mod.app_dir(), "device.json")
    except Exception:  # noqa: BLE001
        return os.path.join(os.path.expanduser("~"), ".delta_harmonica_device.json")


def machine_code() -> str:
    """32 位大写十六进制机器码；算不出来时退化成一个随机但持久的 ID。

    硬件指纹随换件变化，所以结果要落盘复用：报给管理端的机器码必须稳定，
    否则同机器会在设备列表里变成好几条。
    """
    path = _device_file()
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                saved = str((json.load(fh) or {}).get("machine") or "")
            if len(saved) >= 16:
                return saved
    except Exception:  # noqa: BLE001
        pass

    parts = _fingerprint_parts()
    if len(parts) >= 2:
        raw = "|".join(parts)
    else:
        raw = f"fallback|{uuid.getnode()}|{platform.node()}"
    code = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:32].upper()

    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"machine": code, "at": int(time.time())}, fh)
    except Exception:  # noqa: BLE001
        log.debug("机器码落盘失败", exc_info=True)
    return code


def _lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.4)
        sock.connect(("223.5.5.5", 53))      # 不发包，只是让系统选一张出口网卡
        ip = sock.getsockname()[0]
        sock.close()
        return "" if ip.startswith("169.254.") else ip
    except Exception:  # noqa: BLE001
        return ""


def client_meta() -> str:
    """上报给服务端的诊断信息（管理端日志与设备列表里能按机器排查）"""
    bits = [f"app={APP_VERSION}", f"os={platform.system()} {platform.release()}"]
    host = platform.node()
    if host:
        bits.append(f"host={host}")
    lan = _lan_ip()
    if lan:
        bits.append(f"lan={lan}")
    bits.append(f"k={APP_KEY}")
    return ";".join(bits)[:200]


@dataclass
class Verdict:
    """一次 activate/verify 的结论"""

    ok: bool = True
    code: str = ""
    msg: str = ""
    latest: str = ""
    download_url: str = ""
    notice: str = ""

    @property
    def blocked(self) -> bool:
        """要不要拦住用户：封禁 / 下架 / 强制更新过旧版本。

        网络不通、服务器 5xx、返回体看不懂——一律不算 blocked（免费软件
        不该因为服务器抖一下就开不了）。
        """
        return not self.ok and self.code in ("BANNED", "APP_DISABLED", "VERSION_MISMATCH")


def _post(path: str, body: dict, timeout: float = 6.0) -> Optional[dict]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_BASE + path, data=data, method="POST",
        headers={"user-agent": _UA, "content-type": "application/json",
                 "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        # 426（版本闸门）/ 403（封禁）这些结论也在响应体里，别当网络错误扔掉
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            log.info("设备上报 HTTP %s（非 JSON）", exc.code)
            return None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        log.info("设备上报失败（网络）：%s", exc)
        return None
    return payload if isinstance(payload, dict) else None


def check_in(source: str = "activate", timeout: float = 6.0) -> Optional[Verdict]:
    """向软件管理器报到；source = activate（启动）或 verify（心跳）。

    返回 None 表示没连上——调用方应当照常放行。
    """
    body = {"app": APP_KEY, "machine": machine_code(), "ver": APP_VERSION,
            "meta": client_meta()}
    if source == "activate":
        body["km"] = ""
    payload = _post(f"/api/client/{source}", body, timeout=timeout)
    if payload is None:
        return None

    # 版本号在三个位置都出现过，按优先级取：
    #   update.latest（服务端判定过旧时）/ latest（426 响应体）/ app.version（免费放行）
    # 之前只读顶层 latest，免费软件放行时版本藏在 app.version 里，
    # 于是「服务端改了版本号、客户端照样能用」。
    upd = payload.get("update") if isinstance(payload.get("update"), dict) else {}
    app_obj = payload.get("app") if isinstance(payload.get("app"), dict) else {}
    latest = str(payload.get("latest") or upd.get("latest")
                 or app_obj.get("version") or "").strip()
    download = str(payload.get("download_url") or upd.get("download_url") or "")

    verdict = Verdict(
        ok=bool(payload.get("ok")),
        code=str(payload.get("code") or payload.get("msg") or ""),
        msg=str(payload.get("msg") or payload.get("error") or ""),
        latest=latest,
        download_url=download,
        notice=str(payload.get("notice") or ""),
    )
    # 版本闸门不依赖服务端的 force_update 开关：只要服务端登记的版本高于
    # 本地，就按「必须更新」处理。运维只要改 apps.version，老客户端在下一次
    # 心跳（最多 30 分钟，启动时立即）就会被拦下并提示下载页。
    if verdict.ok:
        latest = verdict.latest.strip()
        if latest and _ver_tuple(latest) > _ver_tuple(APP_VERSION):
            verdict.ok = False
            verdict.code = "VERSION_MISMATCH"
            verdict.msg = f"发现新版本 {latest}，请更新后使用"
            verdict.latest = latest
            log.warning("软件管理器：本地 %s 低于服务端 %s，强制更新", APP_VERSION, latest)
    if verdict.ok:
        log.info("软件管理器：%s 放行（%s）", source, verdict.code or "OK")
    else:
        log.warning("软件管理器：%s 拒绝 code=%s msg=%s", source, verdict.code, verdict.msg)
    _store(verdict)
    return verdict


_STATE_LOCK = threading.Lock()
_LAST: Optional[Verdict] = None
_BLOCK: Optional[Verdict] = None
_STARTED = False


def _store(verdict: Verdict) -> None:
    global _LAST, _BLOCK
    with _STATE_LOCK:
        _LAST = verdict
        if verdict.blocked:
            _BLOCK = verdict


def last_verdict() -> Optional[Verdict]:
    with _STATE_LOCK:
        return _LAST


def take_block() -> Optional[Verdict]:
    """取走「需要拦住用户」的结论（只交付一次，避免反复弹窗）"""
    global _BLOCK
    with _STATE_LOCK:
        block, _BLOCK = _BLOCK, None
        return block


def is_online() -> bool:
    verdict = last_verdict()
    return bool(verdict and verdict.ok)


def _loop() -> None:
    try:
        check_in("activate")
    except Exception:  # noqa: BLE001
        log.debug("首次报到异常", exc_info=True)
    while True:
        time.sleep(HEARTBEAT_SEC)
        try:
            check_in("verify")
        except Exception:  # noqa: BLE001
            log.debug("心跳异常", exc_info=True)


def start_reporter(blocking_wait: float = 0.0) -> None:
    """启动设备上报线程（幂等）。

    blocking_wait > 0 时会先同步等这么久拿到首个结论——启动界面不等它，
    用 0（默认）即可；想「先确认再开窗」才用非 0。
    """
    global _STARTED
    with _STATE_LOCK:
        if _STARTED:
            return
        _STARTED = True
    if blocking_wait > 0:
        try:
            check_in("activate", timeout=min(blocking_wait, 8.0))
        except Exception:  # noqa: BLE001
            log.debug("首报异常", exc_info=True)
    threading.Thread(target=_loop, name="cardkey-report", daemon=True).start()
    log.info("设备上报线程已启动（%s / %ss）", APP_KEY, HEARTBEAT_SEC)
