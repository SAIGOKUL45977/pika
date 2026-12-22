"""Create a Word guide from checked project fields without running its code."""

from datetime import datetime, timezone
from pathlib import Path
import os
import re
import tempfile

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


class ProjectDocumentError(RuntimeError):
    """Fixed diagnostic text only; never include generated content in errors."""


def project_document_filename(entry):
    domain = re.sub(r'[^A-Za-z0-9]+', '-', entry['domain']).strip('-') or 'project'
    return f"pika-week-{entry['week']:02d}-{domain.lower()}.docx"


def project_introduction(brief, entry):
    title = ' '.join(brief['title'].split())[:160]
    return (
        f"Pika Weekly Project | Week {entry['week']} | {entry['domain']} | {entry['difficulty']}\n"
        f"{title}\n\n"
        "Your complete Word guide is attached, including starter code, dataset references, "
        "a weekly plan and testing steps.\n"
        "Static checks passed; code execution, dataset contents and deployment still need verification.\n"
        "Start with the project overview and dataset instructions."
    )


def _heading_text(text):
    return re.sub(r'[_\W]+', ' ', text, flags=re.UNICODE).strip()


# Interpret escaped breaks only at recognizable section boundaries. Never
# unescape a whole JSON string (paths, regexes and Python literals may contain \n).
_BREAK = re.compile(r'(?<!\\)(?:\\r)?\\n')
_START = {
    'schedule': r'(?:Day|Week|Session)\s+\d+|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\b',
    'build_steps': r'Step\s+\d+|\d+[.)]\s',
    'git_commands': r'(?:git|echo|mkdir|cd|touch|printf|python|pip)\s|#',
    'linkedin': r'[-*•]\s|#\w',
}


def _guide_lines(field, text):
    def split(match):
        before = text[:match.start()].rsplit('\n', 1)[-1]
        if before.count('\x60') % 2 or before.count('"') % 2:
            return match[0]
        if field == 'git_commands' and before.count("'") % 2:
            return match[0]
        if field == 'linkedin' and match[0].count(r'\n') > 1:
            return '\n\n'
        if re.match(_START[field], text[match.end():].lstrip(' \t'), re.I):
            return '\n'
        return match[0]

    pattern = re.compile(r'(?<!\\)(?:(?:\\r)?\\n){2}|(?<!\\)(?:\\r)?\\n') if field == 'linkedin' else _BREAK
    return pattern.sub(split, text)


def _code(document, text):
    # One paragraph per source line preserves indentation, blank lines and copyable text.
    for line in text.split('\n'):
        paragraph = document.add_paragraph(style='Pika Code')
        run = paragraph.add_run(line)
        run.font.name, run.font.size = 'Courier New', Pt(10)
        fonts = run._element.get_or_add_rPr().rFonts
        for script in ('ascii', 'hAnsi', 'eastAsia', 'cs'):
            fonts.set(qn('w:' + script), 'Courier New')


def _prose(document, text):
    """Handle common provider Markdown while keeping every line of its content."""
    in_code = False
    fence = None
    for line in text.split('\n'):
        marker = re.match(r'^\s*(`{3,}|~{3,})(.*)$', line)
        if marker and not in_code:
            in_code = True
            fence = marker.group(1)
            continue
        if in_code:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) and not marker.group(2).strip():
                in_code = False
            else:
                _code(document, line)
            continue
        if not line.strip():
            continue
        if re.match(r'^#{1,6}\s+', line):
            document.add_heading(_heading_text(re.sub(r'^#+\s+', '', line)), level=2)
        else:
            # Preserve inline Markdown verbatim rather than losing or misreading code/links.
            document.add_paragraph(line)


def write_project_document(brief, entry, path, *, next_domain):
    """Write atomically after validation; never execute files or fetch dataset URLs."""
    temp_path = None
    try:
        path = Path(path)
        if path.suffix.lower() != '.docx':
            raise ValueError('Word extension required')
        document = Document()
        section = document.sections[0]
        section.page_width, section.page_height = Inches(8.5), Inches(11)
        section.top_margin = section.bottom_margin = Inches(0.75)
        section.left_margin = section.right_margin = Inches(0.8)
        for name in ('Normal', 'Title', 'Subtitle', 'Heading 1', 'Heading 2'):
            style = document.styles[name]
            style.font.name = 'Calibri'
            style.font.color.rgb = RGBColor(0, 0, 0)
        normal = document.styles['Normal']
        normal.font.size = Pt(11)
        normal.paragraph_format.space_after = Pt(6)
        normal.paragraph_format.line_spacing = 1.12
        document.styles['Title'].font.size = Pt(23)
        for name, size in (('Heading 1', 16), ('Heading 2', 12)):
            style = document.styles[name]
            style.font.size = Pt(size)
            style.paragraph_format.space_before = Pt(12)
            style.paragraph_format.space_after = Pt(6)
            style.paragraph_format.keep_with_next = True
        code = document.styles.add_style('Pika Code', 1)
        code.font.name, code.font.size = 'Courier New', Pt(10)
        code.paragraph_format.line_spacing = 1.05
        code.paragraph_format.space_before = code.paragraph_format.space_after = Pt(0)
        code.paragraph_format.left_indent = Inches(0.12)
        code.paragraph_format.keep_together = True
        code.paragraph_format.widow_control = False

        title = _heading_text(brief['title'])
        document.add_paragraph(title, style='Title')
        document.add_paragraph(
            f"Week {entry['week']}   {entry['domain']}   {entry['difficulty']}\n{entry['date']}"
        )
        document.add_paragraph(
            'Use this guide to build and test a learning project. Structure, Python syntax '
            'and dependency declarations passed static checks. The generated application, '
            'dataset contents, explanations and deployment have not been verified by execution.'
        )

        def section_text(number, heading, value):
            document.add_heading(f'{number} {heading}', level=1)
            _prose(document, value)

        section_text(1, 'Project overview', brief['overview'])
        document.add_heading('2 Dataset', level=1)
        document.add_paragraph(brief['dataset_name'])
        document.add_paragraph(brief['dataset_url'])
        _prose(document, brief['dataset_instructions'])
        document.add_heading('3 Starter files and explanation', level=1)
        for item in brief['files']:
            label = document.add_paragraph()
            label.paragraph_format.keep_with_next = True
            label.add_run(item['path']).bold = True
            _code(document, item['content'])
        label = document.add_paragraph('requirements.txt')
        label.runs[0].bold = True
        label.paragraph_format.keep_with_next = True
        _code(document, '\n'.join(brief['requirements']) or '# No third party packages required')
        _prose(document, brief['code_explanation'])
        section_text(4, 'Weekly schedule', _guide_lines('schedule', brief['schedule']))
        section_text(5, 'Build instructions', _guide_lines('build_steps', brief['build_steps']))
        document.add_heading('6 Git commands', level=1)
        _code(document, _guide_lines('git_commands', brief['git_commands']))
        document.add_heading('7 Project README', level=1)
        _code(document, brief['readme'])
        for number, heading, field in (
            (8, 'Three common errors and fixes', 'common_errors'),
            (9, 'Three testing steps', 'testing_steps'),
        ):
            document.add_heading(f'{number} {heading}', level=1)
            for i, value in enumerate(brief[field], 1):
                _prose(document, f'{i}. {value}')
        section_text(10, 'Run locally and optional deployment', brief['deployment'])
        section_text(11, 'LinkedIn draft after building and testing', _guide_lines('linkedin', brief['linkedin']))
        document.add_heading('12 Interview reflection', level=1)
        for i, value in enumerate(brief['interview_qa'], 1):
            _prose(document, f'{i}. {value}')
        section_text(13, 'Next week domain', next_domain)

        props = document.core_properties
        props.author = props.last_modified_by = 'Pika'
        props.title, props.subject = title[:255], 'Weekly learning project guide'
        props.comments = ''
        props.created = props.modified = datetime.now(timezone.utc)
        # Word templates can inherit a blue border beneath Title; use typography only.
        for root in (document.styles.element, document.element):
            for border in root.xpath('.//w:pBdr'):
                border.getparent().remove(border)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.docx', delete=False) as temporary:
            temp_path = Path(temporary.name)
        document.save(temp_path)
        # Verify the saved contents before replacing an existing guide or sending it.
        reopened = Document(temp_path)
        if [p.text for p in reopened.paragraphs] != [p.text for p in document.paragraphs]:
            raise ProjectDocumentError('Incomplete Word project guide')
        os.replace(temp_path, path)
        return path
    except Exception:
        raise ProjectDocumentError('Could not create the Word project guide') from None
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
