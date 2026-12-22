"""Offline checks for guide mistakes observed in the Week 4 Transport preview.

Inspect syntax and documentation only. Never fetch URLs, import or run generated code.
"""
import ast
import re
from urllib.parse import unquote, urlparse


METRO_CSV = 'Metro_Interstate_Traffic_Volume.csv'
METRO_GUIDANCE = (
    'For UCI dataset 492 (Metro Interstate Traffic Volume), extract the download, '
    'decompress Metro_Interstate_Traffic_Volume.csv.gz to Metro_Interstate_Traffic_Volume.csv '
    'and use that exact CSV in the training command. Explain the historical westbound '
    'I-94 Minnesota station scope. Do not claim predictions transfer to arbitrary sites.'
)
GUIDANCE = {
    'dataset_file': 'Align the CSV filename in the download steps and the actual --data command. Explain extraction and renames.',
    'metro_source': METRO_GUIDANCE,
    'time_split': 'Sort by timestamp before splitting. Use a chronological cutoff or TimeSeriesSplit. Never shuffle a forecast holdout.',
    'live_constant': 'Remove invented live weather inputs. Use validated readings with compatible units or omit unavailable features from BOTH training and inference.',
    'live_tests': 'Supply test_app.py with mocked tests calling the live prediction entry point. Assert that two different weather responses change model inputs and that missing readings fail.',
}
WEATHER = {'temperature', 'temperature_2m', 'temp', 'rain', 'rain_1h', 'snow', 'snow_1h',
           'snowfall', 'clouds_all', 'cloud_cover', 'weather_main', 'weather_code', 'weathercode'}
FNS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _name(node):
    return getattr(node, 'id', getattr(node, 'attr', ''))


def _constant(node):
    return (isinstance(node, ast.Constant) and node.value is not None
            or isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant))


def _invented(fn):
    for node in ast.walk(fn):
        if isinstance(node, ast.keyword) and node.arg in WEATHER and _constant(node.value):
            return True
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value in WEATHER and _constant(value):
                    return True
        if isinstance(node, ast.Assign) and _constant(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in WEATHER:
                    return True
                if (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                        and target.slice.value in WEATHER):
                    return True
        if (isinstance(node, ast.Call) and _name(node.func) == 'get' and len(node.args) == 2
                and isinstance(node.args[0], ast.Constant) and node.args[0].value in WEATHER
                and _constant(node.args[1])):
            return True
    return False


def _has_live_tests(trees, entry):
    """Look for mocked comparisons and missing-input checks, without executing code."""
    compared = failed = False
    for tree in trees:
        for fn in ast.walk(tree):
            if not isinstance(fn, FNS) or not fn.name.startswith('test'):
                continue
            nodes = list(ast.walk(fn))
            calls = [n for n in nodes if isinstance(n, ast.Call)]
            names = {_name(n.func) for n in calls}
            if not names.intersection({'patch', 'object', 'Mock', 'MagicMock', 'setattr'}):
                continue
            direct = sum(_name(n.func) == entry for n in calls)
            routes = sum(1 for n in calls if _name(n.func) in ('get', 'post') and n.args
                         and isinstance(n.args[0], ast.Constant)
                         and str(n.args[0].value).split('?')[0].strip('/') == entry)
            if not (direct or routes):
                continue
            asserts = any(isinstance(n, ast.Assert) for n in nodes)
            failed |= bool(names.intersection({'assertRaises', 'assertRaisesRegex', 'raises'})
                           or ((asserts or 'assertEqual' in names) and any(
                               isinstance(n, ast.Constant) and n.value in (400, 422, 502, 503)
                               for n in nodes)))
            if direct + routes >= 2:
                compared |= (any(isinstance(n, ast.Assert) and isinstance(n.test, ast.Compare)
                                 for n in nodes)
                             or bool(names.intersection({'assertNotEqual', 'assertNotAlmostEqual',
                                                         'assertGreater', 'assertLess', 'assert_has_calls'}))
                             or sum(_name(n.func) == 'assertEqual' for n in calls) >= 2)
    return compared and failed


def _random_split(tree):
    split_names = {'train_test_split'}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == 'sklearn.model_selection':
            split_names.update(a.asname or a.name for a in node.names if a.name == 'train_test_split')
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and _name(call.func) in split_names:
            if not any(k.arg == 'shuffle' and isinstance(k.value, ast.Constant)
                       and k.value.value is False for k in call.keywords):
                return True
    return False


def quality_issues(brief, trees, details=None):
    """Return fixed diagnostic labels only. Never include generated content in logs."""
    issues = []
    url = urlparse(brief['dataset_url'])
    path = unquote(url.path).lower().replace('+', ' ')
    metro = url.hostname == 'archive.ics.uci.edu' and (
        re.match(r'^/dataset/492(?:/|$)', path) or path.rstrip('/') == '/ml/datasets/metro interstate traffic volume')
    instructions = brief['dataset_instructions']
    docs = '\n'.join([brief['readme'], brief['build_steps'], *brief['testing_steps']])
    commands = re.findall(r"""--(?:data|csv|data-path|csv-path)(?:=|[ \t]+)["']?([^\s"'\x60]+?\.csv(?:\.gz)?)\b""", docs)
    names = {re.split(r'[/\\]', arg)[-1] for arg in commands}
    listed = set(re.findall(r'[\w.-]+\.csv\b', instructions, re.I))
    if listed and names and not ({name.removesuffix('.gz') for name in names} & listed):
        issues.append('dataset_file')
    if metro:
        failures = {
            'missing_archive': METRO_CSV + '.gz' not in instructions,
            'missing_extraction': not re.search(r'decompress|gunzip|gzip|extract|unzip', instructions, re.I),
            'missing_location': not re.search(r'\bI[- ]?94\b|Interstate 94', instructions + ' ' + brief['overview'], re.I),
            'missing_csv_command': METRO_CSV not in names,
            'wrong_csv_alias': 'Metro_Traffic_Volume.csv' in names,
        }
        if any(failures.values()):
            issues.append('metro_source')
            if details is not None:
                details.extend(k for k, failed in failures.items() if failed)

    app, tests = [], []
    for file, tree in zip(brief['files'], trees):
        (tests if file['path'].startswith('test_') else app).append(tree)
    temporal = metro or re.search(r'\b(?:forecast(?:ing|s)?|time[- ]series prediction)\b',
                                  brief['title'], re.I)
    if temporal and any(_random_split(tree) for tree in app):
        issues.append('time_split')
    weather_project = any('weather' in item['content'].lower() for item in brief['files']
                          if not item['path'].startswith('test_'))
    if not weather_project:
        return issues
    for tree in app:
        for fn in ast.walk(tree):
            if not isinstance(fn, FNS):
                continue
            live = 'predict' in fn.name and ('live' in fn.name or any(
                isinstance(n, ast.Call) and 'weather' in _name(n.func).lower()
                for n in ast.walk(fn)))
            if live:
                if _invented(fn):
                    issues.append('live_constant')
                if not _has_live_tests(tests, fn.name):
                    issues.append('live_tests')
    return list(dict.fromkeys(issues))
