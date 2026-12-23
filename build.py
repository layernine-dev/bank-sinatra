"""Assemble a standalone installation from explicitly selected sources."""
import argparse
import ast
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def unlisted(files):
    """Repository modules and page assets that selected files need but distribution.txt omits."""
    needed = set()
    for source in files.values():
        if source.suffix == '.py':
            for node in ast.walk(ast.parse(source.read_bytes(), source.name)):
                if isinstance(node, ast.Import):
                    needed.update(alias.name + '.py' for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    needed.add(f'{node.module}.py')
        elif source.suffix == '.html':
            needed.update(re.findall(r'(?:src|href)="/([^"]+)"', source.read_text(encoding='utf-8')))
    # Optional packages and the private site module are not part of the source tree.
    available = {path.name for folder in ('backend', 'frontend', 'importers', 'providers')
                 for path in (ROOT / folder).rglob('*') if path.name != 'banking_site.py'}
    return sorted((needed & available) - {str(name) for name in files})


def revision(files):
    """The source commit of a release, marked if a selected file differs from it."""
    def git(*args):
        return subprocess.run(['git', '-C', ROOT, *args], check=True, capture_output=True, text=True).stdout.strip()
    try:
        # An unpacked archive may lie inside an unrelated repository.
        if Path(git('rev-parse', '--show-toplevel')).resolve() != ROOT:
            return 'unknown'
        changed = git('status', '--porcelain', '--', 'build.py', 'distribution.txt', *files.values())
        return git('rev-parse', 'HEAD') + (' with local changes' if changed else '')
    except (OSError, subprocess.CalledProcessError):
        return 'unknown'


def assemble(destination):
    destination = destination.resolve()
    if destination.is_relative_to(ROOT):
        raise SystemExit('Choose a new release directory outside the source tree')
    if destination.exists():
        raise SystemExit('Choose a new release directory. This one already exists')
    files = {}
    for entry in (ROOT / 'distribution.txt').read_text().splitlines():
        source = ROOT / entry
        target = Path(entry) if entry.startswith(('skills/', 'docs/', 'providers/dkb/')) else Path(entry).name
        if (Path(entry).is_absolute() or '..' in Path(entry).parts or not source.resolve().is_relative_to(ROOT) or source.resolve() != source
                or not source.is_file() or source.name == 'banking_site.py' or target in files):
            raise SystemExit('Invalid or duplicate distribution entry')
        files[target] = source
    if missing := unlisted(files):
        raise SystemExit(f'Add to distribution.txt: {", ".join(missing)}')
    # The release name appears only once every file is in place.
    staging = Path(tempfile.mkdtemp(prefix=f'.{destination.name}-', dir=destination.parent))
    try:
        for name, source in files.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            # Never carry group or other write access over from the checkout.
            target.chmod(0o755 if source.stat().st_mode & 0o100 else 0o644)
        (staging / 'REVISION').write_text(revision(files) + '\n')
        staging.rename(destination)
    except BaseException:
        shutil.rmtree(staging)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    os.umask(os.umask(0o022) | 0o022)
    assemble(parser.parse_args().destination)
