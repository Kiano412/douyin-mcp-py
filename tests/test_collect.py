import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from douyin_mcp.tools.collect import parse_work, parse_overview, _delta

ITEM = {"aweme_id": "123", "desc": "标题", "create_time": 1, "aweme_type": 0,
        "statistics": {"play_count": 2, "digg_count": 1, "comment_count": 0,
                       "collect_count": 0, "share_count": 0},
        "status": {"is_private": False, "private_status": 0, "self_see": False,
                   "in_reviewing": False, "is_prohibited": False, "is_delete": False},
        "author": {"nickname": "小奇", "follower_count": 3, "following_count": 1,
                   "total_favorited": "5", "aweme_count": 9}}

def test_parse_work():
    w = parse_work(ITEM)
    assert w["work_id"] == "123" and w["play_count"] == 2
    assert w["visibility"] == "public" and w["audit_status"] == "approved"

def test_overview():
    o = parse_overview({"aweme_list": [ITEM]})
    assert o["account"]["follower_count"] == 3 and o["missing_fields"] == []

def test_delta():
    cur = [parse_work(ITEM)]
    prev = [dict(cur[0], play_count=1)]
    assert _delta(cur, prev)[0]["play_count_delta"] == 1
