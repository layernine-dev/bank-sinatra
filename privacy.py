"""Check staged blobs, commit messages and pushed history without logging their contents."""
import argparse
import ast
import hashlib
from pathlib import Path
import re
import subprocess

# A leading or trailing underscore must not hide a value, so \b is not enough.
PATTERNS = {
    'account number': rb'(?<![A-Z0-9])[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}(?![A-Z0-9])|(?:(?:[ ._-]|\xc2\xa0)[A-Z0-9]{4}){3,7}(?![A-Z0-9]))',
    'card number': rb'(?<![A-Z0-9.])(?:\d{14,19}|\d{4}(?:[ -]\d{4}){3})(?![\w.])',
    'personal path': rb'/(?:Users|home|root|var/lib|run/user|Volumes)/|\b[A-Z]:\\+Users\b',
    'private host': rb'\.(?:ts\.net|fritz\.box|home\.arpa)\b|\bfd7a:115c:a1e0:|'
                    rb'(?<![A-Z0-9.])(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])|10\.\d{1,3}|192\.168|'
                    rb'172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\w.])',
    'contact': rb'[\w.+-]+@[\w.-]+\.[A-Z]{2,}|(?<![\w+])(?:\+|00)49[ ()/-]*\d(?:[ ()/-]*\d){6,}',
    'credential': rb'-{5}BEGIN .*PRIVATE KEY|https?://[^/\s:@]+:[^/\s@]+@|\beyJ[\w-]{10,}\.[\w-]{10,}|'
                  rb'(?<![A-Z0-9])(?:github_pat_|gh[opsur]_|glpat-|xox[abeprs]-|sk-|tskey-|AKIA|AIza)[\w-]{16,}',
}
PRIVATE = {kind: re.compile(pattern, re.IGNORECASE) for kind, pattern in PATTERNS.items()}
# Addresses in commit metadata that identify a service or nobody.
PUBLIC = re.compile(rb'(?i)\bnoreply@(?:anthropic|github)\.com\b|[\w.+-]+@(?:users\.noreply\.github\.com|[\w.-]+\.invalid)\b')
SITE_BINDINGS = dict.fromkeys('HALL FYRST MILES AMEX AMAZON ADVANZIA SUTOR RAISIN TR_ACCOUNT TR_CASH TR_AVD VR_NAME '
                              'VALUATIONS FINTS_PYTHON WEEKLY_READS STATEMENT_PLAN'.split())
SITE_BINDINGS.update(BANKS={}, PAGES={}, COMMANDS={}, PUBLIC_URL='', NOTIFY=[], BOT=[],
                     PUBLISH=[], SYNC=[], AMEX_COMMAND=[], GROUP=None, EXTRA_ARCHIVES=[],
                     MILES_ENABLED=False, STATEMENT_MIN_PDFS={}, FINTS_READERS={}, WEEKLY={})

# Reviewed binary files, pinned by SHA-256. Any other binary or a changed file is refused.
BINARIES = {'frontend/web/icon.png': '9ae01255b8079e1c44f4b5552efe15943468b04c1edba43581dd38c03ad03523'}


def search(name, content):
    for kind, pattern in PRIVATE.items():
        if match := pattern.search(content):
            line = content.count(b'\n', 0, match.start()) + 1
            raise SystemExit(f'Possible {kind} requires review in {name}, line {line}')


def review(name, content):
    search(name, content)
    if name == 'providers/provider_settings.py':
        unset = set()
        for node in ast.parse(content).body:
            mentioned = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} & SITE_BINDINGS.keys()
            if not mentioned or isinstance(node, ast.FunctionDef):
                continue
            # Only plain defaults. Any other statement could fill in a site value.
            names = {target.id for target in node.targets if isinstance(target, ast.Name)} if isinstance(
                node, ast.Assign) else set()
            if mentioned != names or any(ast.literal_eval(node.value) != SITE_BINDINGS[key] for key in names):
                raise SystemExit(f'Move {", ".join(sorted(mentioned))} to private site settings before committing')
            unset |= names
        if unset != SITE_BINDINGS.keys():
            raise SystemExit('Review private site bindings before committing')


def git(*arguments):
    return subprocess.check_output(['git', *arguments])


def check_path(raw):
    if any(pattern.search(raw) for pattern in PRIVATE.values()):
        raise SystemExit('Private-looking path. Review file names locally.')
    return raw.decode()


def check_index():
    for item in git('ls-files', '--stage', '-z').split(b'\0'):
        if not item:
            continue
        header, raw = item.split(b'\t', 1)
        mode, digest, stage = header.decode().split()
        name = check_path(raw)
        path = Path(name)
        if (mode not in ('100644', '100755') or stage != '0'
                or path.name in ('banking_site.py', 'access-token') or path.name.startswith('.env')
                or name not in {'.githooks/pre-commit', '.githooks/commit-msg', '.githooks/pre-push', '.gitignore',
                                'menubar/build.sh', 'menubar/Menu.swift', 'menubar/Overview.swift', 'menubar/package.blood', 'menubar/src/menu.blood',
                                'LICENSE', 'distribution.txt', 'frontend/web/app.webmanifest', 'examples/writer.example',
                                '.github/workflows/privacy.yml', '.github/dependabot.yml', *BINARIES}
                and path.suffix not in {'.py', '.md', '.css', '.js', '.html', '.svg'}):
            raise SystemExit('Unexpected path or file type in the index. Review staged files locally.')
        content = git('cat-file', 'blob', digest)
        if name in BINARIES:
            if hashlib.sha256(content).hexdigest() != BINARIES[name]:
                raise SystemExit(f'Review {name} and update its digest')
        elif b'\0' in content:
            raise SystemExit('Unexpected binary content in the index')
        review(name, content)


def check_message(path):
    # Verbose commits append the diff, which check_index covers, below this mark.
    message = path.read_bytes().partition(b'# ------------------------ >8 ------------------------')[0]
    search('the commit message', PUBLIC.sub(b'', message))
    identity = git('var', 'GIT_AUTHOR_IDENT') + git('var', 'GIT_COMMITTER_IDENT')
    search('the author or committer. Set a noreply address', PUBLIC.sub(b'', identity))


def check_history(revisions):
    """Everything a push publishes, including files that a later commit removed again."""
    for raw in set(git('log', '-m', '-z', '--name-only', '--format=', *revisions, '--').split(b'\0')):
        check_path(raw)
    for entry in git('rev-list', '--objects', '--filter=object:type=blob', '--filter-provided-objects',
                     *revisions, '--').splitlines():
        digest, _, name = entry.decode().partition(' ')
        search(f'{name} ({digest[:12]})', git('cat-file', 'blob', digest))
    for entry in git('log', '-z', '--format=%h%n%an <%ae>%n%cn <%ce>%n%B', *revisions, '--').split(b'\0'):
        commit, _, text = entry.partition(b'\n')
        search(f'the message or author of commit {commit.decode()}', PUBLIC.sub(b'', text))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--message', type=Path, metavar='FILE', help='check a commit message and its author')
    mode.add_argument('--history', nargs='+', metavar='REVISION', help='check all commits reachable from REVISION')
    args = parser.parse_args()
    if args.message:
        check_message(args.message)
    elif args.history:
        check_history(args.history)
    else:
        check_index()
