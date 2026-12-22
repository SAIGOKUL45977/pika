"""Stage only known, tracked Pika history after a scheduled run."""
import os
from pathlib import Path
import subprocess

from tools.state_store import read_collection


FILES = {
    'memory/activity_log.json': ('runs', dict),
    'memory/project_history.json': ('weeks', dict),
    'memory/seen_internships.json': ('links', str),
}


def stage():
    if os.environ.get('GITHUB_EVENT_NAME') != 'schedule':
        raise RuntimeError('Memory staging requires a scheduled run')
    # Refuse any previous staging, including files outside memory/.
    subprocess.run(['git', 'diff', '--cached', '--quiet'], check=True)
    for name, (key, kind) in FILES.items():
        path = Path(name)
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            raise RuntimeError('Missing or unsafe memory file')
        read_collection(path, key, item_type=kind)
    subprocess.run(['git', 'ls-files', '--error-unmatch', '--', *FILES],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['git', 'add', '--update', '--', *FILES], check=True)


if __name__ == '__main__':
    stage()
