# -*- coding: utf-8 -*-
"""
腾讯文档收集表自动填写脚本（Windows）

原理：用 Playwright 驱动系统自带的 Chrome，首次扫码登录后把登录状态保存在
browser_profile 文件夹里，之后每次自动打开收集表、按配置填写并提交。

常用命令（双击对应 .bat 即可）：
  登录.bat              首次扫码登录，保存登录状态
  测试填写.bat          打开浏览器试填一遍但不提交，用来确认能正常定位
  立即填写.bat          正式填写并提交一次
  设置每日定时任务.bat  设置每天固定时间自动填写
  删除定时任务.bat      删除已设置的定时任务

依赖：pip install playwright（无需 playwright install，直接使用系统 Chrome）。
"""
import argparse
import ctypes
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PROFILE_DIR = BASE_DIR / "browser_profile"
LOG_PATH = BASE_DIR / "run_log.txt"
SHOT_PATH = BASE_DIR / "last_result.png"
MARKER_PATH = BASE_DIR / "last_submit.txt"
TASK_NAME = "TencentFormAutoCheckin"
LOG_MAX_BYTES = 2 * 1024 * 1024

DEFAULT_FORM_URL = ""
SUCCESS_WORDS = (
    "提交成功", "填写成功", "感谢你的填写", "已成功提交", "提交完成", "已收到你的填写",
    "成功提交", "填写完成", "已成功填写",
)
ALREADY_WORDS = ("已填写过该收集表", "你已填写过", "已提交过该收集表", "已参加过该收集表", "已提交过", "你已提交")
RESULT_HINTS = ("生成凭证", "查看详情", "复制此表")
STOPPED_WORDS = ("已停止收集", "收集已结束", "停止收集", "收集表已结束")
VALIDATION_HINTS = ("请填写", "请选择", "必填", "不能为空", "请完成")

_log_rotated = False


def _rotate_log_if_needed():
    """日志超过 2MB 时轮转为 run_log.old.txt，避免无限增长。"""
    global _log_rotated
    if _log_rotated:
        return
    _log_rotated = True
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            old = LOG_PATH.with_name("run_log.old.txt")
            if old.exists():
                old.unlink()
            LOG_PATH.replace(old)
    except OSError:
        pass


def log(msg):
    _rotate_log_if_needed()
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


_ALERT_SNIPPET = (
    "import ctypes,sys;"
    "ctypes.windll.user32.MessageBoxW(0, sys.argv[2], sys.argv[1], 0x40000 | 0x30 | 0x10000)"
)


def alert(title, msg, enabled=True):
    """在后台(定时任务)运行时，失败后弹一个置顶消息框提醒。

    用独立子进程弹窗，避免阻塞主进程：否则用户不点“确定”时脚本一直卡在
    alert()，浏览器无法关闭、browser_profile 被锁住，后续运行会启动失败。
    """
    if not enabled:
        return
    try:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pythonw) if pythonw.exists() else sys.executable
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [exe, "-c", _ALERT_SNIPPET, str(title), str(msg)],
            creationflags=creationflags,
            close_fds=True,
        )
    except Exception:
        try:
            ctypes.windll.user32.MessageBoxW(0, msg, title, 0x40000 | 0x30 | 0x10000)
        except Exception:
            pass


def load_config(path=CONFIG_PATH):
    path = Path(path)
    if not path.exists():
        raise RuntimeError("找不到配置文件：%s" % path)
    with open(path, "r", encoding="utf-8-sig") as f:
        cfg = json.load(f)
    cfg.setdefault("form_url", DEFAULT_FORM_URL)
    cfg.setdefault("in_school", "是")
    cfg.setdefault("headless", False)
    cfg.setdefault("alert_on_failure", True)
    cfg.setdefault("geolocation_override", None)
    cfg.setdefault("no_run_before_hour", 12)
    cfg.setdefault("fields", None)
    cfg.setdefault("random_delay_seconds", 0)
    cfg.setdefault("mask_logs", True)
    cfg.setdefault("save_screenshot", "on_failure")
    cfg.setdefault("location_timeout_seconds", 40)
    cfg.setdefault("idle_skip_hibernate_seconds", 90)
    cfg.setdefault("shutdown_delay_seconds", 30)
    if "after_success_action" not in cfg:
        cfg["after_success_action"] = "none"
    return cfg


def check_form_url(url):
    """校验收集表链接：必须是 HTTPS 的腾讯文档 docs.qq.com 表单地址，返回错误描述或 None。"""
    u = str(url or "").strip()
    if not u:
        return "form_url（腾讯文档收集表链接，形如 https://docs.qq.com/form/page/xxxx）"
    try:
        p = urlparse(u)
    except Exception:
        return "form_url（无法解析链接，应为 https://docs.qq.com/form/page/xxxx）"
    if p.scheme.lower() != "https":
        return "form_url（必须使用 https:// 开头的链接）"
    if (p.hostname or "").lower() != "docs.qq.com":
        return "form_url（必须是指向 docs.qq.com 的腾讯文档链接）"
    if not p.path.startswith("/form/"):
        return "form_url（应为腾讯文档收集表链接，路径形如 /form/page/xxxx）"
    return None


def validate_for_fill(cfg):
    errs = []
    url_err = check_form_url(cfg.get("form_url"))
    if url_err:
        errs.append(url_err)
    ov = cfg.get("geolocation_override")
    if ov is not None:
        try:
            lat = float(ov["latitude"])
            lng = float(ov["longitude"])
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                raise ValueError("out of range")
        except Exception:
            errs.append("geolocation_override（latitude/longitude 需为合法经纬度：纬度 -90~90、经度 -180~180；"
                        "仅限填写你真实所在位置的坐标，不要用于伪造定位）")
    if str(cfg.get("save_screenshot", "on_failure")).strip().lower() not in ("always", "on_failure", "never"):
        errs.append("save_screenshot（只能是 always / on_failure / never）")
    fields = cfg.get("fields")
    if fields is None:
        # 兼容旧版固定四题配置
        if not str(cfg.get("name", "")).strip():
            errs.append("name（姓名）")
        if not str(cfg.get("class_name", "")).strip():
            errs.append("class_name（班级）")
        if cfg.get("in_school") not in ("是", "否"):
            errs.append("in_school（只能填 是 或 否）")
    elif not isinstance(fields, list) or not fields:
        errs.append("fields（必须是题目列表，例如 [{\"title\": \"姓名\", \"type\": \"text\", \"value\": \"张三\"}]）")
    else:
        for i, item in enumerate(fields):
            if not isinstance(item, dict):
                errs.append("fields[%d]（应为对象）" % i)
                continue
            if not str(item.get("title", "")).strip():
                errs.append("fields[%d].title（题目名称）" % i)
            ftype = str(item.get("type", "text")).strip().lower()
            if ftype not in ("text", "radio", "location"):
                errs.append("fields[%d].type（支持 text / radio / location）" % i)
            elif ftype in ("text", "radio") and not str(item.get("value", "")).strip():
                errs.append("fields[%d].value（题目的答案）" % i)
    if errs:
        raise RuntimeError("config.json 还没配置好，请修改：%s" % "、".join(errs))


def launch_context(p, cfg, headless):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    opts = dict(
        user_data_dir=str(PROFILE_DIR),
        channel="chrome",
        headless=headless,
        viewport={"width": 1280, "height": 1000},
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        args=["--lang=zh-CN"],
        permissions=["geolocation"],
    )
    ov = cfg.get("geolocation_override")
    if ov:
        opts["geolocation"] = {
            "latitude": float(ov["latitude"]),
            "longitude": float(ov["longitude"]),
        }
    ctx = p.chromium.launch_persistent_context(**opts)
    try:
        ctx.grant_permissions(["geolocation"], origin="https://docs.qq.com")
    except Exception:
        pass
    return ctx


def open_form(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.locator("div.question-main").first.wait_for(state="visible", timeout=30000)
    page.wait_for_timeout(1200)


def page_state(page, min_questions=1):
    """返回 need_login=未登录 / ready=已登录且表单已加载 / unknown=页面未就绪

    min_questions：至少出现多少道题才算加载完成（默认 1；填写时传配置的题目数，
    这样自定义 fields 少于 4 题的表单也能被正确识别）。
    """
    try:
        if page.get_by_text("收集表登录后才能填写").first.is_visible():
            return "need_login"
    except PlaywrightError:
        pass
    try:
        if page.get_by_role("button", name="登录腾讯文档").first.is_visible():
            return "need_login"
    except PlaywrightError:
        pass
    try:
        if page.locator("div.question-main").count() >= max(1, int(min_questions)):
            return "ready"
    except PlaywrightError:
        pass
    return "unknown"


def _screenshot_policy(cfg):
    v = str((cfg or {}).get("save_screenshot", "on_failure")).strip().lower()
    return v if v in ("always", "on_failure", "never") else "on_failure"


def save_screenshot(page, cfg=None, on_success=False):
    """按 save_screenshot 配置保存截图：always 总是保存 / on_failure 仅非成功时保存 / never 不保存。"""
    policy = _screenshot_policy(cfg)
    if policy == "never" or (policy == "on_failure" and on_success):
        return "（未保存截图）"
    try:
        page.screenshot(path=str(SHOT_PATH), full_page=True)
        return str(SHOT_PATH)
    except Exception:
        return "（截图失败）"


def dismiss_history_dropdown(page):
    """关闭文本框的“历史记录”下拉（.history-record-container）。

    腾讯文档表单会在输入框下方弹出上一次填写的建议列表，它绝对定位并会盖住
    下面的单选选项，导致点“是/否”被拦截（element intercepts pointer events）。
    点左侧空白区域可收起；若仍未收起则直接把该浮层隐藏。
    """
    try:
        h = (page.viewport_size or {"width": 1280, "height": 1000})["height"]
        page.mouse.click(80, min(700, h - 150))
        page.wait_for_timeout(300)
    except PlaywrightError:
        pass
    try:
        page.keyboard.press("Escape")
    except PlaywrightError:
        pass
    try:
        if page.locator(".history-record-container:visible").count() > 0:
            page.mouse.click(80, 400)
            page.wait_for_timeout(300)
    except PlaywrightError:
        pass
    try:
        if page.locator(".history-record-container:visible").count() > 0:
            page.evaluate(
                "document.querySelectorAll('.history-record-container').forEach(e => { e.style.display = 'none'; })"
            )
            page.wait_for_timeout(200)
    except PlaywrightError:
        pass


def _mask(value, keep=1):
    """把日志里的敏感值打码，默认只保留首字符。"""
    s = str(value or "").strip()
    if not s:
        return ""
    if len(s) <= keep:
        return "*" * len(s)
    return s[:keep] + "*" * (len(s) - keep)


def _mask_location(text):
    """定位地址只保留到区县级别（如 示例省/示例市/示例区/***），不把详细门牌写进日志。"""
    t = " ".join(str(text or "").split())
    if not t:
        return t
    t = re.split(r"\s*(?:获取定位|重置)\s*", t)[0].strip()
    parts = [p for p in re.split(r"[/\s]+", t) if p]
    if len(parts) >= 4:
        return "/".join(parts[:3]) + "/***"
    if len(parts) >= 2:
        return "/".join(parts[:2]) + "/***"
    return _mask(t, 1)


def masked_summary(cfg):
    """用于日志的脱敏提交内容摘要。"""
    fields = cfg.get("fields")
    if fields:
        parts = []
        for item in fields:
            ftype = str(item.get("type", "text")).lower()
            if ftype == "location":
                parts.append("%s=已定位" % item.get("title"))
            else:
                parts.append("%s=%s" % (item.get("title"), _mask(item.get("value", ""))))
        return "，".join(parts)
    return "姓名=%s，班级=%s，是否在校=%s" % (
        _mask(cfg.get("name")), _mask(cfg.get("class_name")), cfg.get("in_school"))


def _log_value(cfg, raw, mask_fn=None):
    if bool(cfg.get("mask_logs", True)):
        return (mask_fn or _mask)(raw)
    return raw


def fill_simple(page, title, value, mask=True):
    block = page.locator("div.question-main", has_text=title).first
    ta = block.locator("textarea").first
    ta.wait_for(state="visible", timeout=10000)
    if ta.is_disabled():
        raise RuntimeError("“%s”输入框仍为只读，登录状态可能无效" % title)
    ta.click()
    ta.fill(value)
    page.keyboard.press("Tab")
    page.wait_for_timeout(300)
    actual = ta.input_value()
    if actual.strip() != value.strip():
        shown_v = _mask(value) if mask else value
        shown_a = _mask(actual) if mask else actual
        raise RuntimeError("“%s”填写后校验不一致：期望 %r，实际 %r（可能超出字数限制）" % (title, shown_v, shown_a))
    dismiss_history_dropdown(page)
    log("已填写 %s：%s" % (title, _mask(value) if mask else value))


def choose_radio(page, title, option):
    dismiss_history_dropdown(page)
    block = page.locator("div.question-main", has_text=title).first
    opts = block.locator("[role='radio']")
    target = opts.filter(has_text=re.compile(r"^\s*" + re.escape(option) + r"\s*$"))
    if target.count() == 0:
        target = opts.filter(has_text=option)
    el = target.first
    el.wait_for(state="visible", timeout=10000)
    checked = None
    for attempt in range(4):
        try:
            if attempt == 0:
                el.scroll_into_view_if_needed()
                el.click(timeout=8000)
            elif attempt == 1:
                # 再清一次可能弹出的历史记录浮层，重新滚动后点击
                dismiss_history_dropdown(page)
                el.scroll_into_view_if_needed()
                el.click(timeout=6000)
            elif attempt == 2:
                log("常规点击未选中“%s”，改用脚本点击重试..." % option)
                el.evaluate("el => el.click()")
            else:
                log("脚本点击仍未选中“%s”，改用键盘空格选择重试..." % option)
                el.evaluate("el => el.focus()")
                page.keyboard.press("Space")
        except PlaywrightError as e:
            log("第 %d 次点击“%s”失败：%s" % (attempt + 1, option, str(e).splitlines()[0]))
        page.wait_for_timeout(600)
        try:
            checked = el.get_attribute("aria-checked")
        except PlaywrightError:
            checked = None
        if checked == "true":
            break
    if checked != "true":
        raise RuntimeError("“%s”选择“%s”后未变为选中状态（aria-checked=%s）" % (title, option, checked))
    log("已选择 %s：%s" % (title, option))


def fill_location(page, block, wait_seconds=40, mask=True):
    loc = block.locator(".form-location").first
    if loc.count() == 0:
        raise RuntimeError("未找到“地理位置”题目区域")
    cur = " ".join(loc.inner_text().split())
    if cur and "定位当前位置" not in cur and "请选择位置" not in cur:
        if "失败" in cur:
            raise RuntimeError("定位区域显示失败信息：%s" % cur[:80])
        log("地理位置已有内容：%s" % (_mask_location(cur) if mask else cur[:80]))
        return cur

    trigger = block.locator(".form-location-main").first
    if trigger.count() == 0:
        trigger = block.get_by_text("定位当前位置").first
    trigger.scroll_into_view_if_needed()
    trigger.click(timeout=10000)
    log("已点击“定位当前位置”，等待浏览器返回定位结果...")

    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        page.wait_for_timeout(800)
        try:
            t = " ".join(loc.inner_text().split())
        except PlaywrightError:
            t = ""
        if not t:
            continue
        if any(k in t for k in ("定位当前位置", "正在定位", "定位中")):
            continue
        if any(k in t for k in ("失败", "错误", "重试")):
            raise RuntimeError("定位失败：%s（请确认电脑已联网，并在浏览器弹窗中允许定位）" % t[:100])
        log("定位成功：%s" % (_mask_location(t) if mask else t[:100]))
        return t
    raise RuntimeError(
        "点击“定位当前位置”后 %d 秒内未获取到位置。常见原因：系统定位服务不可用、定位权限被拒、网络问题。"
        "可先运行「测试填写.bat」观察浏览器里的提示。" % wait_seconds
    )


def _find_submit_button(page):
    for sel in ("button:visible", "[role='button']:visible", "[class*='submit']:visible", "[class*='dui-button']:visible"):
        cands = page.locator(sel).filter(has_text=re.compile(r"提交"))
        n = cands.count()
        for i in range(n):
            el = cands.nth(i)
            try:
                if not el.is_visible():
                    continue
                txt = " ".join(el.inner_text().split())
                if "提交" in txt and "重新填写" not in txt:
                    return el
            except PlaywrightError:
                continue
    fallback = page.get_by_text("提交", exact=True)
    for i in range(fallback.count()):
        el = fallback.nth(i)
        try:
            if el.is_visible():
                return el
        except PlaywrightError:
            continue
    return None


def user_idle_seconds():
    """返回距离最后一次键盘/鼠标操作过去了多少秒；取不到时返回 None。"""
    try:
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return max(0.0, (ctypes.windll.kernel32.GetTickCount() - info.dwTime) / 1000.0)
    except Exception:
        return None


def maybe_after_success(cfg, args):
    """定时任务(--scheduled)成功提交后，按配置自动休眠或关机；手动运行不执行。"""
    action = str(cfg.get("after_success_action") or "none").strip().lower()
    if action not in ("hibernate", "shutdown"):
        return
    name = "休眠" if action == "hibernate" else "关机"
    if not args.scheduled:
        log("手动运行不执行自动%s（只有定时任务运行时才执行）。" % name)
        return
    try:
        idle_limit = max(0, int(cfg.get("idle_skip_hibernate_seconds", 90)))
    except (TypeError, ValueError):
        idle_limit = 90
    if action == "hibernate":
        idle = user_idle_seconds()
        if idle is not None and idle < idle_limit:
            log("检测到你正在使用电脑（%.0f 秒前有键鼠操作，阈值 %d 秒），本次已提交成功，不执行自动休眠。"
                % (idle, idle_limit))
            return
    try:
        if action == "hibernate":
            log("提交成功，3 秒后自动休眠（需已执行 powercfg /hibernate on 开启休眠）。")
            time.sleep(3)
            subprocess.Popen(["shutdown", "/h"])
        else:
            try:
                delay_s = max(0, min(3600, int(cfg.get("shutdown_delay_seconds", 30))))
            except (TypeError, ValueError):
                delay_s = 30
            log("提交成功，%d 秒后自动关机；如需取消请在命令行运行 shutdown /a。" % delay_s)
            subprocess.Popen(["shutdown", "/s", "/t", str(delay_s), "/c",
                              "收集表已自动填写，%d 秒后关机。取消请运行 shutdown /a" % delay_s])
    except Exception as e:
        log("调用自动%s失败：%r" % (name, e))


def page_shows_submitted(body_text):
    """页面是否处于“已提交/已填写过”的结果状态（提交前用它判断避免重复提交）。

    不再单独用宽泛的“已提交”二字，而要求明确的“已填写过该收集表”等表述，
    或“已提交”与“生成凭证/查看详情/复制此表”等结果页特征同时出现。
    """
    body = body_text or ""
    if any(k in body for k in ALREADY_WORDS):
        return True
    return "已提交" in body and any(k in body for k in RESULT_HINTS)


def body_indicates_success(body_text):
    """提交后页面文字是否表示提交成功。"""
    return any(k in (body_text or "") for k in SUCCESS_WORDS) or page_shows_submitted(body_text)


def verify_already_submitted(ctx, url, wait_seconds=15):
    """提交结果不确定时，另开页面重新打开表单，检查是否已显示“已提交/已填写过”。"""
    check_page = ctx.new_page()
    try:
        try:
            check_page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except PlaywrightError:
            return False
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            check_page.wait_for_timeout(700)
            try:
                body = check_page.locator("body").inner_text()
            except PlaywrightError:
                body = ""
            if body_indicates_success(body) or page_shows_submitted(body):
                return True
            try:
                if check_page.locator("div.question-main").count() > 0:
                    # 表单已加载为可填写状态，说明尚未提交成功
                    return False
            except PlaywrightError:
                pass
        return False
    finally:
        try:
            check_page.close()
        except Exception:
            pass


def submission_summary(cfg):
    """返回本次提交内容的简短描述（用于日志）。"""
    fields = cfg.get("fields")
    if fields:
        parts = []
        for item in fields:
            ftype = str(item.get("type", "text")).lower()
            if ftype == "location":
                parts.append("%s=已定位" % item.get("title"))
            else:
                parts.append("%s=%s" % (item.get("title"), item.get("value", "")))
        return "，".join(parts)
    return "姓名=%s，班级=%s，是否在校=%s" % (cfg.get("name"), cfg.get("class_name"), cfg.get("in_school"))


def submit_form(page):
    btn = _find_submit_button(page)
    if btn is None:
        raise RuntimeError("未找到“提交”按钮（可能页面结构变化或登录失效）")
    requests = []

    def _on_response(resp):
        try:
            if resp.request.method in ("POST", "PUT"):
                requests.append("%s %s -> HTTP %s" % (
                    resp.request.method, resp.url.split("?")[0][:120], resp.status))
        except Exception:
            pass

    page.on("response", _on_response)
    btn.scroll_into_view_if_needed()
    btn.click(timeout=15000)
    log("已点击提交，等待结果...")
    page.wait_for_timeout(1200)

    # 部分收集表点击提交后会弹出二次确认框
    for sel in ("[role='dialog'] button:visible", ".dui-modal button:visible", ".dui-dialog button:visible"):
        d = page.locator(sel).filter(has_text=re.compile(r"确认|确定|提交"))
        try:
            if d.count() > 0:
                d.first.click(timeout=3000)
                log("已点击二次确认弹窗")
                break
        except PlaywrightError:
            pass

    deadline = time.time() + 20
    body = ""
    while time.time() < deadline:
        page.wait_for_timeout(700)
        try:
            body = page.locator("body").inner_text()
        except PlaywrightError:
            body = ""
        if body_indicates_success(body):
            return True, body
    if requests:
        log("提交后的请求记录（供排查）：" + "；".join(requests[-5:]))
    hints = [k for k in VALIDATION_HINTS if k in body]
    if hints:
        log("页面上出现了表单校验提示词：%s" % "、".join(hints))
    return False, body


def cmd_login(cfg):
    url = str(cfg.get("form_url", "")).strip()
    url_err = check_form_url(url)
    if url_err:
        msg = "config.json 里的 form_url 未填写或不合法：%s" % url_err
        log("失败：" + msg)
        alert("收集表自动填写配置错误", msg, bool(cfg.get("alert_on_failure", True)))
        return 1
    log("打开浏览器，准备登录腾讯文档...")
    with sync_playwright() as p:
        ctx = launch_context(p, cfg, headless=False)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            open_form(page, url)
            if page_state(page) == "ready":
                log("当前登录状态仍然有效，无需重新登录。")
                return 0

            # 1. 点击“登录腾讯文档”弹出登录框
            try:
                btn = page.get_by_role("button", name="登录腾讯文档").first
                if not btn.is_visible():
                    btn = page.get_by_text("登录腾讯文档", exact=True).first
                btn.click(timeout=8000)
                page.wait_for_timeout(1200)
            except Exception as e:
                log("未能自动点击“登录腾讯文档”按钮（%s），请在浏览器窗口里手动点击登录。" % e)

            # 服务协议交由用户本人在登录窗口中阅读并勾选，脚本不代为勾选/同意
            log("请先在浏览器窗口中自行阅读并勾选服务协议（若二维码被遮挡，勾选后二维码才会显示）。")

            log(">>> 请用手机微信扫描弹窗里的二维码（想用 QQ 就先点窗口里的“QQ登录”再扫）；登录成功后窗口会自动关闭，最多等待 5 分钟...")

            deadline = time.time() + 300
            last_reopen = time.time()
            while time.time() < deadline:
                if not ctx.pages:
                    log("浏览器窗口被关闭，登录已取消；重新运行「登录.bat」可再扫一次。")
                    return 2
                page = ctx.pages[0]
                try:
                    page.wait_for_timeout(1500)
                except PlaywrightError:
                    continue
                logged = False
                for pg in ctx.pages:
                    try:
                        if "/form/page/" in (pg.url or "") and page_state(pg) == "ready":
                            logged = True
                            break
                    except PlaywrightError:
                        continue
                if logged:
                    try:
                        page.wait_for_timeout(1500)
                    except PlaywrightError:
                        pass
                    log("登录成功！登录状态已保存到 browser_profile 文件夹，之后运行不用再扫码（直到登录过期）。")
                    return 0
                # 扫码后页面有时会跳到腾讯文档首页，定时重新打开收集表确认登录态
                try:
                    cur_url = page.url or ""
                except PlaywrightError:
                    cur_url = ""
                if time.time() - last_reopen > 8 and "/form/page/" not in cur_url:
                    last_reopen = time.time()
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        page.locator("div.question-main").first.wait_for(state="visible", timeout=15000)
                        page.wait_for_timeout(1500)
                        if page_state(page) == "ready":
                            log("登录成功！登录状态已保存到 browser_profile 文件夹，之后运行不用再扫码（直到登录过期）。")
                            return 0
                    except Exception:
                        pass
            log("等待登录超时（5 分钟），请重新运行「登录.bat」扫码。")
            return 2
        except PlaywrightError as e:
            log("登录过程浏览器被关闭或出错：%s" % e)
            return 2
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def cmd_fill(cfg, args):
    url = cfg["form_url"]
    headless = bool(cfg.get("headless", False)) and not args.headed
    do_alert = bool(cfg.get("alert_on_failure", True)) and not args.no_alert
    validate_for_fill(cfg)
    fields_cfg = cfg.get("fields")
    expected_q = max(1, len(fields_cfg)) if isinstance(fields_cfg, list) and fields_cfg else 4

    today = datetime.now().strftime("%Y-%m-%d")
    if not args.dry_run and not args.force and MARKER_PATH.exists():
        try:
            if MARKER_PATH.read_text(encoding="utf-8").strip() == today:
                log("今日（%s）已成功提交过，跳过本次运行；如需重填请运行 --force。" % today)
                return 0
        except OSError:
            pass

    # 防止“前一天错过、第二天白天开机被任务计划补跑”导致白天误交
    try:
        guard_hour = int(cfg.get("no_run_before_hour") or 0)
    except (TypeError, ValueError):
        guard_hour = 0
    if not args.dry_run and not args.force and not args.anytime and 0 < guard_hour <= 23 and datetime.now().hour < guard_hour:
        log("当前时间早于 %02d:00，判定为补跑旧任务，跳过本次运行（如需强制填写请加 --force）。" % guard_hour)
        return 0

    with sync_playwright() as p:
        ctx = launch_context(p, cfg, headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            # 从休眠唤醒后网络可能还没连上，打开页面失败时重试几次
            last_err = None
            for _ in range(5):
                try:
                    open_form(page, url)
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    page.wait_for_timeout(5000)
            if last_err is not None:
                raise last_err
            state = page_state(page, expected_q)
            for _ in range(8):
                if state in ("ready", "need_login"):
                    break
                page.wait_for_timeout(500)
                state = page_state(page, expected_q)

            if state != "ready":
                shot = save_screenshot(page, cfg)
                msg = "腾讯文档未登录或登录状态已失效。请双击「登录.bat」用微信/QQ 重新扫码登录后再试。"
                log("失败：" + msg + " 截图：" + shot)
                alert("收集表自动填写失败", msg + "\n截图：" + shot, do_alert)
                return 2

            try:
                body_text = page.locator("body").inner_text()
            except PlaywrightError:
                body_text = ""
            if page_shows_submitted(body_text):
                log("收集表提示你已经填写过该收集表，今日无需重复填写。")
                return 0
            if any(k in body_text for k in STOPPED_WORDS):
                msg = "收集表已停止收集或已结束，无法填写。"
                log("失败：" + msg)
                alert("收集表自动填写失败", msg, do_alert)
                return 4

            # 每日收集有固定开放时段（本表每天约 21:30–23:00）；显示“收集暂未开始”时刷新重试
            wait_until = time.time() + 150
            while "收集暂未开始" in body_text:
                if time.time() >= wait_until:
                    shot = save_screenshot(page, cfg)
                    msg = "当前不在收集开放时间内（页面显示“收集暂未开始”）。本表每日约 21:30–23:00 开放，定时任务会在 21:31 提交。"
                    log("失败：" + msg + " 截图：" + shot)
                    alert("收集表自动填写失败", msg + "\n截图：" + shot, do_alert)
                    return 5
                log("页面显示“收集暂未开始”，10 秒后刷新重试（最多等 2 分半）...")
                page.wait_for_timeout(10000)
                open_form(page, url)
                if page_state(page, expected_q) != "ready":
                    shot = save_screenshot(page, cfg)
                    msg = "刷新后腾讯文档登录状态失效，请重新运行「登录.bat」扫码。"
                    log("失败：" + msg + " 截图：" + shot)
                    alert("收集表自动填写失败", msg + "\n截图：" + shot, do_alert)
                    return 2
                try:
                    body_text = page.locator("body").inner_text()
                except PlaywrightError:
                    body_text = ""

            # 定时任务可配置随机延迟，避免同一时刻大量并发提交
            try:
                max_delay = max(0, min(600, int(cfg.get("random_delay_seconds") or 0)))
            except (TypeError, ValueError):
                max_delay = 0
            if max_delay and args.scheduled and not args.dry_run:
                wait_s = random.randint(0, max_delay)
                if wait_s:
                    log("随机等待 %d 秒后开始填写（random_delay_seconds=%d）..." % (wait_s, max_delay))
                    page.wait_for_timeout(wait_s * 1000)

            # 按配置顺序填写题目：默认兼容旧版固定四题配置，也可用 fields 自定义任意表单
            mask_logs = bool(cfg.get("mask_logs", True))
            try:
                loc_timeout = max(5, min(300, int(cfg.get("location_timeout_seconds") or 40)))
            except (TypeError, ValueError):
                loc_timeout = 40
            fields = cfg.get("fields")
            if fields:
                for item in fields:
                    ftype = str(item.get("type", "text")).strip().lower()
                    title = str(item.get("title", "")).strip()
                    if ftype == "text":
                        fill_simple(page, title, str(item.get("value", "")).strip(), mask=mask_logs)
                    elif ftype == "radio":
                        choose_radio(page, title, str(item.get("value", "")).strip())
                    elif ftype == "location":
                        fill_location(page, page.locator("div.question-main", has_text=title).first,
                                      wait_seconds=loc_timeout, mask=mask_logs)
                    else:
                        raise RuntimeError("不支持的题目类型：%s（%s）" % (ftype, title))
            else:
                fill_simple(page, "姓名", str(cfg["name"]).strip(), mask=mask_logs)
                fill_simple(page, "班级", str(cfg["class_name"]).strip(), mask=mask_logs)
                choose_radio(page, "是否在校", cfg["in_school"])
                fill_location(page, page.locator("div.question-main", has_text="地理位置").first,
                              wait_seconds=loc_timeout, mask=mask_logs)

            summary = masked_summary(cfg) if mask_logs else submission_summary(cfg)
            log("填写内容摘要：%s" % summary)

            if args.dry_run:
                shot = save_screenshot(page, cfg)
                log("试填完成（未提交），截图：%s" % shot)
                if not headless and getattr(sys.stdin, "isatty", lambda: False)():
                    try:
                        input("请检查浏览器窗口里的填写结果，确认无误后按回车键关闭浏览器...")
                    except EOFError:
                        pass
                return 0

            ok, detail = submit_form(page)
            shot = save_screenshot(page, cfg, on_success=ok)
            if ok:
                MARKER_PATH.write_text(today, encoding="utf-8")
                log("收集表填写并提交成功（%s），截图：%s" % (summary, shot))
                maybe_after_success(cfg, args)
                return 0

            # 提交结果不确定：页面没出现明确的成功提示，先重新打开表单确认是否其实已提交，避免重复提交
            log("未检测到明确的成功提示，正在重新打开表单复核是否已经提交...")
            try:
                confirmed = verify_already_submitted(ctx, url)
            except Exception as ve:
                log("复核提交状态时出错：%r" % (ve,))
                confirmed = False
            if confirmed:
                MARKER_PATH.write_text(today, encoding="utf-8")
                log("复核结果：重新打开表单显示已提交，判定本次提交成功（%s），截图：%s" % (summary, shot))
                maybe_after_success(cfg, args)
                return 0
            msg = ("点击提交后未检测到成功提示，也无法确认是否已提交（可能必填校验/定位/网络/页面变化）。"
                   "为避免重复提交，本次不写入今日标记；请先打开收集表确认是否已提交，再决定是否手动补交。")
            log("结果未知：" + msg + " 页面文字：" + " ".join(detail.split())[:200])
            alert("收集表提交结果未知", msg + "\n截图：" + shot, do_alert)
            return 6
        except Exception as e:
            log("发生异常：" + repr(e) + "\n" + traceback.format_exc())
            try:
                shot = save_screenshot(page, cfg)
            except Exception:
                shot = "（截图失败）"
            alert("收集表自动填写失败", "%s\n截图：%s" % (e, shot), do_alert)
            return 3
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def _decode_console(raw):
    """解码命令行工具输出：不同 Windows 语言/编码下可能是 UTF-8 或 GBK。"""
    data = raw or b""
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("gbk", errors="ignore")


def _powercfg(argv):
    try:
        r = subprocess.run(["powercfg"] + argv, capture_output=True, timeout=15)
        out = _decode_console(r.stdout) + _decode_console(r.stderr)
        return r.returncode, out
    except Exception as e:
        return 1, str(e)


def _find_chrome_exe():
    roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    for root in roots:
        if not root:
            continue
        exe = Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if exe.exists():
            return exe
    return None


def cmd_inspect(cfg, args):
    """打印当前收集表的题目、题型与选项，便于适配其他表单或排查表单改版。"""
    url = str(cfg.get("form_url", "")).strip()
    url_err = check_form_url(url)
    if url_err:
        log("失败：config.json 里的 form_url 未填写或不合法：%s" % url_err)
        return 1
    headless = bool(cfg.get("headless", False)) and not args.headed
    with sync_playwright() as p:
        ctx = launch_context(p, cfg, headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            open_form(page, url)
            state = page_state(page)
            print("页面状态：%s" % state)
            if state != "ready":
                print("未登录或表单未加载，请先双击「登录.bat」扫码登录后再试。")
                return 2
            schema = page.evaluate("""() => {
                const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
                const qs = [...document.querySelectorAll('div.question-main')];
                return qs.map((q, i) => {
                    const titleEl = q.querySelector('[class*="question-title"] .question-title-text, [class*="title-text"], .question-title');
                    let title = clean(titleEl ? titleEl.innerText : '');
                    if (!title) {
                        const lines = (q.innerText || '').split('\\n').map(clean).filter(Boolean);
                        title = lines[1] || lines[0] || '';
                    }
                    const radios = [...q.querySelectorAll("[role='radio']")].map(e => clean(e.innerText)).filter(Boolean);
                    const checks = [...q.querySelectorAll("[role='checkbox']")].map(e => clean(e.innerText)).filter(Boolean);
                    const hasLocation = !!q.querySelector('.form-location');
                    const hasSelect = !!q.querySelector('select');
                    const hasText = !!q.querySelector('textarea') || q.querySelectorAll('input[type="text"], input:not([type])').length > 0;
                    let type = 'unknown';
                    if (hasLocation) type = 'location';
                    else if (radios.length) type = 'radio';
                    else if (checks.length) type = 'checkbox';
                    else if (hasSelect) type = 'select';
                    else if (hasText) type = 'text';
                    const out = {index: i + 1, title, type};
                    if (radios.length) out.options = radios;
                    if (checks.length) out.options = checks;
                    return out;
                });
            }""")
            print(json.dumps(schema, ensure_ascii=False, indent=2))
            out_path = BASE_DIR / "form_schema.json"
            out_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
            print("已把表单结构保存到：%s" % out_path)
            return 0
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def cmd_doctor(cfg, args):
    """一键体检：环境、配置、登录态、定位、定时任务、休眠与唤醒定时器。"""
    results = []

    def item(level, name, detail):
        results.append((level, name, detail))
        print("[%s] %s：%s" % (level, name, detail))

    if sys.version_info >= (3, 9):
        item("OK", "Python", "%s.%s.%s" % sys.version_info[:3])
    else:
        item("FAIL", "Python", "版本过低，需要 Python 3.9+（当前 %s）" % ".".join(map(str, sys.version_info[:3])))
    chrome = _find_chrome_exe()
    if chrome:
        item("OK", "Chrome", str(chrome))
    else:
        item("FAIL", "Chrome", "未在默认路径找到 Google Chrome，请安装或确认 channel=chrome 可用")

    try:
        validate_for_fill(cfg)
        shown = masked_summary(cfg) if bool(cfg.get("mask_logs", True)) else submission_summary(cfg)
        item("OK", "配置", "必填项完整；%s" % shown)
    except RuntimeError as e:
        item("FAIL", "配置", str(e))
    ov = cfg.get("geolocation_override")
    if ov:
        item("OK", "定位覆盖", "固定坐标 %s, %s" % (ov.get("latitude"), ov.get("longitude")))
    else:
        item("OK", "定位覆盖", "未设置，使用电脑真实定位")

    code, out = _run_schtasks(["/Query", "/TN", TASK_NAME, "/FO", "LIST"])
    if code == 0:
        detail = "任务 %s 已创建" % TASK_NAME
        m = re.search(r"(?:Next Run Time|下次运行时间)\s*[:：]\s*(.+)", out, re.I)
        if m:
            detail += "，下次运行：%s" % m.group(1).strip()
        item("OK", "定时任务", detail)
    else:
        item("WARN", "定时任务", "未找到任务 %s（双击「设置每日定时任务.bat」创建）" % TASK_NAME)

    code, out = _powercfg(["/a"])
    avail = re.split(r"没有以下睡眠状态|The following sleep states are not available", out)[0]
    if "休眠" in avail or "Hibernate" in avail:
        item("OK", "休眠", "已启用")
    else:
        item("WARN", "休眠", "未启用（管理员运行 powercfg /hibernate on）")
    code, out = _powercfg(["/q", "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE"])
    ac = re.search(r"(?:当前交流电源设置索引|AC Power Setting Index)[^\n]*?(0x[0-9a-fA-F]+)", out)
    dc = re.search(r"(?:当前直流电源设置索引|DC Power Setting Index)[^\n]*?(0x[0-9a-fA-F]+)", out)
    if ac and dc:
        ac_on = int(ac.group(1), 16) == 1
        dc_on = int(dc.group(1), 16) == 1
        if ac_on and dc_on:
            item("OK", "唤醒定时器", "交流/电池均已允许唤醒")
        else:
            item("WARN", "唤醒定时器", "未完全启用（交流=%s，电池=%s；需用 powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1 开启）"
                 % (ac.group(1), dc.group(1)))
    else:
        item("WARN", "唤醒定时器", "无法读取当前设置，请手动运行 powercfg /q SCHEME_CURRENT SUB_SLEEP RTCWAKE 查看")

    today = datetime.now().strftime("%Y-%m-%d")
    try:
        marked = MARKER_PATH.exists() and MARKER_PATH.read_text(encoding="utf-8").strip() == today
    except OSError:
        marked = False
    item("OK", "今日状态", ("今天（%s）已成功提交过" % today) if marked else "今天（%s）尚未提交" % today)

    url = str(cfg.get("form_url", "")).strip()
    url_err = check_form_url(url)
    if url_err:
        item("FAIL", "登录态", "form_url 不合法：" + url_err)
    else:
        try:
            with sync_playwright() as p:
                ctx = launch_context(p, cfg, headless=True)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    state = page_state(page)
                    for _ in range(20):
                        if state in ("ready", "need_login"):
                            break
                        page.wait_for_timeout(500)
                        state = page_state(page)
                    qcount = page.locator("div.question-main").count()
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
            if state == "ready":
                item("OK", "登录态", "有效，表单已加载（共 %d 题）" % qcount)
            elif state == "need_login":
                item("FAIL", "登录态", "未登录或已过期，请双击「登录.bat」重新扫码")
            else:
                item("WARN", "登录态", "页面未就绪（网络问题、链接错误或页面结构变化，可运行 --inspect 查看）")
        except Exception as e:
            item("WARN", "登录态", "检查失败：%s（可能浏览器配置被占用，可先关闭残留 Chrome 窗口）"
                 % str(e).splitlines()[0][:120])

    bad = [r for r in results if r[0] == "FAIL"]
    warn = [r for r in results if r[0] == "WARN"]
    print("体检完成：%d 项通过，%d 项警告，%d 项失败。" % (len(results) - len(bad) - len(warn), len(warn), len(bad)))
    return 0 if not bad else 1


def build_task_xml(run_time, exe=None):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", (run_time or "").strip())
    if not m:
        raise ValueError("时间格式应为 HH:MM，例如 21:30")
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("时间超出范围，应在 00:00 ~ 23:59 之间")
    if exe is None:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pythonw) if pythonw.exists() else sys.executable
    script = str(BASE_DIR / "auto_checkin.py")
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    user_id = "%s\\%s" % (domain, user) if domain else user
    start = datetime.now().replace(hour=hh, minute=mm, second=0, microsecond=0)
    if start <= datetime.now():
        start += timedelta(days=1)
    start_boundary = start.strftime("%Y-%m-%dT%H:%M:%S")

    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>腾讯文档收集表自动填写</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user_id}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>PT15M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
""".format(
        start=start_boundary,
        user_id=xml_escape(user_id),
        exe=xml_escape(exe),
        args=xml_escape('"%s" --scheduled' % script),
        workdir=xml_escape(str(BASE_DIR)),
    )


def _run_schtasks(argv):
    r = subprocess.run(["schtasks"] + argv, capture_output=True)
    out = _decode_console(r.stdout) + _decode_console(r.stderr)
    return r.returncode, out.strip()


def cmd_install_task(run_time="", do_alert=True):
    if not run_time:
        try:
            run_time = input("请输入每天自动填写的时间（24 小时制，例如 21:30）：").strip()
        except EOFError:
            return 1
    while True:
        try:
            xml = build_task_xml(run_time)
            break
        except ValueError as e:
            log(str(e))
            try:
                run_time = input("请重新输入时间（例如 21:30）：").strip()
            except EOFError:
                return 1
    fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="tdoc_task_")
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-16") as f:
            f.write(xml)
        code, out = _run_schtasks(["/Create", "/TN", TASK_NAME, "/XML", tmp, "/F"])
        if out:
            print(out)
        if code == 0:
            hhmm = re.search(r"<StartBoundary>[^T]+T(\d{2}:\d{2})", xml).group(1)
            log("定时任务创建成功：每天 %s 自动填写收集表（任务名：%s）。" % (hhmm, TASK_NAME))
            log("要让电脑“关机/休眠”状态下也能自动填写，二选一：")
            log("A. 休眠唤醒（BIOS 没有定时开机的机型推荐）：以管理员身份运行 powercfg /hibernate on 开启休眠，"
                "并启用“允许使用唤醒定时器”；之后用“休眠”代替关机，插着电源即可，任务到点会自动唤醒并填写。")
            log("   想填完自动回到休眠：把 config.json 里的 after_success_action 改成 hibernate。")
            log("B. BIOS 定时开机：进 BIOS 把 RTC/定时开机设成每天 %s 左右，并开启 Windows 自动登录"
                "（Win+R 运行 netplwiz 取消勾选密码框）。" % _minus_minutes(hhmm, 5))
            log("提醒：当前电源方案若禁用了“允许使用唤醒定时器”，唤醒会失败，需要启用（见使用说明）。")
            return 0
        log("定时任务创建失败，请查看上方输出（可能需要以管理员身份运行）。")
        alert("收集表定时任务创建失败", "请查看窗口中的错误信息，或尝试右键以管理员身份运行「设置每日定时任务.bat」。", do_alert)
        return 1
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _minus_minutes(hhmm, minutes):
    hh, mm = map(int, hhmm.split(":"))
    total = (hh * 60 + mm - minutes) % (24 * 60)
    return "%02d:%02d" % (total // 60, total % 60)


def cmd_remove_task():
    code, out = _run_schtasks(["/Delete", "/TN", TASK_NAME, "/F"])
    if out:
        print(out)
    if code == 0:
        log("定时任务已删除（任务名：%s）。" % TASK_NAME)
        return 0
    log("删除定时任务失败或任务不存在，请查看上方输出。")
    return 1


def main():
    parser = argparse.ArgumentParser(description="腾讯文档收集表自动填写")
    parser.add_argument("--login", action="store_true", help="扫码登录并保存登录状态")
    parser.add_argument("--dry-run", action="store_true", help="试填但不提交")
    parser.add_argument("--headed", action="store_true", help="强制显示浏览器窗口")
    parser.add_argument("--force", action="store_true", help="忽略“今日已提交”标记，强制提交")
    parser.add_argument("--anytime", action="store_true", help="忽略“几点之前不填写”的保护，手动随时可填")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-alert", action="store_true", help="失败时不弹出消息框")
    parser.add_argument("--config", default=str(CONFIG_PATH), help="配置文件路径")
    parser.add_argument("--install-task", nargs="?", const="", default=None, metavar="HH:MM", help="设置每日定时任务")
    parser.add_argument("--remove-task", action="store_true", help="删除定时任务")
    parser.add_argument("--doctor", action="store_true", help="一键体检：环境/配置/登录态/定时任务/休眠与唤醒")
    parser.add_argument("--inspect", action="store_true", help="查看并保存当前表单的题目、题型和选项（form_schema.json）")
    args = parser.parse_args()

    if args.install_task is not None:
        return cmd_install_task(args.install_task, not args.no_alert)
    if args.remove_task:
        return cmd_remove_task()

    try:
        cfg = load_config(args.config)
    except Exception as e:
        log("读取配置失败：" + str(e))
        return 1

    if args.login:
        return cmd_login(cfg)

    if args.doctor:
        return cmd_doctor(cfg, args)
    if args.inspect:
        return cmd_inspect(cfg, args)

    try:
        return cmd_fill(cfg, args)
    except RuntimeError as e:
        log("配置错误：" + str(e))
        alert("收集表自动填写配置错误", str(e), bool(cfg.get("alert_on_failure", True)) and not args.no_alert)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
