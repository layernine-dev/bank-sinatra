"""Assemble a standalone installation from explicitly selected sources."""
import argparse
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent


def assemble(destination):
    destination = destination.resolve()
    if destination.is_relative_to(ROOT):
        raise SystemExit('Choose a new release directory outside the source tree')
    files = {}
    for entry in (ROOT / 'distribution.txt').read_text().splitlines():
        source = ROOT / entry
        target = Path(entry) if entry.startswith(('skills/', 'docs/')) else Path(entry).name
        if (Path(entry).is_absolute() or '..' in Path(entry).parts or not source.resolve().is_relative_to(ROOT) or source.resolve() != source
                or not source.is_file() or source.name == 'banking_site.py' or target in files):
            raise SystemExit('Invalid or duplicate distribution entry')
        files[target] = source
    destination.mkdir(mode=0o700)
    for name, source in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    assemble(parser.parse_args().destination)
