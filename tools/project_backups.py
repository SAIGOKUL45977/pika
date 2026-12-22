"""Local, versioned guides for intermediate weeks. Never execute model output."""
from tools.project_catalog import lookup
from tools.transport_backup import reviewed_transport


HEALTH = '''def observations(stream):
    for row in csv.reader(stream):
        if len(row) != 32 or row[1] not in {"M", "B"}:
            raise ValueError("Expected 32 fields with a valid label")
        radius = float(row[2])
        if not math.isfinite(radius) or radius <= 0:
            raise ValueError("Invalid radius")
        yield row[1], radius
'''

SCHOOL = '''def observations(stream):
    rows = csv.DictReader(stream, delimiter=";")
    header = rows.fieldnames or []
    if len(set(header)) != len(header) or not {"studytime", "G3"} <= set(header):
        raise ValueError("Check delimiter and grade columns")
    for row in rows:
        if None in row or None in row.values():
            raise ValueError("Incomplete row")
        band, grade = row["studytime"], int(row["G3"])
        if band not in {"1", "2", "3", "4"} or not 0 <= grade <= 20:
            raise ValueError("Invalid study band or grade")
        yield band, grade
'''

SERVICE = '''
def summarize(stream):
    groups = {}
    for group, value in observations(stream):
        groups.setdefault(group, []).append(value)
    if not groups:
        raise ValueError("Empty dataset")
    return {key: {"count": len(values), "median": median(values),
                  "mean": round(mean(values), 3)} for key, values in groups.items()}


class Summary(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/summary":
            self.send_error(404)
            return
        body = json.dumps(self.server.report, allow_nan=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    with open(args.data, encoding="utf-8-sig", newline="") as stream:
        report = summarize(stream)
    print(json.dumps(report, indent=2))
    if args.serve:
        with HTTPServer(("127.0.0.1", 8000), Summary) as server:
            server.report = report
            print("Open http://127.0.0.1:8000/summary")
            server.serve_forever()
'''


def reviewed_backup(entry):
    dataset = lookup(entry)
    if not dataset:
        return None
    if entry['week'] == 4:
        return reviewed_transport()
    health = entry['week'] == 5
    if health:
        title = 'Diagnostic dataset quality audit'
        aim = ('How do mean and median radius differ within each recorded label? '
               'Compare sensitivity to extreme values. This descriptive exercise cannot diagnose anyone.')
        row = lambda n: ','.join(['1', 'B', str(n)] + ['0'] * 29) + '\n'
        sample, bad, key = row(10) + row(14), row('nan'), 'B'
    else:
        title = 'Study time and math grades'
        aim = ('Compare the mean and median final grade across reported study-time bands. '
               'Discuss confounding and unequal group sizes. The data cannot establish causation.')
        sample, bad, key = 'studytime;G3\n2;10\n2;14\n', 'studytime;G3\n2;21\n', '2'
    app = ('import argparse\nimport csv\n' + ('import math\n' if health else '') +
           'import json\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n'
           'from statistics import mean, median\n\n\n' + (HEALTH if health else SCHOOL) + SERVICE)
    tests = f'''import unittest
from io import StringIO
from app import summarize


class Checks(unittest.TestCase):
    def test_summary(self):
        report = summarize(StringIO({sample!r}))
        self.assertEqual(report[{key!r}], dict(count=2, median=12, mean=12))

    def test_out_of_range(self):
        with self.assertRaises(ValueError):
            summarize(StringIO({bad!r}))

    def test_empty(self):
        with self.assertRaises(ValueError):
            summarize(StringIO(""))
'''
    command = f'python app.py --data {dataset.filename}'
    return dict(
        **dataset.fields(), title='Reviewed backup | ' + title, overview=aim,
        files=[dict(path='app.py', content=app), dict(path='test_app.py', content=tests)],
        requirements=[],
        code_explanation=(dataset.contract + ' observations validates rows and yields only the group '
                          'and measurement. summarize stores values by group for exact medians. '
                          'Summary returns only aggregate JSON. The fixture values 10 and 14 average 12.'),
        schedule=('Mon inspect data. Tue implement input checks. Wed group rows. Thu verify medians. '
                  'Fri run tests. Sat expose the summary. Sun document limitations. Allow 45 minutes daily.'),
        build_steps=('Save both modules and the extracted file together. Run the README commands there. '
                     'Check the three tests, compare counts with source rows and recompute one group '
                     'by hand. Compare the terminal JSON with the local endpoint.'),
        git_commands=('Create .gitignore with .venv/, __pycache__/, *.data, *.csv and *.zip on separate '
                      'lines. Save README.md. In the project directory run:\ngit init\n'
                      'git add app.py test_app.py README.md .gitignore\ngit commit -m "Audit grouped statistics"'),
        readme=(f'# {title}\n{aim}\n{dataset.instructions}\nPython 3.10+, standard library only.\n'
                'python -m venv .venv\nPowerShell: .\\.venv\\Scripts\\Activate.ps1\n'
                'Bash: source .venv/bin/activate\npython -m unittest test_app.py\n'
                f'{command}\n{command} --serve\nVisit http://127.0.0.1:8000/summary then stop with Ctrl+C.'),
        deployment='Keep the demo on loopback. Publish only the code and attribution. Use the public dataset only.',
        common_errors=['File missing: extract to the working directory.', 'ValueError: inspect delimiter and ranges.',
                       'Port busy: close the other local demo and retry.'],
        testing_steps=['Run python -m unittest test_app.py to check all three cases.',
                       'Check that the group counts sum to the input record count.',
                       'With the server running compare /summary with terminal output. Expect 404 for /unknown.'],
        linkedin=('After completion: I built a local aggregate API for ' + dataset.name +
                  '. The largest mean vs median gap was [value]. Limitation: [finding]. Code: [link].'),
        interview_qa=['Why median? Extreme values tend to affect it less than the mean.',
                      'What scales poorly? Exact medians here retain all values in memory.',
                      'Why group counts? An average from very few records can be unstable.'])
