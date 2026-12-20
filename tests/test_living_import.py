"""Fictional LivingMemory backups; tests never use the live AstrBot data directory."""

import base64
import csv
import hashlib
import io
import json
import sqlite3
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).parents[2]))

from astrbot_plugin_perspective_memory import living_files as files
from astrbot_plugin_perspective_memory import living_import as living
from astrbot_plugin_perspective_memory.companion_import import ImportProblem
from astrbot_plugin_perspective_memory.graph import graph_page
from astrbot_plugin_perspective_memory.ledger import SCOPE
from astrbot_plugin_perspective_memory.recall import gather, pack, rank
from astrbot_plugin_perspective_memory.store import MemoryStore

TIME = 1768000000
PERSONA = "测试人格"
SOURCE = "蓝莓:FriendMessage:u1"
ROOM = "蓝莓:GroupMessage:g1"
DM = (PERSONA, "蓝莓", "b1", "dm:蓝莓:b1:u1", "u1", SOURCE, "chat")
GROUP = (PERSONA, "蓝莓", "b1", "group:蓝莓:b1:g1", "u1", ROOM, "room")
META = {
    "persona_id": PERSONA,
    "session_id": SOURCE,
    "source_window": {"session_id": SOURCE},
    "adapter_id": "蓝莓",
    "importance": 0.78,
    "create_time": TIME,
    "topics": ["手帐", "剪贴"],
    "persona_summary": "我记得他教过我怎么做旅行手帐。",
    "key_facts": ["准备剪贴照片"],
}
SETTINGS = {
    "share_other": True,
    "share_same_user": True,
    "share_raw": True,
    "share_self": True,
    "core_limit": 8,
    "impressions": True,
}


def sign(kind, value):
    return hashlib.sha256((kind + value).encode()).hexdigest()


def document(number=1, content="他喜欢旅行手帐。", **attrs):
    return {
        "original_id": number,
        "content": content,
        "metadata": {**META, **attrs},
        "source_messages": [{"content": "不应迁移的原话"}],
    }


def portable(*docs):
    return json.dumps(
        {
            "format": "livingmemory",
            "schema_version": 1,
            "memory_count": len(docs),
            "memories": docs,
        },
        ensure_ascii=False,
    ).encode()


def archive(*members):
    buf = io.BytesIO()
    with tarfile.open(mode="w:gz", fileobj=buf) as tar:
        for name, data in members:
            field = tarfile.TarInfo(name)
            if data is None:
                field.type = tarfile.SYMTYPE
                field.linkname = "../outside"
                tar.addfile(field)
            else:
                field.size = len(data)
                tar.addfile(field, io.BytesIO(data))
    return buf.getvalue()


def seed(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE documents(id INTEGER PRIMARY KEY,doc_id,text,metadata,created_at)")
        db.executemany(
            "INSERT INTO documents VALUES(?,?,?,?,NULL)",
            [
                (d["original_id"], str(d["original_id"]), d["content"], json.dumps(d["metadata"]))
                for d in records
            ],
        )
        db.commit()


def atom(number, **attrs):
    return {
        "id": number,
        "parent_memory_id": 1,
        "atom_type": "preference",
        "content": f"喜欢手帐纸 {number}",
        "confidence": 0.9,
        "importance": 0.8,
        "created_at": TIME,
        "status": "active",
        "session_id": SOURCE,
        "persona_id": PERSONA,
        "expires_at": time.time() + 86400,
        **attrs,
    }


def block(uid="u1", **attrs):
    return {
        "id": 1,
        "scope_id": uid,
        "scope_type": "user",
        "block_label": "纸张",
        "content": "他在手帐上喜欢用浅黄色的纸。",
        "created_at": TIME,
        **attrs,
    }


class LivingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "target"
        self.db = MemoryStore(self.folder / "memory.db")
        self.addCleanup(self.db.close)
        self.path = self.root / files.PLUGIN / files.DB
        self.upload = files.LivingFiles(self.folder)
        self.addCleanup(self.upload.clear)

    def parsed(self, *docs):
        return files.read_file(io.BytesIO(portable(*docs)), "json", self.folder)

    def args(self, snapshot, **changes):
        catalog = living.inspect(self.db, snapshot, sign)
        return {
            "source": "living_file",
            "persona": PERSONA,
            "account": "manual",
            "platform": "蓝莓",
            "bot": "b1",
            "group": catalog["groups"][0]["key"],
            **changes,
        }

    def run_plan(self, snapshot, **changes):
        return living.run(self.db, self.folder, self.args(snapshot, **changes), sign, snapshot=snapshot)

    def commit(self, snapshot, **changes):
        plan = self.run_plan(snapshot, **changes)
        return self.run_plan(snapshot, **changes, token=plan["token"], confirm=True)

    def new_window(self, scope=DM):
        return self.db.record_episode(
            {
                **dict(zip(SCOPE, scope, strict=True)),
                "scope": "private" if scope[3].startswith("dm:") else "group",
                "event_key": str(scope),
                "role": "user",
                "content": "你好",
                "speaker_id": scope[4],
            }
        )

    def recall(self, scope):
        plan, candidates, raw = gather(self.db, "旅行手帐", scope, SETTINGS)
        return pack(self.db, plan, rank(plan, candidates), raw, scope, SETTINGS, 6, 4000)["context"]

    def test_readonly_local_lookups_json_repeat_and_graph(self):
        seed(self.path, [document()])
        original = self.path.read_bytes()
        source = files.local_snapshot(self.folder)
        preview = self.run_plan(source, source="living_local")
        self.assertEqual((preview["written"], preview["accepted"]), (0, 1))
        self.assertFalse(self.db.people())
        self.assertEqual(self.commit(source, source="living_local")["written"], 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.run_plan(self.parsed(document()))["accepted"])
        memory = self.db.listing()[0][0]
        self.assertEqual(memory["narrative"], META["persona_summary"])
        self.assertEqual(memory["claim"], document()["content"])
        self.assertEqual(memory["importance"], 0.78)
        self.assertEqual(memory["observed_at"], TIME)
        self.assertEqual(memory["tags"], ["手帐", "剪贴"])
        info = self.db.evidence(memory["evidence_ids"])[0]
        self.assertEqual(info["source"], "livingmemory")
        self.assertIn("准备剪贴照片", info["content"])
        self.assertNotIn("不应迁移", info["content"])
        self.assertFalse(self.db.episode_count())
        self.assertFalse(self.db.pending_personas())
        self.assertFalse(self.db.ready_memory_sessions(1, 1, manual=True))
        self.assertIn("旅行手帐", self.recall(DM))
        for bad in [GROUP, (*DM[:4], "u2", *DM[5:]), ("other", *DM[1:]), (*DM[:2], "b2", *DM[3:])]:
            self.assertNotIn("旅行手帐", self.recall(bad))
        graph = graph_page(self.db, {}, sign)
        self.assertEqual(graph["counts"]["sources"], 0)
        self.assertEqual(graph["counts"]["memories"], 1)
        self.db.change_memory(memory["id"], memory["updated_at"], {"claim": "手动修订"})
        self.assertFalse(self.run_plan(source)["accepted"])
        self.db.db.execute("UPDATE memories SET updated_at=1,observed_at=1")
        self.assertEqual(self.db.forget_faded_memories(30)["memories"], 1)
        self.assertFalse(self.run_plan(source)["accepted"])
        self.assertFalse(self.db.people())

    def test_group_never_becomes_a_member_dm(self):
        snapshot = self.parsed(document(session_id=ROOM, source_window={"session_id": ROOM}))
        self.commit(snapshot)
        self.assertEqual(self.db.listing()[0][0]["user_id"], "")
        self.assertIn("旅行手帐", self.recall(GROUP))
        self.assertIn("旅行手帐", self.recall((*GROUP[:4], "u2", *GROUP[5:])))
        for scope in [DM, (*GROUP[:3], "group:蓝莓:b1:g2", *GROUP[4:]), (*GROUP[:5], "other", GROUP[6])]:
            self.assertNotIn("旅行手帐", self.recall(scope))

    def test_personal_group_alias_never_widens_and_proactive_is_optional(self):
        snapshot = self.parsed(
            document(
                1, "不应公布的内容", session_id="livingmemory:user:qq:u1", source_window={"session_id": ROOM}
            ),
            document(
                2,
                "频道公开的内容",
                session_id="livingmemory:channel:qq:g1",
                source_window={"session_id": ROOM},
            ),
            document(3, "私人内容", session_id="livingmemory:user:qq:u1"),
            document(4, "用户别名不匹配", session_id="livingmemory:user:qq:u2"),
            document(5, "主动发起聊天", memory_origin="autonomous_companion"),
        )
        snapshot.atoms = [atom(1, parent_memory_id=5)]
        catalog = living.inspect(self.db, snapshot, sign)
        self.assertEqual(catalog["unbound"], 2)
        self.assertEqual(catalog["groups"][0]["proactive"], 1)
        self.assertEqual(self.run_plan(snapshot, atoms=True)["accepted"], 4)
        self.assertEqual(self.commit(snapshot, atoms=True, proactive=False)["written"], 2)
        self.assertEqual({r["claim"] for r in self.db.listing()[0]}, {"私人内容", "频道公开的内容"})

    def test_core_blocks_personal_archived_once(self):
        snapshot = self.parsed(document(), document(2, "不同人格", persona_id="其他"))
        snapshot.blocks = [block(), block("u2"), block(scope_type="global")]
        self.assertEqual(self.run_plan(snapshot)["core"], 0)
        result = self.commit(snapshot, blocks=True)
        self.assertEqual((result["core"], result["archived"]), (1, 1))
        self.assertNotIn("浅黄色", self.recall(DM))
        core = self.db.listing(status="archived")[0][0]
        self.assertEqual(core["user_id"], "u1")
        self.assertEqual(core["core_policy"], "pinned")
        self.db.change_memory(core["id"], core["updated_at"], {"status": "active"})
        self.assertIn("浅黄色", self.recall(DM))
        self.assertNotIn("浅黄色", self.recall(GROUP))
        self.assertNotIn("浅黄色", self.recall((*DM[:4], "u2", *DM[5:])))
        other = living.inspect(self.db, snapshot, sign)["groups"][1]
        self.assertFalse(self.run_plan(snapshot, group=other["key"], persona="其他", blocks=True)["core"])

    def test_atom_parent_ttl_and_protection(self):
        snapshot = self.parsed(document(), document(2, "秘密", visibility="private"))
        snapshot.atoms = [
            atom(1),
            atom(2, status="forgotten"),
            atom(3, expires_at=TIME),
            atom(4, persona_id="other"),
            atom(5, session_id=ROOM),
            atom(6, parent_memory_id=2),
            atom(7, parent_memory_id=666),
            atom(8, metadata='{"visibility":"private"}'),
        ]
        self.assertEqual(self.run_plan(snapshot)["total"], 2)
        report = self.commit(snapshot, atoms=True)
        self.assertEqual((report["written"], report["skipped"]), (2, 7))
        self.assertIn("手帐纸 1", self.recall(DM))
        self.db.db.execute("UPDATE memories SET import_until=1 WHERE kind='preference'")
        self.assertNotIn("手帐纸", self.recall(DM))

    def test_mixed_sources_inactive_and_invalid_data(self):
        variants = [
            {"source_session_id": ROOM},
            {"adapter_id": "q"},
            {"source_windows": [{"session_id": ROOM}]},
            {"disclosed": False},
            {"visibility": "private"},
            {"visibility": "unknown"},
            {"status": "forgotten"},
            {"status": "deleted"},
            {"status": "archived"},
            {"recall_enabled": False},
            {"expires_at": TIME},
            {"importance": "nan"},
            {"memory_decision": {"action": "ignore"}},
            {"memory_decision": {"durability": "temporary"}},
            {"bot_id": "other"},
            {"user_id": "u2"},
            {"create_time": "abc"},
        ]
        snapshot = self.parsed(
            document(), *(document(i + 2, f"跳过 {i}", **v) for i, v in enumerate(variants))
        )
        report = self.run_plan(snapshot)
        self.assertEqual(living.inspect(self.db, snapshot, sign)["unbound"], 4)
        self.assertEqual(report["accepted"], 1)
        self.assertEqual(report["skipped"], len(variants) - 4)
        self.assertEqual(self.db.people(), [])

    def test_manual_rebind_requires_consent_and_preserves_destination(self):
        snapshot = self.parsed(document())
        with self.assertRaises(ImportProblem):
            self.run_plan(snapshot, platform="new")
        with self.assertRaises(ImportProblem):
            self.run_plan(snapshot, persona="new")
        with self.assertRaises(ImportProblem):
            self.run_plan(snapshot, platform="bad:id", remap=True)
        remapped = ("new", "new", "b2", "dm:new:b2:u1", "u1", "new:FriendMessage:u1", "chat")
        self.new_window(remapped)
        info = living.inspect(self.db, snapshot, sign)
        key = info["accounts"][0]["key"]
        args = {"account": key, "persona": "new", "remap": True}
        self.commit(snapshot, **args)
        self.assertIn("旅行手帐", self.recall(remapped))
        self.assertNotIn("旅行手帐", self.recall(DM))
        self.assertFalse(self.run_plan(snapshot, **args)["accepted"])
        self.assertFalse(self.run_plan(snapshot)["accepted"])

    def test_explicit_branch_and_changed_source_rollback(self):
        ref = self.new_window()
        self.new_window((*DM[:6], "another"))
        snapshot = self.parsed(document(), document(2, "另一件事"))
        self.assertEqual(self.run_plan(snapshot)["accepted"], 0)
        plan = self.run_plan(snapshot, ref=ref)
        self.assertEqual(plan["accepted"], 2)
        snapshot.documents[0]["text"] = "预览之后发生了修改"
        with self.assertRaises(ImportProblem):
            self.run_plan(snapshot, ref=ref, confirm=True, token=plan["token"])
        write = self.db._write_memory

        def fail(item):
            write(item)
            if item["claim"] == "另一件事":
                raise OSError("simulated write failure")

        with patch.object(self.db, "_write_memory", side_effect=fail), self.assertRaises(OSError):
            self.commit(snapshot, ref=ref)
        self.assertEqual(self.db.listing()[1], 0)
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM companion_receipts").fetchone()[0], 0)
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0], 2)
        self.assertEqual(
            self.db.db.execute("SELECT COUNT(*) FROM episodes WHERE role='import'").fetchone()[0], 0
        )
        self.commit(snapshot, ref=ref)
        self.assertEqual(self.db.listing()[0][0]["cid"], "chat")
        self.assertFalse(self.recall((*DM[:6], "another")))

    def test_tar_wal_not_inner_backups_or_extra_paths(self):
        seed(self.path, [document()])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO documents SELECT 2,'doc2','新的内容',metadata,NULL FROM documents")
            db.commit()
            main = self.path.read_bytes()
            wal = self.path.with_name(files.DB + "-wal").read_bytes()
        name = files.PLUGIN + "/" + files.DB
        backup = archive(
            (name, main),
            ("../outside", b"ignore"),
            ("backups/v1/" + files.DB, b"old"),
            (name + "-wal", wal),
            ("external_api_keys", b"never"),
        )
        snapshot = files.read_file(io.BytesIO(backup), "tar", self.folder)
        self.assertEqual(self.run_plan(snapshot)["accepted"], 2)
        self.assertEqual(len(files.read_file(io.BytesIO(main), "db", self.folder).documents), 1)
        self.assertFalse((self.folder / "outside").exists())
        self.assertFalse((self.root / "outside").exists())
        for bad in [
            archive((name, None)),
            archive((name, main), (name, main)),
            archive(("inner/" + files.DB, main)),
            archive((name, main), (files.DB + "-wal", wal)),
            archive((name, b"not a db")),
            backup[:-6],
            b"",
        ]:
            with self.assertRaises(ImportProblem):
                files.read_file(io.BytesIO(bad), "tar", self.folder)
        self.assertEqual(list(self.folder.glob(".lm-*")), [])

    def test_chunk_integrity_release_and_expiry(self):
        data = portable(document())

        def begin():
            return self.upload.handle({"action": "begin", "kind": "json", "size": len(data)})["upload"]

        key = begin()

        def send(data, offset=0, handle=key):
            return self.upload.handle(
                {
                    "action": "chunk",
                    "upload": handle,
                    "offset": offset,
                    "part": base64.b64encode(data).decode(),
                }
            )

        send(data[:20])
        for request in [
            {"action": "finish", "upload": key},
            {"action": "chunk", "upload": key, "offset": 20, "part": "??"},
        ]:
            with self.assertRaises(ImportProblem):
                self.upload.handle(request)
        for offset, handle in [(0, key), (20, "bad"), (20, key)]:
            with self.assertRaises(ImportProblem):
                send(data, offset, handle)
        send(data[20:], 20)
        self.upload.handle({"action": "finish", "upload": key})
        self.assertIsNone(self.upload.stream)
        self.assertEqual(len(self.upload.get(key).documents), 1)
        new = begin()
        with self.assertRaises(ImportProblem):
            self.upload.get(key)
        self.upload.expires = 0
        with self.assertRaises(ImportProblem):
            self.upload.get(new)
        self.assertFalse(self.upload.key)
        self.assertFalse(list(self.folder.glob(".lm-*")))
        for k, n in [("json", 33 * files.MIB), ("tar", files.MAX_FILE + 1), ("evil", 1), ("db", 0)]:
            with self.assertRaises(ImportProblem):
                self.upload.handle({"action": "begin", "kind": k, "size": n})

    def test_native_csv_and_header_validation(self):
        text = io.StringIO()
        data = {
            **document(),
            "metadata": json.dumps(META),
            "content": "'@旅人",
            "session_id": SOURCE,
            "persona_id": PERSONA,
            "status": "active",
        }
        writer = csv.DictWriter(text, fieldnames=list(data))
        writer.writeheader()
        writer.writerow(data)
        source = files.read_file(io.BytesIO(text.getvalue().encode("utf-8-sig")), "csv", self.folder)
        self.assertEqual(source.documents[0]["text"], "@旅人")
        self.assertEqual(self.run_plan(source)["accepted"], 1)
        for bad, kind in [
            (b"{}", "json"),
            (b"header\nvalue", "csv"),
            (b"\xff", "json"),
            (portable(document()).replace(b'"memory_count": 1', b'"memory_count": 2'), "json"),
        ]:
            with self.assertRaises(ImportProblem):
                files.read_file(io.BytesIO(bad), kind, self.folder)


class LivingAPI(unittest.IsolatedAsyncioTestCase):
    async def test_page_status_and_source_filter_after_manual_edit(self):
        from test_integration import FakeNightContext, PerspectiveMemoryPlugin, main

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        context = FakeNightContext(lambda _: self.fail("no model during migration"))
        context.register_web_api = lambda *_: None
        with patch.object(main.StarTools, "get_data_dir", return_value=tmp.name):
            plugin = PerspectiveMemoryPlugin(context)
        self.addAsyncCleanup(plugin.terminate)
        req = SimpleNamespace(query={})
        with patch.object(main, "request", req):

            async def send(method, **data):
                req.json = AsyncMock(return_value=data)
                return await method()

            raw = portable(document())
            handle = (await send(plugin.api_living_source, action="begin", kind="json", size=len(raw)))[
                "upload"
            ]
            sent = await send(
                plugin.api_living_source,
                action="chunk",
                upload=handle,
                offset=0,
                part=base64.b64encode(raw).decode(),
            )
            self.assertEqual(sent["received"], len(raw))
            catalog = await send(plugin.api_living_source, action="finish", upload=handle)
            self.assertNotIn("手帐", json.dumps(catalog, ensure_ascii=False))
            opts = {
                "source": "living_file",
                "upload": handle,
                "group": catalog["groups"][0]["key"],
                "persona": PERSONA,
                "account": "manual",
                "bot": "b1",
                "platform": "蓝莓",
            }
            preview = await send(plugin.api_import, **opts)
            self.assertEqual(preview["accepted"], 1)
            start = await send(
                plugin.api_import, **opts, confirm=True, background=True, token=preview["token"]
            )
            await plugin._import_task
            req.query = {"id": start["job"]["id"]}
            status = await plugin.api_import_status()
            self.assertEqual(status["job"]["phase"], "done")
            self.assertNotIn(handle, json.dumps(status))
            self.assertNotIn("手帐", json.dumps(status, ensure_ascii=False))
            req.query = {}
            item = (await plugin.api_memories())["items"][0]
            self.assertEqual(item["import_source"], "livingmemory")
            plugin.store.change_memory(item["id"], item["updated_at"], {"claim": "核对过"})
            item = (await plugin.api_memories())["items"][0]
            self.assertEqual(item["origin"], "manual")
            self.assertEqual(item["import_source"], "livingmemory")
            req.query = {"id": item["id"]}
            self.assertEqual((await plugin.api_detail())["item"]["import_source"], "livingmemory")
            plugin._expire_living()
            self.assertFalse((await send(plugin.api_import, **opts))["ok"])
