"""
主题（单一亮色）与配色配置的单元测试。

只校验可静态验证的部分：QSS 渲染完整性、对比度、配置持久化。
真正“看起来对不对”靠离屏截图人工核对（见 tools/ 与交付说明）。

运行：python -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.config import AppConfig, load_config  # noqa: E402
from ui import styles  # noqa: E402


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _luminance(hex_color: str) -> float:
    r, g, b = (c / 255.0 for c in _rgb(hex_color))
    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


class ThemeRenderTest(unittest.TestCase):
    def test_choices(self):
        keys = [k for k, _ in styles.theme_choices()]
        self.assertEqual(keys, ["light"])          # 只留亮色，深色已移除

    def test_render_leaves_no_token(self):
        for key in ("light",):
            for qss in (styles.main_qss(key), styles.floating_qss(key)):
                self.assertTrue(qss.strip())
                # 渲染后不应残留 %TOKEN%（漏字段会被 _render 抛错，这里再兜一层）
                self.assertNotRegex(qss, r"%[A-Z0-9_]+%")

    def test_tokens_complete(self):
        for key, theme in styles.THEMES.items():
            tokens = theme.tokens()
            for field in ("bg", "card", "field", "text", "muted", "accent", "ok", "warn", "danger"):
                self.assertIn(field.upper(), tokens, f"{key} 缺少 {field}")
            self.assertTrue(theme.float_top and len(theme.float_top) == 4)
            self.assertEqual(len(theme.float_border), 4)

    def test_arrow_tokens_resolve(self):
        # 箭头图标存在时必须是 url("...")，缺失时退化成 none，不能出现空值
        for key in ("light",):
            qss = styles.main_qss(key)
            self.assertIn("image: url(\"", qss)

    def test_light_is_light(self):
        light = styles.LIGHT
        self.assertGreater(_luminance(light.bg), 0.7)      # 底色必须够亮，不能是黑白灰
        self.assertGreater(_luminance(light.card), _luminance(light.bg))
        # 强调色必须有明确彩度：三个通道不能几乎相等（那就等于灰）
        r, g, b = _rgb(light.accent)
        self.assertGreater(max(r, g, b) - min(r, g, b), 80, "主色变成了灰/黑白")
        self.assertNotIn("dark", styles.THEMES)

    def test_readability(self):
        # 正文/次要文字在卡片上的对比度：正文 ≥ 7，次要文字 ≥ 4.5（WCAG AA）
        for theme in (styles.LIGHT,):
            self.assertGreaterEqual(_contrast(theme.text, theme.card), 7.0, theme.key)
            self.assertGreaterEqual(_contrast(theme.muted, theme.card), 4.5, theme.key)

    def test_set_theme_fallback(self):
        old = styles.get_theme()
        try:
            self.assertEqual(styles.set_theme("nonsense").key, "light")
            # 旧配置里可能残留 dark：必须被静默收回到 light，而不是切出深色界面
            self.assertEqual(styles.set_theme("dark").key, "light")
            self.assertEqual(styles.get_theme().key, "light")
        finally:
            styles.set_theme(old.key)


class ThemeConfigTest(unittest.TestCase):
    def test_default_is_light(self):
        self.assertEqual(AppConfig().theme, "light")

    def test_invalid_value_falls_back(self):
        cfg = AppConfig(theme="rainbow").clamp()
        self.assertEqual(cfg.theme, "light")
        cfg = AppConfig(theme="DARK").clamp()
        self.assertEqual(cfg.theme, "light")   # 只认小写，脏值一律回退

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            cfg = AppConfig(theme="light")
            from core.config import save_config

            save_config(cfg, path)
            self.assertEqual(load_config(path).theme, "light")


if __name__ == "__main__":
    unittest.main()
