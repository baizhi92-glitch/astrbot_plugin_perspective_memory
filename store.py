from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from itertools import groupby
from pathlib import Path
from typing import Any

from .core import DAY, decision, lifetime
from .ledger import SCOPE, SCOPE_SQL, ConcurrentEdit, Ledger, fade_percent
from .retrieval import _terms, query_terms


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class MemoryStore(Ledger):
    """One transaction boundary for dialogue, memories and optional impressions."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS episodes(
          id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT NOT NULL UNIQUE,
          persona_id TEXT NOT NULL, persona_name TEXT NOT NULL DEFAULT '',
          session_id TEXT NOT NULL, audience_key TEXT NOT NULL, scope TEXT NOT NULL,
          platform TEXT NOT NULL DEFAULT '', user_id TEXT NOT NULL DEFAULT '',
          bot_id TEXT NOT NULL DEFAULT '', speaker_id TEXT NOT NULL DEFAULT '',
          speaker_name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL,
          content TEXT NOT NULL, created_at REAL NOT NULL, source TEXT NOT NULL DEFAULT 'astrbot'
        );
        CREATE INDEX IF NOT EXISTS idx_episodes_persona ON episodes(persona_id,id);
        CREATE INDEX IF NOT EXISTS idx_episodes_session ON episodes(session_id,id);
        CREATE TABLE IF NOT EXISTS opinions(
          id TEXT PRIMARY KEY, persona_id TEXT NOT NULL, kind TEXT NOT NULL,
          subject TEXT NOT NULL, claim TEXT NOT NULL, evidence_mode TEXT NOT NULL,
          confidence REAL NOT NULL, is_core INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'active', evidence_ids TEXT NOT NULL,
          audience_keys TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
          created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_opinions_persona ON opinions(persona_id,status);
        CREATE TABLE IF NOT EXISTS versions(
          id TEXT PRIMARY KEY, opinion_id TEXT NOT NULL,
          version_no INTEGER NOT NULL, snapshot TEXT NOT NULL,
          change_reason TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          FOREIGN KEY(opinion_id) REFERENCES opinions(id)
        );
        CREATE TABLE IF NOT EXISTS checkpoints(
          persona_id TEXT PRIMARY KEY, last_episode_id INTEGER NOT NULL DEFAULT 0,
          last_run_at REAL NOT NULL DEFAULT 0, last_status TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS memory_checkpoints(
          persona_id TEXT NOT NULL, platform TEXT NOT NULL, bot_id TEXT NOT NULL,
          audience_key TEXT NOT NULL, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
          cid TEXT NOT NULL, last_episode_id INTEGER NOT NULL DEFAULT 0,
          last_attempt_at REAL NOT NULL DEFAULT 0, last_status TEXT NOT NULL DEFAULT '',
          PRIMARY KEY(persona_id,platform,bot_id,audience_key,user_id,session_id,cid)
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS legacy_queue(
          persona_id TEXT PRIMARY KEY, until_id INTEGER NOT NULL, cursor INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO legacy_queue(persona_id,until_id)
            SELECT persona_id,last_episode_id FROM checkpoints WHERE last_episode_id>0
            AND NOT EXISTS (SELECT 1 FROM settings WHERE key='_memory_v2');
        INSERT OR IGNORE INTO settings(key,value) VALUES('_memory_v2','true');
        CREATE TABLE IF NOT EXISTS memories(
          id TEXT PRIMARY KEY, persona_id TEXT NOT NULL, platform TEXT NOT NULL,
          bot_id TEXT NOT NULL, user_id TEXT NOT NULL, audience_key TEXT NOT NULL,
          session_id TEXT NOT NULL, cid TEXT NOT NULL, kind TEXT NOT NULL,
          subject TEXT NOT NULL, claim TEXT NOT NULL, slot TEXT NOT NULL,
          tags TEXT NOT NULL, importance REAL NOT NULL, confidence REAL NOT NULL,
          state TEXT NOT NULL, event_date TEXT NOT NULL, expires_at TEXT NOT NULL,
          is_core INTEGER NOT NULL, core_policy TEXT NOT NULL, status TEXT NOT NULL,
          evidence_ids TEXT NOT NULL, reason TEXT NOT NULL, origin TEXT NOT NULL,
          created_at REAL NOT NULL, updated_at REAL NOT NULL, observed_at REAL NOT NULL,
          last_accessed_at REAL NOT NULL DEFAULT 0, access_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_mem_owner ON memories(
          persona_id,platform,bot_id,user_id,audience_key,status,session_id,cid);
        CREATE INDEX IF NOT EXISTS idx_mem_time ON memories(persona_id,status,observed_at);
        CREATE TABLE IF NOT EXISTS memory_history(
          id TEXT PRIMARY KEY, memory_id TEXT NOT NULL REFERENCES memories(id),
          version_no INTEGER NOT NULL, snapshot TEXT NOT NULL, change_reason TEXT NOT NULL,
          created_at REAL NOT NULL, UNIQUE(memory_id,version_no)
        );
        CREATE TABLE IF NOT EXISTS memory_sources(
          memory_id TEXT NOT NULL REFERENCES memories(id), episode_id INTEGER NOT NULL REFERENCES episodes(id),
          is_current INTEGER NOT NULL, PRIMARY KEY(memory_id,episode_id)
        );
        CREATE INDEX IF NOT EXISTS idx_mem_episode ON memory_sources(episode_id,is_current);
        CREATE TABLE IF NOT EXISTS memory_terms(
          memory_id TEXT NOT NULL REFERENCES memories(id), term TEXT NOT NULL,
          PRIMARY KEY(memory_id,term)
        );
        CREATE INDEX IF NOT EXISTS idx_terms_term ON memory_terms(term,memory_id);
        CREATE TABLE IF NOT EXISTS memory_vectors(
          memory_id TEXT PRIMARY KEY REFERENCES memories(id), provider TEXT NOT NULL,
          revision REAL NOT NULL, vector BLOB NOT NULL
        );
        -- Only opaque fingerprints survive normal forgetting. Never keep a
        -- second, untracked copy of the imported text in a migration log.
        CREATE TABLE IF NOT EXISTS companion_receipts(
          source_key TEXT PRIMARY KEY, content_key TEXT UNIQUE NOT NULL,
          memory_id TEXT NOT NULL, imported_at REAL NOT NULL
        );
        -- Usage-only ledger for the plugin's own model calls. Prompts and chat
        -- content are intentionally never stored here.
        CREATE TABLE IF NOT EXISTS model_usage(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
          input_other INTEGER, input_cached INTEGER, output INTEGER,
          created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_model_usage_time ON model_usage(created_at DESC);
        CREATE TABLE IF NOT EXISTS core_changes(
          seq INTEGER PRIMARY KEY, record_id TEXT NOT NULL,
          selected INTEGER NOT NULL, reason TEXT NOT NULL, created_at REAL NOT NULL,
          evidence_ids TEXT NOT NULL DEFAULT '[]'
        );
        CREATE INDEX IF NOT EXISTS idx_core_changes ON core_changes(record_id,seq DESC);
        CREATE TRIGGER IF NOT EXISTS forget_core_changes AFTER DELETE ON memories
        BEGIN
          DELETE FROM core_changes WHERE record_id=old.id;
        END;
        CREATE TRIGGER IF NOT EXISTS forget_view_changes AFTER DELETE ON opinions
        BEGIN
          DELETE FROM core_changes WHERE record_id=old.id;
        END;
        """)

        # Support databases from the early local preview without rewriting history.
        for table, column, default in (
            ("memory_checkpoints", "failed", 0),
            ("episodes", "cid", ""),
            ("episodes", "turn_key", ""),
            ("episodes", "parent_reply", 0),
            ("opinions", "core_policy", "auto"),
            ("opinions", "origin", "model"),
            ("opinions", "narrative", ""),
            ("memories", "narrative", ""),
            ("memories", "import_mode", ""),
            ("memories", "import_until", 0.0),
            ("memories", "last_accessed_at", 0.0),
            ("memories", "access_count", 0),
            ("memories", "core_vote", 0),
            ("memories", "core_note", ""),
            ("memories", "core_turns", 0),
            ("memories", "core_touched_at", 0.0),
            ("memories", "core_retired_at", 0.0),
            ("opinions", "core_vote", 0),
            ("opinions", "core_note", ""),
            ("opinions", "core_turns", 0),
            ("opinions", "core_touched_at", 0.0),
            ("opinions", "core_retired_at", 0.0),
        ):
            if column not in {
                r[1] for r in self.db.execute(f"PRAGMA table_info({table})")
            }:
                kind = (
                    "INTEGER"
                    if isinstance(default, int)
                    else "REAL"
                    if isinstance(default, float)
                    else "TEXT"
                )
                self.db.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {kind} NOT NULL DEFAULT '{default}'"
                )
        self.db.executescript("""
        CREATE INDEX IF NOT EXISTS idx_scope ON episodes(persona_id,platform,bot_id,user_id,audience_key,id);
        CREATE INDEX IF NOT EXISTS idx_episode_boundary ON episodes(
          persona_id,platform,bot_id,audience_key,user_id,session_id,cid,id);
        CREATE INDEX IF NOT EXISTS idx_versions ON versions(opinion_id,version_no);
        CREATE INDEX IF NOT EXISTS idx_turn ON episodes(turn_key) WHERE turn_key<>'';
        CREATE TEMP VIEW dialogue AS SELECT * FROM main.episodes WHERE role IN ('user','assistant');
        """)

        # The previous scheduler consumed both layers at the same persona cursor.
        # Seed each conversation exactly once: later night runs must never advance it.
        with self.transaction():
            if not self.get_setting("_core_layer_v1", False):
                # Only a model selection is an endorsement. Old manual pins
                # must not silently turn into model votes on switching to auto.
                self.db.execute(
                    """UPDATE opinions SET core_vote=1
                    WHERE core_policy='auto' AND is_core=1 AND origin<>'manual'
                    AND confidence>=0.8 AND evidence_mode<>'inferred'"""
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO settings(key,value) VALUES('_core_layer_v1','true')"
                )
            if not self.get_setting("_session_memory_v1", False):
                fields = ",".join(SCOPE)
                columns = ",".join(f"e.{key}" for key in SCOPE)
                self.db.execute(
                    f"""INSERT OR IGNORE INTO memory_checkpoints({fields},last_episode_id)
                    SELECT {columns},MAX(e.id) FROM episodes e
                    JOIN checkpoints c ON c.persona_id=e.persona_id AND e.id<=c.last_episode_id
                    GROUP BY {columns}"""
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO settings(key,value) VALUES('_session_memory_v1','true')"
                )

        try:
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS raw_search USING fts5(terms,content='')"
            )
        except sqlite3.OperationalError as exc:
            if "no such module: fts5" not in str(exc).lower():
                raise
            self.fts = False
        else:
            self.fts = True
            self.db.create_function(
                "memory_tokens", 1, lambda text: " ".join(_terms(text))
            )
            # Temporary trigger belongs to this connection only. No dependencies on
            # Python functions in other tools opening a database backup.
            self.db.executescript("""
            CREATE TEMP TRIGGER index_episode AFTER INSERT ON main.episodes
            WHEN new.role IN ('user','assistant')
            BEGIN
              INSERT INTO raw_search(rowid,terms) VALUES(new.id,memory_tokens(new.content));
            END;
            INSERT INTO raw_search(rowid,terms)
            SELECT id,memory_tokens(content) FROM dialogue WHERE id>COALESCE((SELECT max(rowid) FROM raw_search),0);
            """)

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def record_episode(self, item: dict[str, Any]) -> int | None:
        with self._lock:
            cur = self.db.execute(
                """INSERT OR IGNORE INTO episodes(
                  event_key,persona_id,persona_name,session_id,audience_key,scope,
                  platform,user_id,bot_id,speaker_id,speaker_name,role,content,created_at,source,cid,turn_key,
                  parent_reply
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item["event_key"],
                    item["persona_id"],
                    item.get("persona_name", ""),
                    item["session_id"],
                    item["audience_key"],
                    item["scope"],
                    item.get("platform", ""),
                    item.get("user_id", ""),
                    item.get("bot_id", ""),
                    item.get("speaker_id", ""),
                    item.get("speaker_name", ""),
                    item["role"],
                    item["content"],
                    item.get("created_at", time.time()),
                    item.get("source", "astrbot"),
                    item.get("cid", ""),
                    item.get("turn_key", ""),
                    item.get("parent_reply", 0),
                ),
            )
            if cur.rowcount == 0:
                row = self.db.execute(
                    "SELECT id,persona_id FROM episodes WHERE event_key=?",
                    (item["event_key"],),
                ).fetchone()
                if (
                    row
                    and row["persona_id"] == "default"
                    and item["persona_id"] != "default"
                ):
                    self.db.execute("BEGIN IMMEDIATE")
                    try:
                        self.db.execute(
                            "UPDATE episodes SET persona_id=?,persona_name=? WHERE id=?",
                            (
                                item["persona_id"],
                                item.get("persona_name", ""),
                                row["id"],
                            ),
                        )
                        self.db.execute(
                            """UPDATE checkpoints SET last_episode_id=MIN(last_episode_id,?),
                               last_status='人格归属已修正，等待重新整理' WHERE persona_id=?""",
                            (int(row["id"]) - 1, item["persona_id"]),
                        )
                        self.db.commit()
                    except Exception:
                        self.db.rollback()
                        raise
                return int(row["id"]) if row else None
            return int(cur.lastrowid)

    def live_turns(self, since, until):
        """Recover native dialogue and confirmed private companion deliveries only."""
        with self._lock:
            rows = self.db.execute(
                """SELECT id, persona_id, platform, bot_id, user_id, audience_key,
                          session_id, cid, scope, role, turn_key, created_at, source, parent_reply,
                          substr(content,1,1200) AS content
                   FROM episodes
                   WHERE id >= COALESCE((SELECT id FROM episodes
                                         ORDER BY id DESC LIMIT 1 OFFSET 4095), 0)
                     AND created_at > ? AND created_at <= ?
                     AND (source='astrbot' OR (source='autonomous_companion'
                          AND scope='private' AND role='assistant'))
                     AND turn_key<>'' AND cid<>'' AND scope IN ('private','group')
                     AND ((role='user' AND speaker_id=user_id)
                          OR (role='assistant' AND speaker_id=bot_id))
                   ORDER BY id""",
                (since, until),
            ).fetchall()
            blocked = self.excluded_evidence([r["id"] for r in rows])
        # A withdrawn question must not reappear via its paired answer or vice versa.
        excluded = {r["turn_key"] for r in rows if r["id"] in blocked}
        return [dict(r) for r in rows if r["turn_key"] not in excluded]

    def speech_predecessors(self, scope, exclude_id):
        """Read only the preceding same-sender turns of this conversation branch."""
        if not scope[6]:
            return []
        with self._lock:
            return self.db.execute(
                f"""SELECT id,content,created_at FROM episodes WHERE {SCOPE_SQL}
                AND role='user' AND speaker_id=user_id AND (? IS NULL OR id<?)
                AND created_at BETWEEN ? AND ? ORDER BY created_at DESC,id DESC LIMIT 8""",
                (
                    *scope,
                    exclude_id or None,
                    exclude_id,
                    time.time() - 300,
                    time.time(),
                ),
            ).fetchall()

    def own_words(
        self,
        scope,
        channel,
        start,
        end,
        shared,
        cross,
        exclude_id,
        recent,
        *,
        before=None,
        recent_seconds=120,
        limit=256,
    ):
        """Apply author, audience and time before limiting the candidate pool."""
        persona, platform, bot, audience, user, session, cid = scope
        if not all((persona, platform, bot, user, session, audience)):
            return []
        where = [
            "persona_id=? AND platform=? AND bot_id=? AND user_id=?",
            "role='user' AND speaker_id=user_id AND scope=? AND id<>?",
        ]
        args = [persona, platform, bot, user, channel, exclude_id or 0]
        if before:
            # The original question is the cutoff, including when timestamps tie.
            where.append("created_at<=? AND id<?")
            args.extend(before)
        if not shared:
            where.append("session_id=? AND cid=?")
            args.extend((session, cid))
        if not (shared and cross) or (
            channel == "group" and audience.startswith("group:")
        ):
            where.append("audience_key=?")
            args.append(audience)
        elif channel == "private":
            where.append("audience_key=?")
            args.append(f"dm:{platform}:{bot}:{user}")
        else:
            where.append("audience_key LIKE 'group:%'")
        if start:
            where.append("date(created_at,'unixepoch','localtime') BETWEEN ? AND ?")
            args.extend((start, end))
        elif recent:
            where.append("created_at>?")
            args.append((before[0] if before else time.time()) - recent_seconds)
        with self._lock:
            rows = self.db.execute(
                f"""SELECT id,content,created_at,scope,session_id,cid,source FROM episodes
                WHERE {" AND ".join(where)}
                ORDER BY created_at DESC,id DESC LIMIT ?""",
                [*args, max(1, min(256, limit))],
            ).fetchall()
            blocked = self.excluded_evidence([row["id"] for row in rows])
        return [dict(row) for row in rows if row["id"] not in blocked]

    def recent(
        self,
        persona,
        session,
        audience_key,
        shared,
        user,
        bot,
        platform,
        cid,
        query,
        *,
        expanded=None,
        start="",
        end="",
        share_same_user=False,
        channel="",
    ):
        terms = expanded if expanded is not None else query_terms(query)
        if not terms and not start:
            return []
        if shared and share_same_user and str(audience_key).startswith("group:"):
            scope = """persona_id=? AND platform=? AND bot_id=?
                AND ((audience_key=? AND audience_key LIKE 'group:%')
                  OR (audience_key LIKE 'dm:%' AND user_id=?))"""
            args = (persona, platform, bot, audience_key, user)
        elif shared and share_same_user:
            scope = "persona_id=? AND platform=? AND bot_id=? AND user_id=?"
            args = (persona, platform, bot, user)
        else:
            scope = """persona_id=? AND platform=? AND bot_id=? AND user_id=? AND audience_key=?
                AND (? OR (session_id=? AND cid=?))"""
            args = (persona, platform, bot, user, audience_key, shared, session, cid)
        scope += " AND role IN ('user','assistant')"
        if channel:
            scope += " AND scope=?"
            args = (*args, channel)
        if start:
            scope += " AND date(created_at,'unixepoch','localtime') BETWEEN ? AND ?"
            args = (*args, start, end)
        with self._lock:
            if not terms:
                return [
                    dict(row)
                    for row in self.db.execute(
                        f"SELECT id,role,content,created_at,speaker_id,speaker_name,scope,audience_key,user_id,session_id,cid FROM episodes WHERE {scope} ORDER BY id DESC LIMIT 32",
                        args,
                    )
                ]
            if self.fts:
                match = " OR ".join(f'"{term}"' for term in terms)
                rows = self.db.execute(
                    f"""
                    SELECT episodes.id,role,content,created_at,speaker_id,speaker_name,scope,audience_key,user_id,session_id,cid FROM raw_search
                    JOIN episodes ON episodes.id=raw_search.rowid
                    WHERE raw_search MATCH ? AND {scope}
                    ORDER BY bm25(raw_search), id DESC LIMIT 64""",
                    (match, *args),
                )
                return [
                    dict(r, bonus=0.28 / (1 + rank / 8)) for rank, r in enumerate(rows)
                ]
            conditions = " OR ".join("instr(lower(content),?)>0" for _ in terms)
            return [
                dict(r)
                for r in self.db.execute(
                    f"""
                SELECT id,role,content,created_at,speaker_id,speaker_name,scope,audience_key,user_id,session_id,cid FROM episodes
                WHERE {scope} AND ({conditions}) ORDER BY id DESC LIMIT 200""",
                    (*args, *terms),
                )
            ]

    def opinion(self, oid: str):
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM opinions WHERE id=?", (oid,)
            ).fetchone()
            return self._opinion_row(row) if row else None

    def labels(self, ids):
        result = {}
        with self._lock:
            for i in range(0, len(ids), 500):
                chunk = ids[i : i + 500]
                marks = ",".join("?" for _ in chunk)
                rows = self.db.execute(
                    f"SELECT id,speaker_name,user_id FROM episodes WHERE id IN ({marks})",
                    chunk,
                )
                result.update(
                    {
                        row["id"]: (row["speaker_name"] or "对方")
                        + " · "
                        + row["user_id"][-4:]
                        for row in rows
                    }
                )
        return result

    def speaker_names(self, persona_id):
        """Return local display names only, partitioned by platform and bot."""
        names = {}
        with self._lock:
            rows = self.db.execute(
                """SELECT DISTINCT platform,bot_id,speaker_name FROM episodes
                WHERE persona_id=? AND role='user' AND user_id<>'' AND speaker_id=user_id
                AND length(speaker_name) BETWEEN 1 AND 48""",
                (persona_id,),
            )
            for platform, bot, name in rows:
                names.setdefault((platform, bot), set()).add(name.strip())
        return names

    def activity(self):
        with self._lock:
            join = " AND ".join(f"e.{key}=m.{key}" for key in SCOPE)
            return {
                r["persona_id"]: dict(r)
                for r in self.db.execute(f"""
              SELECT e.persona_id, COUNT(*) AS episodes,
                     SUM(e.id > COALESCE(c.last_episode_id,0)) AS pending,
                     SUM(e.id > COALESCE(m.last_episode_id,0)) AS memory_pending
              FROM dialogue e LEFT JOIN checkpoints c ON e.persona_id=c.persona_id
              LEFT JOIN memory_checkpoints m ON {join}
              GROUP BY e.persona_id""")
            }

    def latest_sessions(self, persona_id):
        with self._lock:
            return [
                r[0]
                for r in self.db.execute(
                    """
              SELECT session_id FROM dialogue WHERE persona_id=?
              GROUP BY session_id ORDER BY MAX(id) DESC LIMIT 20""",
                    (persona_id,),
                )
            ]

    def pending_personas(self) -> list[str]:
        with self._lock:
            rows = self.db.execute("""
              SELECT DISTINCT e.persona_id FROM dialogue e
              LEFT JOIN checkpoints c ON c.persona_id=e.persona_id
              WHERE e.id > COALESCE(c.last_episode_id,0)
            """).fetchall()
            return [str(r[0]) for r in rows]

    def backlog(self):
        with self._lock:
            return {
                row[0]: row[1]
                for row in self.db.execute("""
                SELECT q.persona_id,count(*) FROM legacy_queue q JOIN dialogue e ON q.persona_id=e.persona_id
                AND e.id>q.cursor AND e.id<=q.until_id GROUP BY q.persona_id""")
            }

    def pending(
        self, persona_id: str, legacy=False
    ) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            if legacy:
                pending = self.db.execute(
                    "SELECT cursor,until_id FROM legacy_queue WHERE persona_id=?",
                    (persona_id,),
                ).fetchone()
                if not pending:
                    return [], 0
                rows = self.db.execute(
                    "SELECT * FROM dialogue WHERE persona_id=? AND id>? AND id<=? ORDER BY id LIMIT 1500",
                    (persona_id, *pending),
                )
                return [dict(row) for row in rows], pending[0]
            cursor = self.db.execute(
                "SELECT last_episode_id FROM checkpoints WHERE persona_id=?",
                (persona_id,),
            ).fetchone()
            last_id = int(cursor[0]) if cursor else 0
            rows = self.db.execute(
                "SELECT * FROM dialogue WHERE persona_id=? AND id>? ORDER BY id LIMIT 1500",
                (persona_id, last_id),
            ).fetchall()
            return [dict(r) for r in rows], last_id

    @staticmethod
    def _completed_turns(rows):
        """Count answered chats and confirmed autonomous replies once each."""
        questions = {}
        completed = {}
        legacy = None
        inbound_keys = {
            row["turn_key"] for row in rows if row["role"] == "user" and row["turn_key"]
        }
        for i, row in enumerate(rows):
            key = row["turn_key"]
            if row["role"] == "user":
                # Pre-turn-key archives have only the chronological roles.
                legacy = None if key else row["id"]
                if key:
                    questions[key] = row["id"]
            elif row["role"] == "assistant":
                question = questions.get(key) if key else legacy
                if question is not None:
                    completed[question] = i + 1
                elif (
                    key
                    and key not in inbound_keys
                    and row["source"] == "autonomous_companion"
                ):
                    # An actually dispatched proactive reply is an experience on
                    # its own. Its shared turn key keeps segmented text as one
                    # memory batch trigger rather than counting each segment.
                    completed[f"autonomous:{key}"] = i + 1
                legacy = None
        return completed

    def pending_memory(self, scope):
        if len(scope) != len(SCOPE):
            return [], 0
        with self._lock:
            cursor = self.db.execute(
                f"SELECT last_episode_id FROM memory_checkpoints WHERE {SCOPE_SQL}",
                scope,
            ).fetchone()
            last_id = int(cursor[0]) if cursor else 0
            # Only fetch text through a completed reply. A later pending question
            # must not block or be consumed by the previous batch.
            rows = self.db.execute(
                f"SELECT id,role,turn_key,source FROM dialogue WHERE {SCOPE_SQL} AND id>? ORDER BY id",
                (*scope, last_id),
            ).fetchall()
            turns = self._completed_turns(rows)
            if not turns:
                return [], last_id
            end = sorted(turns.values())[min(len(turns), 100) - 1]
            until = rows[end - 1]["id"]
            batch = self.db.execute(
                f"SELECT * FROM dialogue WHERE {SCOPE_SQL} AND id>? AND id<=? ORDER BY id",
                (*scope, last_id, until),
            )
            return [dict(row) for row in batch], last_id

    def ready_memory_sessions(
        self, trigger_rounds, idle_seconds, now=None, *, manual=False
    ):
        now = time.time() if now is None else now
        columns = ",".join(f"e.{key}" for key in SCOPE)
        join = " AND ".join(f"e.{key}=c.{key}" for key in SCOPE)
        ready = []
        with self._lock:
            pending = self.db.execute(
                f"""SELECT {columns},e.id,e.role,e.turn_key,e.source,e.created_at
                FROM dialogue e LEFT JOIN memory_checkpoints c ON {join}
                WHERE e.id>COALESCE(c.last_episode_id,0)
                AND (? OR COALESCE(c.failed,0)=0 OR c.last_attempt_at<=?)
                ORDER BY {columns},e.id""",
                (manual, now - 300),
            )
            for scope, rows in groupby(
                pending, key=lambda r: tuple(r[k] for k in SCOPE)
            ):
                group = list(rows)
                turns = self._completed_turns(group)
                latest = group[-1]["created_at"]
                if turns and (
                    manual
                    or len(turns) >= trigger_rounds
                    or idle_seconds > 0
                    and now - latest >= idle_seconds
                ):
                    ready.append((scope, latest))
        return [scope for scope, _ in sorted(ready, key=lambda item: item[1])]

    def commit_memory_batch(
        self,
        scope,
        last_episode_id,
        memories,
        expected_cursor,
        status="会话记忆整理完成",
    ):
        if len(scope) != len(SCOPE):
            raise ConcurrentEdit("记忆会话范围无效")
        now = time.time()
        fields = ",".join(SCOPE)
        marks = ",".join("?" for _ in SCOPE)
        where = " AND ".join(f"{key}=?" for key in SCOPE)
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                cursor = self.db.execute(
                    f"SELECT last_episode_id FROM memory_checkpoints WHERE {where}",
                    scope,
                ).fetchone()
                if int(cursor[0] if cursor else 0) != expected_cursor:
                    raise ConcurrentEdit("记忆整理进度已变化，请重试")
                for memory in memories:
                    self._apply_memory(scope[0], memory, now)
                self.db.execute(
                    f"""INSERT INTO memory_checkpoints({fields},last_episode_id,last_attempt_at,last_status)
                    VALUES({marks},?,?,?) ON CONFLICT({fields}) DO UPDATE SET
                    last_episode_id=excluded.last_episode_id,last_attempt_at=excluded.last_attempt_at,
                    last_status=excluded.last_status,failed=0""",
                    (*scope, last_episode_id, now, status),
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def fail_memory_batch(self, scope, expected_cursor, status):
        if len(scope) != len(SCOPE):
            return
        now = time.time()
        fields = ",".join(SCOPE)
        marks = ",".join("?" for _ in SCOPE)
        with self._lock:
            self.db.execute(
                f"""INSERT INTO memory_checkpoints({fields},last_episode_id,last_attempt_at,last_status,failed)
                VALUES({marks},?,?,?,1) ON CONFLICT({fields}) DO UPDATE SET failed=1,
                last_attempt_at=excluded.last_attempt_at,last_status=excluded.last_status
                WHERE memory_checkpoints.last_episode_id=?""",
                (*scope, expected_cursor, now, status, expected_cursor),
            )

    def opinions(
        self, persona_id: str | None = None, include_history: bool = False
    ) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM opinions"
            args: tuple[Any, ...] = ()
            where = []
            if persona_id:
                where.append("persona_id=?")
                args = (persona_id,)
            if not include_history:
                where.append("status='active'")
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY is_core DESC, updated_at DESC"
            return [self._opinion_row(r) for r in self.db.execute(sql, args).fetchall()]

    @staticmethod
    def _opinion_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        for key in ("evidence_ids", "audience_keys"):
            try:
                out[key] = json.loads(out.get(key) or "[]")
            except (TypeError, ValueError):
                out[key] = []
        out["is_core"] = bool(out.get("is_core"))
        return out

    def episodes(
        self,
        *,
        session_id: str | None = None,
        persona_id: str | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        limit = min(max(1, int(limit)), 500)
        offset = max(0, int(offset))
        with self._lock:
            where = []
            args: list[Any] = []
            if session_id:
                where.append("session_id=?")
                args.append(session_id)
            if persona_id:
                where.append("persona_id=?")
                args.append(persona_id)
            if query:
                where.append("(instr(content,?)>0 OR instr(speaker_name,?)>0)")
                args.extend((query, query))
            sql = "SELECT * FROM dialogue"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
            rows = self.db.execute(sql, (*args, limit, offset)).fetchall()
            return [dict(r) for r in rows]

    def episode_count(
        self, persona_id: str | None = None, query: str | None = None
    ) -> int:
        with self._lock:
            where = []
            args: list[Any] = []
            if persona_id:
                where.append("persona_id=?")
                args.append(persona_id)
            if query:
                where.append("(instr(content,?)>0 OR instr(speaker_name,?)>0)")
                args.extend((query, query))
            if where:
                row = self.db.execute(
                    "SELECT COUNT(*) FROM dialogue WHERE " + " AND ".join(where), args
                ).fetchone()
            else:
                row = self.db.execute("SELECT COUNT(*) FROM dialogue").fetchone()
            return int(row[0])

    def personas(self) -> list[dict[str, str]]:
        with self._lock:
            rows = self.db.execute("""
              SELECT p.persona_id,
                COALESCE((SELECT e.persona_name FROM episodes e
                  WHERE e.persona_id=p.persona_id AND e.persona_name<>''
                  ORDER BY e.id DESC LIMIT 1), p.persona_id) AS persona_name
              FROM (
                SELECT persona_id FROM episodes
                UNION SELECT persona_id FROM opinions
              ) p ORDER BY p.persona_id
            """).fetchall()
            return [
                {"id": str(row["persona_id"]), "name": str(row["persona_name"])}
                for row in rows
            ]

    def evidence(
        self, ids: list[int], *, identity_only: bool = False, with_names: bool = False
    ) -> list[dict[str, Any]]:
        columns = (
            "id,persona_id,session_id,cid,platform,bot_id,user_id,audience_key,role,speaker_id,source"
            if identity_only
            else "*"
        )
        if identity_only and with_names:
            columns += ",speaker_name"
        rows = []
        unique = sorted(set(ids))
        with self._lock:
            for i in range(0, len(unique), 500):
                chunk = unique[i : i + 500]
                marks = ",".join("?" for _ in chunk)
                rows.extend(
                    dict(r)
                    for r in self.db.execute(
                        f"SELECT {columns} FROM episodes WHERE id IN ({marks}) ORDER BY id",
                        chunk,
                    )
                )
        return rows

    def commit_batch(
        self,
        persona_id: str,
        last_episode_id: int,
        updates: list[dict[str, Any]],
        status: str = "整理完成",
        *,
        memories: list[dict[str, Any]] | None = None,
        core_reviews: list[dict[str, Any]] | None = None,
        expected_cursor: int | None = None,
        legacy: bool = False,
    ) -> int:
        now = time.time()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                if legacy:
                    updated = self.db.execute(
                        """UPDATE legacy_queue SET cursor=? WHERE persona_id=? AND cursor=? AND until_id>=?""",
                        (last_episode_id, persona_id, expected_cursor, last_episode_id),
                    )
                    if updated.rowcount != 1 or updates:
                        raise ConcurrentEdit("补整理进度已变化，请重试")
                    for item in memories or []:
                        if item["action"] != "create":
                            raise ConcurrentEdit("补整理不能覆盖现有记录")
                        scope = self.evidence(item["evidence_ids"], identity_only=True)[
                            0
                        ]
                        if self.db.execute(
                            """SELECT 1 FROM memories WHERE persona_id=:persona_id AND platform=:platform
                            AND bot_id=:bot_id AND user_id=:user_id AND audience_key=:audience_key
                            AND session_id=:session_id AND cid=:cid AND kind=:kind
                            AND (claim=:claim OR (slot!='' AND slot=:slot) OR (subject=:subject AND kind NOT IN ('event','summary','milestone')))""",
                            {**scope, **item},
                        ).fetchone():
                            continue
                        self._apply_memory(persona_id, item, now)
                    self.db.commit()
                    return 0
                if expected_cursor is not None:
                    row = self.db.execute(
                        "SELECT last_episode_id FROM checkpoints WHERE persona_id=?",
                        (persona_id,),
                    ).fetchone()
                    if int(row[0] if row else 0) != expected_cursor:
                        raise ConcurrentEdit("整理进度已变化，请重试")
                for memory in memories or []:
                    self._apply_memory(persona_id, memory, now)
                for change in updates:
                    action = change.get("action", "revise")
                    oid = str(change.get("id") or "")
                    if action == "create" or not oid:
                        oid = str(uuid.uuid4())
                        item = {
                            **change,
                            "id": oid,
                            "persona_id": persona_id,
                            "status": "active",
                            "created_at": now,
                            "updated_at": now,
                        }
                        self._write_opinion(
                            item, reason=str(change.get("reason") or "夜间整理")
                        )
                    else:
                        old_row = self.db.execute(
                            "SELECT * FROM opinions WHERE id=? AND persona_id=?",
                            (oid, persona_id),
                        ).fetchone()
                        if (
                            not old_row
                            or old_row["status"] != "active"
                            or change.get("expected_at", old_row["updated_at"])
                            != old_row["updated_at"]
                        ):
                            raise ConcurrentEdit("整理时观点被改动，等待重新整理")
                        old = self._opinion_row(old_row)
                        change = {**change, "origin": "model"}
                        change["core_vote"] = int(bool(change.get("is_core")))
                        change["core_note"] = str(change.get("reason", "")) if change["core_vote"] else ""
                        self._archive(old, change.get("reason", "夜间更新"), now)
                        if action == "retract":
                            old.update(change)
                            old["status"] = "retracted"
                            old["updated_at"] = now
                            self._write_opinion(
                                old, reason=str(change.get("reason") or "撤回")
                            )
                        else:
                            item = {
                                **old,
                                **change,
                                "id": oid,
                                "persona_id": persona_id,
                                "status": "active",
                                "updated_at": now,
                            }
                            self._write_opinion(
                                item, reason=str(change.get("reason") or "夜间更新")
                            )
                reviewed = sum(self._review_core(persona_id, review, now)
                               for review in core_reviews or ())
                if reviewed:
                    status += f"，核心调整 {reviewed}"
                self.db.execute(
                    """INSERT INTO checkpoints(persona_id,last_episode_id,last_run_at,last_status)
                       VALUES(?,?,?,?) ON CONFLICT(persona_id) DO UPDATE SET
                       last_episode_id=excluded.last_episode_id,last_run_at=excluded.last_run_at,
                       last_status=excluded.last_status""",
                    (persona_id, last_episode_id, now, status),
                )
                self.db.commit()
                return reviewed
            except Exception:
                self.db.rollback()
                raise

    def save_manual(self, item: dict[str, Any], reason: str = "手动编辑") -> None:
        now = time.time()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute(
                    "SELECT * FROM opinions WHERE id=?", (item["id"],)
                ).fetchone()
                if not row:
                    raise KeyError(item["id"])
                old = self._opinion_row(row)
                if old["updated_at"] != item.get("updated_at", old["updated_at"]):
                    raise ConcurrentEdit("这条观点已被更新，请刷新后再编辑")
                self._archive(old, reason, now)
                self._write_opinion(
                    {**old, **item, "updated_at": now, "origin": "manual"},
                    reason=item.get("reason") or reason,
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def _archive(self, item: dict[str, Any], reason: str, now: float) -> None:
        row = self.db.execute(
            "SELECT COALESCE(MAX(version_no),0) FROM versions WHERE opinion_id=?",
            (item["id"],),
        ).fetchone()
        self.db.execute(
            "INSERT INTO versions(id,opinion_id,version_no,snapshot,change_reason,created_at) VALUES(?,?,?,?,?,?)",
            (str(uuid.uuid4()), item["id"], int(row[0]) + 1, _dump(item), reason, now),
        )

    def _write_opinion(self, item: dict[str, Any], reason: str) -> None:
        previous = self.db.execute(
            "SELECT is_core,core_policy FROM opinions WHERE id=?", (item["id"],)
        ).fetchone()
        if "core_vote" not in item:
            item["core_vote"] = int(
                bool(item.get("is_core")) and item.get("core_policy", "auto") == "auto"
            )
        if item["core_vote"] and "core_note" not in item:
            item["core_note"] = reason
        self._assign_core(item, previous, item.get("updated_at", time.time()))
        self.db.execute(
            """INSERT INTO opinions(id,persona_id,kind,subject,claim,evidence_mode,confidence,
              is_core,status,evidence_ids,audience_keys,reason,created_at,updated_at,core_policy,origin,narrative,
              core_vote,core_note,core_turns,core_retired_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,subject=excluded.subject,
              claim=excluded.claim,evidence_mode=excluded.evidence_mode,confidence=excluded.confidence,
              is_core=excluded.is_core,status=excluded.status,evidence_ids=excluded.evidence_ids,
              audience_keys=excluded.audience_keys,reason=excluded.reason,updated_at=excluded.updated_at,
              core_policy=excluded.core_policy,origin=excluded.origin,narrative=excluded.narrative,
              core_vote=excluded.core_vote,core_note=excluded.core_note,core_turns=excluded.core_turns,
              core_retired_at=excluded.core_retired_at""",
            (
                item["id"],
                item["persona_id"],
                item["kind"],
                item.get("subject", ""),
                item["claim"],
                item.get("evidence_mode", "self_reflection"),
                max(0.0, min(1.0, float(item.get("confidence", 0.5)))),
                int(bool(item.get("is_core", False))),
                item.get("status", "active"),
                _dump(item.get("evidence_ids", [])),
                _dump(item.get("audience_keys", [])),
                reason,
                item.get("created_at", time.time()),
                item.get("updated_at", time.time()),
                item.get("core_policy", "auto"),
                item.get("origin", "model"),
                item.get("narrative", ""),
                item["core_vote"],
                item["core_note"],
                item["core_turns"],
                item["core_retired_at"],
            ),
        )

    def versions(self, opinion_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM versions WHERE opinion_id=? ORDER BY version_no DESC",
                    (opinion_id,),
                ).fetchall()
            ]

    def restore(
        self, opinion_id: str, version_id: str, expected_at: float | None = None
    ) -> None:
        now = time.time()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                current = self.db.execute(
                    "SELECT * FROM opinions WHERE id=?", (opinion_id,)
                ).fetchone()
                version = self.db.execute(
                    "SELECT * FROM versions WHERE id=? AND opinion_id=?",
                    (version_id, opinion_id),
                ).fetchone()
                if not current or not version:
                    raise KeyError(opinion_id)
                if expected_at is not None and expected_at != current["updated_at"]:
                    raise ConcurrentEdit("这条观点已被更新，请刷新后再恢复")
                self._archive(self._opinion_row(current), "恢复旧版", now)
                snap = json.loads(version["snapshot"])
                snap["updated_at"] = now
                snap.setdefault("status", "active")
                self._write_opinion(
                    snap,
                    reason=f"恢复版本 {version['version_no']} · {snap.get('reason', '')}"[
                        :500
                    ],
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def record_run_failure(self, persona_id: str, message: str) -> None:
        with self._lock:
            self.db.execute(
                """INSERT INTO checkpoints(persona_id,last_episode_id,last_run_at,last_status)
                VALUES(?,0,?,?) ON CONFLICT(persona_id) DO UPDATE SET
                last_run_at=excluded.last_run_at,last_status=excluded.last_status""",
                (persona_id, time.time(), message[:300]),
            )

    def get_setting(self, key: str, default: Any) -> Any:
        with self._lock:
            row = self.db.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
            return json.loads(row[0]) if row else default

    def set_settings(self, values: dict[str, Any]) -> None:
        with self._lock:
            self.db.executemany(
                "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [(k, _dump(v)) for k, v in values.items()],
            )

    def memory_status(self):
        with self._lock:
            return [
                dict(r)
                for r in self.db.execute("""
                SELECT persona_id,substr(user_id,-4) AS tail,last_attempt_at AS last_run_at,
                       last_status,failed FROM memory_checkpoints
                WHERE last_attempt_at>0 ORDER BY last_attempt_at DESC""")
            ]

    def run_status(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM checkpoints ORDER BY persona_id"
                ).fetchall()
            ]

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "episodes": int(
                    self.db.execute("SELECT COUNT(*) FROM dialogue").fetchone()[0]
                ),
                "opinions": int(
                    self.db.execute(
                        "SELECT COUNT(*) FROM opinions WHERE status='active'"
                    ).fetchone()[0]
                ),
                "core": int(
                    self.db.execute(
                        "SELECT COUNT(*) FROM opinions WHERE status='active' AND is_core=1"
                    ).fetchone()[0]
                ),
            }

    def record_model_usage(
        self,
        kind: str,
        model: str,
        status: str,
        input_other: int | None = None,
        input_cached: int | None = None,
        output: int | None = None,
    ) -> None:
        """Keep bounded usage metadata only; never persist prompts or responses."""
        with self._lock:
            self.db.execute(
                """INSERT INTO model_usage(
                     kind,model,status,input_other,input_cached,output,created_at
                   ) VALUES(?,?,?,?,?,?,?)""",
                (
                    str(kind)[:32],
                    str(model or "未知模型")[:120],
                    str(status)[:16],
                    input_other,
                    input_cached,
                    output,
                    time.time(),
                ),
            )
            # Keep enough history for recent inspection without unbounded growth.
            self.db.execute(
                "DELETE FROM model_usage WHERE id NOT IN "
                "(SELECT id FROM model_usage ORDER BY id DESC LIMIT 1000)"
            )

    def model_usage_summary(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            def summarize(since: float) -> dict[str, int]:
                row = self.db.execute(
                    """SELECT COUNT(*) AS calls,
                              COUNT(input_other) AS reported_calls,
                              COALESCE(SUM(input_other),0) AS input_other,
                              COALESCE(SUM(input_cached),0) AS input_cached,
                              COALESCE(SUM(output),0) AS output
                       FROM model_usage WHERE created_at>=?""",
                    (since,),
                ).fetchone()
                input_other = int(row["input_other"] or 0)
                input_cached = int(row["input_cached"] or 0)
                output = int(row["output"] or 0)
                return {
                    "calls": int(row["calls"] or 0),
                    "reported_calls": int(row["reported_calls"] or 0),
                    "unknown_calls": max(
                        0, int(row["calls"] or 0) - int(row["reported_calls"] or 0)
                    ),
                    "input_other": input_other,
                    "input_cached": input_cached,
                    "output": output,
                    "total": input_other + input_cached + output,
                }

            recent = [
                dict(row)
                for row in self.db.execute(
                    """SELECT kind,model,status,input_other,input_cached,output,created_at
                       FROM model_usage ORDER BY id DESC LIMIT 30"""
                )
            ]
            return {
                "last_24h": summarize(now - 24 * 60 * 60),
                "last_7d": summarize(now - 7 * 24 * 60 * 60),
                "recent": recent,
            }

    def mark_accessed(self, memory_ids, *, targeted=()):
        ids = list(dict.fromkeys(str(mid) for mid in memory_ids if mid))
        if not ids:
            return 0
        now = time.time()
        with self._lock:
            # Passive injection is not renewed interest. Only explicit topical
            # hits extend the lifetime of an automatic core.
            if targeted:
                for table in ("memories", "opinions"):
                    self.db.execute(
                        f"""UPDATE {table} SET core_touched_at=? WHERE is_core=1
                        AND core_policy='auto' AND status='active'
                        AND id IN (SELECT value FROM json_each(?))""",
                        (now, _dump(targeted)),
                    )
            changed = 0
            for start in range(0, len(ids), 400):
                chunk = ids[start : start + 400]
                marks = ",".join("?" for _ in chunk)
                changed += self.db.execute(
                    f"UPDATE memories SET last_accessed_at=?,access_count=access_count+1 "
                    f"WHERE status='active' AND id IN ({marks})",
                    (now, *chunk),
                ).rowcount
            return changed

    def maintain_cores(self, persona="", now=None):
        """Recheck automatic selections locally, even without new dialogue."""
        now = time.time() if now is None else now
        changed = 0
        with self.transaction():
            for table in ("memories", "opinions"):
                rows = self.db.execute(
                    f"""SELECT * FROM {table} WHERE status='active' AND is_core=1
                    AND core_policy='auto' AND (?='' OR persona_id=?)""",
                    (persona, persona),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    item["evidence_ids"] = json.loads(row["evidence_ids"])
                    if not item["core_turns"] and not item.get("import_mode"):
                        item["core_turns"] = self._turn_count(item)
                        self.db.execute(
                            f"UPDATE {table} SET core_turns=? WHERE id=?",
                            (item["core_turns"], item["id"]),
                        )
                    selected, reason = decision(item, now)
                    last = max(
                        item["updated_at"],
                        item.get("observed_at", 0),
                        item["core_touched_at"],
                    )
                    if selected:
                        if now - last < lifetime(item) * DAY:
                            continue
                        reason = f"已 {lifetime(item)} 天没有相关对话命中或新依据，退回普通层"
                        item.update(core_vote=-1, core_note=reason)
                    self._update_core(table, item, False, reason, now)
                    changed += 1
        return changed

    def _review_core(self, persona_id, review, now):
        item = self.memory(review["id"])
        if (
            not item
            or item["persona_id"] != persona_id
            or item["status"] != "active"
            or item["updated_at"] != review["expected_at"]
            or item["core_policy"] != "auto"
        ):
            return 0
        vote = review["decision"]
        original = item.copy()
        item["core_vote"] = 1 if vote == "promote" else -1
        item["core_note"] = review["reason"]
        selected, _ = decision(item, now)
        if selected == item["is_core"] or (vote == "promote" and not selected):
            return 0
        if vote == "supersede":
            if not item.get("import_mode"):
                return 0
            self._archive_memory(original, review["reason"], now)
            self.db.execute(
                "UPDATE memories SET status='archived' WHERE id=?", (item["id"],)
            )
        self._update_core(
            "memories", item, selected, review["reason"], now, review["evidence_ids"]
        )
        return 1

    def _update_core(self, table, item, selected, reason, now, evidence_ids=()):
        self.db.execute(
            f"""UPDATE {table} SET is_core=?,core_vote=?,core_note=?,
                core_retired_at=?,updated_at=? WHERE id=?""",
            (
                selected,
                item["core_vote"],
                item["core_note"],
                0 if selected else now,
                now,
                item["id"],
            ),
        )
        if table == "memories":
            # The searchable text did not change. Do not buy a new embedding.
            self.db.execute(
                "UPDATE memory_vectors SET revision=? WHERE memory_id=? AND revision=?",
                (now, item["id"], item["updated_at"]),
            )
        self.db.execute(
            "INSERT INTO core_changes(record_id,selected,reason,created_at,evidence_ids) VALUES(?,?,?,?,?)",
            (item["id"], selected, reason, now, _dump(evidence_ids)),
        )

    def forget_faded_memories(self, forget_days):
        """Delete faded non-core memories and only source turns no record still needs."""
        with self._lock:
            candidates = [
                dict(row)
                for row in self.db.execute(
                    "SELECT * FROM memories WHERE status='active' AND is_core=0 AND core_policy<>'pinned'"
                )
                if fade_percent(dict(row), forget_days) >= 100
            ]
            if not candidates:
                return {"memories": 0, "episodes": 0}
            evidence_ids = {
                eid for item in candidates for eid in json.loads(item["evidence_ids"])
            }
            deleted_episodes = set()
            with self.transaction():
                for item in candidates:
                    mid = item["id"]
                    evidence_ids.update(r[0] for r in self.db.execute(
                        "SELECT j.value FROM core_changes c,json_each(c.evidence_ids) j WHERE record_id=?",
                        (mid,),
                    ))
                    self.db.execute(
                        "DELETE FROM memory_history WHERE memory_id=?", (mid,)
                    )
                    self.db.execute(
                        "DELETE FROM memory_sources WHERE memory_id=?", (mid,)
                    )
                    self.db.execute(
                        "DELETE FROM memory_terms WHERE memory_id=?", (mid,)
                    )
                    self.db.execute(
                        "DELETE FROM memory_vectors WHERE memory_id=?", (mid,)
                    )
                    self.db.execute("DELETE FROM memories WHERE id=?", (mid,))

                pending = set(evidence_ids)
                while pending:
                    eid = pending.pop()
                    source = self.db.execute(
                        "SELECT id,turn_key,persona_id,platform,bot_id,audience_key,user_id,session_id,cid "
                        "FROM episodes WHERE id=?",
                        (eid,),
                    ).fetchone()
                    if not source:
                        continue
                    turn = [eid]
                    if source["turn_key"]:
                        scope_sql = " AND ".join(f"{key}=?" for key in SCOPE)
                        turn.extend(
                            row[0]
                            for row in self.db.execute(
                                f"SELECT id FROM episodes WHERE turn_key=? AND {scope_sql}",
                                (source["turn_key"], *(source[key] for key in SCOPE)),
                            )
                        )
                    turn = list(dict.fromkeys(turn))
                    pending.difference_update(turn)
                    referenced_turn = False
                    for tid in turn:
                        referenced = self.db.execute(
                            "SELECT EXISTS(SELECT 1 FROM memory_sources WHERE episode_id=?) "
                            "OR EXISTS(SELECT 1 FROM memory_history h,json_each(h.snapshot,'$.evidence_ids') j WHERE j.value=?) "
                            "OR EXISTS(SELECT 1 FROM memories m,json_each(m.evidence_ids) j WHERE j.value=?) "
                            "OR EXISTS(SELECT 1 FROM opinions o,json_each(o.evidence_ids) j WHERE j.value=?) "
                            "OR EXISTS(SELECT 1 FROM core_changes c,json_each(c.evidence_ids) j WHERE j.value=?) "
                            "OR EXISTS(SELECT 1 FROM versions v,json_each(v.snapshot,'$.evidence_ids') j WHERE j.value=?)",
                            (tid, tid, tid, tid, tid, tid),
                        ).fetchone()[0]
                        referenced_turn = referenced_turn or bool(referenced)
                    if not referenced_turn:
                        marks = ",".join("?" for _ in turn)
                        if self.db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_search'"
                        ).fetchone():
                            for row in self.db.execute(
                                f"SELECT id,content FROM dialogue WHERE id IN ({marks})",
                                turn,
                            ).fetchall():
                                self.db.execute(
                                    "INSERT INTO raw_search(raw_search,rowid,terms) VALUES('delete',?,?)",
                                    (row["id"], " ".join(_terms(row["content"]))),
                                )
                        self.db.execute(
                            f"DELETE FROM episodes WHERE id IN ({marks})", turn
                        )
                        deleted_episodes.update(turn)
            return {"memories": len(candidates), "episodes": len(deleted_episodes)}
