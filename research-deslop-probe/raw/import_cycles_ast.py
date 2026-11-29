"""Find import cycles among flat root modules via ast (no imports executed)."""
import ast, sys, json, pathlib
root = pathlib.Path(sys.argv[1])
mods = {p.stem: p for p in root.glob("*.py")}
edges = {m: {} for m in mods}  # m -> {dep: (line, top_level)}
for m, p in mods.items():
    tree = ast.parse(p.read_text(encoding="utf-8"))
    top = {id(n) for n in tree.body}
    def walk(node, toplevel):
        for ch in ast.iter_child_nodes(node):
            tl = toplevel and (id(ch) in top or isinstance(ch, (ast.If, ast.Try)))
            names = []
            if isinstance(ch, ast.Import):
                names = [a.name.split(".")[0] for a in ch.names]
            elif isinstance(ch, ast.ImportFrom) and ch.level == 0 and ch.module:
                names = [ch.module.split(".")[0]]
            for n in names:
                if n in mods and n != m:
                    prev = edges[m].get(n)
                    if prev is None or (tl and not prev[1]):
                        edges[m][n] = (ch.lineno, tl)
            walk(ch, tl and not isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    walk(tree, True)
def scc(graph):
    idx, low, st, on, res, i = {}, {}, [], set(), [], [0]
    sys.setrecursionlimit(10000)
    def sc(v):
        idx[v] = low[v] = i[0]; i[0] += 1; st.append(v); on.add(v)
        for w in graph[v]:
            if w not in idx: sc(w); low[v] = min(low[v], low[w])
            elif w in on: low[v] = min(low[v], idx[w])
        if low[v] == idx[v]:
            c = []
            while True:
                w = st.pop(); on.discard(w); c.append(w)
                if w == v: break
            if len(c) > 1: res.append(sorted(c))
    for v in graph:
        if v not in idx: sc(v)
    return res
allg = {m: set(d) for m, d in edges.items()}
topg = {m: {n for n, (l, t) in d.items() if t} for m, d in edges.items()}
out = {"modules": len(mods), "edges": sum(len(v) for v in allg.values()),
       "scc_all_imports": scc(allg), "scc_top_level_only": scc(topg),
       "mutual_pairs": sorted({tuple(sorted((a, b))) for a in allg for b in allg[a] if a in allg.get(b, ())})}
pairs = []
for a, b in out["mutual_pairs"]:
    pairs.append({"pair": [a, b], f"{a}->{b}": edges[a][b], f"{b}->{a}": edges[b][a]})
out["mutual_pairs_detail"] = pairs
print(json.dumps(out, ensure_ascii=False, indent=1))
