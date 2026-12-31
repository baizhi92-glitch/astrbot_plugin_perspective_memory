"""Resolve generated partner references locally, never by persona or guessed ID."""

from __future__ import annotations

import re

from .reflection import boundary

PARTNER = "{{对方}}"
_FIELDS = {"subject": 100, "claim": 600, "narrative": 600, "reason": 500}
_GENERIC = {
    "你",
    "我",
    "他",
    "她",
    "它",
    "自己",
    "对方",
    "用户",
    "群友",
    "群成员",
    "对话方",
    "未知",
    "unknown",
    "none",
    "null",
    "大家",
    "机器人",
    "bot",
}
_QUOTED = re.compile(
    r"""“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"|《[^》]*》|〈[^〉]*〉|‘[^’]*’|'[^'\n]*'"""
)
# Require a name *position*, not just a substring in a Chinese word.
_LEFT = re.compile(
    r"(?:^|[\s，。！？；、：,.;:!?—]|(?:听|问|对|和|跟|给|但|是|让|为|把|陪|知道|理解|想起|说明))$"
)
_RIGHT = re.compile(
    r"(?:的|说|问|告诉|认为|觉得|提起|提到|表示|喜欢|想|很|在|对|要|有|把|因为|曾|需要|真正|现在|可能|会|没|不|还|已经|又|和|跟|从|希望|答应|承诺|决定|继续|拼命|生死|[，。！？：、；\s,.!?]|$)"
)
_ATTRIBUTION = re.compile(r"(?:说|告诉我|问|表示|认为|觉得|向我|提到|答应|承诺)")
_NAME_MENTION = re.compile(
    r"(?:^|[\s，。！？、：,.;:!?@]|叫|问|见|与|听|和|找|跟|给|让|是|对|提到|想起|知道|认识|喜欢|关于)$"
)


def _safe_name(row):
    name = str(row.get("speaker_name") or "").strip()
    if (
        not name
        or len(name) > 48
        or not name.isprintable()
        or name.casefold() in _GENERIC
        or name.isdecimal()
        or name in (str(row.get("user_id")), str(row.get("bot_id")))
        or re.search(r"[<>{}\[\]@]|https?://|\d{7,}", name, re.IGNORECASE)
    ):
        return ""
    return name


def _replace_alias(text, alias, target, *, confirmed=False):
    """Replace only unsupported subject references outside quotations."""

    def replace(match):
        if not match.lastindex:
            return match.group()
        before, after = text[: match.start()], text[match.end() :]
        # Single-character nicknames also occur at the start of ordinary words.
        if not _LEFT.search(before) or not (
            (confirmed and len(alias) > 1) or _RIGHT.match(after)
        ):
            return match.group()
        if (
            len(alias) == 1
            and before.endswith(("听", "是", "问"))
            and (not after or after[0] in "，。！？；：,.!?")
        ):
            return match.group()
        return target

    return re.sub(_QUOTED.pattern + "|(" + re.escape(alias) + ")", replace, text)


def mask_partner(compact, authors):
    """Remove locally resolved bylines from the next model's prior records."""
    for name in sorted(
        {_safe_name(row) for row in authors} - {""}, key=len, reverse=True
    ):
        for key in ("subject", "claim"):
            if name in compact[key]:
                compact[key] = (
                    compact[key].replace(name, PARTNER)
                    if len(name) > 1
                    else _replace_alias(compact[key], name, PARTNER)
                )
        if "tags" in compact:
            compact["tags"] = [
                t.replace(name, PARTNER) if len(name) > 1 or t == name else t
                for t in compact["tags"]
            ]


def bind_speakers(items, batch, names, persona=""):
    """Bind each generated record to its own cited account after quote validation."""
    known = {e["id"]: e for e in batch}
    for item in items:
        rows = [known[i] for i in item["evidence_ids"] if i in known]
        if not rows or len({boundary(e) for e in rows}) != 1:
            continue
        first = rows[0]
        users = [
            e
            for e in rows
            if e["role"] == "user"
            and e.get("user_id")
            and e.get("speaker_id") == e["user_id"]
        ]
        latest = max(users, key=lambda e: e["id"], default={})
        name = _safe_name(latest) if item.get("kind") != "self_view" else ""
        speaker = name or "对方"
        fields = {k: item[k] for k in _FIELDS if k in item}
        tags = item.get("tags", [])
        evidence = "\n".join(e["content"] for e in users)
        # Guard against providers that ignore the marker and copy a persona's
        # favourite name. A nickname is never proof of account ownership.
        local = names.get((first.get("platform"), first.get("bot_id")), set())
        text = "\n".join(fields.values())
        # A name in a title or tag alone is not evidence of who spoke.
        candidates = {
            value[: m.start()]
            for value in fields.values()
            for m in _ATTRIBUTION.finditer(value, 1, 52)
            if m.start() <= 48
        }
        for alias in sorted(candidates, key=len, reverse=True):
            if (
                not alias
                or (alias not in local and not (alias in tags and alias in persona))
                or (len(alias) == 1 and alias not in tags and alias not in persona)
                or alias.casefold() in _GENERIC
                or alias in speaker
                or alias in PARTNER
                or not alias.isprintable()
            ):
                continue
            if alias in evidence and (
                len(alias) > 1
                or "@" + alias in evidence
                or any(
                    _NAME_MENTION.search(evidence[max(0, m.start() - 3) : m.start()])
                    and _RIGHT.match(evidence, m.end())
                    or _ATTRIBUTION.match(evidence, m.end())
                    for m in re.finditer(re.escape(alias), evidence)
                )
                or any(alias in match[0] for match in _QUOTED.finditer(evidence))
            ):
                continue
            if any(
                other != alias and other.startswith(alias) and other in text
                for other in local
            ):
                continue
            confirmed = alias in tags and sum(alias in v for v in fields.values()) >= 2
            changed = {
                k: _replace_alias(v, alias, PARTNER, confirmed=confirmed)
                for k, v in fields.items()
            }
            if changed != fields:
                fields = changed
                tags = [PARTNER if t == alias else t for t in tags]

        for k, value in fields.items():
            # Never truncate a fact to make a long display name fit.
            limit = 240 if "decision" in item else _FIELDS[k]
            resolved = value.replace(PARTNER, speaker)
            if len(resolved) > limit:
                resolved = value.replace(PARTNER, "对方")
            if len(resolved) > limit:
                resolved = value.replace(PARTNER, "其")
            item[k] = resolved
        if "tags" in item:
            item["tags"] = list(
                dict.fromkeys(
                    t.replace(PARTNER, speaker)
                    for t in tags
                    if (t != PARTNER or name) and len(t.replace(PARTNER, speaker)) <= 48
                )
            )
