"""Regression cases based on run 95, using fictitious inputs only."""
import json
import unittest
from test_project_brief import fixture, gate, MODELS
from tools.project_quality import METRO_CSV


LIVE = """
def fetch_weather():
    raise RuntimeError("offline fixture")

def predict(**features):
    return features

def live_predict():
    weather = fetch_weather()
    return predict(rain_1h=weather["rain"], weather_main=weather["condition"])
"""
TESTS = """
import unittest
from unittest.mock import patch
from app import live_predict

class TestLive(unittest.TestCase):
    @patch('app.fetch_weather', side_effect=[{'rain': 0, 'condition': 'Clear'},
                                            {'rain': 3, 'condition': 'Rain'}])
    @patch('app.predict')
    def test_changes(self, predict, fetch):
        live_predict()
        live_predict()
        self.assertNotEqual(predict.call_args_list[0], predict.call_args_list[1])

    @patch('app.fetch_weather', return_value={})
    def test_bad(self, fetch):
        with self.assertRaises(KeyError):
            live_predict()
"""


def transport():
    data = fixture()
    data.update(dataset_url='https://archive.ics.uci.edu/dataset/492/metro+interstate+traffic+volume',
                dataset_instructions=f'Decompress {METRO_CSV}.gz to {METRO_CSV}. Historical I-94 data.',
                readme=f'python app.py --data "{METRO_CSV}"',
                requirements=['scikit-learn'])
    data['files'][0]['content'] = LIVE + '''
from sklearn.model_selection import train_test_split as split
def partition(df):
    return split(df.sort_values("timestamp"), shuffle=False)
'''
    data['files'].append(dict(path='test_app.py', content=TESTS))
    return data


def validate(data):
    return gate.parse_project_brief(json.dumps(data), difficulty='Intermediate', allowed_models=MODELS)


class GuideChecks(unittest.TestCase):
    def test_run_95_reports_all_issues_in_one_pass(self):
        data = transport()
        data['dataset_instructions'] = 'Download Metro_Traffic_Volume.csv'
        data['readme'] = 'python app.py --data Metro_Traffic_Volume.csv'
        data['files'][0]['content'] = LIVE.replace('weather["rain"]', '0.0') + '''
from sklearn.model_selection import train_test_split
def train(X, y):
    return train_test_split(X, y, random_state=42)
'''
        data['files'][1]['content'] = TESTS.replace('live_predict()', 'fetch_weather()')
        with self.assertRaises(gate.GuideQualityError) as error:
            validate(data)
        self.assertEqual(set(error.exception.diagnostics['checks']),
                         {'metro_source', 'time_split', 'live_constant', 'live_tests'})

    def test_valid_guide_and_mocked_zero_are_accepted(self):
        validate(transport())

    def test_invented_weather_across_payload_styles(self):
        for code in ('predict(snow_1h=0)', 'predict({"weather_main":"Clear"})',
                     'predict(clouds_all=50.0)', 'payload["rain_1h"] = 0',
                     'cloud_cover = 10', 'predict(weather.get("snow", 0))'):
            data = transport()
            data['files'][0]['content'] = 'def live_predict():\n    weather = fetch_weather()\n    ' + code
            with self.subTest(code=code), self.assertRaisesRegex(gate.GuideQualityError, 'live_constant'):
                validate(data)

    def test_incomplete_entry_tests_rejected(self):
        for tests in (TESTS.replace('live_predict()', 'fetch_weather()'),
                      TESTS.replace('self.assertNotEqual(predict.call_args_list[0], predict.call_args_list[1])',
                                    'self.assertTrue(True)'),
                      TESTS.split("    @patch('app.fetch_weather', return_value={})")[0],
                      TESTS.replace('        live_predict()\n        live_predict()', '        live_predict()')):
            data = transport()
            data['files'][1]['content'] = tests
            with self.assertRaisesRegex(gate.GuideQualityError, 'live_tests'):
                validate(data)

    def test_wrong_filename_or_no_extraction_rejected(self):
        data = transport()
        data['dataset_instructions'] = f'I-94 {METRO_CSV}.gz'
        with self.assertRaisesRegex(gate.GuideQualityError, 'metro_source'):
            validate(data)
        data = fixture()
        data['dataset_instructions'] = 'Extract fare.csv.'
        data['readme'] = 'python app.py --data wrong.csv'
        with self.assertRaisesRegex(gate.GuideQualityError, 'dataset_file'):
            validate(data)
        data['readme'] = 'python app.py --data ./data/fare.csv'
        validate(data)

    def test_random_split_for_forecast_only(self):
        data = fixture()
        data['requirements'] = ['scikit-learn']
        data['files'][0]['content'] = ('from sklearn.model_selection import train_test_split as split\n'
                                      'def partition(df): return split(df, test_size=0.2)')
        validate(data)
        data['title'] = 'Traffic forecasting'
        with self.assertRaisesRegex(gate.GuideQualityError, 'time_split'):
            validate(data)

    def test_unrelated_prediction_not_treated_as_live_weather(self):
        data = fixture()
        data['files'][0]['content'] = 'def live_predict(): return predict(temp=10)'
        validate(data)


class ReviewedDatasetTests(unittest.TestCase):
    def test_detailed_flags_for_legacy_guide(self):
        data = transport()
        data['dataset_instructions'] = 'Download the dataset'
        with self.assertRaises(gate.GuideQualityError) as error:
            validate(data)
        self.assertEqual(set(error.exception.diagnostics['details']),
                         {'missing_archive', 'missing_extraction', 'missing_location'})

    def test_command_formats_and_conflicts(self):
        from tools.project_catalog import command_issues, CATALOG
        record = CATALOG[4, 'Transport', 'Intermediate']
        for command in (f'--data={METRO_CSV}', f'--data "./{METRO_CSV}"',
                        f'--data .\\{METRO_CSV}'):
            data = dict(readme='python app.py ' + command, build_steps='Inspect the file')
            self.assertEqual(command_issues(data, record), [])
            data['build_steps'] = 'python app.py --data other.csv'
            self.assertIn('conflicting_data_path', command_issues(data, record))

    def test_catalog_and_backup_follow_exact_rotation(self):
        from tools.project_backups import reviewed_backup
        from tools.project_catalog import CATALOG
        from tools.project_stages import validated
        from project_generator import get_domain, get_difficulty
        from project_document import write_project_document
        from docx import Document
        from tempfile import TemporaryDirectory
        from pathlib import Path
        self.assertEqual({slot[0] for slot in CATALOG}, {4, 5, 6})
        for (week, domain, difficulty), dataset in CATALOG.items():
            self.assertEqual((domain, difficulty), (get_domain(week), get_difficulty(week)))
            entry = dict(week=week, domain=domain, difficulty=difficulty, date='Example')
            with self.subTest(week=week), TemporaryDirectory() as folder:
                brief = validated(reviewed_backup(entry), dict(difficulty=difficulty,
                                                               allowed_models=()), dataset)
                self.assertEqual({k: brief[k] for k in dataset.fields()}, dataset.fields())
                path = write_project_document(brief, entry, Path(folder) / 'guide.docx',
                                              next_domain=get_domain(week + 1))
                paragraphs = Document(path).paragraphs
                self.assertIn('Reviewed backup', paragraphs[0].text)
                self.assertEqual(sum(p.style.name.startswith('Heading') for p in paragraphs), 13)
                self.assertIsNone(reviewed_backup(dict(entry, week=week + 9)))
