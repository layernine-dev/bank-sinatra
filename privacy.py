"""Check staged blobs without reading untracked files or logging their contents."""
import ast
from pathlib import Path
import re
import subprocess

PRIVATE = re.compile(rb'(?i)\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b|\b[A-Z]{2}\d{2}(?:[ -][A-Z0-9]{4}){3,7}\b|'
                     rb'/(?:Users|home|var/lib|run/user|Volumes)/|\.ts\.net\b|'
                     rb'\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b|'
                     rb'[\w.+-]+@[\w.-]+\.[a-z]{2,}|-{5}BEGIN .*PRIVATE KEY|'
                     rb'\b(?:github_pat_|ghp_|sk-|tskey-)[A-Za-z0-9_-]{16,}|'
                     rb'https?://[^/\s:@]+:[^/\s@]+@')
SITE_BINDINGS = dict.fromkeys('HALL MILES AMEX AMAZON ADVANZIA SUTOR RAISIN TR_ACCOUNT TR_CASH VR_NAME '
                              'VALUATIONS FINTS_PYTHON'.split())
SITE_BINDINGS.update(BANKS={}, PAGES={}, COMMANDS={}, PUBLIC_URL='', NOTIFY=[], BOT=[],
                     PUBLISH=[], SYNC=[], AMEX_COMMAND=[], GROUP=None, EXTRA_ARCHIVES=[],
                     MILES_ENABLED=False, STATEMENT_MIN_PDFS={})
SITE_BINDINGS['FINTS_READERS'] = {}
SITE_BINDINGS['CARD_STATEMENT_FILES'] = {}


def review(name, content):
    if PRIVATE.search(content):
        raise SystemExit(f'Private-looking value requires review in {name}')
    if name == 'providers/provider_settings.py':
        unset = set()
        for node in ast.walk(ast.parse(content)):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in SITE_BINDINGS:
                        if ast.literal_eval(node.value) != SITE_BINDINGS[target.id]:
                            raise SystemExit(f'Move {target.id} to private site settings before committing')
                        unset.add(target.id)
        if unset != SITE_BINDINGS.keys():
            raise SystemExit('Review private site bindings before committing')


def check_index():
    entries = subprocess.check_output(['git', 'ls-files', '--stage', '-z'])
    for item in entries.split(b'\0'):
        if not item:
            continue
        header, raw = item.split(b'\t', 1)
        mode, digest, stage = header.split()
        name = raw.decode()
        path = Path(name)
        if (mode not in (b'100644', b'100755') or stage != b'0' or PRIVATE.search(raw)
                or path.name in ('banking_site.py', 'access-token') or path.name.startswith('.env')
                or name not in {'.githooks/pre-commit', '.gitignore', 'LICENSE', 'distribution.txt',
                                'examples/writer.example', '.github/workflows/privacy.yml'}
                and path.suffix not in {'.py', '.md', '.css', '.js', '.html', '.svg'}):
            raise SystemExit('Unexpected path or file type in the index. Review staged files locally.')
        content = subprocess.check_output(['git', 'cat-file', 'blob', digest])
        if b'\0' in content:
            raise SystemExit('Unexpected binary content in the index')
        review(name, content)


if __name__ == '__main__':
    check_index()
