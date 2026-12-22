"""Reviewed Week 4 guide. These source strings are instructional data only."""

HEADER_FIELDS = 'holiday,temp,rain_1h,snow_1h,clouds_all,weather_main,weather_description,date_time,traffic_volume'

APP = '''import argparse
import csv
import json
from collections import defaultdict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from statistics import mean

HEADER = "{HEADER_FIELDS}".split(",")


def read_hours(path):
    groups = defaultdict(list)
    with open(path, encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        if next(rows, None) != HEADER:
            raise ValueError("Check the nine CSV column names and their order")
        for row in rows:
            if len(row) != len(HEADER):
                raise ValueError("Wrong number of fields")
            stamp = datetime.strptime(row[7], "%Y-%m-%d %H:%M:%S")
            volume = int(row[8])
            if volume < 0:
                raise ValueError("Negative volume")
            groups[stamp].append(volume)
    if len(groups) < 2:
        raise ValueError("Need at least two distinct timestamps")
    return sorted((t, mean(values)) for t, values in groups.items())


def fit(rows):
    buckets = defaultdict(list)
    for stamp, volume in rows:
        buckets[stamp.hour].append(volume)
    return {hour: mean(values) for hour, values in buckets.items()}


def score(rows):
    split = max(1, len(rows) * 4 // 5)
    train, test = rows[:split], rows[split:]
    baseline = mean(v for _, v in train)
    hourly = fit(train)
    return {
        "train_hours": len(train),
        "test_hours": len(test),
        "hourly_mae": mean(abs(v - hourly.get(t.hour, baseline)) for t, v in test),
        "constant_mae": mean(abs(v - baseline) for _, v in test),
    }


def handler(means):
    class Traffic(BaseHTTPRequestHandler):
        def do_GET(self):
            paths = {f"/hour/{h}": h for h in means}
            if self.path not in paths:
                self.send_error(404)
                return
            h = paths[self.path]
            body = json.dumps({"hour": h, "historical_mean_vehicles": means[h]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return Traffic


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    observations = read_hours(args.data)
    print(json.dumps(score(observations), indent=2))
    if args.serve:
        with HTTPServer(("127.0.0.1", 8000), handler(fit(observations))) as server:
            print("Historical averages on http://127.0.0.1:8000/hour/9")
            server.serve_forever()
'''.replace('{HEADER_FIELDS}', HEADER_FIELDS)

TESTS = '''import tempfile
import unittest
from pathlib import Path
from app import HEADER, read_hours, fit, score


class TrafficTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "tiny.csv"

    def test_chronology_and_unseen_hour(self):
        self.path.write_text(",".join(HEADER) + "\\n" +
            "None,280,0,0,0,Clear,clear,2015-01-01 10:00:00,30\\n" +
            "None,280,0,0,0,Clear,clear,2015-01-01 09:00:00,8\\n" +
            "None,280,0,0,0,Clear,clear,2015-01-01 09:00:00,12\\n")
        rows = read_hours(self.path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(fit(rows)[9], 10)
        self.assertEqual(score(rows)["hourly_mae"], 20)

    def test_bad_schema(self):
        self.path.write_text("date_time,volume")
        with self.assertRaises(ValueError):
            read_hours(self.path)

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            read_hours(self.path)
'''

URL = 'https://archive.ics.uci.edu/dataset/492/metro+interstate+traffic+volume'
CSV = 'Metro_Interstate_Traffic_Volume.csv'
DATA = (f'Download from {URL}. Extract the ZIP, then decompress {CSV}.gz to {CSV} '
        'in the project root. Use 7-Zip on Windows or gunzip on Linux. Verify the header '
        'against HEADER in app.py. Use station-local date_time and traffic_volume only. '
        'Source: John Hogue, UCI, 2019, DOI 10.24432/C5X60B, CC BY 4.0. '
        'Historical westbound I-94 in Minnesota, 2012–2018. No live traffic claims.')
SETUP = f'''Use Python 3.10 or newer. Save app.py and test_app.py together. No pip packages are needed.
Create an environment with python -m venv .venv
PowerShell activation: .\\.venv\\Scripts\\Activate.ps1
Bash activation: source .venv/bin/activate
python -m unittest test_app.py
python app.py --data {CSV}
python app.py --data {CSV} --serve
Open http://127.0.0.1:8000/hour/9 in your browser. Stop with Ctrl+C.'''


def reviewed_transport():
    return dict(
        title='Reviewed backup | I-94 hourly traffic baseline and local API',
        overview=('This prepared alternative replaces unavailable AI output. Can hour of day beat a '
                  'single training mean on later data? Compare mean absolute error (MAE) in vehicles '
                  'per hour. Lower is better. The historical lookup service is separate from scoring.'),
        dataset_name='Metro Interstate Traffic Volume', dataset_url=URL, dataset_instructions=DATA,
        files=[dict(path='app.py', content=APP), dict(path='test_app.py', content=TESTS)],
        requirements=[],
        code_explanation=('read_hours averages duplicate timestamps before sorting so repeated weather '
                          'descriptions do not overweight those hours. Inspect conflicting counts and '
                          'daylight-saving collisions before interpreting results. fit groups by clock hour. '
                          'score reserves the last fifth by timestamp count. A new hour uses the training '
                          'mean. For actual 30 and prediction 10, absolute error is 20. The service refits '
                          'on all rows for historical lookup only. Missing hours return 404.'),
        schedule=('Mon 30 min: inspect data. Tue 45 min: implement parsing. Wed 45 min: build baselines. '
                  'Thu 45 min: test errors. Fri 30 min: compare MAE. Sat 60 min: test the API. '
                  'Sun 30 min: document limitations and results.'),
        build_steps=('In a new folder, save the two modules. Run the README commands in order. '
                     'Expect three tests, then two MAEs and row counts. Record both MAEs before starting '
                     'the service. Compare rush-hour and overnight values and explain exceptions.'),
        git_commands='''Save .gitignore with these lines in your editor:
.venv/
__pycache__/
*.csv
*.gz
*.zip
Save the README below as README.md. In the project root run:
git init
git add .gitignore app.py test_app.py README.md
git commit -m "Compare historical traffic baselines"''',
        readme='# I-94 historical traffic baseline\n\n' + DATA + '\n\n' + SETUP +
               '\nCompare hourly_mae with constant_mae. Report the observed difference, including a loss.',
        deployment='Local demonstration only. Keep the server bound to loopback. No cloud account required.',
        common_errors=['File not found: verify the extracted name and working directory.',
                       'Schema mismatch: compare every column with HEADER and check the delimiter.',
                       'Port in use: stop your previous instance before starting the next one.'],
        testing_steps=['Run python -m unittest test_app.py to check duplicate timestamps, order and unseen hours.',
                       'Run python app.py --data missing.csv with an absent path. Expect FileNotFoundError.',
                       'Start the service and open /hour/9 for JSON and /hour/24 for HTTP 404.'],
        linkedin=('After completing the project: I compared two traffic baselines on historical I-94 data. '
                  'Hourly MAE: [value]. Constant MAE: [value]. One limitation: [finding]. Repo: [link].'),
        interview_qa=['Why chronological? Later records estimate performance on a future period.',
                      'Why a constant baseline? It shows whether grouping by hour adds value.',
                      'Why limit the location? This station cannot represent other roads without validation.'])
