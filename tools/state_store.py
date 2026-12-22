"""Strict JSON state reads and atomic replacement; never reset corrupt history."""
import json
import os
from pathlib import Path
import tempfile


class StateStoreError(ValueError):
    """A fixed, content-free diagnostic suitable for reports and logs."""


def read_collection(path, key, *, item_type=dict):
    path = Path(path)
    try:
        with path.open(encoding='utf-8') as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError, ValueError):
        raise StateStoreError(f'Unreadable JSON state: {key}') from None
    if (not isinstance(data, dict) or not isinstance(data.get(key), list)
            or any(not isinstance(item, item_type) for item in data[key])):
        raise StateStoreError(f'Invalid JSON state collection: {key}') from None
    return data[key]


def atomic_write_json(path, data):
    # Serialize before touching existing state. A failed encode/replace leaves
    # the last committed bytes intact. Temp and destination share a filesystem.
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=path.parent, prefix='.' + path.name + '-',
                                         suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
