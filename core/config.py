"""
状态持久化（纯逻辑，不依赖 Qt）

存储位置：%APPDATA%/DeltaHarmonica/config.json
（即 C:\\Users\\<用户>\\AppData\\Roaming\\DeltaHarmonica\\config.json）

所有配置项都做了容错：字段缺失/类型错误/文件损坏时回退默认值，不会让程序起不来。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List

log = logging.getLogger(__name__)

APP_NAME = "DeltaHarmonica"
DEFAULT_RATE = 1.0
RATE_MIN, RATE_MAX = 0.5, 2.0


def app_dir() -> str:
    """返回 %APPDATA%/DeltaHarmonica，不存在则创建"""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def config_path() -> str:
    return os.path.join(app_dir(), "config.json")


def log_dir() -> str:
    path = os.path.join(app_dir(), "logs")
    os.makedirs(path, exist_ok=True)
    return path


@dataclass
class AppConfig:
    """全部可持久化设置"""

    # 演奏
    rate: float = DEFAULT_RATE              # 播放速率 0.5 ~ 2.0
    hold_ratio: float = 0.92                # 音符实际按住时长比例（留气口）
    hold_cap: float = 2.5                   # 单音最长按住秒数，防止长音卡键
    jitter_min_ms: int = 5                  # 音符间随机延迟下限（毫秒）
    jitter_max_ms: int = 15                 # 音符间随机延迟上限（毫秒）

    # 控制台
    fx: int = 20                            # 距离屏幕左边缘像素
    fy: int = 20                            # 距离屏幕上边缘像素
    pause_on_hide: bool = True              # 老板键隐藏控制台时是否暂停
    auto_hide_on_play: bool = True          # 演奏时自动收起控制台，停/暂停/播完弹回
    auto_hide_delay_ms: int = 900           # 开弹后多久收起控制台（毫秒，200~5000）
    floating_opacity: int = 100             # 控制台不透明度 55~100

    # 外观
    theme: str = "light"                    # 只保留亮色；旧配置里的 dark 会在 clamp 时收回

    # 引擎
    backend: str = "auto"                   # auto / interception / vgamepad / null
    auto_fold: bool = True                  # 超音域音符自动八度折叠

    # 驱动引导
    driver_prompt_shown: bool = False       # 首次启动的驱动引导只弹一次

    # 曲谱库
    library: List[str] = field(default_factory=list)
    current_score: str = ""
    builtin_version: int = 0                # 内置曲谱包版本，用于升级时补齐新曲目

    # 全局热键（字符串格式，如 "Ctrl+Alt+P"；鼠标侧键写作 "Mouse4"/"Mouse5"）
    hotkey_toggle: str = "Ctrl+Alt+P"
    hotkey_stop: str = "Ctrl+Alt+S"
    hotkey_boss: str = "Ctrl+Alt+H"          # 老板键：隐藏 / 显示控制台（可同时暂停）
    hotkey_panic: str = "Ctrl+Alt+Q"

    # ------------------------------------------------------------------
    def clamp(self) -> "AppConfig":
        """把数值收敛到合法区间，防止脏配置导致 UI 或引擎异常"""
        self.rate = min(RATE_MAX, max(RATE_MIN, float(self.rate or DEFAULT_RATE)))
        self.hold_ratio = min(1.0, max(0.2, float(self.hold_ratio or 0.92)))
        self.hold_cap = min(10.0, max(0.2, float(self.hold_cap or 2.5)))
        self.jitter_min_ms = int(min(50, max(0, int(self.jitter_min_ms))))
        self.jitter_max_ms = int(min(80, max(self.jitter_min_ms, int(self.jitter_max_ms))))
        self.fx = int(max(-2000, min(8000, int(self.fx))))
        self.fy = int(max(-2000, min(8000, int(self.fy))))
        self.floating_opacity = int(max(55, min(100, int(self.floating_opacity))))
        try:
            self.auto_hide_delay_ms = int(min(5000, max(200, int(self.auto_hide_delay_ms))))
        except (TypeError, ValueError):
            self.auto_hide_delay_ms = 900
        if self.backend not in ("auto", "interception", "vgamepad", "null"):
            self.backend = "auto"
        if self.theme not in ("light",):
            self.theme = "light"
        if not isinstance(self.library, list):
            self.library = []
        self.library = [str(p) for p in self.library if isinstance(p, str) and p]
        try:
            self.builtin_version = max(0, int(self.builtin_version or 0))
        except (TypeError, ValueError):
            self.builtin_version = 0
        return self

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_FIELD_NAMES = {f.name for f in fields(AppConfig)}

#: 已废弃的旧配置字段：加载时丢弃，并把清理后的配置回写一次
_LEGACY_FIELDS = frozenset({"hotkey_console"})


def load_config(path: str | None = None) -> AppConfig:
    """读取配置；任何异常都回退默认值并记录日志"""
    path = path or config_path()
    cfg = AppConfig()
    if not os.path.isfile(path):
        return cfg.clamp()
    legacy_found = False
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("配置根节点必须是对象")
        for key, value in data.items():
            if key in _LEGACY_FIELDS:
                legacy_found = True
                continue
            if key in _FIELD_NAMES:
                try:
                    setattr(cfg, key, value)
                except Exception:  # noqa: BLE001
                    log.warning("配置项 %s 赋值失败，使用默认值", key)
    except Exception as exc:  # noqa: BLE001
        log.exception("读取配置失败，使用默认值：%s", exc)
        return cfg.clamp()
    cfg = cfg.clamp()
    if legacy_found:
        try:
            save_config(cfg, path)
            log.info("已清理废弃配置项并回写：%s", path)
        except Exception:  # noqa: BLE001
            log.warning("清理废弃配置项失败（不影响本次运行）", exc_info=True)
    return cfg


def save_config(cfg: AppConfig, path: str | None = None) -> None:
    """原子写入配置（先写临时文件再替换），避免掉电写坏文件"""
    path = path or config_path()
    cfg.clamp()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="cfg-", suffix=".json", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg.to_dict(), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        log.exception("保存配置失败：%s", exc)
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise
