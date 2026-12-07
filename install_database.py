"""Database preparation for installation and read-only db-init checks."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import shutil
from tempfile import NamedTemporaryFile
from uuid import uuid4

import buildinfo
import storage

ENVIRONMENT_INVENTORY = "environment-files.json"


def ordinary_data_path(data):
    data = storage.check_local_path(Path(data))
    if any(buildinfo._linked(path) for path in (data, *data.parents)):
        raise ValueError(f"В пути к папке данных есть ссылка: {data}")
    if data.exists() and not data.is_dir():
        raise ValueError(f"Путь к папке данных занят файлом: {data}")
    return data


def check_empty(data):
    data = ordinary_data_path(data)
    if data.exists() and any(data.iterdir()):
        raise ValueError(f"Папка данных занята: {data}. Укажите новую или пустую папку.")
    return data


def create_store(data):
    data = check_empty(data)
    data.mkdir(parents=True, exist_ok=True)
    data = check_empty(data)
    db = data / "state.sqlite3"
    storage.initialize(db, initial_display_name="").close()
    verify_store(db, snapshot=True)
    return db


def verify_store(db, *, snapshot=False):
    if not db.is_file() or buildinfo._linked(db):
        raise ValueError(f"База записей не найдена или путь является ссылкой: {db}. "
                         "Если база работала раньше, восстановите её из резерва (rt.py db-restore).")
    for suffix in ("-wal", "-shm"):
        if buildinfo._linked(Path(str(db) + suffix)):
            raise ValueError("Служебный файл базы записей является ссылкой.")
    store = storage.open_snapshot_readonly(db) if snapshot else storage.open_store_readonly(db)
    try:
        store.current_identity()
    finally:
        store.close()


def report_for(data):
    db = Path(data) / "state.sqlite3"
    report = {"database": str(db), "check_only": True, "changed": []}
    try:
        verify_store(ordinary_data_path(data) / db.name)
    except (OSError, ValueError, sqlite3.Error, storage.StorageError) as ex:
        return dict(report, case="error", ok=False, message=f"База записей не готова: {ex}")
    return dict(report, case="ready", ok=True, recording_backend="sqlite",
                message=f"База записей v{storage.SCHEMA_VERSION} доступна: {db}.")


def db_init_cli(application, argv):
    parser = argparse.ArgumentParser(prog="rt.py db-init", description="Проверить существующую базу записей.")
    parser.add_argument("--check", action="store_true", help="проверить базу чтением")
    parser.parse_args(argv)
    try:
        data = buildinfo.application_data_directory(application)
    except (OSError, RuntimeError, ValueError) as ex:
        parser.exit(1, str(ex) + "\n")
    report = report_for(data)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["ok"] else 1


def publish_root_files(source, target, old_files):
    for name in buildinfo.INSTALL_ROOT_FILES:
        src, dest = source / name, target / name
        expected = buildinfo.file_hash(src)
        if dest.exists() or buildinfo._linked(dest):
            current = buildinfo.file_hash(dest)
            if current == expected:
                continue
            if current != old_files.get(name):
                raise ValueError(f"Изменённый файл в папке программы: {dest}")
        with NamedTemporaryFile(dir=target, delete=False) as staged:
            temp = Path(staged.name)
            try:
                with src.open("rb") as stream:
                    shutil.copyfileobj(stream, staged)
                staged.flush()
                os.fsync(staged.fileno())
            except BaseException:
                staged.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            if buildinfo.file_hash(temp) != expected:
                raise ValueError(f"Файл поставки изменился при копировании: {src}")
            if dest.exists():
                if buildinfo.file_hash(dest) != old_files.get(name):
                    raise ValueError(f"Файл установки изменился при копировании: {dest}")
                os.replace(temp, dest)
            else:
                os.link(temp, dest)
        finally:
            temp.unlink(missing_ok=True)


def retire_previous_application(target, old_files):
    previous = target / buildinfo.APP_PREVIOUS
    if buildinfo._linked(previous):
        raise ValueError("Резервная папка app.old является ссылкой.")
    if not previous.is_dir():
        return
    for name in old_files:
        if name in buildinfo.INSTALL_ROOT_FILES:
            continue
        path = buildinfo._inside(previous, name)
        if path is not None and buildinfo._regular_file(path) and buildinfo.file_hash(path) == old_files[name]:
            path.unlink()
            parent = path.parent
            while parent != previous:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    try:
        previous.rmdir()
    except OSError as ex:
        # Keep documents and other files if they were never part of our delivery.
        if not any(previous.iterdir()):
            raise ex
        previous.rename(target / f"app-preserved-{uuid4().hex}")



def _record_environment(target, record, journal):
    inventory = target / ENVIRONMENT_INVENTORY
    published = record.get("environment_inventory_sha256")
    if published is not None:
        if not buildinfo._regular_file(inventory) or buildinfo.file_hash(inventory) != published:
            raise ValueError("Состав частной среды изменился после начала установки.")
        return published
    runtime, venv = target / "runtime", target / ".venv"
    present = [component for component in (runtime, venv) if component.exists() or buildinfo._linked(component)]
    if not present:
        return None
    if len(present) != 2 or any(not item.is_dir() or buildinfo._linked(item) for item in present):
        raise ValueError("Неполная пара частной среды.")
    if inventory.exists() or buildinfo._linked(inventory):
        raise ValueError("Чужой перечень частной среды сохранён без изменений.")

    def read_error(error):
        raise error

    for relative in ("cache/pip", "cache/runtime-dl"):
        folder = target / relative
        if any(buildinfo._linked(path) for path in (folder, folder.parent)):
            raise ValueError("Штатная папка кэша является ссылкой.")
        if folder.is_dir():
            present.append(folder)
    files = {}
    for component in present:
        for folder, dirs, names in os.walk(component, followlinks=False, onerror=read_error):
            parent = Path(folder)
            if any(buildinfo._linked(parent / name) for name in (*dirs, *names)):
                raise ValueError("В составе частной среды обнаружена ссылка.")
            for name in names:
                file = parent / name
                if file == runtime / "runtime-info.json":
                    continue
                files[file.relative_to(target).as_posix()] = buildinfo.file_hash(file)
    buildinfo.write_operation_record(inventory, {"schema": 1, "files": files})
    published = buildinfo.file_hash(inventory)
    record["environment_inventory_sha256"] = published
    buildinfo.write_operation_record(journal, record, replace=True)
    return published


def _environment_files(target, manifest):
    expected = manifest.get("environment_inventory_sha256")
    if expected is None:
        return {}
    inventory = target / ENVIRONMENT_INVENTORY
    if (not buildinfo._regular_file(inventory) or inventory.stat().st_size > 32_000_000
            or buildinfo.file_hash(inventory) != expected):
        raise ValueError("Перечень частной среды не соответствует паспорту.")
    data = json.loads(inventory.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("files"), dict):
        raise ValueError("Повреждён перечень частной среды.")
    files = data["files"]
    for name in files:
        pieces = name.split("/")
        component = len(pieces) >= 2 and pieces[0] in ("runtime", ".venv")
        cache = len(pieces) >= 3 and pieces[0] == "cache" and pieces[1] in ("pip", "runtime-dl")
        if (not (component or cache) or ":" in name or "\\" in name
                or any(part in ("", ".", "..") or part.endswith((".", " ")) for part in pieces)
                or not isinstance(files[name], str) or not buildinfo.HASH.fullmatch(files[name])):
            raise ValueError("Недопустимый файл в перечне частной среды.")
    return files


def publish_installation(source, target, data, *, copy_only=False):
    source, target = buildinfo._application_directories(source, target)
    data = ordinary_data_path(buildinfo._verify_data_dir(target, data))
    journal = target / buildinfo.INSTALL_OPERATION
    old = buildinfo._manifest(target)
    current_files = old["files"] if old and old.get("layout") == buildinfo.INSTALL_LAYOUT else {}
    wanted_root = {name: buildinfo.file_hash(source / name) for name in buildinfo.INSTALL_ROOT_FILES}
    record = None
    if journal.exists() or buildinfo._linked(journal):
        if not buildinfo._regular_file(journal) or journal.stat().st_size > 8192:
            raise ValueError("Повреждена запись операции установки.")
        record = json.loads(journal.read_text(encoding="utf-8"))
        if (record.get("schema") != 1 or Path(record["target_dir"]) != target
                or Path(record["data_dir"]) != data):
            raise ValueError("Запись операции не соответствует путям установки.")
    if record is None or record.get("action") == "prepare-app":
        if record is not None and (Path(record["source_dir"]) != source or record.get("copy_only") != copy_only):
            raise ValueError("Повторите подготовку из той же поставки и в том же режиме.")
        if not current_files and not copy_only:
            check_empty(data)
        elif current_files and Path(old["data_dir"]) != data:
            raise ValueError("Папка данных отличается от пути в паспорте установки.")
        buildinfo.begin_application_switch(source, target, data, bootstrap=True, preparation=record)
        record = json.loads(journal.read_text(encoding="utf-8"))
    expected = buildinfo._application_files(source)
    if (record.get("schema") != 1 or record.get("action") != "switch-app"
            or Path(record["target_dir"]) != target or Path(record["data_dir"]) != data
            or record.get("application_sha256") != buildinfo.payload_hash(expected)):
        raise ValueError("Запись операции не соответствует путям или составу поставки.")
    buildinfo.resume_application_switch(target, record, expected)
    if "root_files" not in record:
        record["root_files"] = wanted_root
        record["copy_only"] = copy_only
        record["previous_files"] = current_files
        buildinfo.write_operation_record(journal, record, replace=True)
    if record.get("root_files") != wanted_root or record.get("copy_only") != copy_only:
        raise ValueError("Состав корневых файлов или режим изменился после начала установки.")
    if not copy_only and record["previous_manifest_sha256"] is None:
        db = data / "state.sqlite3"
        if db.exists() or buildinfo._linked(db):
            if record.get("database_sha256") != buildinfo.file_hash(db):
                raise ValueError(f"Нельзя подтвердить, что база {db} создана этой установкой.")
            verify_store(db, snapshot=True)
        else:
            db = create_store(data)
            record["database_sha256"] = buildinfo.file_hash(db)
            buildinfo.write_operation_record(journal, record, replace=True)
    publish_root_files(source, target, record["previous_files"])
    confirmed_old = (current_files if current_files and
                     buildinfo.file_hash(target / buildinfo.MANIFEST) == record["previous_manifest_sha256"] else {})
    environment_sha = old.get("environment_inventory_sha256") if old else None
    if not copy_only:
        if environment_sha is not None:
            _environment_files(target, old)
        elif record["previous_manifest_sha256"] is None:
            environment_sha = _record_environment(target, record, journal)
    summary = buildinfo.write_manifest(source, target, data_dir=data, environment_sha256=environment_sha)
    if confirmed_old:
        retire_previous_application(target, confirmed_old)
    journal.unlink()
    return summary


def check_installed_application(target, data, *, copy_only=False):
    data = ordinary_data_path(buildinfo._verify_data_dir(target, data))
    manifest = buildinfo._manifest(target)
    if (not manifest or manifest.get("layout") != buildinfo.INSTALL_LAYOUT
            or Path(manifest["data_dir"]) != data
            or buildinfo._installed_hashes(target, manifest["files"]) != manifest["files"]):
        raise ValueError("Паспорт, папка данных или состав установки не прошли проверку.")
    db = data / "state.sqlite3"
    if not copy_only and (db.exists() or buildinfo._linked(db)):
        if not buildinfo._regular_file(db):
            raise ValueError("База установленной копии не является обычным файлом.")
        for suffix in ("-wal", "-shm"):
            if buildinfo._linked(Path(str(db) + suffix)):
                raise ValueError("Служебный файл базы является ссылкой.")
        store = storage.open_immutable_snapshot(db)
        try:
            if store.journal_ignored:
                raise ValueError("У базы остался журнал незавершённых записей. Сначала проверьте её в программе.")
            store.current_identity()
        finally:
            store.close()
    return {}


def uninstall_report(target, data):
    target = target.absolute()
    data = ordinary_data_path(buildinfo._verify_data_dir(target, data))
    if (not target.is_dir() or any(buildinfo._linked(p) for p in (target, *target.parents))
            or any((p / ".git").exists() or buildinfo._linked(p / ".git") for p in (target, *target.parents))):
        raise ValueError("Папка программы непригодна для удаления.")
    passport_path = target / buildinfo.MANIFEST
    manifest = buildinfo._manifest(target)
    if not manifest or manifest.get("layout") != buildinfo.INSTALL_LAYOUT or Path(manifest["data_dir"]) != data:
        raise ValueError("Нужен подтверждённый паспорт этой установки.")
    if (target / buildinfo.INSTALL_OPERATION).exists() or buildinfo._linked(target / buildinfo.INSTALL_OPERATION):
        raise ValueError("Сначала завершите предыдущую операцию с этой установкой.")
    app = target / "app"
    if buildinfo._linked(app):
        raise ValueError("Папка приложения является ссылкой.")
    removable = {}
    for name, digest in manifest["files"].items():
        path = target / name if name in buildinfo.INSTALL_ROOT_FILES else buildinfo._inside(app, name)
        if path is not None and buildinfo._regular_file(path) and buildinfo.file_hash(path) == digest:
            removable[path.relative_to(target).as_posix()] = digest
    for name, digest in _environment_files(target, manifest).items():
        path = target / name
        if (not any(buildinfo._linked(parent) for parent in path.parents if parent != target)
                and buildinfo._regular_file(path) and buildinfo.file_hash(path) == digest):
            removable[name] = digest
    return {"files": removable, "manifest_sha256": buildinfo.file_hash(passport_path)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--copy-only", action="store_true")
    uninstall = parser.add_mutually_exclusive_group()
    uninstall.add_argument("--check-update", action="store_true")
    uninstall.add_argument("--uninstall-report", action="store_true")
    args = parser.parse_args()
    try:
        if args.check_update:
            summary = check_installed_application(args.target, args.data_dir, copy_only=args.copy_only)
        elif args.uninstall_report:
            summary = uninstall_report(args.target, args.data_dir)
        else:
            if args.source is None:
                parser.error("--source is required for installation")
            summary = publish_installation(args.source, args.target, args.data_dir, copy_only=args.copy_only)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, storage.StorageError) as exc:
        parser.exit(1, f"Установка не завершена: {exc}\n")
    if not args.uninstall_report:
        summary = {key: value for key, value in summary.items() if key not in ("files", "data_dir", "target_dir")}
    print(json.dumps(summary))
