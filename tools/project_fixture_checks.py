"""Narrow, nonexecuting shape checks for literal CSV classification fixtures.

Follow simple local assignments, imports, CSV-loader wrappers and copy/dropna
calls. Unknown computations are left for runtime review. This is deliberately
not an interpreter, execution sandbox or proof that a generated app works.
"""

import ast
from collections import Counter
import csv
import io
import math


UNKNOWN = object()


class _Scope:
    def __init__(self, module, body, parameters=None):
        self.module = module
        self.bindings = dict(parameters or {})
        self.default_none = {name for name, bound in self.bindings.items()
                             if bound is not UNKNOWN and isinstance(bound[0], ast.Constant)
                             and bound[0].value is None}
        self.calls = []
        self._collect(body)

    def _snapshot(self):
        snapshot = object.__new__(_Scope)
        snapshot.module = self.module
        snapshot.bindings = self.bindings.copy()
        snapshot.default_none = self.default_none.copy()
        snapshot.calls = []
        return snapshot

    def _collect(self, body):
        for statement in body:
            before = self._snapshot()
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        self.bindings[target.id] = (statement.value, before)
            elif isinstance(statement, ast.If):
                test = statement.test
                # Follow only the known default-fixture branch; an unknown
                # conditional assignment must not masquerade as a fixed value.
                if (isinstance(test, ast.Compare) and len(test.ops) == 1
                        and isinstance(test.ops[0], ast.Is)
                        and isinstance(test.comparators[0], ast.Constant)
                        and test.comparators[0].value is None
                        and isinstance(test.left, ast.Name) and test.left.id in self.default_none):
                    self._collect(statement.body)
                else:
                    for node in ast.walk(statement):
                        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                            self.bindings[node.id] = UNKNOWN
                continue
            elif isinstance(statement, (ast.For, ast.While, ast.Try, ast.With)):
                for node in ast.walk(statement):
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                        self.bindings[node.id] = UNKNOWN
                continue
            self.calls.extend((node, before) for node in ast.walk(statement) if isinstance(node, ast.Call))


def _resolve(node, scope, depth=0):
    if depth > 20 or node is None:
        return None, scope
    if isinstance(node, ast.Name):
        bound = scope.bindings.get(node.id, scope.module['globals'].get(node.id, UNKNOWN))
        if bound is UNKNOWN:
            return node, scope
        return _resolve(*bound, depth + 1)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        function = scope.module['functions'].get(node.func.id)
        if function is not None:
            owner, definition = function
            if node.keywords or len(node.args) > len(definition.args.args):
                return None, scope
            parameters = {arg.arg: (value, scope)
                          for arg, value in zip(definition.args.args, node.args)}
            defaults = dict(zip([a.arg for a in definition.args.args][-len(definition.args.defaults):],
                                definition.args.defaults)) if definition.args.defaults else {}
            for arg in definition.args.args[len(node.args):]:
                parameters[arg.arg] = (defaults[arg.arg], owner['scope']) if arg.arg in defaults else UNKNOWN
            returns = [s for s in definition.body if isinstance(s, ast.Return)]
            if len(returns) == 1 and sum(isinstance(s, ast.Return) for s in ast.walk(definition)) == 1:
                inner = _Scope(owner, definition.body, parameters)
                return _resolve(returns[0].value, inner, depth + 1)
    return node, scope


def _literal(node, scope, depth=0):
    if depth > 20:
        return UNKNOWN
    node, scope = _resolve(node, scope, depth)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [_literal(value, scope, depth + 1) for value in node.elts]
        return UNKNOWN if any(value is UNKNOWN for value in values) else values
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left, scope, depth + 1), _literal(node.right, scope, depth + 1)
        if isinstance(left, str) and isinstance(right, str) and len(left) + len(right) <= 100_000:
            return left + right
    return UNKNOWN


def _api_name(node, scope):
    if isinstance(node, ast.Name):
        if node.id in scope.bindings or node.id in scope.module['globals']:
            return ''  # A local value may shadow a library import.
        return scope.module['aliases'].get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return _api_name(node.value, scope) + '.' + node.attr
    return ''


def _csv_frame(node, scope, column, depth=0):
    if depth > 20:
        return None
    node, scope = _resolve(node, scope, depth)
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Attribute) and node.func.attr == 'copy':
        return _csv_frame(node.func.value, scope, column, depth + 1)
    if isinstance(node.func, ast.Attribute) and node.func.attr == 'dropna':
        options = {key.arg: key.value for key in node.keywords}
        if node.args or set(options) != {'subset'} or _literal(options['subset'], scope) != [column]:
            return None  # Dropping other columns may remove entire classes.
        return _csv_frame(node.func.value, scope, column, depth + 1)
    if _api_name(node.func, scope) != 'pandas.read_csv' or not node.args:
        return None
    options = {key.arg: key.value for key in node.keywords}
    if None in options:
        return None
    if any(key in options for key in ('usecols', 'index_col', 'skiprows', 'skipfooter', 'nrows', 'converters')):
        return None
    dtype, dtype_scope = _resolve(options.get('dtype'), scope)
    if isinstance(dtype, ast.Dict):
        dtype = next((value for key, value in zip(dtype.keys, dtype.values)
                      if _literal(key, dtype_scope) == column), None)
        dtype, dtype_scope = _resolve(dtype, dtype_scope)
    if not (isinstance(dtype, ast.Constant) and dtype.value in ('object', 'str', 'string', 'category')
            or isinstance(dtype, ast.Name) and dtype.id in ('object', 'str')
            and dtype.id not in dtype_scope.bindings and dtype.id not in dtype_scope.module['globals']):
        return None  # Numeric inference/coercion can merge distinct CSV labels.
    source, source_scope = _resolve(node.args[0], scope, depth + 1)
    if isinstance(source, ast.Call) and _api_name(source.func, source_scope) == 'io.StringIO' and source.args:
        source, source_scope = source.args[0], source_scope
    text = _literal(source, source_scope)
    names = _literal(options.get('names'), scope)
    header = _literal(options.get('header'), scope)
    separator = _literal(options.get('sep', options.get('delimiter', ast.Constant(','))), scope)
    markers = _literal(options.get('na_values', ast.List(elts=[], ctx=ast.Load())), scope)
    if (not isinstance(text, str) or len(text) > 100_000
            or not isinstance(separator, str) or len(separator) != 1
            or not isinstance(markers, list)):
        return None
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=separator, strict=True))
    except csv.Error:
        return None
    rows = [row for row in rows if row]
    if names is UNKNOWN and header in (UNKNOWN, 0, 'infer') and rows:
        names, rows = rows[0], rows[1:]
    elif not (isinstance(names, list) and header is None):
        return None
    if not names or any(len(row) != len(names) for row in rows):
        return None
    return names, rows, {str(value) for value in markers} | {''}


def _labels(node, scope):
    # The observed generated pattern avoids stratification for one class.
    if isinstance(node, ast.IfExp):
        test = node.test
        if not (isinstance(node.orelse, ast.Constant) and node.orelse.value is None
                and isinstance(test, ast.Compare) and len(test.ops) == 1
                and isinstance(test.ops[0], ast.Gt) and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value == 1 and isinstance(test.left, ast.Call)
                and isinstance(test.left.func, ast.Name) and test.left.func.id == 'len'
                and len(test.left.args) == 1 and isinstance(test.left.args[0], ast.Call)
                and isinstance(test.left.args[0].func, ast.Attribute)
                and test.left.args[0].func.attr == 'unique'
                and ast.dump(test.left.args[0].func.value) == ast.dump(node.body)):
            return None
        return _labels(node.body, scope)
    node, scope = _resolve(node, scope)
    if not isinstance(node, ast.Subscript):
        return None
    column = _literal(node.slice, scope)
    frame = _csv_frame(node.value, scope, column)
    if frame is None or not isinstance(column, str) or column not in frame[0]:
        return None
    names, rows, markers = frame
    return [row[names.index(column)] for row in rows if row[names.index(column)] not in markers]


def find_fixture_split_issue(files, trees):
    """Return a 1-based file index for a provably incompatible literal split.

    Unsupported control/data flow is not certified or rejected. No imports,
    eval/exec, generated call, filesystem access or network access occurs here.
    """
    modules = {}
    for item, tree in zip(files, trees):
        module = {'globals': {}, 'aliases': {}, 'functions': {}, 'tree': tree}
        modules[item['path'][:-3]] = module
        module['scope'] = _Scope(module, tree.body)
        module['globals'] = module['scope'].bindings
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                module['functions'][node.name] = (module, node)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    module['aliases'][alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    module['aliases'][alias.asname or alias.name] = (node.module or '') + '.' + alias.name
    for module in modules.values():
        for node in module['tree'].body:
            if isinstance(node, ast.ImportFrom) and node.module in modules:
                other = modules[node.module]
                for alias in node.names:
                    name = alias.asname or alias.name
                    if alias.name in other['globals']:
                        module['globals'][name] = other['globals'][alias.name]
                    if alias.name in other['functions']:
                        module['functions'][name] = other['functions'][alias.name]
    for index, module in enumerate(modules.values(), 1):
        scopes = [module['scope']]
        for node in module['tree'].body:
            if isinstance(node, ast.FunctionDef):
                defaults = {arg.arg: UNKNOWN for arg in node.args.args}
                if node.args.defaults:
                    defaults.update({arg.arg: (value, module['scope']) for arg, value in
                                     zip(node.args.args[-len(node.args.defaults):], node.args.defaults)})
                scopes.append(_Scope(module, node.body, defaults))
        for scope in scopes:
            for call, call_scope in scope.calls:
                if _api_name(call.func, call_scope) != 'sklearn.model_selection.train_test_split':
                    continue
                if any(key.arg is None for key in call.keywords):
                    continue
                options = {key.arg: key.value for key in call.keywords}
                labels = _labels(options.get('stratify'), call_scope)
                if not labels or len(set(labels)) < 2:
                    continue
                size = len(labels)
                test = _literal(options.get('test_size', ast.Constant(None)), call_scope)
                train = _literal(options.get('train_size', ast.Constant(None)), call_scope)
                if test is None and train is None:
                    test = 0.25
                def count(value, rounding):
                    if type(value) is int and value > 0:
                        return value
                    if type(value) is float and 0 < value < 1:
                        return rounding(size * value)
                    return None
                n_test = count(test, math.ceil)
                n_train = count(train, math.floor)
                if test is None and n_train is not None:
                    n_test = size - n_train
                if train is None and n_test is not None:
                    n_train = size - n_test
                if n_test is None or n_train is None:
                    continue
                classes = len(set(labels))
                if (n_test < classes or n_train < classes or n_test + n_train > size
                        or min(Counter(labels).values()) < 2):
                    return index
    return None
