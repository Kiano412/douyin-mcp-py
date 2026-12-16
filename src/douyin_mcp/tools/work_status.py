"""Map Douyin creator work_list items to publish/audit/visibility status.

Field evidence (probe run 2026-12-16, 8 works on the 小奇 account):
- private works: status.is_private=True, status.private_status=1,
  status.self_see=True, status_value=141
- public work:   status.is_private=False, status.private_status=0,
  status.self_see=False, status_value=102
- status.reviewed was False for every work, including the public one
  with plays, so it does NOT mean "audit approved" and is not used.
- status.in_reviewing / status.is_prohibited were False for all works.

Unknown values stay "unknown" instead of being guessed: e.g. a
private_status other than 0/1 (friends-only has no sample yet).
"""
from __future__ import annotations


def map_work_status(item: dict) -> dict:
    """Return {publish_status, audit_status, visibility} for one work item."""
    status = item.get("status") or {}

    if status.get("is_delete"):
        publish_status = "deleted"
    else:
        # The item came from the creator work list: the platform has it.
        publish_status = "published"

    if status.get("is_prohibited"):
        audit_status = "rejected"
    elif status.get("in_reviewing"):
        audit_status = "pending"
    elif publish_status == "published":
        audit_status = "approved"
    else:
        audit_status = "unknown"

    private_status = status.get("private_status")
    if status.get("is_private") or status.get("self_see") or private_status == 1:
        visibility = "private"
    elif private_status == 0 and not status.get("is_private"):
        visibility = "public"
    else:
        visibility = "unknown"

    return {
        "publish_status": publish_status,
        "audit_status": audit_status,
        "visibility": visibility,
    }


def _normalize(text: str) -> str:
    return " ".join((text or "").split())


def find_work_matches(payload: dict, title: str, description: str = "") -> list[dict]:
    """Works in a work_list payload whose desc matches title/description.

    Image-text rows join title and description; video desc may truncate.
    Match on normalized desc starting with the title, or containing the
    first chunk of the description when a title alone is ambiguous.
    """
    title_n = _normalize(title)
    desc_prefix = _normalize(description)[:16]
    matches = []
    for item in payload.get("aweme_list") or []:
        desc = _normalize(item.get("desc") or item.get("item_title") or "")
        if title_n and (desc == title_n or desc.startswith(title_n)):
            matches.append(item)
        elif desc_prefix and desc_prefix in desc and title_n in desc:
            matches.append(item)
    return matches
