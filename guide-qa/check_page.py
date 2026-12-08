#!/usr/bin/env python3
"""Smoke-test Digital Skill in Chromium. Does not publish or call third-party services.

Run with a local HTTP server already running:
  GUIDE_BASE_URL=http://127.0.0.1:8765 SCREENSHOT_DIR=artifacts python check_page.py
Requires: playwright and its Chromium browser (python -m playwright install chromium).
"""

import json
import os
import sys
import traceback
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright


BASE_URL = os.environ.get("GUIDE_BASE_URL", "http://127.0.0.1:8765").rstrip("/") + "/"
OUTPUT = Path(os.environ.get("SCREENSHOT_DIR", "page-check-artifacts")).resolve()
OUTPUT.mkdir(parents=True, exist_ok=True)
VIDEO_IDS = ["WMkhmypnuVg", "hesmxo2It8Q", "Eiz9NnIvDRI"]
TELEGRAM = "https://t.me/online_ekc"
ORIGIN = urlparse(BASE_URL).netloc
report = {"url": BASE_URL, "status": "running", "viewports": []}


def own_url(url):
    return bool(url) and urlparse(url).netloc == ORIGIN


def video_id(url):
    parsed = urlparse(url)
    if parsed.hostname == "youtu.be":
        return parsed.path.strip("/")
    if parsed.path.startswith(("/shorts/", "/embed/")):
        return parsed.path.strip("/").split("/")[1]
    return parse_qs(parsed.query).get("v", [None])[0]


def check_viewport(browser, name, width, height):
    result = {"name": name, "width": width, "height": height, "checks": [],
              "console_errors": [], "page_errors": [], "failed_requests": [],
              "blocked_external_requests": []}
    report["viewports"].append(result)
    context = browser.new_context(
        viewport={"width": width, "height": height}, device_scale_factor=1,
        is_mobile=width < 700, has_touch=width < 700,
        color_scheme="dark", reduced_motion="reduce", accept_downloads=True,
        permissions=["clipboard-read", "clipboard-write"],
    )

    def network(route):
        url = route.request.url
        if urlparse(url).scheme in ("http", "https") and not own_url(url):
            result["blocked_external_requests"].append(url)
            route.abort("blockedbyclient")
        else:
            route.continue_()

    context.route("**/*", network)
    page = context.new_page()
    page.set_default_timeout(10000)
    page.on("pageerror", lambda error: result["page_errors"].append(str(error)))
    page.on("console", lambda message: result["console_errors"].append({
        "text": message.text, "location": message.location,
    }) if message.type == "error" and own_url(message.location.get("url", "")) else None)
    page.on("requestfailed", lambda request: result["failed_requests"].append({
        "url": request.url, "failure": request.failure,
    }) if own_url(request.url) else None)

    def check(label, action):
        try:
            detail = action()
            entry = {"check": label, "passed": True}
            if detail is not None:
                entry["detail"] = detail
            result["checks"].append(entry)
            print(f"PASS [{name}] {label}", flush=True)
        except Exception as error:
            result["checks"].append({"check": label, "passed": False,
                "error": str(error), "traceback": traceback.format_exc(limit=5)})
            print(f"FAIL [{name}] {label}: {error}", flush=True)

    def load():
        response = page.goto(BASE_URL, wait_until="networkidle", timeout=30000)
        assert response and response.ok, f"HTTP status: {response.status if response else 'no response'}"
        expect(page.locator("h1")).to_be_visible()
        assert "Digital" in page.title(), page.title()

    def telegram():
        links = page.locator('a[href^="https://t.me/"]')
        assert links.count() > 0, "No Telegram CTA found"
        actual = links.evaluate_all("nodes => nodes.map(node => node.href)")
        assert all(url == TELEGRAM for url in actual), actual
        expect(page.locator("#channel-link")).to_be_visible()
        assert page.locator("#channel-link").get_attribute("href") == TELEGRAM
        return actual

    def no_overflow():
        sizes = page.evaluate("""() => ({ viewport: innerWidth,
            document: document.documentElement.scrollWidth, body: document.body.scrollWidth })""")
        if max(sizes["document"], sizes["body"]) > sizes["viewport"] + 1:
            offenders = page.evaluate("""() => [...document.querySelectorAll('body *')]
              .map(el => ({ tag: el.tagName, id: el.id, class: el.className,
                left: el.getBoundingClientRect().left, right: el.getBoundingClientRect().right }))
              .filter(el => el.right > innerWidth + 1 || el.left < -1).slice(0, 15)""")
            raise AssertionError(f"Horizontal overflow: {sizes}; candidates: {offenders}")
        return sizes

    def readable_light_page():
        data = page.evaluate("""() => {
          const styles = ['body', '.hero-intro', '.task-description', '.access-note p'].map(selector => {
            const el = document.querySelector(selector); const css = getComputedStyle(el);
            return {selector, fontSize: parseFloat(css.fontSize), color: css.color, background: css.backgroundColor};
          });
          return {styles, background: getComputedStyle(document.body).backgroundColor,
            visibleText: document.querySelector('main').innerText};
        }""")
        import re
        def rgb(value):
            return [float(x)/255 for x in re.findall(r"[0-9.]+", value)[:3]]
        def luminance(values):
            linear = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in values]
            return sum(a*b for a,b in zip(linear,[.2126,.7152,.0722]))
        background_l = luminance(rgb(data['background']))
        assert background_l > .8, data['background']
        for item in data['styles']:
            assert item['fontSize'] >= 18, item
            ratio = (background_l+.05)/(luminance(rgb(item['color']))+.05)
            assert ratio >= 4.5, (item, ratio)
        words = len(data['visibleText'].split())
        assert words < 850, ('Visible copy too long', words)
        assert not re.search(r"\b(?:VRAM|FP8|GPU|CLI|RunPod)\b|pip install", data['visibleText']), 'Technical setup leaked into visible text'
        return {'body_background':data['background'], 'font_sizes':[{k:item[k] for k in ('selector','fontSize')} for item in data['styles']], 'visible_words':words}

    def three_tasks():
        expect(page.locator('.task-card')).to_have_count(3)
        expect(page.locator('.task-details[open]')).to_have_count(0)
        assert 'Work' in page.locator('main').inner_text() or 'Codex' in page.locator('main').inner_text()
        for key in ['setup','first-video','refine']:
            text = page.locator(f'#prompt-{key}').text_content().strip()
            assert len(text) > 400, (key, len(text))
            button = page.locator(f'#copy-{key}')
            bounds = button.bounding_box()
            assert bounds and bounds['height'] >= 48, bounds
        return {'tasks':3, 'long_prompts_collapsed':True}

    def clipboard():
        assert page.evaluate('window.isSecureContext && Boolean(navigator.clipboard)'), 'Clipboard requires localhost or HTTPS'
        for key in ['setup','first-video','refine']:
            expected = page.locator(f'#prompt-{key}').text_content().strip()
            page.locator(f'#copy-{key}').click()
            page.wait_for_function('async text => (await navigator.clipboard.readText()) === text', arg=expected)
            expect(page.locator(f'#details-{key}')).not_to_have_attribute('open','')
        page.locator('#details-setup summary').click()
        expect(page.locator('#prompt-setup')).to_be_visible()
        page.locator('#details-setup summary').click()
        expect(page.locator('#prompt-setup')).to_be_hidden()

    def clipboard_fallback():
        fallback = context.new_page()
        try:
            fallback.add_init_script("""Object.defineProperty(navigator,'clipboard',{value:{writeText:async()=>{throw new Error('test denied')}}});document.execCommand=()=>false;""")
            fallback.goto(BASE_URL,wait_until='domcontentloaded')
            expected = fallback.locator('#prompt-setup').text_content().strip()
            fallback.locator('#copy-setup').click()
            expect(fallback.locator('#copy-fallback')).to_be_visible()
            expect(fallback.locator('#copy-fallback-text')).to_have_value(expected)
            fallback.locator('#select-copy-text').click()
            selection = fallback.locator('#copy-fallback-text').evaluate('el=>({start:el.selectionStart,end:el.selectionEnd,length:el.value.length})')
            assert selection['start']==0 and selection['end']==selection['length'], selection
            fallback.keyboard.press('Escape')
            expect(fallback.locator('#copy-fallback')).to_be_hidden()
            return {'manual_copy_available':True,'characters':len(expected)}
        finally:
            fallback.close()

    def videos():
        cards = page.locator("#video-grid .video-card")
        expect(cards).to_have_count(3)
        expect(page.locator("#video-player iframe")).to_have_count(0)
        for index, expected in enumerate(VIDEO_IDS):
            source = cards.nth(index).locator(".video-external")
            assert video_id(source.get_attribute("href")) == expected, source.get_attribute("href")
            assert source.get_attribute("target") == "_blank", "YouTube fallback must open separately"
            cards.nth(index).locator(".video-button").click()
            expect(page.locator("#video-dialog")).to_be_visible()
            frame = page.locator("#video-player iframe")
            expect(frame).to_have_count(1)
            src = frame.get_attribute("src")
            assert video_id(src) == expected, src
            assert urlparse(src).hostname in ("www.youtube-nocookie.com", "www.youtube.com"), src
            assert video_id(page.locator("#video-source-link").get_attribute("href")) == expected
            page.keyboard.press("Escape")
            expect(page.locator("#video-dialog")).to_be_hidden()
            expect(frame).to_have_count(0)

    def clean_errors():
        assert not result["page_errors"], result["page_errors"]
        assert not result["console_errors"], result["console_errors"]
        assert not result["failed_requests"], result["failed_requests"]

    try:
        for label, action in [("Page loads", load), ("Correct Telegram CTA", telegram),
            ("Light, readable layout and short visible copy", readable_light_page),
            ("Three large copy actions, details collapsed", three_tasks),
            ("No horizontal overflow", no_overflow),
            ("All three full prompts copy correctly", clipboard),
            ("Manual copy fallback works", clipboard_fallback),
            ("Three lazy video embeds and Escape close", videos),
            ("No own-page errors", clean_errors)]:
            check(label, action)

        def screenshots():
            page.reload(wait_until="networkidle")
            page.evaluate("window.scrollTo({top:0, left:0, behavior:'instant'})")
            page.wait_for_function("window.scrollY === 0")
            page.evaluate("document.fonts.ready")
            hero = OUTPUT / f"preview-{name}.png"
            tasks = OUTPUT / f"tasks-{name}.png"
            page.screenshot(path=str(hero), full_page=False, animations="disabled")
            page.locator('#task-setup').scroll_into_view_if_needed()
            page.screenshot(path=str(tasks), full_page=False, animations="disabled")
            return [str(hero),str(tasks)]

        check("Hero and task screenshots", screenshots)
        check("Final layout has no horizontal overflow", no_overflow)
    finally:
        result["passed"] = all(entry["passed"] for entry in result["checks"])
        context.close()


try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for args in [("mobile", 390, 844), ("small-phone", 360, 800), ("desktop", 1440, 1000)]:
                check_viewport(browser, *args)
        finally:
            browser.close()
    report["status"] = "passed" if all(item["passed"] for item in report["viewports"]) else "failed"
except Exception as error:
    report["status"] = "failed"
    report["fatal_error"] = str(error)
    report["traceback"] = traceback.format_exc(limit=8)
finally:
    report_path = OUTPUT / "page-check-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {report_path}", flush=True)

sys.exit(0 if report["status"] == "passed" else 1)
