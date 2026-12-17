"""One-shot cover-entry probe. No publishing.

Opens the image-text publish page with the logged-in profile, uploads
one image from data/media/, fills title+description+tags exactly like
the publish flow, then dumps: full-page screenshot, every element
whose text contains 封面/编辑 (tag, class, visible, box, ancestors),
and all file inputs. Run once, send the output back.
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from douyin_mcp import selectors as sel
from douyin_mcp.browser import BROWSER, goto
from douyin_mcp.config import CONFIG
from douyin_mcp.tools.human import human_type
from douyin_mcp.tools.publish import _fill_first


async def main() -> None:
    media = sorted(Path(CONFIG.media_dir).glob("*.jpg")) + \
        sorted(Path(CONFIG.media_dir).glob("*.png"))
    if not media:
        print("no image in data/media/"); return
    page = await BROWSER.new_page()
    await goto(page, sel.CREATOR_UPLOAD)
    await page.wait_for_timeout(3000)
    await page.get_by_text("发布图文", exact=True).first.click()
    upload = page.locator("input[type='file'][accept*='image']").first
    await upload.set_input_files([str(media[0])])
    await page.wait_for_timeout(8000)
    await _fill_first(page, sel.TITLE_INPUT_SELECTORS, "封面探针标题")
    await _fill_first(page, sel.DESC_INPUT_SELECTORS, "探针描述 #OPC #一人公司")
    await page.wait_for_timeout(1000)

    dump = await page.evaluate("""() => {
      const out = [];
      for (const e of document.querySelectorAll('*')) {
        const t = (e.textContent || '').trim();
        if ((t.includes('封面') || t === '编辑图片') && t.length < 30
            && e.children.length <= 2) {
          const r = e.getBoundingClientRect();
          out.push({text: t, tag: e.tagName, cls: e.className.toString().slice(0,80),
                    visible: r.width > 0 && r.height > 0,
                    box: [r.x, r.y, r.width, r.height].map(Math.round),
                    parentCls: e.parentElement ? e.parentElement.className.toString().slice(0,80) : ''});
        }
      }
      const inputs = [...document.querySelectorAll("input[type='file']")]
        .map(i => ({accept: i.accept, cls: i.className,
                    parentCls: i.parentElement.className.toString().slice(0,80)}));
      return {url: location.href, scrollY: window.scrollY,
              innerHeight: window.innerHeight, candidates: out, inputs};
    }""")
    print(json.dumps(dump, ensure_ascii=False, indent=1))
    shot = Path(CONFIG.media_dir).parent / "probe" / "cover-entry-probe.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(shot), full_page=True)
    print("screenshot:", shot)
    await page.close()


if __name__ == "__main__":
    asyncio.run(main())
