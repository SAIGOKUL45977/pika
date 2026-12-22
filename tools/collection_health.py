"""Collection health stays separate from delivery receipts and saved leads."""
from functools import wraps


class CollectionItems(list):
    def __init__(self, items=(), diagnostics=None):
        super().__init__(items)
        self.diagnostics = diagnostics or {}


def tracked_collection(source):
    def decorate(function):
        @wraps(function)
        def collect(*args, **kwargs):
            try:
                items = function(*args, **kwargs)
            except Exception:
                print(f'⚠️ {source}: collection unavailable')
                return CollectionItems(diagnostics={source: 'unavailable'})
            return CollectionItems(items, {source: 'ok' if items else 'no_readable_listings'})
        return collect
    return decorate


def summarize_sources(batches):
    sources = {name: status for batch in batches
               for name, status in getattr(batch, 'diagnostics', {}).items()}
    # Ordinary lists are accepted for existing callers; unknown health does not
    # invent an outage or claim that a source was actually checked.
    if not sources:
        return {'collection_status': 'unknown', 'sources': {}}
    good = sum(status == 'ok' for status in sources.values())
    status = 'ok' if good == len(sources) else 'degraded' if good else 'unavailable'
    return {'collection_status': status, 'sources': sources}


def coverage_notice(health):
    warnings = [f"{name}: {status.replace('_', ' ')}"
                for name, status in health['sources'].items() if status != 'ok']
    return ('⚠️ Collection coverage: ' + '; '.join(warnings) +
            '. Saved links do not establish current source availability.\n\n') if warnings else ''
