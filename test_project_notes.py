"""Offline notes validation with reviewed data and no model calls."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'tools'))
from project_brief import ProjectValidationError
from tools.project_stages import build_staged, CORE, NOTES
from tools.transport_backup import reviewed_transport


class ProjectNotesTests(unittest.TestCase):
    def run_stages(self, *explanations, budget=True):
        self.calls = []
        guide = reviewed_transport()
        replies = iter(explanations)

        def request(stage, model, schema, instruction):
            self.calls.append((stage, instruction))
            if stage == 'starter':
                return {key: guide[key] for key in CORE}
            self.assertEqual(stage, 'notes')
            notes = {key: guide[key] for key in NOTES}
            notes['code_explanation'] += '\n' + next(replies)
            return notes

        return build_staged(dict(week=4, domain='Transport', difficulty='Intermediate'),
                            request, ('offline',), 'offline', (ProjectValidationError,), lambda: budget)

    def test_explanation_apostrophe_is_not_a_shell_quote(self):
        self.run_stages("Run python -m unittest test_app.py to verify the model's behavior.")
        self.assertEqual(len(self.calls), 2)

    def test_bad_notes_get_specific_feedback_without_regenerating_starter(self):
        result = self.run_stages("python -m unittest 'test_app", "Run the README test command.")
        self.assertEqual([stage for stage, _ in self.calls], ['starter', 'notes', 'notes'])
        self.assertIn('previous unittest command', self.calls[-1][1])
        self.assertEqual(result['files'], reviewed_transport()['files'])

    def test_invalid_commands_still_fail(self):
        for command in ("python -m unittest 'test_app", 'python -m unittest missing.py',
                        'python -m unittest test_app.py -k',
                        "python -m unittest missing.py to check the model's behavior"):
            with self.subTest(command=command), self.assertRaisesRegex(ProjectValidationError, 'project_test_command'):
                self.run_stages(command, command)
            self.assertEqual(len(self.calls), 3)

    def test_no_notes_retry_without_budget(self):
        with self.assertRaisesRegex(ProjectValidationError, 'project_test_command'):
            self.run_stages("python -m unittest missing.py", budget=False)
        self.assertEqual(len(self.calls), 2)


class SklearnMetricTests(unittest.TestCase):
    def check(self, source):
        from tools.project_stages import check_core
        guide = reviewed_transport()
        guide['requirements'] = ['scikit-learn']
        guide['files'].append(dict(path='model.py', content=source))
        return check_core({k: guide[k] for k in CORE},
                          dict(difficulty='Intermediate', allowed_models=('offline',)), None)

    def test_removed_keyword_and_aliases(self):
        for prefix, name in [('from sklearn.metrics import mean_squared_error', 'mean_squared_error'),
                             ('from sklearn.metrics import mean_squared_error as mse', 'mse'),
                             ('import sklearn.metrics as m', 'm.mean_squared_error'),
                             ('from sklearn import metrics', 'metrics.mean_squared_log_error')]:
            for value in ('False', 'True'):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(
                        ProjectValidationError, 'starter_file_sklearn_squared'):
                    self.check(f'{prefix}\nscore = {name}(y, pred, squared={value})')

    def test_supported_metrics_and_unrelated_keywords(self):
        self.check('from sklearn.metrics import mean_squared_error as mse\n'
                   'score = mse(y, pred) ** 0.5\n'
                   'def custom(squared): return squared\ncustom(squared=False)')

    def test_only_bad_module_is_repaired_and_revalidated(self):
        guide = reviewed_transport()
        guide['requirements'] = ['scikit-learn']
        source = 'from sklearn.metrics import mean_squared_error\nscore = mean_squared_error(y, pred, squared=False)'
        guide['files'].append(dict(path='model.py', content=source))
        calls = []

        def request(stage, model, schema, instruction):
            calls.append(stage)
            if stage == 'repair':
                self.assertIn('Replace only model.py', instruction)
                self.assertIn('root_mean_squared_error', instruction)
                return {'content': source.replace(', squared=False)', ') ** 0.5')}
            return {k: guide[k] for k in (CORE if stage == 'starter' else NOTES)}

        result = build_staged(dict(week=4, domain='Transport', difficulty='Intermediate'),
                              request, ('offline',), 'offline', (ProjectValidationError,), lambda: True)
        self.assertEqual(calls, ['starter', 'repair', 'notes'])
        self.assertEqual(result['files'][:-1], guide['files'][:-1])
        self.assertNotIn('squared=', result['files'][-1]['content'])
