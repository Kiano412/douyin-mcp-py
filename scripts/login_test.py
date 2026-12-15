"""本地登录测试：打开创作者中心，有头模式，等待扫码后报告登录状态。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from douyin_mcp.browser import BROWSER, goto
from douyin_mcp.tools.login import check_login_status, _surface_url


async def main() -> None:
    print("正在打开抖音创作者中心（会弹出浏览器窗口）...")
    try:
        page = await BROWSER.new_page()
        await goto(page, _surface_url("creator"))
        print("请用测试账号的抖音 App 扫浏览器窗口里的二维码，扫码确认后按回车...", flush=True)
        await asyncio.to_thread(input)
        status = await check_login_status("creator")
        print("登录状态:", status, flush=True)
    finally:
        await BROWSER.close()


if __name__ == "__main__":
    asyncio.run(main())
