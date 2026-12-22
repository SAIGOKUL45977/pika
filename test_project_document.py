"""Offline Word-content and file-integrity checks; generated code is never run."""

import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from test_project_brief import fixture, MODELS
import project_brief
import project_document as word


ENTRY = {'week': 1, 'domain': 'Sports', 'difficulty': 'Beginner', 'date': '25 Oct 2026'}


class ProjectDocumentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'guide.docx'
        self.brief = project_brief.parse_project_brief(
            json.dumps(fixture()), difficulty='Beginner', allowed_models=MODELS,
        )
        for target in ('connect', 'connect_ex'):
            block = patch.object(socket.socket, target, side_effect=AssertionError('No network'))
            block.start(); self.addCleanup(block.stop)

    def write(self):
        word.write_project_document(self.brief, ENTRY, self.path, next_domain='Agriculture')
        return Document(self.path)

    def test_run_101_breaks_preserve_code_paths_and_quoted_literals(self):
        self.brief.update(schedule=r'Day 1: prep\nDay 2: tests',
                          build_steps=r'Step 1: C:\new\notes\r\nStep 2: run',
                          git_commands=r'git init\necho "keep\nthis" > file\ngit add file',
                          linkedin=r'Overview\n\nDetails:\n- Result\n\n#Python')
        self.brief['files'][0]['content'] = r'print("a\nDay 2: literal")'
        rows = [p.text for p in self.write().paragraphs]
        for line in ('Day 1: prep', 'Day 2: tests', r'Step 1: C:\new\notes', 'Step 2: run',
                     'git init', r'echo "keep\nthis" > file', 'git add file',
                     'Overview', 'Details:', '- Result', '#Python', r'print("a\nDay 2: literal")'):
            self.assertIn(line, rows)

    def test_complete_guide_contains_all_sections_and_source_content(self):
        self.brief['requirements'] = ['pandas', 'scikit-learn']
        document = self.write()
        text = '\n'.join(p.text for p in document.paragraphs)
        headings = [p.text for p in document.paragraphs if p.style.name == 'Heading 1']
        self.assertEqual([h.split()[0] for h in headings], [str(i) for i in range(1, 14)])
        for key in project_brief.TEXT_FIELDS:
            if key == 'title':
                self.assertIn('Offline sports example', text)
            else:
                self.assertIn(self.brief[key], text)
        for key in project_brief.TRIPLE_FIELDS:
            for value in self.brief[key]:self.assertIn(value, text)
        self.assertIn(self.brief['files'][0]['content'], text)
        self.assertIn('requirements.txt\npandas\nscikit-learn', text)
        self.assertTrue(text.endswith('Agriculture'))

    def test_code_preserves_indentation_blank_lines_unicode_and_long_lines(self):
        source = 'def example():\n    title = "వ్యవసాయం"\n\n    return "' + 'longword' * 30 + '"\n'
        self.brief['files'][0]['content'] = source
        document = self.write()
        text = '\n'.join(p.text for p in document.paragraphs)
        self.assertIn(source, text)
        code = [p for p in document.paragraphs if p.style.name == 'Pika Code']
        self.assertTrue(all(p.style.font.name == 'Courier New' for p in code))

    def test_generated_source_is_only_text_and_has_no_external_relationships(self):
        sentinel = Path(self.temporary.name) / 'must-not-exist'
        self.brief['files'][0]['content'] = f'from pathlib import Path\nPath({str(sentinel)!r}).write_text("executed")\n'
        self.write()
        self.assertFalse(sentinel.exists())
        with ZipFile(self.path) as archive:
            for name in archive.namelist():
                if name.endswith('.rels'):
                    self.assertNotIn(b'TargetMode="External"', archive.read(name))

    def test_metadata_uses_project_identity_and_letter_layout(self):
        document = self.write()
        self.assertEqual(document.core_properties.author, 'Pika')
        self.assertEqual(document.core_properties.last_modified_by, 'Pika')
        self.assertEqual(document.core_properties.comments, '')
        self.assertEqual(document.sections[0].page_width.inches, 8.5)
        self.assertEqual(document.sections[0].page_height.inches, 11)
        self.assertFalse(document.styles.element.xpath('.//w:pBdr'))
        self.assertFalse(document.element.xpath('.//w:pBdr'))
        code_runs = [run for p in document.paragraphs if p.style.name == 'Pika Code' for run in p.runs]
        self.assertTrue(all(run.font.name == 'Courier New' for run in code_runs))

    def test_silent_truncation_never_replaces_existing_guide(self):
        self.path.write_bytes(b'previous complete file')
        with patch('docx.document.Document.save', return_value=None):
            with self.assertRaises(word.ProjectDocumentError):
                self.write()
        self.assertEqual(self.path.read_bytes(), b'previous complete file')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_render_keeps_previous_complete_file_and_hides_payload(self):
        self.path.write_bytes(b'previous complete file')
        with patch('docx.document.Document.save', side_effect=RuntimeError('private-generated-payload')):
            with self.assertRaises(word.ProjectDocumentError) as failure:self.write()
        self.assertNotIn('private-generated-payload', str(failure.exception))
        self.assertEqual(self.path.read_bytes(), b'previous complete file')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_inline_code_and_fenced_commands_are_preserved_in_prose(self):
        self.brief['build_steps'] = '# Preparation\nKeep `app.py` in the root.\n```bash\npython app.py\n```\nInspect the output.'
        document = self.write()
        text = '\n'.join(p.text for p in document.paragraphs)
        for value in ('Preparation', 'Keep `app.py` in the root.', 'python app.py', 'Inspect the output.'):
            self.assertIn(value, text)

    def test_filename_cannot_include_domain_path_components(self):
        entry = {**ENTRY, 'domain': '../../Sports/extra'}
        filename = word.project_document_filename(entry)
        self.assertEqual(Path(filename).name, filename)
        self.assertNotIn('..', filename)
        self.assertTrue(filename.endswith('.docx'))

    def test_introduction_is_short_enough_for_telegram_even_with_unicode_title(self):
        self.brief['title'] = '🎓' * 400
        intro = word.project_introduction(self.brief, ENTRY)
        self.assertLessEqual(len(intro.encode('utf-16-le')) // 2, 1024)
        self.assertIn('Week 1', intro)
        self.assertNotIn(self.brief['files'][0]['content'], intro)


if __name__ == '__main__':
    unittest.main()
