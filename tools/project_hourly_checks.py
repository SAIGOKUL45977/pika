"""Detect a literal raw-row assertion after timestamp aggregation (preview 101).

Only examine a directly imported loader, a literal CSV written by setUp, and
an immediate assertion on the loader result. Unknown patterns are left alone.
"""
import ast
import csv
from datetime import datetime


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id + '.' + node.attr
    return None


def literal(node):
    return node.value if isinstance(node, ast.Constant) else None


def grouped_loader(fn):
    """Follow a mean by date_time through simple sort/reset assignments to return."""
    grouped = set()
    reads_input = False
    for stmt in fn.body:
        if isinstance(stmt, ast.Return):
            return reads_input and dotted(stmt.value) in grouped
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        name, value = dotted(stmt.targets[0]), stmt.value
        if not name:
            continue
        if isinstance(value, ast.Call) and dotted(value.func) in ('pd.read_csv', 'pandas.read_csv'):
            if fn.args.args and value.args and dotted(value.args[0]) == fn.args.args[0].arg:
                reads_input = True
        while (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
               and value.func.attr in ('sort_values', 'reset_index')):
            value = value.func.value
        keep = dotted(value) in grouped
        grouped.discard(name)
        if keep:
            grouped.add(name)
        if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                and value.func.attr == 'mean'):
            continue
        base = value.func.value
        if isinstance(base, ast.Subscript):
            base = base.value
        if (isinstance(base, ast.Call) and isinstance(base.func, ast.Attribute)
                and base.func.attr == 'groupby' and len(base.args) == 1
                and literal(base.args[0]) == 'date_time'):
            grouped.add(name)
    return False


def raw_count(node, header):
    if not isinstance(node, ast.List) or len(node.elts) < 3:
        return None
    first, *lines = node.elts
    if not (isinstance(first, ast.Call) and isinstance(first.func, ast.Attribute)
            and first.func.attr == 'join' and literal(first.func.value) == ','
            and len(first.args) == 1 and dotted(first.args[0]) == 'HEADER'):
        return None
    stamps = set()
    for line in lines:
        text = literal(line)
        if not isinstance(text, str):
            return None
        try:
            row = next(csv.reader([text], strict=True))
            if len(row) != len(header):
                return None
            stamps.add(datetime.strptime(row[header.index('date_time')], '%Y-%m-%d %H:%M:%S'))
        except (ValueError, StopIteration, csv.Error):
            return None
    return len(lines) if len(stamps) < len(lines) else None


def fixtures(setup, header):
    counts, paths = {}, {}
    for stmt in setup.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            counts[dotted(stmt.targets[0])] = raw_count(stmt.value, header)
        if not isinstance(stmt, ast.With) or len(stmt.items) != 1 or len(stmt.body) != 1:
            continue
        item = stmt.items[0]
        call = item.context_expr
        if not (isinstance(call, ast.Call) and dotted(call.func) == 'open' and len(call.args) >= 2
                and literal(call.args[1]) == 'w' and isinstance(item.optional_vars, ast.Name)):
            continue
        write = getattr(stmt.body[0], 'value', None)
        if not (isinstance(write, ast.Call) and dotted(write.func) == item.optional_vars.id + '.write'
                and len(write.args) == 1):
            continue
        joined = write.args[0]
        if isinstance(joined, ast.BinOp) and isinstance(joined.op, ast.Add) and literal(joined.right) == '\n':
            joined = joined.left
        if (isinstance(joined, ast.Call) and isinstance(joined.func, ast.Attribute)
                and joined.func.attr == 'join' and literal(joined.func.value) == '\n'
                and len(joined.args) == 1):
            paths[dotted(call.args[0])] = counts.get(dotted(joined.args[0]))
    return paths


def wrong_count(method, loaders, paths):
    for stmt, following in zip(method.body, method.body[1:]):
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
            continue
        call = stmt.value
        if not (isinstance(call, ast.Call) and dotted(call.func) in loaders and len(call.args) == 1):
            continue
        path = dotted(call.args[0])
        count = paths.get(path) if path else None
        check = getattr(following, 'value', None)
        if not (count and isinstance(check, ast.Call) and dotted(check.func) == 'self.assertEqual'
                and len(check.args) >= 2):
            continue
        size, expected = check.args[:2]
        if (isinstance(size, ast.Call) and dotted(size.func) == 'len' and len(size.args) == 1
                and dotted(size.args[0]) == stmt.targets[0].id and literal(expected) == count):
            return True
    return False


def hourly_issue(files, trees):
    modules = {f['path']: tree for f, tree in zip(files, trees)}
    app = modules.get('app.py')
    if not app:
        return None
    header = next(([literal(e) for e in s.value.elts] for s in app.body
                   if isinstance(s, ast.Assign) and dotted(s.targets[0]) == 'HEADER'
                   and isinstance(s.value, (ast.List, ast.Tuple))), [])
    if header.count('date_time') != 1 or 'traffic_volume' not in header:
        return None
    loaders = {fn.name for fn in app.body if isinstance(fn, ast.FunctionDef) and grouped_loader(fn)}
    for index, (file, tree) in enumerate(zip(files, trees), 1):
        if not file['path'].startswith('test_'):
            continue
        imports = {a.name for s in tree.body if isinstance(s, ast.ImportFrom) and s.module == 'app'
                   for a in s.names if not a.asname}
        if 'HEADER' not in imports or not imports & loaders:
            continue
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef):
                methods = {m.name: m for m in cls.body if isinstance(m, ast.FunctionDef)}
                if 'setUp' in methods:
                    paths = fixtures(methods['setUp'], header)
                    if any(wrong_count(m, imports & loaders, paths) for name, m in methods.items()
                           if name.startswith('test_')):
                        return index
    return None
