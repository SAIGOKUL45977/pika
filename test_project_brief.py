"""Offline static-gate and project lifecycle checks; no generated source is run."""

import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import traceback
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'tools'))
import project_brief as gate
import project_generator as project


MODELS = ('gemini-3.6-flash', 'openai/gpt-oss-20b')
UNSET = object()


def fixture():
    data = {key: 'Offline fixture text.' for key in gate.TEXT_FIELDS}
    data.update(title='Offline sports example', dataset_name='Offline dataset example',
                dataset_url='https://archive.ics.uci.edu/dataset/1/offline-fixture',
                files=[{'path':'app.py', 'content':'import math\nprint(math.sqrt(4))\n'}],
                requirements=[], readme='# Offline example\n\n```bash\npython app.py\n```')
    for key in gate.TRIPLE_FIELDS:
        data[key] = ['First example.', 'Second example.', 'Third example.']
    return data


class ProjectBriefTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        for target in ('connect', 'connect_ex'):
            block = patch.object(socket.socket, target, side_effect=AssertionError('No network'))
            block.start()
            self.addCleanup(block.stop)

    def parse(self, data=UNSET, difficulty='Beginner'):
        return gate.parse_project_brief(json.dumps(self.data if data is UNSET else data),
                                        difficulty=difficulty, allowed_models=MODELS)

    def test_missing_file_must_not_select_fixture(self):
        for source in (
            "import os\nif path and os.path.exists(path):\n    read(path)\nelse:\n    get_fixture_csv()",
            "if not path.is_file():\n    return_synthetic_data()",
            "rows = read(path) if path.exists() else synthetic_rows()",
        ):
            with self.subTest(source=source):
                self.data['files'][0]['content'] = source
                with self.assertRaisesRegex(gate.ProjectValidationError, 'starter_file_missing_input'):
                    self.parse()

    def test_missing_live_readings_must_not_be_invented(self):
        for name in ('temperature', 'weathercode'):
            self.data['files'][0]['content'] = (
                "def predict(data):\n    current = data.get('current_weather', {})\n"
                f"    return current.get('{name}', 0)")
            with self.assertRaisesRegex(gate.ProjectValidationError, 'starter_file_weather_default'):
                self.parse()

    def test_explicit_demo_and_required_readings_are_allowed(self):
        self.data['files'][0]['content'] = (
            "def read(path, data):\n"
            "    rows = get_fixture_csv() if path is None else path.read_text()\n"
            "    return rows, data['current_weather']['temperature']")
        self.parse()

    def test_valid_guide_has_all_sections_and_deterministic_next_domain(self):
        brief = self.parse()
        rendered = gate.render_project_brief(brief, next_domain='Agriculture')
        self.assertIn('app.py', rendered)
        self.assertIn('requirements.txt', rendered)
        self.assertIn('13. Next week', rendered)
        self.assertTrue(rendered.endswith('Agriculture'))
        self.assertIn('````markdown', rendered)  # nested README fences stay balanced

    def test_malformed_truncated_and_duplicate_json_never_echo_payload(self):
        for raw in ('private-provider-payload', '{"title":',
                    '{"title":"private-provider-payload","title":"duplicate"}'):
            with self.subTest(raw=raw), self.assertRaises(gate.ProjectValidationError) as failure:
                gate.parse_project_brief(raw, difficulty='Beginner', allowed_models=MODELS)
            self.assertNotIn('private-provider-payload', str(failure.exception))

    def test_missing_unknown_empty_or_wrongly_typed_sections_fail(self):
        bad = []
        data = fixture(); del data['schedule']; bad.append(data)
        data = fixture(); data['next_domain'] = 'Healthcare'; bad.append(data)
        data = fixture(); data['build_steps'] = ' '; bad.append(data)
        data = fixture(); data['overview'] = 1; bad.append(data)
        bad.extend([[], None, 'text'])
        for data in bad:
            with self.subTest(data=data), self.assertRaises(gate.ProjectValidationError):
                self.parse(data)

    def test_three_errors_tests_and_interview_answers_are_required(self):
        for key in gate.TRIPLE_FIELDS:
            for value in ([], ['one'], ['a', 'b', 'c', 'd'], ['a', 'b', ''], 'abc'):
                data = fixture(); data[key] = value
                with self.subTest(key=key, value=value), self.assertRaises(gate.ProjectValidationError):
                    self.parse(data)

    def test_dataset_urls_have_specific_allowed_source_paths(self):
        for url in ('http://archive.ics.uci.edu/dataset/1/x', 'https://kaggle.com/',
                    'https://kaggle.com/datasets/', 'https://kaggle.com.example.org/datasets/x',
                    'https://user:pass@kaggle.com/datasets/x', 'https://[bad', 'file:///tmp/x'):
            data = fixture(); data['dataset_url'] = url
            with self.subTest(url=url), self.assertRaises(gate.ProjectValidationError):
                self.parse(data)
        for url in ('https://www.kaggle.com/datasets/example/offline',
                    'https://huggingface.co/datasets/example/offline'):
            data = fixture(); data['dataset_url'] = url
            self.parse(data)

    def test_empty_unsafe_duplicate_or_nonpython_files_fail(self):
        for files in ([], [{'path':'../app.py','content':'pass'}],
                      [{'path':'/app.py','content':'pass'}], [{'path':'app.js','content':'x'}],
                      [{'path':'app.py','content':''}], [{'path':'app.py','content':'pass','extra':1}],
                      [{'path':'App.py','content':'pass'}, {'path':'app.py','content':'pass'}]):
            data = fixture(); data['files'] = files
            with self.subTest(files=files), self.assertRaises(gate.ProjectValidationError):
                self.parse(data)

    def test_starter_file_rejections_identify_category_and_position_privately(self):
        cases = [
            (None, 'starter_files_type', None),
            ([], 'starter_files_count', None),
            ([{'path': 'app.py', 'content': 'pass'}] * 7, 'starter_files_count', None),
            (['private-secret'], 'starter_file_shape', 1),
            ([{'path': 'app.py', 'content': 'private-secret', 'extra': 1}], 'starter_file_shape', 1),
            ([{'path': None, 'content': 'private-secret'}], 'starter_file_name_type', 1),
            ([{'path': 'src/private-secret.py', 'content': 'private-secret'}], 'starter_file_name_unsafe', 1),
            ([{'path': 'private-secret.py', 'content': 'private-secret'}], 'starter_file_name_unsafe', 1),
            ([{'path': 'README.md', 'content': 'private-secret'}], 'starter_file_name_unsafe', 1),
            ([{'path': '/private-secret.py', 'content': 'private-secret'}], 'starter_file_name_unsafe', 1),
            ([{'path': 'app.py', 'content': None}], 'starter_file_source_type', 1),
            ([{'path': 'app.py', 'content': ''}], 'starter_file_source_empty', 1),
            ([{'path': 'app.py', 'content': ' \n\t'}], 'starter_file_source_empty', 1),
        ]
        for files, code, index in cases:
            data = fixture(); data['files'] = files
            with self.subTest(code=code), self.assertRaises(gate.ProjectValidationError) as failure:
                self.parse(data)
            message = str(failure.exception)
            self.assertIn(code, message)
            self.assertNotIn('private-secret', message)
            if index is not None:
                self.assertIn('file=' + str(index), message)

    def test_duplicate_starter_file_error_points_to_the_second_entry(self):
        data = fixture(); data['files'] = [
            {'path': 'private_secret.py', 'content': 'pass'},
            {'path': 'Private_Secret.py', 'content': 'pass'},
        ]
        with self.assertRaises(gate.ProjectValidationError) as failure:
            self.parse(data)
        self.assertIn('starter_file_duplicate', str(failure.exception))
        self.assertIn('file=2', str(failure.exception))
        self.assertNotIn('private_secret', str(failure.exception).lower())

    def test_source_failures_hide_generated_text_even_in_tracebacks(self):
        for source, code in (('def private_secret(:\n', 'starter_file_syntax'),
                             ('return "private_secret"\n', 'starter_file_syntax'),
                             ('import private_secret\n', 'starter_file_imports')):
            data = fixture(); data['files'] = [{'path': 'private_generated.py', 'content': source}]
            try:
                self.parse(data)
            except gate.ProjectValidationError as failure:
                rendered = ''.join(traceback.format_exception(type(failure), failure, failure.__traceback__))
                self.assertIn(code, rendered)
                self.assertIn('file=1', str(failure))
                self.assertNotIn('private_secret', rendered)
                self.assertNotIn('private_generated', rendered)
            else:
                self.fail('invalid source passed validation')

    def test_source_diagnostics_report_numeric_location_without_source_or_filename(self):
        for source, category, line in (
            ('def private_secret(:\n', 'SyntaxError', 1),
            ('if True:\nprivate_secret = 1\n', 'IndentationError', 2),
            ('return "private_secret"\n', 'SyntaxError', 1),
        ):
            data = fixture()
            data['files'] = [
                {'path': 'app.py', 'content': 'pass\n'},
                {'path': 'private_generated.py', 'content': source},
            ]
            with self.subTest(category=category), self.assertRaises(gate.StarterSourceError) as failure:
                self.parse(data)
            diagnostics = failure.exception.diagnostics
            self.assertEqual((diagnostics['file'], diagnostics['category'], diagnostics['line']),
                             (2, category, line))
            self.assertGreater(diagnostics['offset'], 0)
            self.assertLessEqual(set(diagnostics), {'file', 'category', 'line', 'offset'})
            self.assertNotIn('private_secret', str(failure.exception))
            self.assertNotIn('private_generated', str(failure.exception))

    def test_non_syntax_compiler_exceptions_have_only_allowlisted_category(self):
        for kind in (ValueError, TypeError, RecursionError):
            with self.subTest(category=kind.__name__), \
                 patch.object(gate.ast, 'parse', side_effect=kind('private-compiler-text')), \
                 self.assertRaises(gate.StarterSourceError) as failure:
                self.parse()
            self.assertEqual(failure.exception.diagnostics,
                             {'file': 1, 'category': kind.__name__})
            self.assertNotIn('private-compiler-text', str(failure.exception))

    def test_existing_safe_custom_module_names_remain_valid(self):
        data = fixture(); data['files'][0]['path'] = 'custom_module.py'
        self.assertEqual(self.parse(data)['files'], data['files'])

    def test_file_contract_is_shared_by_prompt_and_schema(self):
        schema = gate.build_brief_schema('Beginner')
        self.assertIn(schema['properties']['files']['description'], project.build_prompt(3, 'Finance', 'Beginner'))
        names = schema['properties']['files']['items']['properties']['path']['enum']
        self.assertIn('app.py', names)
        self.assertIn('main.py', names)
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            data = fixture(); data['files'][0]['path'] = name
            with self.subTest(name=name):
                self.parse(data)

    def test_legacy_uci_url_support_does_not_regenerate_or_record_a_week(self):
        data = fixture()
        data['dataset_url'] = 'https://archive.ics.uci.edu/ml/datasets/Bank+Marketing'
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'call_gemini', return_value=json.dumps(data)) as call, \
             patch.object(project, 'record_success') as history, \
             contextlib.redirect_stdout(io.StringIO()):
            brief, entry = project.generate_project_guide()
        self.assertEqual(brief['dataset_url'], data['dataset_url'])
        self.assertEqual((entry['week'], entry['domain']), (3, 'Finance'))
        call.assert_called_once()
        history.assert_not_called()

    def test_dataset_host_variants_are_safely_normalized(self):
        for url, expected in (
            ('https://ARCHIVE.ICS.UCI.EDU:443/dataset/222/bank+marketing',
             'https://archive.ics.uci.edu/dataset/222/bank+marketing'),
            ('https://www.archive.ics.uci.edu/dataset/222/bank+marketing',
             'https://archive.ics.uci.edu/dataset/222/bank+marketing'),
            ('https://WWW.KAGGLE.COM:443/datasets/example/offline',
             'https://www.kaggle.com/datasets/example/offline'),
        ):
            data = fixture(); data['dataset_url'] = url
            with self.subTest(url=url):
                self.assertEqual(self.parse(data)['dataset_url'], expected)

    def test_dataset_provider_identifiers_and_landing_paths_are_required(self):
        for url in (
            'https://archive.ics.uci.edu/dataset/not-a-numeric-id/invented',
            'https://archive.ics.uci.edu/dataset/0/invented',
            'https://archive.ics.uci.edu/dataset/222/bank/extra',
            'https://archive.ics.uci.edu/ml/datasets/',
            'https://www.kaggle.com/datasets/owner-only',
            'https://www.kaggle.com/datasets/owner/name/file.csv',
            'https://huggingface.co/datasets/owner/name/tree/main',
            'https://huggingface.co/datasets/owner/bad..name',
            'https://huggingface.co/datasets/owner/name.git',
        ):
            data = fixture(); data['dataset_url'] = url
            with self.subTest(url=url), self.assertRaisesRegex(
                gate.ProjectValidationError, 'dataset_url_(path|identifier)'
            ):
                self.parse(data)

    def test_dataset_path_navigation_and_encoding_cannot_escape_the_gate(self):
        for path in ('../models', '%2e%2e/models', '%252e%252e/models',
                     'owner%2Fname/other', 'owner%5cname/other',
                     'owner//name', 'owner/%00name', 'owner/%FF',
                     'owner/%GG', 'owner/name;extra'):
            data = fixture(); data['dataset_url'] = 'https://huggingface.co/datasets/' + path
            with self.subTest(path=path), self.assertRaisesRegex(
                gate.ProjectValidationError, 'dataset_url_(path|identifier|syntax)'
            ):
                self.parse(data)

    def test_dataset_url_error_codes_do_not_echo_private_values(self):
        for url, code in (
            ('http://archive.ics.uci.edu/dataset/222/private-path?token=private-query', 'scheme'),
            ('https://private-user:private-password@archive.ics.uci.edu/dataset/222/x', 'credentials'),
            ('https://private-host.example/datasets/x?token=private-query', 'host'),
            ('https://archive.ics.uci.edu:444/dataset/222/private-path', 'port'),
            ('https://archive.ics.uci.edu:private-port/dataset/222/x', 'syntax'),
            ('https://[private-host', 'syntax'),
            ('https://archive.ics.uci.edu/dataset/222/pri\nvate-path', 'syntax'),
            ('https://archive.ics.uci.edu/not-datasets/private-path?token=private-query', 'path'),
        ):
            data = fixture(); data['dataset_url'] = url
            with self.subTest(code=code), self.assertRaises(gate.ProjectValidationError) as failure:
                self.parse(data)
            self.assertIn('dataset_url_' + code, str(failure.exception))
            self.assertNotIn('private-', str(failure.exception))
            self.assertNotIn(url, str(failure.exception))

    def test_dataset_url_prompt_and_schema_share_the_same_contract(self):
        description = gate.BRIEF_SCHEMA['properties']['dataset_url']['description']
        prompt = project.build_prompt(3, 'Finance', 'Beginner')
        self.assertIn(description, prompt)
        for template in ('archive.ics.uci.edu/dataset/', 'kaggle.com/datasets/',
                         'huggingface.co/datasets/', 'archive.ics.uci.edu/ml/datasets/'):
            self.assertIn(template, description)

    def test_invalid_dataset_does_not_trigger_extra_generation_or_history_writes(self):
        data = fixture(); data['dataset_url'] = 'https://example.org/private-dataset'
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'call_gemini', return_value=json.dumps(data)) as call, \
             patch.object(project, 'record_success') as history, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(gate.ProjectValidationError, 'dataset_url_host'):
                project.generate_project_guide()
        call.assert_called_once()
        history.assert_not_called()
        self.assertNotIn('private-dataset', output.getvalue())

    def test_dataset_paths_allow_realistic_variants_and_preserve_queries(self):
        for url in (
            'https://archive.ics.uci.edu/dataset/222',
            'https://archive.ics.uci.edu/dataset/222/bank%2Bmarketing/',
            'https://archive.ics.uci.edu/ml/datasets/Bank%20Marketing',
            'https://archive.ics.uci.edu/ml/datasets/Statlog+(German+Credit+Data)',
            'https://huggingface.co/datasets/imdb',
            'https://huggingface.co/datasets/example/Some_Data.v2',
            'https://www.kaggle.com/datasets/example/offline?select=data.csv#data',
        ):
            data = fixture(); data['dataset_url'] = url
            with self.subTest(url=url):
                self.assertEqual(self.parse(data)['dataset_url'], url)

    def test_dataset_shape_check_does_not_claim_to_verify_existence(self):
        data = fixture()
        data['dataset_url'] = 'https://archive.ics.uci.edu/dataset/999999999/offline-fixture'
        self.assertEqual(self.parse(data)['dataset_url'], data['dataset_url'])

    def test_request_schemas_are_isolated_from_each_other_and_the_base(self):
        original = json.dumps(gate.BRIEF_SCHEMA, sort_keys=True)
        schema = gate.build_brief_schema('Beginner')
        schema['properties']['requirements']['items']['enum'].append('outside-package')
        schema['properties']['dataset_url']['description'] = 'mutated'
        schema['required'].clear()
        self.assertEqual(json.dumps(gate.BRIEF_SCHEMA, sort_keys=True), original)
        fresh = gate.build_brief_schema('Beginner')
        self.assertNotIn('outside-package', fresh['properties']['requirements']['items']['enum'])
        self.assertEqual(fresh['properties']['dataset_url']['description'], gate.DATASET_URL_DESCRIPTION)
        self.assertEqual(gate.build_brief_schema('Intermediate'), gate.BRIEF_SCHEMA)

    def test_generator_passes_its_rotated_difficulty_to_the_client(self):
        for history_size, difficulty in ((2, 'Beginner'), (3, 'Intermediate'),
                                         (6, 'Advanced'), (9, 'Expert')):
            with self.subTest(difficulty=difficulty), \
                 patch.object(project, 'load_history', return_value=[{}] * history_size), \
                 patch.object(project, 'call_gemini', return_value=json.dumps(fixture())) as call, \
                 patch.object(project, 'record_success') as history, \
                 contextlib.redirect_stdout(io.StringIO()):
                _, entry = project.generate_project_guide()
            self.assertEqual(call.call_args.kwargs['difficulty'], difficulty)
            self.assertEqual(call.call_args.kwargs['request_stats'], {})
            self.assertEqual(entry['difficulty'], difficulty)
            if difficulty == 'Beginner':
                self.assertIn(gate.BEGINNER_REQUIREMENTS_DESCRIPTION, call.call_args.args[0])
            else:
                self.assertNotIn(gate.BEGINNER_REQUIREMENTS_DESCRIPTION, call.call_args.args[0])
            history.assert_not_called()

    def test_final_gate_still_rejects_outside_beginner_dependencies(self):
        data = fixture(); data['requirements'] = ['seaborn']
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'call_gemini', return_value=json.dumps(data)) as call, \
             patch.object(project, 'record_success') as history, \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(gate.ProjectValidationError, 'agreed basic Python/ML stack'):
                project.generate_project_guide()
        call.assert_called_once()
        history.assert_not_called()

    def test_beginner_guides_allow_empty_or_allowed_dependencies(self):
        for requirements in ([], ['numpy'], ['pandas', 'scikit-learn'],
                             ['matplotlib', 'numpy', 'pandas', 'scikit-learn']):
            data = fixture(); data['requirements'] = requirements
            with self.subTest(requirements=requirements):
                self.assertEqual(self.parse(data)['requirements'], requirements)

    def test_undeclared_imports_still_fail_even_with_allowed_requirements(self):
        data = fixture(); data['requirements'] = ['pandas']
        data['files'][0]['content'] = 'import seaborn\n'
        with self.assertRaisesRegex(gate.ProjectValidationError, 'absent from its requirements'):
            self.parse(data)

    def test_invalid_python_and_post_310_syntax_fail(self):
        for code in ('def broken(:', 'return 1', '```python\nprint(1)\n```',
                     'try:\n    pass\nexcept* ValueError:\n    pass\n'):
            self.data['files'][0]['content'] = code
            with self.subTest(code=code), self.assertRaises(gate.ProjectValidationError):
                self.parse()

    def csv_guide(self, code):
        data = fixture()
        data['requirements'] = ['pandas']
        data['files'] = [{'path': 'data.py', 'content': code}]
        return data

    def test_csv_loader_requires_explicit_missing_marker_policy(self):
        for prefix, call in (
            ('import pandas as pd', 'pd.read_csv'),
            ('from pandas import read_csv as read', 'read'),
            ('import pandas', 'pandas.read_csv'),
        ):
            for options in ('', ', na_values=None', ', na_values=["?"], na_filter=False',
                            ', keep_default_na=False, na_values=[]', ', keep_default_na=True, na_filter=False'):
                code = f'{prefix}\ndf = {call}("private-file.csv", dtype={{"A2": float}}{options})\n'
                with self.subTest(call=call, options=options):
                    with self.assertRaisesRegex(
                        gate.ProjectValidationError, 'starter_file_csv_missing_policy'
                    ) as failure:
                        self.parse(self.csv_guide(code))
                    self.assertNotIn('private-file', str(failure.exception))

    def test_csv_loader_requires_explicit_datatypes(self):
        for dtype in ('', ', dtype=None', ', dtype={} '):
            code = f'import pandas as pd\ndf = pd.read_csv("data.csv", na_values=["?"]{dtype})\n'
            with self.subTest(dtype=dtype), self.assertRaisesRegex(
                gate.ProjectValidationError, 'starter_file_csv_dtype'
            ):
                self.parse(self.csv_guide(code))

    def test_csv_policy_allows_declared_markers_and_dtypes_without_execution(self):
        for options in (
            'na_values=["?"], dtype={"A2": float, "A14": float}',
            'na_values=[], dtype={"value": float}',
            'keep_default_na=True, dtype=str, usecols=None',
            'na_values={"A2": ["?"]}, dtype={"A2": float}',
            'na_values=MISSING_VALUES, dtype=DTYPES',
        ):
            code = ('import pandas as pd\nMISSING_VALUES = ["?"]\n'
                    'DTYPES = {"A2": float}\n'
                    f'df = pd.read_csv("must-not-be-opened.csv", {options})\n')
            with self.subTest(options=options):
                self.parse(self.csv_guide(code))
        # A local function named read_csv is not the pandas API.
        self.parse(self.csv_guide('def read_csv():\n    return []\nread_csv()\n'))

    def test_csv_names_cannot_hide_raw_width_even_with_aliases(self):
        for prefix, call in (
            ('import pandas as pd', 'pd.read_csv'),
            ('from pandas import read_csv as read', 'read'),
            ('import pandas', 'pandas.read_csv'),
        ):
            source = (f'{prefix}\nEXPECTED = ["value", "target"]\n'
                      f'df = {call}("private-path.csv", header=None, names=EXPECTED, '
                      'na_values=["?"], dtype=object)\n')
            with self.subTest(call=call), self.assertRaisesRegex(
                gate.ProjectValidationError, 'starter_file_csv_raw_schema'
            ) as failure:
                self.parse(self.csv_guide(source))
            self.assertNotIn('private-path', str(failure.exception))

    def test_csv_options_cannot_select_or_discard_fields_before_validation(self):
        for option in ('names=["x", "target"]', 'names=COLUMNS', 'usecols=[0, 1]',
                       'index_col=0', 'index_col=False',
                       'on_bad_lines="skip"', 'on_bad_lines="warn"',
                       'on_bad_lines=repair_line', '**options'):
            source = ('import pandas as pd\n'
                      f'df = pd.read_csv("data.csv", na_values=[], dtype=object, {option})\n')
            with self.subTest(option=option), self.assertRaisesRegex(
                gate.ProjectValidationError, 'starter_file_csv_raw_schema'
            ):
                self.parse(self.csv_guide(source))

    def test_csv_read_then_validate_and_rename_is_allowed_without_file_access(self):
        source = '''import csv
import io
from pathlib import Path
import pandas as pd
EXPECTED = ["value", "target"]
def load_data(source):
    text = Path(source).read_text(encoding="utf-8")
    for row in csv.reader(io.StringIO(text)):
        if len(row) != len(EXPECTED):
            raise ValueError("Unexpected CSV field count")
    raw = pd.read_csv(io.StringIO(text), header=None, na_values=["?"], dtype=object)
    raw.columns = EXPECTED
    return raw
'''
        with patch('builtins.open', side_effect=AssertionError('Must not open generated paths')):
            self.parse(self.csv_guide(source))
        for options in ('names=None, index_col=None, on_bad_lines="error"', 'header=0'):
            self.parse(self.csv_guide('import pandas as pd\n'
                       f'df = pd.read_csv("data.csv", na_values=[], dtype=object, {options})\n'))

    def unittest_guide(self, command):
        data = fixture()
        data['files'].append({'path': 'test_app.py', 'content': '''import unittest
class TestSample(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(2 + 2, 4)
'''})
        data['testing_steps'][0] = f'Run `{command}` to check the supplied code.'
        return data

    def test_unittest_module_class_and_method_selectors_match_supplied_source(self):
        for command in ('python -m unittest test_app.py', 'python3 -m unittest -v test_app',
                        'python3.10 -m unittest test_app.TestSample',
                        'python -m unittest test_app.TestSample.test_valid',
                        'py -3 -m unittest -q test_app.TestSample.test_valid',
                        'python -m unittest ./test_app.py',
                        r'python -m unittest .\test_app.py',
                        'python -m unittest', 'python -m unittest discover -v',
                        'python -m unittest discover -s . -t . -p "test*.py"',
                        'python -m unittest -k valid test_app'):
            with self.subTest(command=command):
                self.parse(self.unittest_guide(command))

    def test_unittest_missing_module_class_or_method_is_rejected_privately(self):
        for target in ('TestSample.test_valid', 'private_module.TestSample.test_valid',
                       'test_app.PrivateClass.test_valid', 'test_app.TestSample.private_method',
                       'test_app.TestSample.test_valid.extra', 'private_module.py'):
            with self.subTest(target=target), self.assertRaisesRegex(
                gate.ProjectValidationError, 'project_test_command'
            ) as failure:
                self.parse(self.unittest_guide('python -m unittest ' + target))
            self.assertNotIn('private', str(failure.exception).lower())

    def test_unittest_discovery_requires_a_supplied_test_module(self):
        for command in ('python -m unittest', 'python -m unittest discover'):
            data = fixture(); data['testing_steps'][0] = command
            with self.subTest(command=command), self.assertRaisesRegex(
                gate.ProjectValidationError, 'project_test_command'
            ):
                self.parse(data)
        for command in ('python -m unittest discover -s missing_directory',
                        'python -m unittest discover -p missing_pattern.py',
                        'python -m unittest -k'):
            with self.subTest(command=command), self.assertRaisesRegex(
                gate.ProjectValidationError, 'project_test_command'
            ):
                self.parse(self.unittest_guide(command))

    def test_unittest_commands_in_readme_and_other_guide_fields_are_checked(self):
        for field in gate.TEXT_FIELDS:
            if field == 'dataset_url':
                continue
            data = self.unittest_guide('python -m unittest test_app.py')
            data[field] += '\nRun `python -m unittest MissingClass.test_valid`.'
            with self.subTest(field=field), self.assertRaisesRegex(
                gate.ProjectValidationError, 'project_test_command'
            ):
                self.parse(data)

    def test_unittest_shell_quotes_comments_and_plain_prose_are_handled(self):
        for command in ('python -m unittest "test_app.py" # full suite',
                        "python -m unittest 'test_app.TestSample.test_valid'",
                        'python -m unittest test_app.py to verify behavior'):
            with self.subTest(command=command):
                self.parse(self.unittest_guide(command))
        with self.assertRaisesRegex(gate.ProjectValidationError, 'project_test_command'):
            self.parse(self.unittest_guide("python -m unittest 'test_app"))

    def test_ambiguous_test_owner_cannot_be_guessed(self):
        data = self.unittest_guide('python -m unittest TestSample.test_valid')
        data['files'].append(dict(data['files'][-1], path='test_other.py'))
        with self.assertRaisesRegex(gate.ProjectValidationError, 'project_test_command'):
            gate.parse_project_brief(json.dumps(data), difficulty='Beginner',
                                     allowed_models=MODELS, qualify_tests=True)

    def test_input_contract_errors_do_not_regenerate_or_record_a_week(self):
        data = self.unittest_guide('python -m unittest TestSample.test_missing')
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'call_gemini', return_value=json.dumps(data)) as call, \
             patch.object(project, 'record_success') as history, \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(gate.ProjectValidationError, 'project_test_command'):
                project.generate_project_guide()
        call.assert_called_once()
        history.assert_not_called()

    def test_target_fallback_cannot_bypass_missing_column_validation(self):
        for condition, branch in (
            ('target_column not in df.columns', 'body'),
            ('target_column in df.columns', 'else'),
        ):
            bad = 'target_column = df.columns[-1]'
            body = bad if branch == 'body' else 'pass'
            other = bad if branch == 'else' else 'pass'
            code = f'if {condition}:\n    {body}\nelse:\n    {other}\n'
            with self.subTest(condition=condition), self.assertRaisesRegex(
                gate.ProjectValidationError, 'starter_file_target_fallback'
            ):
                self.parse(self.csv_guide(code))

    def test_conditional_expression_target_fallback_is_rejected(self):
        for expression in (
            'target if target in frame.columns else frame.columns[-1]',
            'frame.columns[0] if target not in frame.columns else target',
        ):
            with self.subTest(expression=expression), self.assertRaisesRegex(
                gate.ProjectValidationError, 'starter_file_target_fallback'
            ):
                self.parse(self.csv_guide('target = ' + expression + '\n'))

    def test_explicit_missing_target_error_and_unrelated_column_access_are_allowed(self):
        self.parse(self.csv_guide('''
def prepare_data(df, target_column):
    if target_column not in df.columns:
        raise ValueError("Required target column is missing")
    first_column = df.columns[0]
    return df.drop(columns=[target_column]), df[target_column]
'''))
        self.parse(self.csv_guide(
            'first_column = df.columns[0] if optional_column not in df.columns else optional_column\n'
        ))

    def test_dataset_and_test_guidance_are_shared_with_the_request_schema(self):
        schema = gate.build_brief_schema('Beginner')
        prompt = project.build_prompt(3, 'Finance', 'Beginner')
        for field in ('dataset_instructions', 'testing_steps'):
            with self.subTest(field=field):
                self.assertIn(schema['properties'][field]['description'], prompt)

    def test_invalid_csv_guide_is_not_regenerated_and_does_not_record_history(self):
        data = self.csv_guide('import pandas as pd\ndf = pd.read_csv("private-file.csv")\n')
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'call_gemini', return_value=json.dumps(data)) as call, \
             patch.object(project, 'record_success') as history, \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(gate.ProjectValidationError, 'starter_file_csv_missing_policy'):
                project.generate_project_guide()
        call.assert_called_once()
        history.assert_not_called()

    def test_local_modules_and_declared_import_distributions_work(self):
        self.data['files'] = [
            {'path':'app.py','content':'from helpers import total\nfrom sklearn.model_selection import train_test_split\n'},
            {'path':'helpers.py','content':'import pandas as pd\ndef total(values):\n    return sum(values)\n'}]
        self.data['requirements'] = ['pandas', 'scikit-learn']
        self.parse()

    def test_missing_and_incorrect_import_distribution_names_fail(self):
        self.data['files'][0]['content'] = 'from sklearn.model_selection import train_test_split\n'
        for requirements in ([], ['sklearn']):
            self.data['requirements'] = requirements
            with self.subTest(requirements=requirements), self.assertRaises(gate.ProjectValidationError):
                self.parse(difficulty='Intermediate')

    def test_requirements_cannot_contain_install_commands_or_unreviewed_versions(self):
        for values in ('pandas', ['pip install pandas'], ['pandas==999.0'], [1],
                       ['pandas','Pandas'], ['https://example.org/pkg.whl']):
            self.data['requirements'] = values
            with self.subTest(values=values), self.assertRaises(gate.ProjectValidationError):
                self.parse(difficulty='Intermediate')

    def test_retired_and_unconfigured_model_examples_fail(self):
        for model in ('gemini-1.5-flash', 'gemini-1.5-pro', 'llama-3.3-70b-versatile', 'gemini-9.9-unreviewed'):
            self.data['files'][0]['content'] = f'MODEL = "{model}"\n'
            with self.subTest(model=model), self.assertRaises(gate.ProjectValidationError):
                self.parse(difficulty='Advanced')
        self.data['files'][0]['content'] = f'MODEL = "{MODELS[0]}"\n'
        self.data['overview'] = f'The API example uses {MODELS[0]}.'
        self.parse(difficulty='Advanced')

    def test_retired_model_is_rejected_even_if_misconfigured_as_allowed(self):
        self.data['files'][0]['content']='MODEL = "gemini-1.5-flash"\n'
        with self.assertRaisesRegex(gate.ProjectValidationError, 'retired'):
            gate.parse_project_brief(json.dumps(self.data), difficulty='Advanced',
                                     allowed_models=('gemini-1.5-flash',))

    def test_sdk_documentation_links_are_not_mistaken_for_model_identifiers(self):
        self.data['readme']='See https://ai.google.dev/gemini-api/docs/quickstart.'
        self.parse()

    def test_legacy_sdk_code_requirements_and_readme_are_rejected(self):
        cases = [('import google.generativeai as genai\n', ['google-genai']),
                 ('from google import generativeai\n', ['google-genai']),
                 ('pass\n', ['google-generativeai'])]
        for code, requirements in cases:
            data=fixture(); data['files'][0]['content']=code; data['requirements']=requirements
            with self.subTest(code=code), self.assertRaises(gate.ProjectValidationError):
                self.parse(data, difficulty='Advanced')
        self.data['readme'] = 'Install google-generativeai.'
        with self.assertRaises(gate.ProjectValidationError):
            self.parse(difficulty='Advanced')

    def test_current_google_sdk_import_is_accepted_with_declared_requirement(self):
        self.data['files'][0]['content'] = 'from google import genai\n'
        self.data['requirements'] = ['google-genai']
        self.parse(difficulty='Advanced')
        with self.assertRaises(gate.ProjectValidationError):
            self.parse(difficulty='Beginner')

    def test_train_test_split_typo_is_detected_with_aliases(self):
        for code in ('from sklearn.model_selection import train_test_split as split\nsplit([], test_state=42)\n',
                     'from sklearn import model_selection as ms\nms.train_test_split([], test_state=42)\n',
                     'import sklearn.model_selection\nsklearn.model_selection.train_test_split([], test_state=42)\n'):
            self.data['files'][0]['content']=code
            self.data['requirements']=['scikit-learn']
            with self.subTest(code=code), self.assertRaisesRegex(gate.ProjectValidationError,'train_test_split'):
                self.parse()
        self.data['files'][0]['content']='from sklearn.model_selection import train_test_split\ntrain_test_split([], test_size=.2, random_state=42)\n'
        self.parse()  # static API/syntax check; an empty runtime dataset is not executed

    def test_generator_uses_structured_fields_without_writing_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'project_history.json'
            path.write_text('{"weeks":[]}')
            before=path.read_bytes()
            with patch.object(project,'HISTORY_FILE',str(path)), \
                 patch.object(project,'call_gemini',return_value=json.dumps(fixture())) as call, \
                 contextlib.redirect_stdout(io.StringIO()):
                message, entry = project.generate_project_brief()
            self.assertEqual((entry['week'],entry['domain'],entry['difficulty']),(1,'Sports','Beginner'))
            self.assertIn('Agriculture',message)
            self.assertIn('unverified',message)
            self.assertEqual(path.read_bytes(),before)
            prompt=call.call_args.args[0]
            self.assertNotIn('CGPA',prompt)
            self.assertIn('Do not include a next-week preview',prompt)

    def test_rotation_wraps_from_retail_to_sports_without_model_guess(self):
        with patch.object(project,'load_history',return_value=[{}]*8), \
             patch.object(project,'call_gemini',return_value=json.dumps(fixture())), \
             contextlib.redirect_stdout(io.StringIO()):
            message, entry=project.generate_project_brief()
        self.assertEqual((entry['week'],entry['domain']),(9,'Retail'))
        self.assertIn("*🔮 13. Next week's domain*\n\nSports",message)

    def test_invalid_guide_fails_before_a_report_or_success_entry_exists(self):
        with patch.object(project,'load_history',return_value=[]), \
             patch.object(project,'call_gemini',return_value='private-provider-payload'), \
             patch.object(project,'record_success') as history, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(gate.ProjectValidationError):
                project.generate_project_brief()
        history.assert_not_called()

    def test_standalone_preview_never_records_delivery(self):
        with patch.object(project,'generate_project_brief',return_value=('Offline guide',{'week':1})), \
             patch.object(project,'record_success') as history, contextlib.redirect_stdout(io.StringIO()) as output:
            project.preview_project()
        history.assert_not_called()
        self.assertIn('Preview only',output.getvalue())

    def test_validation_never_executes_generated_source(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'must-not-exist.txt'
            self.data['files'][0]['content']=f"open({str(target)!r}, 'w').write('side effect')\n"
            self.parse()
            self.assertFalse(target.exists())

    def test_invalid_output_is_not_automatically_regenerated(self):
        self.data['files'][0]['content']='MODEL = "gemini-1.5-flash"\n'
        with patch.object(project,'load_history',return_value=[{}]*6), \
             patch.object(project,'call_gemini',return_value=json.dumps(self.data)) as call, \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(gate.ProjectValidationError):
                project.generate_project_brief()
        call.assert_called_once()


if __name__ == '__main__':
    unittest.main()
