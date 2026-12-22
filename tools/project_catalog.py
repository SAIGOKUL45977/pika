"""Reviewed UCI records. Bind by exact rotation slot, never by model text."""
from dataclasses import dataclass
import re

from tools.transport_backup import DATA, URL, CSV, HEADER_FIELDS


@dataclass(frozen=True)
class Dataset:
    name: str
    url: str
    instructions: str
    filename: str
    contract: str

    def fields(self):
        return dict(dataset_name=self.name, dataset_url=self.url,
                    dataset_instructions=self.instructions)

    def prompt(self):
        return (f'Pika supplies the dataset fields. Use only {self.name}. {self.instructions} '
                f'{self.contract} Implement app.py with --data. Include this exact command '
                f'in README: python app.py --data {self.filename} . No other data paths. ')


CATALOG = {
    (4, 'Transport', 'Intermediate'): Dataset(
        'Metro Interstate Traffic Volume', URL, DATA, CSV,
        'CSV header: ' + HEADER_FIELDS + '. Estimate traffic_volume by hour. '
        'Average duplicate date_time observations before a chronological split. '
        'Test distinct timestamp counts and averaged values, never the raw row count. '
        'Time gaps exist. Do not use positional shift for traffic_volume. For a one-hour lag '
        'join on the exact timestamp minus one hour and discard unmatched rows. '
        'Test a missing hour. Otherwise omit lag features.'),
    (5, 'Healthcare', 'Intermediate'): Dataset(
        'Breast Cancer Wisconsin (Diagnostic)',
        'https://archive.ics.uci.edu/dataset/17/breast+cancer+wisconsin+diagnostic',
        'Extract wdbc.data from the UCI ZIP into the project root. Comma-separated, no header. '
        'Wolberg et al. (1993), UCI, DOI 10.24432/C5DW2B, CC BY 4.0.',
        'wdbc.data', '32 columns. Ignore ID, group by label M or B and summarize the third '
        'column (mean radius). Aggregate data quality demo only. No individual records or diagnoses.'),
    (6, 'Education', 'Intermediate'): Dataset(
        'Student Performance', 'https://archive.ics.uci.edu/dataset/320/student+performance',
        'Extract the UCI download and student.zip if nested. Put student-mat.csv in the project '
        'root. Semicolon-separated with a header. Paulo Cortez (2008), UCI, DOI 10.24432/C5TG7T, CC BY 4.0.',
        'student-mat.csv', 'Summarize math G3 grades (0 to 20) by studytime (1 to 4). '
        'Report associations only. No individual student predictions.'),
}


def lookup(entry):
    return CATALOG.get((entry['week'], entry['domain'], entry['difficulty']))


def bind(dataset, response):
    return {**response, **dataset.fields()} if dataset else response


def command_issues(brief, dataset):
    """Only fixed flags go to diagnostics. Reject mixed paths even if one is right."""
    if not dataset:
        return []
    pattern = r"""--data(?:=|[ \t]+)["']?([^\s"'`]+)"""
    def paths(text):
        return [p.rstrip('.,;)').removeprefix('./').removeprefix('.\\')
                for p in re.findall(pattern, text)]
    problems = []
    if dataset.filename not in paths(brief['readme']):
        problems.append('missing_readme_data_command')
    if any(p != dataset.filename for p in paths(brief['readme'] + '\n' + brief['build_steps'])):
        problems.append('conflicting_data_path')
    return problems
