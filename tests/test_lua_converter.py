"""
罗技 Lua 宏 -> 曲谱转换器单元测试（纯逻辑，不依赖 Qt）

运行：python -m unittest tests.test_lua_converter -v
覆盖需求文档点名的四类场景：标准线性宏 / 多键并列宏 / OnEvent 包裹的宏 / 缺失 ReleaseKey 的残缺宏，
外加 Deck 导出式（WaitUntil 绝对时间）、文件头修饰键声明、数字行归一、起音保护、变速、抖动等。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import lua_converter, score  # noqa: E402

BASE_FIELDS = {"note_key", "modifier", "duration_ms", "gap_ms"}


def _convert(text: str, **kwargs) -> lua_converter.ConversionResult:
    kwargs.setdefault("jitter", False)
    return lua_converter.convert(text, **kwargs)


class StandardLinearTest(unittest.TestCase):
    """场景一：标准线性宏"""

    LUA = """
function OnEvent(event, arg)
    if event == "MOUSE_BUTTON_PRESSED" and arg == 4 then
        PressKey("z")
        Sleep(120)
        ReleaseKey("z")
        Sleep(30)
        PressKey("x")
        Sleep(200)
        ReleaseKey("x")
    end
end
"""

    def test_two_notes(self):
        res = _convert(self.LUA)
        self.assertEqual(res.note_count, 2)
        self.assertEqual(res.errors, [])
        # gap_ms 是「本音符开始前的静默」，即上一个音抬起后的 Sleep 累计
        self.assertEqual(res.records[0], {
            "note_key": "z", "modifier": "none", "duration_ms": 120, "gap_ms": 0,
        })
        self.assertEqual(res.records[1], {
            "note_key": "x", "modifier": "none", "duration_ms": 200, "gap_ms": 30,
        })

    def test_public_api_shape(self):
        """parse_lua_to_score 只返回四字段，且类型正确"""
        records = lua_converter.parse_lua_to_score(self.LUA, jitter=False)
        self.assertEqual(len(records), 2)
        for rec in records:
            self.assertEqual(set(rec.keys()), BASE_FIELDS)
            self.assertIsInstance(rec["duration_ms"], int)
            self.assertIsInstance(rec["gap_ms"], int)

    def test_noise_is_ignored(self):
        """OutputLogMessage / math.random / IsKeyLockOn / MoveMouseTo 一律跳过"""
        text = """
function OnEvent(event, arg)
    EnablePrimaryMouseButtonEvents(true)
    if IsKeyLockOn("capslock") then return end
    MoveMouseTo(math.random(100, 200), 300)
    OutputLogMessage("start\\n")
    PressKey("c")
    Sleep(150)
    ReleaseKey("c")
    OutputLogMessage("done\\n")
end
"""
        res = _convert(text)
        self.assertEqual(res.note_count, 1)
        self.assertEqual(res.records[0]["note_key"], "c")
        self.assertEqual(res.records[0]["duration_ms"], 150)

    def test_case_and_comments(self):
        """函数名大小写混排 + 中文注释干扰"""
        text = """
-- 这是作者写的中文注释：1=do 2=re
PRESSKEY("V")   -- 按下 fa
sleep(140)      -- 保持
ReleaseKey("v")
SLEEP(20)
presskey("b")
Sleep(180)
releasekey("B")
"""
        res = _convert(text)
        self.assertEqual(res.note_count, 2)
        self.assertEqual([r["note_key"] for r in res.records], ["v", "b"])
        self.assertEqual(res.records[1]["gap_ms"], 20)


class ChordTest(unittest.TestCase):
    """场景二：多键并列写法（口琴单音 -> 只取首音）"""

    LUA = """
PressKey("z", "x")
Sleep(120)
ReleaseKey("z")
ReleaseKey("x")
Sleep(40)
PressKey("c", "v", "b")
Sleep(160)
ReleaseKey("c")
"""

    def test_first_key_kept(self):
        res = _convert(self.LUA)
        self.assertEqual([r["note_key"] for r in res.records], ["z", "c"])
        self.assertEqual(res.records[1]["gap_ms"], 40)

    def test_chord_warning(self):
        res = _convert(self.LUA)
        joined = " ".join(res.warnings)
        self.assertIn("和弦", joined)
        self.assertIn("已丢弃非首音", joined)


class OnEventWrapperTest(unittest.TestCase):
    """场景三：含 OnEvent 框架头的宏（含 Toggle 分支、变量中转）"""

    LUA = """
local speed = 2
local keys = {"IsKeyLockOn"}
function PressAndHold(key)
    PressKey(key)
    Sleep(100 / speed)
    ReleaseKey(key)
end

function OnEvent(event, arg)
    if event == "PROFILE_ACTIVATED" then
        EnablePrimaryMouseButtonEvents(true)
    end
    if event == "MOUSE_BUTTON_PRESSED" and arg == 5 then
        local activeKey = "n"
        PressKey(activeKey)
        Sleep(300)
        ReleaseKey(activeKey)
        Sleep(50)
        PressAndReleaseKey("m")
        -- 修饰键持续按住
        PressMouseButton(2)
        PressKey("b")
        Sleep(220)
        ReleaseKey("b")
        ReleaseMouseButton(2)
    end
end
"""

    def test_wrapped_notes(self):
        res = _convert(self.LUA)
        self.assertEqual(res.note_count, 3)
        self.assertEqual([r["note_key"] for r in res.records], ["n", "m", "b"])
        self.assertEqual(res.records[0]["duration_ms"], 300)
        self.assertEqual(res.records[0]["gap_ms"], 0)
        # PressAndReleaseKey -> 极短音，被起音保护抬到 100ms
        self.assertEqual(res.records[1]["duration_ms"], 100)
        self.assertEqual(res.records[1]["gap_ms"], 50)
        # 默认协议：鼠标右键(2) = 升八度
        self.assertEqual(res.records[2]["modifier"], "right_hold")
        self.assertEqual(res.records[2]["duration_ms"], 220)


class MissingReleaseTest(unittest.TestCase):
    """场景四：缺失 ReleaseKey 的残缺宏"""

    LUA = """
PressKey("z")
Sleep(120)
ReleaseKey("z")
Sleep(30)
PressKey("x")
Sleep(200)
"""

    def test_dangling_note_dropped(self):
        res = _convert(self.LUA)
        self.assertEqual(res.note_count, 1)
        self.assertEqual(res.records[0]["note_key"], "z")
        self.assertTrue(res.errors)
        self.assertIn("找不到配对的 ReleaseKey", " ".join(res.errors))
        self.assertIn("第 6 行", " ".join(res.errors))

    def test_press_without_release_closed_by_next_press(self):
        """连续两次 PressKey：前一个音按下一音起点闭合，并给出告警"""
        text = 'PressKey("z")\nSleep(80)\nPressKey("x")\nSleep(120)\nReleaseKey("x")\n'
        res = _convert(text)
        self.assertEqual(res.note_count, 2)
        # 80ms 低于起音保护阈值，应被抬升到 100ms
        self.assertEqual(res.records[0], {
            "note_key": "z", "modifier": "none", "duration_ms": 100, "gap_ms": 0,
        })
        self.assertIn("缺少配对 ReleaseKey", " ".join(res.warnings))

    def test_empty_result_raises(self):
        with self.assertRaises(lua_converter.LuaConvertError) as ctx:
            lua_converter.parse_lua_to_score('OutputLogMessage("hello")\nSleep(10)\n')
        self.assertIn("未识别到有效口琴按键", str(ctx.exception))


class DeckStyleTest(unittest.TestCase):
    """Deck 导出式：activeModifiers = {..} + activeKey 变量 + WaitUntil 绝对时间戳"""

    LUA = """
-- Harmonica Deck · Delta Force harmonica sequence
-- Score: 测试曲 | 2 notes | 60 BPM
-- Harmonica modifiers: L=1 (low), M=2 (semitone), R=3 (high)
local activeKey = nil
local activeModifiers = {}
local function WaitUntil(targetMs, ownerGeneration)
  while true do
    local remaining = targetMs - GetRunningTime()
    if remaining <= 0 then return true end
    Sleep(math.min(remaining, 10))
  end
end
local function ReleaseHeldInputs(ownerGeneration)
  if activeKey ~= nil then
    ReleaseKey(activeKey)
    activeKey = nil
  end
  activeModifiers = {}
end
function PlayHarmonica()
  activeModifiers = {3}
  activeKey = "c"
  PressKey(activeKey)
  WaitUntil(500)
  ReleaseHeldInputs()
  WaitUntil(530)
  activeModifiers = {1}
  activeKey = "b"
  PressKey(activeKey)
  WaitUntil(900)
  ReleaseHeldInputs()
  WaitUntil(930)
end
"""

    def test_absolute_timing(self):
        res = _convert(self.LUA)
        self.assertEqual(res.note_count, 2)
        self.assertEqual(res.records[0], {
            "note_key": "c", "modifier": "right_hold", "duration_ms": 500, "gap_ms": 0,
        })
        self.assertEqual(res.records[1], {
            "note_key": "b", "modifier": "left_hold", "duration_ms": 370, "gap_ms": 30,
        })

    def test_header_modifier_map(self):
        """文件头声明 L=1/M=2/R=3 时必须覆盖默认的 2=升八度 / 3=升半音"""
        res = _convert(self.LUA)
        self.assertEqual(res.button_map, {1: "low", 2: "sharp", 3: "high"})
        self.assertIn("键3=high", " ".join(res.warnings))

    def test_default_map_when_no_header(self):
        text = 'PressMouseButton(3)\nPressKey("z")\nSleep(120)\nReleaseKey("z")\nReleaseMouseButton(3)\n'
        res = _convert(text)
        self.assertEqual(res.button_map, {1: "low", 2: "high", 3: "sharp"})
        self.assertEqual(res.records[0]["modifier"], "mid_hold")

    def test_name_and_hint(self):
        res = _convert(self.LUA)
        self.assertEqual(res.name, "测试曲")
        self.assertEqual(res.bpm, 60.0)


class KeyNormalizeTest(unittest.TestCase):
    """数字行与字母行统一归一到字母键"""

    def test_numeric_row(self):
        text = "".join(f'PressKey("{i}")\nSleep(120)\nReleaseKey("{i}")\n' for i in range(1, 8))
        res = _convert(text)
        self.assertEqual([r["note_key"] for r in res.records],
                         ["z", "x", "c", "v", "b", "n", "m"])

    def test_comma_aliases(self):
        for raw in (",", "comma", "i", "I"):
            text = f'PressKey("{raw}")\nSleep(120)\nReleaseKey("{raw}")\n'
            res = _convert(text)
            self.assertEqual(res.records[0]["note_key"], ",", msg=f"别名 {raw!r} 未归一")

    def test_non_harmonica_key_skipped(self):
        text = 'PressKey("a")\nSleep(100)\nReleaseKey("a")\n'
        res = _convert(text)
        self.assertEqual(res.note_count, 0)
        self.assertTrue(any("不是口琴音阶键" in e for e in res.errors))


class ModifierTest(unittest.TestCase):
    """修饰键翻译：鼠标键编号 -> 语义 -> 输出字符串"""

    def test_single_mods(self):
        cases = {1: "left_hold", 2: "right_hold", 3: "mid_hold"}
        for num, expect in cases.items():
            text = (f"PressMouseButton({num})\nPressKey(\"z\")\nSleep(150)\n"
                    f"ReleaseKey(\"z\")\nReleaseMouseButton({num})\n")
            res = _convert(text)
            self.assertEqual(res.records[0]["modifier"], expect, msg=f"键{num}")

    def test_octave_pair_cancels(self):
        """左右键同按 -> 回到中央音区，记为 none"""
        text = ("PressMouseButton(1)\nPressMouseButton(2)\nPressKey(\"z\")\nSleep(150)\n"
                "ReleaseKey(\"z\")\nReleaseMouseButton(1)\nReleaseMouseButton(2)\n")
        res = _convert(text)
        self.assertEqual(res.records[0]["modifier"], "none")

    def test_octave_plus_sharp(self):
        text = ("PressMouseButton(2)\nPressMouseButton(3)\nPressKey(\"z\")\nSleep(150)\n"
                "ReleaseKey(\"z\")\nReleaseMouseButton(2)\nReleaseMouseButton(3)\n")
        res = _convert(text)
        self.assertEqual(res.records[0]["modifier"], "right_hold+mid_hold")

    def test_pitch_and_keymap_tokens(self):
        """音高反推与引擎修饰键 token 必须对得上"""
        text = ("PressMouseButton(1)\nPressKey(\"b\")\nSleep(150)\nReleaseKey(\"b\")\n"
                "ReleaseMouseButton(1)\n")
        res = _convert(text)
        self.assertEqual(res.pitches[0], 55)                    # G3
        self.assertEqual(res.timed_notes()[0][4], ("LMB",))


class TimingPolicyTest(unittest.TestCase):
    """起音保护 / 变速 / 抖动"""

    def test_min_duration(self):
        text = 'PressKey("z")\nSleep(20)\nReleaseKey("z")\n'
        res = _convert(text)
        self.assertEqual(res.records[0]["duration_ms"], lua_converter.MIN_DURATION_MS)

    def test_speed_scaling(self):
        text = 'PressKey("z")\nSleep(400)\nReleaseKey("z")\nSleep(100)\nPressKey("x")\nSleep(400)\nReleaseKey("x")\n'
        fast = _convert(text, speed=2.0)
        self.assertEqual(fast.records[0]["duration_ms"], 200)
        self.assertEqual(fast.records[1]["gap_ms"], 50)
        slow = _convert(text, speed=0.5)
        self.assertEqual(slow.records[0]["duration_ms"], 800)
        self.assertEqual(slow.records[1]["gap_ms"], 200)

    def test_speed_is_clamped(self):
        res = _convert('PressKey("z")\nSleep(400)\nReleaseKey("z")\n', speed=99)
        self.assertEqual(res.speed, lua_converter.SPEED_MAX)

    def test_jitter_range_and_seed(self):
        text = 'PressKey("z")\nSleep(400)\nReleaseKey("z")\nSleep(100)\nPressKey("x")\nSleep(400)\nReleaseKey("x")\n'
        a = lua_converter.convert(text, speed=1.0, seed=7)
        b = lua_converter.convert(text, speed=1.0, seed=7)
        self.assertEqual(a.records, b.records)                 # 同 seed 可复现
        gap = a.records[1]["gap_ms"]
        self.assertGreaterEqual(gap, 100 + lua_converter.JITTER_MIN_MS)
        self.assertLessEqual(gap, 100 + lua_converter.JITTER_MAX_MS)

    def test_zero_gap_no_jitter(self):
        """间隙为 0 的音符不注入抖动，避免无中生有地拉长节奏"""
        text = 'PressKey("z")\nSleep(200)\nReleaseKey("z")\nPressKey("x")\nSleep(200)\nReleaseKey("x")\n'
        res = lua_converter.convert(text, seed=1)
        self.assertEqual(res.records[1]["gap_ms"], 0)


class FileAndScoreIntegrationTest(unittest.TestCase):
    """磁盘文件 -> Score（主程序曲谱库走的就是这条路）"""

    LUA = ('-- Score: 小星星 | 2 notes | 100 BPM\n'
           'function OnEvent(event, arg)\n'
           '  PressKey("z")\n  Sleep(300)\n  ReleaseKey("z")\n  Sleep(50)\n'
           '  PressKey("c")\n  Sleep(300)\n  ReleaseKey("c")\n'
           'end\n')

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False, encoding="utf-8")
        self.tmp.write(self.LUA)
        self.tmp.close()

    def tearDown(self):
        try:
            os.remove(self.tmp.name)
        except OSError:
            pass

    def test_convert_file(self):
        res = lua_converter.convert_file(self.tmp.name, jitter=False)
        self.assertEqual(res.note_count, 2)
        self.assertEqual(res.name, "小星星")
        self.assertEqual(res.bpm, 100.0)

    def test_score_loader(self):
        sc = score.load_score(self.tmp.name)
        self.assertEqual(sc.fmt, "Logitech Lua")
        self.assertEqual(sc.name, "小星星")
        self.assertEqual(sc.playable_count, 2)
        self.assertAlmostEqual(sc.duration, 0.65, delta=0.03)
        self.assertTrue(any("键" in w for w in sc.warnings))

    def test_supported_ext(self):
        self.assertIn(".lua", score.SUPPORTED_EXTS)
        self.assertAlmostEqual(score.load_score(self.tmp.name).notes[0].d, 0.3, places=3)


class SampleFileTest(unittest.TestCase):
    """用户提供的真实社区脚本（存在才跑，避免 CI 环境缺文件失败）"""

    SAMPLE = r"C:\Users\YQDSG\Downloads\父亲(零帧起手版).lua"

    @unittest.skipUnless(os.path.isfile(SAMPLE), "示例文件不存在，跳过")
    def test_sample(self):
        res = lua_converter.convert_file(self.SAMPLE, seed=1)
        self.assertEqual(res.errors, [])
        self.assertGreater(res.note_count, 150)
        self.assertEqual(res.button_map, {1: "low", 2: "sharp", 3: "high"})
        # 首个音：1 拍 0.5，Z 键无修饰
        self.assertEqual(res.records[0]["note_key"], "z")
        self.assertEqual(res.records[0]["modifier"], "none")
        # 第二个音注释为 L+5（低八度 sol）-> left_hold + B，音高 G3
        self.assertEqual(res.records[1]["modifier"], "left_hold")
        self.assertEqual(res.pitches[1], 55)
        # 简谱注释与音高必须自洽：逐个比对（这是最硬的一致性校验）
        mismatch = [
            (i, h, p) for i, (h, p) in enumerate(zip(res.hints, res.pitches))
            if h == "1'" and p != 72
        ]
        self.assertEqual(mismatch, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
