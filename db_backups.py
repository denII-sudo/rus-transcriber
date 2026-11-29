"""Чистые правила даты и прореживания автоматических резервов.

Эти функции не создают и не удаляют файлы: вызывающий обязан отдельно проверить опись,
целостность копий и удерживать межпроцессный замок на весь период работы с ними.
"""
from datetime import datetime, timedelta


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
