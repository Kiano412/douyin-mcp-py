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
输出：data/probe/works-<时间戳>.txt 中文数据表（含每条作品的状态候选字段值），
控制台显示作品标题。
结构报告仍保存在同目录，标题和作品 ID 不写入报告。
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

WORK_LIST_PATH = "/janus/douyin/creator/pc/work_list"
METRIC_LABELS = (
    ("play", "播放"), ("like", "点赞"), ("comment", "评论"),
    ("collect", "收藏"), ("share", "分享"),
)
METRIC_KEYS = {
    "play": ("play_count", "view_count"),
    "like": ("digg_count", "like_count"),
    "comment": ("comment_count",),
    "collect": ("collect_count", "favorite_count"),
    "share": ("share_count", "forward_count"),
}


def display_count(value) -> str | None:
    """保留接口中的展示精度，缺失值单独标记。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return f"{value:,}"
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"\d+", value):
            return f"{int(value):,}"
        if re.fullmatch(r"\d+(?:\.\d+)?[万亿wWkKmM]", value):
            return value
    return None


# 状态类字段：只保留枚举/布尔/数字样例值，用于把「私密/公开/审核」
# 与接口字段对应起来。标题/ID/链接等敏感键一律跳过。
STATUS_KEY_HINTS = (
    "status", "private", "visibility", "visible", "audit", "review",
    "is_delete", "deleted", "forbidden", "permission", "setting",
    "self_see", "prohibited", "in_reviewing",
    "审核", "私密", "可见",
)
MAX_STATUS_FIELDS = 24


def _is_status_key(key: str) -> bool:
    k = key.lower()
    if any(h in k for h in SENSITIVE_KEY_HINTS):
        return False
    return any(h in k for h in STATUS_KEY_HINTS)


def extract_status_candidates(item, prefix: str = "", depth: int = 0) -> dict:
    """递归收集状态类标量字段（路径 -> 值），嵌套对象最多下钻 3 层。"""
    out: dict = {}
    if not isinstance(item, dict) or depth > 3:
        return out
    for key, value in item.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(extract_status_candidates(value, path, depth + 1))
        elif _is_status_key(key):
            if isinstance(value, bool) or isinstance(value, (int, float)):
                out[path] = value
            elif isinstance(value, str) and len(value) <= 32:
                out[path] = value
        if len(out) >= MAX_STATUS_FIELDS:
            break
    return dict(list(out.items())[:MAX_STATUS_FIELDS])


def extract_works(body) -> list[dict]:
    """从作品列表提取指标。ID 仅用于内存去重，标题仅用于终端展示。"""
    if not isinstance(body, dict):
        return []
    items = body.get("aweme_list") or body.get("items") or []
    if not isinstance(items, list):
        return []
    works = []
    for item in items:
        if not isinstance(item, dict):
            continue
        stats = item.get("statistics") or item.get("metrics") or {}
        if not isinstance(stats, dict):
            stats = {}
        metrics = {}
        for name, keys in METRIC_KEYS.items():
            metrics[name] = next(
                (count for key in keys if (count := display_count(stats.get(key))) is not None),
                None,
            )
        title = next(
            (item[k] for k in ("item_title", "desc", "description", "caption")
             if isinstance(item.get(k), str) and item[k].strip()),
            "",
        )
        title = " ".join("".join(c if c.isprintable() else " " for c in title).split())[:60]
        identity = item.get("aweme_id") or item.get("id") or item.get("item_id")
        works.append({"id": str(identity) if identity else None, "title": title,
                      "metrics": metrics,
                      "status_candidates": extract_status_candidates(item)})
    return works


def render_works(works: list[dict], *, show_titles: bool) -> str:
    if not works:
        return "未采集到作品数据。"
    lines = []
    for index, work in enumerate(works, 1):
        title = f"  {work['title']}" if show_titles and work.get("title") else ""
        lines.append(f"作品 {index}{title}")
        lines.append("  " + "  |  ".join(
            f"{label} {work['metrics'].get(key) or '未获取'}" for key, label in METRIC_LABELS
        ))
        candidates = work.get("status_candidates") or {}
        if candidates:
            lines.append("  状态候选: " + "  |  ".join(
                f"{path}={value!r}" for path, value in candidates.items()
            ))
    return "\n".join(lines)


def exact_count(value) -> int | None:
    """仅对精确整数做汇总，保留万等展示数值的原始精度。"""
    if isinstance(value, str) and re.fullmatch(r"[\d,]+", value):
        return int(value.replace(",", ""))
    return None


def render_analysis(works: list[dict], *, show_titles: bool) -> str:
    if not works:
        return "暂无作品数据，无法分析。"
    lines = [f"作品分析（已获取 {len(works)} 条）"]
    for key, label in METRIC_LABELS:
        values = [exact_count(work["metrics"].get(key)) for work in works]
        known = [value for value in values if value is not None]
        if known:
            lines.append(
                f"{label}合计 {sum(known):,}，平均 {sum(known) / len(known):,.1f}"
                f"（精确数据 {len(known)}/{len(works)} 条）"
            )
        else:
            lines.append(f"{label}暂无可汇总的精确数据")
    for key, label in (("play", "播放"), ("like", "点赞")):
        ranked = []
        for index, work in enumerate(works, 1):
            value = exact_count(work["metrics"].get(key))
            if value is not None:
                ranked.append((value, index, work))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        if ranked:
            lines.append(f"{label}前 3")
            for value, index, work in ranked[:3]:
                title = f"  {work['title']}" if show_titles and work.get("title") else ""
                lines.append(f"  作品 {index}{title}  {label} {value:,}")
    rates = []
    for index, work in enumerate(works, 1):
        metrics = work["metrics"]
        plays = exact_count(metrics.get("play"))
        interactions = [exact_count(metrics.get(key)) for key in ("like", "comment", "collect", "share")]
        if plays and all(value is not None for value in interactions):
            rates.append((sum(interactions) / plays, index))
    if rates:
        rate, index = max(rates, key=lambda row: (row[0], -row[1]))
        lines.append(f"互动率最高 作品 {index}，{rate:.2%}（{len(rates)} 条数据完整且播放大于零）")
    return "\n".join(lines)


def _is_stat_key(key: str) -> bool:
    k = key.lower()
    if any(h in k for h in SENSITIVE_KEY_HINTS):
        return False
    if re.search(r"(^|_)(status|type|setting|code|account|preview)(_|$)", k):
        return False
    return bool(re.search(
        r"(^|_)(play|view|like|digg|comment|collect|favorite|share|forward|follower|fans|following|count)(_|$)", k
    )) or any(h in k for h in ("播放", "点赞", "评论", "收藏", "分享", "粉丝", "获赞"))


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
        if _is_stat_key(key) and len(value) <= 20 and re.fullmatch(r"[\d.,\s]+[万亿wWkKmM%]?", value):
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
        self.works: list[dict] = []
        self._work_indexes: dict[str, int] = {}
        self._tasks: set[asyncio.Task] = set()

    def schedule(self, response) -> None:
        task = asyncio.create_task(self.on_response(response))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        if self._tasks:
            _, pending = await asyncio.wait(list(self._tasks), timeout=5)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    def collect_works(self, body) -> None:
        for work in extract_works(body):
            identity = work.pop("id")
            if identity and identity in self._work_indexes:
                index = self._work_indexes[identity]
                existing = self.works[index]
                if work["title"]:
                    existing["title"] = work["title"]
                for key, value in work["metrics"].items():
                    if value is not None:
                        existing["metrics"][key] = value
                if work.get("status_candidates"):
                    existing.setdefault("status_candidates", {}).update(
                        work["status_candidates"])
            else:
                if identity:
                    self._work_indexes[identity] = len(self.works)
                self.works.append(work)

    async def on_response(self, response) -> None:
        try:
            url = response.url
            host = urlparse(url).netloc
            if host != "douyin.com" and not host.endswith(".douyin.com"):
                return
            ctype = (response.headers or {}).get("content-type", "")
            if "json" not in ctype:
                return
            path = urlparse(url).path  # 只留路径，query 全部丢弃
            # 每一页都处理作品数据，接口结构报告仍按路径去重。
            body = None
            if host == "creator.douyin.com" and path == WORK_LIST_PATH and response.status == 200:
                try:
                    body = await response.json()
                    self.collect_works(body)
                except Exception:
                    pass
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
                if body is None:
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
        await save_stop_screenshot(page, state)
        return state
    for i in range(scrolls):
        state = await page_state(page)
        if state["login_prompt"] or state["verify_prompt"]:
            state["stopped"] = True
            await save_stop_screenshot(page, state)
            break
        await page.mouse.wheel(0, 1600)
        await asyncio.sleep(random.uniform(1.5, 3.5))
        print(f"   滚动 {i + 1}/{scrolls}，累计捕获 JSON 接口 {len(probe.responses)} 个")
        state = await page_state(page)
        if state["login_prompt"] or state["verify_prompt"]:
            state["stopped"] = True
            await save_stop_screenshot(page, state)
            break
    state["new_responses"] = len(probe.responses) - before
    return state


async def save_stop_screenshot(page, state):
    folder = Path(__file__).resolve().parents[1] / "data" / "probe"
    folder.mkdir(parents=True, exist_ok=True)
    shot = folder / f"stopped-{datetime.now():%Y%m%d-%H%M%S}.png"
    await page.screenshot(path=str(shot))
    state["stop_screenshot"] = str(shot)
    print(f"   检测到登录或验证提示，停止。截图保存在 {shot}")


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
    page.on("response", probe.schedule)
    try:
        home = await visit(page, probe, "创作者中心首页",
                           "https://creator.douyin.com/", scrolls=0)
        report["pages"]["creator_home"] = home
        if home.get("stopped"):
            return await finish(report, probe)
        if home.get("nav_links"):
            print("   首页导航链接（核对作品管理入口）:")
            for n in home["nav_links"]:
                print(f"     {n['label']} -> {n['path']}")

        manage_url = args.manage_url or \
            "https://creator.douyin.com/creator-micro/content/manage"
        manage = await visit(page, probe, "作品管理页（候选地址）",
                             manage_url, scrolls=scrolls)
        report["pages"]["content_manage"] = manage
        return await finish(report, probe)
    finally:
        await BROWSER.close()


async def finish(report: dict, probe: Probe) -> int:
    await probe.drain()
    out_dir = Path(__file__).resolve().parents[1] / "data" / "probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = out_dir / f"probe-{stamp}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    text_path = out_dir / f"works-{stamp}.txt"
    text_path.write_text(render_works(probe.works, show_titles=False) + "\n", encoding="utf-8")
    analysis_path = out_dir / f"analysis-{stamp}.txt"
    analysis_path.write_text(render_analysis(probe.works, show_titles=False) + "\n", encoding="utf-8")
    print(f"\n已采集 {len(probe.works)} 条作品")
    print(render_analysis(probe.works, show_titles=True))
    print()
    print(render_works(probe.works, show_titles=True))
    print(f"\n中文数据表已保存至 {text_path}（不含标题和 ID）")
    print(f"分析报告已保存至 {analysis_path}")
    print(f"接口结构报告保存在 {out_path}")
    if any(page.get("stopped") for page in report["pages"].values()):
        return 2
    return 0 if probe.works else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(asyncio.run(main()))
