"""Static check: every global name referenced inside functions/module code is defined or imported."""
import builtins, symtable, sys, ast

def module_names(tree):
    names = set()
    for n in ast.walk(tree):
        pass
    for n in tree.body:
        for x in ast.walk(n) if isinstance(n, (ast.If, ast.Try, ast.For, ast.With)) else [n]:
            if isinstance(x, (ast.Import, ast.ImportFrom)):
                for a in x.names:
                    names.add((a.asname or a.name).split(".")[0])
            elif isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(x.name)
            elif isinstance(x, ast.Assign):
                for t in x.targets:
                    for y in ast.walk(t):
                        if isinstance(y, ast.Name):
                            names.add(y.id)
            elif isinstance(x, (ast.AnnAssign, ast.AugAssign)) and isinstance(x.target, ast.Name):
                names.add(x.target.id)
            elif isinstance(x, ast.For):
                for y in ast.walk(x.target):
                    if isinstance(y, ast.Name):
                        names.add(y.id)
    return names

bad = 0
for path in sys.argv[1:]:
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    defined = module_names(tree) | set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
    top = symtable.symtable(src, path, "exec")
    def walk(t):
        global bad
        for s in t.get_symbols():
            if s.is_referenced() and (s.is_global() or t.get_type() == "module") and not s.is_imported() \
                    and s.get_name() not in defined:
                if t.get_type() == "module" and (s.is_assigned()):
                    continue
                print(f"{path}: {t.get_name()}: undefined global '{s.get_name()}'")
                bad += 1
        for c in t.get_children():
            walk(c)
    walk(top)
print("problems:", bad)
sys.exit(1 if bad else 0)
