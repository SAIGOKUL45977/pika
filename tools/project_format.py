"""Formatting recovery at the provider boundary. No commands are executed."""
import re

from project_brief import ProjectValidationError, TRIPLE_FIELDS, _distribution, _nonempty

FORMAT_GUIDANCE = (
    'requirements must be an array of plain PyPI distribution names, e.g. '
    '["pandas", "scikit-learn"] or [] for standard library only. No versions, '
    'install commands, URLs, extras or flags. Put installation steps in README. '
    'For each requested testing_steps, common_errors or interview_qa field supply '
    'exactly three nonempty strings. Each string must include the entire item '
    '(test with expected result, error with fix, or question with answer). '
)

PAIRS = {'interview_qa': ('question', 'answer'), 'common_errors': ('error', 'fix'),
         'testing_steps': ('step', 'expected')}
NAME = r'[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?'
INSTALL = re.compile(r'(?:python[ \t]+-m[ \t]+)?pip[ \t]+install[ \t]+(.+)')
VERSION = re.compile(rf'({NAME})[ \t]*(?:==|~=|>=|<=|!=|>|<)[ \t]*[0-9]+(?:\.[0-9]+)*')


class FormatError(ProjectValidationError):
    def __init__(self, problems):
        self.fields = tuple(problems)
        super().__init__('Project formatting: ' + ', '.join(
            f'{field}={reason}' for field, reason in problems.items()))


def requirements(values):
    """Only unwrap an unambiguous list. Never discard constraints or parse shell syntax."""
    if not isinstance(values, list):
        raise ProjectValidationError('requirements: expected array')
    names = {}
    constrained = False
    for value in values:
        if not isinstance(value, str) or not value or any(c in value for c in '\r\n'):
            raise ProjectValidationError('requirements: invalid entry')
        item = value.strip(' \t')
        install = INSTALL.fullmatch(item)
        entries = install[1].split() if install else [item]
        for entry in entries:
            version = VERSION.fullmatch(entry)
            if version:
                constrained = True
                name = version[1]
            elif re.fullmatch(NAME, entry):
                name = entry
            else:
                raise ProjectValidationError('requirements: unsupported expression')
            names.setdefault(_distribution(name), name)
    return list(names.values()), constrained


def triplet(values, keys):
    if not isinstance(values, list):
        return None, 'expected_array'
    if len(values) != 3:
        return None, f'expected_3_got_{len(values)}'
    items = []
    for i, value in enumerate(values, 1):
        if isinstance(value, dict) and set(value) == set(keys) and all(_nonempty(value[k]) for k in keys):
            value = ' — '.join(value[k].strip() for k in keys)
        if not _nonempty(value):
            return None, f'invalid_item_{i}'
        items.append(value)
    return items, None


def normalize(data):
    """Return a copy. Do not pad, truncate, or guess missing content."""
    result = dict(data)
    problems = {}
    if 'requirements' in data:
        names, constrained = requirements(data['requirements'])
        if constrained:
            problems['requirements'] = 'version_constraint'
        else:
            result['requirements'] = names
    for field in TRIPLE_FIELDS:
        if field not in data:
            continue
        items, reason = triplet(data[field], PAIRS[field])
        if reason:
            problems[field] = reason
        else:
            result[field] = items
    if problems:
        raise FormatError(problems)
    changed = [k for k in ('requirements', *TRIPLE_FIELDS) if result.get(k) != data.get(k)]
    if changed:
        print('Project formatting normalized:', ', '.join(changed))
    return result


def apply_fields(data, changes, fields):
    """Keep all unaffected fields and the original set of dependency names."""
    if set(changes) != set(fields):
        raise ProjectValidationError('Project correction: unexpected fields')
    result = normalize({**data, **changes})
    if 'requirements' in fields:
        expected, _ = requirements(data['requirements'])
        if set(map(_distribution, expected)) != set(map(_distribution, result['requirements'])):
            raise ProjectValidationError('Project correction: dependency names changed')
    return result


def correction_hint(fields):
    return ('Return only these complete JSON fields: ' + ', '.join(fields) + '. '
            'Preserve all package names. If the project needs specific versions for '
            'compatibility do not remove those constraints. ' + FORMAT_GUIDANCE)
