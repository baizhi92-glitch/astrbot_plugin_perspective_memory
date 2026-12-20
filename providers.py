"""Optional bounded search providers. Fail closed to local recall."""

from __future__ import annotations

import asyncio
import math
from array import array

from .ledger import expired


def available(context, kind):
    result = {}
    try:
        for instance in getattr(context, "get_all_" + kind + "_providers")():
            result[str(instance.meta().id)] = instance
    except Exception:  # noqa: BLE001 - third-party providers can raise arbitrary exceptions
        return {}
    return result


def vector_key(instance):
    meta = instance.meta()
    return f"{meta.id}:{meta.model}:{instance.get_dim()}"


def normalized(values, dimension):
    if not 1 <= len(values) <= 32768 or dimension and dimension != len(values):
        raise ValueError("Unexpected vector dimensions")
    length = math.hypot(*values)
    if not math.isfinite(length) or length <= 0:
        raise ValueError("Invalid embedding")
    return array("f", (v / length for v in values))


def document(item):
    return " · ".join([item["subject"], item["claim"], *item.get("tags", [])])[:900]


async def index(store, context, provider, persona=""):
    if not provider:
        return 0
    instance = available(context, "embedding").get(provider)
    if not instance:
        return -1
    try:
        key = vector_key(instance)
        rows = await asyncio.to_thread(store.vector_pending, key, persona)
        for offset in range(0, len(rows), 12):
            chunk = rows[offset : offset + 12]
            vectors = await asyncio.wait_for(
                instance.get_embeddings([document(m) for m in chunk]), timeout=15
            )
            items = [
                (item, normalized(vec, instance.get_dim()).tobytes())
                for item, vec in zip(chunk, vectors, strict=True)
            ]
            await asyncio.to_thread(store.save_vectors, key, items)
        return len(rows)
    except Exception:  # noqa: BLE001 - third-party providers can raise arbitrary exceptions
        return -1


def nearest(store, vec, rows):
    matches = []
    for mid, data, revision in rows:
        if len(data) != len(vec) * vec.itemsize:
            continue
        other = array("f", data)
        value = (math.sumprod(vec, other) if hasattr(math, "sumprod")
                 else math.fsum(a * b for a, b in zip(vec, other, strict=True)))
        if math.isfinite(value) and 0.42 <= value <= 1.00001:
            matches.append((value, mid, revision))
    items = []
    scores = {}
    for value, mid, revision in sorted(matches, reverse=True)[:30]:
        m = store.memory(mid)
        if (
            m
            and m["updated_at"] == revision
            and m["status"] == "active"
            and not expired(m)
        ):
            items.append(m)
            scores[mid] = value
    return items, scores


async def semantic_search(
    store, context, provider, scope, shared, query, share_same_user=False
):
    try:
        instance = available(context, "embedding")[provider]
        rows = await asyncio.to_thread(
            store.vector_rows, vector_key(instance), scope, shared, share_same_user
        )
        if not rows:
            return [], {}, "暂无索引"
        vec = normalized(
            await asyncio.wait_for(instance.get_embedding(query), timeout=2.0),
            instance.get_dim(),
        )
        items, scores = await asyncio.to_thread(nearest, store, vec, rows)
        return items, scores, "已检索"
    except Exception:  # noqa: BLE001 - third-party providers can raise arbitrary exceptions
        return [], {}, "向量不可用，已回退本地"


async def rerank(context, provider, query, ranked):
    top = sorted(
        [m for m in ranked if not m.get("view")], key=lambda m: m["score"], reverse=True
    )[:20]
    if len(top) < 2:
        return {}, "候选不足，已跳过"
    try:
        instance = available(context, "rerank")[provider]
        results = await asyncio.wait_for(
            instance.rerank(query=query, documents=[document(m) for m in top]),
            timeout=2.0,
        )
        scores = {}
        for r in results:
            if (
                type(r.index) is int
                and 0 <= r.index < len(top)
                and math.isfinite(r.relevance_score)
            ):
                row = top[r.index]
                scores[row.get("version_id", row["id"])] = r.relevance_score
        if scores:
            return scores, "已重排"
    except Exception:  # noqa: BLE001 - third-party providers can raise arbitrary exceptions
        return {}, "重排异常，已使用本地排序"
    return {}, "重排不可用，已使用本地排序"
