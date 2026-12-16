"""抖音创作者中心数据接口探针（只读，本地运行）。

用途：数据采集功能实施前，先确认作品管理页实际请求的接口路径与
返回 JSON 的字段结构，再据此写正式解析器，不凭猜测开发。

安全边界：
- 只被动监听页面自己发出的响应，不拼请求、不重放签名、不改请求头；
- 输出只含接口路径（去掉全部 query）、字段名与类型；
  标题/昵称/ID/链接等值一律不落盘（只记类型与长度）；
  仅播放/点赞等统计类数字字段保留样例值，用于确认是精确整数
  还是「1.2万」展示字符串；
- 不读 cookie/token，不点赞、不关注、不进他人主页；
- 遇登录失效/验证码/安全验证立即停，不重试、不绕过。

运行（仓库根目录，先关掉正在运行的 MCP 服务，避免 profile 占用）：
    python scripts/probe_data_api.py
输出：data/probe/probe-<时间戳>.json + 控制台摘要。
把 JSON 发回前请先自己打开看一遍。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# 统计类字段：保留样例值以确认口径（精确整数 vs 展示字符串）
STAT_KEY_HINTS = (
    "play", "view", "like", "digg", "comment", "collect", "favorite",
    "share", "forward", "follower", "fans", "following", "count",
    "播放", "点赞", "评论", "收藏", "分享", "粉丝", "获赞",
)
# 明确不落盘值的字段（只记类型/长度）
SENSITIVE_KEY_HINTS = (
    "title", "desc", "nickname", "name", "id", "url", "uri", "avatar",
    "token", "cookie", "sign", "sec_uid", "uid", "open_id", "text",
    "content", "标题", "昵称",
)
LOGIN_TEXTS = ("扫码登录", "手机号登录", "验证码登录")
VERIFY_TEXTS = ("安全验证", "验证码", "滑块", "请完成验证", "账号异常")
MAX_SCHEMA_DEPTH = 6
MAX_KEYS_PER_LEVEL = 80


def _is_stat_key(key: str) -> bool:
    k = key.lower()
    return any(h in k for h in STAT_KEY_HINTS) and not any(
        h in k for h in SENSITIVE_KEY_HINTS
    )


def summarize_value(key: str, value, depth: int = 0):
    """把任意 JSON 值压成结构摘要：字段名+类型，敏感值不保留。"""
    if isinstance(value, dict):
        if depth >= MAX_SCHEMA_DEPTH:
            return {"type": "object", "keys": sorted(value.keys())[:MAX_KEYS_PER_LEVEL]}
        return {
            "type": "object",
            "fields": {
                k: summarize_value(k, v, depth + 1)
                for k, v in list(value.items())[:MAX_KEYS_PER_LEVEL]
            },
        }
    if isinstance(value, list):
        out = {"type": "array", "length": len(value)}
        if value:
            # 只看第一项的结构，足够判断列表元素字段
            out["item"] = summarize_value(key, value[0], depth + 1)
        return out
    if isinstance(value, bool):
        return {"type": "bool"}
    if isinstance(value, (int, float)):
        out = {"type": "number"}
        if _is_stat_key(key):
            out["sample"] = value
        return out
    if isinstance(value, str):
        out = {"type": "string", "length": len(value)}
        # 统计字段若是字符串（如 "1.2万"），样例对判断口径至关重要
        if _is_stat_key(key) and len(value) <= 20:
            out["sample"] = value
        return out
    if value is None:
        return {"type": "null"}
    return {"type": type(value).__name__}


def find_stat_fields(schema, prefix: str = "") -> list[str]:
    """从结构摘要里挑出疑似统计字段的路径，方便一眼确认播放数在不在。"""
    hits = []
    if isinstance(schema, dict):
        for k, v in schema.get("fields", {}).items():
            path = f"{prefix}.{k}" if prefix else k
            if _is_stat_key(k) and v.get("type") in ("number", "string"):
                hits.append(f"{path} ({v['type']}"
                            + (f", sample={v['sample']!r}" if "sample" in v else "")
                            + ")")
            hits.extend(find_stat_fields(v, path))
        if "item" in schema:
            hits.extend(find_stat_fields(schema["item"], prefix + "[]"))
    return hits


class Probe:
    def __init__(self) -> None:
        self.responses: list[dict] = []
        self._seen: set[tuple] = set()

    async def on_response(self, response) -> None:
        try:
            url = response.url
            host = urlparse(url).netloc
            if "douyin.com" not in host:
                return
            ctype = (response.headers or {}).get("content-type", "")
            if "json" not in ctype:
                return
            path = urlparse(url).path  # 只留路径，query 全部丢弃
            key = (response.request.method, host, path, response.status)
            if key in self._seen:
                return
            self._seen.add(key)
            entry = {
                "method": response.request.method,
                "host": host,
                "path": path,
                "status": response.status,
            }
            try:
                body = await response.json()
            except Exception:
                entry["json"] = "unparseable"
                self.responses.append(entry)
                return
            schema = summarize_value("", body)
            entry["schema"] = schema
            entry["stat_fields"] = find_stat_fields(schema)
            self.responses.append(entry)
        except Exception:
            pass  # 探针不能因为单个响应崩掉


async def page_state(page) -> dict:
    """登录/验证状态 + DOM 兜底线索（只记计数与模式，不记原文）。"""
    try:
        text = await page.inner_text("body", timeout=5000)
    except Exception:
        text = ""
    state = {
        "url_path": urlparse(page.url).path,
        "login_prompt": any(t in text for t in LOGIN_TEXTS),
        "verify_prompt": any(t in text for t in VERIFY_TEXTS),
        "body_text_length": len(text),
    }
    try:
        cards = await page.query_selector_all("article[class*='creator-work-card']")
        state["work_card_count"] = len(cards)
        if cards:
            card_text = await cards[0].inner_text()
            state["first_card_text_length"] = len(card_text)
            state["first_card_has_wan_number"] = bool(
                re.search(r"\d+(\.\d+)?\s*[万wW]", card_text)
            )
    except Exception:
        state["work_card_count"] = None
    try:
        links = await page.eval_on_selector_all(
            "a[href]",
            "els => els.map(e => ({t: (e.innerText||'').trim().slice(0,20),"
            " h: e.getAttribute('href')||''}))",
        )
        nav = []
        for link in links:
            label = link.get("t", "")
            if any(w in label for w in ("作品", "数据", "评论", "内容管理")):
                href_path = urlparse(link.get("h", "")).path
                if href_path and href_path not in [n["path"] for n in nav]:
                    nav.append({"label": label, "path": href_path})
        state["nav_links"] = nav[:20]
    except Exception:
        state["nav_links"] = []
    return state


async def visit(page, probe: Probe, name: str, url: str, scrolls: int) -> dict:
    print(f"\n== {name}: {url}")
    before = len(probe.responses)
    await page.goto(url, wait_until="domcontentloaded")
    await asyncio.sleep(random.uniform(2.5, 4.0))
    state = await page_state(page)
    print(f"   状态: login_prompt={state['login_prompt']} "
          f"verify_prompt={state['verify_prompt']} "
          f"work_cards={state.get('work_card_count')}")
    if state["login_prompt"] or state["verify_prompt"]:
        print("   !! 检测到登录/验证提示，停止探针（不重试、不绕过）。")
        state["stopped"] = True
        state["new_responses"] = len(probe.responses) - before
        return state
    for i in range(scrolls):
        await page.mouse.wheel(0, 1600)
        await asyncio.sleep(random.uniform(1.5, 3.5))
        print(f"   滚动 {i + 1}/{scrolls}，累计捕获 JSON 接口 {len(probe.responses)} 个")
    state["new_responses"] = len(probe.responses) - before
    return state


async def main() -> int:
    parser = argparse.ArgumentParser(description="抖音创作者中心数据接口探针（只读）")
    parser.add_argument("--scrolls", type=int, default=3,
                        help="作品管理页滚动次数（默认 3，上限 5）")
    parser.add_argument("--manage-url", default="",
                        help="作品管理页 URL（默认用候选地址，探针会同时打印导航链接供核对）")
    args = parser.parse_args()
    scrolls = max(0, min(5, args.scrolls))

    # 延迟导入：纯函数可离线单测，云端无浏览器也能 import
    from douyin_mcp.browser import BROWSER

    probe = Probe()
    report = {
        "probe_version": 1,
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "pages": {},
        "responses": probe.responses,
        "note": "仅含接口路径与字段结构；query/cookie/token/标题/ID 值均未记录。",
    }
    page = await BROWSER.new_page()
    page.on("response", lambda r: asyncio.ensure_future(probe.on_response(r)))
    try:
        home = await visit(page, probe, "创作者中心首页",
                           "https://creator.douyin.com/", scrolls=0)
        report["pages"]["creator_home"] = home
        if home.get("stopped"):
            return await finish(report, BROWSER)
        if home.get("nav_links"):
            print("   首页导航链接（核对作品管理入口）:")
            for n in home["nav_links"]:
                print(f"     {n['label']} -> {n['path']}")

        manage_url = args.manage_url or \
            "https://creator.douyin.com/creator-micro/content/manage"
        manage = await visit(page, probe, "作品管理页（候选地址）",
                             manage_url, scrolls=scrolls)
        report["pages"]["content_manage"] = manage
        return await finish(report, BROWSER)
    finally:
        await BROWSER.close()


async def finish(report: dict, browser) -> int:
    out_dir = Path(__file__).resolve().parents[1] / "data" / "probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = out_dir / f"probe-{stamp}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"\n捕获 JSON 接口 {len(report['responses'])} 个，报告已写: {out_path}")
    for r in report["responses"]:
        if r.get("stat_fields"):
            print(f"  {r['method']} {r['host']}{r['path']} [{r['status']}]")
            for f in r["stat_fields"][:15]:
                print(f"      {f}")
    print("\n发回前请自己打开 JSON 看一遍；确认无误后把文件发回即可。")
    print("注意：data/probe/ 必须在 .gitignore 里，不要把报告提交进仓库。")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(asyncio.run(main()))
