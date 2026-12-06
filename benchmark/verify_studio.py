"""Exercise the existing local demo through Chromium. Requires Playwright and Chrome."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
demo = json.loads((root / "api/tmp/pro-demo.json").read_text(encoding="utf8"))
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(channel="chrome", headless=True)
    page = browser.new_page(locale="zh-CN", viewport={"width":1440, "height":960})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://127.0.0.1:3000/home?login=1")
    page.get_by_placeholder("登录/注册账号").fill(demo["email"])
    page.get_by_placeholder("账号密码", exact=True).fill(demo["password"])
    page.locator("button.login-submit-btn").click()
    page.wait_for_function("Boolean(JSON.parse(localStorage.getItem('credential') || '{}').access_token)")
    page.goto("http://127.0.0.1:3000/space/apps/" + demo["app_id"])
    page.get_by_text("研究工作台", exact=True).click(timeout=45000)
    page.get_by_placeholder("比较已绑定知识库中的两份方案，并引用原文").fill(
        "Compare the audit retention periods of Aster Core and Aster Plus. Cite the exact sentences.")
    page.get_by_role("button", name="开始研究").click()
    page.get_by_text("必答项核对", exact=True).wait_for(timeout=240000)
    assert page.get_by_text("已回答", exact=False).count() == 2
    for quote in ("Aster Core retains audit logs for 7 days.", "Aster Plus retains audit logs for 30 days."):
        assert page.get_by_text(quote, exact=True).first.is_visible()
    page.locator("button.citation:visible").first.click()
    source = page.get_by_text("打开来源文档", exact=True)
    assert source.is_visible() and source.get_attribute("href")
    page.screenshot(path=root/"docs/openagent-pro/screenshots/coverage-report.png")
    source.click()
    page.wait_for_url("**/segments**", timeout=20000)
    assert not errors and not page.locator("vite-error-overlay").count()
    print("Verified both retention claims, coverage states, and source navigation.")
    browser.close()
