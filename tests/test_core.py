# -*- coding: utf-8 -*-
"""核心纯逻辑的单元测试：不启动浏览器，可在 CI 中直接运行。

注意：本文件中的姓名、班级、地址等全部为虚构示例数据，不要写入真实个人信息。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auto_checkin as A  # noqa: E402


def base_cfg(**extra):
    cfg = {
        "form_url": "https://docs.qq.com/form/page/EXAMPLE",
        "name": "张三",
        "class_name": "示例班级",
        "in_school": "是",
        "geolocation_override": None,
    }
    cfg.update(extra)
    return cfg


class ValidateTest(unittest.TestCase):
    def test_legacy_config_ok(self):
        A.validate_for_fill(base_cfg())

    def test_legacy_missing_name(self):
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(base_cfg(name=""))

    def test_bad_form_url(self):
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(base_cfg(form_url=""))

    def test_bad_in_school(self):
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(base_cfg(in_school="可能"))

    def test_bad_geolocation(self):
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(base_cfg(geolocation_override={"latitude": "x", "longitude": 1}))

    def test_fields_config_ok_without_legacy_keys(self):
        cfg = {
            "form_url": "https://docs.qq.com/form/page/EXAMPLE",
            "geolocation_override": None,
            "fields": [
                {"title": "姓名", "type": "text", "value": "张三"},
                {"title": "是否在校", "type": "radio", "value": "是"},
                {"title": "地理位置", "type": "location"},
            ],
        }
        A.validate_for_fill(cfg)
        self.assertIn("姓名=张三", A.submission_summary(cfg))
        self.assertIn("地理位置=已定位", A.submission_summary(cfg))

    def test_fields_config_missing_value(self):
        cfg = {
            "form_url": "https://docs.qq.com/form/page/EXAMPLE",
            "fields": [{"title": "姓名", "type": "text", "value": ""}],
        }
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(cfg)

    def test_fields_config_bad_type(self):
        cfg = {
            "form_url": "https://docs.qq.com/form/page/EXAMPLE",
            "fields": [{"title": "姓名", "type": "file", "value": "x"}],
        }
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(cfg)


class TaskXmlTest(unittest.TestCase):
    def test_build_task_xml(self):
        xml = A.build_task_xml("21:31")
        self.assertIn("<WakeToRun>true</WakeToRun>", xml)
        self.assertIn("<StartWhenAvailable>true</StartWhenAvailable>", xml)
        self.assertIn("T21:31:00</StartBoundary>", xml)
        self.assertIn("--scheduled", xml)
        self.assertIn("<DaysInterval>1</DaysInterval>", xml)

    def test_invalid_time(self):
        for bad in ("", "25:00", "9点", "21:60"):
            with self.assertRaises(ValueError):
                A.build_task_xml(bad)

    def test_minus_minutes(self):
        self.assertEqual(A._minus_minutes("21:31", 5), "21:26")
        self.assertEqual(A._minus_minutes("00:02", 5), "23:57")


class UrlAndPrivacyTest(unittest.TestCase):
    def test_form_url_rules(self):
        self.assertIsNone(A.check_form_url("https://docs.qq.com/form/page/ABC"))
        for bad in ("http://docs.qq.com/form/page/ABC", "https://evil.com/form/page/ABC",
                    "https://docs.qq.com/sheet/ABC", ""):
            self.assertIsNotNone(A.check_form_url(bad), bad)
            with self.assertRaises(RuntimeError):
                A.validate_for_fill(base_cfg(form_url=bad))

    def test_geolocation_range(self):
        for bad in ({"latitude": 91, "longitude": 120}, {"latitude": 35, "longitude": -181}):
            with self.assertRaises(RuntimeError):
                A.validate_for_fill(base_cfg(geolocation_override=bad))
        A.validate_for_fill(base_cfg(geolocation_override={"latitude": 35.94, "longitude": 120.17}))

    def test_screenshot_policy_validation(self):
        A.validate_for_fill(base_cfg(save_screenshot="on_failure"))
        A.validate_for_fill(base_cfg(save_screenshot="always"))
        A.validate_for_fill(base_cfg(save_screenshot="never"))
        with self.assertRaises(RuntimeError):
            A.validate_for_fill(base_cfg(save_screenshot="sometimes"))

    def test_masking(self):
        self.assertEqual(A._mask("王小明"), "王**")
        loc = A._mask_location("示例省/示例市/示例区/示例路1号 获取定位 重置")
        self.assertEqual(loc, "示例省/示例市/示例区/***")
        self.assertNotIn("示例路1号", loc)
        s = A.masked_summary(base_cfg(name="王小明"))
        self.assertIn("王**", s)
        self.assertNotIn("王小明", s)


class _FakeLocator:
    def __init__(self, n=0):
        self._n = n

    @property
    def first(self):
        return self

    def is_visible(self):
        return False

    def count(self):
        return self._n


class _FakePage:
    """模拟 Playwright Page，仅用于测试 page_state 的题目数量判断。"""

    def __init__(self, questions):
        self._q = questions

    def get_by_text(self, *a, **k):
        return _FakeLocator(0)

    def get_by_role(self, *a, **k):
        return _FakeLocator(0)

    def locator(self, selector):
        return _FakeLocator(self._q if selector == "div.question-main" else 0)


class DetectTest(unittest.TestCase):
    def test_page_state_min_questions(self):
        self.assertEqual(A.page_state(_FakePage(1)), "ready")
        self.assertEqual(A.page_state(_FakePage(0)), "unknown")
        self.assertEqual(A.page_state(_FakePage(3), 4), "unknown")
        self.assertEqual(A.page_state(_FakePage(4), 4), "ready")

    def test_success_words_tightened(self):
        self.assertTrue(A.body_indicates_success("已提交 复制此表 查看详情 生成凭证"))
        self.assertTrue(A.body_indicates_success("感谢你的填写"))
        self.assertTrue(A.body_indicates_success("提交成功"))
        self.assertFalse(A.body_indicates_success("收集暂未开始"))
        self.assertFalse(A.body_indicates_success(""))
        # 单独出现“已提交”不再直接判成功，需带结果页特征或明确成功文案
        self.assertFalse(A.body_indicates_success("已提交"))
        self.assertTrue(A.page_shows_submitted("你已填写过该收集表"))
        self.assertTrue(A.page_shows_submitted("已提交 生成凭证"))
        self.assertFalse(A.page_shows_submitted("已提交份数 0"))

    def test_submission_summary_legacy(self):
        s = A.submission_summary(base_cfg())
        self.assertIn("姓名=张三", s)
        self.assertIn("是否在校=是", s)


class ConfigTest(unittest.TestCase):
    def test_load_config_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            p.write_text(json.dumps(base_cfg(), ensure_ascii=False), encoding="utf-8")
            cfg = A.load_config(p)
        self.assertIsNone(cfg["fields"])
        self.assertEqual(cfg["random_delay_seconds"], 0)
        self.assertEqual(cfg["no_run_before_hour"], 12)
        self.assertEqual(cfg["after_success_action"], "none")
        self.assertTrue(cfg["alert_on_failure"])
        self.assertTrue(cfg["mask_logs"])
        self.assertEqual(cfg["save_screenshot"], "on_failure")
        self.assertEqual(cfg["location_timeout_seconds"], 40)
        self.assertEqual(cfg["idle_skip_hibernate_seconds"], 90)
        self.assertEqual(cfg["shutdown_delay_seconds"], 30)
        self.assertFalse(cfg["headless"])

    def test_load_config_missing(self):
        with self.assertRaises(RuntimeError):
            A.load_config(Path("Z:/definitely/not/exist/config.json"))


if __name__ == "__main__":
    unittest.main()
