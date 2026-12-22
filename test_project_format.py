"""Exercise the provider formatting boundary with invented data and no execution."""
import contextlib
import io
import unittest

from test_project_brief import gate, fixture
from tools.project_format import FormatError, apply_fields, normalize
from tools.project_stages import validated


class FormatTests(unittest.TestCase):
    def test_plain_package_wrappers_are_lossless_and_idempotent(self):
        data = fixture()
        data['requirements'] = [' pandas ', 'python -m pip install scikit-learn pandas',
                                'pip install numpy', 'Scikit_Learn']
        with contextlib.redirect_stdout(io.StringIO()) as log:
            output = normalize(data)
            self.assertEqual(output['requirements'], ['pandas', 'scikit-learn', 'numpy'])
            self.assertEqual(normalize(output), output)
        self.assertNotIn('scikit-learn', log.getvalue())
        self.assertEqual(data['requirements'][0], ' pandas ')

    def test_no_guessing_or_shell_parsing(self):
        for item in ('pip install pandas && echo hi', 'pip install -r other.txt',
                     'pandas\nnumpy', 'pandas; hidden', 'https://example.org/package',
                     'pandas[extra]', 'pkg @ file:///example', '--extra-index-url',
                     'python -m pip install x --upgrade', '$(echo private)', None, {}):
            with self.subTest(item=item), self.assertRaises(gate.ProjectValidationError) as exc:
                normalize({'requirements': [item]})
            self.assertNotIsInstance(exc.exception, FormatError)
            self.assertNotIn('private', str(exc.exception))

    def test_no_silent_downgrade_or_substitution(self):
        data = {'requirements': ['pandas>=2.1', 'numpy']}
        with self.assertRaises(FormatError):
            normalize(data)
        for values in (['pandas'], ['pandas', 'unknown'], ['numpy', 'pandas==2.1']):
            with self.subTest(values=values), self.assertRaises(gate.ProjectValidationError):
                apply_fields(data, {'requirements': values}, ['requirements'])

    def test_unambiguous_structured_pairs_keep_all_text(self):
        for field, keys in [('common_errors', ('error', 'fix')), ('testing_steps', ('step', 'expected')),
                            ('interview_qa', ('question', 'answer'))]:
            data = {field: [{keys[0]: 'item '+str(i), keys[1]: 'detail '+str(i)} for i in range(3)]}
            self.assertEqual(normalize(data)[field][2], 'item 2 — detail 2')
            data[field][0]['extra'] = 'no silent loss'
            with self.assertRaises(FormatError):
                normalize(data)

    def test_only_fixed_fields_and_counts_logged(self):
        with self.assertRaises(FormatError) as error:
            normalize(dict(common_errors=['private'], testing_steps=['private'] * 4,
                           interview_qa=['private', '   ', 'value']))
        self.assertEqual(set(error.exception.fields), set(gate.TRIPLE_FIELDS))
        self.assertIn('common_errors=expected_3_got_1', str(error.exception))
        self.assertIn('testing_steps=expected_3_got_4', str(error.exception))
        self.assertIn('interview_qa=invalid_item_2', str(error.exception))
        self.assertNotIn('private', str(error.exception))

    def test_normalization_cannot_bypass_full_gate(self):
        for field, bad in [('dataset_url', 'file:///bad'), ('files', [{'path':'app.py', 'content':'def (:'}]),
                           ('files', [{'path':'app.py', 'content':'import pandas'}]),
                           ('files', [{'path':'app.py', 'content':'import numpy as np\nnp.load('}])]:
            data = fixture()
            data['requirements'] = ['pip install numpy']
            data[field] = bad
            with self.subTest(field=field), self.assertRaises(gate.ProjectValidationError):
                validated(data, dict(difficulty='Intermediate', allowed_models=()), None)
