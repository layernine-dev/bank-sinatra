#!/usr/bin/env python3
"""Set up the standalone loopback viewer for one unprivileged user."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import secrets
import sqlite3  # Fail before creating state if this Python lacks SQLite.
import stat
import sys
import tempfile

RELEASE = Path(__file__).resolve().parent
DEFAULT_HOME = Path.home() / '.local/share/bank-sinatra'
LABEL = 'bank-sinatra'


def private(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f'Expected an owner-only {"directory" if directory else "file"} at {path}')


def write_private(path, text):
    # Specify the mode at creation even on filesystems with inherited ACLs.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(text + '\n')


def validate(home, config):
    if not isinstance(config, dict) or set(config) != {'export', 'port'}:
        raise ValueError('Expected export and port in config.json')
    if type(config['port']) is not int or not 1024 <= config['port'] <= 65535:
        raise ValueError('Choose a port from 1024 to 65535')
    folder = Path(config['export'])
    if not folder.is_absolute():
        raise ValueError('Use an absolute export path')
    folder = folder.resolve(strict=True)
    home = home.resolve()
    for path in (home, folder):
        if path.is_relative_to(RELEASE) or RELEASE.is_relative_to(path):
            raise ValueError('Keep the release separate from state and export directories')
    if home.is_relative_to(folder) or folder.is_relative_to(home):
        raise ValueError('Keep state and export directories separate')
    private(folder, directory=True)
    if not (folder / 'Konten.jsonl').is_file() or not any(
            p.is_file() for p in folder.glob('[0-9][0-9][0-9][0-9].jsonl')):
        raise ValueError('Expected Konten.jsonl and at least one YYYY.jsonl')
    for name in ('server.py', 'storage.py', 'ledger.py', 'reference.py', 'positions.py',
                 'category_filters.py', 'docs/CATEGORY_FILTERS.md', 'web_assets.py',
                 'daisy.css', 'bank-cache.js', 'transactions.js', 'views.js', 'views.css',
                 'categories.js', 'categories.css',
                 'index.html', 'app.js', 'filters.js', 'rule_import.js', 'theme.js',
                 'style.css', 'filters.css', 'logo.svg', 'icon.png', 'app.webmanifest'):
        path = RELEASE / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f'Missing or invalid release file {name}')
    return folder


def install_service(home):
    command = [sys.executable, '-B', str(home / 'current/setup_local.py'), '--home', str(home), 'serve']
    if sys.platform == 'darwin':
        target = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
        content = plistlib.dumps(dict(Label=LABEL, ProgramArguments=command, RunAtLoad=True,
                                      KeepAlive=dict(SuccessfulExit=False), Umask=0o077))
    elif sys.platform == 'linux':
        target = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config') / 'systemd/user' / (LABEL + '.service')
        if any(not arg.isprintable() for arg in command):
            raise ValueError('Use printable paths for the service')
        # systemd expands specifiers and environment variables even inside quotes.
        args = ' '.join(json.dumps(arg, ensure_ascii=False).replace('%', '%%').replace('$', '$$')
                        for arg in command)
        content = f"""[Unit]
Description=Bank Sinatra local viewer

[Service]
ExecStart={args}
UMask=0077
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
""".encode()
    else:
        raise ValueError('Use serve with your service manager')
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb') as stream:
        stream.write(content)
    print(f'Created {target}. Follow README.md to enable it.')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, default=DEFAULT_HOME, help='private state directory')
    actions = parser.add_subparsers(dest='action', required=True)
    init = actions.add_parser('init', help='create new state for a normalized export')
    init.add_argument('--export', type=Path, required=True)
    init.add_argument('--port', type=int, default=8083)
    actions.add_parser('serve', help='run the active release on loopback')
    actions.add_parser('install-service', help='write a new user service definition without starting it')
    actions.add_parser('upgrade', help='activate this release with the viewer stopped')
    args = parser.parse_args()
    if sys.version_info < (3, 11) or os.getuid() == 0:
        parser.error('Use Python 3.11+ with SQLite as an unprivileged user')
    home = args.home.expanduser().absolute()
    current = home / 'current'
    settings = home / 'config.json'
    token = home / 'access-token'
    try:
        if args.action == 'init':
            config = dict(export=str(args.export.expanduser().resolve()), port=args.port)
            validate(home, config)
            home.mkdir(mode=0o700, parents=True)
            write_private(token, secrets.token_urlsafe(48))
            write_private(settings, json.dumps(config, indent=2))
            current.symlink_to(RELEASE)
            print(f'Created {settings} and {token}. Keep both private.')
            return

        private(home, directory=True)
        private(settings)
        private(token)
        config = json.loads(settings.read_bytes())
        folder = validate(home, config)
        if not current.is_symlink():
            raise ValueError('Missing active release link')
        if args.action == 'upgrade':
            with tempfile.TemporaryDirectory(dir=home) as staging:
                link = Path(staging) / 'current'
                link.symlink_to(RELEASE)
                link.replace(current)
            print(f'Activated {RELEASE}. Restart the viewer.')
            return
        if current.resolve(strict=True) != RELEASE:
            raise ValueError('Run the active release via current, or use upgrade explicitly')
        if args.action == 'install-service':
            install_service(home)
            return
        # Keep collector and site-specific environment variables out of the viewer.
        env = dict(STATE_DIRECTORY=str(home), BANK_EXPORT=str(folder), BANK_TOKEN_FILE=str(token),
                   BANK_REFERENCE=str(folder / 'reference.json'), PORT=str(config['port']))
        print(f"Starting viewer at http://127.0.0.1:{config['port']}", flush=True)
        os.execve(sys.executable, [sys.executable, '-B', '-X', 'utf8', str(RELEASE / 'server.py')], env)
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
