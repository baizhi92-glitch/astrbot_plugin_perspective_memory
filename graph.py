"""Read-only, scope-aware projections of the conversation ledger for the admin page."""

from __future__ import annotations

import re
import time
from collections import defaultdict

from .ledger import SCOPE, encode, expired, unpack
from .reflection import boundary

CATEGORIES = {
    "all",
    "memories",
    "core",
    "ordinary",
    "views",
    "self",
    "direct",
    "inferred",
    "raw",
}
# Only constants from this module go into SQL. All external values are bound.
SAME = " AND ".join(f"e.{key}=a.{key}" for key in SCOPE)
SCOPED = " AND ".join(f"a.{key}=:{key}" for key in SCOPE)
VALID_VIEW = f"""
    o.persona_id=a.persona_id AND o.status='active'
    AND ((o.kind='self_view' AND o.evidence_mode IN ('direct','self_reflection'))
      OR (o.kind='other_view' AND o.evidence_mode IN ('direct','inferred')
        AND json_extract(o.audience_keys,'$[0]')=a.audience_key||'|'||a.user_id))
    AND NOT EXISTS (
        SELECT 1 FROM json_each(o.evidence_ids) j
        LEFT JOIN episodes e ON e.id=j.value
        WHERE j.type<>'integer' OR e.id IS NULL OR NOT ({SAME})
        OR (o.kind='other_view' AND (e.role<>'user' OR e.speaker_id<>a.user_id))
        OR (o.kind='self_view' AND o.evidence_mode='direct' AND e.role<>'assistant'
            AND NOT EXISTS (SELECT 1 FROM versions v, json_each(v.snapshot,'$.evidence_ids') prior
                     WHERE v.opinion_id=o.id AND prior.value=e.id
                     AND json_extract(v.snapshot,'$.evidence_mode')='self_reflection'))
    )
"""


def _select(opts, target, impressions, anchor):
    cat = opts["category"]
    sql_args = {
        "today": time.strftime("%Y-%m-%d"),
        "q": opts["q"],
        "persona": opts["persona"],
    }
    common = []
    if target:
        if opts["persona"] and target[0] != opts["persona"]:
            return "", sql_args
        sql_args.update(zip(SCOPE, target, strict=True))
        common.append(SCOPED)
    if opts["persona"]:
        common.append("a.persona_id=:persona")
    parts = []
    if cat == "raw":
        raw_where = [*common, "a.role IN ('user','assistant')"]
        if opts["q"]:
            raw_where.append(
                "(instr(lower(a.content),lower(:q)) OR instr(lower(a.speaker_name), lower(:q)))"
            )
        parts.append(
            "SELECT 'source' AS layer,a.id AS id,a.created_at AS stamp FROM episodes a WHERE "
            + " AND ".join(raw_where or ["1"])
        )
        return parts[0], sql_args

    for is_view in [False, True]:
        if is_view and (not impressions or cat in {"memories", "ordinary"}):
            continue
        if not is_view and cat in {"views", "self", "direct", "inferred"}:
            continue
        conditions = common.copy()
        if is_view:
            table = (
                "opinions o JOIN episodes a ON a.id=json_extract(o.evidence_ids,'$[0]')"
            )
            prefix, layer, stamp = "o", "view", "o.updated_at"
            conditions.append(VALID_VIEW)
            if cat == "self":
                conditions.append("o.kind='self_view'")
            elif cat in {"direct", "inferred"}:
                conditions.append("o.kind='other_view' AND o.evidence_mode=:mode")
                sql_args["mode"] = cat
            tags = "'[]'"
        else:
            table = "memories a"
            prefix, layer, stamp = "a", "memory", "a.observed_at"
            conditions.append(
                "a.status='active' AND (a.expires_at='' OR a.expires_at>=:today)"
                " AND (a.import_until=0 OR a.import_until>strftime('%s','now')+0)"
            )
            conditions.append(f"""EXISTS(SELECT 1 FROM json_each(a.evidence_ids)) AND NOT EXISTS (
                SELECT 1 FROM json_each(a.evidence_ids) j LEFT JOIN episodes e ON e.id=j.value
                WHERE j.type<>'integer' OR e.id IS NULL OR NOT ({SAME}))""")
            if cat == "ordinary":
                conditions.append("a.is_core=0")
            tags = "a.tags"
        if cat == "core":
            conditions.append(f"{prefix}.is_core=1")
        if opts["q"]:
            conditions.append(
                f"(instr(lower({prefix}.subject),lower(:q)) OR instr(lower({prefix}.claim),lower(:q))"
                f" OR instr(lower({prefix}.narrative),lower(:q))"
                f" OR instr(lower({tags}),lower(:q)))"
            )
        if anchor:
            sql_args.update(
                focus=anchor["id"],
                evidence=encode(anchor["evidence_ids"]),
                topics=encode([anchor["subject"], *anchor.get("tags", [])]),
            )
            conditions.append(f"""({prefix}.id=:focus OR EXISTS (
                SELECT 1 FROM json_each({prefix}.evidence_ids)
                WHERE value IN (SELECT value FROM json_each(:evidence)))
                OR lower({prefix}.subject) IN (SELECT lower(value) FROM json_each(:topics))
                OR EXISTS (SELECT 1 FROM json_each({tags})
                   WHERE lower(value) IN (SELECT lower(value) FROM json_each(:topics))))""")
        parts.append(
            f"SELECT '{layer}' AS layer,{prefix}.id AS id,{stamp} AS stamp FROM {table} WHERE "
            + " AND ".join(conditions)
        )
    return " UNION ALL ".join(parts), sql_args


def _read_page(store, opts, impressions):
    target = None
    if opts["ref"]:
        refs = store.evidence([opts["ref"]], identity_only=True)
        if not refs:
            return [], {}, 0
        target = boundary(refs[0])
    anchor = None
    if opts["focus"]:
        layer, _, mid = opts["focus"].partition(":")
        if layer not in ("view", "memory") or opts["category"] != "all" or opts["q"]:
            return [], {}, 0
        if layer == "view":
            if not impressions:
                return [], {}, 0
            anchor = store.opinion(mid)
        else:
            anchor = store.memory(mid)
        if (
            not anchor
            or anchor["status"] != "active"
            or (layer == "memory" and expired(anchor))
        ):
            return [], {}, 0
        refs = store.evidence(anchor["evidence_ids"], identity_only=True)
        if not refs or any(boundary(r) != boundary(refs[0]) for r in refs):
            return [], {}, 0
        if target and target != boundary(refs[0]):
            return [], {}, 0
        target = boundary(refs[0])
        if layer == "memory" and boundary(anchor) != target:
            return [], {}, 0
    sql, args = _select(opts, target, impressions, anchor)
    if not sql:
        return [], {}, 0
    if (
        anchor
        and not store.db.execute(
            f"SELECT id FROM ({sql}) WHERE id=:focus", args
        ).fetchone()
    ):
        return [], {}, 0
    if anchor:
        opts["focus_label"] = anchor["subject"]
    priority = "(id=:focus) DESC," if anchor else ""
    rows = store.db.execute(
        f"SELECT layer,id FROM ({sql}) ORDER BY {priority}stamp DESC, layer,id",
        args,
    ).fetchall()
    counts = defaultdict(int)
    for row in rows:
        counts[row["layer"]] += 1
    pages = {}
    for layer, table in (("memory", "memories"), ("view", "opinions")):
        ids = [r["id"] for r in rows if r["layer"] == layer]
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            if not chunk:
                continue
            marks = ",".join("?" for _ in chunk)
            for row in store.db.execute(
                f"SELECT * FROM {table} WHERE id IN ({marks})", chunk
            ):
                pages[layer, row["id"]] = (
                    store._opinion_row(row) if layer == "view" else unpack(row)
                )
    return (
        [(r["layer"], pages.get(tuple(r), {"id": r["id"]})) for r in rows],
        counts,
        0,
    )


def _project(store, rows, opaque):
    nodes = {}
    links = {}
    themes = defaultdict(list)
    selected = {}
    previous = defaultdict(set)
    history_by_key = {}
    # A large import generally has neither revisions nor stale sources. Read
    # these sparse tables per chunk, not twice per individual memory.
    for layer, table, column in (
        ("memory", "memory_history", "memory_id"), ("view", "versions", "opinion_id")
    ):
        ids = [item["id"] for kind, item in rows if kind == layer]
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            for mid, version, claim in store.db.execute(
                f"""SELECT h.{column},h.version_no,coalesce(
                  nullif(json_extract(h.snapshot,'$.narrative'),''),json_extract(h.snapshot,'$.claim'))
                FROM {table} h JOIN (
                  SELECT {column},MAX(version_no) AS latest FROM {table}
                  WHERE {column} IN ({marks}) GROUP BY {column}
                ) v ON h.{column}=v.{column} AND h.version_no=v.latest""", chunk
            ):
                history_by_key[f"{layer}:{mid}"] = (version, claim)
            if layer == "memory":
                for mid, eid in store.db.execute(
                    f"""SELECT memory_id,episode_id FROM memory_sources
                    WHERE is_current=0 AND memory_id IN ({marks})""", chunk
                ):
                    previous[f"memory:{mid}"].add(eid)
    for layer, item in rows:
        key = f"{layer}:{item['id']}"
        if layer == "source":
            selected[key] = [item["id"]]
            continue
        sources = sorted(set(item["evidence_ids"]))
        if layer == "view" and key in history_by_key:
            previous[key].update(store.suppressed_sources(item))
        selected[key] = sources

    ids = sorted({eid for src in selected.values() for eid in src})
    if not ids:
        return [], []
    episodes = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        episodes.update(
            {
                r["id"]: dict(r)
                for r in store.db.execute(
                    f"""SELECT id,persona_id,persona_name,platform,bot_id,user_id,audience_key,session_id,cid,
                   scope,role,speaker_id,speaker_name,turn_key,created_at,source,substr(content,1,320) AS excerpt
                   FROM episodes WHERE id IN ({marks}) ORDER BY id""",
                    chunk,
                )
            }
        )

    def edge(left, right, kind):
        if left != right:
            links[left, right] = {"source": left, "target": right, "type": kind}

    turns = defaultdict(lambda: defaultdict(list))
    scope_ids = {}
    scope_refs = {}
    last_speaker = {}
    person_profiles = defaultdict(
        lambda: {
            "sources": set(),
            "records": set(),
            "topics": set(),
            "sessions": set(),
            "scope_refs": set(),
            "quote_ids": set(),
            "highlights": {},
            "quotes": [],
            "last_seen": 0.0,
            "name_id": 0,
            "name": "对话方",
            "tail": "",
        }
    )
    for layer, item in rows:
        key = f"{layer}:{item['id']}"
        sources = selected[key]
        if not sources or not all(i in episodes for i in sources):
            continue
        last = episodes[sources[-1]]
        owner = boundary(last)
        if (layer == "memory" and owner != boundary(item)) or any(
            boundary(episodes[i]) != owner for i in sources
        ):
            continue
        if owner not in scope_ids:
            scope_ids[owner] = opaque("graph", encode(owner))
            scope_refs[owner] = int(
                store.db.execute(
                    "SELECT MIN(id) FROM episodes WHERE "
                    + " AND ".join(f"{field}=?" for field in SCOPE),
                    owner,
                ).fetchone()[0]
                or 0
            )
        scope = scope_ids[owner]
        info = {
            "scope": scope,
            "persona": last["persona_name"] or last["persona_id"],
            "channel": "群聊" if last["scope"] == "group" else "私聊",
        }
        if layer != "source":
            history = history_by_key.get(key)
            nodes[key] = {
                "revision": history[0] + 1 if history else 1,
                "prior_claim": history[1]
                if history and history[1] != (item.get("narrative") or item["claim"])
                else "",
                **info,
                "id": key,
                "type": layer,
                "kind": item["kind"],
                "mode": item.get("evidence_mode", ""),
                "label": item["subject"],
                "text": item.get("narrative") or item["claim"],
                "imported": bool(item.get("import_mode")),
                "reason": item["reason"],
                "importance": item.get("importance", item["confidence"]),
                "core": item["is_core"],
                "policy": item["core_policy"],
                "confidence": item["confidence"],
                "evidence_ids": sources,
                "source_count": len(item["evidence_ids"]),
                "updated_at": item["updated_at"],
                "created_at": item.get("created_at", 0),
                "observed_at": item.get("observed_at", 0),
                "last_accessed_at": item.get("last_accessed_at", 0),
                "access_count": item.get("access_count", 0),
                "origin": item["origin"],
                "date": item.get("event_date", ""),
                "state": item.get("state", ""),
            }
            for label in dict.fromkeys([item["subject"], *item.get("tags", [])]):
                topic = label.strip().casefold()
                if topic:
                    themes[scope, topic].append((key, label))
        for eid in sources:
            episode = episodes[eid]
            imported = episode["role"] == "import"
            if imported and not episode["user_id"]:
                # A group-wide note has no individual speaker.
                continue
            sid = f"source:{eid}"
            if layer != "source" and not imported:
                relation = "evidence"
                if eid in previous.get(key, ()):
                    relation = "previous"
                elif item.get("evidence_mode") == "inferred":
                    relation = "inference"
                elif layer == "view" and (item["evidence_mode"] == "self_reflection"):
                    relation = "reflection"
                edge(key, sid, relation)
            bot = episode["role"] == "assistant"
            speaker = (
                (info["persona"] or "她")
                if bot
                else (episode["speaker_name"] or "对方")
            )
            if bot and speaker in ("default", "bot"):
                speaker = "她"
            if not imported and sid not in nodes:
                nodes[sid] = {
                    **info,
                    "id": sid,
                    "type": "source",
                    "speaker": speaker,
                    "label": f"{speaker} · #{eid}",
                    "text": episode["excerpt"],
                    "created_at": episode["created_at"],
                    "role": episode["role"],
                    "episode_id": eid,
                    "origin": episode.get("source", "astrbot"),
                }
            if not bot:
                pid = "person:" + opaque(
                    "speaker",
                    encode(
                        [
                            episode["persona_id"],
                            episode["platform"],
                            episode["bot_id"],
                            episode["user_id"] if imported else episode["speaker_id"],
                        ]
                    ),
                )
                profile = person_profiles[pid]
                if not imported:
                    profile["sources"].add(eid)
                profile["sessions"].add(info["scope"])
                profile["scope_refs"].add(scope_refs[owner])
                profile["last_seen"] = max(profile["last_seen"], episode["created_at"])
                name_rank = -eid if imported else eid
                if not profile["name_id"] or name_rank >= profile["name_id"]:
                    profile["name_id"] = name_rank
                    profile["name"] = episode["speaker_name"] or speaker
                    profile["tail"] = str(episode["user_id"])[-4:]
                if not imported and eid not in profile["quote_ids"]:
                    profile["quote_ids"].add(eid)
                    profile["quotes"].append(
                        {
                            "id": eid,
                            "text": episode["excerpt"],
                            "created_at": episode["created_at"],
                            "origin": episode.get("source", "astrbot"),
                            "persona": info["persona"],
                            "channel": info["channel"],
                        }
                    )
                if layer in ("memory", "view"):
                    profile["records"].add(key)
                    profile["topics"].add(item["subject"])
                    profile["highlights"][key] = {
                        "id": key,
                        "type": layer,
                        "kind": item["kind"],
                        "subject": item["subject"],
                        "claim": item.get("narrative") or item["claim"],
                        "confidence": item["confidence"],
                        "mode": item.get("evidence_mode", ""),
                        "updated_at": item["updated_at"],
                        "persona": info["persona"],
                        "channel": info["channel"],
                    }
                    if layer == "view":
                        edge(key, pid, "about_person")
                person_node = {
                    **info,
                    "id": pid,
                    "type": "person",
                    "label": speaker,
                    "role": episode["role"],
                    "tail": str(episode["user_id"])[-4:],
                    "ref": scope_refs[owner],
                }
                if pid not in last_speaker or name_rank >= last_speaker[pid]:
                    last_speaker[pid] = name_rank
                    nodes[pid] = person_node
                if imported:
                    edge(key, pid, "import_owner")
                else:
                    edge(sid, pid, "speaker")
            if episode["turn_key"]:
                slot = scope, episode["turn_key"]
                if sid not in turns[slot][episode["role"]]:
                    turns[slot][episode["role"]].append(sid)

    for pid, profile in person_profiles.items():
        person_node = nodes[pid]
        person_node.update(
            evidence_ids=sorted(profile["sources"])[-48:],
            source_count=len(profile["sources"]),
            interaction_count=len(profile["sources"]),
            conversation_count=len(profile["sessions"]),
            related_count=len(profile["records"]),
            topics=sorted(profile["topics"])[:16],
            highlights=sorted(
                profile["highlights"].values(),
                key=lambda record: record["updated_at"],
                reverse=True,
            )[:16],
            quotes=sorted(
                profile["quotes"],
                key=lambda quote: quote["created_at"],
                reverse=True,
            )[:16],
            last_seen=profile["last_seen"],
            text=(
                f"图中关联到 {len(profile['sources'])} 条原话，分布在 {len(profile['sessions'])} 个会话；"
                f"共 {len(profile['records'])} 条相关记忆与印象。"
                + (
                    "涉及：" + "、".join(sorted(profile["topics"])[:8])
                    if profile["topics"]
                    else ""
                )
            ),
            label=profile["name"],
            tail=profile["tail"],
            person_ref=min(profile["scope_refs"], default=person_node.get("ref", 0)),
        )

    for pair in turns.values():
        if len(pair["user"]) == 1:
            for reply in pair["assistant"]:
                edge(pair["user"][0], reply, "reply")

    # A shared hub represents a common topic or source without quadratic cliques.
    for (scope, topic), participants in themes.items():
        members = dict(participants)
        if len(members) < 2:
            continue
        tid = "topic:" + opaque("topic", encode([scope, topic]))
        nodes[tid] = {
            "id": tid,
            "type": "topic",
            "scope": scope,
            "label": participants[0][1],
        }
        for member in members:
            edge(member, tid, "topic")
    return list(nodes.values()), list(links.values())


def link_companion_graph(store, result, opaque, query=None):
    """Add a provenance-backed companion hub to the currently visible graph.

    Only completed companion turns from scopes already represented by the
    filtered graph are eligible. This lets the hub show actual interactions
    before nightly consolidation, while preserving persona, user, session and
    conversation boundaries.
    """
    if not result.get("ok"):
        return {}

    query = query or {}
    nodes = result.setdefault("nodes", [])
    edges = result.setdefault("edges", [])
    by_id = {node["id"]: node for node in nodes}
    hub_id = "companion:autonomous_companion"
    hub = by_id.get(hub_id)
    if hub is None:
        hub = {
            "id": hub_id,
            "type": "companion",
            "label": "我只在乎你",
            "persona": "插件联动",
            "integration_enabled": True,
        }
        nodes.append(hub)
        by_id[hub_id] = hub

    # Index existing paths once instead of rescanning the entire graph for
    # every turn. Indexes only contain nodes from the already-filtered result.
    edge_keys = set()
    topics_by_record = defaultdict(list)
    speakers = defaultdict(list)
    records_by_source = defaultdict(list)

    def index_edge(source, target, kind):
        edge_keys.add((source, target, kind))
        if kind == "topic":
            if target.startswith("topic:"):
                topics_by_record[source].append(target)
            if source.startswith("topic:"):
                topics_by_record[target].append(source)
        elif kind == "speaker":
            speakers[source].append(target)
            speakers[target].append(source)

    for edge in edges:
        index_edge(edge["source"], edge["target"], edge["type"])

    def add_edge(source, target, kind):
        if source == target or source not in by_id or target not in by_id:
            return
        if (source, target, kind) not in edge_keys:
            index_edge(source, target, kind)
            edges.append({"source": source, "target": target, "type": kind})

    # Derive exact scopes from sources the current graph is already allowed to
    # show. A companion session elsewhere can never leak into a filtered graph.
    evidence_ids = set()
    for node in nodes:
        if node["id"] == hub_id:
            continue
        if node.get("type") == "source":
            try:
                evidence_ids.add(int(node.get("episode_id")))
            except (TypeError, ValueError):
                continue
        elif node.get("type") in {"memory", "view"}:
            for eid in node.get("evidence_ids", ()):
                if str(eid).isdigit():
                    evidence_ids.add(int(eid))
                    records_by_source[int(eid)].append(node["id"])
    identities = store.evidence(sorted(evidence_ids), identity_only=True)
    scopes = sorted({boundary(row) for row in identities})
    if not scopes:
        try:
            selected_ref = int(query.get("ref") or 0)
        except (TypeError, ValueError):
            selected_ref = 0
        if selected_ref > 0:
            selected_identity = store.evidence([selected_ref], identity_only=True)
            scopes = sorted({boundary(row) for row in selected_identity})

    companion_sources = {
        node["id"]: node
        for node in nodes
        if node.get("type") == "source"
        and node.get("origin") == "autonomous_companion"
    }
    selected_turns = []
    category = str(query.get("category") or "all")
    if (
        scopes
        and not str(query.get("q") or "").strip()
        and not str(query.get("focus") or "").strip()
        and category == "all"
    ):
        group_fields = ",".join(
            [*SCOPE, "CASE WHEN turn_key<>'' THEN turn_key ELSE CAST(id AS TEXT) END"]
        )
        turn_ids = []
        with store._lock:
            for start in range(0, len(scopes), 80):
                chunk = scopes[start : start + 80]
                scope_sql = " OR ".join(
                    "(" + " AND ".join(f"{field}=?" for field in SCOPE) + ")"
                    for _ in chunk
                )
                params = [value for scope in chunk for value in scope]
                turn_ids.extend(
                    int(row[0])
                    for row in store.db.execute(
                        f"""SELECT MAX(id) FROM episodes
                        WHERE source='autonomous_companion' AND role='assistant'
                          AND ({scope_sql})
                        GROUP BY {group_fields}
                        ORDER BY MAX(id) DESC LIMIT 160""",
                        params,
                    )
                )
        turn_ids = sorted(set(turn_ids), reverse=True)[:160]
        turns = store.evidence(turn_ids)

        per_scope = defaultdict(int)
        for episode in sorted(turns, key=lambda row: row["id"], reverse=True):
            scope = boundary(episode)
            if per_scope[scope] >= 2:
                continue
            paired = store.paired_reply(episode["id"])
            if paired:
                full_pair = store.evidence([paired["id"]])
                paired = full_pair[0] if full_pair else paired
            selected_turns.append((episode, paired, scope))
            per_scope[scope] += 1
            if len(selected_turns) >= 24:
                break

    def source_node(episode, scope):
        sid = f"source:{episode['id']}"
        if sid in by_id:
            return sid
        ref = opaque("graph", encode(scope))
        node = {
            "id": sid,
            "type": "source",
            "episode_id": episode["id"],
            "role": episode["role"],
            "speaker": (
                episode.get("persona_name") or episode.get("persona_id") or "她"
                if episode["role"] == "assistant"
                else episode.get("speaker_name") or "对话方"
            ),
            "label": f"{episode.get('speaker_name') or ('她' if episode['role'] == 'assistant' else '对话方')} · #{episode['id']}",
            "text": str(episode.get("content") or "")[:320],
            "created_at": episode.get("created_at", 0),
            "origin": episode.get("source", "astrbot"),
            "scope": ref,
            "persona": episode.get("persona_name") or episode.get("persona_id") or "default",
            "channel": "群聊" if episode.get("scope") == "group" else "私聊",
        }
        nodes.append(node)
        by_id[sid] = node
        return sid

    # Even legacy companion-origin turns already present as graph evidence get
    # a first-class edge. New turns are then attached to their exact reply and
    # the user/person and records that cite either half of that turn.
    for sid, node in companion_sources.items():
        add_edge(hub_id, sid, "companion")

    people = set()
    linked_records = set()
    linked_topics = set()
    turn_count = 0
    for episode, paired, scope in selected_turns:
        companion_id = source_node(episode, scope)
        companion_sources[companion_id] = by_id[companion_id]
        add_edge(hub_id, companion_id, "companion")
        turn_count += 1
        evidence_for_turn = {int(episode["id"])}

        if paired:
            paired_id = source_node(paired, scope)
            evidence_for_turn.add(int(paired["id"]))
            add_edge(hub_id, paired_id, "companion_turn")
            add_edge(paired_id, companion_id, "reply")
            if paired.get("speaker_id"):
                person_id = "person:" + opaque(
                    "speaker",
                    encode(
                        [
                            paired.get("persona_id", ""),
                            paired.get("platform", ""),
                            paired.get("bot_id", ""),
                            paired["speaker_id"],
                        ]
                    ),
                )
                people.add(person_id)
                if person_id not in by_id:
                    with store._lock:
                        ref_row = store.db.execute(
                            "SELECT MIN(id) FROM episodes WHERE "
                            + " AND ".join(f"{field}=?" for field in SCOPE),
                            scope,
                        ).fetchone()
                    ref = int(ref_row[0] or 0)
                    person = {
                        "id": person_id,
                        "type": "person",
                        "scope": opaque("graph", encode(scope)),
                        "persona": paired.get("persona_name") or paired.get("persona_id") or "default",
                        "channel": "群聊" if paired.get("scope") == "group" else "私聊",
                        "label": paired.get("speaker_name") or "对话方",
                        "tail": str(paired.get("user_id") or "")[-4:],
                        "ref": ref,
                        "person_ref": ref,
                        "evidence_ids": [int(paired["id"])],
                        "source_count": 1,
                        "interaction_count": 1,
                        "conversation_count": 1,
                        "related_count": 0,
                        "highlights": [],
                        "quotes": [
                            {
                                "id": int(paired["id"]),
                                "text": str(paired.get("content") or "")[:320],
                                "created_at": paired.get("created_at", 0),
                                "origin": paired.get("source", "astrbot"),
                                "persona": paired.get("persona_name") or paired.get("persona_id") or "default",
                                "channel": "群聊" if paired.get("scope") == "group" else "私聊",
                            }
                        ],
                        "last_seen": paired.get("created_at", 0),
                        "text": "图中关联到 1 条原话；这位对话方参与了「我只在乎你」记录的真实互动。",
                    }
                    nodes.append(person)
                    by_id[person_id] = person
                else:
                    person = by_id[person_id]
                    person_sources = list(person.get("evidence_ids") or [])
                    if int(paired["id"]) not in person_sources:
                        person_sources.append(int(paired["id"]))
                        person["evidence_ids"] = person_sources[-48:]
                        person["source_count"] = int(person.get("source_count") or 0) + 1
                        person["interaction_count"] = int(person.get("interaction_count") or 0) + 1
                        quote = {
                            "id": int(paired["id"]),
                            "text": str(paired.get("content") or "")[:320],
                            "created_at": paired.get("created_at", 0),
                            "origin": paired.get("source", "astrbot"),
                            "persona": paired.get("persona_name") or paired.get("persona_id") or "default",
                            "channel": "群聊" if paired.get("scope") == "group" else "私聊",
                        }
                        person["quotes"] = sorted(
                            [*(person.get("quotes") or []), quote],
                            key=lambda item: item.get("created_at", 0),
                            reverse=True,
                        )[:16]
                        person["last_seen"] = max(
                            float(person.get("last_seen") or 0),
                            float(paired.get("created_at") or 0),
                        )
                        person["text"] = (
                            f"图中关联到 {person['source_count']} 条原话；"
                            f"她从这些互动中整理出 {person.get('related_count', 0)} 条相关记忆与印象。"
                        )
                add_edge(hub_id, person_id, "companion_person")
                add_edge(paired_id, person_id, "speaker")

        for eid in sorted(evidence_for_turn):
            for record_id in records_by_source.get(eid, ()):
                if record_id in linked_records:
                    continue
                linked_records.add(record_id)
                add_edge(
                    hub_id,
                    record_id,
                    "companion_view" if by_id[record_id]["type"] == "view" else "companion_memory",
                )
                for other in topics_by_record.get(record_id, ()):
                    linked_topics.add(other)
                    add_edge(hub_id, other, "companion_topic")

    # In the unfiltered raw view the reply/person edges already exist. Reuse
    # those exact paths so the companion hub remains connected in every view.
    for reply_edge in list(edges):
        if reply_edge.get("type") != "reply":
            continue
        left, right = reply_edge.get("source"), reply_edge.get("target")
        companion_id = left if left in companion_sources else right if right in companion_sources else ""
        if not companion_id:
            continue
        other_id = right if companion_id == left else left
        other = by_id.get(other_id, {})
        if other.get("type") != "source" or other.get("role") != "user":
            continue
        add_edge(hub_id, other_id, "companion_turn")
        for person_id in speakers.get(other_id, ()):
            if person_id in by_id and by_id[person_id].get("type") == "person":
                people.add(person_id)
                add_edge(hub_id, person_id, "companion_person")

    linked_source_ids = set(companion_sources)
    people.update(
        edge["target"]
        for edge in edges
        if edge.get("source") == hub_id
        and edge.get("type") == "companion_person"
    )
    linked_records.update(
        edge["target"]
        for edge in edges
        if edge.get("source") == hub_id
        and edge.get("type") in {"companion_memory", "companion_view"}
    )
    linked_topics.update(
        edge["target"]
        for edge in edges
        if edge.get("source") == hub_id
        and edge.get("type") == "companion_topic"
    )
    linked_episode_ids = {
        int(node["episode_id"])
        for node in companion_sources.values()
        if str(node.get("episode_id", "")).isdigit()
    }
    interaction_keys = set()
    if linked_episode_ids:
        for episode in store.evidence(sorted(linked_episode_ids)):
            if episode.get("role") == "assistant":
                interaction_keys.add(
                    (boundary(episode), episode.get("turn_key") or episode["id"])
                )
    interaction_keys.update(
        (scope, episode.get("turn_key") or episode["id"])
        for episode, _paired, scope in selected_turns
    )
    counts = {
        "linked_sources": len(linked_source_ids),
        "linked_interactions": len(interaction_keys),
        "linked_people": len(people),
        "linked_records": len(linked_records),
        "linked_topics": len(linked_topics),
        "linked_nodes": sum(
            edge.get("source") == hub_id or edge.get("target") == hub_id
            for edge in edges
        ),
    }
    hub.update(counts)
    if counts["linked_nodes"]:
        hub["text"] = (
            f"在当前图谱范围内，接入了 {counts['linked_interactions']} 轮真实互动、"
            f"{counts['linked_people']} 位对话方、{counts['linked_records']} 条有原话依据的记忆或印象，"
            f"以及 {counts['linked_topics']} 个关联话题。每条连线都能回到对应原话。"
        )
    else:
        hub["text"] = (
            "两个插件已启用。当前图谱筛选范围内还没有可连入的伴侣互动；"
            "有互动原话进入记忆图谱后，这里会连到对应对话方与有依据的记忆、印象。"
        )

    result["counts"]["sources"] = sum(
        node.get("type") == "source" for node in nodes
    )
    result["counts"]["people"] = sum(
        node.get("type") == "person" for node in nodes
    )
    result["counts"]["sessions"] = len(
        {node.get("scope") for node in nodes if node.get("scope")}
    )
    return counts


def graph_page(store, query, opaque):
    """Project the complete filtered graph on a consistent ledger read.

    Args:
        store: The active plugin ledger.
        query: Admin view filters; a selected scope always narrows the result.
        opaque: Instance-local pseudonymization function for graph identities.

    Returns:
        A JSON-ready graph with typed relationships and full-scope counts.
    """
    opts = {
        k: str(query.get(k) or "").strip()
        for k in ("persona", "category", "ref", "offset", "q", "focus")
    }
    opts["category"] = opts["category"] or "all"
    if (
        opts["category"] not in CATEGORIES
        or len(opts["persona"]) > 256
        or len(opts["focus"]) > 90
    ):
        return {"ok": False, "message": "图谱筛选条件无效"}
    for key in ("ref", "offset"):
        raw = opts[key] or "0"
        if not re.fullmatch("[0-9]{1,18}", raw):
            return {"ok": False, "message": "会话或分页编号无效"}
        opts[key] = int(raw)
    opts["q"] = opts["q"][:100]
    with store._lock:
        impressions = store.get_setting("impressions", True)
        rows, counts, offset = _read_page(store, opts, impressions)
        if opts["category"] == "all" and rows and set(counts) == {"source"}:
            opts["category"] = "raw"
        nodes, edges = _project(store, rows, opaque)
    people_total = sum(n["type"] == "person" for n in nodes)
    source_count = sum(n["type"] == "source" for n in nodes)
    total = sum(counts.values())
    return {
        "ok": True,
        "nodes": nodes,
        "edges": edges,
        "category": opts["category"],
        "counts": {
            "memories": counts.get("memory", 0),
            "views": counts.get("view", 0),
            "sources": source_count,
            "sessions": len({node["scope"] for node in nodes}),
            "people": people_total,
        },
        "total": total,
        "offset": offset,
        "limit": total,
        "has_next": False,
        "focus": opts["focus"],
        "focus_label": opts.get("focus_label", ""),
        "impressions": impressions,
    }
