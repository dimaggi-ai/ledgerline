"""Post-hoc simulation sensitivity. Run from the repository root."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile


def run(mode):
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        shutil.copytree('src', root/'src', ignore=shutil.ignore_patterns('__pycache__'))
        path = root/'src/ledgerline/capacity_window/study.py'
        source = path.read_text()
        old = 'constant * np.arange(1, weeks + 1)'
        new = {
            'plain': 'np.arange(1, weeks + 1)',
            'matched': '(fade * (1 - fade**np.arange(1, weeks + 1)) / (1 - fade))',
        }[mode]
        if source.count(old) != 1:
            raise ValueError('unexpected adapter revision')
        path.write_text(source.replace(old, new))
        results = root/'research/capacity-window/results'
        results.mkdir(parents=True)
        subprocess.run([sys.executable, '-m', 'ledgerline.cli', 'capacity-window', 'run'],
                       cwd=root, check=True, env={**os.environ, 'PYTHONPATH': 'src'},
                       stdout=subprocess.DEVNULL)
        forecast = (results/'forecast.md').read_text().split('## Average miss (WAPE)')[1]
        print(mode, next(line for line in forecast.splitlines() if line.startswith('| Ledgerline generator |')))
        comparison = (results/'policy_comparison.md').read_text()
        print(next(line for line in comparison.splitlines() if line.startswith(
            '| system | drivers + firm only | Ledgerline generator + Ledgerline balanced |')))


if __name__ == '__main__':
    for mode in ('plain', 'matched'):
        run(mode)
