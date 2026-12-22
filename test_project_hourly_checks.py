"""Static reproduction of the duplicate-hour assertion in preview 101."""
import json
import unittest

from test_project_brief import fixture, gate
from tools.project_stages import repair_spec

APP = '''import pandas as pd
HEADER = ["date_time","traffic_volume"]
def load(path):
    df = pd.read_csv(path, dtype=str, na_values=["?"])
    grouped = df.groupby("date_time", as_index=False)["traffic_volume"].mean()
    grouped = grouped.sort_values("date_time").reset_index(drop=True)
    return grouped
'''
TEST = r'''import unittest
from app import HEADER, load
class Counts(unittest.TestCase):
    def setUp(self):
        self.path = "sample.csv"
        rows = [",".join(HEADER), "2020-01-01 10:00:00,1",
                "2020-01-01 10:00:00,3", "2020-01-01 11:00:00,4"]
        with open(self.path, "w") as f:
            f.write("\n".join(rows) + "\n")
    def test_count(self):
        result = load(self.path)
        self.assertEqual(len(result), 3)
'''


class HourlyChecks(unittest.TestCase):
    def guide(self, source=TEST, app=APP):
        return dict(fixture(), requirements=['pandas'], files=[
            dict(path='app.py', content=app), dict(path='test_app.py', content=source)])

    def parse(self, guide):
        return gate.parse_project_brief(json.dumps(guide), difficulty='Intermediate', allowed_models=())

    def test_rejects_raw_count_and_targets_only_test_module(self):
        guide = self.guide()
        with self.assertRaisesRegex(gate.StarterFileError, 'starter_file_hourly_count') as issue:
            self.parse(guide)
        path, schema, hint = repair_spec(issue.exception, guide, 'Intermediate')
        self.assertEqual(path, 'test_app.py')
        self.assertEqual(schema['required'], ['content'])
        self.assertIn('distinct timestamp', hint)
        self.assertNotIn('sample.csv', str(issue.exception))

    def test_correct_count_and_unrelated_assertions_are_untouched(self):
        self.parse(self.guide(TEST.replace('len(result), 3', 'len(result), 2')))
        self.parse(self.guide(TEST.replace('10:00:00,3', '12:00:00,3')))
        self.parse(self.guide(TEST.replace('load(self.path)', 'load(other)')))
        self.parse(self.guide(app=APP.replace('return grouped', 'return df')))
