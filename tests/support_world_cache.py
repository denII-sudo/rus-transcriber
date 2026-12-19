"""Подготовленный мир для теста: собрать один раз, а на каждый случай восстанавливать копию.

Некоторые тестовые помощники (``record()``, ``answer_files()``, ``pause_files()``) перед каждым тестом
строят одну и ту же базу записи и пакет вопросов. Это дорого и не зависит от теста: тест меняет лишь
свою копию. Здесь мир собирается при первом обращении для каждого ключа, а перед следующим случаем
возвращается к исходному виду копированием. Пути не меняются, поэтому тест видит обычную папку.

Ключ должен описывать всё, от чего зависит мир (аргументы и подменённые функции, которые читает
сборка): иначе тест с другим входом получит чужой мир.
"""
import atexit
import shutil
import tempfile
from pathlib import Path

_CACHE = {}


class World:
    def __init__(self, container, build):
        container = Path(container)
        self.root = container / "world"
        self.root.mkdir()
        self.extra = build(self.root)
        self.pristine = container / "pristine"
        shutil.copytree(self.root, self.pristine, symlinks=True)
        self.fresh = True

    def restore(self):
        if self.fresh:
            self.fresh = False
            return
        for child in self.root.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(self.pristine, self.root, dirs_exist_ok=True, symlinks=True)


def prepare(key, build, temporary):
    """Мир для ключа: собрать при первом обращении, иначе восстановить и вернуть снова.

    ``build(root)`` создаёт мир в пустой папке и возвращает то, что нужно тесту.
    """
    cached = _CACHE.get(key)
    if cached is None:
        container = Path(tempfile.mkdtemp(prefix="world-", dir=temporary))
        cached = _CACHE[key] = World(container, build)

        @atexit.register
        def clean(path=container):
            shutil.rmtree(path, ignore_errors=True)
    cached.restore()
    return cached
