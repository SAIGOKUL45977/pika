"""Independent, budgeted fallback for the isolated project preview."""
import json

import groq

from project_brief import CSV_GUIDANCE, ProjectValidationError, STARTER_FILENAMES, TRIPLE_FIELDS
from tools.project_catalog import bind
from tools.project_format import FORMAT_GUIDANCE, FormatError, apply_fields, correction_hint
from tools.project_stages import CORE, NOTES, as_context, decode, validated

MODEL = 'openai/gpt-oss-20b'


class _InvalidJSON(ProjectValidationError):
    """Provider rejected its own generated JSON."""


def failure_category(error):
    """Never log provider text, failed completions, parameter values or unknown codes."""
    body = getattr(error, 'body', None)
    if not isinstance(body, dict):
        return 'unclassified'
    info = body.get('error', body)
    if not isinstance(info, dict):
        return 'unclassified'
    if info.get('code') == 'json_validate_failed':
        return 'json_validate_failed'
    for key in ('param', 'code', 'type'):
        value = info.get(key)
        if value in ('response_format', 'max_completion_tokens', 'model', 'messages',
                     'context_length_exceeded', 'model_not_found',
                     'invalid_request_error', 'rate_limit_exceeded', 'model_decommissioned'):
            return value
    return 'unclassified'


def layout(fields):
    # Keep the provider request simple. Pika still enforces each field locally.
    result = {name: 'nonempty string' for name in fields}
    for name in TRIPLE_FIELDS:
        result[name] = 'array of three nonempty strings'
    result['requirements'] = 'array of direct dependency names, [] for standard library only'
    result['files'] = 'array of 1-6 objects, each with path and content (full Python source)'
    return result


def generate(key, context, level, dataset, reserve):
    fields = [k for k in CORE + NOTES if not dataset or k not in dataset.fields()]
    prompt = context + ' ' + CSV_GUIDANCE + FORMAT_GUIDANCE + (
        'Return one JSON object using exactly these keys and value types: '
        + json.dumps(layout(fields)) + '. Allowed file names: ' + ', '.join(STARTER_FILENAMES) + '. '

        'Write a compact complete build-along project for a B.Tech student. '
        'Use app.py and test_app.py with offline unittest cases. Include every direct '
        'dependency by distribution name. Provide Windows and Linux setup, README, '
        'run commands, the standalone command `python -m unittest test_app.py`, Git steps, local deployment, '
        'a weekly plan and three items each for testing, troubleshooting and interview Q&A. '
        'Explain the implementation. Do not fabricate scores, credentials or live data. '
        'Use a local HTTP API for intermediate projects and chronological splits for time series.')
    healthcare = dataset is not None and dataset.filename == 'wdbc.data'
    options_json = {}
    if healthcare:
        options_json = dict(fields=fields)
        prompt += (
            ' Use standard library only, requirements []. Summarize M/B groups offline. '
            'Use an optional localhost HTTP endpoint. No prediction or patient advice. '
            'Return a flat JSON object without a wrapper or dataset metadata. '
            'Use only these top-level keys: ' + ', '.join(fields) + '.')
    if not reserve('guide'):
        raise ProjectValidationError('Project request limit reached')
    try:
        raw = _request(key, prompt, **options_json)
    except _InvalidJSON:
        if not reserve('json_retry'):
            raise
        raw = _request(key, prompt + (
            ' Generate fresh compact JSON only. Escape all newlines, quotes and backslashes '
            'inside strings. No Markdown fences, comments or trailing commas. '
            'Use only app.py and test_app.py. Keep all required fields.'), **options_json)
    try:
        decoded = decode(raw, fields, allow_missing_lists=True)
    except ProjectValidationError as error:
        # Never trim unknown fields or send the rejected payload back to the model.
        if not healthcare or not reserve('schema_retry'):
            raise
        print('Project Groq correction:', str(error))
        raw = _request(key, prompt + ' Previous JSON was invalid. Use each key exactly once and escape source strings. '
                       'Regenerate from scratch. Match this JSON layout exactly: '
                       + json.dumps(layout(fields)), **options_json)
        decoded = decode(raw, fields, allow_missing_lists=True)
    data = bind(dataset, decoded)
    options = dict(difficulty=level, allowed_models=(MODEL,), qualify_tests=True)
    try:
        guide = validated(data, options, dataset)
    except FormatError as error:
        if not reserve('repair'):
            raise
        print('Project Groq correction:', str(error))
        instruction = correction_hint(error.fields) + as_context(data)
        changes = decode(_request(key, instruction), error.fields)
        guide = validated(apply_fields(data, changes, error.fields), options, dataset)
    if any(item['path'] not in STARTER_FILENAMES for item in guide['files']):
        raise ProjectValidationError('Groq returned an unsupported module name')
    return guide


def response_format(fields):
    if not fields:
        return {'type': 'json_object'}
    from tools.project_stages import schema
    shape = schema(fields, 'Intermediate')
    # Keep length checks local and the provider schema compact.
    for prop in shape['properties'].values():
        for key in ('minItems', 'maxItems', 'description'):
            prop.pop(key, None)
    return {'type': 'json_schema', 'json_schema': {
        'name': 'healthcare_guide', 'strict': True, 'schema': shape}}


def _request(key, prompt, *, fields=None):
    try:
        with groq.Groq(api_key=key, timeout=90.0, max_retries=0) as client:
            result = client.chat.completions.create(
                model=MODEL, messages=[{'role': 'user', 'content': prompt}],
                response_format=response_format(fields),
                max_completion_tokens=6500)
    except groq.APIError as error:
        status = getattr(error, 'status_code', None)
        print('Project Groq failure:', status if type(status) is int else 'transport', failure_category(error))
        if status == 400 and failure_category(error) == 'json_validate_failed':
            raise _InvalidJSON('Groq rejected generated JSON') from None
        if status in (401, 403):
            raise PermissionError('Groq authorization failed') from None
        raise ProjectValidationError('Groq request failed') from None
    if not result.choices or result.choices[0].finish_reason != 'stop':
        raise ProjectValidationError('Incomplete Groq response')
    return result.choices[0].message.content
