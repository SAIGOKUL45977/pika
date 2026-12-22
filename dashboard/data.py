"""Dashboard state checks, independent of Streamlit and provider credentials."""
from datetime import datetime
from tools.state_store import read_collection, StateStoreError


def load_dashboard_collection(directory, filename, key):
    try:
        items = read_collection(directory / filename, key,
                                item_type=str if key == 'links' else dict)
        if key == 'runs':
            for run in items:
                datetime.fromisoformat(run['timestamp'])
                if not isinstance(run.get('features'), dict):
                    raise ValueError
                for name, result in run['features'].items():
                    if not isinstance(name, str) or not isinstance(result, dict):
                        raise ValueError
                    for field in ('found', 'new'):
                        value = result.get(field)
                        if value is not None and (type(value) is not int or value < 0):
                            raise ValueError
                    if type(result.get('delivered')) is not bool:
                        raise ValueError
                    if result.get('channel') not in (None, 'slack', 'telegram'):
                        raise ValueError
        elif key == 'weeks':
            if any(type(item.get('week')) is not int or item['week'] < 1
                   or not isinstance(item.get('domain'), str) for item in items):
                raise ValueError
        return items, None
    except (StateStoreError, KeyError, TypeError, ValueError):
        return [], f'{filename} is unreadable or has invalid state. Restore a valid copy; data was not changed.'
