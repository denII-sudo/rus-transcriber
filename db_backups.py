"""Чистые правила даты и прореживания автоматических резервов.

Эти функции не создают и не удаляют файлы: вызывающий обязан отдельно проверить опись,
целостность копий и удерживать межпроцессный замок на весь период работы с ними.
"""
import hashlib
import json
import re
import stat
from datetime import datetime, timedelta
from pathlib import Path


_BACKUP_NAME = re.compile(r"state-\d{4}-\d{2}-\d{2}-[0-9a-f]{32}\.sqlite3\Z")


class BackupInventoryError(ValueError):
    """Опись и файлы нельзя безопасно сопоставить: удаление запрещено."""


def _regular_file(path):
    try:
        info = path.lstat()
    except OSError as exc:
        raise BackupInventoryError("файл описи отсутствует или недоступен") from exc
    # Windows junction/symlink и другие reparse points не являются допустимыми резервами.
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise BackupInventoryError("файл описи является ссылкой или не обычный файл")
    return info


def read_inventory(directory):
    """Прочитать и сверить опись с файлами; при любом сомнении запрещает удаление.

    Это только предварительная проверка. Она не заменяет блокировку, проверку нового
    снимка и повторную проверку идентичности файла непосредственно перед удалением.
    """
    directory = Path(directory)
    folder = directory.lstat()
    if not stat.S_ISDIR(folder.st_mode) or getattr(folder, "st_file_attributes", 0) & 0x400:
        raise BackupInventoryError("папка описи является ссылкой или не каталог")
    manifest = directory / "manifest.json"
    _regular_file(manifest)
    try:
        contents = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(contents, dict) or contents.get("version") != 1:
            raise ValueError("unknown inventory version")
        entries = contents["entries"]
        if not isinstance(entries, list):
            raise ValueError("invalid entries")
        numbers, names = [], set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("invalid entry")
            number, name = entry["step"], entry["name"]
            size, digest = entry["size"], entry["sha256"]
            if (type(number) is not int or number < 1 or not isinstance(name, str)
                    or not _BACKUP_NAME.fullmatch(name) or name in names
                    or type(size) is not int or size < 0 or not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                raise ValueError("invalid inventory entry")
            names.add(name)
            numbers.append(number)
            path = directory / name
            info = _regular_file(path)
            if info.st_size != size:
                raise ValueError("backup size mismatch")
            hasher = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(block)
            if hasher.hexdigest() != digest:
                raise ValueError("backup hash mismatch")
        if numbers != sorted(set(numbers)):
            raise ValueError("invalid backup order")
        return contents
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise BackupInventoryError("опись не совпадает с резервами; ничего не удалено") from exc


def workday(moment):
    """Местная дата рабочего дня; с полуночи до 04:00 относится к предыдущему дню."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("an aware datetime is required")
    local = moment.astimezone()
    return (local.replace(tzinfo=None) - timedelta(hours=4)).date()


def rotation_candidate(steps, cursor=0, *, verified=()):
    """Один шаг И-1а; None означает, что безопасного кандидата нет.

    steps — строго возрастающие уникальные номера копий, включая новую проверенную копию.
    cursor — номер последней удалённой при прореживании копии, 0 в начале прохода.
    verified — дополнительные защищённые номера (например, единственная проверенная опора).
    Возвращает (номер или None, новый cursor, нужен вопрос человеку).
    """
    steps = tuple(steps)
    if (any(type(n) is not int or n < 1 for n in steps)
            or list(steps) != sorted(set(steps))
            or type(cursor) is not int or cursor < 0):
        raise ValueError("invalid backup sequence")
    verified = tuple(verified)
    if any(type(n) is not int or n < 1 for n in verified):
        raise ValueError("invalid protected backup")
    protected = set(steps[:1]) | set(steps[-3:]) | set(verified)
    if not set(verified).issubset(steps):
        raise ValueError("unknown protected backup")
    candidates = list(steps[1:-3])
    after = [n for n in candidates if n > cursor]
    if after:
        # Следующая полоса: пропускаем одну сохранённую копию после прежней удалённой.
        if cursor:
            after = [n for n in after if sum(cursor < s < n for s in steps) >= 1]
        if after:
            candidate = after[0]
            if candidate in protected:
                return None, cursor, True
            return candidate, candidate, False
    # Проход закончен: скользящее окно из трёх свежих, но не опора.
    candidate = steps[-4] if len(steps) >= 4 else None
    return (candidate if candidate not in protected else None), cursor, True
