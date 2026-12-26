"""Guard the short-lived cross-session privacy boundary and routing."""

import test_logic as _test_logic  # noqa: F401
from astrbot_plugin_perspective_memory.recent import (
    LIVE_DEFAULTS,
    RecentContext,
    estimate_tokens,
)


def room(group, *, user="alice", scope="group", cid="c1", persona="girl"):
    session = f"p:{scope}:{group if scope == 'group' else user}"
    return {
        "session_id": session,
        "scope": scope,
        "platform": "p",
        "bot_id": "bot",
        "persona_id": persona,
        "user_id": user,
        "group_id": group if scope == "group" else "",
        "cid": cid,
    }


def live(clock):
    return RecentContext(LIVE_DEFAULTS, clock=lambda: clock[0])


def test_routes_relevant_cross_group_context_and_limits_tokens():
    now = [1000.0]
    cache = live(now)
    cache.remember(room("g1"), "a1", "我最近在学陶艺")
    cache.remember(room("g1"), "a1", reply="拉坯时手要稳")
    result = cache.select(room("g2"), "刚才聊的陶艺", mid="a2")
    assert "拉坯时手要稳" in result.text
    assert "当前用户" in result.text
    assert 0 < estimate_tokens(result.text) <= LIVE_DEFAULTS["live_tokens"]
    assert result.rows[0]["kind"] == "recent"
    now[0] += 1801
    assert cache.select(room("g2"), "刚才聊的陶艺", mid="a3").text == ""


def test_dm_isolation_persona_boundary_and_ambiguous_topic():
    now = [1000.0]
    cache = live(now)
    cache.remember(room("", scope="private"), "private-a", "我和医生聊了陶艺")
    assert not cache.select(room("g2", user="bob"), "陶艺").text
    assert not cache.select(room("g2", persona="other"), "陶艺").text

    other = live(now)
    other.remember(room("g1"), "one", "我最近在学陶艺")
    other.remember(room("g1"), "one", reply="周末一起练拉坯")
    other.remember(room("g2"), "two", "我也开始学陶艺")
    other.remember(room("g2"), "two", reply="我报名了陶艺课")
    assert not other.select(room("g3"), "刚才聊的陶艺", mid="next").text
    assert not other.select(room("g3"), "继续", mid="next").text


def test_unmentioned_group_observation_expires_and_disable_clears():
    now = [1000.0]
    cache = live(now)
    cache.remember(room("g1"), "observed", "今天讨论了陶艺")
    assert len(cache.rooms) == 1
    now[0] += 601
    cache.prune()
    assert not cache.rooms
    cache.remember(room("g1"), "fresh", "今天讨论了陶艺")
    cache.configure({**LIVE_DEFAULTS, "live_context": False})
    assert not cache.rooms and not cache.enabled
