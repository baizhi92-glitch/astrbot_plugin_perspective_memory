"""LivingMemory migration: import evidence, never artificial chat turns."""

from __future__ import annotations

import math
import re
import time
from collections import defaultdict
from datetime import datetime, timezone

from . import companion_import as migration
from .companion_import import UMO, ImportProblem, Skip, _hash, _score, _str
from .ledger import KINDS, SCOPE, encode
from .living_files import PLUGIN, local_snapshot

SOURCES = ("living_local", "living_file")
KINDS_MAP = {
    "personal": "fact",
    "factual": "fact",
    "profile": "fact",
    "knowledge": "fact",
    "habit": "routine",
    "preference": "preference",
    "relational": "relationship",
    "plan": "commitment",
    "planned": "commitment",
    "promise": "commitment",
    "episodic": "event",
    "procedural": "procedure",
    "conversation": "summary",
}
INVALID = (Skip, ValueError, TypeError, OverflowError, RecursionError, OSError)


def _stamp(value, *, end=False):
    if value in (None, ""):
        return 0.0
    if isinstance(value, bool):
        raise Skip("bad")
    try:
        number = float(value)
    except ValueError:
        number = migration._timestamp(value, end=end)
    if number > 10**11:
        number /= 1000
    if not math.isfinite(number) or number < 0:
        raise Skip("bad")
    if number:
        datetime.fromtimestamp(number, tz=timezone.utc)
    return number


def _session(meta):
    """Only genuine AstrBot windows, never a LivingMemory global/user alias."""
    session = _str(meta.get("session_id"))
    window = meta.get("source_window") or {}
    windows = meta.get("source_windows") or []
    if not isinstance(window, dict) or not isinstance(windows, list):
        raise Skip("bad")
    sources = {_str(meta.get("source_session_id"))}
    for w in [window, *windows]:
        if not isinstance(w, dict):
            raise Skip("bad")
        sources.add(_str(w.get("session_id")))
    sources.discard("")
    stored_scope = session
    if UMO.fullmatch(session):
        sources.add(session)
    elif session and not session.startswith("livingmemory:"):
        raise Skip("unbound")
    if not sources:
        raise Skip("unbound")
    if len(sources) != 1:
        raise Skip("mixed")
    session = sources.pop()
    matched = UMO.fullmatch(session)
    if not matched:
        raise Skip("unbound")
    platform, msg_type, dest = matched.groups()
    if (
        platform == "livingmemory"
        or _str(meta.get("adapter_id")) not in ("", platform)
        or dest in ("unknown", "self", "*")
        or any(x in dest for x in ("\r", "\n", "_sender_"))
    ):
        raise Skip("mixed")
    group = msg_type.lower().startswith("group")
    # User-only memories collected in groups must not become public group
    # summaries. Global/aliased scopes without a verified window are ambiguous.
    if stored_scope.startswith("livingmemory:user:"):
        if group or stored_scope.rsplit(":", 1)[-1] != dest:
            raise Skip("mixed")
    elif stored_scope.startswith("livingmemory:channel:"):
        if not group or stored_scope.split(":", 3)[-1] != dest:
            raise Skip("mixed")
    elif stored_scope.startswith("livingmemory:"):
        raise Skip("unbound")
    if group:
        if meta.get("interaction_type") == "private_chat" or _str(meta.get("group_id")) not in ("", dest):
            raise Skip("mixed")
    elif (
        meta.get("interaction_type") == "group_chat"
        or meta.get("group_id")
        or _str(meta.get("user_id")) not in ("", dest)
    ):
        raise Skip("mixed")
    return _str(meta.get("persona_id")), platform, session, "group" if group else "private", dest


def _check(meta, now):
    if (
        meta.get("status", "active") != "active"
        or meta.get("deleted")
        or meta.get("is_deleted")
        or meta.get("superseded_by")
    ):
        raise Skip("inactive")
    if (
        meta.get("visibility", "public") != "public"
        or str(meta.get("disclosed", True)).lower() not in ("true", "1")
        or str(meta.get("recall_enabled", True)).lower() not in ("true", "1")
    ):
        raise Skip("private")
    decision = meta.get("memory_decision") or {}
    if not isinstance(decision, dict):
        raise Skip("bad")
    if decision.get("action", "create") not in ("create", "update", "merge", "reinforce") or decision.get(
        "durability"
    ) in ("temporary", "session", "short_term"):
        raise Skip("ignored")
    until = min((_stamp(meta[k], end=True) for k in ("expires_at", "valid_to") if meta.get(k)), default=0)
    if (until and until <= now) or _stamp(meta.get("valid_from")) > now:
        raise Skip("expired")
    return until


def _index(snapshot):
    groups = {}
    bad = 0
    for doc in snapshot.documents:
        try:
            pid, platform, session, channel, dest = _session(doc.get("meta", {}))
        except INVALID:
            bad += 1
            continue
        key = _hash([pid, platform])[:24]
        group = groups.setdefault(
            key,
            {
                "key": key,
                "persona": pid,
                "platform": platform,
                "docs": [],
                "by_id": {},
                "private": defaultdict(set),
                "sessions": set(),
            },
        )
        group["docs"].append(doc)
        group["by_id"][str(doc["id"])] = doc
        group["sessions"].add(session)
        if channel == "private":
            group["private"][dest].add(session)
    return groups, bad


def _accounts(store, sign):
    with store._lock:
        routes = store.db.execute(
            "SELECT DISTINCT platform,bot_id FROM episodes WHERE platform<>'' AND bot_id<>'' ORDER BY platform,bot_id"
        ).fetchall()
    return {sign("lmaccount", encode([p, b])): (p, b) for p, b in routes}


def inspect(store, snapshot, sign):
    groups, bad = _index(snapshot)
    if not groups:
        raise ImportProblem("没有能辨认原会话的长期记忆；全局或无来源资料不会自动绑定到任何人")
    summaries = []
    for g in groups.values():
        summaries.append(
            {
                "key": g["key"],
                "persona": g["persona"],
                "platform": g["platform"],
                "total": len(g["docs"]),
                "windows": len(g["sessions"]),
                "proactive": sum(d["meta"].get("memory_origin") == "autonomous_companion" for d in g["docs"]),
                "atoms": sum(str(a["parent_memory_id"]) in g["by_id"] for a in snapshot.atoms),
                "blocks": sum(
                    b["scope_type"] == "user" and str(b["scope_id"]) in g["private"] for b in snapshot.blocks
                ),
            }
        )
    return {
        "ok": True,
        "groups": sorted(summaries, key=lambda x: -x["total"]),
        "unbound": bad,
        "documents": len(snapshot.documents),
        "blocks": len(snapshot.blocks),
        "atoms": len(snapshot.atoms),
        "accounts": [
            {"key": k, "platform": p, "tail": b[-4:]} for k, (p, b) in _accounts(store, sign).items()
        ],
    }


def _component(value):
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"[^\s:\x00-\x1f]{1,120}", value))
        and value not in {"*", "unknown", "self"}
    )


def _target(store, data, sign, group, persona):
    account = data.get("account", "")
    if account == "manual":
        platform, bot = data.get("platform"), data.get("bot")
    else:
        accounts = _accounts(store, sign)
        if not isinstance(account, str) or account not in accounts:
            raise ImportProblem("请选择目标平台和机器人账号；没有历史会话时可手动填写")
        platform, bot = accounts[account]
    if not _component(platform) or not _component(bot):
        raise ImportProblem("请填写准确的平台实例 ID 和机器人自身账号，不能含空格或冒号")
    if (persona != group["persona"] or platform != group["platform"]) and data.get("remap") is not True:
        raise ImportProblem("原人格或平台不同，请先确认映射；用户和群号不会改动")
    return platform, bot


def _scope(meta, group, target, known, selected):
    old, adapter, session, channel, dest = _session(meta)
    if (old, adapter) != (group["persona"], group["platform"]):
        raise Skip("other")
    _, platform, bot = target
    if _str(meta.get("bot_id")) not in ("", bot):
        raise Skip("other")
    session = platform + ":" + session.split(":", 1)[1]
    prefix = "group" if channel == "group" else "dm"
    user = "" if channel == "group" else dest
    audience = f"{prefix}:{platform}:{bot}:{dest}"
    cid = _str(meta.get("cid") or meta.get("conversation_id"))
    matches = [s for s in known.get(session, ()) if s[1] == platform and s[2] == bot]
    if matches and any(s[3] != audience or (user and s[4] != user) for s in matches):
        raise Skip("mixed")
    if selected:
        if (
            selected[1:4] != (platform, bot, audience)
            or selected[5] != session
            or (user and selected[4] != user)
            or (cid and selected[6] != cid)
        ):
            raise Skip("other")
        cid = selected[6]
    elif not cid:
        branches = {s[6] for s in matches}
        if len(branches) > 1:
            raise Skip("unbound")
        cid = next(iter(branches), "")
    return (*target, audience, user, session, cid), channel, dest


def _kind(value, fallback):
    key = _str(value, 80).lower()
    return KINDS_MAP.get(key, key if key in KINDS else fallback)


def _tags(meta):
    result = []
    for field in ("topics", "tags"):
        values = meta.get(field)
        if not isinstance(values, list):
            continue
        for value in values:
            if isinstance(value, str) and "\x00" not in value:
                text = value.strip()[:48]
                if text and text not in result:
                    result.append(text)
    return result[:12]


def _convert(entry, group, target, known, selected, now):
    category, row = entry
    core = category == "block"
    narrative = ""
    details = []
    tags = []
    confidence, importance = 0.5, 0.5
    until = 0.0
    if core:
        uid = _str(row.get("scope_id"))
        windows = group["private"].get(uid, ())
        if (
            row["scope_type"] != "user"
            or len(windows) != 1
            or _str(row.get("persona_id")) not in ("", group["persona"])
            or _str(row.get("adapter_id")) not in ("", group["platform"])
        ):
            raise Skip("core_scope")
        meta = {"persona_id": group["persona"], "session_id": next(iter(windows))}
        until = _check(row, now)
        content = _str(row.get("content"), 4000)
        subject = _str(row.get("block_label")) or "旧库核心记忆"
        created = _stamp(row.get("created_at") or row.get("updated_at"))
        observed = _stamp(row.get("updated_at")) or created
        kind, label, importance = "fact", "用户核心块 · 归档待核对", 0.9
        # These blocks lack a persona: selecting a second source profile
        # must not create a second active copy of a user's personal rules.
        source = ["user", uid, subject]
    else:
        doc = row if category == "doc" else group["by_id"].get(str(row["parent_memory_id"]))
        if not doc:
            raise Skip("atom")
        meta = doc["meta"]
        until = _check(meta, now)
        doc_id = _str(doc.get("id"))
        if not doc_id or not _str(doc.get("text"), 4000):
            raise Skip("bad")
        created = _stamp(meta.get("create_time") or doc["created"])
        observed = _stamp(meta.get("source_time_end")) or created
        importance = _score(meta.get("importance", 0.5))
        tags = _tags(meta)
        source = [group["persona"], meta.get("session_id"), doc_id, created]
        if category == "atom":
            if row.get("session_id") != meta.get("session_id") or row.get("persona_id") != meta.get(
                "persona_id"
            ):
                raise Skip("atom")
            info = migration._json(row.get("metadata") or {}, dict)
            if _str(info.get("adapter_id")) not in ("", group["platform"]):
                raise Skip("mixed")
            expiry = [_check(row, now), _check(info, now), until]
            until = min((v for v in expiry if v), default=0)
            content = _str(row.get("content"), 4000)
            kind = _kind(row["atom_type"], "fact")
            confidence = _score(row.get("confidence", 0.5))
            importance = _score(row.get("importance", importance))
            created = _stamp(row.get("created_at")) or created
            observed = _stamp(row.get("event_time")) or observed
            source.append(_str(row["id"]))
            subject = content[:48]
            label = "细分事实"
        else:
            content = _str(doc["text"], 4000)
            decision = meta.get("memory_decision") or {}
            confidence = _score(meta.get("confidence", decision.get("confidence", 0.5)))
            label = "长期记忆"
            kind = _kind(meta.get("memory_type"), "summary")
            if meta.get("memory_origin") == "autonomous_companion":
                # An old proactive note is not proof of a user's preferences.
                label, kind = "主动互动记录", "event"
                confidence = min(confidence, 0.5)
            persona_text = _str(meta.get("persona_summary"), 4000)
            if persona_text and persona_text != content:
                if "我" in persona_text and len(persona_text) <= 600:
                    narrative = persona_text
                details.append("原人格摘要：" + persona_text)
            canonical = _str(meta.get("canonical_summary"), 4000)
            if canonical and canonical not in (persona_text, content):
                details.append("旧库事实摘要：" + canonical)
            facts = meta.get("key_facts")
            if isinstance(facts, list):
                facts = [
                    s.strip()[:300] for s in facts if isinstance(s, str) and s.strip() and "\x00" not in s
                ]
                if facts:
                    details.append("旧库要点：" + "；".join(facts[:12]))
            subject = tags[0] if tags else re.split(r"[。！？\n]", content, maxsplit=1)[0][:40]
    if not all((content, created, observed)):
        raise Skip("bad")
    scope, channel, dest = _scope(meta, group, target, known, selected)
    item = dict(
        zip(SCOPE, scope, strict=True),
        kind=kind,
        subject=(subject or KINDS[kind])[:100],
        claim=content,
        narrative=narrative,
        tags=tags,
        importance=importance,
        confidence=confidence,
        slot="",
        state="open",
        event_date="",
        expires_at=time.strftime("%Y-%m-%d", time.localtime(until - 0.001)) if until else "",
        import_until=until,
        import_mode="indirect",
        is_core=core,
        core_policy="pinned" if core else "excluded",
        status="archived" if core else "active",
        reason=f"LivingMemory · {label} · 导入资料，非聊天原话",
        origin="livingmemory",
        created_at=created,
        observed_at=observed,
    )
    return {
        "record": item,
        "source": "\n".join(["原记录：" + content, *details]),
        "speaker": ("群聊摘要" if channel == "group" else "对方") + " · " + dest[-4:],
        "channel": channel,
        "dest": dest,
        "key": _hash([PLUGIN, category, *source]),
        "content_key": migration._content_key(scope[:6], content),
    }


def run(store, data_dir, data, sign, progress=None, *, snapshot=None):
    source, persona, ref, confirm = migration._target_options(data, SOURCES)
    if progress:
        progress("reading", 0, 0)
    if source == "living_local":
        snapshot = local_snapshot(data_dir)
    if snapshot is None:
        raise ImportProblem("请选择 LivingMemory 文件并先读取来源")
    group_key = data.get("group")
    groups, _ = _index(snapshot)
    if not isinstance(group_key, str) or group_key not in groups:
        raise ImportProblem("未找到所选源人格与平台，请重新读取来源")
    group = groups[group_key]
    atoms, blocks = data.get("atoms", False), data.get("blocks", False)
    proactive = data.get("proactive", True)
    if type(atoms) is not bool or type(blocks) is not bool or type(proactive) is not bool:
        raise ImportProblem("请选择有效的导入内容")
    now = time.time()
    docs = [d for d in group["docs"] if proactive or d["meta"].get("memory_origin") != "autonomous_companion"]
    entries = [("doc", doc) for doc in docs]
    if atoms:
        parents = {str(d["id"]) for d in docs}
        entries.extend(("atom", a) for a in snapshot.atoms if str(a["parent_memory_id"]) in parents)
    if blocks:
        entries.extend(
            ("block", b)
            for b in snapshot.blocks
            if b["scope_type"] == "user" and str(b["scope_id"]) in group["private"]
        )
    if progress:
        progress("checking", 0, len(entries))
    with store.transaction() if confirm else store._lock:
        target = (persona, *_target(store, data, sign, group, persona))
        selected, known = migration._targets(store, persona, ref)
        if selected and selected[1:3] != target[1:3]:
            raise ImportProblem("目标会话与机器人不一致，请重新选择")
        accepted, skipped = migration._collect(
            store,
            persona,
            entries,
            lambda e: _convert(e, group, target, known, selected, now),
            progress,
        )
        options = [source, group_key, target, ref, atoms, blocks, proactive, data.get("upload")]
        result = migration._finish(store, data, sign, options, accepted, skipped, now, progress)
        result.update(
            origin="livingmemory",
            original=group["persona"],
            adapter=group["platform"],
            platform=target[1],
            bot_tail=target[2][-4:],
        )
        return result
