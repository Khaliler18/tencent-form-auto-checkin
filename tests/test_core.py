# -*- coding: utf-8 -*-
"""核心纯逻辑的单元测试：不启动浏览器，可在 CI 中直接运行。"""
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
        "class_name": "计算机2502班",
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

    def test_masking(self):
        self.assertEqual(A._mask("黄凯乐"), "黄**")
        loc = A._mask_location("山东省/青岛市/黄岛区/中国石油大学(华东)(唐岛湾校区)研究生公寓1号楼 获取定位 重置")
        self.assertEqual(loc, "山东省/青岛市/黄岛区/***")
        self.assertNotIn("研究生公寓", loc)
        s = A.masked_summary(base_cfg(name="黄凯乐"))
        self.assertIn("黄**", s)
        self.assertNotIn("黄凯乐", s)


class DetectTest(unittest.TestCase):
    def test_success_words(self):
        self.assertTrue(A.body_indicates_success("已提交 复制此表 查看详情 生成凭证"))
        self.assertTrue(A.body_indicates_success("感谢你的填写"))
        self.assertFalse(A.body_indicates_success("收集暂未开始"))
        self.assertFalse(A.body_indicates_success(""))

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
        self.assertFalse(cfg["headless"])

    def test_load_config_missing(self):
        with self.assertRaises(RuntimeError):
            A.load_config(Path("Z:/definitely/not/exist/config.json"))


if __name__ == "__main__":
    unittest.main()
