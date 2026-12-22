"""Validate structured project guides without executing generated code."""

import ast
from copy import deepcopy
from fnmatch import fnmatchcase
import json
import re
import shlex
import sys
from urllib.parse import unquote, urlparse
from tools.project_quality import quality_issues
from tools.project_hourly_checks import hourly_issue
from tools.project_fixture_checks import find_fixture_split_issue


DATASET_URL_DESCRIPTION = (
    'Use a specific HTTPS dataset landing page, not a homepage, search or file URL. '
    'Prefer UCI https://archive.ics.uci.edu/dataset/<positive-numeric-id>/<slug>, '
    'Kaggle https://www.kaggle.com/datasets/<owner>/<dataset>, or '
    'Hugging Face https://huggingface.co/datasets/<namespace>/<dataset> '
    '(a public dataset without a namespace is also supported). '
    'Official legacy UCI https://archive.ics.uci.edu/ml/datasets/<name> is supported. '
    'Use a real named dataset; never invent an ID or claim availability was checked.'
)
DATASET_HANDLING_DESCRIPTION = (
    'Describe the actual dataset task, download/extraction steps, delimiter, '
    'header presence, expected columns, explicit target and numeric/categorical '
    'types as assumptions to verify against its official documentation. '
    'For pandas CSV loaders, pass explicit na_values (documented missing markers, '
    'or [] when no additional markers are documented) and a nonempty dtype '
    'mapping or explicit dtype. Do not disable na_filter. Use numeric types that '
    'can represent missing values; do not let markers such as ? turn numeric '
    'features into categories. Preserve every raw CSV field: do not pass names, '
    'usecols or a non-null index_col to read_csv, and never skip/warn on bad '
    'lines. Use csv.reader to check EVERY raw row against the expected field '
    'count before pandas can infer an index or pad short rows; raise ValueError '
    'on a mismatch. Reuse the same local text through separate StringIO objects '
    'for the row check and pandas, using the same delimiter. For headerless '
    'files, read with header=None and dtype=object, then assign df.columns and '
    'convert numeric columns explicitly. A DataFrame width check alone cannot '
    'detect a short row padded by pandas. A names '
    'argument can hide an extra leading field as an inferred index. Test the '
    'actual file loader with extra leading/trailing fields and missing fields, '
    'not only a manually constructed DataFrame. Validate column count/names and target before '
    'splitting; reject unexpected columns unless an explicit documented policy '
    'allows them, and validate allowed target labels. Raise ValueError for an '
    'invalid schema or missing target instead '
    'of substituting a positional column. Impute and encode only within a '
    'train-fitted pipeline. Include a small local fixture with a documented '
    'missing marker and assert that it becomes missing while numeric columns '
    'stay numeric. If the fixture is used to train/test a classifier, provide '
    'enough distinct rows per class for both partitions (prefer at least 20 '
    'balanced rows). With stratification, every class needs at least two rows '
    'and both train and test sizes must be at least the number of classes; '
    'fractional test_size rounds UP, train_size rounds DOWN. Do not use five '
    'rows with a two-class 20% test split. Fixture metrics are smoke checks, '
    'not evidence of real-data performance. Keep anonymized feature meanings anonymous; predicting '
    'historical decisions does not establish creditworthiness or real-world '
    'suitability. Include the dataset attribution and license reference in README.'
)
PROJECT_TESTING_DESCRIPTION = (
    'Give exactly three reproducible tests using the supplied module/function '
    'names, concrete inputs or fixture setup, copyable commands and expected '
    'assertions: normal execution including parsing checks, an invalid schema '
    'or missing target that really raises, and unseen-category or invalid-input '
    'behavior. Trace each test through the actual entry point; no fallback may '
    'bypass the promised error. Supply test_app.py if claiming unittest coverage, '
    'and use only the suite command `python -m unittest test_app.py` in all '
    'sections including README. Place commands alone on a line or in backticks. '
    'Describe individual cases in prose without extra command selectors. '
    'The documented default run and supplied tests '
    'must use split-compatible fixtures and complete without manual edits. '
    'Show a separate copyable command that actually passes the downloaded file '
    'to the loader/entry point; downloading a file must not silently leave the '
    'run using only synthetic data. Use fixtures only if no path is supplied. '
    'Open a supplied path directly and propagate missing-file errors. Test a '
    'nonexistent path. For live weather, validate required readings and stop '
    'with an unavailable error on empty responses. Never invent readings. Name the filename/path argument in code '
    'and instructions. Only promise printed sample predictions if the entry '
    'point calls that prediction. Never invent measured results.'
)
STARTER_FILENAMES = (
    'app.py', 'main.py', 'data.py', 'model.py', 'train.py',
    'predict.py', 'evaluate.py', 'utils.py', 'config.py', 'test_app.py',
)
METRIC_GUIDANCE = (
    'Never pass squared= to scikit-learn metrics. For MSE or MSLE omit the keyword. '
    'For RMSE or RMSLE use root_mean_squared_error or root_mean_squared_log_error '
    'with compatible imports. For single-output RMSE, mean_squared_error(y, pred) ** 0.5 also works. '
)
CSV_GUIDANCE = (
    'For CSV inputs check every raw row width with csv.reader and the correct delimiter. '
    'For pandas use read_csv(path, dtype=str, na_values=["", "?"], na_filter=True, '
    'on_bad_lines="error") with the actual delimiter and header setting. '
    'Preserve meaningful category strings such as "None" using keep_default_na=False '
    'with explicit missing markers where appropriate. Never pass names, usecols, '
    'index_col or **kwargs. Validate shape before renaming or selecting columns. '
    'Reject missing required values and convert numbers explicitly. Never guess the target. '
    + METRIC_GUIDANCE
)


STARTER_FILES_DESCRIPTION = (
    'Supply one to six distinct, complete root-level Python modules chosen from: '
    + ', '.join(STARTER_FILENAMES)
    + '. Each entry contains only path and content. Include only modules needed '
    'for the project. Keep imports, explanations and README commands consistent '
    'with the selected names. README.md and requirements.txt belong in their '
    'separate schema fields, not in files. Never include folders or Markdown '
    'fences in source; provide a documented run command for the supplied modules.'
)
STARTER_SOURCE_DESCRIPTION = (
    'Complete, nonempty Python 3.10 source for this module, without Markdown '
    'fences or placeholders. Imports must match declared dependencies or the '
    'other selected modules. Supply the code itself, not a filename or prose.'
)


TEXT_FIELDS = (
    'title', 'overview', 'dataset_name', 'dataset_url', 'dataset_instructions',
    'code_explanation', 'schedule', 'build_steps', 'git_commands', 'readme',
    'deployment', 'linkedin',
)
TRIPLE_FIELDS = ('common_errors', 'testing_steps', 'interview_qa')
BRIEF_SCHEMA = {
    'type': 'object',
    'properties': {
        **{key: {'type': 'string'} for key in TEXT_FIELDS},
        'dataset_url': {'type': 'string', 'description': DATASET_URL_DESCRIPTION},
        'dataset_instructions': {'type': 'string', 'description': DATASET_HANDLING_DESCRIPTION},
        **{key: {'type': 'array', 'items': {'type': 'string'}, 'minItems': 3,
                 'maxItems': 3} for key in TRIPLE_FIELDS},
        'requirements': {'type': 'array', 'items': {'type': 'string'}},
        'files': {'type': 'array', 'minItems': 1, 'maxItems': 6,
                  'description': STARTER_FILES_DESCRIPTION, 'items': {
            'type': 'object', 'properties': {
                'path': {'type': 'string', 'enum': list(STARTER_FILENAMES)},
                # Nonempty source, syntax and uniqueness remain client checks;
                # do not rely on unsupported pattern/minLength/uniqueItems.
                'content': {'type': 'string', 'description': STARTER_SOURCE_DESCRIPTION}},
            'required': ['path', 'content'], 'additionalProperties': False}},
    },
    'required': [*TEXT_FIELDS, *TRIPLE_FIELDS, 'requirements', 'files'],
    'additionalProperties': False,
}
BRIEF_SCHEMA['properties']['testing_steps']['description'] = PROJECT_TESTING_DESCRIPTION
IMPORT_DISTRIBUTIONS = {
    'sklearn': 'scikit-learn', 'PIL': 'pillow', 'bs4': 'beautifulsoup4',
    'dotenv': 'python-dotenv', 'cv2': 'opencv-python', 'yaml': 'pyyaml',
    'google': 'google-genai',
}
BEGINNER_PACKAGES = {'numpy', 'pandas', 'scikit-learn', 'matplotlib'}
BEGINNER_REQUIREMENTS_DESCRIPTION = (
    'List only third-party distributions actually used from: '
    + ', '.join(sorted(BEGINNER_PACKAGES))
    + '. Use an empty array for standard-library-only projects. '
    'Never list Python or standard-library modules as dependencies. '
    'Use distribution names, such as scikit-learn, not import aliases such as sklearn.'
)
MODEL_ID = re.compile(r'\b(?:gemini-\d[\w.-]*|(?:openai/)?gpt-oss-\d[\w.-]*|llama-\d[\w.-]*)\b')


def build_brief_schema(difficulty=None):
    """Build an independent request schema; final semantic validation still applies."""
    schema = deepcopy(BRIEF_SCHEMA)
    if difficulty == 'Beginner':
        requirements = schema['properties']['requirements']
        requirements['items']['enum'] = sorted(BEGINNER_PACKAGES)
        requirements['description'] = BEGINNER_REQUIREMENTS_DESCRIPTION
    return schema


class ProjectValidationError(ValueError):
    """Only fixed check messages go into logs/alerts, never the raw model payload."""


class StarterFileError(ProjectValidationError):
    """A fixed error code and one-based index, independent of display text."""

    def __init__(self, message, code, index):
        self.code = code
        self.index = index
        super().__init__(f'Project guide validation failed: {message} [{code}, file={index}]')


class GuideQualityError(ProjectValidationError):
    """Report related guide issues together so one bounded repair can address them."""

    def __init__(self, issues, details=()):
        self.diagnostics = {'category': 'GuideQuality', 'checks': issues}
        if details:
            self.diagnostics['details'] = list(details)
        super().__init__('Project guide validation failed: ' + ', '.join([*issues, *details])
                         + ' [project_quality]')


class StarterDependencyError(ProjectValidationError):
    """Identify the dependency gap without logging untrusted import names."""

    def __init__(self, index, line, root):
        self.diagnostics = {'file': index, 'line': line, 'category': 'UndeclaredImport'}
        # Only use mapping constants and common known package names in logs.
        package = IMPORT_DISTRIBUTIONS.get(root)
        if root in BEGINNER_PACKAGES | {'requests', 'httpx', 'fastapi', 'flask',
                                       'streamlit', 'joblib', 'uvicorn', 'pydantic'}:
            package = root
        if package:
            self.diagnostics['distribution'] = package
        details = ', '.join(f'{k}={v}' for k, v in self.diagnostics.items())
        super().__init__('Project guide validation failed: starter file imports a package '
                         f'absent from its requirements [starter_file_imports, {details}]')


class StarterSourceError(ProjectValidationError):
    """A source parse/compile failure with allowlisted, non-source diagnostics."""

    def __init__(self, index, error):
        categories = (TabError, IndentationError, SyntaxError,
                      ValueError, TypeError, RecursionError)
        category = next(kind.__name__ for kind in categories if isinstance(error, kind))
        self.diagnostics = {'file': index, 'category': category}
        if isinstance(error, SyntaxError):
            for key, value in (('line', error.lineno), ('offset', error.offset)):
                if type(value) is int and value > 0:
                    self.diagnostics[key] = value
        details = ', '.join(f'{key}={value}' for key, value in self.diagnostics.items())
        super().__init__(
            'Project guide validation failed: starter source must be complete valid '
            f'Python 3.10 source [starter_file_syntax, {details}]'
        )


def _fail(message):
    raise ProjectValidationError('Project guide validation failed: ' + message) from None


def _file_fail(code, index=None):
    messages = {
        'starter_files_type': 'starter files must be an array',
        'starter_files_count': 'provide one to six Python starter files',
        'starter_file_shape': 'starter file entries must contain only path and content',
        'starter_file_name_type': 'starter filename must be text',
        'starter_file_name_unsafe': 'starter filenames must be safe root-level Python module names',
        'starter_file_source_type': 'starter source must be text',
        'starter_file_source_empty': 'starter source must not be empty',
        'starter_file_duplicate': 'duplicate starter filenames',
        'starter_file_syntax': 'starter source must be complete valid Python 3.10 source',
        'starter_file_relative_import': 'use root-level starter imports',
        'starter_file_legacy_import': 'legacy Gemini SDK import; use google.genai',
        'starter_file_sklearn_squared': 'unsupported squared keyword in scikit-learn metric',
        'starter_file_api_argument': 'unsupported train_test_split keyword argument',
        'starter_file_csv_missing_policy': 'CSV loaders must declare missing markers or explicitly use pandas defaults and keep detection enabled',
        'starter_file_csv_dtype': 'CSV loaders must declare explicit nonempty datatypes',
        'starter_file_csv_raw_schema': 'CSV loaders must preserve raw columns before schema validation',
        'starter_file_target_fallback': 'missing target columns must fail instead of selecting another column',
        'starter_file_missing_input': 'a missing supplied file must not select synthetic data',
        'starter_file_weather_default': 'missing live weather readings must not become numeric defaults',
        'starter_file_traffic_lag': 'use exact timestamp alignment for traffic_volume across missing hours',
        'starter_file_hourly_count': 'duplicate timestamps must count as one observation per timestamp',
        'starter_file_fixture_split': 'literal classification fixture cannot support the requested stratified split',
    }
    # Never copy a model-supplied filename, code line or exception into alerts.
    if index is not None:
        raise StarterFileError(messages[code], code, index) from None
    _fail(f'{messages[code]} [{code}]')


def _dataset_url_fail(code, source='unknown'):
    # Both arguments are fixed internal labels, never model-supplied values.
    _fail(f'dataset URL rejected [dataset_url_{code}; source={source}]')


def validate_dataset_url(value):
    """Check landing-page syntax offline; no claim of existence or data accuracy."""
    if not isinstance(value, str) or not value or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
    ):
        _dataset_url_fail('syntax')
    try:
        url = urlparse(value)
    except ValueError:
        _dataset_url_fail('syntax')
    if url.scheme != 'https':
        _dataset_url_fail('scheme')
    if url.username is not None or url.password is not None:
        _dataset_url_fail('credentials')
    try:
        port = url.port
    except ValueError:
        _dataset_url_fail('syntax')
    if port not in (None, 443):
        _dataset_url_fail('port')
    host = (url.hostname or '').lower()
    sources = {
        'archive.ics.uci.edu': 'uci', 'www.archive.ics.uci.edu': 'uci',
        'kaggle.com': 'kaggle', 'www.kaggle.com': 'kaggle',
        'huggingface.co': 'huggingface',
    }
    source = sources.get(host)
    if source is None:
        _dataset_url_fail('host')

    # Decode each component once for validation only. Encoded separators,
    # navigation, nested escapes and controls cannot change the landing path.
    if url.params or re.search(r'%(?![0-9a-fA-F]{2})', url.path):
        _dataset_url_fail('path', source)
    path = url.path[:-1] if url.path.endswith('/') else url.path
    try:
        parts = [unquote(part, errors='strict') for part in path.split('/')[1:]]
    except UnicodeError:
        _dataset_url_fail('path', source)
    if not parts or any(
        not part or part in ('.', '..') or any(char in part for char in '/\\%')
        or any(ord(char) < 32 or ord(char) == 127 for char in part)
        for part in parts
    ):
        _dataset_url_fail('path', source)

    if source == 'uci':
        if parts[0] == 'dataset' and len(parts) in (2, 3):
            if not re.fullmatch(r'[1-9][0-9]*', parts[1]):
                _dataset_url_fail('identifier', source)
        elif parts[:2] == ['ml', 'datasets'] and len(parts) == 3:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._()+,\'-]*', parts[2]):
                _dataset_url_fail('identifier', source)
        else:
            _dataset_url_fail('path', source)
    else:
        allowed_lengths = (3,) if source == 'kaggle' else (2, 3)
        if parts[0] != 'datasets' or len(parts) not in allowed_lengths:
            _dataset_url_fail('path', source)
        if any(not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', part) for part in parts[1:]):
            _dataset_url_fail('identifier', source)
        if source == 'huggingface' and any(
            '..' in part or '--' in part or part.endswith(('.', '-', '.git'))
            or len(part) > 96 for part in parts[1:]
        ):
            _dataset_url_fail('identifier', source)

    # Preserve the path, query and fragment; only normalize the recognized host
    # spelling/default port. Never silently substitute a different dataset.
    if host == 'www.archive.ics.uci.edu':
        host = 'archive.ics.uci.edu'
    return url._replace(netloc=host).geturl()


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail('duplicate JSON keys')
        result[key] = value
    return result


def _distribution(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def _qualified_name(node, aliases):
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return _qualified_name(node.value, aliases) + '.' + node.attr
    return ''


def _check_input_fallbacks(tree, aliases, index):
    """Flag two observed unsafe patterns without executing starter code."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.IfExp)):
            # A path being absent is different from no path being requested.
            condition = node.test
            negative = isinstance(condition, ast.UnaryOp) and isinstance(condition.op, ast.Not)
            test = condition.operand if negative else condition
            terms = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else [test]
            if not any(isinstance(term, ast.Call) and (
                    _qualified_name(term.func, aliases) in ('os.path.exists', 'os.path.isfile')
                    or isinstance(term.func, ast.Attribute) and term.func.attr in ('exists', 'is_file'))
                    for term in terms):
                continue
            fallback = node.body if negative else node.orelse
            statements = fallback if isinstance(fallback, list) else [fallback]
            for statement in statements:
                for call in ast.walk(statement):
                    if isinstance(call, ast.Call) and re.search(
                            r'fixture|synthetic|sample_data|demo_data',
                            _qualified_name(call.func, aliases), re.I):
                        _file_fail('starter_file_missing_input', index)

        # Restrict to live weather functions. Allow None as a missing sentinel.
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and n.value in ('current_weather', 'weathercode', 'weather_code')
                   for n in ast.walk(node)):
            continue
        for call in ast.walk(node):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == 'get' and len(call.args) == 2
                    and isinstance(call.args[0], ast.Constant)
                    and call.args[0].value in ('temperature', 'temperature_2m', 'weathercode', 'weather_code')
                    and isinstance(call.args[1], ast.Constant)
                    and isinstance(call.args[1].value, (int, float))):
                _file_fail('starter_file_weather_default', index)


def _check_tabular_loading(tree, aliases, index):
    """Check the starter convention, not whether its schema matches remote data.

    Explicit CSV options and a narrow target-fallback pattern are inspectable
    offline. Their values, wrapper functions and general data flow still need
    content/runtime review; never execute generated code to infer them here.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _qualified_name(node.func, aliases) == 'pandas.read_csv':
            options = {key.arg: key.value for key in node.keywords}
            markers = options.get('na_values')
            detection = options.get('na_filter')
            defaults = options.get('keep_default_na')
            explicit_defaults = isinstance(defaults, ast.Constant) and defaults.value is True
            missing_markers = markers is None or isinstance(markers, ast.Constant) and markers.value is None
            empty_markers = (isinstance(markers, (ast.List, ast.Tuple, ast.Set)) and not markers.elts
                             or isinstance(markers, ast.Dict) and not markers.keys)
            if (missing_markers and not explicit_defaults
                    or empty_markers and isinstance(defaults, ast.Constant) and not defaults.value
                    or isinstance(detection, ast.Constant) and not detection.value):
                _file_fail('starter_file_csv_missing_policy', index)
            dtype = options.get('dtype')
            if (dtype is None or isinstance(dtype, ast.Constant) and dtype.value is None
                    or isinstance(dtype, ast.Dict) and not dtype.keys):
                _file_fail('starter_file_csv_dtype', index)
            # A headerless names= call can silently infer an extra field as
            # the index. Preserve raw width; rename/select only after checking.
            names, index_col = options.get('names'), options.get('index_col')
            bad_lines = options.get('on_bad_lines')
            usecols = options.get('usecols')
            if (any(key.arg is None for key in node.keywords) or len(node.args) > 1
                    or names is not None and not (isinstance(names, ast.Constant) and names.value is None)
                    or usecols is not None and not (isinstance(usecols, ast.Constant) and usecols.value is None)
                    or index_col is not None and not (isinstance(index_col, ast.Constant) and index_col.value is None)
                    or bad_lines is not None and not (isinstance(bad_lines, ast.Constant) and bad_lines.value == 'error')):
                _file_fail('starter_file_csv_raw_schema', index)

        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.IfExp):
            choice = node.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        elif isinstance(node, ast.If):
            choice, targets = node, None
        else:
            continue
        test = choice.test
        if not (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
                and len(test.ops) == 1 and isinstance(test.ops[0], (ast.In, ast.NotIn))
                and isinstance(test.comparators[0], ast.Attribute)
                and test.comparators[0].attr == 'columns'):
            continue
        if targets is not None and not any(
            isinstance(target, ast.Name) and target.id == test.left.id for target in targets
        ):
            continue
        missing = choice.body if isinstance(test.ops[0], ast.NotIn) else choice.orelse
        statements = missing if isinstance(choice, ast.If) else [missing]
        for statement in statements:
            for candidate in ast.walk(statement):
                value = None
                if isinstance(choice, ast.IfExp):
                    value = candidate
                elif isinstance(candidate, (ast.Assign, ast.AnnAssign)):
                    targets = candidate.targets if isinstance(candidate, ast.Assign) else [candidate.target]
                    if any(isinstance(target, ast.Name) and target.id == test.left.id for target in targets):
                        value = candidate.value
                if (isinstance(value, ast.Subscript) and isinstance(value.value, ast.Attribute)
                        and value.value.attr == 'columns'):
                    _file_fail('starter_file_target_fallback', index)


def _qualify_test_commands(brief, trees):
    """Only supply an omitted module for a unique, declared TestCase method."""
    candidates = {}
    modules = {item['path'][:-3] for item in brief['files']}
    for item, tree in zip(brief['files'], trees):
        module = item['path'][:-3]
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef) or cls.name in modules:
                continue
            if not any(_qualified_name(base, {}) == 'unittest.TestCase' for base in cls.bases):
                continue
            for method in cls.body:
                if isinstance(method, ast.FunctionDef) and method.name.startswith('test'):
                    selector = cls.name + '.' + method.name
                    candidates.setdefault(selector, []).append(module)
    if not candidates:
        return
    # Match complete simple commands only. Never rewrite generated Python.
    command = re.compile(
        r'(?m)(?:^[ \t]*|`)(?:python(?:3(?:\.\d+)?)?|py(?:[ \t]+-3)?)'
        r'[ \t]+-m[ \t]+unittest[ \t]+(?:-[vq][ \t]+)?'
        r'(?P<target>\w+\.\w+)(?=[ \t]*(?:`|\r?$))'
    )

    def qualify(match):
        target = match['target']
        owners = candidates.get(target, ())
        if len(owners) != 1:
            return match[0]
        return match[0][:-len(target)] + owners[0] + '.' + target

    for field in ('readme', 'build_steps', 'code_explanation', 'deployment', 'git_commands'):
        brief[field] = command.sub(qualify, brief[field])
    brief['testing_steps'] = [command.sub(qualify, step) for step in brief['testing_steps']]


def _check_unittest_commands(brief, trees):
    """Check copyable unittest selectors against supplied ASTs, without imports.

    This verifies named targets, not runtime assertions or test discovery hooks.
    Root-level source files are the supported guide layout.
    """
    modules = {}
    for item, tree in zip(brief['files'], trees):
        members = {}
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                members[node.name] = {n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            elif isinstance(node, ast.FunctionDef):
                members[node.name] = set()
        modules[item['path'][:-3]] = members
    sections = [brief[field] for field in TEXT_FIELDS]
    sections.extend(value for field in TRIPLE_FIELDS for value in brief[field])
    commands = re.compile(r'\b(?:python(?:3(?:\.\d+)?)?|py(?:\s+-3)?)\s+-m\s+unittest\b([^\r\n`]*)')
    flags = {'-v', '-q', '-f', '-c', '-b', '--verbose', '--quiet', '--failfast', '--catch', '--buffer', '--locals'}
    for section in sections:
        for match in commands.finditer(section):
            # Read lazily so apostrophes after a prose boundary cannot
            # invalidate an already complete command. Keep shell comments.
            iterator = shlex.shlex(match.group(1).replace('.\\', './'), posix=True)
            iterator.whitespace_split = True
            targets = []
            try:
                for token in iterator:
                    if token in flags:
                        continue
                    if token == '-k':
                        if next(iterator, None) is None:
                            _fail('invalid unittest command [project_test_command]')
                        continue
                    # Unquoted explanatory prose is outside a copied command.
                    if targets and token in ('to', 'for', 'and', 'then', 'which'):
                        break
                    targets.append(token if token == '.' else token.rstrip('.,;'))
            except ValueError:
                _fail('invalid unittest command [project_test_command]')
            if not targets or targets[0] == 'discover':
                options, pattern = iter(targets[1:]), 'test*.py'
                for option in options:
                    value = next(options, None)
                    if option in ('-s', '--start-directory', '-t', '--top-level-directory') and value in ('.', './'):
                        continue
                    if option in ('-p', '--pattern') and value is not None:
                        pattern = value
                        continue
                    _fail('unsupported unittest discovery layout [project_test_command]')
                if not any(fnmatchcase(name + '.py', pattern) for name in modules):
                    _fail('unittest command needs supplied tests [project_test_command]')
                continue
            for target in targets:
                if target.startswith('./'):
                    target = target[2:]
                if target.endswith('.py'):
                    target = target[:-3]
                parts = target.split('.')
                # Report only the failing level, never a generated selector.
                if len(parts) > 3:
                    _fail('invalid unittest selector depth [project_test_command]')
                if parts[0] not in modules:
                    _fail('unittest module missing [project_test_command]')
                if len(parts) >= 2 and parts[1] not in modules[parts[0]]:
                    _fail('unittest class or function missing [project_test_command]')
                if len(parts) == 3 and parts[2] not in modules[parts[0]][parts[1]]:
                    _fail('unittest method missing [project_test_command]')


def _check_known_content_errors(brief, trees, difficulty):
    """Regression checks for observed mistakes; not general semantic verification."""
    identifiers = set()
    all_code = '\n'.join(item['content'] for item in brief['files'])
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                identifiers.add(node.name)
            if isinstance(node, ast.Name):
                identifiers.add(node.id)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                identifiers.update(alias.asname or alias.name for alias in node.names)
                if difficulty == 'Beginner' and any(a.name == 'LabelEncoder' for a in node.names):
                    _fail('beginner categorical inputs need OneHotEncoder in a train-fitted pipeline; string targets need no LabelEncoder')
            if isinstance(node, ast.ExceptHandler):
                broad = node.type is None or (isinstance(node.type, ast.Name) and node.type.id in ('Exception', 'BaseException'))
                propagates = any(isinstance(n, (ast.Raise, ast.Return)) or
                                 (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                  and n.func.attr == 'exit') for n in ast.walk(node))
                if broad and not propagates:
                    _fail('broad exception handlers must propagate failure, not only print it')
    for name in re.findall(r'\b(?:load|train|evaluate|preprocess)(?:_[A-Za-z0-9]+)+\b', brief['code_explanation']):
        if name not in identifiers:
            _fail('code explanation names a function absent from the starter')
    answers = ' '.join(brief['interview_qa']).lower()
    negated_ovr = re.search(r'(?:not|rather than|instead of)(?:\s+\w+){0,5}\s+(?:one.vs.rest|ovr)', answers)
    if ('logisticregression' in all_code.lower() and 'OneVsRestClassifier' not in all_code
            and re.search(r'one.vs.rest|\bovr\b', answers) and not negated_ovr):
        _fail('default LogisticRegression multiclass explanation must describe multinomial behavior, not automatic OvR')
    errors = ' '.join(brief['common_errors']).lower()
    if 'new labels' in errors and 'dropna' in errors:
        _fail('dropna is not a fix for unseen categories; use appropriate unknown-category handling')
    if re.search(r'(?m)^\s*echo\b[^\n]*\\n', brief['git_commands']):
        _fail('echo with literal backslash-n does not portably create ignore-file lines')


def parse_project_brief(raw, *, difficulty, allowed_models, qualify_tests=False):
    """Check shape, Python 3.10 syntax, imports and specific known bad API patterns.

    No generated code is run, package installed, URL fetched or API called here.
    This is a static gate, not proof of runtime, dataset or explanation accuracy.
    """
    try:
        brief = json.loads(raw, object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as error:
        if isinstance(error, ProjectValidationError):
            raise
        _fail('expected a complete JSON object')
    expected = set(BRIEF_SCHEMA['required'])
    if not isinstance(brief, dict) or set(brief) != expected:
        _fail('required sections missing or unexpected fields present')
    for key in TEXT_FIELDS:
        if not _nonempty(brief[key]):
            _fail(f'{key} must contain text')
    for key in TRIPLE_FIELDS:
        values = brief[key]
        if not isinstance(values, list) or len(values) != 3 or not all(map(_nonempty, values)):
            _fail(f'{key} requires exactly three nonempty strings')

    brief['dataset_url'] = validate_dataset_url(brief['dataset_url'])

    requirements = brief['requirements']
    if not isinstance(requirements, list) or any(
        not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name)
        for name in requirements
    ):
        _fail('requirements must be distribution names, without commands or version guesses')
    packages = {_distribution(name) for name in requirements}
    if len(packages) != len(requirements):
        _fail('duplicate dependency declarations')
    if 'google-generativeai' in packages:
        _fail('legacy Gemini SDK; use google-genai')
    if difficulty == 'Beginner' and not packages <= BEGINNER_PACKAGES:
        _fail('beginner guides must use the agreed basic Python/ML stack')

    files = brief['files']
    if not isinstance(files, list):
        _file_fail('starter_files_type')
    if not 1 <= len(files) <= 6:
        _file_fail('starter_files_count')
    paths = []
    seen_paths = set()
    trees = []
    for index, item in enumerate(files, 1):
        if not isinstance(item, dict) or set(item) != {'path', 'content'}:
            _file_fail('starter_file_shape', index)
        if not isinstance(item['path'], str):
            _file_fail('starter_file_name_type', index)
        if not re.fullmatch(r'[A-Za-z_]\w*\.py', item['path'], flags=re.ASCII):
            _file_fail('starter_file_name_unsafe', index)
        if not isinstance(item['content'], str):
            _file_fail('starter_file_source_type', index)
        if not item['content'].strip():
            _file_fail('starter_file_source_empty', index)
        if item['path'].casefold() in seen_paths:
            _file_fail('starter_file_duplicate', index)
        seen_paths.add(item['path'].casefold())
        paths.append(item['path'])
    local_modules = {name[:-3] for name in paths}

    # Model examples must use the configured IDs, not an unverified alternative.
    serialized = json.dumps(brief, ensure_ascii=False)
    if 'google.generativeai' in serialized or 'google-generativeai' in serialized:
        _fail('legacy Gemini SDK instructions; use google-genai')
    for model in MODEL_ID.findall(serialized):
        if model.startswith('gemini-1.5'):
            _fail('retired Gemini 1.5 model in guide')
        if model.rstrip('.') not in allowed_models:
            _fail('model examples must use the configured model IDs')

    for index, item in enumerate(files, 1):
        name, code = item['path'], item['content']
        try:
            tree = ast.parse(code, filename=name, feature_version=(3, 10))
            trees.append(tree)
            compile(tree, name, 'exec', dont_inherit=True)  # compile only; never exec
        except (SyntaxError, ValueError, TypeError, RecursionError) as error:
            # Never retain the raw exception, its filename, message or source line.
            raise StarterSourceError(index, error) from None
        imports, aliases = {}, {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.setdefault(alias.name.split('.')[0], node.lineno)
                    aliases[alias.asname or alias.name] = alias.name
                    if alias.name.startswith('google.generativeai'):
                        _file_fail('starter_file_legacy_import', index)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    _file_fail('starter_file_relative_import', index)
                module = node.module or ''
                imports.setdefault(module.split('.')[0], node.lineno)
                for alias in node.names:
                    aliases[alias.asname or alias.name] = module + '.' + alias.name
                if (module.startswith('google.generativeai') or
                        (module == 'google' and any(a.name == 'generativeai' for a in node.names))):
                    _file_fail('starter_file_legacy_import', index)
        for root, line in sorted(imports.items(), key=lambda item: item[1]):
            if root in local_modules or root in sys.stdlib_module_names:
                continue
            distribution = IMPORT_DISTRIBUTIONS.get(root, root)
            if _distribution(distribution) not in packages:
                raise StarterDependencyError(index, line, root)
        _check_input_fallbacks(tree, aliases, index)
        _check_tabular_loading(tree, aliases, index)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = _qualified_name(node.func, aliases)
            # A row offset is not an elapsed hour in the irregular UCI 492 series.
            if ('/dataset/492/' in brief['dataset_url'] and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'shift' and isinstance(node.func.value, ast.Subscript)
                    and getattr(node.func.value.slice, 'value', None) == 'traffic_volume'
                    and not any(k.arg == 'freq' and isinstance(k.value, ast.Constant)
                                and k.value.value in ('h', '1h', '60min') for k in node.keywords)):
                _file_fail('starter_file_traffic_lag', index)
            if target in ('sklearn.metrics.mean_squared_error', 'sklearn.metrics.mean_squared_log_error'):
                if any(keyword.arg == 'squared' for keyword in node.keywords):
                    _file_fail('starter_file_sklearn_squared', index)
            if target == 'sklearn.model_selection.train_test_split':
                permitted = {'test_size', 'train_size', 'random_state', 'shuffle', 'stratify'}
                if any(key.arg is not None and key.arg not in permitted for key in node.keywords):
                    _file_fail('starter_file_api_argument', index)
    count_issue = hourly_issue(files, trees)
    if count_issue is not None:
        _file_fail("starter_file_hourly_count", count_issue)
    fixture_issue = find_fixture_split_issue(files, trees)
    if fixture_issue is not None:
        _file_fail('starter_file_fixture_split', fixture_issue)
    if qualify_tests:
        _qualify_test_commands(brief, trees)
    _check_unittest_commands(brief, trees)
    _check_known_content_errors(brief, trees, difficulty)
    details = []
    issues = quality_issues(brief, trees, details)
    if issues:
        raise GuideQualityError(issues, details)
    return brief


def _code_block(content, language=''):
    # README can contain its own fenced examples; avoid breaking the outer block.
    longest = max((len(x) for x in re.findall(r'`+', content)), default=0)
    fence = '`' * max(3, longest + 1)
    return f'{fence}{language}\n{content.rstrip()}\n{fence}'


def render_project_brief(brief, *, next_domain):
    """Render checked fields; the next-domain footer is owned by Pika."""
    numbered = lambda values: '\n\n'.join(f'{i}. {value}' for i, value in enumerate(values, 1))
    files = '\n\n'.join(f"*{item['path']}*\n{_code_block(item['content'], 'python')}" for item in brief['files'])
    requirements = _code_block('\n'.join(brief['requirements']), 'text')
    sections = [
        ('🎯 1. Project & overview', brief['title'] + '\n\n' + brief['overview']),
        ('📊 2. Dataset', f"{brief['dataset_name']}\n{brief['dataset_url']}\n{brief['dataset_instructions']}"),
        ('🛠️ 3. Starter files & explanation', files + '\n\n*requirements.txt*\n' + requirements + '\n\n' + brief['code_explanation']),
        ('📅 4. Weekly schedule', brief['schedule']),
        ('🛠️ 5. Build instructions — WHERE / WHAT / EXPECT', brief['build_steps']),
        ('🛠️ 6. Git commands', _code_block(brief['git_commands'], 'bash')),
        ('🛠️ 7. README.md', _code_block(brief['readme'], 'markdown')),
        ('🐛 8. Three common errors & fixes', numbered(brief['common_errors'])),
        ('✅ 9. Three testing steps', numbered(brief['testing_steps'])),
        ('🚀 10. Run locally / optional deployment', brief['deployment']),
        ('💼 11. LinkedIn draft — use after building and testing', brief['linkedin']),
        ('💼 12. Interview reflection', numbered(brief['interview_qa'])),
        ("🔮 13. Next week's domain", next_domain),
    ]
    return '\n\n'.join(f'*{heading}*\n\n{content}' for heading, content in sections)
