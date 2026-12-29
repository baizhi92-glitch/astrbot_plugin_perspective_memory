"""Evidence-based core decisions shared by the archive and night reflection."""

from __future__ import annotations

import time
import unicodedata

DAY = 86400


def expired(item, now=None):
    """Evaluate both local calendar dates and exact imported deadlines."""
    now = time.time() if now is None else now
    return bool(
        (
            item.get("expires_at")
            and item["expires_at"] < time.strftime("%Y-%m-%d", time.localtime(now))
        )
        or (item.get("import_until") and item["import_until"] <= now)
    )


def attribute_key(item):
    """Only collapse explicit single-valued facts for one specific account."""
    slot = "".join(
        unicodedata.normalize("NFKC", item.get("slot") or "").casefold().split()
    )
    if (
        not slot
        or not item.get("user_id")
        or item["kind"] not in {"fact", "routine", "relationship"}
    ):
        return None
    if slot in {"现居地", "居住地", "住址", "居住城市", "现居城市"}:
        slot = "现居地"
    return (
        item["persona_id"],
        item["platform"],
        item["bot_id"],
        item["user_id"],
        item["kind"],
        slot,
    )


def lifetime(item):
    """Stable relationships and independent corroboration each add a quarter."""
    durable = item["kind"] in {"relationship", "milestone", "routine", "self_view"}
    return 180 + 90 * int(durable) + 90 * int(item.get("core_turns", 0) >= 3)


def decision(item, now=None):
    """Return the active core flag and the reason, never a new factual claim."""
    policy = item.get("core_policy", "auto")
    if item.get("status", "active") != "active":
        return False, "已归档或撤回，不参与注入"
    if expired(item, now):
        return False, "有效期已过，不再作为当前记忆"
    if policy == "pinned":
        return True, "手动固定，不参与自动降级"
    if policy == "excluded":
        return False, "手动排除，自动整理不会重新选入"
    if item["kind"] == "summary" or item.get("state", "open") != "open":
        return False, "日记索引或已结束的事项不自动入选"
    if item.get("evidence_mode") == "inferred":
        return False, "推测不能自动成为核心"
    if item.get("confidence", 0) < 0.8:
        return False, "把握度低于 80%"
    vote = item.get("core_vote", 0)
    if vote < 0:
        return False, item.get("core_note") or "复盘决定退回普通层"
    if item["kind"] in {"self_view", "other_view"}:
        if not vote:
            return False, "尚未被人格选为稳定观点"
        return True, "人格选择的高把握度观点"
    weight = item.get("importance", 0)
    if weight >= 0.87:
        return True, "重要度达到 87%，把握度达到 80%"
    if weight >= 0.74:
        if item.get("core_turns", len(item.get("evidence_ids", ()))) >= 3:
            return True, "重要度达到 74%，有至少三轮独立依据"
        if vote > 0:
            return True, "人格复盘选中，重要度达到 74%"
    return False, "重要度或独立依据不足，保留为普通记忆"
