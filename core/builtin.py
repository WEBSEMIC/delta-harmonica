"""
内置曲谱：随安装包分发的一批曲目，首次运行直接出现在曲谱库里。

为什么要有：
    之前内置的只有两三首测试谱，装完打开是空的，用户第一件事是去下载 .lua
    再转换。现在把 11 首成品谱打进包内，装完就能选曲开弹。

去重规则（很关键）：
    用户可能早就把同名的 .lua 导进库里了。这里按「文件名主干」比对，
    命中就把那条路径换成包内副本 —— 位置不变、排序不乱，也不再依赖
    C:\\Users\\...\\Downloads（换机器就断链）。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from typing import List, Tuple

from .config import AppConfig, app_dir
from .paths import scores_dir
from .score import ScoreError, load_score

log = logging.getLogger(__name__)

#: 曲谱包版本：以后加曲子就 +1，老用户下次启动会自动补进曲库
BUILTIN_VERSION = 1

#: (JSON 文件名, 展示名) —— 文件名保留来源的中文主干，便于与用户的 .lua 去重
BUILTINS: List[Tuple[str, str]] = [
    ("父亲(零帧起手版).json", "父亲（零帧起手版）"),
    ("兰亭序-（感化无名的来）.json", "兰亭序（感化无名的来）"),
    ("荒.json", "荒"),
    ("（三角洲适配）寂寞的人伤心的歌—得吃小曲.json", "寂寞的人伤心的歌 · 得吃小曲"),
    ("一路生花.json", "一路生花"),
    ("大雨还在下.json", "大雨还在下"),
    ("lemon(完整版).json", "Lemon（完整版）"),
    ("再见.json", "再见"),
    ("太阳照常升起.json", "太阳照常升起"),
    ("苦命的小曲.json", "苦命的小曲"),
    ("朋友的酒.json", "朋友的酒"),
]

_STRIP_RE = re.compile(r"[\s_\-—·、（）()\[\]【】《》]+")


def _stem_key(path: str) -> str:
    """文件名主干归一化：忽略空格、连字符、括号、书名号，统一小写"""
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    return _STRIP_RE.sub("", stem).lower()


def _user_dir() -> str:
    """曲谱的用户副本目录：%APPDATA%/DeltaHarmonica/scores"""
    path = os.path.join(app_dir(), "scores")
    os.makedirs(path, exist_ok=True)
    return path


def _publish(name: str) -> str:
    """把包内曲谱复制一份到用户数据目录，返回副本路径。

    为什么不直接引用安装目录里的文件：
      1. 重装到别的路径（或用便携版换了位置）后，旧路径全部断链，曲库一列红叉；
      2. 装在 Program Files 下，程序自己没有写权限，用户想改谱也改不了。
    副本放在 %APPDATA% 里，与安装位置彻底解耦；内容变了（升级换了谱）就覆盖。
    """
    src = os.path.join(scores_dir(), name)
    dst = os.path.join(_user_dir(), name)
    try:
        same = (os.path.isfile(dst)
                and os.path.getsize(dst) == os.path.getsize(src)
                and os.path.getmtime(dst) >= os.path.getmtime(src))
    except OSError:
        same = False
    if not same:
        try:
            shutil.copy2(src, dst)
        except OSError as exc:
            log.warning("内置曲谱复制失败，退回使用包内文件 %s：%s", name, exc)
            return src
    return dst


def builtin_scores() -> List[Tuple[str, str]]:
    """返回可用的 [(路径, 展示名)]（缺失/解析失败的跳过）；路径指向用户副本"""
    folder = scores_dir()
    out: List[Tuple[str, str]] = []
    for name, title in BUILTINS:
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        try:
            load_score(path)
        except ScoreError as exc:
            log.warning("内置曲谱解析失败，已跳过 %s：%s", name, exc)
            continue
        out.append((_publish(name), title))
    return out


def _needs_seed(cfg: AppConfig) -> bool:
    """是否需要重新播种。

    除了「曲谱包版本升级」，还要处理一种很常见的坏状态：上次装在 A 目录、
    这次装到 B 目录（或整个文件夹被移走），cfg 里记的路径已经不存在了。
    这种断链光靠版本号判断不出来——版本没变，但曲子全丢了。
    """
    if int(getattr(cfg, "builtin_version", 0) or 0) < BUILTIN_VERSION:
        return True
    known = {_stem_key(name) for name, _ in BUILTINS}
    return any(_stem_key(p) in known and not os.path.isfile(p) for p in cfg.library)


def ensure_builtin(cfg: AppConfig) -> int:
    """
    把内置曲谱补进 cfg.library（就地修改，不落盘）。

    返回本次新增的条数。版本未变且库里都在时什么都不做 ——
    用户手动删掉的内置曲目不会每次启动都复活。
    """
    if not _needs_seed(cfg):
        return 0

    entries = builtin_scores()
    if not entries:
        log.warning("没找到内置曲谱目录 %s", scores_dir())
        return 0

    # 只按「完整路径」判断是否已播种；同名但文件不同（用户自己导入的
    # .lua / 改过的谱）一律不覆盖。
    #
    # 旧实现按文件名主干替换路径：用户把自己转换的《一路生花》放进库，
    # 内置包一升级就被换成包内副本，看起来就是「我导的曲子第二天没了」。
    # 用户导入的东西优先级高于内置，这里改为跳过，不再顶掉。
    known_paths = {os.path.normcase(os.path.abspath(p)) for p in cfg.library}
    index = {_stem_key(p): i for i, p in enumerate(cfg.library)}
    added = 0
    for path, title in entries:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in known_paths:
            continue
        key = _stem_key(path)
        if key in index:
            i = index[key]
            old = cfg.library[i]
            if not os.path.isfile(old):
                # 同名的老路径已经断了（换安装目录 / 清理过），用内置副本修回来
                log.info("内置曲谱修复断链：%s -> %s", old, path)
                cfg.library[i] = path
                known_paths.add(norm)
            else:
                # 用户自己的同名曲谱还在，保留它，不再塞一份内置版
                log.info("库里已有同名曲谱，保留用户版本：%s", old)
            continue
        cfg.library.append(path)
        known_paths.add(norm)
        index[key] = len(cfg.library) - 1
        added += 1

    cfg.builtin_version = BUILTIN_VERSION
    log.info("内置曲谱：新增 %d 首（共 %d 首）", added, len(entries))
    return added
