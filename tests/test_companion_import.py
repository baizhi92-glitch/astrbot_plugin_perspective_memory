"""End-to-end migration against synthetic, disposable databases only."""

import hashlib
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[2]))
from astrbot_plugin_perspective_memory import companion_import as migration
from astrbot_plugin_perspective_memory.graph import graph_page
from astrbot_plugin_perspective_memory.recall import gather, pack, rank
from astrbot_plugin_perspective_memory.store import MemoryStore

BASE = dict(
    id="old-1", memory_type="user_preference", subject_kind="user", subject_id="abc",
    subject_name="小雨", object_kind="bot", object_id="bot77", platform="aiocqhttp",
    scope="private", session_id="qq1:FriendMessage:abc", group_id="",
    visibility="private_pair", sayability="direct", validity_status="active",
    lifecycle="stable_memory", review_status="auto", sensitivity="private",
    content="小雨喜欢桂花乌龙。", evidence="旧库依据，不能用作原话", importance=.75,
    confidence=.9, durability="normal", owner_bot_id="bot77", valid_to="",
    metadata=json.dumps({"persona_id": "小梨"}), tags=json.dumps(["桂花", "乌龙"]),
    created_at="2025-05-03T00:00:00+00:00", occurred_at="2025-05-02T23:59:00+00:00",
)
P = ("小梨", "qq1", "bot77", "dm:qq1:bot77:abc", "abc", BASE["session_id"], "branch1")
G = ("小梨", "qq1", "bot77", "group:qq1:bot77:g1", "abc", "qq1:GroupMessage:g1", "branch2")
SETTINGS = dict(share_other=True, share_raw=True, share_same_user=True, share_self=True,
                impressions=True, core_limit=8)


def sign(kind, value):
    return hashlib.sha256((kind + value).encode()).hexdigest()


def portable(*rows):
    header = dict(record_type="header", format="astrbot-memory-jsonl", version=1,
                  plugin=migration.PLUGIN, counts={"memory": len(rows)})
    return "\n".join(json.dumps(i, ensure_ascii=False) for i in [
        header, *[{"record_type": "memory", "data": row} for row in rows]])


class CompanionMigration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "astrbot_plugin_perspective_memory"
        self.store = MemoryStore(self.folder / "perspective.sqlite3")
        self.addCleanup(self.store.close)
        self.path = self.folder.parent / migration.PLUGIN / "memory_companion.db"
        self.path.parent.mkdir()

    def seed(self, *rows):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE memories(" + ",".join(BASE) + ")")
        db.executemany("INSERT INTO memories VALUES(" + ",".join("?" for _ in BASE) + ")",
                       [tuple(row[k] for k in BASE) for row in rows])
        db.commit()
        return db

    def call(self, **opts):
        data = {"source": "local", "persona": P[0], **opts}
        return migration.run(self.store, self.folder, data, sign)

    def import_rows(self, **opts):
        preview = self.call(**opts)
        self.assertEqual(preview["written"], 0)
        return self.call(confirm=True, token=preview["token"], **opts)

    def recall(self, scope=P, query="桂花乌龙"):
        plan, candidates, raw = gather(self.store, query, scope, SETTINGS)
        ranked = rank(plan, candidates)
        return pack(self.store, plan, ranked, raw, scope, SETTINGS, 6, 4000)["context"]

    def test_real_db_format_read_only_preview_repeat_and_recall(self):
        self.seed(BASE)
        before = self.path.read_bytes()
        preview = self.call()
        self.assertEqual((preview["accepted"], preview["written"]), (1, 0))
        self.assertEqual(self.store.listing()[1], 0)
        self.assertEqual(self.store.people(), [])
        with self.assertRaises(migration.ImportProblem):
            self.call(confirm=True, token="not-a-preview")
        self.assertEqual(self.import_rows()["written"], 1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.call()["accepted"], 0)
        row = self.store.listing()[0][0]
        self.assertEqual(row["kind"], "preference")
        self.assertEqual(row["tags"], ["桂花", "乌龙"])
        self.assertEqual(row["observed_at"], datetime.fromisoformat(BASE["occurred_at"]).timestamp())
        self.assertEqual(row["confidence"], .9)
        self.assertEqual(self.store.episodes(), [])
        self.assertEqual(self.store.stats()["episodes"], 0)
        self.assertEqual(self.store.pending_personas(), [])
        self.assertEqual(self.store.pending(P[0])[0], [])
        self.assertEqual(self.store.ready_memory_sessions(1, 1, manual=True), [])
        self.assertEqual(self.store.prior_memories([P[:-1] + ("",)]), [])
        self.assertEqual(self.store.activity(), {})
        self.assertEqual(self.store.evidence(row["evidence_ids"])[0]["role"], "import")
        self.assertIn("桂花乌龙", self.recall())
        self.assertNotIn(BASE["evidence"], self.recall())
        graph = graph_page(self.store, {}, sign)
        self.assertEqual(graph["counts"]["memories"], 1)
        self.assertFalse(any(n["type"] == "source" for n in graph["nodes"]))
        self.assertFalse(graph_page(self.store, {"category": "raw"}, sign)["nodes"])
        self.assertFalse(self.recall(G))
        self.assertFalse(self.recall(P[:4] + ("another",) + P[5:]))
        self.assertFalse(self.recall(("another",) + P[1:]))
        self.assertFalse(self.recall(P[:2] + ("otherbot",) + P[3:]))
        self.assertEqual(self.call(source="jsonl", file=portable(BASE))["accepted"], 0)
        self.store.change_memory(row["id"], row["updated_at"], {"claim": "编辑过", "status": "archived"})
        self.assertEqual(self.call()["accepted"], 0)
        self.assertEqual(self.store.memory(row["id"])["claim"], "编辑过")


    def test_source_changes_rollback_and_forgetting(self):
        db = self.seed(BASE, dict(BASE, id="b", content="小雨偏爱清晨。"))
        plan = self.call()
        self.assertEqual(plan["accepted"], 2)
        db.execute("UPDATE memories SET content='内容变了' WHERE id='b'")
        db.commit()
        with self.assertRaises(migration.ImportProblem):
            self.call(confirm=True, token=plan["token"])
        self.assertEqual(self.store.listing()[1], 0)
        write = self.store._write_memory
        count = 0

        def interrupt(item):
            nonlocal count
            count += 1
            write(item)
            if count == 2:
                raise RuntimeError("simulated interruption")

        with patch.object(self.store, "_write_memory", side_effect=interrupt):
            with self.assertRaises(RuntimeError):
                self.import_rows()
        for table in ("companion_receipts", "episodes", "memory_sources", "memory_terms", "memories"):
            self.assertEqual(self.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.import_rows()["written"], 2)
        self.assertEqual(self.store.forget_faded_memories(30)["memories"], 0)
        self.store.db.execute("UPDATE memories SET updated_at=1,observed_at=1")
        self.assertEqual(self.store.forget_faded_memories(30)["memories"], 2)
        self.assertFalse(self.store.people())
        self.assertEqual(self.call()["accepted"], 0)

    def test_group_summary_is_not_assigned_to_one_member(self):
        row = dict(BASE, memory_type="conversation_summary", session_id=G[5], scope="group",
                   group_id="g1", subject_kind="bot", subject_id="bot77", subject_name="机器人",
                   object_kind="group", object_id="g1", visibility="group_public",
                   content="聊到了桂花乌龙的做法。", sensitivity="internal")
        self.seed(row)
        self.import_rows()
        self.assertEqual(self.store.listing()[0][0]["user_id"], "")
        self.assertIn("桂花乌龙", self.recall(G))
        self.assertIn("桂花乌龙", self.recall(G[:4] + ("another",) + G[5:]))
        self.assertNotIn("桂花乌龙", self.recall(P))
        self.assertFalse(self.recall(G[:3] + ("group:qq1:bot77:g2",) + G[4:]))
        self.assertFalse(self.recall(G[:5] + ("qq1:GroupMessage:g2", G[6])))

    def test_skip_reasons_core_and_time_limits(self):
        invalid = [
            dict(validity_status=state)
            for state in ("deleted", "quarantined", "superseded", "expired", "archived")
        ] + [
            dict(review_status="pending"), dict(review_status="rejected"),
            dict(sensitivity="restricted"), dict(visibility="internal"),
            dict(visibility="group_public"), dict(sayability="never"),
            dict(valid_to="2020-01-01"), dict(valid_to="bad"),
            dict(metadata='{"persona_id":"别人"}'), dict(tags="bad"),
            dict(content=""), dict(subject_id="someone-else"),
            dict(metadata='{"core_enabled":false}'), dict(metadata='{"validity_status":"deleted"}'),
        ]
        self.seed(*(dict(BASE, id=str(i), **attrs) for i, attrs in enumerate(invalid)),
                  dict(BASE, id="new", memory_type="core_memory", durability="pinned"),
                  dict(BASE, id="dup"))
        report = self.import_rows()
        self.assertEqual(report["written"], 1)
        self.assertEqual(report["skipped"], len(invalid) + 1)
        self.assertEqual(report["core"], 0)
        imported = self.store.listing()[0][0]
        self.assertFalse(imported["is_core"])
        self.assertEqual(imported["core_policy"], "auto")

    def test_legacy_pinned_summary_uses_current_core_threshold(self):
        summary = dict(
            BASE,
            id="summary",
            memory_type="conversation_summary",
            durability="pinned",
            importance=0.99,
            confidence=0.99,
            metadata={"core_memory": True, "persona_id": P[0]},
        )
        report = self.import_rows(source="jsonl", file=portable(summary))
        self.assertEqual((report["written"], report["core"]), (1, 0))
        imported = self.store.listing()[0][0]
        self.assertEqual(imported["kind"], "summary")
        self.assertFalse(imported["is_core"])
        self.assertEqual(imported["core_policy"], "auto")

    def test_explicit_legacy_core_must_pass_current_threshold(self):
        item = dict(
            BASE,
            id="important-preference",
            memory_type="user_preference",
            importance=0.9,
            confidence=0.9,
            metadata={"core_memory": True, "persona_id": P[0]},
        )
        report = self.import_rows(source="jsonl", file=portable(item))
        self.assertEqual((report["written"], report["core"]), (1, 1))
        imported = self.store.listing()[0][0]
        self.assertTrue(imported["is_core"])
        self.assertEqual(imported["core_policy"], "auto")

    def test_portable_and_archived(self):
        record = dict(BASE)
        for prefix in ("subject", "object"):
            record[prefix] = {k: record.pop(prefix + "_" + k, "") for k in ("id", "name", "kind")}
        del record["validity_status"], record["owner_bot_id"]
        record.update(metadata={"persona_id": P[0]}, tags=["乌龙"])
        self.assertEqual(self.import_rows(source="jsonl", file=portable(record))["archived"], 1)
        self.assertFalse(self.store.listing()[1])
        m = self.store.listing(status="archived")[0][0]
        self.assertFalse(self.recall())
        self.store.change_memory(m["id"], m["updated_at"], {"status": "active"})
        self.assertIn("桂花", self.recall())
        for bad in ("", "text", "{}", portable(record) + "\n{",
                    portable(BASE).replace('"header"', '"unknown"'),
                    portable(BASE).splitlines()[0]):
            with self.assertRaises(migration.ImportProblem):
                self.call(source="jsonl", file=bad)

    def test_exact_branch_selection_and_disabled_recall(self):
        ref = self.store.record_episode({
            **dict(zip(migration.SCOPE, P)), "event_key": "one", "scope": "private",
            "role": "user", "content": "早安", "speaker_name": "小雨", "speaker_id": "abc",
        })
        db = self.seed(BASE)
        db.execute("CREATE TABLE memory_acl_policies(window_scope,window_id,recall_enabled)")
        db.execute("INSERT INTO memory_acl_policies VALUES('private','abc',0)")
        db.commit()
        self.assertFalse(self.call(ref=ref)["accepted"])
        db.execute("UPDATE memory_acl_policies SET recall_enabled=1")
        db.commit()
        self.assertEqual(self.import_rows(ref=ref)["written"], 1)
        self.assertIn("桂花", self.recall())
        self.assertNotIn("桂花", self.recall(P[:-1] + ("other-branch",)))
        self.assertEqual(self.store.episode_count(), 1)
        self.assertEqual(len(self.store.pending(P[0])[0]), 1)
        self.assertEqual(self.store.activity()[P[0]]["episodes"], 1)


    def test_skip_stale_automatic_core_and_raw_events(self):
        block = dict(BASE, id="core", memory_type="core_memory", source_plugin="memory_companion_core_auto",
                     metadata={"core_source_refs":[{"id":"old-1"}], "target_id":"abc", "core_scope":"private"})
        preview = self.call(source="jsonl", file=portable(block, BASE))
        self.assertEqual((preview["core"], preview["accepted"]), (0, 1))
        for source in [dict(BASE, validity_status="archived"), dict(BASE, content="已经改口了"),
                       dict(BASE, metadata={"expires_at":"2020-02-03"}),
                       dict(BASE, metadata={"profile_state":"superseded"}),
                       dict(BASE, memory_type="conversation_event", lifecycle="raw_event")]:
            self.assertEqual(self.call(source="jsonl", file=portable(block, source))["core"], 0)
        self.assertEqual(self.call(source="jsonl", file=portable(block))["accepted"], 0)

    def test_account_graph_uses_existing_person_not_mock_quotes(self):
        self.seed(BASE)
        self.store.record_episode({
            **dict(zip(migration.SCOPE, P)), "event_key": "user", "scope": "private",
            "role": "user", "content": "早安", "speaker_name": "小雨", "speaker_id": "abc",
        })
        self.import_rows()
        result = graph_page(self.store, {}, sign)
        self.assertEqual(len([n for n in result["nodes"] if n["type"] == "person"]), 1)
        self.assertTrue(any(e["type"] == "import_owner" for e in result["edges"]))
        self.assertEqual(result["counts"]["sources"], 0)
        self.assertEqual(self.store.episode_count(), 1)
        self.assertFalse(self.recall(P[:-1] + ("unrelated",)))


class ImportProgressTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncio
        from types import SimpleNamespace
        from test_integration import FakeNightContext, PerspectiveMemoryPlugin, main

        self.main = main
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        ctx = FakeNightContext(lambda _: self.fail("import must not call a model"))
        ctx.register_web_api = lambda *_: None
        with patch.object(main.StarTools, "get_data_dir", return_value=self.temp.name):
            self.plugin = PerspectiveMemoryPlugin(ctx)
        self.addAsyncCleanup(self.plugin.terminate)
        self.data = dict(source="jsonl", persona=P[0], file=portable(BASE))
        self.request = SimpleNamespace(query={}, json=self.request_body)
        self.main_patch = patch.object(main, "request", self.request)
        self.main_patch.start()
        self.addCleanup(self.main_patch.stop)
        plan = await self.plugin.api_import()
        self.assertTrue(plan["ok"])
        self.data.update(confirm=True, background=True, token=plan["token"])
        self.loop = asyncio.get_running_loop()

    async def request_body(self):
        return self.data.copy()

    async def start(self):
        response = await self.plugin.api_import()
        self.assertTrue(response["ok"])
        job = response["job"]
        self.request.query = {"id": job["id"]}
        return job

    async def status(self):
        return (await self.plugin.api_import_status())["job"]

    async def test_queue_duplicates_and_committed_result(self):
        async with self.plugin._batch_lock:
            job = await self.start()
            self.assertEqual(job["phase"], "queued")
            self.assertFalse((await self.plugin.api_import())["ok"])
            snapshot = await self.plugin.api_snapshot()
            self.assertEqual(snapshot["import_job"]["id"], job["id"])
            self.assertNotIn("file", json.dumps(job))
            self.assertNotIn("token", job)
            self.assertEqual(self.plugin.store.counts()["memories"], 0)
            self.request.query = {"id": "unknown"}
            self.assertFalse((await self.plugin.api_import_status())["ok"])
            self.request.query = {"id": job["id"]}
        await self.plugin._import_task
        job = await self.status()
        self.assertEqual(job["phase"], "done")
        self.assertEqual(job["result"]["written"], 1)
        self.assertEqual(self.plugin.store.counts()["memories"], 1)

    async def test_progress_visible_under_db_lock_and_rollback(self):
        import asyncio
        import threading
        entered = asyncio.Event()
        release = threading.Event()
        write = migration._write

        def failing_write(*args):
            write(*args)
            self.loop.call_soon_threadsafe(entered.set)
            release.wait(timeout=4)
            raise RuntimeError("synthetic failure")

        with patch.object(migration, "_write", side_effect=failing_write):
            await self.start()
            task = self.plugin._import_task
            try:
                await asyncio.wait_for(entered.wait(), 2)
                job = await self.status()
                self.assertEqual(job["phase"], "writing")
                self.assertEqual((job["processed"], job["total"]), (0, 1))
                self.assertFalse(task.done())
            finally:
                release.set()
                await task
        job = await self.status()
        self.assertEqual(job["phase"], "failed")
        self.assertFalse(job["result"]["ok"])
        self.assertEqual(self.plugin.store.counts()["memories"], 0)
        self.assertEqual(self.plugin.store.people(), [])
        await self.start()
        await self.plugin._import_task
        self.assertEqual((await self.status())["phase"], "done")
