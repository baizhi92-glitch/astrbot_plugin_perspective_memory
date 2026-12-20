"""Bounded, read-only sources for LivingMemory. No import of its code/config."""

from __future__ import annotations

import base64
import binascii
import csv
import gzip
import io
import json
import secrets
import sqlite3
import tarfile
import tempfile
import time
import zlib
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .companion_import import ImportProblem

PLUGIN = "astrbot_plugin_livingmemory"
DB = "livingmemory.db"
MIB = 1024 * 1024
CHUNK = 2 * MIB
MAX_FILE = 512 * MIB
MAX_ROWS = 50000
TTL = 15 * 60
# Keep only fields used for translation. Never query credentials, embeddings,
# conversation logs, graph indexes, or plugin settings.
META = frozenset(
    """
session_id source_session_id adapter_id persona_id bot_id cid conversation_id
group_id user_id source_window source_windows status visibility disclosed
recall_enabled deleted is_deleted superseded_by expires_at valid_to valid_from
importance confidence create_time source_time_end memory_type memory_origin
interaction_type memory_decision topics tags key_facts persona_summary canonical_summary
""".split()  # noqa: SIM905
)


@dataclass
class Snapshot:
    documents: list
    blocks: list
    atoms: list


def _document(row):
    try:
        raw = row.get("metadata")
        meta = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(meta, dict):
            return {}
        meta = {k: v for k, v in meta.items() if k in META}
        for key in ("persona_id", "session_id", "status", "memory_type", "importance"):
            if row.get(key) not in (None, ""):
                if key in ("session_id", "persona_id", "status") and meta.get(key) not in (
                    None,
                    "",
                    row[key],
                ):
                    return {}
                meta.setdefault(key, row[key])
        return {
            "id": row.get("original_id"),
            "doc": row.get("doc_id"),
            "text": row.get("content"),
            "created": row.get("storage_created_at"),
            "meta": meta,
        }
    except (ValueError, TypeError, AttributeError, RecursionError):
        return {}


def _portable(stream, kind):
    with io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        if kind == "json":
            obj = json.load(text)
            if (
                not isinstance(obj, dict)
                or obj.get("format") != "livingmemory"
                or obj.get("schema_version") != 1
                or not isinstance(obj.get("memories"), list)
                or type(obj.get("memory_count")) is not int
                or obj["memory_count"] != len(obj["memories"])
            ):
                raise ImportProblem("请选择 LivingMemory 原生 JSON v1 导出文件，核对条数后再试")
            rows = obj["memories"]
        else:
            rows = csv.DictReader(text, strict=True)
            if not {
                "original_id",
                "content",
                "session_id",
                "persona_id",
                "metadata",
                "status",
                "source_messages",
            }.issubset(rows.fieldnames or ()):
                raise ImportProblem("不是完整的 LivingMemory CSV 导出")
        docs = []
        for row in rows:
            if len(docs) >= MAX_ROWS:
                raise ImportProblem("导出条数过多，请在旧插件中分批导出")
            if kind == "csv":
                if None in row or None in row.values():
                    raise ImportProblem("CSV 行不完整，请使用原始文件")
                for key in ("content", "session_id", "persona_id", "status", "memory_type"):
                    value = row.get(key, "")
                    if len(value) >= 2 and value[0] == "'" and value[1] in "=+-@\t\r":
                        row[key] = value[1:]
            docs.append(_document(row))
    return Snapshot(docs, [], [])


def _read_database(path, *, local=False):
    if not path.is_file():
        raise ImportProblem("备份中未找到 LivingMemory 主库")
    uri = path.as_uri() + "?mode=ro"
    if not local and not path.with_name(DB + "-wal").exists():
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if hasattr(db, "setlimit"):
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * MIB)
        deadline = time.monotonic() + 30
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        db.execute("BEGIN")
        tables = {
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND upper(sql) NOT LIKE 'CREATE VIRTUAL%'"
            )
        }
        budget = 96 * MIB

        def select(table, columns, required):
            nonlocal budget
            if table not in tables:
                if table == "documents":
                    raise ImportProblem("文件缺少 LivingMemory 的 documents 表")
                return
            present = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            if not set(required.split()).issubset(present):
                raise ImportProblem(f"旧库 {table} 字段不兼容，请使用原生 JSON 导出")
            # Column names are constants, never archive-provided identifiers.
            fields = ",".join(col for col in columns.split() if col in present)
            for n, row in enumerate(
                db.execute(f"SELECT {fields} FROM {table} ORDER BY id LIMIT {MAX_ROWS + 1}")
            ):
                budget -= sum(len(v) for v in row if isinstance(v, (str, bytes)))
                if n >= MAX_ROWS or budget < 0:
                    raise ImportProblem("源库过大，请从 LivingMemory 分批导出 JSON")
                yield dict(row)

        docs = [
            _document(
                dict(
                    row, original_id=row["id"], content=row["text"], storage_created_at=row.get("created_at")
                )
            )
            for row in select("documents", "id doc_id text metadata created_at", "id doc_id text metadata")
        ]
        blocks = list(
            select(
                "core_memory_blocks",
                "id scope_type scope_id block_label content created_at updated_at persona_id adapter_id status",
                "id scope_type scope_id block_label content",
            )
        )
        atoms = list(
            select(
                "memory_atoms",
                "id parent_memory_id atom_type content importance confidence created_at event_time expires_at status session_id persona_id metadata",
                "id parent_memory_id atom_type content status session_id persona_id expires_at",
            )
        )
        return Snapshot(docs, blocks, atoms)


def local_snapshot(data_dir):
    base = Path(data_dir).resolve().parent
    path = base / PLUGIN / DB
    if not path.is_file() or path.resolve() != path:
        raise ImportProblem("找不到同一实例的 LivingMemory 主库，请选择备份或导出文件")
    for suffix in ("-wal", "-shm", "-journal"):
        side = path.with_name(DB + suffix)
        if side.resolve() != side:
            raise ImportProblem("旧库路径异常，请使用导出的备份")
    try:
        return _read_database(path, local=True)
    except sqlite3.Error as exc:
        raise ImportProblem("本机 LivingMemory 主库忙或不可读，请稍后重试或选择完整备份") from exc


class _BoundedTar:
    """Limit expansion even for files skipped by tarfile or malformed headers."""

    def __init__(self, stream):
        self.stream = stream
        self.remaining = 3 * 1024 * MIB

    def read(self, size):
        if size > 4 * MIB or size > self.remaining:
            raise ImportProblem("备份展开后过大，或包含异常目录项")
        buf = self.stream.read(size)
        self.remaining -= len(buf)
        return buf


def _unpack(stream, root):
    # This backup also holds old backups under .../backups/.../livingmemory.db.
    # Never search by basename or use a tar member name as a filesystem path.
    seen, layout = set(), None
    prefixes = ("", PLUGIN + "/", "plugin_data/" + PLUGIN + "/", "data/plugin_data/" + PLUGIN + "/")
    allowed = {p + f: (p, f) for p in prefixes for f in (DB, DB + "-wal", DB + "-journal")}
    with gzip.GzipFile(fileobj=stream) as zipped:
        expanded = _BoundedTar(zipped)
        with tarfile.open(fileobj=expanded, mode="r|", bufsize=256 * 1024) as archive:
            for i, member in enumerate(archive):
                if i >= 20000 or member.size < 0:
                    raise ImportProblem("备份包含异常数量或大小的文件")
                name = member.name
                while name.startswith("./"):
                    name = name[2:]
                if name not in allowed:
                    continue
                prefix, fname = allowed[name]
                if (
                    not member.isreg()
                    or member.issparse()
                    or fname in seen
                    or (layout is not None and prefix != layout)
                    or member.size > 1024 * MIB
                ):
                    raise ImportProblem("备份中有多个主库、异常链接或过大的数据库")
                seen.add(fname)
                layout = prefix
                if fname.endswith("-journal") and member.size:
                    raise ImportProblem("备份中存在未完成的事务日志，请先在旧插件生成一致的备份")
                if not member.size:
                    continue
                with archive.extractfile(member) as src, (root / fname).open("xb") as dest:
                    while chunk := src.read(MIB):
                        dest.write(chunk)
                    if dest.tell() != member.size:
                        raise ImportProblem("备份中的数据库截断，请重新选择完整备份")
        # tar's end marker can precede gzip's checksum/trailer.
        while expanded.read(256 * 1024):
            pass
    return _read_database(root / DB)


def read_file(stream, kind, data_dir):
    stream.seek(0)
    try:
        if kind in ("json", "csv"):
            return _portable(stream, kind)
        with tempfile.TemporaryDirectory(prefix=".lm-read-", dir=data_dir) as tmp:
            folder = Path(tmp).resolve()
            if kind == "tar":
                return _unpack(stream, folder)
            if kind != "db":
                raise ImportProblem("不支持该 LivingMemory 文件格式")
            path = folder / DB
            with path.open("xb") as output:
                while chunk := stream.read(MIB):
                    output.write(chunk)
            return _read_database(path)
    except ImportProblem:
        raise
    except (
        tarfile.TarError,
        gzip.BadGzipFile,
        EOFError,
        zlib.error,
        sqlite3.Error,
        ValueError,
        OverflowError,
        RecursionError,
        csv.Error,
    ) as exc:
        raise ImportProblem("无法读取 LivingMemory 文件，请检查格式、完整性或改用原生 JSON") from exc
    except OSError as exc:
        raise ImportProblem("临时读取失败，请检查插件数据目录空间和读写权限") from exc


class LivingFiles:
    """One short-lived, opaque file slot per plugin; caller serializes operations."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.stream = self.snapshot = None
        self.key = ""
        self.expires = 0.0

    def clear(self):
        if self.stream is not None:
            self.stream.close()
        self.snapshot = self.stream = None
        self.key = ""
        self.expires = 0.0

    def _verify(self, key):
        if self.key and time.monotonic() >= self.expires:
            self.clear()
        if not self.key or self.key != key:
            raise ImportProblem("文件已失效或被替换，请重新读取文件")
        self.expires = time.monotonic() + TTL

    def get(self, key):
        self._verify(key)
        if self.snapshot is None:
            raise ImportProblem("请先完成文件读取")
        return self.snapshot

    def handle(self, data):
        action = data.get("action")
        if action == "begin":
            size, kind = data.get("size"), data.get("kind")
            if kind not in ("tar", "db", "json", "csv"):
                raise ImportProblem("请选择 .tar.gz、.tgz、.db、.json 或 .csv 文件")
            limit = 32 * MIB if kind in ("json", "csv") else MAX_FILE
            if type(size) is not int or not 0 < size <= limit:
                raise ImportProblem(f"文件为空或超过 {limit // MIB} MiB")
            self.clear()
            self.data_dir.mkdir(parents=True, exist_ok=True)
            # This handle spans HTTP requests. finish, discard and expiry close it.
            self.stream = tempfile.TemporaryFile(dir=self.data_dir, prefix=".lm-input-")  # noqa: SIM115
            self.key = secrets.token_hex(24)
            self.kind, self.size = kind, size
            self.expires = time.monotonic() + TTL
            return {"ok": True, "upload": self.key, "chunk": CHUNK}
        self._verify(data.get("upload"))
        if action == "discard":
            self.clear()
            return {"ok": True}
        if not self.stream:
            raise ImportProblem("文件已读取，请重新预览")
        if action == "chunk":
            part = data.get("part")
            pos = self.stream.tell()
            if (
                type(data.get("offset")) is not int
                or pos != data["offset"]
                or not isinstance(part, str)
                or len(part) > 4 * ((CHUNK + 2) // 3)
            ):
                raise ImportProblem("文件分块顺序或长度不正确，请重新读取")
            try:
                raw = base64.b64decode(part, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ImportProblem("文件分块损坏，请重新读取") from exc
            if not raw or len(raw) > CHUNK or pos + len(raw) > self.size:
                raise ImportProblem("文件分块不完整，请重新读取")
            self.stream.write(raw)
            return {"ok": True, "received": self.stream.tell()}
        if action != "finish" or self.stream.tell() != self.size:
            raise ImportProblem("文件尚未完整传送")
        try:
            with self.stream as stream:
                self.snapshot = read_file(stream, self.kind, self.data_dir)
        except Exception:
            self.clear()
            raise
        self.stream = None
        self.expires = time.monotonic() + TTL
        return {"ok": True}
