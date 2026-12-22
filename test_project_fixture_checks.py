"""Offline regression for the literal CSV fixture rejected in an earlier run.

The CSV rows below are synthetic shape fixtures, not a bundled UCI dataset.
The gate never imports or executes their generated source.
"""

import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'tools'))
import project_brief as gate
import project_generator as project
from test_project_brief import fixture


def csv_guide(labels=('+', '-', '+', '+', '-'), *, test_size='0.2', train_size=None):
    data = fixture()
    rows = 'age,value,target\n' + ''.join(f'{20 + i},?,{label}\n' for i, label in enumerate(labels))
    size = f'test_size={test_size}'
    if train_size is not None:
        size += f', train_size={train_size}'
    data['requirements'] = ['pandas', 'scikit-learn']
    data['files'] = [
        {'path': 'config.py', 'content': 'COLUMNS = ["age", "value", "target"]\nTARGET = "target"\n'},
        {'path': 'data.py', 'content': (
            'import pandas as pd\nfrom config import COLUMNS\n'
            'def load_dataset(source):\n'
            '    df = pd.read_csv(source, header=0, na_values=["?"], dtype=str)\n'
            '    return df\n'
            'def create_sample_fixture_csv():\n'
            f'    fixture_data = {rows!r}\n'
            '    return fixture_data\n')},
        {'path': 'main.py', 'content': (
            'import io\nfrom data import load_dataset, create_sample_fixture_csv\n'
            'from config import TARGET\nfrom sklearn.model_selection import train_test_split\n'
            'def run_pipeline(data_source=None):\n'
            '    if data_source is None:\n'
            '        fixture_str = create_sample_fixture_csv()\n'
            '        data_source = io.StringIO(fixture_str)\n'
            '    df = load_dataset(data_source)\n'
            '    df_clean = df.dropna(subset=[TARGET]).copy()\n'
            '    if df_clean.empty:\n'
            '        raise ValueError("No rows")\n'
            '    X = df_clean.drop(columns=[TARGET])\n'
            '    y = df_clean[TARGET]\n'
            f'    return train_test_split(X, y, {size}, random_state=42,\n'
            '                            stratify=y if len(y.unique()) > 1 else None)\n')},
    ]
    return data


class ProjectFixtureTests(unittest.TestCase):
    def setUp(self):
        for name in ('connect', 'connect_ex'):
            blocked = patch.object(socket.socket, name, side_effect=AssertionError('No network'))
            blocked.start()
            self.addCleanup(blocked.stop)

    def parse(self, data):
        return gate.parse_project_brief(json.dumps(data), difficulty='Beginner',
                                        allowed_models=('gemini-3.6-flash', 'openai/gpt-oss-20b'))

    def reject(self, data):
        with self.assertRaisesRegex(gate.ProjectValidationError, 'starter_file_fixture_split') as failure:
            self.parse(data)
        self.assertIn('file=3', str(failure.exception))
        return str(failure.exception)

    def test_observed_five_row_two_class_split_is_rejected(self):
        self.reject(csv_guide())

    def test_balanced_twenty_row_fixture_is_allowed(self):
        self.parse(csv_guide(('+', '-') * 10))

    def test_five_rows_are_allowed_when_both_partitions_fit_two_classes(self):
        self.parse(csv_guide(test_size='0.4'))

    def test_fractional_test_size_rounds_up(self):
        self.parse(csv_guide(('a', 'b', 'c') * 3, test_size='0.25'))
        self.reject(csv_guide(('a', 'b', 'c') * 2 + ('a', 'b'), test_size='0.25'))

    def test_fractional_training_size_rounds_down(self):
        self.reject(csv_guide(('a', 'b', 'c') * 3, test_size='None', train_size='0.3'))
        self.parse(csv_guide(('a', 'b', 'c') * 3, test_size='None', train_size='0.4'))

    def test_integer_split_sizes_and_oversubscribed_partitions(self):
        self.reject(csv_guide(test_size='1'))
        self.parse(csv_guide(test_size='2'))
        self.reject(csv_guide(test_size='4', train_size='4'))

    def test_each_class_needs_two_rows(self):
        self.reject(csv_guide(('+',) * 19 + ('-',)))

    def test_missing_sizes_use_the_documented_quarter_default(self):
        data = csv_guide(test_size='None')
        self.parse(data)  # ceil(5 * .25) = 2

    def test_import_aliases_and_direct_stratification_are_followed(self):
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            'import train_test_split', 'import train_test_split as split').replace(
            'return train_test_split(', 'return split(').replace(
            'stratify=y if len(y.unique()) > 1 else None', 'stratify=y')
        self.reject(data)

    def test_header_row_and_inline_csv_are_followed(self):
        data = csv_guide()
        data['files'][1]['content'] = data['files'][1]['content'].replace(
            'fixture_data = ', 'fixture_data = "" + ')
        self.reject(data)

    def test_unrelated_small_fixture_does_not_reject_real_data_path(self):
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            'df = load_dataset(data_source)', 'df = load_dataset("real-data.csv")')
        self.parse(data)

    def test_computed_fixture_and_unknown_overrides_are_not_certified(self):
        data = csv_guide()
        data['files'][1]['content'] = data['files'][1]['content'].replace(
            'return fixture_data', 'return "".join([fixture_data])')
        self.parse(data)  # unsupported computation requires separate runtime review
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            '    df = load_dataset(data_source)',
            '    if unknown_flag:\n        data_source = "real-data.csv"\n    df = load_dataset(data_source)')
        self.parse(data)

    def test_unknown_keyword_expansion_is_not_assumed_to_be_the_default(self):
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            'test_size=0.2, random_state=42,', '**options,')
        self.parse(data)

    def test_labels_retain_the_dataframe_at_the_time_they_were_assigned(self):
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            '    y = df_clean[TARGET]',
            '    y = df_clean[TARGET]\n    df_clean = load_dataset("other.csv")')
        self.reject(data)
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            '    y = df_clean[TARGET]',
            '    original = load_dataset("other.csv")\n    y = original[TARGET]\n    original = df_clean')
        self.parse(data)

    def test_shadowed_split_function_is_not_treated_as_sklearn(self):
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            '    return train_test_split(',
            '    train_test_split = lambda *args, **kwargs: None\n    return train_test_split(')
        self.parse(data)

    def test_other_row_filters_and_numeric_target_coercion_are_not_assumed(self):
        data = csv_guide()
        data['files'][2]['content'] = data['files'][2]['content'].replace(
            'dropna(subset=[TARGET])', 'dropna(subset=["value"])')
        self.parse(data)
        data = csv_guide()
        data['files'][1]['content'] = data['files'][1]['content'].replace('dtype=str', 'dtype=float')
        self.parse(data)

    def test_no_generated_import_function_or_side_effect_is_executed(self):
        data = csv_guide()
        data['files'][1]['content'] = data['files'][1]['content'].replace(
            '    return fixture_data', '    open("private-secret", "w").write("do not execute")\n    return fixture_data')
        with patch('builtins.open', side_effect=AssertionError('No generated file access')):
            message = self.reject(data)
        self.assertNotIn('private-secret', message)
        self.assertNotIn('do not execute', message)

    def test_rejection_neither_regenerates_nor_records_a_week(self):
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'call_gemini', return_value=json.dumps(csv_guide())) as call, \
             patch.object(project, 'record_success') as record, \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(gate.ProjectValidationError, 'starter_file_fixture_split'):
                project.generate_project_guide()
        call.assert_called_once()
        record.assert_not_called()

    def test_recursive_fixture_is_left_unknown_without_running_or_recursing_forever(self):
        data = csv_guide()
        data['files'][1]['content'] = data['files'][1]['content'].replace(
            'return fixture_data', 'return create_sample_fixture_csv()')
        self.parse(data)

    def test_shared_guidance_requires_real_data_commands_and_sufficient_fixtures(self):
        prompt = project.build_prompt(3, 'Finance', 'Beginner')
        schema = gate.build_brief_schema('Beginner')
        for field in ('dataset_instructions', 'testing_steps'):
            self.assertIn(schema['properties'][field]['description'], prompt)
        self.assertIn('20 balanced rows', prompt)
        self.assertIn('validate allowed target labels', prompt)
        self.assertIn('actually passes the downloaded file', prompt)
        self.assertIn('calls that prediction', prompt)


if __name__ == '__main__':
    unittest.main()
