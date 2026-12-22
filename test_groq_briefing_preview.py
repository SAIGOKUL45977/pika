import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools.groq_briefing_preview import preview, topics


class BriefingPreviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        reports = self.root / "reports"
        reports.mkdir()
        for name in ("news", "internships", "github", "hackathons", "scholarships"):
            (reports / f"pika-{name}.txt").write_text(
                "1. *Public title* — private employer\nprivate profile\n2/5 live scholarship checks succeeded")
        guides = self.root / "project-guides"
        guides.mkdir()
        (guides / "pika-week-04-transport.docx").write_text("private source")
        self.output = reports / "groq-comparison.txt"
        self.env = dict(GITHUB_EVENT_NAME="workflow_dispatch", PIKA_EXPORT_PREVIEWS="true",
                        PIKA_TASK="All", GITHUB_REF_NAME="codex/test", GROQ_API_KEY="dummy")
        self.sdk = MagicMock()
        self.call = self.sdk.Groq.return_value.__enter__.return_value.chat.completions.create
        modules = patch.dict("sys.modules", groq=self.sdk)
        modules.start()
        self.addCleanup(modules.stop)

    def test_six_sections_one_call(self):
        data = topics(self.root)
        self.assertEqual(len(data), 6)
        self.assertEqual(data["scholarships"], {"coverage": ("2", "5")})
        self.call.return_value.choices[0].message.content = json.dumps(dict.fromkeys(data, "Review this."))
        preview(self.root, self.env)
        self.call.assert_called_once()
        self.assertNotIn("private", str(self.call.call_args))
        self.assertEqual(self.output.read_text().count("Review this."), 6)

    def test_schedule_main_single_task_and_missing_key_skip(self):
        for change in [dict(GITHUB_EVENT_NAME="schedule"), dict(GITHUB_REF_NAME="main"),
                       dict(PIKA_TASK="AI News"), dict(GROQ_API_KEY="")]:
            preview(self.root, {**self.env, **change})
        self.sdk.Groq.assert_not_called()

    def test_failures_leave_original_intact(self):
        original = self.root / "reports" / "pika-news.txt"
        before = original.read_bytes()
        self.call.return_value.choices[0].message.content = "{}"
        preview(self.root, self.env)
        self.call.side_effect = TimeoutError()
        preview(self.root, self.env)
        self.assertFalse(self.output.exists())
        self.assertEqual(before, original.read_bytes())
