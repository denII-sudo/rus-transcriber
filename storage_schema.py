"""Проверка формата SQLite до запуска приложения и при открытии хранилища."""

import os
import sqlite3
from pathlib import Path


SCHEMA_VERSION = 5
REVIEW_EVENTS_COLUMNS = frozenset(("recording_id", "seq", "event_json", "review_revision", "origin",
                                   "operation_id", "created_at"))
HYPOTHESES_COLUMNS = frozenset(("run_id", "recording_id", "sound_id", "job_id", "format", "record_json",
                                "size_bytes", "created_at"))
CLOUD_DECISIONS_COLUMNS = frozenset(("scope", "key", "client", "decision", "basis", "how", "decided_at"))
DOCUMENT_BLOB_FIELDS = ("md", "json", "manifest", "archive_manifest")


class StorageError(Exception):
    pass


class Conflict(StorageError):
    pass


class UnsupportedSchema(StorageError):
    pass


class Busy(Conflict):
    pass


def is_busy(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    return ((isinstance(code, int) and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))
            or "locked" in str(exc).lower() or "busy" in str(exc).lower())


DRIVE_REMOVABLE, _DRIVE_FIXED = 2, 3


def drive_type(path):
    """Windows: тип диска пути (GetDriveTypeW: 2 — съёмный, 3 — несъёмный, 4 — сетевой…). Вне Windows — None."""
    if os.name != "nt":
        return None
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(str(Path(path).resolve().anchor))


def check_local_path(path, *, allow_removable=False):
    """Не принимать UNC и диски Windows, не являющиеся локальными fixed-дисками.

    allow_removable=True — ещё и съёмный диск (тип 2): только для назначения резерва (БД-7, решение владельца
    28.11.2026 по вопросу 8). Папка данных, база и корни документов — как прежде, только несъёмный локальный диск."""
    try:
        path = Path(path).absolute()
        resolved = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("invalid path") from exc
    if os.name == "nt":
        anchor = resolved.anchor
        if anchor.startswith("\\\\") or not anchor:
            raise ValueError("network paths are not supported")
        kind = drive_type(resolved)
        if kind not in ((_DRIVE_FIXED, DRIVE_REMOVABLE) if allow_removable else (_DRIVE_FIXED,)):
            raise ValueError("only local fixed drives are supported")
    return path


def connect(path, mode, *, allow_removable=False):
    uri = check_local_path(path, allow_removable=allow_removable).resolve().as_uri() + "?mode=" + mode
    try:
        db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)
    except sqlite3.OperationalError as exc:
        if is_busy(exc):
            raise Busy("database is busy") from exc
        raise StorageError("cannot open database") from exc
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
    except sqlite3.DatabaseError as exc:
        db.close()
        if is_busy(exc):
            raise Busy("database is busy") from exc
        raise UnsupportedSchema("invalid or unsupported database") from exc
    return db


def check_schema(db):
    required = {"store_meta", "local_users", "installations", "recordings", "operations",
                "transcript_revisions", "review_revisions", "document_versions", "allowed_roots",
                "restore_guard", "document_outbox", "document_conflicts", "file_locations",
                "materialization_events", "conspects", "conspect_revisions", "conspect_outbox",
                "conspect_file_locations", "conspect_conflicts", "workflow_requests",
                "workflow_runs", "workflow_steps", "workflow_policy_versions", "workflow_assessments",
                "workflow_verifications", "workflow_model_parts", "workflow_question_slots",
                "review_events", "hypotheses", "cloud_decisions"}
    try:
        rows = db.execute("SELECT schema_version FROM store_meta").fetchall()
        if len(rows) != 1:
            raise UnsupportedSchema("invalid schema version")
        if rows[0][0] != SCHEMA_VERSION:
            version = rows[0][0] if type(rows[0][0]) is int else "не определена"
            raise UnsupportedSchema(
                f"Версия базы {version} не поддерживается. Выберите отдельную новую папку данных. "
                "Сохраните старую папку и резервы.")
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required <= names:
            raise UnsupportedSchema("required tables missing")
        columns = {
            "store_meta": {"store_id", "schema_version"},
            "recordings": {"recording_id", "source_revision", "review_revision"},
            "operations": {"operation_id", "context_json", "parameters_hash", "result_json"},
            "transcript_revisions": {"recording_id", "revision", "payload", "payload_hash", "list_summary"},
            "review_revisions": {"recording_id", "revision", "source_revision", "payload", "payload_hash", "list_summary"},
            "document_versions": {"recording_id", "document_revision", "source_revision", "review_revision",
                                  "md", "json", "manifest", "archive_manifest", "hashes"},
            "document_outbox": {"recording_id", "document_revision", "root_id", "state",
                                "generation", "expected_previous_hashes"},
            "file_locations": {"root_id", "relative_path", "canonical_path", "confirmed_revision",
                               "confirmed_hash", "generation", "conflict"},
            "conspects": {"conspect_id", "recording_id", "name", "root_id", "json_relative",
                          "md_relative", "current_revision"},
            "conspect_revisions": {"conspect_id", "recording_id", "revision", "parent_revision", "source_revision",
                                   "payload", "payload_hash", "json", "md", "json_hash", "md_hash"},
            "conspect_outbox": {"conspect_id", "revision", "root_id", "state",
                                "expected_previous_hashes", "attempts"},
            "conspect_file_locations": {"root_id", "relative_path", "canonical_path", "conspect_id",
                                        "kind", "confirmed_revision", "confirmed_hash", "generation", "conflict"},
            "conspect_conflicts": {"conflict_id", "conspect_id", "revision", "kind", "relative_path",
                                   "observed_bytes", "observed_hash", "observed_size", "resolution_operation_id"},
            "workflow_requests": {"request_id", "source", "policy_json", "context_json", "state",
                                  "job_id", "recording_id", "model_task_json", "model_result_json",
                                  "model_attempts", "policy_revision", "model_run_id", "created_at", "updated_at"},
            "workflow_policy_versions": {"request_id", "revision", "policy_json", "context_json", "created_at"},
            "workflow_assessments": {"request_id", "assessment_hash", "payload_json", "created_at"},
            "workflow_verifications": {"verification_id", "request_id", "recording_id", "source_revision",
                                       "review_revision", "context_json", "created_at"},
            "workflow_model_parts": {"request_id", "task_hash", "part_index", "result_json", "created_at"},
            "workflow_question_slots": {"request_id", "slot", "question_id", "created_at"},
            "workflow_runs": {"run_id", "request_id", "kind", "state", "executor", "created_at", "updated_at"},
            "workflow_steps": {"step_id", "run_id", "kind", "state", "result_json", "created_at", "updated_at"},
        }
        columns.update(review_events=REVIEW_EVENTS_COLUMNS, hypotheses=HYPOTHESES_COLUMNS,
                       cloud_decisions=CLOUD_DECISIONS_COLUMNS)
        blob_columns = {
            "transcript_revisions": ("payload",),
            "review_revisions": ("payload",),
            "document_versions": DOCUMENT_BLOB_FIELDS,
            "conspect_revisions": ("payload", "json", "md"),
        }
        for table, expected in columns.items():
            declared = {row[1]: row[2].upper() for row in db.execute(f"PRAGMA table_info({table})")}
            if not expected <= declared.keys():
                raise UnsupportedSchema("required columns missing")
            if any(declared.get(field) != "BLOB" for field in blob_columns.get(table, ())):
                raise UnsupportedSchema("unsupported field type")
    except sqlite3.DatabaseError as exc:
        if is_busy(exc):
            raise Busy("database is busy") from exc
        raise UnsupportedSchema("invalid or unsupported database") from exc


def preflight_existing_store(path, *, allow_removable=False):
    """Проверить существующую базу до создания каталогов, журналов и резервов.

    Читается только основной файл. Номер схемы и DDL неизменны после публикации
    базы. Если их нельзя подтвердить по основному файлу, запись запрещена.
    Обычная работа затем заново проверяет схему и читает журнал штатным способом.
    """
    path = check_local_path(path, allow_removable=allow_removable).resolve()
    try:
        path.stat()
    except FileNotFoundError:
        return
    db = (connect(path, "ro&immutable=1", allow_removable=True) if allow_removable
          else connect(path, "ro&immutable=1"))
    try:
        check_schema(db)
    finally:
        db.close()
