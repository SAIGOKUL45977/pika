"""Offline profile checks; use only fictitious values and the standard library."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.profile_loader import ProfileConfigError, load_profile


SAMPLE_ENV = {
    "PIKA_PROFILE_CGPA": "8.00",
    "PIKA_PROFILE_CATEGORY": "General",
    "PIKA_PROFILE_INCOME": "500000",
    "PIKA_PROFILE_MARKS_12TH": "90.00",
    "PIKA_PROFILE_COLLEGE": "Example College",
}
SAMPLE_LOCAL = {
    "name": "Example Student", "cgpa": 8.0, "category": "General",
    "income": 500000, "marks_12th": 90.0, "college": "Example College",
    "year": 3, "certifications": ["Example certification"],
}


class ProfileLoaderTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_required_env_fields_are_typed_without_a_local_file(self):
        os.environ.update(SAMPLE_ENV)
        with patch("tools.profile_loader.import_module") as local:
            profile = load_profile()
        local.assert_not_called()
        self.assertEqual(profile["cgpa"], 8.0)
        self.assertIsInstance(profile["cgpa"], float)
        self.assertEqual(profile["income"], 500000)
        self.assertIsInstance(profile["income"], int)
        self.assertEqual(profile["certifications"], [])

    def test_optional_fields_accept_unicode_quotes_and_json(self):
        os.environ.update(SAMPLE_ENV)
        os.environ.update({
            "PIKA_PROFILE_NAME": " Example O'Name ",
            "PIKA_PROFILE_YEAR": "3",
            "PIKA_PROFILE_MARKS_10TH": "88.5",
            "PIKA_PROFILE_STATE": "Example State",
            "PIKA_PROFILE_CERTIFICATIONS": '["Cloud — fundamentals", "Example cert"]',
        })
        profile = load_profile()
        self.assertEqual(profile["name"], "Example O'Name")
        self.assertEqual(profile["year"], 3)
        self.assertEqual(profile["marks_10th"], 88.5)
        self.assertEqual(profile["certifications"], ["Cloud — fundamentals", "Example cert"])

    def test_empty_optional_secrets_are_allowed(self):
        os.environ.update(SAMPLE_ENV)
        os.environ.update({"PIKA_PROFILE_YEAR": "", "PIKA_PROFILE_CERTIFICATIONS": "  "})
        self.assertNotIn("year", load_profile())
        self.assertEqual(load_profile()["certifications"], [])

    def test_local_file_remains_compatible(self):
        with patch("tools.profile_loader.import_module", return_value=SimpleNamespace(PROFILE=SAMPLE_LOCAL)):
            profile = load_profile()
        self.assertEqual(profile, SAMPLE_LOCAL)
        self.assertEqual(SAMPLE_LOCAL["certifications"], ["Example certification"])

    def test_env_profile_takes_precedence_over_local_file(self):
        os.environ.update(SAMPLE_ENV)
        with patch("tools.profile_loader.import_module") as local:
            self.assertEqual(load_profile()["college"], "Example College")
        local.assert_not_called()

    def test_partial_env_does_not_silently_merge_local_data(self):
        os.environ["PIKA_PROFILE_CGPA"] = "8.0"
        with patch("tools.profile_loader.import_module") as local:
            with self.assertRaisesRegex(ProfileConfigError, "PIKA_PROFILE_INCOME"):
                load_profile()
        local.assert_not_called()

    def test_actions_requires_env_even_if_a_local_profile_exists(self):
        os.environ["GITHUB_ACTIONS"] = "true"
        with patch("tools.profile_loader.import_module") as local:
            with self.assertRaisesRegex(ProfileConfigError, "PIKA_PROFILE_CGPA"):
                load_profile()
        local.assert_not_called()

    def test_every_required_field_rejects_absent_and_blank_values(self):
        for name in SAMPLE_ENV:
            for blank in (None, "", "   "):
                with self.subTest(field=name, blank=blank):
                    os.environ.clear()
                    os.environ.update(SAMPLE_ENV)
                    if blank is None:
                        del os.environ[name]
                    else:
                        os.environ[name] = blank
                    with self.assertRaisesRegex(ProfileConfigError, name):
                        load_profile()

    def test_invalid_numbers_report_only_setting_names(self):
        cases = {
            "PIKA_PROFILE_CGPA": ["nan", "inf", "-1", "11", "private-invalid-value"],
            "PIKA_PROFILE_INCOME": ["-1", "1.5", "500,000", "inf", "₹500000"],
            "PIKA_PROFILE_MARKS_12TH": ["-1", "101", "90%", "nan"],
            "PIKA_PROFILE_YEAR": ["0", "9", "3.5"],
            "PIKA_PROFILE_MARKS_10TH": ["101", "inf"],
        }
        for name, values in cases.items():
            for value in values:
                with self.subTest(field=name, value=value):
                    os.environ.clear()
                    os.environ.update(SAMPLE_ENV)
                    os.environ[name] = value
                    with self.assertRaises(ProfileConfigError) as caught:
                        load_profile()
                    self.assertIn(name, str(caught.exception))
                    self.assertNotIn(value, str(caught.exception))

    def test_numeric_boundaries_are_accepted(self):
        for cgpa, marks, income in (("0", "0", "0"), ("10", "100", "1000000")):
            with self.subTest(cgpa=cgpa):
                os.environ.update(SAMPLE_ENV)
                os.environ.update({"PIKA_PROFILE_CGPA": cgpa, "PIKA_PROFILE_MARKS_12TH": marks,
                                   "PIKA_PROFILE_INCOME": income})
                self.assertEqual(load_profile()["cgpa"], float(cgpa))

    def test_invalid_certifications_are_rejected_without_echoing_content(self):
        for value in ('private-not-json', 'null', '"private-string"', '{}', '[123]', '[""]'):
            with self.subTest(value=value):
                os.environ.update(SAMPLE_ENV)
                os.environ["PIKA_PROFILE_CERTIFICATIONS"] = value
                with self.assertRaisesRegex(ProfileConfigError, "PIKA_PROFILE_CERTIFICATIONS") as caught:
                    load_profile()
                self.assertNotIn(value, str(caught.exception))

    def test_invalid_local_types_are_rejected(self):
        for field, value in (("cgpa", True), ("income", 12.5), ("income", False),
                             ("category", 123), ("certifications", None)):
            with self.subTest(field=field):
                profile = {**SAMPLE_LOCAL, field: value}
                with patch("tools.profile_loader.import_module", return_value=SimpleNamespace(PROFILE=profile)):
                    with self.assertRaises(ProfileConfigError):
                        load_profile()

    def test_missing_local_module_has_setup_instructions(self):
        error = ModuleNotFoundError("No module named tools.profile_config", name="tools.profile_config")
        with patch("tools.profile_loader.import_module", side_effect=error):
            with self.assertRaisesRegex(ProfileConfigError, "profile_config.example.py"):
                load_profile()

    def test_broken_local_dependency_is_not_mislabeled_as_missing_profile(self):
        error = ModuleNotFoundError("missing dependency", name="example_dependency")
        with patch("tools.profile_loader.import_module", side_effect=error):
            with self.assertRaises(ModuleNotFoundError) as caught:
                load_profile()
        self.assertIs(caught.exception, error)

    def test_local_module_must_define_a_profile_dictionary(self):
        for module in (SimpleNamespace(), SimpleNamespace(PROFILE=[])):
            with self.subTest(module=module):
                with patch("tools.profile_loader.import_module", return_value=module):
                    with self.assertRaises(ProfileConfigError):
                        load_profile()

    def test_actions_masks_normalized_and_formatted_values(self):
        os.environ.update(SAMPLE_ENV)
        os.environ["GITHUB_ACTIONS"] = "true"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            load_profile()
        masks = output.getvalue().splitlines()
        self.assertIn("::add-mask::8.0", masks)
        self.assertIn("::add-mask::90.0", masks)
        self.assertIn("::add-mask::500,000", masks)
        self.assertTrue(all(line.startswith("::add-mask::") for line in masks))

    def test_mask_commands_escape_newlines_and_percent_signs(self):
        os.environ.update(SAMPLE_ENV)
        os.environ.update({"GITHUB_ACTIONS": "true", "PIKA_PROFILE_NAME": "Example%\n::warning::text"})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            load_profile()
        self.assertIn("::add-mask::Example%25%0A::warning::text", output.getvalue().splitlines())
        self.assertNotIn("\n::warning::text", output.getvalue())

    def test_local_loading_emits_no_profile_values(self):
        os.environ.update(SAMPLE_ENV)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            load_profile()
        self.assertEqual(output.getvalue(), "")

    def test_cli_checks_fresh_checkout_without_a_private_file(self):
        root = Path(__file__).resolve().parent
        env = {**os.environ, **SAMPLE_ENV, "GITHUB_ACTIONS": "true"}
        with tempfile.TemporaryDirectory() as directory:
            fresh = Path(directory)
            (fresh / "tools").mkdir()
            (fresh / "tools" / "profile_loader.py").write_bytes((root / "tools" / "profile_loader.py").read_bytes())
            result = subprocess.run([sys.executable, "-m", "tools.profile_loader"], cwd=fresh,
                                    env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Profile configuration is valid.", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_cli_reads_a_real_local_profile_file(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            fresh = Path(directory)
            (fresh / "tools").mkdir()
            (fresh / "tools" / "profile_loader.py").write_bytes((root / "tools" / "profile_loader.py").read_bytes())
            (fresh / "tools" / "profile_config.py").write_text("PROFILE = " + repr(SAMPLE_LOCAL), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "tools.profile_loader"], cwd=fresh,
                                    env=dict(os.environ), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Profile configuration is valid.\n")

    def test_cli_fails_cleanly_for_missing_and_malformed_secrets(self):
        root = Path(__file__).resolve().parent
        for env in ({"GITHUB_ACTIONS": "true"},
                    {**SAMPLE_ENV, "GITHUB_ACTIONS": "true", "PIKA_PROFILE_CGPA": "private-invalid-value"}):
            with self.subTest(env=env):
                result = subprocess.run([sys.executable, "-m", "tools.profile_loader"], cwd=root,
                                        env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("PIKA_PROFILE_CGPA", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("private-invalid-value", result.stderr)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
