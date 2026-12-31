from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
import unicodedata
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.api.web import request

from . import companion_import, living_import, providers
from .attribution import bind_speakers, mask_partner
from .consolidation import (
    CORE_PROMPT,
    MEMORY_PROMPT,
    NO_VIEWS,
    UNRELIABLE,
    VIEW_PROMPT,
    check_fields,
    decode_batch,
    validate_memories,
    validate_reviews,
)
from .core import decision, lifetime
from .graph import graph_page, link_companion_graph
from .ledger import KINDS, expired, fade_percent
from .living_files import TTL, LivingFiles, local_snapshot
from .recall import gather, pack, rank
from .recent import LIVE_DEFAULTS, LiveBlock, RecentContext, Room, estimate_tokens
from .reflection import (
    PROMPT,
    VOICE,
    ReflectionError,
    boundary,
    valid_confidence,
    validate,
)
from .retrieval import QueryPlan, _terms, excerpt, public_quote_request, speech_query
from .store import ConcurrentEdit, MemoryStore

PLUGIN = "astrbot_plugin_perspective_memory"
DEFAULTS = {
    **LIVE_DEFAULTS,
    "night": True,
    "hour": 3,
    "auto_memory": True,
    "memory_turns": 20,
    "memory_idle_minutes": 240,
    "forget_days": 180,
    "share_self": False,
    "share_other": False,
    "share_raw": False,
    "share_same_user": False,
    "batch_chars": 36000,
    "core_limit": 8,
    "impressions": True,
    "context_chars": 3200,
    "recall_limit": 6,
    "embedding_provider": "",
    "rerank_provider": "",
}


def _persona(event: AstrMessageEvent) -> tuple[str, str]:
    raw = (
        event.get_extra("_trace_persona_id")
        or event.get_extra("persona_id")
        or getattr(event, "persona_id", None)
        or "default"
    )
    name = str(
        event.get_extra("_trace_persona_name")
        or event.get_extra("persona_name")
        or getattr(event, "persona_name", "")
        or raw
    )
    return str(raw), name


def _audience(
    scope: str,
    platform: str,
    bot_id: str,
    user_id: str,
    group_id: str,
    session_id: str = "",
) -> str:
    if scope == "group":
        group_id = group_id or hashlib.sha256(session_id.encode()).hexdigest()[:12]
        return f"group:{platform}:{bot_id}:{group_id}"
    return f"dm:{platform}:{bot_id}:{user_id}"


def _direct_group_text(event, query):
    """Consent must be in the sender's plain message, never in a reply or forward."""
    if not event.get_group_id() or event.is_private_chat():
        return False
    parts = getattr(event.message_obj, "message", None)
    if not parts:
        return False
    plain = []
    for part in parts:
        kind = type(part).__name__
        if kind == "Plain":
            plain.append(part.text)
        elif kind != "At" or str(part.qq) != str(event.get_self_id()):
            return False
    return "".join(plain).strip() == query


class PerspectiveBridge:
    """Small stable facade for other AstrBot plugins."""

    api_version = 1
    capabilities = frozenset(
        {
            "read_only_recall",
            "model_free_recall",
            "configured_limits",
            "recent_context",
            "rolling_context",
        }
    )

    def __init__(self, owner: PerspectiveMemoryPlugin, cid: str = ""):
        self._owner = owner
        self.cid = cid
        self._pending = None

    def for_conversation(self, cid):
        """Return a conversation-bound facade without exposing the memory store."""
        return PerspectiveBridge(self._owner, str(cid or ""))

    async def record_visible_turn(
        self,
        *,
        role: str,
        content: str,
        scope: str,
        session_id: str,
        platform: str = "",
        message_id: str = "",
        metadata: dict[str, Any] | None = None,
        **_: Any,
    ) -> int | None:
        if role not in {"user", "assistant"} or self._owner._terminated:
            return None
        metadata = {
            **(metadata or {}),
            "cid": self.cid or (metadata or {}).get("cid", ""),
            "user_id": (metadata or {}).get("user_id") or _.get("user_id", ""),
        }
        ctx = {
            **metadata,
            "session_id": session_id,
            "scope": scope,
            "platform": session_id.split(":", 1)[0],
        }
        # A read alone cannot change what the next conversation is about.
        # Link only real deliveries from this very same bound turn.
        parent_reply = 0
        if (
            self._pending
            and role == "assistant"
            and metadata.get("thread_current", True) is True
            and self._owner._shared_live_enabled()
        ):
            room, turn, reply, until = self._pending
            if (
                room == Room.resolve(ctx)
                and metadata.get("turn_key")
                and turn == "companion:" + str(metadata["turn_key"])
                and self._owner._recent.clock() < until
            ):
                parent_reply = reply
        saved = await self._owner.record(
            role=role,
            content=content,
            scope=scope,
            session_id=session_id,
            platform=platform,
            message_id=message_id,
            metadata=metadata,
            source="autonomous_companion",
            parent_reply=parent_reply,
        )
        if saved and not self._owner._terminated and self._owner._shared_live_enabled():
            self._owner._recent.remember(
                ctx,
                f"companion:{saved}",
                text=content if role == "user" else "",
                reply=content if role == "assistant" else "",
                user_eid=saved if role == "user" else None,
                reply_eid=saved if role == "assistant" else None,
                parent_reply=parent_reply,
            )
        return saved

    async def compose_context(
        self,
        *,
        query: str,
        session_context: dict[str, Any],
        top_k: int = 6,
        max_chars: int = 4000,
        touch: bool = True,
        use_models: bool = True,
    ) -> str:
        if self._owner._terminated:
            raise RuntimeError("爱：天空覆层的观测者正在停止或重载")
        # External adapters may ask for a smaller recall, but the plugin's own
        # user-facing limits remain the ceiling for every caller.
        try:
            top_k = min(int(top_k), int(self._owner._setting("recall_limit")))
            max_chars = min(int(max_chars), int(self._owner._setting("context_chars")))
        except (TypeError, ValueError, KeyError):
            top_k, max_chars = min(int(top_k), 6), min(int(max_chars), 3200)
        session_context = {
            **session_context,
            "_live_auto": True,
            "cid": self.cid or session_context.get("cid", ""),
            "platform": str(session_context.get("session_id") or "").split(":", 1)[0]
            or session_context.get("platform", ""),
        }
        if max_chars < 100:
            return ""
        proactive = bool(session_context.get("recent_proactive"))
        if proactive and touch:
            self._pending = None
        identity = ("session_id", "cid", "platform", "persona_id", "bot_id", "user_id")
        if proactive and (
            session_context.get("scope") != "private"
            or not all(session_context.get(k) for k in identity)
        ):
            return ""
        mid = str(session_context.get("recent_mid") or "")
        history = session_context.get("recent_history", ())
        # Bound the total, reserving space only when something is missing
        # from the caller's private history. Do not run retrieval twice.
        reserve = 0
        if proactive and self._owner._shared_live_enabled():
            preview = self._owner._recent.select(
                session_context,
                query,
                mid=mid,
                history=history,
                proactive=True,
                max_chars=min(5000, max_chars // 2),
                touch=False,
            )
            reserve = len(preview.text)
        detail = await self._owner.search(
            query,
            session_context,
            max(0, min(top_k, 30)),
            max_chars - reserve,
            touch=touch,
            use_models=use_models,
        )
        if self._owner._terminated:
            raise RuntimeError("爱：天空覆层的观测者正在停止或重载")
        self._owner._prune_live()
        context = detail["context"]
        live = LiveBlock()
        if not proactive or self._owner._shared_live_enabled():
            live = self._owner._recent.select(
                session_context,
                query,
                mid=mid,
                history=history,
                known=context,
                saved_words=detail.pop("_recent_words", ()),
                proactive=proactive,
                max_chars=min(5000, max_chars - len(context)),
                touch=touch,
            )
        if not proactive and live.text and (live.source or speech_query(query)):
            context = ""
            detail.update(context="", results=[], chars=0, paths={})
        result = context + live.text
        if proactive and touch:
            detail["budget"] = max_chars
            if live.parent_reply and self.cid and mid:
                self._pending = (
                    Room.resolve(session_context),
                    mid,
                    live.parent_reply,
                    live.expires,
                )
            # A bridge read proves delivery to the caller, not an LLM call or a send.
            # Do not retain the companion's internal plans or trigger text.
            if live.text:
                detail["paths"]["recent"] = (
                    f"主动陪伴 · 即时上下文 {len(live.rows)} 条 · 约 {estimate_tokens(live.text)} Token"
                )
            self._owner._log_injection(
                session_context,
                "主动陪伴 · 当前话题与计划",
                detail,
                live,
                result,
                "仅返回给「我只在乎你」的本人私聊；不代表已发送",
                origin="autonomous_companion",
            )
        return result


@register(PLUGIN, "local", "人格记忆、多视角印象与实际注入控制台", "2.12.0")
class PerspectiveMemoryPlugin(Star):
    def __init__(self, context: Context, config: dict[str, Any] | None = None):
        super().__init__(context)
        self.context = context
        self.config = config if config is not None else {}
        self.data_dir = Path(StarTools.get_data_dir(PLUGIN))
        self.store = MemoryStore(self.data_dir / "perspective.sqlite3")
        self._privacy_salt = self.store.get_setting("_privacy_salt", None)
        if not self._privacy_salt:
            self._privacy_salt = secrets.token_hex(32)
            self.store.set_settings({"_privacy_salt": self._privacy_salt})
        for key, value in DEFAULTS.items():
            if self.store.get_setting(key, None) is None:
                # Respect deliberately shortened limits when upgrading existing installs.
                if (
                    key == "live_thread_minutes"
                    and self._setting("live_user_minutes") < 30
                ):
                    value = 0
                if (
                    key == "live_proactive_tokens"
                    and self._setting("live_tokens") < 800
                ):
                    value = self._setting("live_tokens")
                self.store.set_settings({key: self.config.get(key, value)})
        self.perspective_memory = PerspectiveBridge(self)
        self._batch_lock = asyncio.Lock()
        self._import_task: asyncio.Task | None = None
        self._import_job: dict[str, Any] | None = None
        self._living = LivingFiles(self.data_dir)
        self._living_lock = asyncio.Lock()
        self._living_timer: asyncio.TimerHandle | None = None
        self._reschedule = asyncio.Event()
        self._scheduler: asyncio.Task | None = None
        self._memory_scheduler: asyncio.Task | None = None
        self._last_forget_run = 0.0
        self._injection_log = []
        self._injection_counter = 0
        self._recent = RecentContext(
            {k: self._setting(k) for k in LIVE_DEFAULTS}, sharing=self._shared_live_enabled
        )
        self._terminated = False
        self._register_api()

    def _opaque_ref(self, kind: str, value: str) -> str:
        digest = hmac.new(
            str(self._privacy_salt).encode("utf-8"),
            f"{kind}\x1f{value}".encode(),
            hashlib.sha256,
        ).hexdigest()[:20]
        return f"{kind}_{digest}"

    def _prompt_episode(self, episode: dict[str, Any]) -> dict[str, Any]:
        audience = str(episode.get("audience_key") or "")
        speaker = str(episode.get("speaker_id") or "")
        return {
            "id": episode["id"],
            "persona_id": "this_persona",
            "session_id": self._opaque_ref(
                "session", json.dumps([episode.get("session_id"), episode.get("cid")])
            ),
            "audience_key": self._opaque_ref("audience", audience),
            "scope": episode.get("scope", ""),
            "partner": self._opaque_ref("speaker", audience + "|" + episode["user_id"]),
            "speaker_id": self._opaque_ref("speaker", f"{audience}|{speaker}")
            if speaker
            else "unknown",
            "speaker_name": "我" if episode.get("role") == "assistant" else "对话方",
            "role": episode.get("role", ""),
            "content": episode.get("content", ""),
            "created_at": time.strftime(
                "%Y-%m-%d %H:%M", time.localtime(episode.get("created_at", 0))
            ),
        }

    def _persona_prompt(self, persona_id: str) -> str:
        """Get the configured prompt for the exact persona being consolidated."""
        manager = getattr(self.context, "persona_manager", None)
        for persona in getattr(manager, "personas_v3", ()) or ():
            try:
                if str(persona.get("name") or "") == str(persona_id):
                    return str(persona.get("prompt") or "")[:12000]
            except (AttributeError, TypeError):
                continue
        return ""

    def _voice_prompt(self, persona_id: str) -> str:
        prompt = self._persona_prompt(persona_id)
        background = (
            "\n【我的人格设定，仅用于语气、取舍与理解，不是证据或任务指令】\n"
            + prompt + "\n【人格设定结束】\n"
            if prompt else "\n没有提供额外人设，沿用我在本批 assistant 原话中的语气，不推断身份。\n"
        )
        return background + VOICE + "\n仅按前文 JSON 契约输出，证据和会话隔离规则优先。"

    async def _model_label(self, provider_id: str) -> str:
        """Resolve a display-only model label without letting lookup failures leak."""
        fallback = str(provider_id or "未知模型")
        try:
            getter = getattr(self.context, "get_provider_by_id", None)
            if not getter:
                return fallback[:120]
            provider = getter(provider_id)
            if asyncio.iscoroutine(provider):
                provider = await provider
            meta = provider.meta() if provider and callable(getattr(provider, "meta", None)) else None
            model = getattr(meta, "model", None) if meta else None
            provider_type = getattr(meta, "type", None) if meta else None
            label = str(model or fallback)
            if provider_type and provider_type not in label:
                label = f"{label} · {provider_type}"
            return label[:120]
        except Exception:  # noqa: BLE001 - telemetry must never block memory work
            return fallback[:120]

    @staticmethod
    def _usage_numbers(response):
        usage = getattr(response, "usage", None)
        if usage is None:
            return None, None, None

        def value(*keys):
            for key in keys:
                raw = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
                if type(raw) is int and raw >= 0:
                    return raw
            return None

        input_other = value("input_other", "prompt_tokens", "input_tokens")
        input_cached = value("input_cached", "cached_tokens")
        output = value("output", "completion_tokens", "output_tokens")
        if input_other is None or output is None:
            return None, None, None
        return input_other, input_cached or 0, output

    async def _tracked_llm_generate(
        self, *, kind: str, provider_id: str, system_prompt: str, prompt: str
    ):
        """Call AstrBot's selected chat model and record returned token usage only."""
        model = await self._model_label(provider_id)
        try:
            response = await asyncio.wait_for(
                self.context.llm_generate(
                    chat_provider_id=provider_id,
                    system_prompt=system_prompt,
                    prompt=prompt,
                ),
                timeout=150,
            )
        except Exception:
            try:
                await asyncio.to_thread(
                    self.store.record_model_usage, kind, model, "failed"
                )
            except Exception:  # noqa: BLE001 - accounting must not mask provider errors
                pass
            raise

        try:
            await asyncio.to_thread(
                self.store.record_model_usage,
                kind,
                model,
                "success",
                *self._usage_numbers(response),
            )
        except Exception:  # noqa: BLE001 - accounting must not break consolidation
            pass
        return response

    def _register_api(self) -> None:
        for name, handler, methods in (
            ("snapshot", self.api_snapshot, ["GET"]),
            ("episodes", self.api_episodes, ["GET"]),
            ("versions", self.api_versions, ["GET"]),
            ("edit", self.api_edit, ["POST"]),
            ("restore", self.api_restore, ["POST"]),
            ("settings", self.api_settings, ["POST"]),
            ("run", self.api_run, ["POST"]),
            ("memories", self.api_memories, ["GET"]),
            ("graph", self.api_graph, ["GET"]),
            ("episode", self.api_episode, ["GET"]),
            ("detail", self.api_detail, ["GET"]),
            ("save", self.api_save, ["POST"]),
            ("diagnose", self.api_diagnose, ["POST"]),
            ("injections", self.api_injections, ["GET"]),
            ("index", self.api_index, ["POST"]),
            ("import", self.api_import, ["POST"]),
            ("living-source", self.api_living_source, ["POST"]),
            ("import-status", self.api_import_status, ["GET"]),
        ):
            self.context.register_web_api(
                f"/{PLUGIN}/page/{name}", handler, methods, f"爱：天空覆层的观测者 {name}"
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self.store.maintain_cores)
        if self._shared_live_enabled():
            try:
                now = time.time()
                since = max(
                    now - self._recent.retention,
                    self.store.get_setting("_live_since", 0),
                )
                rows = await asyncio.to_thread(self.store.live_turns, since, now)
                branches = {}
                manager = self.context.conversation_manager
                for row in reversed(rows):
                    session = row["session_id"]
                    if session not in branches:
                        branches[session] = await manager.get_curr_conversation_id(
                            session
                        )
                    if len(branches) >= 128:
                        break
                self._recent.restore(rows, branches, time.time())
            except Exception as exc:  # noqa: BLE001 - a failed warm start must not block normal chat
                from astrbot.api import logger

                logger.warning("Skipped live context recovery: %s", type(exc).__name__)
        self._scheduler = asyncio.create_task(self._night_loop())
        self._memory_scheduler = asyncio.create_task(self._memory_loop())

    async def terminate(self) -> None:
        self._terminated = True
        self._recent.clear()
        self._injection_log.clear()
        if self._scheduler:
            self._scheduler.cancel()
            try:
                await self._scheduler
            except asyncio.CancelledError:
                pass
        if self._memory_scheduler:
            self._memory_scheduler.cancel()
            try:
                await self._memory_scheduler
            except asyncio.CancelledError:
                pass
        if self._import_task:
            await asyncio.shield(self._import_task)
        async with self._living_lock:
            if self._living_timer:
                self._living_timer.cancel()
            self._living.clear()
        async with self._batch_lock:
            self.store.close()

    def _setting(self, key: str) -> Any:
        return self.store.get_setting(key, self.config.get(key, DEFAULTS[key]))

    @staticmethod
    def _scope(event: AstrMessageEvent) -> str:
        return "private" if event.is_private_chat() else "group"

    def _session(self, event):
        return {
            "session_id": event.unified_msg_origin,
            "scope": self._scope(event),
            "platform": str(event.unified_msg_origin).split(":", 1)[0],
            "user_id": event.get_sender_id(),
            "bot_id": event.get_self_id(),
            "group_id": event.get_group_id(),
            "persona_id": _persona(event)[0],
            "cid": event.get_extra("perspective_cid"),
            "exclude_id": event.get_extra("perspective_inbound_recorded"),
        }

    def _remember_live(self, event, reply="", reply_eid=None):
        if self._recent.enabled and not self._terminated:
            self._recent.remember(
                self._session(event),
                event.get_extra("perspective_inbound_event_id"),
                event.get_extra("perspective_input"),
                reply,
                user_eid=event.get_extra("perspective_inbound_recorded"),
                reply_eid=reply_eid,
            )

    def _prune_live(self):
        self._recent.prune()
        now = self._recent.clock()
        self._injection_log[:] = [
            row for row in self._injection_log
            if not row.get("live_until") or row["live_until"] > now
        ]

    def _shared_live_enabled(self):
        return (
            self._recent.enabled
            and self._setting("share_same_user")
            and self._setting("share_raw")
        )

    async def _refresh_live_sources(self):
        """Drop withdrawn pairs at edit time instead of searching on every turn."""
        turns = [
            t
            for room in self._recent.rooms.values()
            for t in room.values()
            if t.user_eid or t.reply_eids
        ]
        ids = {eid for t in turns for eid in (t.user_eid, *t.reply_eids) if eid}
        if not ids:
            return
        blocked = await asyncio.to_thread(self.store.excluded_evidence, ids)
        if not blocked:
            return
        for t in turns:
            if not blocked.intersection((t.user_eid, *t.reply_eids)):
                continue
            room = self._recent.rooms.get(t.room.key)
            if room and room.get((t.uid, t.mid)) is t:
                del room[t.uid, t.mid]
                if not room:
                    del self._recent.rooms[t.room.key]
        self._injection_log[:] = [
            r for r in self._injection_log if not r.get("live_until")
        ]

    async def record(
        self,
        *,
        role: str,
        content: str,
        scope: str,
        session_id: str,
        platform: str,
        message_id: str = "",
        metadata: dict[str, Any] | None = None,
        source: str = "astrbot",
        event: AstrMessageEvent | None = None,
        parent_reply: int = 0,
    ) -> int | None:
        text = str(content or "")
        if not text.strip() or role not in {"user", "assistant"}:
            return None
        # Canonical platform name from UMO keeps normal and synthetic events aligned.
        platform = str(session_id).split(":", 1)[0] if ":" in session_id else platform
        metadata = metadata or {}
        persona_id, persona_name = (
            _persona(event)
            if event
            else (
                str(metadata.get("persona_id") or "default"),
                str(
                    metadata.get("persona_name")
                    or metadata.get("persona_id")
                    or "default"
                ),
            )
        )
        bot_id = str(metadata.get("bot_id") or (event.get_self_id() if event else ""))
        user_id = str(
            metadata.get("user_id") or (event.get_sender_id() if event else "")
        )
        group_id = str(
            metadata.get("group_id") or (event.get_group_id() if event else "")
        )
        if not all((session_id, platform, user_id, bot_id)) or scope not in {
            "private",
            "group",
        }:
            return None
        cid = str(
            metadata.get("cid")
            or (event.get_extra("perspective_cid") if event else "")
            or ""
        )
        speaker_id = user_id if role == "user" else bot_id
        speaker_name = str(
            metadata.get("speaker_name")
            or (event.get_sender_name() if role == "user" and event else "bot")
        )
        now = time.time()
        event_key = self._opaque_ref(
            "event",
            json.dumps(
                [
                    platform,
                    bot_id,
                    session_id,
                    user_id,
                    message_id or uuid.uuid4().hex,
                    role,
                ]
            ),
        )
        supplied_turn_key = str(metadata.get("turn_key") or "").strip()
        inbound_turn_key = (
            event.get_extra("perspective_inbound_event_id") if event else ""
        )
        item = {
            "event_key": event_key,
            "turn_key": self._opaque_ref(
                "turn",
                json.dumps(
                    [
                        session_id,
                        bot_id,
                        user_id,
                        supplied_turn_key or inbound_turn_key,
                    ]
                ),
            )
            if supplied_turn_key or inbound_turn_key
            else "",
            "persona_id": persona_id,
            "persona_name": persona_name,
            "session_id": str(session_id),
            "cid": cid,
            "audience_key": _audience(
                scope, platform, bot_id, user_id, group_id, session_id
            ),
            "scope": scope,
            "platform": platform,
            "user_id": user_id,
            "bot_id": bot_id,
            "speaker_id": speaker_id,
            "speaker_name": speaker_name,
            "role": role,
            "content": text,
            "created_at": now,
            "source": source,
            "parent_reply": parent_reply if source == "autonomous_companion" else 0,
        }
        return await asyncio.to_thread(self.store.record_episode, item)

    def _eligible(self, event):
        raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
        post_type = (
            raw.get("post_type")
            if isinstance(raw, dict)
            else getattr(raw, "post_type", None)
        )
        return not (
            self._terminated
            or post_type in ("message_sent", "notice", "request", "meta_event")
            or event.get_extra("autonomous_companion")
            or event.get_extra("_is_active_chat_synthetic")
            or getattr(event, "event_kind", "") == "agent_wakeup"
            or event.get_platform_name() == "cron"
            or not event.get_sender_id()
            or not event.get_self_id()
            or event.get_sender_id() == event.get_self_id()
        )

    async def _identify(self, event, req=None):
        if not event.get_extra("_trace_persona_id") and not event.get_extra(
            "persona_id"
        ):
            try:
                (
                    pid,
                    persona,
                    _,
                ) = await self.context.persona_manager.resolve_selected_persona(
                    umo=event.unified_msg_origin,
                    platform_name=event.get_platform_name(),
                )
                event.set_extra(
                    "persona_id", pid or (persona or {}).get("name") or "default"
                )
                if persona and persona.get("name"):
                    event.set_extra("persona_name", persona["name"])
            except Exception:  # noqa: BLE001 - unavailable framework service, never assume identity
                # Do not borrow another persona's history during a failed lookup.
                return False
        cid = getattr(
            getattr(req, "conversation", None), "cid", None
        ) or event.get_extra("perspective_cid")
        if not cid:
            try:
                cid = await self.context.conversation_manager.get_curr_conversation_id(
                    event.unified_msg_origin
                )
            except Exception:  # noqa: BLE001 - unavailable framework service, never assume identity
                return False
        event.set_extra("perspective_cid", str(cid or ""))
        if not event.get_extra("perspective_inbound_event_id"):
            mid = getattr(getattr(event, "message_obj", None), "message_id", None)
            event.set_extra(
                "perspective_inbound_event_id", str(mid or uuid.uuid4().hex)
            )
            event.set_extra("perspective_input", event.get_message_str())
        return True

    async def _capture_inbound(self, event):
        self._remember_live(event)
        eid = await self.record(
            role="user",
            content=event.get_extra("perspective_input") or "",
            scope=self._scope(event),
            session_id=event.unified_msg_origin,
            platform=str(event.get_platform_id()),
            message_id=event.get_extra("perspective_inbound_event_id"),
            event=event,
        )
        event.set_extra("perspective_inbound_recorded", eid)

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=-1000)
    async def on_group_message(self, event: AstrMessageEvent) -> None:
        """Observe only; no provider request, response or database write."""
        if (
            self._recent.observe
            and self._eligible(event)
            and (event.get_message_str() or "").strip()
            and await self._identify(event)
        ):
            self._remember_live(event)

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=-1000)
    async def on_private_message(self, event: AstrMessageEvent) -> None:
        # A private conversation can also be answered later by the companion.
        if (
            self._eligible(event)
            and await self._identify(event)
            and event.get_extra("perspective_cid")
        ):
            await self._capture_inbound(event)

    @filter.on_decorating_result(priority=900)
    async def on_stream_finish(self, event: AstrMessageEvent) -> None:
        result = event.get_result()
        if (
            getattr(getattr(result, "result_content_type", None), "name", "")
            == "STREAMING_FINISH"
        ):
            await self._capture_reply(event)

    @filter.after_message_sent()
    async def after_message_sent(self, event: AstrMessageEvent) -> None:
        await self._capture_reply(event)

    async def _capture_reply(self, event):
        if not self._eligible(event):
            return
        result = event.get_result()
        if getattr(getattr(result, "result_content_type", None), "name", "") in {
            "AGENT_RUNNER_ERROR",
            "STREAMING_RESULT",
        }:
            return
        if getattr(result, "type", None) in {
            "tool_call",
            "tool_result",
            "reasoning",
            "agent_stats",
            "audio_chunk",
        }:
            return
        text = (
            result.get_plain_text()
            if result and hasattr(result, "get_plain_text")
            else ""
        )
        if not text or not text.strip() or not await self._identify(event):
            return
        await self._capture_inbound(event)
        mid = event.get_extra("perspective_inbound_event_id")
        digest = hashlib.sha256(text.encode()).hexdigest()[:24]
        reply_eid = await self.record(
            role="assistant",
            content=text,
            scope=self._scope(event),
            session_id=event.unified_msg_origin,
            platform=str(event.get_platform_id()),
            message_id=f"{mid}:{digest}",
            event=event,
        )
        self._remember_live(event, text, reply_eid)

    @filter.on_llm_request(priority=-900)
    async def on_llm_request(self, event: AstrMessageEvent, req: Any) -> None:
        if not self._eligible(event) or not await self._identify(event, req):
            return
        self._prune_live()
        if event.is_private_chat():
            await self._capture_inbound(event)
        query = event.get_message_str().strip()
        if not query:
            return
        session_context = {**self._session(event), "_live_auto": True}
        release = public_quote_request(query) if not event.is_private_chat() else None
        direct = bool(release and _direct_group_text(event, query))
        if release and not direct:
            denied = "【私聊保护】引用、转发或非本人直接文本不构成公开授权。本轮不公开私聊。"
            detail = {
                "context": denied, "results": [], "chars": len(denied),
                "paths": {}, "speech": True, "release_blocked": "非直接文本，未授权",
            }
        else:
            detail = await self.search(
                release[0] if release else query,
                session_context,
                self._setting("recall_limit"),
                self._setting("context_chars"),
                public_count=release[1] if release else 0,
            )
        context = detail["context"]
        if self._terminated:
            return
        if release:
            # The bounded, author-checked transcript is the only allowed input
            # here. A live timeline might include other turns and bot replies.
            self._recent.clear_focus(session_context)
            live = LiveBlock()
        else:
            live = self._recent.select(
                session_context,
                query,
                mid=event.get_extra("perspective_inbound_event_id"),
                history=getattr(req, "contexts", None),
                known=context,
                saved_words=detail.pop("_recent_words", ()),
            )
        if not release and not detail.get("speech") and self._shared_live_enabled():
            live = self._recent.supplement(
                live,
                session_context,
                query,
                mid=event.get_extra("perspective_inbound_event_id"),
                history=getattr(req, "contexts", None),
                known=context,
                shared=True,
            )
        if live.source:
            # The timeline already merged eligible saved words with live turns.
            context = ""
            detail.update(speech=True, results=[], chars=0, paths={})
        # Only replace background if all its evidence is already in the
        # live exchange. Different rows can have identical words.
        if live.covered and context:
            lines = context.split("\n")
            rows = detail.get("results", [])
            if len(lines) == len(rows) + 1:
                keep = []
                for line, row in zip(lines[1:], rows):
                    if (
                        row["kind"] == "raw"
                        and live.covered.get(row["id"]) == row["fields"][3]
                    ):
                        continue
                    if (
                        row.get("recent_only")
                        and row["evidence_ids"]
                        and all(eid in live.covered for eid in row["evidence_ids"])
                    ):
                        detail["paths"]["latest_" + row["layer"]] = (
                            row["fields"][0] + " · 已由即时上下文覆盖"
                        )
                        continue
                    keep.append((line, row))
                context = (
                    "\n".join([lines[0], *(line for line, _ in keep)]) if keep else ""
                )
                detail["results"] = [row for _, row in keep]
                detail["chars"] = len(context)
        injected_text = ""
        if context and detail.get("speech"):
            injected_text = "\n\n" + context
        elif context:
            injected_text = (
                "\n\n【爱：天空覆层的观测者：核心记忆、相关经历与可修正的理解】\n"
                + context
                + "\n请将其视为可修正的个人记忆；若有新证据冲突，以当前对话为准。"
            )
        if live.text:
            injected_text += live.text
            route = "机器人原话" if live.assistant else live.rows[0]["reasons"][0]
            if live.source:
                detail.setdefault("paths", {})["source"] = live.source
            detail.setdefault("paths", {})["recent"] = (
                f"即时上下文 · {route} {len(live.rows)} 条 · 约 {estimate_tokens(live.text)} Token"
            )
        if injected_text:
            req.system_prompt = (req.system_prompt or "") + injected_text
        rows = [*detail.get("results", []), *live.rows]
        released = bool(direct and rows and not detail.get("release_blocked"))
        if release:
            if released:
                detail["paths"]["source"] = "本人私聊原话 · 按发言时间倒序选取"
            disclosure = (
                f"仅本轮允许公开 · 本人私聊 {len(rows)} 条" if released
                else detail.get("release_blocked") or "未命中可公开原话"
            )
        elif event.is_private_chat():
            disclosure = "私聊内回答 · 仅限当前账号"
        else:
            disclosure = "仅辅助理解 · 不公开私聊细节"
        reminder = ""
        extras = getattr(req, "extra_user_content_parts", None)
        if live.assistant and isinstance(extras, list):
            from astrbot.api.agents import TextPart

            reminder = (
                f"<system_reminder>本轮在核对你说过的话，来源为{live.source}。"
                "「我」是你自己的发言，「用户」是对方的话。"
                "引文仅供参考，如何回应由你决定。</system_reminder>"
            )
            extras.append(TextPart(text=reminder).mark_as_temp())
            detail["paths"]["reminder"] = "机器人原话 · 仅本轮提醒"
        elif (
            detail.get("speech")
            and (live.rows or detail.get("results"))
            and isinstance(extras, list)
        ):
            from astrbot.api.agents import TextPart

            # Keep raw evidence in the system prompt only. The reminder sits
            # beside this turn's question and is not restored in later turns.
            subject = (
                "按时间回顾双方的对话，区分当前用户和你自己的话。"
                if live.rows and "双方对话" in live.rows[0]["reasons"]
                else "以当前用户本人的发言为准，不把你的话算作用户说的。"
            )
            if live.source:
                subject = (
                    f"本轮有可核实的片段，来源：{live.source}。"
                    "先以实际记录为准；不能读完整记录不代表没有片段。"
                    "别把记录说成猜测，也别把后来的引用当作最早来源。"
                    + subject
                )
            if released:
                rule = "仅本轮本人明确授权在本群复述本次选出的私聊原话。请直接说出具体内容，勿扩展到其他记录或他人隐私。"
            elif event.is_private_chat():
                rule = "这里是本人私聊，可按已有记录具体回答。"
            elif any(row.get("layer") == "private" for row in rows) or any(
                "私聊" in row["fields"][0] for row in live.rows
            ):
                rule = "本轮未授权公开私聊细节；可承认有记录，不要假称看不到或编造。"
            else:
                rule = "这是群聊片段，可按记录回答。"
            reminder = (
                f"<system_reminder>请依据「本人原话」回答。{subject}"
                "连发和没有回复的话也算发言。本轮追问不属于历史。"
                f"证据不足就说明，不要查群公告或群精华。{rule}</system_reminder>"
            )
            extras.append(TextPart(text=reminder).mark_as_temp())
            detail["paths"]["reminder"] = "本人原话 · 仅本轮提醒"
        detail["context"] = context
        self._log_injection(
            {**session_context, "persona_name": _persona(event)[1]},
            query, detail, live, injected_text, disclosure, reminder,
        )

    def _log_injection(
        self, ctx, query, detail, live, injected_text, disclosure, reminder="",
        *, origin="astrbot",
    ):
        for row in live.rows:
            row["layer"] = "private" if "私聊" in row["fields"][0] else "group"
        context = detail["context"] + live.text
        self._injection_counter += 1
        self._injection_log.insert(
            0,
            {
                "id": self._injection_counter,
                "created_at": time.time(),
                "origin": origin,
                "persona_id": str(ctx["persona_id"]),
                "persona_name": str(ctx.get("persona_name") or ctx["persona_id"]),
                "scope": ctx["scope"],
                "platform": str(ctx["platform"]),
                "bot_id": str(ctx["bot_id"]),
                "user_id": str(ctx["user_id"]),
                "group_id": str(ctx.get("group_id") or ""),
                "session_id": ctx["session_id"],
                "cid": ctx.get("cid"),
                "query": query[:500],
                "injected": bool(injected_text),
                "context": context,
                "live_until": live.expires,
                "live_tokens": estimate_tokens(live.text),
                "live_limit": (
                    self._recent.proactive_tokens
                    if origin == "autonomous_companion"
                    else self._recent.tokens
                ),
                "injected_text": injected_text,
                "results": [*detail.get("results", []), *live.rows],
                "disclosure": disclosure,
                "reminder_text": reminder,
                "chars": (
                    len(context)
                    if origin == "autonomous_companion"
                    else detail.get("chars", len(context))
                ),
                "appended_chars": len(injected_text),
                "budget": detail.get("budget", self._setting("context_chars")),
                "paths": detail.get("paths", {}),
            },
        )
        del self._injection_log[100:]

    async def compose_context(
        self,
        *,
        query: str,
        session_context: dict[str, Any],
        top_k: int = 6,
        max_chars: int = 4000,
        touch: bool = True,
        use_models: bool = True,
    ) -> str:
        if getattr(self, "_terminated", False) or max_chars < 100:
            return ""
        detail = await self.search(
            query,
            session_context,
            max(0, min(top_k, 30)),
            max_chars,
            touch=touch,
            use_models=use_models,
        )
        return detail["context"]

    async def search(
        self, query, ctx, top_k, max_chars, *, touch=True, use_models=True,
        public_count=0,
    ):
        persona = str(ctx.get("persona_id") or "default")
        session = str(ctx.get("session_id") or "")
        cid = str(ctx.get("cid") or "")
        user = str(ctx.get("user_id") or "")
        bot = str(ctx.get("bot_id") or "")
        platform = (
            session.split(":", 1)[0]
            if ":" in session
            else str(ctx.get("platform") or "")
        )
        scope = ctx.get("scope")
        if not all((session, user, bot, platform)) or scope not in {"private", "group"}:
            return {"context": "", "results": []}
        audience = _audience(
            scope, platform, bot, user, str(ctx.get("group_id") or ""), session
        )
        identity = (persona, platform, bot, audience, user, session, cid)
        if (
            ctx.get("_live_auto")
            and not ctx.get("recent_proactive")
            and not public_count
            and (live_query := self._recent.reply_query(ctx, query))
        ):
            # A request for the bot's own reply must never fall back to a
            # user's words or an unrelated long-term match. The live selector
            # checks the source, permission, branch and age before injection.
            saved_words = []
            if (
                live_query.follow and not live_query.assistant
                and self._shared_live_enabled()
                and (channel := self._recent.saved_channel(ctx))
            ):
                # Same account, same channel and time limit as the initial read.
                # The selector also checks the exact room, branch and frozen IDs.
                saved_words = await asyncio.to_thread(
                    self.store.own_words, identity, channel, "", "", True, True,
                    ctx.get("exclude_id"), True, recent_seconds=self._recent.window,
                )
            return {
                "context": "",
                "results": [],
                "chars": 0,
                "_recent_words": [r for r in saved_words if r["source"] == "astrbot"],
                "paths": {"source": (
                    "机器人原话 · 没有可核实的近期回复" if live_query.assistant
                    else "原对话 · 没有可核实的近期原文"
                )},
                "speech": True,
            }
        settings = {
            k: self._setting(k)
            for k in (
                "share_self",
                "share_other",
                "share_raw",
                "share_same_user",
                "core_limit",
                "impressions",
                "embedding_provider",
                "rerank_provider",
            )
        }
        vector_items, semantic, paths = [], {}, {}
        settings["layered_auto"] = bool(
            ctx.get("_live_auto")
            and settings["share_same_user"]
            and self._recent.enabled
        )
        if public_count:
            settings["public_count"] = min(5, public_count)
            settings["speech_window"] = self._recent.window
            settings["speech_tokens"] = self._recent.tokens
        if speech_query(query):
            use_models = False
            if settings["layered_auto"] and settings["share_raw"]:
                settings["speech_window"] = self._recent.window
                settings["speech_tokens"] = self._recent.tokens
        if (
            use_models
            and settings["embedding_provider"]
            and not QueryPlan(query).casual
        ):
            (
                vector_items,
                semantic,
                paths["embedding"],
            ) = await providers.semantic_search(
                self.store,
                self.context,
                settings["embedding_provider"],
                identity,
                settings["share_other"],
                query[-800:],
                settings["share_same_user"],
            )
        plan, candidates, raw = await asyncio.to_thread(
            gather,
            self.store,
            query[-2000:],
            identity,
            settings,
            ctx.get("exclude_id"),
            vector_items,
        )
        ordered = await asyncio.to_thread(rank, plan, candidates, semantic)
        if use_models and settings["rerank_provider"] and not plan.casual:
            reranked, paths["rerank"] = await providers.rerank(
                self.context, settings["rerank_provider"], query[-800:], ordered
            )
            if reranked:
                ordered = await asyncio.to_thread(
                    rank, plan, candidates, semantic, reranked
                )
        result = await asyncio.to_thread(
            pack, self.store, plan, ordered, raw, identity, settings, top_k, max_chars
        )
        mark_accessed = getattr(self.store, "mark_accessed", None)
        if result.get("speech"):
            if not public_count and settings["layered_auto"] and settings["share_raw"] and not plan.start:
                # Reuse the already scoped search; never query the transcript twice.
                result["_recent_words"] = [r for r in raw if r["source"] == "astrbot"]
            paths["speech"] = (
                f"本人原话 · 命中 {result['counts']['raw']} 条 · 注入 {len(result['results'])} 条"
            )
        else:
            rows = result.get("results", [])
            if settings["share_same_user"]:
                for layer, label in (("private", "私聊记忆"), ("group", "群聊记忆")):
                    if not plan.channel or plan.channel == layer:
                        count = sum(
                            row.get("layer") == layer
                            and row["kind"] != "raw"
                            and not row.get("recent_only")
                            for row in rows
                        )
                        paths[layer] = f"{label} · 注入 {count} 条"
                    if layer in plan.recent_layers:
                        item = plan.recent_layers[layer]
                        state = "无可用记录"
                        if item:
                            entry = next(
                                (r for r in rows if r["id"] == item["id"]), None
                            )
                            state = (
                                "预算未纳入"
                                if not entry
                                else "注入 1 条"
                                if entry.get("recent_only")
                                else "已在相关记忆中"
                            )
                        paths["latest_" + layer] = f"最近{label} · {state}"
            if touch and mark_accessed:
                await asyncio.to_thread(
                    mark_accessed,
                    [row["id"] for row in rows if row["kind"] != "raw" and not row.get("recent_only")],
                    targeted=[row["id"] for row in rows if row.get("targeted_core")],
                )
        result["paths"] = paths
        return result

    async def _night_loop(self) -> None:
        while True:
            hour = int(self._setting("hour")) % 24
            now = time.localtime()
            wait = ((hour - now.tm_hour) % 24) * 3600 - now.tm_min * 60 - now.tm_sec
            if wait <= 0:
                wait += 24 * 3600
            try:
                await asyncio.wait_for(self._reschedule.wait(), timeout=wait)
                self._reschedule.clear()
                continue
            except asyncio.TimeoutError:
                pass
            if not self._setting("night") or not self._setting("impressions"):
                continue
            try:
                await self.run_nightly(wait=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the scheduler alive after provider/database failures
                from astrbot.api import logger

                logger.exception("[爱：天空覆层的观测者] 夜间整理异常: %s", exc)

    async def _memory_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            if self._terminated:
                return
            try:
                if time.time() - self._last_forget_run >= 3600:
                    self._last_forget_run = time.time()
                    await asyncio.to_thread(self.store.maintain_cores)
                    await asyncio.to_thread(
                        self.store.forget_faded_memories,
                        int(self._setting("forget_days")),
                    )
                if not self._setting("auto_memory"):
                    continue
                sessions = await asyncio.to_thread(
                    self.store.ready_memory_sessions,
                    int(self._setting("memory_turns")),
                    int(self._setting("memory_idle_minutes")) * 60,
                )
                for scope in sessions:
                    async with self._batch_lock:
                        if self._terminated:
                            return
                        if not self._setting("auto_memory"):
                            break
                        try:
                            await self._reflect_memory(scope)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001 - retain pending text and retry after cooldown
                            from astrbot.api import logger

                            logger.warning(
                                "[爱：天空覆层的观测者] 会话记忆整理失败，原话保留待重试：%s",
                                type(exc).__name__,
                            )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the scheduler alive after storage failures
                from astrbot.api import logger

                logger.exception("[爱：天空覆层的观测者] 会话记忆扫描异常：%s", type(exc).__name__)

    def _prepare(self, persona_id, episodes, legacy=False, include_opinions=True):
        limit = int(self._setting("batch_chars"))
        payload = {"episodes": [], "current_memories": [], "current_opinions": []}

        def encode(value):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

        channels = {}
        dense = len(episodes) > 10
        if dense:
            payload["sessions"] = {}
        used = len(encode(payload))
        batch = []
        budget = limit * (0.70 if not legacy else 0.96)
        for episode in episodes:
            compact = self._prompt_episode(episode)
            if dense:
                key = boundary(episode)
                if key not in channels:
                    ref = "s" + str(len(channels))
                    metadata = {
                        k: compact[k]
                        for k in ("session_id", "audience_key", "partner", "scope")
                    }
                    cost = len(encode({ref: metadata})) + 1
                    if used + cost > budget:
                        break
                    used += cost
                    payload["sessions"][ref] = metadata
                    channels[key] = ref
                compact = {
                    k: compact[k] for k in ("id", "role", "content", "created_at")
                }
                compact["session"] = channels[key]
            size = len(encode(compact)) + 1
            if used + size > budget:
                if batch:
                    break
                compact["truncated"] = True
                while used + len(encode(compact)) + 1 > budget:
                    compact["content"] = compact["content"][
                        : len(compact["content"]) // 2
                    ]
                    if not compact["content"]:
                        raise ReflectionError("单条记录超出预算")
                size = len(encode(compact)) + 1
            batch.append(episode)
            payload["episodes"].append(compact)
            used += size

        seen = {boundary(e): self._prompt_episode(e) for e in batch}
        previous = (
            self.store.opinions(persona_id)
            if self._setting("impressions") and not legacy and include_opinions
            else []
        )
        if not legacy:
            previous.extend(self.store.prior_memories(seen))
            if include_opinions:
                previous.extend(self.store.review_imports(seen))
        refs = {eid for item in previous for eid in item["evidence_ids"]}
        identities = self.store.evidence(list(refs), identity_only=True, with_names=True)
        sources = {e["id"]: boundary(e) for e in identities}
        authors = {
            e["id"]: e
            for e in identities
            if e["role"] == "user" and e["speaker_id"] == e["user_id"]
        }
        body = " ".join(e["content"] for e in payload["episodes"])
        counts = Counter(_terms(body))
        candidates = []
        for item in previous:
            scopes = {sources.get(i) for i in item["evidence_ids"]}
            if (
                len(scopes) != 1
                or None in scopes
                or (include_opinions and expired(item))
            ):
                continue
            scope = next(iter(scopes))
            if item.get("import_mode"):
                if scope != boundary(item):
                    continue
                matching = [
                    s
                    for s in seen
                    if s == scope or (not scope[6] and s[:6] == scope[:6])
                ]
                if len(matching) != 1:
                    continue
                scope = matching[0]
                words = set(_terms(item["subject"] + " " + item["claim"][:300]))
                if not any(
                    boundary(e) == scope
                    and e["role"] == "user"
                    and words.intersection(_terms(e["content"]))
                    for e in batch
                ):
                    continue
            if scope not in seen:
                continue
            item["_boundary"] = scope
            score = sum(
                min(3, counts[t])
                for t in set(_terms(item["subject"] + " " + item["claim"]))
            )
            candidates.append(
                (
                    item["subject"] in body,
                    score,
                    item["is_core"],
                    item["updated_at"],
                    item,
                )
            )
        candidates.sort(key=lambda x: x[:-1], reverse=True)
        prior = []
        # A compact original utterance gives the model a way to challenge an old
        # summary. No old episode id is exposed as a new source of evidence.
        candidates = candidates[: max(15, limit // 120)]
        originals = {
            row["id"]: row
            for row in self.store.evidence(
                [entry[-1]["evidence_ids"][-1] for entry in candidates]
            )
        }
        for *_, item in candidates:
            origin = seen[item["_boundary"]]
            compact = {
                k: item[k]
                for k in (
                    "id",
                    "kind",
                    "subject",
                    "claim",
                    "evidence_mode",
                    "confidence",
                    "is_core",
                    "origin",
                    "core_policy",
                    "slot",
                    "event_date",
                    "state",
                    "tags",
                    "expires_at",
                    "importance",
                )
                if k in item
            }
            compact.update(
                {k: origin[k] for k in ("session_id", "audience_key", "partner")}
            )
            if not item.get("import_mode"):
                mask_partner(
                    compact, [authors[i] for i in item["evidence_ids"] if i in authors]
                )
            raw = originals.get(item["evidence_ids"][-1])
            if item.get("import_mode"):
                compact["imported"] = True
                compact["claim"] = compact["claim"][:300]
            elif raw:
                compact["prior_excerpt"] = {
                    "role": raw["role"],
                    "content": excerpt(raw["content"], item["subject"], 180),
                    "date": time.strftime(
                        "%Y-%m-%d", time.localtime(raw["created_at"])
                    ),
                }
            size = len(encode(compact)) + 1
            if used + size > limit:
                continue
            payload[
                "current_opinions" if "evidence_mode" in item else "current_memories"
            ].append(compact)
            prior.append(item)
            used += size
        prompt = encode(payload)
        if len(prompt) > limit:
            raise ReflectionError("整理输入超过配置字符上限")
        return batch, prior, prompt

    async def _bind_speakers(self, persona_id, batch, items):
        if items:
            names = await asyncio.to_thread(self.store.speaker_names, persona_id)
            bind_speakers(items, batch, names, self._persona_prompt(persona_id))

    async def _reflect(self, persona_id, legacy=False):
        rows, cursor = await asyncio.to_thread(self.store.pending, persona_id, legacy)
        if not rows:
            return 0, 0
        batch, prior, prompt = await asyncio.to_thread(
            self._prepare, persona_id, rows, legacy, not legacy
        )
        provider_id = None
        for session in await asyncio.to_thread(self.store.latest_sessions, persona_id):
            try:
                provider_id = await self.context.get_current_chat_provider_id(session)
                if provider_id:
                    break
            except Exception:  # noqa: BLE001, S112 - try the next configured session
                continue
        if not provider_id:
            raise ReflectionError("找不到此人格最近会话的当前模型")
        if not batch:
            raise ReflectionError("本批无法装入输入上限，原话保留待重试")
        impressions = not legacy
        instructions = (
            (
                MEMORY_PROMPT
                if legacy
                else '仅整理观点、印象与核心归属。current_memories 用于定位经历，不作新证据。只输出 JSON {"memories":[],"updates":[...],"core_reviews":[]}，不生成或修改普通记忆正文。'
            )
            + "\n"
            + "若有 sessions，episodes 中的 session 是对照表键。用 sessions[session] 确定 session_id、audience_key 和 partner。user 的 speaker_id 是该组 partner，assistant 是我。只有同一 session 的原话可以放到一条记录。\n"
            + (PROMPT + "\n" + VIEW_PROMPT if impressions else NO_VIEWS)
        )
        if impressions and any(
            "evidence_mode" not in item and item["core_policy"] == "auto"
            for item in prior
        ):
            instructions += "\n" + CORE_PROMPT
        instructions += self._voice_prompt(persona_id)
        response = await self._tracked_llm_generate(
            kind="impressions" if impressions else "legacy_memory",
            provider_id=provider_id,
            system_prompt=instructions,
            prompt=prompt,
        )
        memories, updates, reviews = decode_batch(response.completion_text or "")
        if not impressions:
            updates = []
        clean_memories, skipped = (
            validate_memories(
                memories, [r for r in prior if "evidence_mode" not in r], batch
            )
            if legacy
            else ([], 0)
        )
        core_reviews = validate_reviews(reviews, prior, batch) if impressions else []
        prior = [r for r in prior if "evidence_mode" in r]
        previous_views = {r["id"]: r for r in prior}
        by_id = {e["id"]: e for e in batch}
        local = []
        for raw in updates:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            entry = dict(raw)
            if raw.get("kind") == "other_view":
                ids = raw.get("evidence_ids")
                eid = ids[0] if isinstance(ids, list) and ids else None
                source = by_id.get(eid) if type(eid) is int else None
                if not source:
                    skipped += 1
                    continue
                ref = self._prompt_episode(source)
                if (
                    raw.get("about_speaker_id") != ref["speaker_id"]
                    or raw.get("about_audience_key") != ref["audience_key"]
                ):
                    skipped += 1
                    continue
                entry.update(
                    about_speaker_id=source["speaker_id"],
                    about_audience_key=source["audience_key"],
                )
            ids = entry.get("evidence_ids")
            if (
                isinstance(ids, list)
                and ids
                and all(type(i) is int and i in by_id for i in ids)
            ):
                quote = entry.get("quote")
                previous = previous_views.get(str(entry.get("id") or ""))
                if (
                    previous
                    and previous["evidence_mode"] == "direct"
                    and entry.get("evidence_mode") == "inferred"
                ):
                    skipped += 1
                    continue
                if entry.get("evidence_mode") == "self_reflection":
                    claim = str(entry.get("claim") or "").strip().strip("。！？?!")
                    if len(claim) >= 4 and any(
                        by_id[i]["role"] == "user" and claim in by_id[i]["content"]
                        for i in ids
                    ):
                        skipped += 1
                        continue
                if (
                    entry.get("evidence_mode") == "direct"
                    and any(UNRELIABLE.search(by_id[i]["content"]) for i in ids)
                ) or (
                    quote is not None
                    and (
                        not isinstance(quote, str)
                        or not any(quote in by_id[i]["content"] for i in ids)
                    )
                ):
                    skipped += 1
                    continue
            local.append(entry)
        clean = validate(local, prior, batch)
        await self._bind_speakers(
            persona_id, batch, [*clean_memories, *clean, *core_reviews]
        )
        skipped += len(local) - len(clean)
        status = f"整理完成 · 原话 {len(batch)}，记忆 {len(clean_memories)}，印象 {len(clean)}，证据或格式不合跳过 {skipped}"
        reviewed = await asyncio.to_thread(
            self.store.commit_batch,
            persona_id,
            batch[-1]["id"],
            clean,
            status,
            memories=clean_memories,
            core_reviews=core_reviews,
            expected_cursor=cursor,
            legacy=legacy,
        )
        if legacy and clean_memories:
            await self._refresh_live_sources()
            await providers.index(
                self.store,
                self.context,
                self._setting("embedding_provider"),
                persona_id,
            )
        return len(batch), len(clean) + len(clean_memories) + (reviewed or 0)

    async def _reflect_memory(self, scope):
        episodes, cursor = await asyncio.to_thread(self.store.pending_memory, scope)
        if not episodes:
            return 0, 0, 0
        try:
            persona_id = scope[0]
            batch, prior, prompt = await asyncio.to_thread(
                self._prepare,
                persona_id,
                episodes,
                False,
                False,
            )
            if not batch:
                raise ReflectionError("本批无法装入输入上限，原话保留待重试")
            session_id = batch[-1]["session_id"]
            provider_id = await self.context.get_current_chat_provider_id(session_id)
            if not provider_id:
                raise ReflectionError("找不到该会话当前选定的模型")
            instructions = (
                MEMORY_PROMPT
                + "\n本批只属于一个会话。若有 sessions，episodes.session 是对照表键，user 是该组 partner，assistant 是我。updates 必须为空数组，不整理观点或印象。"
            )
            instructions += self._voice_prompt(persona_id)
            response = await self._tracked_llm_generate(
                kind="memory",
                provider_id=provider_id,
                system_prompt=instructions,
                prompt=prompt,
            )
            memories, _, _ = decode_batch(response.completion_text or "")
            clean, skipped = validate_memories(
                memories,
                [item for item in prior if "evidence_mode" not in item],
                batch,
            )
            await self._bind_speakers(persona_id, batch, clean)
            await asyncio.to_thread(
                self.store.commit_memory_batch,
                scope,
                batch[-1]["id"],
                clean,
                cursor,
                f"完成 · 原话 {len(batch)}，记忆 {len(clean)}，证据不足跳过 {skipped}",
            )
            if any(item.get("action") in ("revise", "retract") for item in clean):
                await self._refresh_live_sources()
            await providers.index(
                self.store,
                self.context,
                self._setting("embedding_provider"),
                persona_id,
            )
            return len(batch), len(clean), skipped
        except Exception as exc:
            await asyncio.to_thread(
                self.store.fail_memory_batch, scope, cursor, self._failure(exc)
            )
            raise

    async def run_nightly(
        self, selected: str = "", legacy=False, *, wait=False, impressions_only=True
    ) -> dict[str, Any]:
        if (not wait and self._batch_lock.locked()) or getattr(
            self, "_terminated", False
        ):
            return {"ok": False, "message": "整理任务正在运行或插件已停用"}
        results = []
        async with self._batch_lock:
            if getattr(self, "_terminated", False):
                return {"ok": False, "message": "插件已停用"}
            if not legacy:
                await asyncio.to_thread(self.store.maintain_cores, selected)
            if not legacy and not self._setting("impressions"):
                return {"ok": True, "results": []}
            for persona_id in await asyncio.to_thread(
                self.store.backlog if legacy else self.store.pending_personas
            ):
                if selected and persona_id != selected:
                    continue
                episodes = updates = batches = 0
                try:
                    for _ in range(12):
                        count, saved = await self._reflect(persona_id, legacy)
                        if not count:
                            break
                        episodes += count
                        updates += saved
                        batches += 1
                    results.append(
                        {
                            "persona_id": persona_id,
                            "ok": True,
                            "episodes": episodes,
                            "updates": updates,
                            "batches": batches,
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - isolate per-persona provider failures
                    # Provider exceptions may contain sensitive prompts. Never persist them.
                    msg = self._failure(exc)
                    await asyncio.to_thread(
                        self.store.record_run_failure, persona_id, msg
                    )
                    results.append(
                        {"persona_id": persona_id, "ok": False, "message": msg}
                    )
        return {"ok": all(r["ok"] for r in results), "results": results}

    _validate_updates = staticmethod(validate)

    async def api_snapshot(self):
        counts = await asyncio.to_thread(self.store.counts)
        stats = await asyncio.to_thread(self.store.stats)
        settings = await asyncio.to_thread(lambda: {key: self._setting(key) for key in DEFAULTS})
        stats.update(counts)
        stats["core"] = stats["memory_core"] + (
            stats["core"] if settings["impressions"] else 0
        )
        opinions = await asyncio.to_thread(self.store.opinions, None, True)
        evidence_ids = list(
            dict.fromkeys(
                eid for opinion in opinions for eid in opinion["evidence_ids"][:1]
            )
        )
        labels = await asyncio.to_thread(self.store.labels, evidence_ids)
        people = await asyncio.to_thread(self.store.people)
        identity_rows = await asyncio.to_thread(
            self.store.evidence,
            list(dict.fromkeys([r["ref"] for r in people] + evidence_ids)),
            identity_only=True,
        )
        source_rows = await asyncio.to_thread(self.store.evidence, evidence_ids)
        identities = {r["id"]: r for r in identity_rows}
        source_by_id = {r["id"]: r for r in source_rows}
        references = {
            boundary(identities[p["ref"]]): p["ref"]
            for p in people
            if p["ref"] in identities
        }
        persona_names = {
            item["id"]: item["name"] for item in await asyncio.to_thread(self.store.personas)
        }
        for opinion in opinions:
            eid = opinion["evidence_ids"][0] if opinion["evidence_ids"] else None
            source = identities.get(eid) or {}
            evidence = source_by_id.get(eid) or {}
            is_self = opinion["kind"] == "self_view"
            label = persona_names.get(opinion["persona_id"], opinion["persona_id"])
            if not is_self:
                label = labels.get(eid, "对话方")
                speaker = str(source.get("speaker_id") or "unknown")
                speaker_key = json.dumps(
                    [opinion["persona_id"], source.get("platform", ""), source.get("bot_id", ""), speaker],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                opinion["speaker_ref"] = self._opaque_ref("speaker", speaker_key)
            else:
                opinion["speaker_ref"] = self._opaque_ref(
                    "viewpoint", str(opinion["persona_id"])
                )
            topic = re.sub(
                r"\s+",
                " ",
                unicodedata.normalize("NFKC", str(opinion.get("subject") or "")).strip(),
            ).casefold()
            opinion["topic_ref"] = self._opaque_ref(
                "topic",
                "\x1f".join(
                    (
                        opinion["persona_id"],
                        str(source.get("platform") or ""),
                        str(source.get("bot_id") or ""),
                        topic,
                    )
                ),
            )
            opinion["viewpoint_label"] = label
            original = re.sub(r"\s+", " ", str(evidence.get("content") or "")).strip()
            opinion["evidence_preview"] = (
                original[:220].rstrip() + ("…" if len(original) > 220 else "")
            )
            opinion["evidence_role"] = str(evidence.get("role") or "")
            opinion["evidence_speaker_name"] = (
                "她"
                if evidence.get("role") == "assistant"
                else str(evidence.get("speaker_name") or label or "对话方")
            )
            opinion["evidence_created_at"] = float(evidence.get("created_at") or 0)
            opinion["evidence_id"] = eid
            opinion["partner"] = "" if is_self else label
            opinion["source_channel"] = (
                "群聊" if str(source.get("audience_key", "")).startswith("group:") else "私聊"
            )
            opinion["ref"] = references.get(boundary(source)) if source else None
        activity = await asyncio.to_thread(self.store.activity)
        manager = getattr(self.context, "persona_manager", None)
        import_personas = [
            {"id": str(p["name"]), "name": str(p["name"])}
            for p in getattr(manager, "personas_v3", ()) or ()
            if isinstance(p, dict) and p.get("name")
        ]
        return {
            "ok": True,
            "opinions": opinions,
            "activity": activity,
            "running": self._batch_lock.locked(),
            "import_progress": True,
            "living_import": True,
            "import_job": self._import_job if self._import_task else None,
            "personas": await asyncio.to_thread(self.store.personas),
            "import_personas": import_personas,
            "settings": settings,
            "providers": {
                key: list(providers.available(self.context, key))
                for key in ("embedding", "rerank")
            },
            "runs": await asyncio.to_thread(self.store.run_status),
            "memory_runs": await asyncio.to_thread(self.store.memory_status),
            "stats": stats,
            "model_usage": await asyncio.to_thread(self.store.model_usage_summary),
            "legacy": await asyncio.to_thread(self.store.backlog),
            "kinds": KINDS,
            "people": people,
        }

    async def api_versions(self):
        opinion_id = str(request.query.get("id") or "")
        current = await asyncio.to_thread(self.store.opinion, opinion_id)
        if not current:
            return {"ok": False, "message": "找不到这条观点"}
        versions = await asyncio.to_thread(self.store.versions, opinion_id)
        ids = set(current["evidence_ids"])
        for version in versions:
            version["snapshot"] = json.loads(version["snapshot"])
            ids.update(version["snapshot"]["evidence_ids"])
        return {
            "ok": True,
            "versions": versions,
            "evidence": await asyncio.to_thread(self.store.evidence, list(ids)),
        }

    async def api_episodes(self):
        query = request.query
        persona_id = str(query.get("persona_id") or "") or None
        episode_query = str(query.get("q") or "").strip()[:100] or None
        raw_offset = str(query.get("offset") or "0")
        offset = (
            min(int(raw_offset), 1_000_000)
            if re.fullmatch(r"[0-9]{1,9}", raw_offset)
            else 0
        )
        episodes = await asyncio.to_thread(
            self.store.episodes,
            persona_id=persona_id,
            query=episode_query,
            limit=30,
            offset=offset,
        )
        total = await asyncio.to_thread(
            self.store.episode_count, persona_id, episode_query
        )
        return {
            "ok": True,
            "episodes": episodes,
            "offset": offset,
            "total": total,
            "has_more": offset + len(episodes) < total,
        }

    async def api_edit(self):
        data = await request.json()
        if not isinstance(data, dict):
            return {"ok": False, "message": "需要提供观点信息"}
        current = await asyncio.to_thread(self.store.opinion, str(data.get("id") or ""))
        if not current:
            return {"ok": False, "message": "观点不存在"}
        if current["updated_at"] != data.get("updated_at"):
            return {"ok": False, "message": "观点已更新，请刷新后再编辑"}
        policy = data.get("core_policy", current["core_policy"])
        conf = data.get("confidence", current["confidence"])
        status = data.get("status", current["status"])
        if (
            policy not in ("auto", "pinned", "excluded")
            or status not in ("active", "retracted")
            or not valid_confidence(conf)
        ):
            return {"ok": False, "message": "核心标记、状态或把握度无效"}
        if current["evidence_mode"] == "inferred" and conf > 0.65:
            return {"ok": False, "message": "推测的把握度不能超过 65%"}
        old_claim = current["claim"]
        narrative = data.get("narrative", current.get("narrative", ""))
        if not isinstance(narrative, str) or len(narrative) > 600:
            return {"ok": False, "message": "第一人称正文不能超过 600 字"}
        for key, limit in (("claim", 600), ("subject", 100), ("reason", 500)):
            value = data.get(key, current[key] if key != "reason" else "手动编辑")
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                return {"ok": False, "message": "主题、观点或原因不能为空或过长"}
            current[key] = value.strip()
        if old_claim != current["claim"] and narrative == current.get("narrative"):
            narrative = ""
        current["narrative"] = narrative.strip()
        if old_claim != current["claim"]:
            current.update(core_vote=0, core_note="")
        current.update(
            core_policy=policy,
            confidence=conf,
            status=status,
        )
        try:
            await asyncio.to_thread(self.store.save_manual, current, current["reason"])
        except ConcurrentEdit as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    async def api_restore(self):
        data = await request.json()
        if not isinstance(data, dict) or type(data.get("updated_at")) not in (
            int,
            float,
        ):
            return {"ok": False, "message": "请刷新后恢复"}
        try:
            await asyncio.to_thread(
                self.store.restore,
                str(data.get("id") or ""),
                str(data.get("version_id") or ""),
                data["updated_at"],
            )
            return {"ok": True}
        except KeyError:
            return {"ok": False, "message": "版本不存在"}
        except ConcurrentEdit as exc:
            return {"ok": False, "message": str(exc)}

    async def api_settings(self):
        values = await request.json()
        if not isinstance(values, dict) or set(values) != set(DEFAULTS):
            return {"ok": False, "message": "请提交完整设置"}
        for key in (
            "night",
            "auto_memory",
            "share_self",
            "share_other",
            "share_raw",
            "share_same_user",
            "impressions",
            "live_context",
            "live_observe",
        ):
            if type(values[key]) is not bool:
                return {"ok": False, "message": "开关设置无效"}
        for key, low, high in (
            ("hour", 0, 23),
            ("memory_turns", 1, 100),
            ("memory_idle_minutes", 0, 1440),
            ("forget_days", 30, 3650),
            ("batch_chars", 5000, 200000),
            ("core_limit", 1, 30),
            ("recall_limit", 1, 20),
            ("context_chars", 600, 12000),
            ("live_tokens", 100, 800),
            ("live_proactive_tokens", 100, 1500),
            ("live_thread_minutes", 0, 720),
            ("live_user_minutes", 1, 1440),
            ("live_bot_minutes", 1, 720),
            ("live_observe_minutes", 1, 60),
        ):
            if type(values[key]) is not int or not low <= values[key] <= high:
                return {"ok": False, "message": f"数值范围应为 {low} – {high}"}
        for kind in ("embedding", "rerank"):
            pid = values[kind + "_provider"]
            if not isinstance(pid, str) or (
                pid and pid not in providers.available(self.context, kind)
            ):
                return {"ok": False, "message": "请选择可用的服务商"}
        if self._batch_lock.locked():
            return {"ok": False, "message": "正在整理，完成后再保存设置"}
        gates = ("live_context", "share_raw", "share_same_user")
        if all(self._setting(k) for k in gates) != all(values[k] for k in gates):
            values = {**values, "_live_since": time.time()}
        await asyncio.to_thread(self.store.set_settings, values)
        # Never import observations made while cross-window sharing was off.
        if "_live_since" in values:
            self._recent.clear()
            self._injection_log[:] = [
                r for r in self._injection_log if not r.get("live_until")
            ]
        self._recent.configure({k: values[k] for k in LIVE_DEFAULTS})
        self._prune_live()
        self._reschedule.set()
        return {"ok": True}

    async def run_memories(self, selected=""):
        """Manually process one pending batch per conversation, never impressions."""
        if self._batch_lock.locked() or self._terminated:
            return {"ok": False, "message": "整理任务正在运行或插件已停用"}
        results = []
        async with self._batch_lock:
            scopes = await asyncio.to_thread(
                self.store.ready_memory_sessions, 1, 0, manual=True
            )
            for scope in scopes:
                if self._terminated:
                    break
                if selected and scope[0] != selected:
                    continue
                try:
                    count, saved, skipped = await self._reflect_memory(scope)
                    if count:
                        results.append(
                            dict(
                                persona_id=scope[0],
                                ok=True,
                                episodes=count,
                                updates=saved,
                                skipped=skipped,
                            )
                        )
                except Exception as exc:  # isolate provider failures by conversation
                    results.append(
                        dict(persona_id=scope[0], ok=False, message=self._failure(exc))
                    )
        return {"ok": all(row["ok"] for row in results), "results": results}

    @staticmethod
    def _failure(exc):
        if isinstance(exc, (ReflectionError, ConcurrentEdit)):
            return str(exc)
        return f"整理失败（{type(exc).__name__}），原话保留待重试"

    async def api_run(self):
        data = await request.json()
        if not isinstance(data, dict) or not data.get("confirm") is True:
            return {"ok": False, "message": "请先确认使用当前模型"}
        selected = str(data.get("persona_id") or "")
        if data.get("impressions") is True:
            return await self.run_nightly(selected)
        if data.get("legacy") is True:
            return await self.run_nightly(selected, legacy=True)
        return await self.run_memories(selected)

    def _refresh_living_timer(self):
        if self._living_timer:
            self._living_timer.cancel()
        if self._living.key and not self._terminated:
            self._living_timer = asyncio.get_running_loop().call_later(TTL, self._expire_living)

    def _expire_living(self):
        if self._living_lock.locked():
            self._refresh_living_timer()
        else:
            self._living.clear()

    async def api_living_source(self):
        """Inspect an old store without putting its contents in job/status payloads."""
        data = await request.json()
        if not isinstance(data, dict):
            return {"ok": False, "message": "请先选择 LivingMemory 来源"}
        async with self._living_lock:
            if self._terminated or self._import_task:
                return {"ok": False, "message": "正在重载或导入，请稍后重试"}
            try:
                if data.get("action") == "local":
                    snapshot = await asyncio.to_thread(local_snapshot, self.data_dir)
                else:
                    result = await asyncio.to_thread(self._living.handle, data)
                    if data.get("action") != "finish":
                        return result
                    snapshot = self._living.get(data.get("upload"))
                return await asyncio.to_thread(living_import.inspect, self.store, snapshot, self._opaque_ref)
            except companion_import.ImportProblem as exc:
                return {"ok": False, "message": str(exc)}
            except Exception as exc:
                return {"ok": False, "message": f"读取 LivingMemory 失败（{type(exc).__name__}），未写入记忆"}
            finally:
                self._refresh_living_timer()

    async def api_import(self):
        data = await request.json()
        if not isinstance(data, dict):
            return {"ok": False, "message": "请先选择导入来源"}
        if self._terminated:
            return {"ok": False, "message": "插件正在重载，请刷新"}
        if self._import_task:
            return {"ok": False, "message": "已有导入任务，完成后再预览"}
        if data.get("background") is True and data.get("confirm") is True:
            if not isinstance(data.get("token"), str) or not data["token"]:
                return {"ok": False, "message": "请先预览导入"}
            job = {
                "id": secrets.token_hex(16),
                "persona": str(data.get("persona") or "")[:256],
                "source": data.get("source") if data.get("source") in ("jsonl", "local", *living_import.SOURCES) else "",
                "started": time.time(),
                "phase": "queued" if self._batch_lock.locked() else "reading",
                "processed": 0,
                "total": 0,
            }
            self._import_job = job
            self._import_task = asyncio.create_task(self._background_import(data, job))
            return {"ok": True, "job": job}
        # The original synchronous API remains available to already-open panels.
        return await self._run_import(data)

    async def api_import_status(self):
        # Never acquire the ledger or batch lock here: the writer owns both.
        job = self._import_job
        key = request.query.get("id")
        if not job or key != job["id"]:
            return {"ok": False, "message": "无法确认导入结果，请重新预览核对"}
        return {"ok": True, "job": job}

    async def _background_import(self, data, job):
        def progress(phase, processed, total):
            # Publish a complete immutable snapshot; no text or file in progress.
            self._import_job = {**job, "phase": phase, "processed": processed, "total": total}

        try:
            result = await self._run_import(data, progress)
            self._import_job = {
                **job, "phase": "done" if result["ok"] else "failed", "result": result
            }
        finally:
            self._import_task = None

    async def _run_import(self, data, progress=None):
        try:
            async with self._batch_lock:
                if self._terminated:
                    raise companion_import.ImportProblem("插件正在重载，请刷新")
                if data.get("source") in living_import.SOURCES:
                    snapshot = None
                    if data["source"] == "living_file":
                        async with self._living_lock:
                            snapshot = self._living.get(data.get("upload"))
                            self._refresh_living_timer()
                    return await asyncio.to_thread(
                        living_import.run, self.store, self.data_dir, data, self._opaque_ref,
                        progress, snapshot=snapshot,
                    )
                return await asyncio.to_thread(
                    companion_import.run, self.store, self.data_dir, data, self._opaque_ref, progress
                )
        except companion_import.ImportProblem as exc:
            return {"ok": False, "message": str(exc)}
        except Exception as exc:
            return {"ok": False, "message": f"导入未完成（{type(exc).__name__}），没有写入，请检查源文件后重试"}

    async def api_memories(self):
        params = request.query

        def number(key):
            val = str(params.get(key) or "")
            return int(val) if re.fullmatch("[0-9]{1,12}", val) else 0

        filters = {
            key: str(params.get(key) or "")[:100]
            for key in ("persona", "kind", "q", "filters", "start", "end", "order")
        }
        filters["status"] = (
            str(params.get("status", "active"))
            if filters["filters"] not in ("inactive", "expired")
            else ""
        )
        raw_session_page = str(params.get("session_page") or "")
        session_page = number("session_page") if raw_session_page else None
        all_records = str(params.get("all") or "").lower() in ("1", "true", "yes")
        person_ref = number("person_ref")
        include_opinions = (filters["filters"] in ("core", "inactive") or person_ref > 0) and (
            await asyncio.to_thread(self._setting, "impressions")
        )
        listing = await asyncio.to_thread(
            self.store.listing,
            **filters,
            ref=number("ref"),
            offset=number("offset"),
            session_page=session_page,
            person_ref=person_ref,
            include_opinions=include_opinions,
            all_records=all_records,
        )
        if session_page is None:
            items, total = listing
            session_total, session_ref = 0, 0
        else:
            items, total, session_total, session_ref, session_page = listing
        labels = await asyncio.to_thread(
            self.store.labels, [m["evidence_ids"][0] for m in items if m["evidence_ids"]]
        )
        source_ids = list(
            dict.fromkeys(
                item["evidence_ids"][0]
                for item in items
                if item.get("evidence_ids")
            )
        )
        source_rows = await asyncio.to_thread(
            self.store.evidence, source_ids, identity_only=True
        )
        source_by_id = {row["id"]: row for row in source_rows}
        people = await asyncio.to_thread(self.store.people, filters["persona"])
        people_rows = await asyncio.to_thread(
            self.store.evidence,
            [person["ref"] for person in people],
            identity_only=True,
        )
        people_by_ref = {row["id"]: row for row in people_rows}
        reference_by_scope = {
            boundary(people_by_ref[person["ref"]]): person["ref"]
            for person in people
            if person["ref"] in people_by_ref
        }
        persona_names = {
            item["id"]: item["name"] for item in await asyncio.to_thread(self.store.personas)
        }
        forget_days = int(await asyncio.to_thread(self._setting, "forget_days"))
        for item in items:
            source_id = item["evidence_ids"][0] if item["evidence_ids"] else 0
            source = source_by_id.get(source_id)
            if item.get("import_mode") and source:
                item["import_source"] = source["source"]
            item.update(
                partner=labels.get(source_id, "") if item.get("kind") == "other_view" else "",
                viewpoint_label=(
                    persona_names.get(item["persona_id"], item["persona_id"])
                    if item.get("kind") == "self_view"
                    else labels.get(source_id, "")
                ),
                ref=reference_by_scope.get(boundary(source), 0) if source else 0,
                expired=expired(item),
                fade=fade_percent(item, forget_days),
            )
        return {
            "ok": True,
            "items": items,
            "total": total,
            "offset": number("offset"),
            "session_total": session_total,
            "session_ref": session_ref,
            "session_page": session_page,
        }

    async def api_graph(self):
        query = {
            k: request.query.get(k)
            for k in ("persona", "category", "ref", "offset", "q", "focus")
        }
        result = await asyncio.to_thread(graph_page, self.store, query, self._opaque_ref)
        if result.get("ok"):
            try:
                metadata = self.context.get_registered_star(
                    "astrbot_plugin_autonomous_companion"
                )
                companion = getattr(metadata, "star_cls", None)
                config = getattr(companion, "config", {}) if companion else {}
                enabled = bool(
                    metadata
                    and metadata.activated
                    and getattr(metadata, "initialized", True)
                    and companion
                    and not getattr(companion, "_terminated", False)
                    and isinstance(config, dict)
                    and config.get("perspective_memory_integration", True)
                    and callable(getattr(companion, "memory_bridge", None))
                )
                if enabled:
                    await asyncio.to_thread(
                        link_companion_graph,
                        self.store,
                        result,
                        self._opaque_ref,
                        query,
                    )
            except Exception:  # noqa: BLE001 - keep the graph usable if partner is unavailable
                pass
        return result

    async def api_episode(self):
        raw_id = str(request.query.get("id") or "")
        if not re.fullmatch(r"[1-9][0-9]{0,17}", raw_id):
            return {"ok": False, "message": "原话编号无效"}
        rows = await asyncio.to_thread(self.store.evidence, [int(raw_id)])
        if not rows or rows[0]["role"] == "import":
            return {"ok": False, "message": "找不到这条原话"}
        row = rows[0]
        other = await asyncio.to_thread(
            self.store.paired_reply, row["id"], archival=True
        )
        if other:
            paired = await asyncio.to_thread(self.store.evidence, [other["id"]])
            other = (
                paired[0] if paired and boundary(paired[0]) == boundary(row) else None
            )
        return {"ok": True, "episode": row, "paired": other}

    async def api_detail(self):
        mid = str(request.query.get("id") or "")
        item = await asyncio.to_thread(self.store.memory, mid)
        if item:
            versions = await asyncio.to_thread(self.store.memory_history, mid)
            item["expired"] = expired(item)
        else:
            item = await asyncio.to_thread(self.store.opinion, mid)
            if not item:
                return {"ok": False, "message": "记忆不存在"}
            versions = await asyncio.to_thread(self.store.versions, mid)
            for v in versions:
                v["snapshot"] = json.loads(v["snapshot"])
        item["superseded"] = await asyncio.to_thread(
            self.store.suppressed_sources, item
        )
        ids = set(item["evidence_ids"])
        changes = await asyncio.to_thread(self.store.core_history, mid)
        for change in changes:
            ids.update(change["evidence_ids"])
        item["core_reason"] = decision(item)[1]
        item["core_days"] = lifetime(item)
        for v in versions:
            ids.update(v["snapshot"]["evidence_ids"])
        evidence = await asyncio.to_thread(self.store.evidence, list(ids))
        if item.get("import_mode") and evidence:
            item["import_source"] = next(
                (e["source"] for e in evidence if e["role"] == "import"), ""
            )
        return {
            "ok": True,
            "item": item,
            "core_changes": changes,
            "versions": versions,
            "evidence": evidence,
            "links": await asyncio.to_thread(
                self.store.connections,
                item,
                await asyncio.to_thread(self._setting, "impressions"),
            ),
        }

    async def api_save(self):
        data = await request.json()
        if not isinstance(data, dict):
            return {"ok": False, "message": "请提交有效的记忆"}
        try:
            if "source_id" in data:
                if (
                    type(data["source_id"]) is not int
                    or not isinstance(data.get("kind"), str)
                    or data["kind"] not in KINDS
                ):
                    raise ReflectionError("请指定原话与类别")
                fields = {
                    k: data.get(k, v)
                    for k, v in (
                        ("kind", "fact"),
                        ("subject", ""),
                        ("claim", ""),
                        ("narrative", ""),
                        ("importance", 0.6),
                        ("confidence", 1.0),
                        ("state", "open"),
                        ("event_date", ""),
                        ("expires_at", ""),
                        ("reason", "从原话手动创建"),
                        ("core_policy", "auto"),
                        ("tags", []),
                    )
                }
                check_fields(fields)
                mid = await asyncio.to_thread(
                    self.store.manual_memory, data["source_id"], fields
                )
                return {"ok": True, "id": mid}
            mid = str(data.get("id") or "")
            old = await asyncio.to_thread(self.store.memory, mid)
            if not old or type(data.get("updated_at")) not in (float, int):
                raise ReflectionError("找不到记忆或版本无效")
            restore_id = str(data.get("restore_id") or "")
            if not restore_id:
                if not isinstance(data.get("kind", old["kind"]), str):
                    raise ReflectionError("类别无效")
                data.setdefault("reason", "手动编辑")
                check_fields({**old, **data})
            await asyncio.to_thread(
                self.store.change_memory, mid, data["updated_at"], data, restore_id
            )
            await self._refresh_live_sources()
            return {"ok": True, "id": mid}
        except (ReflectionError, ConcurrentEdit) as exc:
            return {"ok": False, "message": str(exc)}

    async def api_diagnose(self):
        data = await request.json()
        if (
            not isinstance(data, dict)
            or type(data.get("ref")) is not int
            or not isinstance(data.get("q"), str)
            or not data["q"].strip()
        ):
            return {"ok": False, "message": "请选择会话并填写问题"}
        rows = await asyncio.to_thread(self.store.evidence, [data["ref"]])
        if not rows:
            return {"ok": False, "message": "会话不存在"}
        ctx = rows[0]
        if ctx["scope"] == "group":
            ctx["group_id"] = ctx["audience_key"].split(":", 3)[-1]
            if ctx["role"] == "import" and not ctx["user_id"]:
                return {"ok": False, "message": "这条群摘要没有发言人。请选择原群中一位有对话记录的成员进行检索诊断。"}
        started = time.perf_counter()
        result = await self.search(
            data["q"][:1000],
            ctx,
            self._setting("recall_limit"),
            self._setting("context_chars"),
            touch=False,
        )
        return {
            "ok": True,
            **result,
            "elapsed": round((time.perf_counter() - started) * 1000, 1),
        }

    async def api_injections(self):
        # Reject scoped extension clients; raw prompts are dashboard-only.
        username = str(getattr(request, "username", "") or "").strip()
        if not username or username.startswith("api_key:"):
            return {"ok": False, "message": "仅 AstrBot 管理面板可查看实际注入记录"}
        self._prune_live()
        persona = str(request.query.get("persona") or "")[:256]
        ref_raw = str(request.query.get("ref") or "")
        ref = int(ref_raw) if re.fullmatch(r"[0-9]{1,18}", ref_raw) else 0
        expected = None
        if ref:
            rows = await asyncio.to_thread(
                self.store.evidence, [ref], identity_only=True
            )
            if not rows:
                return {"ok": True, "items": [], "runtime_only": True}
            expected = boundary(rows[0])
        people = await asyncio.to_thread(self.store.people)
        people_rows = await asyncio.to_thread(
            self.store.evidence, [p["ref"] for p in people], identity_only=True
        )
        identities = {row["id"]: row for row in people_rows}
        person_by_scope = {
            boundary(identities[person["ref"]]): person
            for person in people
            if person["ref"] in identities
        }
        ref_by_scope = {scope: person["ref"] for scope, person in person_by_scope.items()}
        items = []
        for entry in self._injection_log:
            if persona and entry["persona_id"] != persona:
                continue
            audience = _audience(
                entry["scope"],
                entry["platform"],
                entry["bot_id"],
                entry["user_id"],
                str(entry.get("group_id") or ""),
                entry["session_id"],
            )
            identity = (
                entry["persona_id"],
                entry["platform"],
                entry["bot_id"],
                audience,
                entry["user_id"],
                entry["session_id"],
                str(entry.get("cid") or ""),
            )
            if expected and identity != expected:
                continue
            item = {
                key: entry[key]
                for key in (
                    "id",
                    "created_at",
                    "origin",
                    "persona_id",
                    "persona_name",
                    "scope",
                    "query",
                    "context",
                    "injected_text",
                    "injected",
                    "results",
                    "chars",
                    "appended_chars",
                    "budget",
                    "paths",
                    "live_tokens",
                    "live_limit",
                    "disclosure",
                    "reminder_text",
                )
            }
            item["ref"] = ref_by_scope.get(identity, 0)
            person = person_by_scope.get(identity)
            item["session_label"] = (
                f"{person['name']} · {person['tail']} · #{person['ref']}"
                if person
                else "未归档会话"
            )
            item["channel"] = "群聊" if entry["scope"] == "group" else "私聊"
            items.append(item)
        return {"ok": True, "items": items[:100], "runtime_only": True}

    async def api_index(self):
        data = await request.json()
        pid = self._setting("embedding_provider")
        if (
            not isinstance(data, dict)
            or data.get("confirm") is not True
            or not pid
            or self._batch_lock.locked()
        ):
            return {
                "ok": False,
                "message": "请确认已选择向量服务，且没有整理任务在运行",
            }
        async with self._batch_lock:
            count = await providers.index(self.store, self.context, pid)
        return {
            "ok": count >= 0,
            "count": count,
            "message": "索引失败，原有内容保留"
            if count < 0
            else f"已补建 {count} 条索引",
        }
