"""БД-4(б): автоматический резерв базы раз в рабочий день, прореживание «чересполосицей» и вопрос о пределе.

Решения владельца (28.11.2026, записаны в журнале решений проекта):
  * при первом запуске программы за рабочий день снимается копия, датированная днём последней записи в базу
    (рабочий день начинается в 04:00: запись в 03:59 — вчера); время последней записи — по столбцам времени таблиц;
  * 10 копий, но не больше `db_backup_max_gb` ГБ (по умолчанию 1; ГБ = 2**30 байт, как в Проводнике);
  * предел достигнут: каждый шаг удаляет одну копию — вторую по старшинству, дальше через одну (И-1а), пока кандидат
    не попадёт в три свежие; потом вопрос человеку при каждом запуске, до ответа скользит окно: удаляется четвёртая по
    свежести копия. Самая старая и три свежие не удаляются никогда; если они не помещаются в предел, они хранятся
    сверх него и сразу задаётся вопрос;
  * время последней записи копии равно времени самой свежей копии — шага нет; тот же рабочий день, время позже —
    копия дня заменяется (новая сначала публикуется, прежняя уходит под `.replaced-*` и удаляется после сверки хэша).

Что здесь удаляется. Только файлы из описи (`db-backups/auto/manifest.json`) с именем `state-ГГГГ-ММ-ДД[-N].sqlite3`,
`….replaced-<32hex>` и свои временные `.new-<32hex>.sqlite3`, и только после сверки размера и хэша с описью. Чужие
файлы, резервы перед обновлением таблиц, ручные резервы, ссылки и junction не трогаются. При неопределённости (опись
не читается, размер или хэш не совпал, курсор прореживания потерян) удаление останавливается и пишется неудача.

Снимок делается синхронно, до первой записи процесса и до переходов схемы; проверка и ротация идут в фоне.
Блокировка `.lock` в папке — один запуск за раз (второй процесс шага не повторяет).
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jobslots
import storage

MAX_COPIES = 10
FRESH = 3                          # свежие копии, которые не удаляются никогда (и самая старая)
DAY_SHIFT = timedelta(hours=4)     # граница рабочего дня
MAX_SUSPECT = 3
GIB = 2 ** 30
DEFAULT_LIMIT_GB = 1.0
MANIFEST = "manifest.json"
_COPY = r"state-\d{4}-\d{2}-\d{2}(?:-\d+)?\.sqlite3"
COPY_RE = re.compile(f"^{_COPY}$")
REPLACED_RE = re.compile(f"^{_COPY}\\.replaced-[0-9a-f]{{32}}$")
NEW_RE = re.compile(r"^\.new-[0-9a-f]{32}\.sqlite3(?:-wal|-shm|-journal)?$")
SUSPECT_RE = re.compile(r"^state-\d{4}-\d{2}-\d{2}-[0-9a-f]{8}\.sqlite3$")
COUNTED = ("recordings", "transcript_revisions", "review_revisions", "operations", "document_versions",
           "conspect_revisions", "review_events")
# Столбцы времени записи (схема v4). Таблицы очередей и мест документов, найденных конфликтов и регистрации корней
# времени не имеют: изменения только в них копию не вызывают (принятая цена, вариант А решения 28.11.2026).
_TIMES = {"operations": ("created_at",), "conspect_revisions": ("created_at",), "review_events": ("created_at",),
          "materialization_events": ("created_at",), "hypotheses": ("created_at",),
          "workflow_requests": ("created_at", "updated_at"), "workflow_policy_versions": ("created_at",),
          "workflow_assessments": ("created_at",), "workflow_verifications": ("created_at",),
          "workflow_model_parts": ("created_at",), "workflow_question_slots": ("created_at",),
          "workflow_runs": ("created_at", "updated_at"), "workflow_steps": ("created_at", "updated_at"),
          "local_users": ("created_at", "updated_at")}
FAILURES = {
    "database_damaged": "база не прошла проверку целостности: копия не делалась, прежние копии не удалялись",
    "snapshot_failed": "снять копию базы не удалось",
    "no_space": "на диске не хватает места для новой копии",
    "copy_invalid": "новая копия не прошла проверку и не сохранена",
    "suspect_copy": "новая копия подозрительна (меньше данных, чем в предыдущей): она отложена в папку suspect, "
                    "ничего не удалено",
    "manifest_unreadable": "опись автоматических копий не читается: ничего не удалялось и не делалось",
    "manifest_missing": "в папке есть копии, а описи нет: ничего не удалялось и не делалось",
    "manifest_mismatch": "файл копии не совпал с описью: ничего не удалялось",
    "other_database": "опись относится к другой базе: ничего не удалялось и не делалось",
    "rotation_stopped": "прореживание остановлено: состояние описи неясно, ничего не удалялось",
    "no_room": "прежние копии не удаётся прореживать, новая не добавлена, чтобы не заполнить диск",
    "unexpected": "авторезерв не выполнен из-за непредвиденной ошибки",
}
_SEEN = set()                      # (путь базы, рабочий день): за процесс шаг пробуется один раз


class Stop(Exception):
    """Остановка с названным видом неудачи; ничего при этом не удаляется."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def parse_time(text):
    value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def workday(moment, tz=None):
    """Рабочий день момента: местная дата от (момент − 4 ч) по стенным часам; 03:59 — вчера, 04:00 — сегодня."""
    return (moment.astimezone(tz).replace(tzinfo=None) - DAY_SHIFT).date()


def last_write(db):
    """Самое позднее время записи в базе (UTC) по столбцам времени таблиц или None."""
    found = []
    for table, columns in _TIMES.items():
        if storage._has_table(db, table):
            for column in columns:
                value = db.execute(f"SELECT max({column}) FROM {table}").fetchone()[0]
                if value:
                    found.append(parse_time(value))
    return max(found) if found else None


def summary(db):
    counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] if storage._has_table(db, table) else 0
              for table in COUNTED}
    return {"counts": counts,
            "installations": sorted(row[0] for row in db.execute("SELECT installation_id FROM installations"))}


def suspicion(last, now_summary, fresh):
    """Почему новая копия подозрительна по сравнению с самой свежей (None — всё в порядке). Смена набора установок
    (восстановление из резерва) начинает сравнение заново: после него строк может быть законно меньше."""
    if fresh is None or now_summary["installations"] != fresh["summary"]["installations"]:
        return None
    if last < parse_time(fresh["last_write"]):
        return "время последней записи раньше, чем у предыдущей копии"
    lower = [table for table, count in now_summary["counts"].items() if count < fresh["summary"]["counts"].get(table, 0)]
    return ("в таблицах стало меньше строк: " + ", ".join(lower)) if lower else None


def assert_deletable(copies, victim):
    """Последняя защита перед удалением: самая старая и три свежие, копия с незавершённой заменой и файл вне шаблона
    имён не удаляются ни при каких ошибках выше."""
    keep = {copies[0]["seq"], *(copy["seq"] for copy in copies[-FRESH:])}
    if victim["seq"] in keep or victim.get("pending_replace") or not COPY_RE.match(victim["file"]):
        raise Stop("rotation_stopped")


def choose_victim(copies, thin):
    """Какую копию удалить на этом шаге: (копия или None, новое состояние прохода). copies — по возрастанию seq,
    с только что добавленной. Проход (И-1а): кандидат — копия сразу за курсором; кандидат из защищённых завершает
    проход. После прохода скользит окно: удаляется четвёртая по свежести копия."""
    protected = {copies[0]["seq"], *(copy["seq"] for copy in copies[-FRESH:])}
    if not thin["done"]:
        order = [copy["seq"] for copy in copies]
        cursor = order[0] if thin["cursor"] is None else thin["cursor"]
        if cursor not in order:
            raise Stop("rotation_stopped")
        index = order.index(cursor) + 1
        if index < len(copies) and copies[index]["seq"] not in protected:
            following = copies[index + 1]["seq"] if index + 1 < len(copies) else None
            return copies[index], {"cursor": following, "done": False}
        thin = {"cursor": None, "done": True}
    if len(copies) > FRESH + 1:
        return copies[-(FRESH + 1)], thin
    return None, thin


def _is_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda item: False)(path)


def _digest(path):
    sha, size = hashlib.sha256(), 0
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            sha.update(block)
            size += len(block)
    return size, sha.hexdigest()


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat()


def limit_bytes():
    import settings
    return int(settings.load_config().get("db_backup_max_gb", DEFAULT_LIMIT_GB) * GIB)


def _blank(store_id):
    return {"version": 1, "store_id": store_id, "seq": 0, "checked_workday": None, "copies": [], "suspects": [],
            "thin": {"cursor": None, "done": False}, "question": None, "failure": None, "last_ok": None}


def load_manifest(folder):
    """Опись или None (папка без копий). Нечитаемая опись и копии без описи — Stop: опись не угадывается и не
    пересоздаётся (восстановить её по файлам может только человек)."""
    path = Path(folder) / MANIFEST
    if not path.exists():
        if any(COPY_RE.match(item.name) for item in Path(folder).iterdir()):
            raise Stop("manifest_missing")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["version"] == 1 and isinstance(data["thin"], dict) and isinstance(data["seq"], int)
        for entry in data["copies"]:
            assert COPY_RE.match(entry["file"]) and isinstance(entry["seq"], int) and isinstance(entry["size"], int)
            assert isinstance(entry["sha256"], str) and entry["state"] in ("ok", "publishing")
            parse_time(entry["last_write"])
            assert isinstance(entry["summary"]["counts"], dict) and isinstance(entry["summary"]["installations"], list)
        for entry in data["suspects"]:
            assert SUSPECT_RE.match(entry["file"])
        order = [entry["seq"] for entry in data["copies"]]
        assert order == sorted(set(order))
    except (OSError, ValueError, KeyError, TypeError, AssertionError, AttributeError):
        raise Stop("manifest_unreadable") from None
    return data


def save_manifest(folder, data):
    folder = Path(folder)
    temp = folder / f"{MANIFEST}.tmp-{uuid.uuid4().hex}"
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, folder / MANIFEST)


class _Auto:
    """Один запуск под блокировкой папки: опись, снимок, проверка, шаг, ротация."""

    def __init__(self, folder, now, tz, limit):
        self.folder, self.now, self.tz, self.limit = Path(folder), now, tz, limit
        self.m = None
        self.today = workday(now, tz).isoformat()

    def save(self):
        save_manifest(self.folder, self.m)

    def fail(self, kind):
        self.m["failure"] = {"kind": kind, "when": _iso(self.now)}

    def succeed(self, workday_, last):
        self.m.update(checked_workday=self.today, failure=None, last_ok={
            "when": _iso(self.now), "workday": workday_, "last_write": _iso(last)})

    # ----- начало: синхронная часть -----
    def begin(self, path):
        """Опись, восстановление после прерывания и снимок. -> временный файл копии или None."""
        try:
            self.m = load_manifest(self.folder)
        except Stop as stop:               # опись не читается: её не перезаписываем, неудачу покажет status()
            print(f"[резерв базы] {FAILURES[stop.kind]}", file=sys.stderr, flush=True)
            return None
        try:
            if self.m is not None:
                self.recover()
        except Stop as stop:               # опись цела, но не сходится с файлами: только отметка неудачи, файлы целы
            print(f"[резерв базы] {FAILURES[stop.kind]}", file=sys.stderr, flush=True)
            self.m = load_manifest(self.folder)
            self.fail(stop.kind)
            self.save()
            return None
        if self.m is not None and self.m["checked_workday"] == self.today:
            self.say_question()
            return None
        try:
            store = storage.open_store(path)
        except storage.Busy:
            return None
        except storage.DatabaseDamaged:
            self.m = self.m or _blank(None)
            self.fail("database_damaged")
            self.save()
            return None
        staged = self.folder / f".new-{uuid.uuid4().hex}.sqlite3"
        try:
            store_id = store.db.execute("SELECT store_id FROM store_meta").fetchone()[0]
            if self.m is None:
                self.m = _blank(store_id)
            elif self.m["store_id"] not in (None, store_id) and self.m["copies"]:
                self.fail("other_database")
                self.save()
                return None
            self.m["store_id"] = store_id
            if shutil.disk_usage(self.folder).free < Path(path).stat().st_size * 1.2 + (64 << 20):
                self.fail("no_space")
                self.save()
                return None
            store.snapshot(staged)
        except (OSError, sqlite3.Error, storage.StorageError):
            storage._remove_unpublished(staged)
            self.fail("snapshot_failed")
            self.save()
            return None
        finally:
            store.close()
        self.say_question()
        return staged

    def say_question(self):
        if self.m and self.m.get("question"):
            print("[резерв базы] нужен ответ человека: " + question_text(self.m, self.limit), file=sys.stderr, flush=True)

    # ----- после прерывания -----
    def recover(self):
        m, folder = self.m, self.folder
        for entry in list(m["copies"]):
            path = folder / entry["file"]
            if entry.get("pending_replace"):
                self._recover_replace(entry, entry["pending_replace"])
            elif entry["state"] == "publishing":
                if path.exists() and _digest(path)[1] == entry["sha256"]:
                    entry["state"] = "ok"
                elif not path.exists():
                    m["copies"].remove(entry)
                    continue
                else:
                    raise Stop("manifest_mismatch")
            entry.pop("deleting", None)         # удаление не доведено: копия остаётся, решение повторится по правилам
            if not path.exists():
                m["copies"].remove(entry)      # файла нет — угрожать нечему
            elif path.stat().st_size != entry["size"]:
                raise Stop("manifest_mismatch")
        for item in folder.iterdir():           # свои временные файлы: под блокировкой другого владельца у них нет
            if NEW_RE.match(item.name) and item.is_file() and not _is_link(item):
                try:
                    item.unlink()
                except OSError:
                    pass
        self.save()

    def _recover_replace(self, entry, pending):
        path, old = self.folder / entry["file"], self.folder / pending["old_file"]
        if path.exists() and _digest(path)[1] == pending["new"]["sha256"]:      # новая уже опубликована: довести
            entry.update(pending["new"])
            self._drop(pending["old_file"], pending["old_sha256"])
        elif not path.exists() and old.exists():                                # прежняя отложена, новой нет: вернуть
            os.rename(old, path)
        elif not (path.exists() and _digest(path)[1] == entry["sha256"]):       # и не «ничего не началось»
            raise Stop("manifest_mismatch")
        entry.pop("pending_replace")

    def _drop(self, name, sha):
        """Удалить наш `.replaced-*`, только если он совпал с хэшем прежней копии."""
        path = self.folder / name
        if REPLACED_RE.match(name) and path.is_file() and not _is_link(path) and _digest(path)[1] == sha:
            path.unlink()

    # ----- фон: проверка и шаг -----
    def finish(self, staged, lock):
        try:
            try:
                self.step(staged)
            except Stop as stop:
                self.fail(stop.kind)
            except storage.StorageError:
                self.fail("copy_invalid")
                self.m["checked_workday"] = self.today        # повтор в тот же день дал бы то же самое
            except (OSError, sqlite3.Error, ValueError) as ex:
                print(f"[резерв базы] {type(ex).__name__}", file=sys.stderr, flush=True)
                self.fail("unexpected")
            storage._remove_unpublished(staged)
            try:
                self.save()
            except OSError:
                pass
        finally:
            lock.close()

    def step(self, staged):
        m = self.m
        storage.validate_copy(staged, allow_damaged_copies=True)
        storage._release_wal_files(staged)
        db = storage._connect_readonly(staged)
        try:
            last, found = last_write(db), summary(db)
        finally:
            db.close()
        size, sha = _digest(staged)
        fresh = m["copies"][-1] if m["copies"] else None
        day = workday(last, self.tz).isoformat()
        new = {"workday": day, "last_write": _iso(last), "size": size, "sha256": sha, "created": _iso(self.now),
               "summary": found}
        if fresh is not None and last == parse_time(fresh["last_write"]):
            return self.succeed(fresh["workday"], last)                # изменений нет: шага нет
        reason = suspicion(last, found, fresh)
        if reason:
            return self.suspect(staged, day, reason)
        restored = fresh is not None and found["installations"] != fresh["summary"]["installations"]
        if fresh is not None and not restored and day == fresh["workday"]:
            self.replace(staged, fresh, new)
        else:
            self.add(staged, new)
        self.succeed(day, last)
        self.rotate()

    def suspect(self, staged, day, reason):
        """Подозрительная копия отдельно, ничего не удаляется; человек видит предупреждение."""
        m = self.m
        self.m["checked_workday"] = self.today
        self.fail("suspect_copy")
        if len(m["suspects"]) >= MAX_SUSPECT:
            return
        folder = self.folder / "suspect"
        folder.mkdir(exist_ok=True)
        name = f"state-{day}-{uuid.uuid4().hex[:8]}.sqlite3"
        os.rename(staged, folder / name)
        m["suspects"].append({"file": name, "workday": day, "reason": reason, "created": _iso(self.now)})

    def add(self, staged, new):
        m = self.m
        total = sum(copy["size"] for copy in m["copies"])
        if len(m["copies"]) > MAX_COPIES or (len(m["copies"]) > FRESH + 1 and total + new["size"] > 2 * self.limit):
            raise Stop("no_room")             # ротация не справляется: диск не наполняем
        taken = {copy["file"] for copy in m["copies"]}
        name = f"state-{new['workday']}.sqlite3"
        if name in taken or (self.folder / name).exists():
            name = f"state-{new['workday']}-{m['seq'] + 1}.sqlite3"
        m["seq"] += 1
        entry = {**new, "file": name, "seq": m["seq"], "state": "publishing"}
        m["copies"].append(entry)
        self.save()
        try:
            how = storage.publish_new_file(staged, self.folder / name)
        except BaseException:
            m["copies"].remove(entry)
            self.save()
            raise
        if how == "link":
            staged.unlink()
        entry["state"] = "ok"
        self.save()

    def replace(self, staged, old, new):
        """Копия того же рабочего дня заменяется более новой: прежняя не пропадает, пока новая не опубликована."""
        folder = self.folder
        aside = f"{old['file']}.replaced-{uuid.uuid4().hex}"
        old["pending_replace"] = {"old_file": aside, "old_sha256": old["sha256"], "new": new}
        self.save()
        os.rename(folder / old["file"], folder / aside)
        try:
            how = storage.publish_new_file(staged, folder / old["file"])
        except BaseException:
            if not (folder / old["file"]).exists():
                os.rename(folder / aside, folder / old["file"])
            old.pop("pending_replace")
            self.save()
            raise
        if how == "link":
            staged.unlink()
        previous = old["pending_replace"]["old_sha256"]
        old.update(new)
        old.pop("pending_replace")
        self.save()
        self._drop(aside, previous)             # прежняя копия дня — только после публикации новой и записи в опись

    # ----- ротация -----
    def rotate(self):
        m = self.m
        while len(m["copies"]) > MAX_COPIES or sum(copy["size"] for copy in m["copies"]) > self.limit:
            victim, m["thin"] = choose_victim(m["copies"], m["thin"])
            if victim is None:                 # малый предел: четыре защищённые копии хранятся сверх предела
                m["question"] = m["question"] or {"since": _iso(self.now), "reason": "small"}
                break
            if m["thin"]["done"]:
                m["question"] = m["question"] or {"since": _iso(self.now), "reason": "limit"}
            self.delete(victim)
        self.save()

    def delete(self, victim):
        m = self.m
        assert_deletable(m["copies"], victim)
        path = self.folder / victim["file"]
        if path.exists():
            if _is_link(path) or not path.is_file():
                raise Stop("rotation_stopped")
            if _digest(path) != (victim["size"], victim["sha256"]):
                raise Stop("manifest_mismatch")
            victim["deleting"] = True
            self.save()
            path.unlink()
        m["copies"].remove(victim)
        self.save()


# ----- вопрос о пределе, состояние, ответы, точка входа -----
def question_text(m, limit):
    copies = m["copies"]
    head = (f"Резервы базы достигли предела {limit / GIB:g} ГБ: хранится {len(copies)} копий, самая старая — от "
            f"{copies[0]['workday']}. " if copies else "Резервы базы достигли предела. ")
    if (m.get("question") or {}).get("reason") == "small":
        head += ("Меньше четырёх копий (самая старая и три свежие) программа хранить не может, поэтому они лежат "
                 "сверх предела. ")
    biggest = max((copy["size"] for copy in copies), default=0)
    return (head + f"Выберите: поднять предел (для {MAX_COPIES} копий при нынешнем размере базы нужно ≈"
            f"{MAX_COPIES * biggest / GIB:.1f} ГБ); проредить ещё раз (интервал между старыми копиями станет вдвое "
            "больше); оставить как есть (спрошу при следующем запуске).")


def _folder(path=None):
    import paths
    return Path(path or paths.STATE_DB).parent / "db-backups" / "auto"


def status(path=None):
    """Состояние для экрана и самопроверки: копии, последняя удача и неудача, вопрос. Только чтение, без путей."""
    limit = limit_bytes()
    out = {"limit_gb": limit / GIB, "copies": [], "suspects": 0, "last_ok": None, "failure": None, "question": None,
           "problem": None}
    folder = _folder(path)
    try:
        m = load_manifest(folder) if folder.is_dir() else None
    except Stop as stop:
        out["problem"] = FAILURES[stop.kind]
        return out
    if m is None:
        return out
    out.update(copies=[{"workday": c["workday"], "size": c["size"], "last_write": c["last_write"]}
                       for c in m["copies"]], suspects=len(m["suspects"]), last_ok=m["last_ok"])
    if m["failure"]:
        reason = FAILURES.get(m["failure"]["kind"], m["failure"]["kind"])
        if m["failure"]["kind"] == "suspect_copy" and m["suspects"]:
            reason += f" ({m['suspects'][-1]['reason']})"
        out["failure"] = {**m["failure"], "text": reason}
    if m["question"]:
        out["question"] = {**m["question"], "text": question_text(m, limit)}
    return out


def answer(choice, limit_gb=None, path=None):
    """Ответ человека на вопрос о пределе: raise (новый предел в ГБ), thin (ещё один проход), keep (оставить)."""
    if choice not in ("raise", "thin", "keep"):
        raise ValueError("ответ: raise, thin или keep")
    if choice == "raise" and not (isinstance(limit_gb, (int, float)) and not isinstance(limit_gb, bool)
                                  and 0.1 <= limit_gb <= 1024):
        raise ValueError("предел резервов — число гигабайт от 0,1 до 1024")
    folder = _folder(path)
    if not folder.is_dir():
        raise ValueError("автоматических резервов ещё нет")
    with open(folder / ".lock", "a+b") as lock:
        if not jobslots._try_lock(lock):
            raise ValueError("авторезерв сейчас идёт; повторите через минуту")
        try:
            m = load_manifest(folder)
        except Stop as stop:
            raise ValueError(FAILURES[stop.kind]) from None
        if m is None:
            raise ValueError("автоматических резервов ещё нет")
        if choice == "raise":
            import settings
            settings.update(db_backup_max_gb=float(limit_gb))
        if choice != "keep":
            m["thin"], m["question"] = {"cursor": None, "done": False}, None
            save_manifest(folder, m)
    return status(path)


def launch(path=None, *, background=True, now=None, tz=None, limit=None):
    """Точка входа процесса (сервер, экран, rt.py): первый запуск за рабочий день снимает копию. Никогда не бросает.
    -> фоновый поток (если запущен) или None."""
    try:
        import paths
        import settings
        path = Path(path or paths.STATE_DB)
        if settings.load_config().get("db_backup_auto", True) is False or not path.is_file():
            return None
        now = now or datetime.now(timezone.utc)
        auto = _Auto(_folder(path), now, tz, limit or limit_bytes())
        if (str(path), auto.today) in _SEEN:
            return None
        _SEEN.add((str(path), auto.today))
        folder = auto.folder
        if _is_link(folder.parent) or _is_link(folder):
            raise OSError("db-backups — ссылка")
        folder.mkdir(parents=True, exist_ok=True)
        lock = open(folder / ".lock", "a+b")
        if not jobslots._try_lock(lock):         # другой процесс уже делает шаг
            lock.close()
            return None
        try:
            staged = auto.begin(path)
        except BaseException:
            lock.close()
            raise
        if staged is None:
            lock.close()
            return None
        if not background:
            auto.finish(staged, lock)
            return None
        thread = threading.Thread(target=auto.finish, args=(staged, lock))     # не демон: шаг дописывается до конца
        thread.start()
        return thread
    except Exception as ex:
        print(f"[резерв базы] авторезерв не выполнен: {type(ex).__name__}", file=sys.stderr, flush=True)
        return None
