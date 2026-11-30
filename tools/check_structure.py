"""Проверка устройства кода: новые круговые импорты и обращения к закрытым именам чужих модулей.

Читает `*.py` корня через `ast`, программу не импортирует и ничего не пишет. Нынешнее положение —
в `tools/structure_baseline.json` (исключения); их список можно только сокращать. Запуск:
`python tools/check_structure.py` (код 1 — есть новое или устаревшее исключение);
`--print-current` печатает нынешнее положение в формате исключений.
"""
import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).resolve().parent / "structure_baseline.json"


def _is_dunder(name):
    return name.startswith("__") and name.endswith("__")


def _scan(tree, mods):
    """Один обход файла: (модули корня, которые он подключает; {имя в файле: модуль} для `import x [as y]`;
    пары (имя, атрибут) для `имя._атрибут`)."""
    targets, aliases, attrs = set(), {}, []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                targets.add(top)
                aliases[a.asname or top] = top
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                targets.add(node.module.split(".")[0])
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.attr.startswith("_"):
            if not _is_dunder(node.attr):
                attrs.append((node.value.id, node.attr))
    return targets & mods, {k: v for k, v in aliases.items() if v in mods}, attrs


def _cycle_groups(graph):
    """Группы модулей, замкнутые кругом (сильно связные компоненты из двух и более)."""
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
    index, low, stack, on_stack, result, counter = {}, {}, [], set(), [], [0]

    def visit(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph[v]):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            group = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                group.append(w)
                if w == v:
                    break
            if len(group) > 1:
                result.append(sorted(group))

    for v in sorted(graph):
        if v not in index:
            visit(v)
    return sorted(result)


def analyze(root):
    """Нынешнее положение: {"cycle_edges": ["a -> b", ...], "private_access": ["файл.py -> модуль._имя", ...]}."""
    root = Path(root)
    files = {p.stem: p for p in root.glob("*.py")}
    mods = set(files)
    graph, private = {}, set()
    for name, path in files.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        targets, aliases, attrs = _scan(tree, mods)
        graph[name] = targets - {name}
        for var, attr in attrs:
            target = aliases.get(var)
            if target and target != name:
                private.add(f"{path.name} -> {target}.{attr}")
    in_cycle = {m: g for g in _cycle_groups(graph) for m in g}
    edges = {f"{a} -> {b}" for a, deps in graph.items() for b in deps if a in in_cycle and in_cycle.get(b) is in_cycle[a]}
    return {"cycle_edges": sorted(edges), "private_access": sorted(private)}


def load_baseline(path=BASELINE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {k: set(data.get(k, [])) for k in ("cycle_edges", "private_access")}


def compare(current, baseline):
    """(новое, устаревшее): тексты проблем для человека. Пусто и там и там — всё в порядке."""
    new, stale = [], []
    for edge in sorted(set(current["cycle_edges"]) - baseline["cycle_edges"]):
        new.append(f"новая связь в круге импортов: {edge}. Модули не должны импортировать друг друга по кругу: "
                   f"вынесите общее в третий модуль или передайте нужное параметром. Новая связь может втянуть в круг соседей: "
                   f"ищите среди перечисленных ту, что добавили вы.")
    for item in sorted(set(current["private_access"]) - baseline["private_access"]):
        new.append(f"обращение к закрытому имени чужого модуля: {item}. Имя с «_» — внутреннее: сделайте его "
                   f"публичным у владельца (без «_») или вызовите существующую публичную функцию.")
    for edge in sorted(baseline["cycle_edges"] - set(current["cycle_edges"])):
        stale.append(f"исключение для круга больше не нужно (связи нет или она вышла из круга): {edge}. "
                     f"Удалите эту строку из tools/structure_baseline.json.")
    for item in sorted(baseline["private_access"] - set(current["private_access"])):
        stale.append(f"исключение для закрытого имени больше не нужно (обращения нет): {item}. "
                     f"Удалите эту строку из tools/structure_baseline.json.")
    return new, stale


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(ROOT), help="папка с модулями (по умолчанию корень программы)")
    ap.add_argument("--baseline", default=str(BASELINE), help="файл исключений")
    ap.add_argument("--print-current", action="store_true", help="напечатать нынешнее положение в формате исключений")
    args = ap.parse_args(argv)
    current = analyze(args.root)
    if args.print_current:
        print(json.dumps(current, ensure_ascii=False, indent=1))
        return 0
    new, stale = compare(current, load_baseline(args.baseline))
    for line in new + stale:
        print(line)
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main())
