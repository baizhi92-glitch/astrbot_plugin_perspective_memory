"""Read-only Memory Companion adapter. No dependency on the other plugin."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import unicodedata
import uuid
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from .ledger import KINDS, SCOPE, automatic_core, encode
from .reflection import boundary

PLUGIN = "astrbot_plugin_memory_companion"
LIMIT = 32 * 1024 * 1024
KINDS_MAP = {
    "user_preference": "preference", "user_habit": "routine",
    "relationship_claim": "relationship", "relationship": "relationship",
    "promise": "commitment", "todo_memory": "commitment", "open_loop": "commitment",
    "conversation_summary": "summary", "daily_digest": "summary",
    "memory_decay_summary": "summary", "creative_work": "project",
    "observation": "event", "self_action": "event", "companion_note": "event",
    "proactive_message": "event", "persona_life": "event",
    "schedule_fragment": "event", "emotion_state": "event",
}
REASONS = {
    "inactive": "已撤销、归档、替代或未通过审核",
    "expired": "已过期或尚未生效",
    "private": "来源限制、非公开范围或禁止召回",
    "unbound": "缺少可靠归属，请指定原会话",
    "other": "属于其他人格、账号或会话",
    "duplicate": "已导入或同会话已有相同内容",
    "bad": "记录不完整或格式不支持",
    "raw": "原始消息流水，不当作长期记忆",
    "stale": "自动核心块缺少有效依据或来源已变",
    "ignored": "原库判定为忽略、不保存或临时内容",
    "mixed": "原会话、来源窗口或账号归属不一致",
    "core_scope": "核心块无法绑定到所选账号的原私聊",
    "atom": "缺少有效的同会话父记忆",
}
UMO = re.compile(r"([^:\s]+):(FriendMessage|PrivateMessage|GroupMessage|friend|private|group):(.+)", re.I)


class ImportProblem(ValueError):
    """Safe to show on the plugin page."""


class Skip(Exception):
    pass


def _str(value, limit=256):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    text = str(value).strip()
    if "\x00" in text or len(text) > limit:
        raise Skip("bad")
    return text


def _json(value, expected):
    if isinstance(value, str):
        value = json.loads(value or ("{}" if expected is dict else "[]"))
    if not isinstance(value, expected):
        raise Skip("bad")
    return value


def _timestamp(value, *, end=False):
    if value in ("", None):
        return 0.0
    text = _str(value, 80)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if end and len(text) == 10:
        parsed += timedelta(days=1)
    return parsed.timestamp()


def _score(value):
    number = float(value)
    if not math.isfinite(number):
        raise Skip("bad")
    return min(1.0, max(0.0, number))


def _hash(parts):
    return hashlib.sha256(encode(parts).encode("utf-8")).hexdigest()


def _content_key(scope, content):
    normalized = " ".join(unicodedata.normalize("NFKC", content).split()).casefold()
    return _hash([*scope, normalized])


def _policies(rows):
    blocked = set()
    for item in rows:
        if not isinstance(item, dict):
            raise ImportProblem("权限记录损坏，导入已停止")
        if item.get("recall_enabled") in (False, 0, "0"):
            blocked.add((item.get("window_scope"), item.get("window_id")))
        if item.get("effect") == "deny" and item.get("enabled", 1) not in (False, 0, "0"):
            if (item.get("owner_scope"), item.get("owner_id")) == (
                item.get("reader_scope"), item.get("reader_id")
            ):
                blocked.add((item.get("owner_scope"), item.get("owner_id")))
    return blocked


def _portable(payload):
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > LIMIT:
        raise ImportProblem("请选择不超过 32 MB 的原插件 JSONL 导出文件，或使用本机数据库")
    records, acl = [], []
    header = None
    for i, line in enumerate(payload.lstrip("\ufeff").split("\n"), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError
        except (ValueError, RecursionError) as exc:
            raise ImportProblem(f"JSONL 第 {i} 行格式错误，未写入") from exc
        kind = item.get("record_type")
        if header is None:
            if (kind != "header" or item.get("format") != "astrbot-memory-jsonl"
                    or item.get("version") != 1 or item.get("plugin") != PLUGIN):
                raise ImportProblem("不是「我会牢牢记住你」的 JSONL v1 导出文件")
            header = item
        elif kind == "memory":
            records.append(item.get("data"))
        elif kind in ("acl_policy", "acl_rule"):
            acl.append(item.get("data"))
        elif kind not in ("identity", "timeline", "relationship"):
            raise ImportProblem(f"JSONL 第 {i} 行类型未知或存在多个文件头")
    if header is None:
        raise ImportProblem("未选择文件或文件为空")
    counts = header.get("counts") or {}
    if (not isinstance(counts, dict) or
            any(type(counts.get(k, 0)) is not int for k in ("memory", "acl_rule", "acl_policy")) or
            len(acl) != counts.get("acl_rule", 0) + counts.get("acl_policy", 0)):
        raise ImportProblem("导出文件缺少权限信息，请重新导出完整文件")
    if len(records) < counts.get("memory", 0):
        raise ImportProblem("记忆条数少于文件头声明的数量，可能未导出完整，请重新导出")
    return records, _policies(acl)


def _local(data_dir):
    # Do not accept browser paths, glob for backups, or initialize another
    # plugin. Read one snapshot including committed WAL rows.
    base = Path(data_dir).resolve().parent
    path = base / PLUGIN / "memory_companion.db"
    if not path.is_file() or path.resolve() != path:
        raise ImportProblem("找不到本机 memory_companion.db，请使用旧插件导出的 JSONL 文件")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            columns = {r[1] for r in db.execute("PRAGMA table_info(memories)")}
            if "memories" not in tables or not {
                "id", "memory_type", "content", "visibility", "scope", "session_id",
                "validity_status", "review_status", "sayability"
            }.issubset(columns):
                raise ImportProblem("本机数据库不是兼容的记忆库，请使用原插件的 JSONL 导出")
            acl = []
            for table in ("memory_acl_policies", "memory_acl_rules"):
                if table in tables:
                    acl.extend(dict(row) for row in db.execute(f"SELECT * FROM {table}"))
            records = [dict(row) for row in db.execute("SELECT * FROM memories ORDER BY id")]
            return records, _policies(acl)
    except sqlite3.Error as exc:
        raise ImportProblem("旧库正忙或无法只读访问，请稍后再试或使用 JSONL") from exc


def _entity(row, field):
    obj = row.get(field) or {}
    if not isinstance(obj, dict):
        raise Skip("bad")
    return tuple(_str(row.get(field + "_" + key) or obj.get(key)) for key in ("kind", "id", "name"))


def _check(row, meta, now):
    if row.get("memory_type") in ("conversation_event", "self_action", "timeline_event") and row.get("lifecycle") == "raw_event":
        raise Skip("raw")
    if (row.get("validity_status", "active") != "active"
            or meta.get("validity_status", "active") != "active"
            or row.get("review_status", "auto") not in ("auto", "approved", "manual", "confirmed")
            or row.get("lifecycle") in ("archived", "deleted", "superseded", "quarantined", "expired")
            or meta.get("profile_state") in ("candidate", "archived", "superseded", "rejected", "pending", "expired", "deleted")
            or meta.get("superseded_by") or meta.get("quality_gate_passed") is False
            or meta.get("core_enabled") is False or meta.get("evidence_gate_passed") is False):
        raise Skip("inactive")
    if (row.get("is_archive_ref") or str(row.get("content", "")).lower().startswith("bot personal archive reference [")
            or row.get("sayability", "indirect") not in ("direct", "indirect")
            or "restricted" in (row.get("sensitivity"), meta.get("sensitivity"))
            or row.get("reality_level") in ("fictional_content", "roleplay", "hypothetical")
            or meta.get("recall_enabled") is False):
        raise Skip("private")
    limits = [_timestamp(t, end=True) for t in (row.get("valid_to"), meta.get("valid_to"), meta.get("expires_at")) if t]
    until = min(limits, default=0.0)
    if (until and until <= now) or _timestamp(row.get("valid_from") or meta.get("valid_from")) > now:
        raise Skip("expired")
    return until


def _resolve(row, meta, persona, selected, known, blocked):
    """An export may lack the AstrBot branch ID. Never widen a private pair
    to a group, or attach a whole group's account to an individual speaker."""
    scope = _str(row.get("scope"))
    visibility = _str(row.get("visibility"))
    expected = {"private": "private_pair", "group": "group_public"}.get(scope)
    if not expected or visibility not in (expected, "shareable", "bot_self"):
        raise Skip("private")
    old_persona = _str(meta.get("persona_id") or row.get("persona_id"))
    if old_persona not in ("", "legacy", persona):
        raise Skip("other")
    session = _str(row.get("session_id"))
    matched = UMO.fullmatch(session)
    if session and not matched:
        raise Skip("unbound")
    if matched:
        platform, channel, target = matched.groups()
        if channel.lower().startswith("group") != (scope == "group"):
            raise Skip("private")
    else:
        platform, target = _str(row.get("platform")), ""
    entities = [_entity(row, name) for name in ("subject", "object")]
    owners = {_str(row.get("owner_bot_id")), _str(meta.get("owner_bot_id"))}
    owners.update(i for k, i, _ in entities if k == "bot")
    owners -= {"", "self", "unknown"}
    if len(owners) > 1:
        raise Skip("other")
    bot = next(iter(owners), "")
    users = {i: n for k, i, n in entities if k == "user" and i}
    if len(users) > 1:
        raise Skip("unbound")
    user = next(iter(users), "")
    if scope == "private":
        if target and user and user != target:
            raise Skip("other")
        user = target or user
        dest = user
    else:
        groups = {i for k, i, n in entities if k == "group" and i}
        groups.add(_str(row.get("group_id")))
        groups.discard("")
        if len(groups) > 1:
            raise Skip("other")
        dest = next(iter(groups), target)
        # With AstrBot's unique member sessions the UMO can include the
        # sender. Only trust that variant when the local window matches it.
        if dest != target and target and not any(
            s[3] == f"group:{platform}:{s[2]}:{dest}" for s in known.get(session, ())
        ):
            raise Skip("other")
    if not dest or dest in ("self", "unknown"):
        raise Skip("unbound")
    if (scope, dest) in blocked or (scope, session) in blocked or (scope, "*") in blocked:
        raise Skip("private")
    prefix = "group" if scope == "group" else "dm"
    cid = _str(meta.get("cid") or meta.get("conversation_id"))
    if session:
        known = known.get(session, ())
    else:
        known = known.get("", ())
    matches = [
        s for s in known if s[0] == persona and (not bot or s[2] == bot)
        and (not session or s[5] == session)
        and (not platform or s[1] == platform)
        and s[3] == f"{prefix}:{s[1]}:{s[2]}:{dest}"
        and (not user or s[4] == user) and (not cid or s[6] == cid)
    ]
    if selected:
        if selected not in matches:
            raise Skip("other")
        platform, bot, session, cid = selected[1], selected[2], selected[5], selected[6]
    elif not bot or not matched:
        routes = {(s[1], s[2], s[5]) for s in matches}
        if len(routes) != 1:
            raise Skip("unbound")
        platform, bot, session = next(iter(routes))
    if not all((bot, platform, session)) or ":" in platform or ":" in bot:
        raise Skip("unbound")
    if not selected and not cid:
        branches = {s[6] for s in matches if s[2] == bot and s[5] == session}
        if len(branches) > 1:
            raise Skip("unbound")
        if branches:
            cid = next(iter(branches))
    audience = f"{prefix}:{platform}:{bot}:{dest}"
    scope_key = (persona, platform, bot, audience, user, session, cid)
    name = users.get(user) or (f"群聊摘要 · {dest[-4:]}" if not user else "对方")
    return scope_key, name[:80], dest


def _check_core(row, meta, records, now, scope, target):
    """Do not revive a distilled block after a source was edited or removed."""
    refs = meta.get("core_source_refs")
    if not isinstance(refs, list) or not 1 <= len(refs) <= 20:
        raise Skip("stale")
    parts, limits = [], []
    for ref in refs:
        source = records.get(ref.get("id")) if isinstance(ref, dict) else None
        if not source or source.get("memory_type") == "core_memory":
            raise Skip("stale")
        info = _json(source.get("metadata", {}), dict)
        until = _check(source, info, now)
        if until:
            limits.append(until)
        owner, _, _ = _resolve(source, info, *target)
        if (owner[:4] != scope[:4] or owner[5:] != scope[5:]
                or (scope[4] and owner[4] != scope[4])
                or source.get("lifecycle") not in ("stable_memory", "working_memory", "")
                or source.get("validity_status") != "active"):
            raise Skip("stale")
        content = " ".join(_str(source.get("content"), 4000).split())
        if not content:
            raise Skip("stale")
        parts.append(content if len(content) <= 120 else content[:119].rstrip() + "…")
    if "；".join(parts) != row.get("content"):
        raise Skip("stale")
    return min(limits, default=0.0)


def _convert(row, now, records, *target):
    if not isinstance(row, dict):
        raise Skip("bad")
    meta = _json(row.get("metadata", {}), dict)
    source_id = _str(row.get("id"))
    content = _str(row.get("content"), 4000)
    old_kind = _str(row.get("memory_type"), 80)
    if not source_id or not content or not old_kind:
        raise Skip("bad")
    until = _check(row, meta, now)
    scope, name, dest = _resolve(row, meta, *target)
    if old_kind == "core_memory":
        if meta.get("core_scope", row["scope"]) != row["scope"] or meta.get("target_id", dest) != dest:
            raise Skip("other")
        if row.get("source_plugin") == "memory_companion_core_auto" or "core_source_refs" in meta:
            evidence_limit = _check_core(row, meta, records, now, scope, target)
            if evidence_limit:
                until = min(evidence_limit, until or evidence_limit)
    kind = KINDS_MAP.get(old_kind, old_kind if old_kind in KINDS else "fact")
    source_core = (
        old_kind == "core_memory"
        or meta.get("core_memory") is True
        or row.get("durability") == "pinned"
        or meta.get("durability") == "pinned"
    )
    if old_kind == "core_memory" and meta.get("core_kind") == "preference":
        kind = "preference"
    topics = meta.get("topics") if isinstance(meta.get("topics"), list) else []
    tags = list(dict.fromkeys(
        t[:48] for t in [*topics, *_json(row.get("tags", []), list)]
        if isinstance(t, str) and t.strip() and "\x00" not in t
        and t not in {"summary", "private", "group", "long_term", "core_memory", "user_profile"}
    ))[:12]
    subject = _str(meta.get("core_label") or meta.get("title") or meta.get("topic"))
    if not subject:
        subject = tags[0] if tags else re.split(r"[。！？\n]", content, maxsplit=1)[0][:32]
    created = _timestamp(row.get("created_at") or row.get("occurred_at"))
    observed = _timestamp(row.get("occurred_at") or row.get("created_at"))
    if not created or not observed:
        raise Skip("bad")
    evidence = _str(row.get("evidence"), 4000)
    mode = row.get("sayability", "indirect")
    if kind == "summary" or meta.get("mention_policy") == "tone_only":
        mode = "indirect"

    # v1 portable archives sometimes omit validity/expiry/sensitivity. Keep
    # these in the archive until reviewed; never guess that they are active.
    archived = not (row.get("validity_status") or meta.get("validity_status"))
    # Apply this plugin's core threshold to legacy core markers instead of
    # importing them as permanently pinned records.
    policy = "auto" if source_core else "excluded"
    narrative = _str(meta.get("persona_summary"), 4000) if kind == "summary" else ""
    if "我" not in narrative or len(narrative) > 600:
        narrative = ""
    record = dict(
        zip(SCOPE, scope, strict=True),
        kind=kind, subject=(subject or KINDS[kind])[:100],
        claim=content, narrative=narrative, slot="", tags=tags,
        confidence=_score(row.get("confidence", .5)),
        importance=_score(row.get("importance", .5)),
        state="open", event_date="",
        expires_at=datetime.fromtimestamp(until - .001).date().isoformat() if until else "",
        import_until=until, import_mode=mode, is_core=False, core_policy=policy,
        status="archived" if archived else "active",
        reason=f"我会牢牢记住你 · {old_kind} · 导入资料，非聊天原话"
        + (" · 缺少有效状态，已归档待核对" if archived else ""),
        origin="memory_companion", created_at=created, observed_at=observed,
        evidence_ids=[],
    )
    record["is_core"] = bool(
        record["status"] == "active" and automatic_core(record)
    )
    return {
        "record": record, "source": f"原记录：{content}" + (f"\n旧库依据：{evidence}" if evidence else ""),
        "speaker": name, "channel": row["scope"], "dest": dest,
        "key": _hash([PLUGIN, source_id]),
        "content_key": _content_key(scope[:6], content),
    }


def _targets(store, persona, ref):
    scopes = {tuple(s) for s in store.db.execute(
        f"SELECT DISTINCT {','.join(SCOPE)} FROM episodes WHERE persona_id=?", (persona,)
    )}
    known = {"": scopes}
    for scope in scopes:
        known.setdefault(scope[5], set()).add(scope)
    selected = None
    if ref:
        selected_rows = store.evidence([ref], identity_only=True)
        if not selected_rows or boundary(selected_rows[0]) not in scopes:
            raise ImportProblem("目标会话已变化或不属于所选人格，请重新选择")
        selected = boundary(selected_rows[0])
    return selected, known


def _collect(store, persona, rows, convert, progress):
    """Share content deduplication and durable receipts across import formats."""
    seen, contents = set(), set()
    for key, content_key in store.db.execute("SELECT source_key,content_key FROM companion_receipts"):
        seen.add(key)
        contents.add(content_key)
    for row in store.db.execute(
        f"SELECT {','.join(SCOPE[:6])}, claim FROM memories WHERE persona_id=?", (persona,)
    ):
        contents.add(_content_key(tuple(row)[:6], row["claim"]))
    accepted, skipped = [], Counter()
    for index, row in enumerate(rows):
        if progress and index % 256 == 0:
            progress("checking", index, len(rows))
        try:
            item = convert(row)
            if item["key"] in seen or item["content_key"] in contents:
                raise Skip("duplicate")
            seen.add(item["key"])
            contents.add(item["content_key"])
            accepted.append(item)
        except Skip as exc:
            skipped[str(exc)] += 1
        except (TypeError, ValueError, OverflowError, OSError, RecursionError):
            skipped["bad"] += 1
    return accepted, skipped


def _plan(store, rows, blocked, persona, ref, now, progress=None):
    selected, known = _targets(store, persona, ref)

    def priority(row):
        if not isinstance(row, dict):
            return 2
        return 0 if row.get("memory_type") == "core_memory" or row.get("durability") == "pinned" else 1

    # For identical content keep the explicit protection, regardless of row order.
    records = {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}
    return _collect(store, persona, sorted(rows, key=priority),
                    lambda r: _convert(r, now, records, persona, selected, known, blocked), progress)


def _write(store, item, now):
    record = item["record"]
    prefix = "lm:" if record["origin"] == "livingmemory" else "mc:"
    episode = store.record_episode({
        **{key: record[key] for key in SCOPE},
        "scope": item["channel"], "event_key": prefix + item["key"],
        "role": "import", "source": record["origin"],
        "speaker_name": item["speaker"], "speaker_id": "",
        "content": item["source"], "created_at": record["observed_at"],
    })
    mid = uuid.uuid4().hex
    store._write_memory({**record, "id": mid, "updated_at": now, "evidence_ids": [episode]})
    store.db.execute(
        "INSERT INTO companion_receipts(source_key,content_key,memory_id,imported_at) VALUES(?,?,?,?)",
        (item["key"], item["content_key"], mid, now),
    )


def _report(items, skipped, confirmed):
    routes, kinds = Counter(), Counter()
    archive_count = core_count = 0
    samples = []
    for item in items:
        m = item["record"]
        dest = item["dest"]
        channel = "私聊" if item["channel"] == "private" else "群聊"
        location = f"{channel} · 尾号 {dest[-4:]} · {m['platform']} · Bot …{m['bot_id'][-4:]}"
        routes[location] += 1
        kinds[KINDS[m["kind"]]] += 1
        core_count += int(m["is_core"])
        archive_count += int(m["status"] == "archived")
        if not confirmed and len(samples) < 8:
            samples.append({
                "kind": KINDS[m["kind"]], "location": location,
                "title": m["subject"], "text": (m["narrative"] or m["claim"])[:160],
                "date": m["observed_at"], "core": m["is_core"], "status": m["status"],
            })
    total = len(items) + sum(skipped.values())
    return {
        "ok": True, "total": total, "accepted": len(items),
        "written": len(items) if confirmed else 0, "archived": archive_count,
        "core": core_count, "skipped": sum(skipped.values()),
        "reasons": {REASONS[k]: n for k, n in skipped.items()},
        "routes": dict(routes), "kinds": dict(kinds), "samples": samples,
    }


def _target_options(data, sources):
    source, persona = data.get("source"), data.get("persona")
    ref, confirm = data.get("ref", 0), data.get("confirm", False)
    if (source not in sources or type(confirm) is not bool
            or not isinstance(persona, str) or not 0 < len(persona.strip()) <= 256
            or type(ref) is not int or not 0 <= ref < 10**18):
        raise ImportProblem("请指定有效的来源、目标人格和会话")
    return source, persona, ref, confirm


def run(store, data_dir, data, sign, progress=None):
    """Rebuild the plan under the target lock; never trust client preview rows."""
    source, persona, ref, confirm = _target_options(data, ("local", "jsonl"))
    if progress:
        progress("reading", 0, 0)
    rows, blocked = _local(data_dir) if source == "local" else _portable(data.get("file"))
    now = time.time()
    if progress:
        progress("checking", 0, len(rows))
    with store.transaction() if confirm else store._lock:
        accepted, skipped = _plan(store, rows, blocked, persona, ref, now, progress)
        return _finish(store, data, sign, [source, persona, ref], accepted, skipped, now, progress)


def _finish(store, data, sign, options, accepted, skipped, now, progress):
    """Called with a write transaction on confirmation, or read lock on preview."""
    confirm = data.get("confirm", False)
    result = _report(accepted, skipped, confirm)
    digest = sign("preview", _hash([*options, accepted, sorted(skipped.items())]))
    if confirm:
        if not accepted or data.get("token") != digest:
            raise ImportProblem("来源、目标或可导入条目已变化，请重新预览后再确认")
        for index, item in enumerate(accepted):
            if progress and index % 64 == 0:
                progress("writing", index, len(accepted))
            _write(store, item, now)
        # A full bar does not mean success until the transaction commits.
        if progress:
            progress("committing", len(accepted), len(accepted))
    elif accepted:
        result["token"] = digest
    return result
