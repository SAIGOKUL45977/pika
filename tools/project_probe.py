"""Manual, non-delivering project diagnostics. Never execute generated Python."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

from docx import Document

from tools import project_generator as generator
from tools import project_groq
from tools.project_document import write_project_document

EXPECTED = {'gemini': 'generated', 'groq': 'generated_groq', 'offline': 'reviewed_backup'}


def check_document(path, guide):
    paragraphs = Document(path).paragraphs
    numbers = [p.text.split()[0] for p in paragraphs if p.style.name == 'Heading 1']
    if numbers != list(map(str, range(1, 14))):
        raise ValueError('Unexpected sections')
    start = next(i for i, p in enumerate(paragraphs) if p.text == '3 Starter files and explanation') + 1
    for item in guide['files']:
        if paragraphs[start].text != item['path']:
            raise ValueError('Missing file')
        start += 1
        lines = []
        while paragraphs[start].style.name == 'Pika Code':
            lines.append(paragraphs[start].text)
            start += 1
        source = '\n'.join(lines)
        if source != item['content']:
            raise ValueError('Source changed during rendering')
        if item['path'].endswith('.py'):
            compile(source, '<starter>', 'exec', dont_inherit=True)


def safe_events(trace):
    """Rebuild diagnostics from fixed tokens only. Never export a provider message."""
    from tools.project_stages import CORE, NOTES
    markers = CORE + NOTES + (
        'malformed stage JSON', 'unexpected stage fields', 'missing fields',
        'project_test_command', 'starter_file_csv', 'dataset_file', 'time_split',
        'Project formatting', 'invalid repair scope', 'empty repair', 'syntax',
        'imports a package', 'Incomplete Groq response', 'unsupported module name',
        'Simulated Gemini outage', 'Simulated Groq outage', 'ModelUnavailable',
        'StopGeneration', 'Project request limit reached')
    events = []
    for line in trace.splitlines():
        if line.startswith('Project request diagnostics: '):
            try:
                data = json.loads(line.partition(': ')[2])
            except (ValueError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue
            model, outcome = data.get('model'), data.get('outcome')
            events.append(dict(provider='gemini',
                model=model if model in ('gemini-3.8-flash', 'gemini-3.6-flash') else 'custom',
                outcome=outcome if isinstance(outcome, str) and re.fullmatch(
                    r'http_[1-5][0-9]{2}|timeout|transport_error|response_received|api_error|request_error',
                    outcome) else 'unknown'))
        elif match := re.fullmatch(r'Project Groq failure: ([1-5][0-9]{2}|transport) ([a-z_]+)', line):
            code = match[2] if match[2] in ('json_validate_failed', 'response_format',
                'max_completion_tokens', 'model', 'messages', 'context_length_exceeded',
                'model_not_found', 'invalid_request_error', 'rate_limit_exceeded',
                'model_decommissioned') else 'unclassified'
            events.append(dict(provider='groq', status=match[1], category=code))
        elif match := re.match(r'Project stage: (starter|notes|repair|independent Groq (?:guide|repair|json_retry|schema_retry)) ', line):
            events.append(dict(stage=match[1]))
        elif match := re.match(r'Project ((?:starter|notes|repair|Groq guide) unavailable|starter rejected|Groq correction|stage stopped|stages exhausted): ', line):
            events.append(dict(event=match[1], reasons=[key for key in markers
                                                       if key in line[match.end():]] or ['unclassified']))
    return events


def probe(mode, week, output):
    result = dict(mode=mode, week=week, expected=EXPECTED[mode], passed=False,
                  gemini_live=0, gemini_simulated=0, groq_live=0, groq_simulated=0)
    trace = io.StringIO()
    gemini, groq = generator.call_gemini, project_groq._request

    def starter(*args, **kwargs):
        if mode == 'gemini':
            result['gemini_live'] += 1
            return gemini(*args, **kwargs)
        result['gemini_simulated'] += 1
        raise generator.ModelUnavailable('Simulated Gemini outage')

    def fallback(*args, **kwargs):
        if mode == 'groq':
            result['groq_live'] += 1
            return groq(*args, **kwargs)
        result['groq_simulated'] += 1
        raise generator.ProjectValidationError('Simulated Groq outage')

    try:
        key = {'gemini': 'GEMINI_API_KEY', 'groq': 'GROQ_API_KEY'}.get(mode)
        if key and not os.getenv(key, '').strip():
            result['error'] = 'Missing ' + key
            return result
        flags = dict(PIKA_PROJECT_STAGED='true', PIKA_TASK='Project Generator',
                     PIKA_PROJECT_GROQ_PREVIEW='true', GROQ_API_KEY=os.getenv('GROQ_API_KEY') or 'offline')
        with (patch.dict(os.environ, flags),
              patch.object(generator, 'load_history', return_value=[{}] * (week - 1)),
              patch.object(generator, 'call_gemini', starter),
              patch.object(project_groq, '_request', fallback),
              contextlib.redirect_stdout(trace), contextlib.redirect_stderr(io.StringIO())):
            guide, entry = generator.generate_project_guide()
            result['actual'] = entry['source']
            if entry['source'] != EXPECTED[mode]:
                result['error'] = 'Unexpected guide source'
                return result
            path = output / f'{mode}-week-{week}.docx'
            write_project_document(guide, entry, path, next_domain=generator.get_domain(week+1))
            check_document(path, guide)
            result['document'] = '13 sections, source round-trip and Python compilation passed'
            result['passed'] = True
    except Exception as exc:
        result['error'] = type(exc).__name__
    finally:
        result["diagnostics"] = safe_events(trace.getvalue())
    return result


if __name__ == '__main__':
    mode, slot = sys.argv[1:]
    if (os.getenv('GITHUB_EVENT_NAME') != 'workflow_dispatch' or mode not in EXPECTED
            or slot not in ('4', '5', '6')):
        sys.exit('Manual project test only')
    folder = Path('project-test-results')
    folder.mkdir(exist_ok=True)
    report = probe(mode, int(slot), folder)
    summary = json.dumps(report, indent=2)
    (folder / (mode + '.json')).write_text(summary, encoding='utf-8')
    print(summary)
    sys.exit(0 if report['passed'] else 1)
