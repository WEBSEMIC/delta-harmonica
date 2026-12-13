"""
罗技 Lua 宏 -> 引擎内部曲谱 转换器（纯静态文本解析，绝不执行任何 Lua）

设计边界（务必记住）：
    本模块只「读文件内容字符串」，用正则 + 状态机把宏脚本折叠成一条音符时间线。
    不会加载 Lua 解释器、不会调用 G HUB / LGS 的运行时、不会启动宏驱动。
    因此即使新版 G HUB 已禁用自定义 Lua 加载，解析行为完全不受影响 ——
    我们需要的只是那份 .lua 文本，而文本是可以从社区站点直接下载的。

输出格式（引擎内部标准格式）：
    [{"note_key": "z", "modifier": "none", "duration_ms": 423, "gap_ms": 0}, ...]
    note_key    : 音阶键，z x c v b n m , 之一（小写字母 / 逗号）
    modifier    : none | left_hold | right_hold | mid_hold | left_hold+mid_hold | right_hold+mid_hold
    duration_ms : 该音从按下到抬起的毫秒数（已做起音保护，>= 100）
    gap_ms      : 该音开始前的静默毫秒数（= 上一个音抬起后的 Sleep 累计；首个音为 0）

解析白名单（其余一律跳过）：
    PressKey / ReleaseKey                   音阶键按下、抬起，配对得 duration_ms
    PressMouseButton / ReleaseMouseButton   修饰键（八度 / 升半音）
    Sleep(ms) / WaitUntil(ms)               相对 / 绝对（Deck 导出式）时间推进
    ReleaseHeldInputs / ReleaseAll*         一次性抬手（闭合当前音 + 清修饰键）
    PressAndReleaseKey(...)                 单击 -> 极短音符
    PressAndReleaseMouseButton(...)         瞬时修饰键，忽略
    跳过：OnEvent 框架、EnablePrimaryMouseButtonEvents、IsKeyLockOn、MoveMouseTo、
    OutputLogMessage、math.random、GetRunningTime …

两代写法都能吃：
    1) 传统线性宏：PressKey("a") -> Sleep(120) -> ReleaseKey("a") -> Sleep(30)
    2) Deck 导出式：activeModifiers = {1} -> activeKey = "b" -> PressKey(activeKey)
       -> WaitUntil(864) -> ReleaseHeldInputs()（用绝对毫秒时间戳对齐节拍）
"""

from __future__ import annotations

import bisect
import json
import logging
import os
import random
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import keymap

log = logging.getLogger(__name__)

__all__ = [
    "LuaConvertError",
    "ConversionResult",
    "parse_lua_to_score",
    "convert",
    "convert_file",
    "read_lua_text",
    "fingering_pitch",
    "mods_to_keymap",
    "MOD_NONE",
    "MOD_LEFT",
    "MOD_RIGHT",
    "MOD_MID",
]

# ---------------------------------------------------------------------------
# 常量区
# ---------------------------------------------------------------------------

#: 修饰键输出名（与需求文档 / 引擎 JSON 对齐）
MOD_NONE = "none"
MOD_LEFT = "left_hold"    # 鼠标左键按住 = 降八度
MOD_RIGHT = "right_hold"  # 鼠标右键按住 = 升八度
MOD_MID = "mid_hold"      # 鼠标中键按住 = 升半音

#: 语义 -> 输出名
_SEM_TO_NAME = {"low": MOD_LEFT, "high": MOD_RIGHT, "sharp": MOD_MID}
#: 语义 -> keymap 修饰键 token（交给引擎真正按下的物理键）
_SEM_TO_TOKEN = {"low": keymap.MOD_LOW, "high": keymap.MOD_HIGH, "sharp": keymap.MOD_SHARP}

#: 默认「鼠标键编号 -> 语义」。按游戏实测协议：1 左(降八度) / 2 右(升八度) / 3 中(升半音)。
#: 部分社区脚本会在文件头用注释另行声明（如 "L=1 (low), M=2 (semitone), R=3 (high)"），
#: 此时以文件自身声明为准，避免把整首曲子的八度弹反。
DEFAULT_BUTTON_MAP: Dict[int, str] = {1: "low", 2: "high", 3: "sharp"}

#: 游戏口琴约 0.25s 才到六成音量，短于此值的音符听不清 -> 强制抬升
MIN_DURATION_MS = 100
#: PressAndReleaseKey 单击的等效时长（随后会被起音保护抬到 100）
SHORT_TAP_MS = 60
#: 间隙随机抖动区间（模拟人手）
JITTER_MIN_MS = 5
JITTER_MAX_MS = 15
#: 单文件最多输出音符数，防止畸形文件把内存打爆
MAX_NOTES = 8000
#: 变速倍数合法区间
SPEED_MIN, SPEED_MAX = 0.25, 4.0

#: 音阶键归一化：字母行 + 数字行 + 若干别名 -> 引擎 note_key
_KEY_ALIASES: Dict[str, str] = {
    "z": "Z", "x": "X", "c": "C", "v": "V", "b": "B", "n": "N", "m": "M",
    "1": "Z", "2": "X", "3": "C", "4": "V", "5": "B", "6": "N", "7": "M",
    ",": ",", "comma": ",", "commakey": ",", "i": ",", "high1": ",",
}

#: 白名单函数 -> 内部动作
_FUNCS: Dict[str, str] = {
    "presskey": "press_key",
    "releasekey": "release_key",
    "pressmousebutton": "press_mouse",
    "releasemousebutton": "release_mouse",
    "pressandreleasekey": "tap_key",
    "pressandreleasemousebutton": "tap_mouse",
    "sleep": "sleep",
    "waituntil": "wait_until",
    "releaseheldinputs": "release_all",
    "releaseall": "release_all",
    "releaseallkeys": "release_all",
    "releaseallmousebuttons": "release_mods",
}

#: 单条正则同时捕获「函数调用」与「字符串 / 表 / 数字赋值」。
#: 参数部分用 [^()]* 拒绝跨括号，天然跳过 Sleep(math.min(...)) 这类内层调用。
_TOKEN_RE = re.compile(
    r"(?P<call>(?P<fn>[A-Za-z_]\w*)\s*\((?P<args>[^()]*)\))"
    r"|(?P<assign>(?P<var>[A-Za-z_]\w*)\s*=\s*(?P<val>\"(?:[^\"]*)\"|'(?:[^\']*)'|\{[^{}]*\}|\d+))"
)

#: 文件头修饰键声明：L=1 (low) / M=2 (semitone) / R=3 (high)
_COMMENT_LINE_RE = re.compile(r"(?m)^[ \t]*--[^\n]*")
_DECL_MOD_RE = re.compile(
    r"\b([LMR])\s*=\s*(\d{1,2})\s*(?:[\(\[]\s*([^\)\]]{0,24})[\)\]])?",
    re.IGNORECASE,
)

#: 曲谱名声明：-- Score: 父亲(零帧起手版) | 204 notes | 68 BPM
_NAME_RE = re.compile(r"(?m)^[ \t]*--+[ \t]*(?:Score|Song|Title|曲谱|谱名|歌曲)[ \t]*[:：][ \t]*(.+?)[ \t]*(?:\||$)")
_BPM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*BPM", re.IGNORECASE)
#: 文件头声明的音符数（用于交叉校验，作者手写可能不准）
_COUNT_RE = re.compile(r"(\d{1,5})\s+notes?\b", re.IGNORECASE)

#: 逐音注释（简谱提示）：-- 02: L+5, 0.5 beat(s)
_HINT_RE = re.compile(r"(?m)^[ \t]*--+[ \t]*(\d{1,4})[ \t]*[:：][ \t]*([^,\n]+)")


class LuaConvertError(Exception):
    """转换失败（携带人类可读原因，可直接展示到 GUI）"""


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass
class _RawNote:
    """折叠阶段产出的原始音符（毫秒，未做保护 / 抖动 / 变速）"""

    key: str
    sem: Set[str]                 # 修饰键语义集合 {"low","high","sharp"}
    start: float
    end: float
    line: int
    hint: str = ""

    @property
    def dur(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class ConversionResult:
    """转换结果（records 即对外标准格式，其余字段供 GUI 预览与日志使用）"""

    records: List[dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    # 与 records 一一对应的辅助信息（预览表格用）
    keys: List[str] = field(default_factory=list)
    sem_mods: List[Tuple[str, ...]] = field(default_factory=list)
    pitches: List[Optional[int]] = field(default_factory=list)
    hints: List[str] = field(default_factory=list)
    # 元信息
    name: str = ""
    bpm: Optional[float] = None
    speed: float = 1.0
    button_map: Dict[int, str] = field(default_factory=lambda: dict(DEFAULT_BUTTON_MAP))
    scanned_presses: int = 0
    total_ms: float = 0.0

    # -- 便捷属性 -------------------------------------------------------
    @property
    def note_count(self) -> int:
        return len(self.records)

    @property
    def ok(self) -> bool:
        return bool(self.records)

    def summary(self) -> str:
        bpm = f"{self.bpm:g} BPM · " if self.bpm else ""
        return f"{self.name or '未命名'} · Lua · {bpm}{self.note_count} 音符 · {self.total_ms / 1000:.1f}s"

    def button_map_text(self) -> str:
        """把当前生效的鼠标键映射写成一行中文，便于人工核对"""
        rev = {v: k for k, v in self.button_map.items()}
        parts = []
        for sem, label in (("low", "降八度"), ("high", "升八度"), ("sharp", "升半音")):
            if sem in rev:
                parts.append(f"键{rev[sem]}={label}")
        return " / ".join(parts)

    def to_json(self, indent: int = 2) -> str:
        """导出标准 JSON（就是 records 本身）"""
        return json.dumps(self.records, ensure_ascii=False, indent=indent)

    def timed_notes(self) -> List[Tuple[float, float, Optional[int], str, Tuple[str, ...]]]:
        """
        转成引擎 Note 需要的 (起始秒, 时值秒, MIDI 音高, note_key, 修饰键 token 元组)
        时间轴按 gap/duration 顺次累加，与 player 的 ev.t 语义一致。
        """
        out: List[Tuple[float, float, Optional[int], str, Tuple[str, ...]]] = []
        t = 0.0
        for idx, rec in enumerate(self.records):
            t += max(0, int(rec["gap_ms"])) / 1000.0
            out.append((
                round(t, 4),
                rec["duration_ms"] / 1000.0,
                self.pitches[idx] if idx < len(self.pitches) else None,
                self.keys[idx] if idx < len(self.keys) else rec["note_key"].lower(),
                mods_to_keymap(self.sem_mods[idx] if idx < len(self.sem_mods) else ()),
            ))
            t += rec["duration_ms"] / 1000.0
        return out


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _split_args(raw: str) -> List[str]:
    """按逗号切分参数，忽略引号内的逗号"""
    out: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    for ch in raw:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail or out:
        out.append(tail)
    return out


def _literal_str(tok: str) -> Optional[str]:
    """取出字符串字面量内容，非字符串返回 None"""
    tok = tok.strip()
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
        return tok[1:-1].replace('\\"', '"').replace("\\'", "'")
    return None


def _literal_int(tok: str) -> Optional[int]:
    """取出整数字面量，非整数返回 None（math.min(...) 之类会落到这里）"""
    tok = tok.strip()
    if re.fullmatch(r"-?\d+", tok):
        try:
            return int(tok)
        except ValueError:
            return None
    return None


def _literal_table_ints(tok: str) -> Optional[List[int]]:
    """解析 {1} / {1,3} / {} 这种纯整数表，非此形态返回 None"""
    tok = tok.strip()
    if not (tok.startswith("{") and tok.endswith("}")):
        return None
    inner = tok[1:-1].strip()
    if not inner:
        return []
    items = [x.strip() for x in inner.split(",") if x.strip()]
    values = []
    for item in items:
        v = _literal_int(item)
        if v is None:
            return None
        values.append(v)
    return values


def _normalize_key(raw: str) -> Optional[str]:
    """键名归一化：字母行 / 数字行 / comma 别名 -> 引擎 note_key；无法识别返回 None"""
    if not raw:
        return None
    s = raw.strip().strip("\"'").strip().lower()
    if not s:
        return None
    return _KEY_ALIASES.get(s)


def fingering_pitch(key: str, sem: Sequence[str]) -> Optional[int]:
    """由 note_key + 修饰键语义反推 MIDI 音高（供预览表格显示音名）"""
    octave = 0
    sharp = False
    for m in sem:
        if m == "low":
            octave -= 1
        elif m == "high":
            octave += 1
        elif m == "sharp":
            sharp = True
    try:
        if key == keymap.HIGH_KEY:
            pitch = keymap._high_pitch(octave)          # noqa: SLF001 - 同包内部工具
        else:
            pitch = keymap._white_pitch(keymap.SCALE_KEYS.index(key), octave)  # noqa: SLF001
    except (ValueError, IndexError):
        return None
    return pitch + (1 if sharp else 0)


def mods_to_keymap(sem: Sequence[str]) -> Tuple[str, ...]:
    """语义修饰键 -> keymap 修饰键 token（顺序：八度键在前，升半音在后）"""
    out: List[str] = []
    for m in ("low", "high"):
        if m in sem:
            out.append(_SEM_TO_TOKEN[m])
    if "sharp" in sem:
        out.append(_SEM_TO_TOKEN["sharp"])
    return tuple(out)


def _fold_mod_semantics(sem: Set[str]) -> Tuple[str, ...]:
    """把修饰键集合折叠成输出顺序；左右键同按 -> 回中央音区，八度互相抵消"""
    octave = ""
    if "low" in sem and "high" not in sem:
        octave = "low"
    elif "high" in sem and "low" not in sem:
        octave = "high"
    out = (octave,) if octave else ()
    if "sharp" in sem:
        out += ("sharp",)
    return out


def _mod_str(sem: Sequence[str]) -> str:
    if not sem:
        return MOD_NONE
    return "+".join(_SEM_TO_NAME[m] for m in sem)


# ---------------------------------------------------------------------------
# 文件读取
# ---------------------------------------------------------------------------


def read_lua_text(path: str) -> str:
    """
    读取 .lua 文本。社区站点导出的文件编码不统一（UTF-8 / UTF-8-BOM / GBK），
    依次尝试，最后用 latin-1 兜底（保证不抛 UnicodeDecodeError）。
    """
    if not os.path.isfile(path):
        raise LuaConvertError(f"文件不存在：{path}")
    for enc in ("utf-8-sig", "utf-8", "gbk", "cp936", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
        except OSError as exc:
            raise LuaConvertError(f"文件读取失败：{exc}") from exc
    raise LuaConvertError("文件编码无法识别")


# ---------------------------------------------------------------------------
# 元信息
# ---------------------------------------------------------------------------


def _label_semantic(label: str, letter: str) -> Optional[str]:
    """把文件头声明里的文字/字母翻译成修饰键语义"""
    text = (label or "").strip().lower()
    if text:
        if any(k in text for k in ("半", "semi", "sharp", "half", "升半")):
            return "sharp"
        if any(k in text for k in ("降", "low", "down", "flat")):
            return "low"
        if any(k in text for k in ("升", "high", "up")):
            return "high"
    letter = letter.upper()
    if letter == "L":
        return "low"
    if letter == "R":
        return "high"
    if letter == "M":
        return "sharp"
    return None


def _detect_button_map(text: str) -> Tuple[Dict[int, str], List[str]]:
    """
    识别文件头里的修饰键声明（作者自定义鼠标键编号时必读）。
    例：-- Harmonica modifiers: L=1 (low), M=2 (semitone), R=3 (high)
    没有声明则回落到游戏实测协议默认映射。
    """
    warns: List[str] = []
    mapping = dict(DEFAULT_BUTTON_MAP)
    found: Dict[int, str] = {}
    # 只在注释行里找声明，避免把代码里的 "local R=3" 之类误当映射
    for cm in _COMMENT_LINE_RE.finditer(text):
        for m in _DECL_MOD_RE.finditer(cm.group(0)):
            letter, num, label = m.group(1), int(m.group(2)), m.group(3) or ""
            if num < 1 or num > 8:
                continue
            sem = _label_semantic(label, letter)
            if sem is None:
                continue
            if num in found and found[num] != sem:
                warns.append(f"文件头修饰键声明冲突：键{num} 同时被声明为 {found[num]} 与 {sem}，沿用前者")
                continue
            found[num] = sem
    if len(found) >= 2:
        # 同一语义被多个编号声明时只保留第一个，避免左右八度互相抵消
        seen: Dict[str, int] = {}
        cleaned: Dict[int, str] = {}
        for num in sorted(found):
            sem = found[num]
            if sem in seen:
                warns.append(f"文件头修饰键声明重复：键{num} 与 键{seen[sem]} 同为 {sem}，忽略键{num}")
                continue
            seen[sem] = num
            cleaned[num] = sem
        mapping.update(cleaned)
        changed = {k: v for k, v in cleaned.items() if DEFAULT_BUTTON_MAP.get(k) != v}
        if changed:
            detail = "，".join(f"键{k}={v}" for k, v in sorted(changed.items()))
            warns.append(f"按文件头声明修正修饰键映射（{detail}），与默认协议不同")
    return mapping, warns


def _build_line_starts(text: str) -> List[int]:
    """每一行起点的字符下标，配合 bisect 做 O(log n) 的行号换算"""
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def _detect_meta(text: str, path: str = "",
                 line_starts: Optional[List[int]] = None
                 ) -> Tuple[str, Optional[float], List[str], List[Tuple[int, str]], Optional[int]]:
    """提取曲谱名、BPM、逐音简谱注释与文件头声明的音符数（都只是辅助信息，缺失不影响解析）"""
    warns: List[str] = []
    name = ""
    m = _NAME_RE.search(text)
    if m:
        name = m.group(1).strip()
    if not name and path:
        name = os.path.splitext(os.path.basename(path))[0]
    bpm = None
    mb = _BPM_RE.search(text[:4000])
    if mb:
        try:
            bpm = float(mb.group(1))
        except ValueError:
            bpm = None
    expected = None
    mc = _COUNT_RE.search(text[:4000])
    if mc:
        try:
            expected = int(mc.group(1))
        except ValueError:
            expected = None
    starts = line_starts if line_starts is not None else _build_line_starts(text)
    hints: List[Tuple[int, str]] = []
    for hm in _HINT_RE.finditer(text):
        line_no = bisect.bisect_right(starts, hm.start())
        hints.append((line_no, hm.group(2).strip()))
    return name, bpm, warns, hints, expected


# ---------------------------------------------------------------------------
# 核心：折叠
# ---------------------------------------------------------------------------


def convert(
    lua_text: str,
    speed: float = 1.0,
    *,
    seed: Optional[int] = None,
    jitter: bool = True,
    button_map: Optional[Dict[int, str]] = None,
    min_duration_ms: int = MIN_DURATION_MS,
    name_hint: str = "",
) -> ConversionResult:
    """
    把 Lua 宏文本折叠成音符序列（不抛异常，问题写进 warnings / errors）。

    参数：
        lua_text       : 宏文件全文
        speed          : 速率倍数，>1 更快。对 duration_ms 与 gap_ms 同步乘算（变速不变调）
        seed           : 抖动随机种子（测试用，保证可复现）
        jitter         : 是否在 gap_ms 上叠加 5~15ms 随机抖动
        button_map     : 鼠标键编号 -> 语义，默认按文件头声明或游戏实测协议
        min_duration_ms: 起音保护下限
        name_hint      : 文件名为空时的兜底曲谱名
    """
    if not isinstance(lua_text, str) or not lua_text.strip():
        raise LuaConvertError("宏文件内容为空")

    text = lua_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    speed = _clamp_speed(speed)

    line_starts = _build_line_starts(text)
    name, bpm, meta_warns, hints, expected = _detect_meta(text, name_hint, line_starts)
    map_auto, map_warns = _detect_button_map(text)
    if button_map:
        map_auto.update({int(k): str(v) for k, v in button_map.items()})
    result = ConversionResult(
        name=name or name_hint,
        bpm=bpm,
        speed=speed,
        button_map=map_auto,
    )
    result.warnings.extend(meta_warns)
    result.warnings.extend(map_warns)
    if bpm:
        beat_ms = 60000.0 / bpm
        result.warnings.append(f"文件声明 {bpm:g} BPM（1 拍 ≈ {beat_ms:.0f}ms）；实际时序仍以脚本内 Sleep/WaitUntil 为准")

    # ---- 逐 token 扫描 -------------------------------------------------
    hint_lines = [h[0] for h in hints]
    hint_text = [h[1] for h in hints]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(line_starts, pos)

    def hint_near(line_no: int) -> str:
        idx = bisect.bisect_right(hint_lines, line_no) - 1
        if idx >= 0 and line_no - hint_lines[idx] <= 60:
            return hint_text[idx]
        return ""

    def resolve_key_arg(tok: str) -> Optional[str]:
        """
        解析 PressKey 的参数：既支持字面量 PressKey("z")，也支持
        activeKey = "z" 之后的 PressKey(activeKey)（Deck 导出式写法）。
        """
        s = _literal_str(tok)
        if s is None and re.fullmatch(r"[A-Za-z_]\w*", tok.strip() or ""):
            s = str_vars.get(tok.strip())
        return _normalize_key(s) if s is not None else None

    cursor = 0.0                     # 当前「脚本时间」游标（毫秒）
    sem: Set[str] = set()            # 当前按住的修饰键语义
    str_vars: Dict[str, str] = {}    # activeKey = "z" 这类字符串变量
    open_note: Optional[_RawNote] = None
    notes: List[_RawNote] = []
    scanned = 0
    chord_reported = 0
    dynamic_mouse = 0
    tap_mouse = 0

    for m in _TOKEN_RE.finditer(text):
        if m.group("assign"):
            var, val = m.group("var"), m.group("val")
            s = _literal_str(val)
            if s is not None:
                str_vars[var] = s
            else:
                table = _literal_table_ints(val)
                if table is not None and "modifier" in var.lower():
                    # activeModifiers = {1,3} 这种「表赋值」是 Deck 导出式的修饰键声明，
                    # 后续 PressMouseButton(activeModifiers[index]) 是动态下标，静态解析不到，
                    # 所以在这里直接吸收表内容。
                    sem = set()
                    for num in table:
                        target = map_auto.get(int(num))
                        if target:
                            sem.add(target)
                        else:
                            result.warnings.append(f"第 {line_of(m.start())} 行：未知鼠标键编号 {num}，已忽略")
            continue

        fn = (m.group("fn") or "").lower()
        action = _FUNCS.get(fn)
        if action is None:
            continue  # 白名单之外，整段跳过（OnEvent / OutputLogMessage / math.random ...）
        args = _split_args(m.group("args") or "")
        first = args[0] if args else ""
        line_no = line_of(m.start())

        # --- 音阶键按下 ---------------------------------------------
        if action == "press_key":
            scanned += 1
            keys = [resolve_key_arg(x) for x in args]
            valid = [k for k in keys if k]
            if not valid:
                result.errors.append(f"第 {line_no} 行：PressKey({first}) 不是口琴音阶键，已跳过")
                continue
            if len(valid) > 1:
                chord_reported += 1
                if chord_reported <= 5:
                    result.warnings.append(
                        f"第 {line_no} 行：检测到和弦（{', '.join(args)}），口琴为单音乐器，已丢弃非首音"
                    )
                elif chord_reported == 6:
                    result.warnings.append("检测到更多和弦，同类提示已合并（详见转换日志）")
            key = valid[0]

            if open_note is not None:
                # 上一个音没等到 ReleaseKey 就来了新音：按当前游标闭合并记账
                open_note.end = max(open_note.end, cursor)
                notes.append(open_note)
                result.warnings.append(
                    f"第 {open_note.line} 行：PressKey 缺少配对 ReleaseKey，已按下一音起点闭合"
                )
            open_note = _RawNote(key=key, sem=set(sem), start=cursor, end=cursor, line=line_no,
                                 hint=hint_near(line_no))

        # --- 音阶键抬起 ---------------------------------------------
        elif action == "release_key":
            if open_note is None:
                continue
            open_note.end = max(open_note.end, cursor)
            notes.append(open_note)
            open_note = None

        # --- 修饰键按下 / 抬起 ---------------------------------------
        elif action == "press_mouse":
            num = _literal_int(first)
            if num is None:
                dynamic_mouse += 1          # PressMouseButton(activeModifiers[index]) — 已由表赋值吸收
                continue
            target = map_auto.get(num)
            if target:
                sem.add(target)
            else:
                result.warnings.append(f"第 {line_no} 行：未知鼠标键编号 {num}，已忽略")

        elif action == "release_mouse":
            num = _literal_int(first)
            if num is None:
                continue
            target = map_auto.get(num)
            if target:
                sem.discard(target)

        elif action == "release_mods":
            sem.clear()

        # --- 一次性抬手 ---------------------------------------------
        elif action == "release_all":
            if open_note is not None:
                open_note.end = max(open_note.end, cursor)
                notes.append(open_note)
                open_note = None
            sem.clear()

        # --- 单击键 -> 极短音符 --------------------------------------
        elif action == "tap_key":
            scanned += 1
            keys = [resolve_key_arg(x) for x in args]
            valid = [k for k in keys if k]
            if not valid:
                result.errors.append(f"第 {line_no} 行：PressAndReleaseKey({first}) 不是口琴音阶键，已跳过")
                continue
            if len(valid) > 1:
                chord_reported += 1
                if chord_reported <= 5:
                    result.warnings.append(f"第 {line_no} 行：单击和弦，已丢弃非首音")
            if open_note is not None:
                open_note.end = max(open_note.end, cursor)
                notes.append(open_note)
                open_note = None
            notes.append(_RawNote(key=valid[0], sem=set(sem), start=cursor, end=cursor + SHORT_TAP_MS,
                                  line=line_no, hint=hint_near(line_no)))
            result.warnings.append(f"第 {line_no} 行：PressAndReleaseKey 视为极短音（{SHORT_TAP_MS}ms，受起音保护抬升）")

        elif action == "tap_mouse":
            tap_mouse += 1   # 瞬时修饰键，变调需要持续按住，直接忽略

        # --- 时间推进 -----------------------------------------------
        elif action == "sleep":
            ms = _literal_int(first)
            if ms is None:
                continue     # Sleep(math.min(remaining, 10)) 这类轮询，不计入时间
            cursor += max(0, ms)

        elif action == "wait_until":
            ms = _literal_int(first)
            if ms is None:
                continue
            target = max(cursor, float(ms))
            if open_note is not None:
                open_note.end = max(open_note.end, target)
                notes.append(open_note)
                open_note = None
            cursor = target

    # ---- 收尾：未闭合的最后一个音 ---------------------------------
    if open_note is not None:
        result.errors.append(
            f"第 {open_note.line} 行：PressKey({open_note.key}) 找不到配对的 ReleaseKey，已丢弃该音"
        )
        open_note = None

    result.scanned_presses = scanned
    if dynamic_mouse:
        result.warnings.append(
            f"检测到 {dynamic_mouse} 处动态鼠标键调用（形如 PressMouseButton(activeModifiers[i])），"
            "已由前的表赋值 activeModifiers = {…} 静态吸收"
        )
    if tap_mouse:
        result.warnings.append(f"忽略 {tap_mouse} 处 PressAndReleaseMouseButton（瞬时修饰键无法完成变调）")

    # ---- 组装：间隙 / 变速 / 起音保护 / 抖动 -----------------------
    notes.sort(key=lambda n: (n.start, n.line))
    kept: List[_RawNote] = []
    for n in notes:
        if n.dur <= 0:
            result.errors.append(f"第 {n.line} 行：音符时长为 0（按下即抬起），已丢弃")
            continue
        kept.append(n)
    kept = kept[:MAX_NOTES]
    if len(notes) > MAX_NOTES:
        result.warnings.append(f"音符过多（{len(notes)}），已截断为前 {MAX_NOTES} 个")

    rng = random.Random(seed) if seed is not None else random.Random()

    prev_end: Optional[float] = None
    for n in kept:
        gap_raw = 0.0 if prev_end is None else max(0.0, n.start - prev_end)
        prev_end = n.end

        dur = n.dur / speed
        if dur < min_duration_ms:
            dur = float(min_duration_ms)
        gap = gap_raw / speed
        if jitter and gap > 0:
            gap += rng.uniform(JITTER_MIN_MS, JITTER_MAX_MS)
        gap = max(0.0, gap)

        folded = _fold_mod_semantics(n.sem)
        result.records.append({
            "note_key": n.key.lower() if n.key != keymap.HIGH_KEY else ",",
            "modifier": _mod_str(folded),
            "duration_ms": int(round(dur)),
            "gap_ms": int(round(gap)),
        })
        result.keys.append(n.key)
        result.sem_mods.append(folded)
        result.pitches.append(fingering_pitch(n.key, folded))
        result.hints.append(n.hint)

    if result.records:
        result.total_ms = sum(r["duration_ms"] + r["gap_ms"] for r in result.records)
        if jitter:
            result.warnings.append(
                f"已叠加 {JITTER_MIN_MS}~{JITTER_MAX_MS}ms 节奏抖动（seed={seed if seed is not None else '随机'}）"
            )
        if any(r["duration_ms"] == min_duration_ms for r in result.records):
            result.warnings.append(f"部分短音已按起音保护抬升至 {min_duration_ms}ms，避免听不清")
        if expected and abs(expected - len(result.records)) > 1:
            result.warnings.append(
                f"文件头自述 {expected} 个音符，实际解析出 {len(result.records)} 个，请对照简谱核对"
            )
    else:
        result.errors.append("未识别到有效口琴按键，可能为非口琴宏或格式过复杂")
    return result


def _clamp_speed(speed: float) -> float:
    try:
        s = float(speed)
    except (TypeError, ValueError):
        return 1.0
    if s <= 0:
        return 1.0
    return min(SPEED_MAX, max(SPEED_MIN, s))


# ---------------------------------------------------------------------------
# 对外主接口
# ---------------------------------------------------------------------------


def parse_lua_to_score(
    lua_text: str,
    speed: float = 1.0,
    *,
    seed: Optional[int] = None,
    jitter: bool = True,
    button_map: Optional[Dict[int, str]] = None,
) -> List[dict]:
    """
    主函数：Lua 宏文本 -> 引擎内部标准音符序列。

    返回 [{"note_key", "modifier", "duration_ms", "gap_ms"}, ...]。
    解析不到任何音符时抛 LuaConvertError（GUI 据此弹「未识别到有效口琴按键」）。
    需要 warnings / 简谱对照等辅助信息时改用 convert()。
    """
    res = convert(lua_text, speed=speed, seed=seed, jitter=jitter, button_map=button_map)
    if not res.records:
        raise LuaConvertError(res.errors[-1] if res.errors else "未识别到有效口琴按键，可能为非口琴宏或格式过复杂")
    return res.records


def convert_file(
    path: str,
    speed: float = 1.0,
    *,
    seed: Optional[int] = None,
    jitter: bool = True,
) -> ConversionResult:
    """从磁盘文件转换（自动处理编码），不抛解析异常，问题写在结果里"""
    text = read_lua_text(path)
    res = convert(text, speed=speed, seed=seed, jitter=jitter, name_hint=path)
    if not res.name:
        res.name = os.path.splitext(os.path.basename(path))[0]
    return res
