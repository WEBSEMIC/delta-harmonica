"""
口琴键位映射层（纯逻辑，不依赖 Qt / 不依赖任何输入驱动）

游戏内「守夜人」口琴的物理协议：
    音阶  1-7 (do-si)  ->  Z X C V B N M      无修饰 = 中音区(以 Z = C4 为基准)
    i     高音 1       ->  , (逗号)            无修饰 = C5
    修饰键（鼠标）:
        按住鼠标左键(LMB) = 降八度
        按住鼠标右键(RMB) = 升八度
        按住鼠标中键(MMB) = 升半音

由此可覆盖 C4(60) ~ C#6(85) 共 26 个半音：
    - 白键：按音区选择八度修饰键（0 / +1 / -1）
    - 黑键：白键 + MMB(升半音)，必要时再叠加八度修饰键
本模块负责把任意 MIDI 音高解析为「一个音阶键 + 若干修饰键」的指法。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# 常量区
# ---------------------------------------------------------------------------

#: 七个音阶键（do ~ si 对应的物理按键 token，使用 US 布局字符）
SCALE_KEYS: Tuple[str, ...] = ("Z", "X", "C", "V", "B", "N", "M")

#: 高音 1 的物理按键
HIGH_KEY: str = ","

#: 音阶键对应的展示文案
KEY_LABELS = {
    "Z": "Z(do)",
    "X": "X(re)",
    "C": "C(mi)",
    "V": "V(fa)",
    "B": "B(sol)",
    "N": "N(la)",
    "M": "M(si)",
    ",": ",(高音do)",
}

#: 修饰键 token（顺序即为按下顺序：八度键先行，升半音后补）
MOD_LOW = "LMB"    # 降八度
MOD_HIGH = "RMB"   # 升八度
MOD_SHARP = "MMB"  # 升半音
ALL_MODS: Tuple[str, ...] = (MOD_LOW, MOD_HIGH, MOD_SHARP)

MOD_LABELS = {MOD_LOW: "鼠标左键(降八度)", MOD_HIGH: "鼠标右键(升八度)", MOD_SHARP: "鼠标中键(升半音)"}

#: 中音区基准八度：Z 对应 C4
BASE_OCTAVE = 4
#: 白键相对 do 的半音偏移
_WHITE_STEPS = (0, 2, 4, 5, 7, 9, 11)

#: 口琴可覆盖的音域（闭区间，MIDI 音高）
MIN_PITCH = 60   # C4
MAX_PITCH = 85   # C#6


def midi_to_name(pitch: int) -> str:
    """MIDI 音高 -> 便于阅读的音名，如 61 -> C#4"""
    names = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
    return f"{names[int(pitch) % 12]}{int(pitch) // 12 - 1}"


def name_to_midi(name: str) -> Optional[int]:
    """音名 -> MIDI 音高，支持 C4 / C#4 / Db4 / c4；非法输入返回 None"""
    if name is None:
        return None
    s = str(name).strip().replace("♯", "#").replace("♭", "b")
    if not s:
        return None
    if s.lstrip("+-").isdigit():
        try:
            return int(s)
        except ValueError:
            return None
    letter = s[0].upper()
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    if letter not in base:
        return None
    idx = 1
    acc = 0
    while idx < len(s) and s[idx] in "#b":
        acc += 1 if s[idx] == "#" else -1
        idx += 1
    try:
        octave = int(s[idx:])
    except (ValueError, IndexError):
        return None
    return 12 * (octave + 1) + base[letter] + acc


@dataclass(frozen=True)
class Fingering:
    """一条指法：物理键 + 修饰键组合"""

    key: str
    mods: Tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """中文可读文案，如 “Z(do) + 鼠标右键(升八度)”"""
        parts = [KEY_LABELS.get(self.key, self.key)]
        parts.extend(MOD_LABELS.get(m, m) for m in self.mods)
        return " + ".join(parts)

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志
        return f"{'/'.join(self.mods) + '+' if self.mods else ''}{self.key}"


def _white_pitch(index: int, octave_offset: int) -> int:
    """音阶键 index(0~6) 在给定八度偏移下的 MIDI 音高"""
    return 12 * (BASE_OCTAVE + octave_offset + 1) + _WHITE_STEPS[index]


def _high_pitch(octave_offset: int) -> int:
    """逗号键(高音 do) 在给定八度偏移下的 MIDI 音高"""
    return 12 * (BASE_OCTAVE + 1 + 1) + octave_offset * 12


def resolve(pitch: int) -> Optional[Fingering]:
    """把 MIDI 音高解析为指法；超出 C4~C#6 返回 None（演奏时按休止处理）"""
    try:
        pitch = int(pitch)
    except (TypeError, ValueError):
        return None
    if pitch < MIN_PITCH or pitch > MAX_PITCH:
        return None

    # 候选生成顺序：先白键、后逗号；八度偏移 0 -> +1 -> -1；先无升半音、后升半音
    candidates = []  # (代价, 顺序, Fingering)
    order = 0
    for oct_offset in (0, 1, -1):
        oct_mods: Tuple[str, ...] = ()
        if oct_offset == 1:
            oct_mods = (MOD_HIGH,)
        elif oct_offset == -1:
            oct_mods = (MOD_LOW,)

        # 白键直按
        for i in range(7):
            if _white_pitch(i, oct_offset) == pitch:
                candidates.append((len(oct_mods), 0, order, Fingering(SCALE_KEYS[i], oct_mods)))
            order += 1
        # 逗号键
        if _high_pitch(oct_offset) == pitch:
            candidates.append((len(oct_mods), 0, order, Fingering(HIGH_KEY, oct_mods)))
        order += 1
        # 白键 + 升半音
        for i in range(7):
            if _white_pitch(i, oct_offset) + 1 == pitch:
                candidates.append((len(oct_mods) + 1, 1, order, Fingering(SCALE_KEYS[i], oct_mods + (MOD_SHARP,))))
            order += 1
        # 逗号 + 升半音
        if _high_pitch(oct_offset) + 1 == pitch:
            candidates.append((len(oct_mods) + 1, 1, order, Fingering(HIGH_KEY, oct_mods + (MOD_SHARP,))))
        order += 1

    if not candidates:
        return None
    candidates.sort(key=lambda c: (c[0], c[1], c[2]))
    return candidates[0][3]


def coverage() -> Tuple[int, int, int]:
    """返回 (音域下限, 音域上限, 可覆盖半音数量)"""
    covered = [p for p in range(MIN_PITCH, MAX_PITCH + 1) if resolve(p) is not None]
    return MIN_PITCH, MAX_PITCH, len(covered)


def all_fingerings() -> dict:
    """调试用：打印整张指法表"""
    return {midi_to_name(p): resolve(p) for p in range(MIN_PITCH, MAX_PITCH + 1)}


if __name__ == "__main__":  # pragma: no cover
    lo, hi, n = coverage()
    print(f"音域 {midi_to_name(lo)} ~ {midi_to_name(hi)}，覆盖 {n} 个半音")
    for name, fing in all_fingerings().items():
        print(f"  {name:>4} -> {fing}")
