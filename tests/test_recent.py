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
    return RecentContext(LIVE_DEFAULTS, clock=lambda: clock[0], sharing=lambda: True)


def test_routes_relevant_group_to_private_context_but_never_between_groups():
    now = [1000.0]
    cache = live(now)
    cache.remember(room("g1"), "a1", "我最近在学陶艺")
    cache.remember(room("g1"), "a1", reply="拉坯时手要稳")
    assert not cache.select(room("g2"), "刚才聊的陶艺", mid="a2").text
    result = cache.select(room("", scope="private"), "刚才聊的陶艺", mid="a2")
    assert "拉坯时手要稳" in result.text
    assert "当前用户" in result.text
    assert 0 < estimate_tokens(result.text) <= LIVE_DEFAULTS["live_tokens"]
    assert result.rows[0]["kind"] == "recent"
    now[0] += 1801
    assert cache.select(room("", scope="private"), "刚才聊的陶艺", mid="a3").text == ""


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


def test_handoff_keeps_fragments_and_an_already_recalled_exchange():
    now = [1000.0]
    cache = live(now)
    src, dst = room("g1"), room("", scope="private", cid="dm")
    for i, part in enumerate(("新版支持", "跨窗口延续", "话题")):
        cache.remember(src, str(i), text=part)
        now[0] += 6
    q, a = "知道我在说什么吗", "你在说跨窗口延续话题。"
    cache.remember(src, "g", text=q, reply=a)
    now[0] += 18
    cache.remember(dst, "dm", text=q)
    result = cache.select(
        dst,
        q,
        mid="dm",
        history=[{"role": "user", "content": "旧的截图任务"}],
        known=q + "\n" + a,
    )
    assert "跨会话接续" in result.text
    assert "新版支持" in result.text and "跨窗口延续" in result.text
    assert result.text.index("新版支持") < result.text.index(q) < result.text.index(a)
    assert "旧的截图任务" not in result.text
    assert estimate_tokens(result.text) <= 800
    cache.remember(dst, "dm", reply="明白。")
    now[0] += 45
    assert "新版支持" in cache.select(dst, "接着说").text
    assert not cache.select(dst, "换个话题，明天天气如何？").text
    assert not cache.select(dst, "继续").text


def test_handoff_is_bound_to_one_user_room_and_branch():
    now = [3000.0]
    cache = live(now)
    src, dst = room("one"), room("", scope="private")
    cache.remember(src, "a", "我的陶杯", reply="釉色很美")
    cache.remember(room("one", user="bob"), "b", "别人的私事", reply="其他内容")
    now[0] += 10
    for changed in (
        {"user_id": "eve"},
        {"bot_id": "bot2"},
        {"persona_id": "other"},
        {"platform": "q", "session_id": "q:private:alice"},
    ):
        assert not cache.select({**dst, **changed}, "继续").text
    assert not cache.select({**src, "cid": "other"}, "继续").text
    read = cache.select(dst, "我刚才在群里说了什么", touch=False)
    assert "我的陶杯" in read.text and "别人的私事" not in read.text
    assert not cache.links
    assert "我的陶杯" in cache.select(dst, "然后呢").text
    now[0] += 180
    assert "我的陶杯" in cache.select(dst, "接着说").text
    now[0] += 121
    assert not cache.select(dst, "继续").text
    cache.prune()
    assert not cache.select(dst, "继续").text
    cache.remember(src, "new", "新做的玻璃杯", reply="很通透")
    assert "玻璃杯" in cache.select(dst, "继续").text


def test_half_hour_switch_window_is_independent_of_retention_and_link_expiry():
    group, dm = room("g"), room("", scope="private", cid="dm")
    for src, dst in ((group, dm), (dm, group)):
        for minutes in (30, 60):
            now = [1000.0]
            cache = live(now)
            # Exercise the original half-hour handoff without rolling topics.
            cache.configure(
                {**LIVE_DEFAULTS, "live_user_minutes": minutes, "live_thread_minutes": 0}
            )
            cache.remember(src, "a", "展览海报配色怎么挑", reply="青瓷绿，或者暖杏色。")
            now[0] += 1799
            cache.prune()
            assert "暖杏色" in cache.select(dst, "就定后面那个").text
            now[0] += 1
            cache.prune()
            assert not cache.select(dst, "继续").text
            assert not cache.select(dst, "就定后面那个").text


def test_handoff_does_not_grab_unrelated_chatter_or_supersede_newer_local_chat():
    now = [1000.0]
    cache = live(now)
    src, dst = room("g1"), room("", scope="private")
    cache.remember(src, "bg", "没有和她说的路过闲聊")
    assert not cache.select(dst, "然后呢").text
    now[0] += 55
    cache.remember(src, "art", "新画的海报", reply="留白很大胆")
    now[0] += 5
    assert "路过闲聊" not in cache.select(dst, "那你怎么看", touch=False).text
    assert not cache.select(dst, "明天北京的天气怎么样？").text
    assert not cache.select(dst, "为什么天空是蓝色的？").text
    assert not cache.select(dst, "你好").text
    assert not cache.select(dst, "昨天我说了什么").text
    assert "新画的海报" in cache.select(dst, "那你怎么看", touch=False).text
    cache.remember(dst, "local", "晚餐吃米饭", reply="好呀")
    assert "海报" not in cache.select(dst, "继续").text


def test_tied_timestamps_keep_burst_in_order_and_pin_original_exchange():
    now = [2400.0]
    cache = live(now)
    src, dst = room("g"), room("", scope="private")
    cache.remember(src, "a", "这次的改动")
    cache.remember(src, "b", "可以接上话了")
    cache.remember(src, "c", "你听懂了吗", reply="听懂了。")
    now[0] += 2
    first = cache.select(dst, "知道我在说什么吗")
    assert first.rows[0]["fields"][3] == "这次的改动\n可以接上话了\n你听懂了吗"
    cache.remember(dst, "d", "知道我在说什么吗", reply="懂了。")
    now[0] += 5
    cache.remember(src, "e", "路过闲聊")
    next_turn = cache.select(dst, "接着说")
    assert "这次的改动" in next_turn.text and "路过闲聊" not in next_turn.text


def test_followup_reuses_live_quote_until_reset_or_expiry():
    now = [2500.0]
    cache = live(now)
    src, dst = room("g"), room("", scope="private")
    cache.remember(src, "a", "先画轮廓")
    q = "能看到群消息吗"
    assert "先画轮廓" in cache.select(dst, q, mid="dm").text
    cache.remember(dst, "dm", q)
    cache.remember(src, "b", "新发言")
    now[0] += 60
    follow = cache.select(dst, "比如呢")
    assert "先画轮廓" in follow.text and "新发言" not in follow.text
    assert not cache.select({**dst, "cid": "other"}, "比如呢").text
    assert not cache.select(room("", user="bob", scope="private"), "比如呢").text
    cache.remember(dst, "other", "讨论下周的安排")
    assert not cache.select(dst, "比如呢").text
    assert "新发言" in cache.select(dst, q, mid="dm2").text
    now[0] += 301
    assert not cache.select(dst, "比如呢").text
    assert "新发言" in cache.select(dst, q, mid="dm3").text
    cache.remember({**src, "cid": "new"}, "c", "另一分支")
    assert not cache.select(dst, "比如呢").text


def test_dialogue_window_spans_pauses_and_keeps_real_questions_under_budget():
    now = [5000.0]
    group, dm = room("g"), room("", scope="private", cid="dm")
    for src, dst, query in (
        (group, dm, "群里我问了什么"),
        (dm, group, "我在私聊问了什么"),
        (group, group, "我在群里问了什么"),
    ):
        cache = live(now)
        cache.remember(src, "old", "过期问题", reply="过期回答")
        now[0] += 1801
        for i in range(3):
            cache.remember(src, str(i), f"第{i}个问题", reply="很长的回答" * 90)
            now[0] += 160
        cache.remember(src, "feedback", "有了")
        now[0] += 2
        cache.remember(dst, "current", query)
        block = cache.select(dst, query, mid="current")
        assert query not in block.text and "过期" not in block.text
        assert [r["fields"][3] for r in block.rows if r["fields"][2] == "当前用户"] == [
            "第0个问题",
            "第1个问题",
            "第2个问题",
            "有了",
        ]
        assert len(block.rows) == 7 and estimate_tokens(block.text) <= 800
        if src == dm:
            assert "不公开私聊" in block.text
        cache.configure({**LIVE_DEFAULTS, "live_tokens": 100})
        short = cache.select(dst, query, mid="current", max_chars=170)
        assert "第2个问题" in short.text and query not in short.text
        assert estimate_tokens(short.text) <= 100 and len(short.text) <= 170


def test_dialogue_keeps_both_speakers_and_unanswered_messages_in_real_order():
    now = [5000.0]
    src, dst = room("g"), room("", scope="private")
    cache = live(now)
    expected = []
    for i in range(7):
        cache.remember(src, f"u{i}", f"我画了第{i}张")
        now[0] += 2
        cache.remember(src, f"s{i}", f"色调{i}")
        now[0] += 2
        cache.remember(src, f"u{i}", reply=f"喜欢第{i}张")
        now[0] += 2
        expected.extend([f"我画了第{i}张", f"色调{i}", f"喜欢第{i}张"])
    cache.remember(src, "last", "🌙")
    expected.append("🌙")
    now[0] += 1
    block = cache.select(dst, "我在群里说了什么")
    assert [row["fields"][3] for row in block.rows] == expected
    assert estimate_tokens(block.text) <= 800
    handoff = cache.select(dst, "然后呢", touch=False)
    assert [s for r in handoff.rows for s in r["fields"][3].splitlines()] == expected
    assert estimate_tokens(handoff.text) <= 800
    cache.remember(src, "later", "刚发的新消息")
    assert [r["fields"][3] for r in cache.select(dst, "比如呢").rows] == expected


def test_unanswered_statements_survive_busy_room_and_bursts_of_reactions():
    now = [5000.0]
    src, dst = room("g"), room("", scope="private")
    cache = live(now)
    for i in range(25):
        cache.remember(src, str(i), f"草稿{i}")
        now[0] += 2
    block = cache.select(dst, "群里我说了什么")
    assert [r["fields"][3] for r in block.rows] == [f"草稿{i}" for i in range(25)]
    cache.remember(src, "a", "我喜欢雨声", reply="听起来很安静")
    for i in range(130):
        cache.remember(room("g", user="bob"), str(i), f"群友{i}")
        now[0] += 1
    cache.remember(src, "b", "我改主意了，想听风声")
    for i in range(45):
        cache.remember(src, f"e{i}", "🌱")
    for budget in (100, 800):
        cache.configure({**LIVE_DEFAULTS, "live_tokens": budget})
        block = cache.select(dst, "群里我说了什么")
        assert "我改主意了，想听风声" in block.text and "群友" not in block.text
        assert estimate_tokens(block.text) <= budget
    assert "我喜欢雨声" in block.text


def test_split_bot_speech_keeps_interleaving_and_does_not_change_a_quote():
    now = [5000.0]
    src, dst = room("g"), room("", scope="private")
    cache = live(now)
    cache.remember(src, "start", "刚才看见流星了")
    expected = ["刚才看见流星了"]
    for i in range(5):
        now[0] += 2
        cache.remember(src, "start", reply=f"她说{i}")
        now[0] += 1
        cache.remember(src, f"u{i}", f"我说{i}")
        expected.extend([f"她说{i}", f"我说{i}"])
    first = cache.select(dst, "刚刚我们在群里聊了什么")
    assert [r["fields"][3] for r in first.rows] == expected
    now[0] += 2
    cache.remember(src, "start", reply="后来才说的")
    follow = cache.select(dst, "比如呢")
    assert [r["fields"][3] for r in follow.rows] == expected


def test_source_reference_obeys_deadline_attribution_and_topic_boundaries():
    src, dst = room("g"), room("", scope="private")
    now = [3000.0]
    cache = live(now)
    cache.remember(src, "a", "车票在周三", reply="我记下了")
    now[0] += 30
    cache.select(dst, "我在群里说了什么", mid="a1")
    now[0] += 299
    assert "车票在周三" in cache.select(dst, "这句的出处呢").text
    for other in (
        room("", scope="private", user="bob"),
        {**dst, "cid": "other"},
        {**dst, "persona_id": "new"},
    ):
        assert not cache.select(other, "不是编的").text
    now[0] += 1
    cache.prune()
    assert not cache.select(dst, "不是编的").text
    for query in (
        "换个话题",
        "明天的火车票多少钱",
        "我们讨论一下陶艺",
        "昨天说过什么",
        "我想知道这道菜怎么做",
    ):
        cache.select(dst, "群里我说了什么")
        cache.remember(dst, query, query)
        assert "车票在周三" not in cache.select(dst, query, mid=query).text
        assert not cache.select(dst, "比如呢").text
        now[0] += 2
        cache.remember(src, query, "车票在周三", reply="周三")


def test_switch_carries_an_answer_without_matching_words_or_a_canned_question():
    group, dm = room("g"), room("", scope="private", cid="dm")
    for src, dst in ((group, dm), (dm, group)):
        clock = [2500.0]
        cache = live(clock)
        cache.remember(src, "a", "展览海报配色怎么挑", reply="青瓷绿，或者暖杏色。")
        clock[0] += 36
        text = "就定后面那个"
        cache.remember(dst, "b", text)
        block = cache.select(dst, text, mid="b")
        assert "展览海报" in block.text and "暖杏色" in block.text
        assert text not in block.text
        assert "跨会话接续" in block.text
        assert not cache.select({**dst, "user_id": "eve"}, text).text
        assert not cache.select({**dst, "persona_id": "other"}, text).text
        cache.remember(dst, "b", reply="定了。")
        clock[0] += 5
        assert "青瓷绿" in cache.select(dst, "前一种也留一份备用吧").text
        assert not cache.select(dst, "换个话题").text
        assert not cache.select(dst, text).text

    cache = live([3000.0])
    cache.remember({**group, "cid": ""}, "first", "方案甲和方案乙")
    cache.remember(group, "first", reply="我更喜欢乙")
    assert "喜欢乙" in cache.select(dm, "就定后面那个").text


def test_reverse_handoff_and_low_budget_preserve_privacy_and_limits():
    now = [1000.0]
    cache = live(now)
    cache.remember(room("", scope="private"), "a", "一张油画" * 80, reply="线条" * 150)
    now[0] += 23
    assert not cache.select(room("g", user="bob"), "继续").text
    cache.configure({**LIVE_DEFAULTS, "live_tokens": 100})
    result = cache.select(room("g"), "继续", max_chars=220)
    assert "私聊" in result.text and "不复述" in result.text
    assert "油画" in result.text
    assert 0 < estimate_tokens(result.text) <= 100
    assert len(result.text) <= 220
