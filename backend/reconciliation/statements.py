"""Inventory the PDF archive and provide the Advanzia source parser."""
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import os
import tempfile
from pathlib import Path
import re
import stat
import sys


if __name__ == '__main__' and (sys.flags.isolated or 'BANK_LIB' in os.environ):
    # Never restore the working directory or PYTHONPATH to an isolated interpreter.
    library = Path(os.environ.get('BANK_LIB', '/usr/local/lib'))
    if not library.is_absolute() or '..' in library.parts:
        raise ValueError('BANK_LIB must be an absolute installation directory')
    for directory in (*reversed(library.parents), library):
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o022):
            raise PermissionError('BANK_LIB requires a trusted directory and parent chain')
    sys.path.insert(0, str(library))

import provider_settings as site

ROOT = site.ARCHIVE
EUR = r'(-?[\d.]+,\d{2})'


def value(text):
    return Decimal(text.replace('.', '').replace(',', '.'))


def advanzia(text):
    opening = value(re.search(r'ALTER SALDO\s+' + EUR, text)[1])
    last = re.search(r'(\d\d\.\d\d\.\d{4})\s+NEUER SALDO\s+' + EUR, text)
    entries = []
    for line in text.splitlines():
        match = re.fullmatch(r'\s*(\d\d\.\d\d\.\d{4})\s+(.+?)\s+(-?[\d.]+,\d\d)\s*', line)
        if match and match[2].strip() != 'NEUER SALDO':
            entries.append((datetime.strptime(match[1], '%d.%m.%Y').date(), -value(match[3]), match[2].strip()))
    if opening - sum(v for _, v, _ in entries) != value(last[2]):
        raise ValueError('Advanzia totals differ')
    return datetime.strptime(last[1], '%d.%m.%Y').date(), entries


if __name__ == '__main__':
    output = site.INVENTORY
    inventory = {}
    files = list(ROOT.glob('[0-9][0-9][0-9][0-9]/*'))
    for pattern in site.EXTRA_ARCHIVES:
        files.extend(ROOT.parent.glob(pattern + '/*'))
    for path in files:
        if path.suffix.lower() != '.pdf' or path.is_symlink() or not path.is_file():
            continue
        with path.open('rb') as pdf:
            digest = hashlib.file_digest(pdf, 'sha256').hexdigest()
        inventory[digest] = path.name[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}', path.name[:10]) else "–"
    with tempfile.NamedTemporaryFile('w', dir=output.parent, delete=False) as f:
        json.dump(inventory, f)
        os.fchmod(f.fileno(), 0o640)
    os.replace(f.name, output)
