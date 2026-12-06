"""Record the synthetic demo in the local OpenAgent studio. No credentials are logged."""
import argparse
import io
import json
from pathlib import Path
from playwright.sync_api import sync_playwright
from PIL import Image

root=Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--out",type=Path,default=root/"docs/payrecon/demo.gif")
args=parser.parse_args()
login=json.loads((root/"api/tmp/pro-demo.json").read_text(encoding="utf8"))
frames=[]
with sync_playwright() as p:
    browser=p.chromium.launch(channel="chrome",headless=True)
    page=browser.new_page(locale="zh-CN",viewport={"width":1440,"height":900})
    errors=[]
    page.on("pageerror",lambda e: errors.append(str(e)))
    page.goto("http://127.0.0.1:3000/home?login=1")
    page.get_by_placeholder("登录/注册账号").fill(login["email"])
    page.get_by_placeholder("账号密码",exact=True).fill(login["password"])
    page.locator("button.login-submit-btn").click()
    page.wait_for_function("Boolean(JSON.parse(localStorage.getItem('credential') || '{}').access_token)")
    page.goto("http://127.0.0.1:3000/payrecon")
    token=page.evaluate("JSON.parse(localStorage.getItem('credential')).access_token")
    headers={"Authorization":"Bearer "+token}
    api="http://127.0.0.1:5001/payrecon"
    sample=page.request.post(api+"/demo",headers=headers,data={}).json()["data"]
    run=page.request.post(api+"/runs",headers=headers,data=sample).json()["data"]["run"]
    page.reload()
    page.get_by_role("button",name="工单",exact=True).click()
    page.get_by_role("combobox").select_option(run)
    def capture():
        frames.append(Image.open(io.BytesIO(page.locator("main.recon").screenshot())).convert("RGB"))
    capture()
    page.locator("button.case").filter(has_text="FEE_MISMATCH").first.click()
    capture()
    page.get_by_role("button",name="调查此工单").click()
    page.get_by_role("heading",name="调查结论").wait_for(timeout=270000)
    capture()
    page.get_by_text("原始凭证与计算过程",exact=True).click()
    page.get_by_text("原始凭证与计算过程",exact=True).scroll_into_view_if_needed()
    capture()
    evidence_button=page.locator("details").filter(has=page.locator("summary",has_text="原始凭证与计算过程")).get_by_role("button").first
    evidence_button.click()
    page.locator("pre").filter(has_text='"sha256"').first.wait_for()
    capture()
    page.get_by_label("人工复核记录").fill("合成演示：已核对费率版本、捕获分录和原始手续费行。")
    page.get_by_role("button",name="确认根因").click()
    page.get_by_role("button",name="关闭工单").wait_for()
    page.get_by_label("人工复核记录").fill("合成演示：复核结束。")
    page.get_by_role("button",name="关闭工单").click()
    page.get_by_text("合成演示：复核结束。",exact=False).first.wait_for()
    capture()
    page.goto("http://127.0.0.1:3000/payrecon/benchmark")
    page.get_by_role("heading",name="PayRecon 评测记录").wait_for()
    assert not errors, errors
    frames[0].save(args.out,save_all=True,append_images=frames[1:],duration=1900,loop=0)
    print("Verified demo import, reconciliation, queued investigation, report and evidence.")
    browser.close()
