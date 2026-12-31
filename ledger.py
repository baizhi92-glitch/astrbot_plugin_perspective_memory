"""Versioned records, provenance and derived indexes in the archive's database."""

from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager

from .core import DAY, attribute_key, decision, expired
from .reflection import boundary, same_user_allowed
from .retrieval import _terms

KINDS = {
    "fact": "事实",
    "preference": "偏好",
    "relationship": "关系",
    "event": "经历",
    "commitment": "约定",
    "project": "项目",
    "summary": "日记",
    "routine": "习惯",
    "milestone": "重要时刻",
    "procedure": "做事方法",
}
STATES = {"open", "done", "cancelled"}
SCOPE = (
    "persona_id",
    "platform",
    "bot_id",
    "audience_key",
    "user_id",
    "session_id",
    "cid",
)
FIELDS = (
    "id",
    *SCOPE,
    "kind",
    "subject",
    "claim",
    "narrative",
    "import_mode",
    "import_until",
    "slot",
    "tags",
    "importance",
    "confidence",
    "state",
    "event_date",
    "expires_at",
    "is_core",
    "core_policy",
    "core_vote",
    "core_note",
    "core_turns",
    "core_retired_at",
    "status",
    "evidence_ids",
    "reason",
    "origin",
    "created_at",
    "updated_at",
    "observed_at",
)
SCOPE_SQL = " AND ".join(f"{name}=?" for name in SCOPE)


class ConcurrentEdit(ValueError):
    """An editor or nightly batch attempted to replace a newer version."""


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def unpack(row):
    if not row:
        return None
    item = dict(row)
    for key in ("tags", "evidence_ids"):
        item[key] = json.loads(item[key])
    item["is_core"] = bool(item["is_core"])
    return item


def automatic_core(item):
    return decision(item)[0]


def fade_percent(item, forget_days, now=None):
    """Return ordinary-memory decay progress; protected core memories never fade."""
    if item.get("is_core") or item.get("core_policy") == "pinned":
        return 0
    now = time.time() if now is None else now
    if expired(item, now):
        retired = item.get("core_retired_at") or 0
        return 99 if retired and now - retired < 30 * DAY else 100
    last = max(
        float(item.get("updated_at") or 0),
        float(item.get("observed_at") or 0),
        float(item.get("last_accessed_at") or 0),
        float(item.get("core_retired_at") or 0),
    )
    days = max(30, int(forget_days)) * (0.5 + max(0.0, min(1.0, float(item.get("importance") or 0))))
    return min(100, max(0, round((now - last) / (days * 86400) * 100)))


class Ledger:
    @contextmanager
    def transaction(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def memory(self, mid):
        with self._lock:
            return unpack(
                self.db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
            )

    def memory_history(self, mid):
        with self._lock:
            return [
                dict(row, snapshot=json.loads(row["snapshot"]))
                for row in self.db.execute(
                    "SELECT * FROM memory_history WHERE memory_id=? ORDER BY version_no DESC",
                    (mid,),
                )
            ]

    def _suppressed(self, item):
        inactive = {
            r[0]
            for r in self.db.execute(
                "SELECT episode_id FROM memory_sources WHERE memory_id=? AND is_current=0",
                (item["id"],),
            )
        }
        return [eid for eid in item["evidence_ids"] if eid in inactive]

    def _archive_memory(self, old, reason, now):
        old = {**old, "_suppressed": self._suppressed(old)}
        self.db.execute(
            """INSERT INTO memory_history(id,memory_id,version_no,snapshot,change_reason,created_at)
            SELECT ?,?,COALESCE(MAX(version_no),0)+1,?,?,? FROM memory_history WHERE memory_id=?""",
            (uuid.uuid4().hex, old["id"], encode(old), reason, now, old["id"]),
        )

    def _turn_count(self, item):
        ignored = set(item.get("_suppressed", ()))
        ids = [eid for eid in item.get("evidence_ids", ()) if eid not in ignored]
        return self.db.execute(
            """SELECT count(DISTINCT CASE WHEN turn_key='' THEN 'id:'||id
            ELSE 'turn:'||turn_key END) FROM episodes
            WHERE id IN (SELECT value FROM json_each(?)) AND role IN ('user','assistant')""",
            (encode(ids),),
        ).fetchone()[0]

    def _assign_core(self, item, previous, now, cause=""):
        item.setdefault("core_vote", 0)
        item.setdefault("core_note", "")
        item.setdefault("core_retired_at", 0)
        item["core_turns"] = self._turn_count(item)
        selected, reason = decision(item, now)
        prior = bool(previous and previous["is_core"])
        item["is_core"] = selected
        if selected:
            item["core_retired_at"] = 0
        elif prior:
            item["core_retired_at"] = now
        if (
            selected != prior
            or cause
            or (previous and previous["core_policy"] != item.get("core_policy", "auto"))
        ):
            self.db.execute(
                "INSERT INTO core_changes(record_id,selected,reason,created_at) VALUES(?,?,?,?)",
                (item["id"], selected, cause or reason, now),
            )

    def core_history(self, record_id):
        """List decisions separately from revisions of a fact or opinion."""
        with self._lock:
            return [
                dict(r, evidence_ids=json.loads(r["evidence_ids"]))
                for r in self.db.execute(
                    "SELECT selected,reason,created_at,evidence_ids FROM core_changes WHERE record_id=? ORDER BY seq DESC",
                    (record_id,),
                )
            ]

    def _write_memory(self, item):
        # Snapshots from earlier versions have only the searchable claim.
        item.setdefault("narrative", "")
        item.setdefault("import_mode", "")
        item.setdefault("import_until", 0.0)
        mid = item["id"]
        previous = self.db.execute(
            "SELECT is_core,core_policy FROM memories WHERE id=?", (mid,)
        ).fetchone()
        self._assign_core(item, previous, item["updated_at"])
        values = [
            encode(item[k]) if k in ("tags", "evidence_ids") else item[k]
            for k in FIELDS
        ]
        update = ",".join(
            f"{k}=excluded.{k}" for k in FIELDS if k not in (*SCOPE, "id", "created_at")
        )
        self.db.execute(
            f"""INSERT INTO memories({",".join(FIELDS)})
            VALUES({",".join("?" for _ in FIELDS)})
            ON CONFLICT(id) DO UPDATE SET {update}""",
            values,
        )
        self.db.execute("DELETE FROM memory_terms WHERE memory_id=?", (mid,))
        self.db.execute("DELETE FROM memory_vectors WHERE memory_id=?", (mid,))
        self.db.execute(
            "UPDATE memory_sources SET is_current=0 WHERE memory_id=?", (mid,)
        )
        self.db.executemany(
            """INSERT INTO memory_sources(memory_id,episode_id,is_current)
            VALUES(?,?,1) ON CONFLICT(memory_id,episode_id) DO UPDATE SET is_current=1""",
            [(mid, eid) for eid in item["evidence_ids"]],
        )
        self.db.executemany(
            "UPDATE memory_sources SET is_current=0 WHERE memory_id=? AND episode_id=?",
            [(mid, i) for i in item.get("_suppressed", [])],
        )
        if item["status"] == "active":
            terms = set(
                _terms(
                    " ".join(
                        [
                            item["subject"],
                            item["claim"],
                            item["event_date"],
                            *item["tags"],
                        ]
                    )
                )
            )
            self.db.executemany(
                "INSERT INTO memory_terms(memory_id,term) VALUES(?,?)",
                [(mid, t) for t in terms],
            )

    def _apply_memory(self, persona, item, now):
        ids = item["evidence_ids"]
        rows = self.evidence(ids)
        if (
            not rows
            or len(rows) != len(set(ids))
            or any(
                e["persona_id"] != persona or boundary(e) != boundary(rows[0])
                for e in rows
            )
        ):
            raise ConcurrentEdit("记忆证据缺失或归属已变，等待重新整理")
        scope = boundary(rows[0])
        old = self.memory(item["id"]) if item.get("id") else None
        if item.get("id") and (
            not old
            or boundary(old) != scope
            or old["status"] != "active"
            or old["updated_at"] != item["expected_at"]
            or old["kind"] != item["kind"]
        ):
            raise ConcurrentEdit("整理期间记忆已变化，请重试")
        action = item["action"]
        if not old:
            old = unpack(
                self.db.execute(
                    f"""SELECT * FROM memories WHERE {SCOPE_SQL}
                AND kind=? AND status='active' AND import_mode='' AND claim=? AND event_date=? AND state=? LIMIT 1""",
                    (
                        *scope,
                        item["kind"],
                        item["claim"],
                        item["event_date"],
                        item["state"],
                    ),
                ).fetchone()
            )
            if old:
                action = "support"
            if not old and item["slot"]:
                same_slot = self.db.execute(
                    f"""SELECT id FROM memories WHERE {SCOPE_SQL}
                    AND kind=? AND slot=? AND status='active'""",
                    (*scope, item["kind"], item["slot"]),
                ).fetchone()
                if same_slot:
                    raise ConcurrentEdit("同一属性已有不同内容，需要核对旧记录再修订")
        if old and action == "support":
            merged = list(dict.fromkeys(old["evidence_ids"] + ids))
            if len(merged) == len(old["evidence_ids"]):
                return old["id"]
            record = {
                **old,
                "evidence_ids": merged,
                "_suppressed": self._suppressed(old),
                "tags": list(dict.fromkeys(old["tags"] + item["tags"]))[:12],
                "importance": item["importance"],
                "confidence": item["confidence"],
                "core_vote": 0,
                "core_note": "",
            }
        else:
            if old:
                self._archive_memory(old, item["reason"], now)
            record = {
                **dict(zip(SCOPE, scope, strict=True)),
                **item,
                "id": old["id"] if old else uuid.uuid4().hex,
                "created_at": old["created_at"] if old else now,
                "origin": item.get("origin", "model"),
                "core_policy": old["core_policy"]
                if old
                else item.get("core_policy", "auto"),
                "status": "retracted" if action == "retract" else "active",
            }
        record.update(updated_at=now, observed_at=max(e["created_at"] for e in rows))
        self._write_memory(record)
        return record["id"]

    def change_memory(self, mid, expected_at, changes, restore_id=""):
        with self.transaction():
            item = self.memory(mid)
            if not item or item["updated_at"] != expected_at:
                raise ConcurrentEdit("记忆已变化，请刷新后重试")
            if restore_id:
                row = self.db.execute(
                    "SELECT * FROM memory_history WHERE memory_id=? AND id=?",
                    (mid, restore_id),
                ).fetchone()
                if not row:
                    raise ConcurrentEdit("找不到该版本")
                edited = json.loads(row["snapshot"])
                edited["reason"] = (
                    f"恢复版本 {row['version_no']} · " + edited["reason"][:460]
                )
            else:
                editable = {
                    "subject",
                    "claim",
                    "narrative",
                    "tags",
                    "importance",
                    "confidence",
                    "state",
                    "event_date",
                    "expires_at",
                    "reason",
                    "core_policy",
                    "status",
                }
                edited = {**item, **{k: v for k, v in changes.items() if k in editable}}
                if edited["claim"] != item["claim"] and edited.get("narrative") == item.get("narrative"):
                    edited["narrative"] = ""
            if (
                edited["slot"]
                and edited["status"] == "active"
                and self.db.execute(
                    f"SELECT 1 FROM memories WHERE {SCOPE_SQL} AND kind=? AND slot=? AND status='active' AND id<>?",
                    (*boundary(edited), edited["kind"], edited["slot"], mid),
                ).fetchone()
            ):
                raise ConcurrentEdit("同一属性还有生效中的新记忆，请先归档该条")
            now = time.time()
            self._archive_memory(item, edited["reason"], now)
            edited.update(updated_at=now, origin="manual")
            if not restore_id and any(
                edited[key] != item[key] for key in ("claim","subject","importance","confidence")
            ):
                edited.update(core_vote=0, core_note="")
            if not restore_id:
                edited["_suppressed"] = (
                    edited["evidence_ids"]
                    if edited["claim"] != item["claim"]
                    else self._suppressed(item)
                )
            self._write_memory(edited)
            return edited

    def prior_memories(self, scopes):
        found = []
        with self._lock:
            for scope in scopes:
                found.extend(
                    unpack(row)
                    for row in self.db.execute(
                        f"""SELECT * FROM memories WHERE {SCOPE_SQL}
                        AND status='active' AND kind<>'summary' AND import_mode=''
                        ORDER BY is_core DESC,observed_at DESC LIMIT 400""",
                        scope,
                    )
                )
        return found

    def review_imports(self, scopes):
        """Only expose currently visible auto imports for provenance-aware review."""
        found = []
        with self._lock:
            for owner in {scope[:6] for scope in scopes if scope[4]}:
                rows = self.db.execute(
                    """SELECT * FROM memories WHERE persona_id=? AND platform=? AND bot_id=?
                    AND audience_key=? AND user_id=? AND session_id=? AND import_mode<>''
                    AND core_policy='auto' AND status='active' AND kind<>'summary'
                    AND is_core=1 ORDER BY observed_at DESC LIMIT 48""",
                    owner,
                )
                found.extend(item for row in rows if not expired(item := unpack(row)))
        return found

    def scoped_candidates(
        self,
        scope,
        shared,
        terms,
        *,
        history=False,
        start="",
        end="",
        intents=(),
        share_same_user=False,
        channel="",
    ):
        filters, args = self._visibility_sql(scope, shared, share_same_user, "m")
        # Limit each source independently, after the existing audience checks.
        if channel:
            filters += " AND m.audience_key LIKE ?"
            args.append({"private": "dm:%", "group": "group:%"}[channel])
        filters += " AND m.status='active'"
        if not history:
            filters += " AND (m.expires_at='' OR m.expires_at>=?)"
            args.append(time.strftime("%Y-%m-%d"))
        candidates = {}

        def collect(sql, extra=()):
            for row in self.db.execute(sql, (*args, *extra)):
                candidates[row["id"]] = unpack(row)

        with self._lock:
            collect(f"""SELECT m.* FROM memories m WHERE {filters} AND m.is_core=1
              ORDER BY (m.core_policy='pinned') DESC,m.importance DESC,m.observed_at DESC LIMIT 96""")
            if terms:
                marks = ",".join("?" for _ in terms)
                collect(
                    f"""SELECT m.* FROM memory_terms t JOIN memories m ON t.memory_id=m.id
                  WHERE {filters} AND t.term IN ({marks}) GROUP BY m.id
                  ORDER BY COUNT(*) DESC,m.observed_at DESC LIMIT 180""",
                    terms,
                )
            if intents:
                marks = ",".join("?" for _ in intents)
                collect(
                    f"""SELECT m.* FROM memories m WHERE {filters} AND m.kind IN ({marks})
                  ORDER BY (m.state='open') DESC,m.observed_at DESC LIMIT 70""",
                    intents,
                )
            if start:
                collect(
                    f"""SELECT m.* FROM memories m WHERE {filters}
                  AND (m.event_date BETWEEN ? AND ? OR date(m.observed_at,'unixepoch','localtime') BETWEEN ? AND ?)
                  ORDER BY m.observed_at DESC LIMIT 90""",
                    (start, end, start, end),
                )
            if history:
                for row in self.db.execute(
                    f"""SELECT h.id,h.snapshot FROM memory_history h JOIN memories m ON m.id=h.memory_id
                    WHERE {filters} ORDER BY h.created_at DESC LIMIT 200""",
                    args,
                ):
                    previous = json.loads(row["snapshot"])
                    # The editor may restore a misattribution, but a history
                    # query must not make it evidence about another person.
                    if previous["status"] == "active" and not previous.get(
                        "_wrong_speaker"
                    ):
                        candidates[row["id"]] = {
                            **previous,
                            "history": True,
                            "version_id": row["id"],
                            "is_core": False,
                        }
        return list(candidates.values())

    def attribute_peers(self, scope, shared, same_user, keys, channel):
        """Include corrections even if they missed all keyword and core cutoffs."""
        where, args = self._visibility_sql(scope, shared, same_user)
        args.append(encode(list({k[3] for k in keys})))
        with self._lock:
            rows = self.db.execute(
                f"""SELECT m.* FROM memories m WHERE {where}
                AND m.user_id IN (SELECT value FROM json_each(?))
                AND m.status='active' AND m.slot<>'' AND m.state='open'
                AND (m.expires_at='' OR m.expires_at>=?)""",
                (*args, time.strftime("%Y-%m-%d")),
            )
            return [
                item
                for row in rows
                if attribute_key(item := unpack(row)) in keys
                and (
                    not channel
                    or item["audience_key"].startswith(
                        "dm:" if channel == "private" else "group:"
                    )
                )
            ]

    def recent_memories(self, scope, channels, now):
        """Fetch recent observations independently of topic scores and edit times."""
        visible, args = self._ordinary_sql(scope, False, True, "m")
        rows = []
        with self._lock:
            for channel in channels:
                prefix = {"private": "dm:%", "group": "group:%"}[channel]
                # Never use another group member as this speaker's continuity.
                # Keep a small fallback if the newest row fails evidence checks.
                rows.extend(
                    unpack(row)
                    for row in self.db.execute(
                        f"""SELECT m.* FROM memories m WHERE {visible}
                        AND m.user_id=? AND m.audience_key LIKE ?
                        AND m.status='active' AND m.state='open' AND m.import_mode=''
                        AND m.kind!='summary' AND m.is_core=0
                        AND (m.expires_at='' OR m.expires_at>=?)
                        AND m.observed_at BETWEEN ? AND ?
                        ORDER BY m.observed_at DESC,m.rowid DESC LIMIT 4""",
                        (
                            *args,
                            scope[4],
                            prefix,
                            time.strftime("%Y-%m-%d"),
                            now - 86400,
                            now,
                        ),
                    )
                )
        return rows

    def excluded_evidence(self, ids):
        if not ids:
            return set()
        excluded = set()
        with self._lock:
            for i in range(0, len(ids), 400):
                batch = list(ids)[i : i + 400]
                marks = ",".join("?" for _ in batch)
                excluded.update(
                    r[0]
                    for r in self.db.execute(
                        f"""SELECT s.episode_id
                    FROM memory_sources s JOIN memories m ON m.id=s.memory_id
                    WHERE s.episode_id IN ({marks}) AND (s.is_current=0 OR m.status!='active'
                        OR (m.expires_at!='' AND m.expires_at<?))""",
                        (*batch, time.strftime("%Y-%m-%d")),
                    )
                )
        return excluded

    def paired_reply(self, eid, *, archival=False):
        with self._lock:
            row = self.db.execute(
                """SELECT b.id,b.role,b.content,b.created_at,b.speaker_id,b.speaker_name,
                b.scope,b.platform,b.bot_id,b.user_id,b.audience_key,b.session_id,b.cid
                FROM episodes a
                JOIN episodes b ON b.turn_key=a.turn_key AND b.turn_key<>'' AND b.role<>a.role
                AND b.persona_id=a.persona_id AND b.platform=a.platform AND b.bot_id=a.bot_id
                AND b.user_id=a.user_id AND b.audience_key=a.audience_key
                AND b.session_id=a.session_id AND b.cid=a.cid
                WHERE a.id=? ORDER BY b.id DESC LIMIT 1""",
                (eid,),
            ).fetchone()
            if not row or (not archival and self.excluded_evidence([row["id"]])):
                return None
            return dict(row)

    def recent_context(self, scope, exclude_id):
        with self._lock:
            rows = self.db.execute(
                f"""SELECT substr(content,1,100) FROM dialogue WHERE {SCOPE_SQL}
                AND id<>? ORDER BY id DESC LIMIT 3""",
                (*scope, exclude_id or 0),
            )
            return " ".join(reversed([r[0] for r in rows]))

    @staticmethod
    def _visibility_sql(scope, shared=False, share_same_user=False, alias="m"):
        """Return the SQL scope and parameters for a memory recall request."""
        ordinary, values = Ledger._ordinary_sql(scope, shared, share_same_user, alias)
        # Earlier stores often lack cid. Scope a migration to its original
        # window, never to the broader cross-chat sharing policy.
        migrated = " AND ".join(f"{alias}.{k}=?" for k in SCOPE[:4])
        migrated += f" AND ({alias}.user_id=? OR ({alias}.user_id='' AND {alias}.audience_key LIKE 'group:%'))"
        migrated += f" AND {alias}.session_id=? AND ({alias}.cid='' OR {alias}.cid=?)"
        migrated += f" AND ({alias}.import_until=0 OR {alias}.import_until>?)"
        return (
            f"(({alias}.import_mode='' AND {ordinary}) OR ({alias}.import_mode<>'' AND {migrated}))",
            [*values, *scope, time.time()],
        )

    @staticmethod
    def _ordinary_sql(scope, shared, share_same_user, alias):
        if share_same_user:
            common = [f"{alias}.persona_id=?", f"{alias}.platform=?", f"{alias}.bot_id=?"]
            args = list(scope[:3])
            if str(scope[3]).startswith("group:"):
                common.append(
                    f"(({alias}.audience_key=? AND {alias}.audience_key LIKE 'group:%') OR "
                    f"({alias}.audience_key LIKE 'dm:%' AND {alias}.user_id=?))"
                )
                args.extend((scope[3], scope[4]))
            else:
                common.append(f"{alias}.user_id=?")
                args.append(scope[4])
            return " AND ".join(common), args
        filters = " AND ".join(f"{alias}.{key}=?" for key in SCOPE[:5])
        args = list(scope[:5])
        if not shared:
            filters += f" AND {alias}.session_id=? AND {alias}.cid=?"
            args.extend(scope[5:])
        return filters, args

    def source_allowed(self, source, scope, shared=False, share_same_user=False):
        if not source:
            return False
        if share_same_user:
            return same_user_allowed(source, scope)
        end = 5 if shared else len(SCOPE)
        return boundary(source)[:end] == scope[:end]

    def related(self, scope, tags, skip, shared=False, share_same_user=False):
        if not tags:
            return []
        with self._lock:
            terms = list(dict.fromkeys(t.lower() for tag in tags for t in _terms(tag)))[
                :48
            ]
            if not terms:
                return []
            marks = ",".join("?" for _ in terms)
            visibility, args = self._visibility_sql(scope, shared, share_same_user, "m")
            rows = self.db.execute(
                f"""SELECT m.* FROM memory_terms mt JOIN memories m
                ON mt.memory_id=m.id WHERE {visibility} AND status='active' AND mt.term IN ({marks})
                GROUP BY m.id ORDER BY COUNT(*) DESC,m.observed_at DESC LIMIT 40""",
                (*args, *terms),
            )
            return [
                item
                for row in rows
                if (item := unpack(row))["id"] not in skip
                and not expired(item)
                and (set(tags) & set(item["tags"]) or item["subject"] in tags)
            ]

    def vector_pending(self, provider, persona="", limit=48):
        with self._lock:
            return [
                unpack(r)
                for r in self.db.execute(
                    """SELECT m.* FROM memories m
                LEFT JOIN memory_vectors v ON m.id=v.memory_id AND m.updated_at=v.revision AND v.provider=?
                WHERE m.status='active' AND v.memory_id IS NULL AND (?='' OR m.persona_id=?)
                AND (m.expires_at='' OR m.expires_at>=?) ORDER BY m.observed_at DESC LIMIT ?""",
                    (provider, persona, persona, time.strftime("%Y-%m-%d"), limit),
                )
            ]

    def save_vectors(self, provider, items):
        with self.transaction():
            for row, blob in items:
                self.db.execute(
                    """INSERT INTO memory_vectors(memory_id,provider,revision,vector)
                    SELECT id,?,updated_at,? FROM memories WHERE id=? AND updated_at=? AND status='active'
                    ON CONFLICT(memory_id) DO UPDATE SET provider=excluded.provider,revision=excluded.revision,vector=excluded.vector""",
                    (provider, blob, row["id"], row["updated_at"]),
                )

    def vector_rows(self, provider, scope, shared, share_same_user=False):
        with self._lock:
            visibility, args = self._visibility_sql(scope, shared, share_same_user, "m")
            return [
                (r[0], r[1], r[2])
                for r in self.db.execute(
                    f"""SELECT m.id, v.vector,m.updated_at
                FROM memory_vectors v JOIN memories m ON m.id=v.memory_id AND m.updated_at=v.revision
                WHERE v.provider=? AND m.status='active' AND {visibility}
                  AND (m.expires_at='' OR m.expires_at>=?) ORDER BY m.observed_at DESC LIMIT 6000""",
                    (
                        provider,
                        *args,
                        time.strftime("%Y-%m-%d"),
                    ),
                )
            ]

    def people(self, persona=""):
        with self._lock:
            return [
                dict(r)
                for r in self.db.execute(
                    """WITH people AS (
                SELECT MIN(id) AS first_id, COALESCE(MAX(CASE WHEN role<>'import' THEN id END),MAX(id)) AS last_id,
                    SUM(role<>'import') AS episodes,COALESCE(MAX(CASE WHEN role='user' THEN id END),MAX(CASE WHEN role='import' THEN id END)) AS name_id
                FROM episodes WHERE (?='' OR persona_id=?)
                GROUP BY persona_id,platform,bot_id,user_id,audience_key,session_id,cid)
                SELECT p.first_id AS ref,e.persona_id,e.platform,e.scope,e.created_at AS last_seen,
                substr(e.user_id,-4) AS tail,COALESCE(n.speaker_name,'对方') AS name,p.episodes
                FROM people p JOIN episodes e ON e.id=p.last_id LEFT JOIN episodes n ON n.id=p.name_id
                ORDER BY p.last_id DESC""",
                    (persona, persona),
                )
            ]

    def listing(
        self,
        persona="",
        ref=0,
        kind="",
        status="active",
        q="",
        offset=0,
        filters="",
        start="",
        end="",
        order="recent",
        session_page=None,
        include_opinions=False,
        all_records=False,
        person_ref=0,
    ):
        where = []
        args = []
        ref_scope = None
        person_identity = None
        if person_ref:
            person_rows = self.evidence([int(person_ref)], identity_only=True)
            if not person_rows:
                return ([], 0, 0, 0, 0) if session_page is not None else ([], 0)
            person_identity = person_rows[0]
        if ref:
            rows = self.evidence([ref], identity_only=True)
            if not rows:
                return ([], 0, 0, 0, 0) if session_page is not None else ([], 0)
            ref_scope = boundary(rows[0])
            where.append(SCOPE_SQL)
            args.extend(ref_scope)
        if person_identity:
            where.append(
                """EXISTS (
                    SELECT 1 FROM memory_sources ps
                    JOIN episodes pe ON pe.id=ps.episode_id
                    WHERE ps.memory_id=memories.id AND ps.is_current=1
                      AND pe.role IN ('user','import') AND pe.persona_id=? AND pe.platform=?
                      AND pe.bot_id=? AND pe.user_id=?
                )"""
            )
            args.extend(
                person_identity[k]
                for k in ("persona_id", "platform", "bot_id", "user_id")
            )
        for field, value in (
            ("persona_id", persona),
            ("kind", kind),
            ("status", status),
        ):
            if value:
                where.append(field + "=?")
                args.append(value)
        if q:
            where.append(
                "(instr(lower(subject),lower(?)) OR instr(lower(claim),lower(?)) OR instr(lower(narrative),lower(?)) OR instr(lower(tags),lower(?)))"
            )
            args.extend([q] * 4)
        if filters == "core":
            where.append("is_core=1 AND (expires_at='' OR expires_at>=?) AND (import_until=0 OR import_until>?)")
            args.extend((time.strftime("%Y-%m-%d"), time.time()))
        elif filters == "open":
            where.append("kind IN ('commitment','project') AND state='open'")
        elif filters == "expired":
            where.append("expires_at<>'' AND expires_at<?")
            args.append(time.strftime("%Y-%m-%d"))
        elif filters == "inactive":
            where.append("status<>'active'")
        elif filters == "review":
            where.append("confidence<0.7")
        for op, value in ((">=", start), ("<=", end)):
            if value:
                where.append(
                    f"coalesce(nullif(event_date,''),date(observed_at,'unixepoch','localtime')){op}?"
                )
                args.append(value)
        criteria = " WHERE " + " AND ".join(where) if where else ""
        sorting = {
            "recent": "observed_at DESC,updated_at DESC",
            "oldest": "observed_at ASC",
            "importance": "importance DESC",
            "timeline": "coalesce(nullif(event_date,''),date(observed_at,'unixepoch','localtime')) DESC,observed_at DESC",
            "due": "(event_date=''),event_date ASC",
        }.get(order, "updated_at DESC")
        with self._lock:
            total = self.db.execute(
                "SELECT count(*) FROM memories" + criteria, args
            ).fetchone()[0]
            session_total = 0
            session_ref = 0
            if session_page is not None:
                scope_columns = ",".join(SCOPE)
                memory_groups = self.db.execute(
                    "SELECT "
                    + scope_columns
                    + ",MAX(observed_at) AS last_seen FROM memories"
                    + criteria
                    + " GROUP BY "
                    + scope_columns
                    + " ORDER BY last_seen DESC, "
                    + scope_columns,
                    args,
                ).fetchall()
                groups_by_scope = {
                    tuple(row[key] for key in SCOPE): float(row["last_seen"])
                    for row in memory_groups
                }
                if include_opinions:
                    opinion_where = ["o.persona_id=e.persona_id"]
                    opinion_args = []
                    if persona:
                        opinion_where.append("o.persona_id=?")
                        opinion_args.append(persona)
                    if ref_scope:
                        opinion_where.append(
                            " AND ".join(f"e.{key}=?" for key in SCOPE)
                        )
                        opinion_args.extend(ref_scope)
                    if person_identity:
                        opinion_where.append(
                            """EXISTS (
                                SELECT 1 FROM json_each(o.evidence_ids) pj
                                JOIN episodes pe ON pe.id=pj.value
                                WHERE pe.role='user' AND pe.persona_id=? AND pe.platform=?
                                  AND pe.bot_id=? AND pe.user_id=?
                            )"""
                        )
                        opinion_args.extend(
                            person_identity[k]
                            for k in ("persona_id", "platform", "bot_id", "user_id")
                        )
                    if kind:
                        opinion_where.append("o.kind=?")
                        opinion_args.append(kind)
                    if filters == "core":
                        opinion_where.append("o.is_core=1")
                    if filters == "inactive":
                        opinion_where.append("o.status<>'active'")
                    elif status:
                        opinion_where.append("o.status=?")
                        opinion_args.append(status)
                    if q:
                        opinion_where.append(
                            "(instr(lower(o.subject),lower(?)) OR instr(lower(o.claim),lower(?)) OR instr(lower(o.narrative),lower(?)))"
                        )
                        opinion_args.extend((q, q, q))
                    opinion_sql = " AND ".join(opinion_where)
                    opinion_groups = self.db.execute(
                        f"""SELECT {','.join(f'e.{key}' for key in SCOPE)},
                            MAX(o.updated_at) AS last_seen
                            FROM opinions o JOIN episodes e
                              ON e.id=json_extract(o.evidence_ids,'$[0]')
                            WHERE {opinion_sql}
                            GROUP BY {','.join(f'e.{key}' for key in SCOPE)}""",
                        opinion_args,
                    ).fetchall()
                    for row in opinion_groups:
                        scope = tuple(row[key] for key in SCOPE)
                        groups_by_scope[scope] = max(
                            groups_by_scope.get(scope, 0), float(row["last_seen"])
                        )
                groups = sorted(
                    groups_by_scope.items(),
                    key=lambda entry: (-entry[1], entry[0]),
                )
                session_total = len(groups)
                if ref:
                    session_page = 0
                else:
                    session_page = min(max(0, session_page), max(0, session_total - 1))
                if not groups:
                    return [], total, 0, 0, 0
                scope = groups[session_page][0]
                where_scope = " AND ".join(f"{key}=?" for key in SCOPE)
                where.append(where_scope)
                args.extend(scope)
                criteria = " WHERE " + " AND ".join(where)
                total = self.db.execute(
                    "SELECT count(*) FROM memories" + criteria, args
                ).fetchone()[0]
                session_ref = int(
                    self.db.execute(
                        f"SELECT MIN(id) FROM episodes WHERE {where_scope}", scope
                    ).fetchone()[0]
                    or 0
                )

            limit_sql = (
                ""
                if session_page is not None or include_opinions or all_records
                else " LIMIT 30 OFFSET ?"
            )
            item_args = (
                args
                if session_page is not None or include_opinions or all_records
                else (*args, offset)
            )
            items = [
                unpack(r)
                for r in self.db.execute(
                    "SELECT * FROM memories"
                    + criteria
                    + " ORDER BY "
                    + sorting
                    + ",id"
                    + limit_sql,
                    item_args,
                )
            ]
            if session_page is not None:
                return items, total, session_total, session_ref, session_page
            if include_opinions:
                opinion_where = ["o.persona_id=e.persona_id"]
                opinion_args = []
                if persona:
                    opinion_where.append("o.persona_id=?")
                    opinion_args.append(persona)
                if ref_scope:
                    opinion_where.extend(f"e.{key}=?" for key in SCOPE)
                    opinion_args.extend(ref_scope)
                if person_identity:
                    opinion_where.append(
                        """EXISTS (
                            SELECT 1 FROM json_each(o.evidence_ids) pj
                            JOIN episodes pe ON pe.id=pj.value
                            WHERE pe.role='user' AND pe.persona_id=? AND pe.platform=?
                              AND pe.bot_id=? AND pe.user_id=?
                        )"""
                    )
                    opinion_args.extend(
                        person_identity[k]
                        for k in ("persona_id", "platform", "bot_id", "user_id")
                    )
                if kind:
                    opinion_where.append("o.kind=?")
                    opinion_args.append(kind)
                if filters == "core":
                    opinion_where.append("o.is_core=1")
                if filters == "inactive":
                    opinion_where.append("o.status<>'active'")
                elif status:
                    opinion_where.append("o.status=?")
                    opinion_args.append(status)
                if q:
                    opinion_where.append(
                        "(instr(lower(o.subject),lower(?)) OR instr(lower(o.claim),lower(?)) OR instr(lower(o.narrative),lower(?)))"
                    )
                    opinion_args.extend((q, q, q))
                for op, value in ((">=", start), ("<=", end)):
                    if value:
                        opinion_where.append(
                            f"date(e.created_at,'unixepoch','localtime'){op}?"
                        )
                        opinion_args.append(value)
                opinions = [
                    self._opinion_row(row)
                    for row in self.db.execute(
                        f"""SELECT o.*,o.updated_at AS observed_at FROM opinions o
                            JOIN episodes e ON e.id=json_extract(o.evidence_ids,'$[0]')
                            WHERE {' AND '.join(opinion_where)}
                            ORDER BY o.updated_at DESC""",
                        opinion_args,
                    )
                ]
                for opinion in opinions:
                    opinion.update(
                        tags=[],
                        importance=opinion["confidence"],
                        state="open",
                        event_date="",
                        expires_at="",
                        core_policy=opinion.get("core_policy", "auto"),
                        origin=opinion.get("origin", "model"),
                    )
                combined = items + opinions
                order_key = {
                    "recent": lambda row: (
                        -row.get("observed_at", row.get("updated_at", 0)),
                        -row.get("updated_at", 0),
                    ),
                    "oldest": lambda row: row.get("observed_at", row.get("updated_at", 0)),
                    "importance": lambda row: -row.get("importance", 0),
                    "timeline": lambda row: (
                        -(row.get("observed_at", row.get("updated_at", 0)))
                    ),
                    "due": lambda row: (0, ""),
                }.get(order, lambda row: -row.get("updated_at", 0))
                combined.sort(key=order_key)
                total = len(combined)
                start = max(0, int(offset))
                items = (
                    combined[start:]
                    if all_records
                    else combined[start : start + 30]
                )
            return items, total

    def manual_memory(self, source_id, fields):
        with self.transaction():
            rows = self.evidence([source_id])
            if not rows or rows[0]["role"] not in ("user", "assistant"):
                raise ConcurrentEdit("找不到所选原话")
            return self._apply_memory(
                rows[0]["persona_id"],
                {
                    **fields,
                    "action": "create",
                    "id": None,
                    "slot": "",
                    "origin": "manual",
                    "evidence_ids": [source_id],
                },
                time.time(),
            )

    def suppressed_sources(self, item):
        """Return retained sources that predate a change in the recorded claim."""
        with self._lock:
            if "evidence_mode" not in item:
                return self._suppressed(item)
            current = set(item["evidence_ids"])
            versions = self.db.execute(
                "SELECT snapshot FROM versions WHERE opinion_id=? ORDER BY version_no DESC",
                (item["id"],),
            )
            suppressed = []
            for row in versions:
                prior = json.loads(row["snapshot"])
                previous = set(prior["evidence_ids"])
                if not previous.issubset(current):
                    continue
                same = all(
                    prior.get(k) == item.get(k) for k in ("claim", "evidence_mode")
                )
                if same and previous == current:
                    # Restoring a snapshot also restores its original evidence.
                    suppressed = []
                elif not same and not suppressed:
                    suppressed = sorted(previous)
            return suppressed

    def connections(self, item, impressions=True):
        ids = set(item["evidence_ids"])
        evidence = self.evidence(list(ids))
        if not evidence:
            return {"memories": [], "opinions": []}
        scope = boundary(evidence[0])
        linked = self.related(scope, item.get("tags", []), [item["id"]])
        with self._lock:
            for n in range(0, len(ids), 400):
                part = list(ids)[n : n + 400]
                marks = ",".join("?" for _ in part)
                rows = self.db.execute(
                    f"""SELECT DISTINCT m.* FROM memories m JOIN memory_sources s ON s.memory_id=m.id
                  WHERE s.episode_id IN ({marks}) AND s.is_current=1 AND m.status='active' ORDER BY m.observed_at DESC LIMIT 20""",
                    part,
                )
                linked.extend(unpack(r) for r in rows)
        memories = {
            r["id"]: r
            for r in linked
            if r["id"] != item["id"] and boundary(r) == scope and not expired(r)
        }
        views = []
        if impressions:
            for v in self.opinions(scope[0]):
                if v["id"] == item["id"] or not ids.intersection(v["evidence_ids"]):
                    continue
                origins = self.evidence(v["evidence_ids"], identity_only=True)
                if len(origins) == len(set(v["evidence_ids"])) and all(
                    boundary(e) == scope for e in origins
                ):
                    views.append(v)
                    if len(views) >= 16:
                        break
        return {"memories": list(memories.values())[:16], "opinions": views[:16]}

    def counts(self):
        with self._lock:
            result = dict(
                self.db.execute(
                    """SELECT count(*) AS memories,
                  coalesce(sum(is_core),0) AS memory_core,
                  coalesce(sum(kind IN ('commitment','project') AND state='open'),0) AS tasks,
                  coalesce(sum(kind='summary'),0) AS summaries
                  FROM memories WHERE status='active' AND (expires_at='' OR expires_at>=?)
                  AND (import_until=0 OR import_until>strftime('%s','now')+0)""",
                    (time.strftime("%Y-%m-%d"),),
                ).fetchone()
            )
            result["indexed"] = self.db.execute(
                "SELECT count(*) FROM memory_vectors"
            ).fetchone()[0]
            return result
