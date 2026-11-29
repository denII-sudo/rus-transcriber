"""БД-8б (а): вопрос человеку до запуска, если запись лежит в облачной папке, и его ответы.

Документы записи (стенограмма, конспект) пишутся в подпапку рядом с аудио, `<имя>.rus-transcriber`. В облачной
папке клиент синхронизации их выгрузит. Поэтому до запуска спрашиваем человека: класть документы рядом — для этой
папки с аудио или для всех папок этого облака (слово владельца «Спрашивать раз на папку»; «запоминать ответ за папкой
с аудио, а кнопка «для всех» — для всего облака клиента» — «Да, так»). Хранится только «да»; «нет» — отказ запуска
с советом, ответ не записывается, при следующем запуске вопрос повторится. Режима «только в базе» пока нет (БД-8б (б)).

Отвечает только человек: окно подтверждения (MCP), терминал (rt.py) или кнопка локального экрана. При
confirm_mode=off запуск идёт, но ответ не записывается: это не слово человека. Неполная проверка папки — без
вопроса, предупреждение в ответе запуска. Сетевой диск — отказ: документы там не пишутся (storage.check_local_path).
"""
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cloudpaths

SCOPES = ("folder", "client")
HOW_HUMAN = ("dialog", "terminal", "screen")

_BACKUP_DONE = {}


class CloudQuestion(Exception):
    """Запуск не начат: нужен ответ человека. question — что спросить (без пути в тексте)."""

    def __init__(self, question):
        super().__init__(question["text"])
        self.question = question


class CloudRefusal(Exception):
    """Запуск не начат: в этом месте документы записи не пишутся (сетевой диск)."""


def folder_of(audio_path):
    """Папка с аудио без разрешения ссылок: сетевой путь распознаётся до обращения к серверу (O268-1)."""
    return Path(os.path.abspath(Path(audio_path).expanduser())).parent


def folder_key(folder):
    return os.path.normcase(str(folder))


def client_key(client):
    return (client or "").strip().casefold()


def _where(info):
    client = info.get("client")
    if info.get("basis") == "name":
        return (f"в папке, которая по имени похожа на облачную ({client}); если эта папка не синхронизируется, "
                "можно ответить «да»")
    return f"в облачной папке {client}" if client else "в облачной папке"


def check(store, audio_path):
    """Что нужно до запуска записи audio_path.

    {"state": "ok"} — можно (папка не облачная или ответ уже есть); {"state": "ok", "warning": текст} — можно, но
    проверка папки неполная; {"state": "ask", ...} — нужен ответ человека; сетевой диск — CloudRefusal."""
    folder = folder_of(audio_path)
    info = cloudpaths.classify(folder)
    kind = info.get("kind")
    if kind == cloudpaths.NETWORK:
        raise CloudRefusal("Запись лежит на сетевом диске: документы записи там не пишутся, обработка не запущена. "
                           "Скопируйте запись на локальный диск и запустите оттуда.")
    if kind == cloudpaths.UNKNOWN:
        if info.get("basis"):            # проверка не довелась (сбой признака): предупреждаем, но не спрашиваем
            return {"state": "ok", "warning": "Не удалось до конца проверить, не облачная ли папка с записью: "
                                              "если она синхронизируется, документы записи рядом с аудио тоже "
                                              "выгрузятся в облако."}
        return {"state": "ok"}
    if kind != cloudpaths.CLOUD:
        return {"state": "ok"}
    client = info.get("client") or ""
    try:                                 # ключ — настоящая папка: та же папка через ссылку получает тот же ответ
        folder = Path(audio_path).expanduser().resolve().parent
    except (OSError, RuntimeError):
        pass
    fkey = folder_key(folder)
    if store.cloud_decision("folder", fkey) is not None:
        return {"state": "ok"}
    if client and store.cloud_decision("client", client_key(client)) is not None:
        return {"state": "ok"}
    scopes = ["folder", "client"] if client else ["folder"]
    text = (f"Запись лежит {_where(info)}. Документы записи (стенограмма, конспект) программа кладёт рядом с аудио, "
            "в подпапку «<имя записи>.rus-transcriber», и клиент синхронизации выгрузит их в облако. Нужен ответ "
            "человека: класть документы рядом — для этой папки"
            + (f" или для всех папок {client}" if client else "")
            + " — или не запускать (перенесите запись в локальную папку вне облака и запустите оттуда). "
            "Режима «без файлов рядом» пока нет.")
    return {"state": "ask", "client": client, "basis": info.get("basis") or "", "folder": fkey,
            "scopes": scopes, "text": text}


def require(store, audio_path, answer=None):
    """Проверка перед запуском. answer — {"scope": "folder"|"client", "how": "dialog"|"terminal"|"screen"|"off"}:
    ответ, полученный слоем управления от человека (или режим off). Без нужного ответа — CloudQuestion.

    Возвращает (warnings, allowed): allowed=True — запуск разрешён ответом без записи (off) или записанным."""
    state = check(store, audio_path)
    if state["state"] == "ok":
        return ([state["warning"]] if state.get("warning") else []), False
    if not answer:
        raise CloudQuestion(state)
    scope, how = answer.get("scope"), answer.get("how")
    if scope not in state["scopes"]:
        raise CloudQuestion(state)
    if how == "off":
        return ["Ответ о документах в облачной папке не записан: подтверждения выключены (confirm_mode=off), это "
                "не слово человека; при следующем запуске вопрос повторится."], True
    if how not in HOW_HUMAN:
        raise CloudQuestion(state)
    ensure_table(store)
    key = state["folder"] if scope == "folder" else client_key(state["client"])
    store.record_cloud_decision(scope, key, state["client"], state["basis"], how)
    return [], True


def prepare_folder(store, audio_path, out_dir, cloud_allowed=False):
    """worker.py до создания `<имя>.rus-transcriber`: папка создаётся только после проверок, которые её примут.

    Облачная папка — с ответом человека или разрешением запуска (cloud_allowed: ответ дан при запуске, в том числе
    при confirm_mode=off); место — локальный диск без запрещённых ссылок (documents.checked_root папки с аудио).
    Отказ — RuntimeError по-русски, папка не создана."""
    import documents
    if not cloud_allowed:
        try:
            require(store, audio_path)
        except CloudQuestion as ex:
            raise RuntimeError("Документы записи не созданы: " + str(ex)) from None
        except CloudRefusal as ex:
            raise RuntimeError(str(ex)) from None
    try:
        documents.checked_root(Path(audio_path).parent)
    except ValueError as ex:
        raise RuntimeError("Папку документов рядом с записью создать нельзя: это место программа не принимает "
                           f"({ex}). Скопируйте запись в локальную папку.") from None
    Path(out_dir).mkdir(exist_ok=True)


def summary_lines(question, scope):
    """Что видит человек в окне подтверждения или в терминале."""
    client = question.get("client")
    target = (f"во всех папках {client}" if scope == "client" else "в этой папке с аудио")
    return [question["text"], "",
            f"Ответ «да»: класть документы записей рядом с аудио {target}; ответ запомнится, вопрос больше не "
            "появится. «Нет» — обработка не запускается, ничего не записывается."]


def ensure_table(store):
    """Таблица ответов в базе до БД-8б: резерв базы в db-backups, потом пустая таблица (образец ensure_hypotheses).

    Ничего не переносит, не переписывает и не удаляет. Резерв не удался — исключение без создания таблицы: ответ не
    записан, запуск не начат. Резерв удался, а таблица не создалась — следующий вызов только создаёт таблицу."""
    if store.has_cloud_decisions():
        return
    import recordings
    key = recordings._review_events_key(store)
    done = _BACKUP_DONE.get(key)
    if done is None or not done.is_file():
        folder = recordings.review_events_backup_dir(store)
        folder.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = folder / f"state-before-cloud-decisions-{stamp}.sqlite3"
        if target.exists():
            target = folder / f"state-before-cloud-decisions-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3"
        store.backup(target, allow_damaged_copies=True)
        _BACKUP_DONE[key] = target
        print("[cloud-decisions] перед таблицей ответов сделан резерв базы (db-backups)", file=sys.stderr, flush=True)
    store.create_cloud_decisions_table()
