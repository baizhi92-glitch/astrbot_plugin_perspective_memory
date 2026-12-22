import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))
from astrbot_plugin_perspective_memory.store import MemoryStore


class MemoryStoreOfflineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp.name) / "memory.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def episode(
        self,
        key,
        role,
        text,
        session="p:private:alice",
        persona="girl",
        source="fake",
        turn_key="",
    ):
        return self.store.record_episode(
            {
                "event_key": key,
                "persona_id": persona,
                "persona_name": persona,
                "session_id": session,
                "audience_key": "dm:p:bot:alice",
                "scope": "private",
                "platform": "p",
                "user_id": "alice",
                "bot_id": "bot",
                "speaker_id": "alice" if role == "user" else "bot",
                "speaker_name": "Alice" if role == "user" else "Bot",
                "role": role,
                "content": text,
                "created_at": 1.0,
                "source": source,
                "turn_key": turn_key,
            }
        )

    def test_raw_events_append_and_duplicate_is_idempotent(self):
        first = self.episode("m1", "user", "我喜欢下雨")
        self.assertEqual(first, self.episode("m1", "user", "我喜欢下雨"))
        self.episode("m2", "assistant", "我也喜欢雨天")
        rows = self.store.episodes(limit=20)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["content"], "我也喜欢雨天")

    def test_forgotten_memory_removes_its_unshared_original_turn_but_keeps_core(self):
        ordinary = self.episode("fade-user", "user", "我偶尔喜欢下雨")
        reply = self.episode("fade-reply", "assistant", "雨天很安静")
        self.store.db.execute(
            "UPDATE episodes SET turn_key='fade-turn' WHERE id IN (?,?)",
            (ordinary, reply),
        )
        mid = self.store.manual_memory(
            ordinary,
            {
                "kind": "preference",
                "subject": "天气",
                "claim": "偶尔喜欢下雨",
                "tags": ["雨天"],
                "importance": 0.2,
                "confidence": 0.7,
                "state": "open",
                "event_date": "",
                "expires_at": "",
                "reason": "手动记录",
                "core_policy": "auto",
            },
        )
        self.store.db.execute(
            "UPDATE memories SET updated_at=1,observed_at=1,last_accessed_at=1 WHERE id=?",
            (mid,),
        )
        pinned_source = self.episode("keep-user", "user", "我是固定核心记忆")
        pinned = self.store.manual_memory(
            pinned_source,
            {
                "kind": "fact",
                "subject": "重要事实",
                "claim": "这是固定核心",
                "tags": [],
                "importance": 0.9,
                "confidence": 0.95,
                "state": "open",
                "event_date": "",
                "expires_at": "",
                "reason": "手动固定",
                "core_policy": "pinned",
            },
        )
        self.store.db.execute(
            "UPDATE memories SET updated_at=1,observed_at=1 WHERE id=?", (pinned,)
        )
        self.assertEqual(self.store.mark_accessed([mid]), 1)
        self.store.db.execute(
            "UPDATE memories SET last_accessed_at=1 WHERE id=?", (mid,)
        )

        result = self.store.forget_faded_memories(30)

        self.assertEqual(result, {"memories": 1, "episodes": 2})
        self.assertIsNone(self.store.memory(mid))
        self.assertIsNotNone(self.store.memory(pinned))
        self.assertEqual(self.store.evidence([ordinary, reply]), [])

    def test_episode_pages_are_newest_first_and_persona_scoped(self):
        self.episode("m1", "user", "一", persona="first")
        self.episode("m2", "user", "二", persona="second")
        self.episode("m3", "user", "三", persona="first")
        self.assertEqual(
            [
                row["content"]
                for row in self.store.episodes(persona_id="first", limit=1)
            ],
            ["三"],
        )
        self.assertEqual(
            [
                row["content"]
                for row in self.store.episodes(persona_id="first", limit=1, offset=1)
            ],
            ["一"],
        )
        self.assertEqual(self.store.episode_count("first"), 2)
        self.assertEqual(self.store.episode_count("first", "三"), 1)
        self.assertEqual(self.store.personas()[0], {"id": "first", "name": "first"})

    def test_complete_memory_listing_spans_sessions_without_page_truncation(self):
        for i in range(36):
            source = self.episode(
                f"all-memory-{i}",
                "user",
                f"原话 {i}",
                session=f"p:private:session-{i // 12}",
            )
            self.store.manual_memory(
                source,
                {
                    "kind": "fact",
                    "subject": f"事实 {i}",
                    "claim": f"记录内容 {i}",
                    "tags": [],
                    "importance": 0.5,
                    "confidence": 1.0,
                    "state": "open",
                    "event_date": "",
                    "expires_at": "",
                    "reason": "离线测试",
                    "core_policy": "auto",
                },
            )

        limited, total = self.store.listing()
        complete, complete_total = self.store.listing(all_records=True)
        self.assertEqual((len(limited), total), (30, 36))
        self.assertEqual((len(complete), complete_total), (36, 36))
        self.assertEqual(len({item["session_id"] for item in complete}), 3)

    def test_nightly_view_keeps_evidence_and_restore_versions(self):
        evidence_id = self.episode("m1", "user", "我不喜欢被催")
        self.store.commit_batch(
            "girl",
            evidence_id,
            [
                {
                    "id": None,
                    "action": "create",
                    "kind": "self_view",
                    "subject": "相处",
                    "claim": "我重视给彼此留空间",
                    "evidence_mode": "self_reflection",
                    "confidence": 0.8,
                    "is_core": True,
                    "evidence_ids": [evidence_id],
                    "audience_keys": ["dm:p:bot:alice"],
                    "reason": "从经历形成",
                }
            ],
        )
        old = self.store.opinions("girl")[0]
        edited = {**old, "claim": "我很重视自主空间"}
        self.store.save_manual(edited)
        version = self.store.versions(old["id"])[0]
        self.assertEqual(
            version["snapshot"] and self.store.opinions("girl")[0]["claim"],
            "我很重视自主空间",
        )
        self.store.restore(old["id"], version["id"])
        self.assertEqual(self.store.opinions("girl")[0]["claim"], "我重视给彼此留空间")
        self.assertEqual(
            self.store.evidence(old["evidence_ids"])[0]["content"], "我不喜欢被催"
        )

    def test_checkpoint_only_advances_after_successful_commit(self):
        eid = self.episode("m1", "user", "一段经历")
        _, cursor = self.store.pending("girl")
        self.assertEqual(cursor, 0)
        self.store.commit_batch("girl", eid, [])
        self.assertEqual(self.store.pending_personas(), [])

    def test_duplicate_inbound_upgrades_default_persona_and_requeues_checkpoint(self):
        eid = self.episode("m1", "user", "在默认人格钩子里先记录", persona="default")
        self.store.commit_batch("girl", eid, [])
        upgraded = self.store.record_episode(
            {
                "event_key": "m1",
                "persona_id": "girl",
                "persona_name": "香夜梨",
                "session_id": "p:private:alice",
                "audience_key": "dm:p:bot:alice",
                "scope": "private",
                "platform": "p",
                "user_id": "alice",
                "bot_id": "bot",
                "speaker_id": "alice",
                "speaker_name": "Alice",
                "role": "user",
                "content": "在默认人格钩子里先记录",
                "created_at": 1.0,
                "source": "fake",
            }
        )
        self.assertEqual(upgraded, eid)
        rows, cursor = self.store.pending("girl")
        self.assertEqual(cursor, 0)
        self.assertEqual(rows[0]["persona_id"], "girl")

    def test_early_long_message_search_survives_reopen(self):
        from astrbot_plugin_perspective_memory.retrieval import excerpt

        self.episode(
            "early", "user", "前文" * 1800 + "绿野星河是我的暗号" + "后文" * 1900
        )
        self.store.db.execute("BEGIN")
        for i in range(1600):
            self.episode(f"new{i}", "user", f"无关的虚构对话{i}")
        self.store.db.commit()
        self.store.close()
        self.store = MemoryStore(Path(self.temp.name) / "memory.sqlite3")
        for fallback in (False, True):
            if fallback:
                self.store.fts = False
            result = self.store.recent(
                "girl",
                "p:private:alice",
                "dm:p:bot:alice",
                False,
                "alice",
                "bot",
                "p",
                "",
                "绿野星河",
            )
            self.assertEqual(len(result), 1)
            snippet = excerpt(result[0]["content"], "绿野星河")
            self.assertIn("绿野星河是我的暗号", snippet)
            self.assertLessEqual(len(snippet), 262)

    def test_other_person_impression_stays_bound_to_its_speaker(self):
        first = self.episode("a1", "user", "我喜欢海边", session="p:group:g1")
        second = self.store.record_episode(
            {
                "event_key": "a2",
                "persona_id": "girl",
                "persona_name": "girl",
                "session_id": "p:group:g1",
                "audience_key": "group:p:bot:g1",
                "scope": "group",
                "platform": "p",
                "user_id": "bob",
                "bot_id": "bot",
                "speaker_id": "bob",
                "speaker_name": "Bob",
                "role": "user",
                "content": "我喜欢山",
                "created_at": 2.0,
                "source": "fake",
            }
        )
        self.store.commit_batch(
            "girl",
            second,
            [
                {
                    "id": None,
                    "action": "create",
                    "kind": "other_view",
                    "subject": "旅行",
                    "claim": "Alice喜欢海边",
                    "evidence_mode": "direct",
                    "confidence": 1.0,
                    "is_core": False,
                    "evidence_ids": [first],
                    "audience_keys": ["group:p:bot:g1|alice"],
                    "reason": "原话依据",
                }
            ],
        )
        opinion = self.store.opinions("girl")[0]
        self.assertEqual(opinion["audience_keys"], ["group:p:bot:g1|alice"])

    def test_memory_listing_returns_one_complete_session_at_a_time(self):
        for session, count in (("p:private:first", 35), ("p:private:second", 1)):
            for i in range(count):
                source = self.episode(
                    f"{session}-{i}", "user", f"经历 {session} {i}", session=session
                )
                self.store.manual_memory(
                    source,
                    {
                        "kind": "event",
                        "subject": f"经历 {i}",
                        "claim": f"经历 {session} {i}",
                        "slot": "",
                        "tags": [],
                        "importance": 0.5,
                        "confidence": 1.0,
                        "state": "open",
                        "event_date": "",
                        "expires_at": "",
                        "reason": "测试",
                        "core_policy": "auto",
                    },
                )

        first, first_count, session_count, first_ref, page = self.store.listing(
            session_page=0
        )
        second, second_count, second_sessions, second_ref, second_page = (
            self.store.listing(session_page=1)
        )
        self.assertEqual(session_count, second_sessions)
        self.assertEqual(session_count, 2)
        self.assertEqual({len(first), len(second)}, {1, 35})
        self.assertEqual(first_count, len(first))
        self.assertEqual(second_count, len(second))
        self.assertNotEqual(first_ref, second_ref)
        self.assertEqual((page, second_page), (0, 1))
        self.assertEqual(len({item["session_id"] for item in first}), 1)
        self.assertEqual(len({item["session_id"] for item in second}), 1)

    def test_person_memory_view_spans_sessions_without_mixing_group_members(self):
        def record(key, user, session, audience, scope="private", platform="p", bot="bot"):
            return self.store.record_episode(
                {
                    "event_key": key,
                    "persona_id": "girl",
                    "persona_name": "girl",
                    "session_id": session,
                    "audience_key": audience,
                    "scope": scope,
                    "platform": platform,
                    "user_id": user,
                    "bot_id": bot,
                    "speaker_id": user,
                    "speaker_name": user.title(),
                    "role": "user",
                    "content": f"{user} 的经历 {key}",
                    "created_at": 10.0,
                    "source": "fake",
                }
            )

        def save(source_id, subject):
            return self.store.manual_memory(
                source_id,
                {
                    "kind": "event",
                    "subject": subject,
                    "claim": f"{subject} 的经历",
                    "tags": [],
                    "importance": 0.5,
                    "confidence": 1.0,
                    "state": "open",
                    "event_date": "",
                    "expires_at": "",
                    "reason": "离线测试",
                    "core_policy": "auto",
                },
            )

        dm_one = record("alice-dm-1", "alice", "p:private:alice", "dm:p:bot:alice")
        group_alice = record(
            "alice-group", "alice", "p:group:g1", "group:p:bot:g1", "group"
        )
        group_bob = record("bob-group", "bob", "p:group:g1", "group:p:bot:g1", "group")
        dm_two = record("alice-dm-2", "alice", "p:private:alice-2", "dm:p:bot:alice")
        other_bot = record(
            "alice-other-bot", "alice", "p2:private:alice", "dm:p2:bot2:alice", platform="p2", bot="bot2"
        )
        wanted = {
            save(dm_one, "私聊经历一"),
            save(group_alice, "群聊经历"),
            save(dm_two, "私聊经历二"),
        }
        save(group_bob, "其他成员经历")
        save(other_bot, "其他实例经历")
        self.store.commit_batch(
            "girl",
            other_bot,
            [
                {
                    "id": None,
                    "action": "create",
                    "kind": "other_view",
                    "subject": "共同讨论的画",
                    "claim": "Alice喜欢这幅画",
                    "evidence_mode": "direct",
                    "confidence": 1.0,
                    "is_core": False,
                    "evidence_ids": [group_alice],
                    "audience_keys": ["group:p:bot:g1|alice"],
                    "reason": "原话依据",
                },
                {
                    "id": None,
                    "action": "create",
                    "kind": "other_view",
                    "subject": "共同讨论的画",
                    "claim": "Bob不喜欢这幅画",
                    "evidence_mode": "direct",
                    "confidence": 1.0,
                    "is_core": False,
                    "evidence_ids": [group_bob],
                    "audience_keys": ["group:p:bot:g1|bob"],
                    "reason": "原话依据",
                },
            ],
        )

        rows, total = self.store.listing(
            person_ref=dm_one,
            include_opinions=True,
            all_records=True,
        )
        self.assertEqual(total, 4)
        self.assertEqual(
            {row["id"] for row in rows if "evidence_mode" not in row}, wanted
        )
        self.assertEqual(
            {row["claim"] for row in rows if row.get("kind") == "other_view"},
            {"Alice喜欢这幅画"},
        )

    def test_memory_batch_trigger_and_idle_fallback_are_session_scoped(self):
        for i in range(10):
            self.episode(f"first-question-{i}", "user", f"问题 {i}", session="p:first")
            self.episode(f"first-{i}", "assistant", f"回复 {i}", session="p:first")
        self.episode("second-question", "user", "短会话提问", session="p:second")
        self.episode("second-one", "assistant", "短会话回复", session="p:second")
        first_episode = self.store.episodes(session_id="p:first", limit=1)[0]
        first_scope = tuple(
            first_episode[key]
            for key in (
                "persona_id",
                "platform",
                "bot_id",
                "audience_key",
                "user_id",
                "session_id",
                "cid",
            )
        )
        second_episode = self.store.episodes(session_id="p:second", limit=1)[0]
        second_scope = tuple(
            second_episode[key]
            for key in (
                "persona_id",
                "platform",
                "bot_id",
                "audience_key",
                "user_id",
                "session_id",
                "cid",
            )
        )
        ready = self.store.ready_memory_sessions(10, 100_000_000, now=1_000_000)
        self.assertEqual(ready, [first_scope])
        rows, cursor = self.store.pending_memory(first_scope)
        self.store.commit_memory_batch(first_scope, rows[-1]["id"], [], cursor)
        self.assertEqual(
            self.store.ready_memory_sessions(10, 900_000, now=1_000_000),
            [second_scope],
        )

    def test_completed_turn_count_ignores_split_replies_and_open_tail(self):
        for role, key, text in (
            ("user", "turn-1", "question 1"),
            ("assistant", "turn-1", "reply 1a"),
            ("assistant", "turn-1", "reply 1b"),
            ("user", "turn-2", "question 2"),
            ("assistant", "turn-2", "reply 2"),
            ("user", "turn-3", "not answered yet"),
        ):
            event_key = f"{key}-{role}-{text}"
            self.episode(event_key, role, text)
            row = self.store.db.execute(
                "SELECT id FROM episodes WHERE event_key=?", (event_key,)
            ).fetchone()
            self.store.db.execute(
                "UPDATE episodes SET turn_key=? WHERE id=?", (key, row["id"])
            )
        scope = ("girl", "p", "bot", "dm:p:bot:alice", "alice", "p:private:alice", "")
        rows, cursor = self.store.pending_memory(scope)
        self.assertEqual(cursor, 0)
        self.assertEqual(len(rows), 5)
        self.assertEqual(len(self.store._completed_turns(rows)), 2)
        self.assertEqual(len(self.store.ready_memory_sessions(2, 0)), 1)

    def test_confirmed_proactive_text_triggers_one_session_memory_turn(self):
        first = self.episode(
            "proactive-1",
            "assistant",
            "主动发送的第一段。",
            source="autonomous_companion",
            turn_key="run-1",
        )
        self.episode(
            "proactive-2",
            "assistant",
            "主动发送的第二段。",
            source="autonomous_companion",
            turn_key="run-1",
        )
        self.episode(
            "unrelated-assistant-only",
            "assistant",
            "没有来源标记的消息不构成自主经历。",
            turn_key="run-2",
        )
        scope = tuple(
            self.store.db.execute(
                "SELECT "
                + ",".join(
                    (
                        "persona_id",
                        "platform",
                        "bot_id",
                        "audience_key",
                        "user_id",
                        "session_id",
                        "cid",
                    )
                )
                + " FROM episodes WHERE id=?",
                (first,),
            ).fetchone()
        )
        rows = self.store.db.execute(
            "SELECT id,role,turn_key,source FROM episodes ORDER BY id"
        ).fetchall()

        self.assertEqual(len(self.store._completed_turns(rows)), 1)
        self.assertEqual(
            self.store.ready_memory_sessions(1, 0, now=1.0),
            [scope],
        )
        episodes, cursor = self.store.pending_memory(scope)
        self.assertEqual(cursor, 0)
        self.assertEqual([row["id"] for row in episodes], [first, first + 1])

    def test_upgrade_seeds_session_memory_cursor_from_old_persona_cursor(self):
        self.episode("old-user", "user", "原话")
        self.store.db.execute(
            "INSERT INTO checkpoints(persona_id,last_episode_id) VALUES('girl',1)"
        )
        self.store.db.execute("DROP TABLE memory_checkpoints")
        self.store.db.execute("DELETE FROM settings WHERE key='_session_memory_v1'")
        self.store.close()
        self.store = MemoryStore(Path(self.temp.name) / "memory.sqlite3")
        row = self.store.db.execute(
            "SELECT last_episode_id FROM memory_checkpoints WHERE persona_id='girl'"
        ).fetchone()
        self.assertEqual(row[0], 1)
        self.assertEqual(
            self.store.pending_memory(
                ("girl", "p", "bot", "dm:p:bot:alice", "alice", "p:private:alice", "")
            ),
            ([], 1),
        )

    def test_model_usage_summary_separates_reported_tokens_from_unknown_calls(self):
        self.store.record_model_usage("memory", "model-a", "success", 10, 2, 3)
        self.store.record_model_usage("impressions", "model-b", "success")
        self.store.record_model_usage("memory", "model-b", "failed")

        summary = self.store.model_usage_summary()

        self.assertEqual(
            summary["last_24h"],
            {
                "calls": 3,
                "reported_calls": 1,
                "unknown_calls": 2,
                "input_other": 10,
                "input_cached": 2,
                "output": 3,
                "total": 15,
            },
        )
        self.assertEqual(summary["last_7d"]["total"], 15)
        self.assertEqual([row["status"] for row in summary["recent"]], ["failed", "success", "success"])


if __name__ == "__main__":
    unittest.main()
