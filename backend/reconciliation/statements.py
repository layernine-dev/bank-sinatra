"""Reconcile card statements and corroborate historical bookings without modifying them."""
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
import re
import shutil
import stat
import subprocess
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
EXPORT = Path(os.environ.get('BANK_EXPORT', ROOT / 'Umsätze'))
EUR = r'([\d.]+,\d{2})'


def value(text):
    return Decimal(text.replace('.', '').replace(',', '.'))


AMEX_MONEY = r'((?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+),[0-9]{2})'
AMEX_BALANCE = AMEX_MONEY.replace('(', '(-?', 1)
AMEX_TOTALS = re.compile(
    r'^ *' + AMEX_BALANCE + r' +- +' + AMEX_MONEY + r' +\+ +' + AMEX_MONEY
    + r' += +' + AMEX_BALANCE + r' +' + AMEX_MONEY + r' *$', re.M)
AMEX_ENTRY = re.compile(r' *(\d\d)\.(\d\d) +\d\d\.\d\d +(.+?) +' + AMEX_MONEY + r' *')


def amex(text):
    """Parse one Amex statement for historical comparison only, never for importing bookings.

    Credits carry a separate marker on the line below the amount: GUTSCHRIFT in the
    current layout, CR ending at or one column before the amount in older layouts.
    Signs come only from these markers. The balance equation and both totals are then
    checked independently. Ambiguous markers or unrecognized bookings reject the statement.
    """
    closing_date, = re.findall(r'Abrechnungszeitraum\s+vom \S+ bis (\S+)', text)
    end = datetime.strptime(closing_date, '%d.%m.%y').date()
    totals, = AMEX_TOTALS.findall(text)
    opening, credits, charges, closing, due = map(value, totals)
    if opening - credits + charges != closing or due != max(0, closing):
        raise ValueError('Amex balances differ')

    lines = text.splitlines()
    markers = Counter()
    entries = []
    for i, line in enumerate(lines):
        match = AMEX_ENTRY.fullmatch(line)
        if not match:
            if re.match(r' *\d\d\.\d\d +\d\d\.\d\d\b', line):
                raise ValueError('Unrecognized Amex booking')
            continue
        d, m, merchant, amount = match.groups()
        if merchant.strip() == 'TRANSAKTION UNTER VORBEHALT':
            continue
        day = date(end.year - int(int(m) > end.month), int(m), int(d))
        # The next line may have unrelated text on the left. Only a separate
        # marker aligned with this amount identifies a credit.
        following = lines[i+1] if i+1 < len(lines) else ''
        marker = re.search(r'(?<!\S)(CR|GUTSCHRIFT) *$', following)
        if marker:
            left = following[:marker.start()]
            offset = marker.end(1) - match.end(4)
            aligned = offset in (-1, 0) if marker[1] == 'CR' else abs(offset) <= 3
            if not aligned or not left.endswith('    ') or re.search(r'(?<!\S)(CR|GUTSCHRIFT)\b', left):
                raise ValueError('Ambiguous Amex credit marker')
            markers[marker[1]] += 1
        entries.append((day, value(amount) * (1 if marker else -1), merchant.strip()))
    if len(markers) > 1 or markers['CR'] != len(re.findall(r'(?<!\S)CR(?!\S)', text)):
        raise ValueError('Inconsistent Amex credit markers')
    if (sum(v for _, v, _ in entries if v > 0) != credits or
            -sum(v for _, v, _ in entries if v < 0) != charges):
        raise ValueError('Amex totals differ')
    return end, entries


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


def ledger_module():
    # Parser-only callers do not need the ledger or its dependencies.
    if (Path(site.__file__).parent / 'banking_ledger.py').is_file():
        import banking_ledger as ledger
    else:
        import ledger
    return ledger


def card_bindings():
    account_key = ledger_module().account_key
    accounts = [json.loads(line) for line in (EXPORT / 'Konten.jsonl').read_text().splitlines()]
    # A configured name must identify just one card, even across archived accounts.
    selectors = Counter((site.AMEX, site.ADVANZIA))
    names = Counter(a['name'] for a in accounts)
    keys = Counter(account_key(a) for a in accounts)
    return {a['name']: (a['number'], account_key(a)) for a in accounts
            if a['name'] and selectors[a['name']] == names[a['name']] == 1
            and 'Gelöscht' not in a['group'] and a.get('currency') == 'EUR' and keys[account_key(a)] == 1}


def card_files(paths):
    """Only accept filenames explicitly reserved for a single configured card."""
    patterns = getattr(site, 'CARD_STATEMENT_FILES', {})
    selected = {}
    identifiers = defaultdict(set)
    for path in paths:
        if path.parent.parent != ROOT:
            continue
        stamp = path.name[:10]
        try:
            day = date.fromisoformat(stamp)
        except ValueError:
            continue
        if stamp != day.isoformat() or path.parent.name != str(day.year):
            continue
        matches = []
        for account, pattern in patterns.items():
            regex = pattern.replace('{date}', stamp).replace('{month}', stamp[:7])
            if match := re.fullmatch(regex, path.name):
                identifier = match.groupdict().get('legacy')
                if identifier:
                    identifiers[account].add(identifier)
                matches.append((account, identifier))
        if len(matches) == 1:
            selected[path] = matches[0]
    return {path: account for path, (account, identifier) in selected.items()
            if not identifier or len(identifiers[account]) == 1}


def card_bookings(years, cards):
    ledger = Counter()
    unavailable = set()
    for y in sorted(years):
        path = EXPORT / f'{y}.jsonl'
        annual = Counter()
        try:
            for line in path.read_text().splitlines():
                r = json.loads(line, parse_float=Decimal)
                card = cards.get(r['account'])
                if card and r['account_number'] == card[0] and r['booked'] and r['currency'] == 'EUR':
                    annual[card[1], r['booking_date'], r['amount']] += 1
        except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
            # Do not consume a prefix of a broken year file.
            unavailable.add(y)
        else:
            ledger.update(annual)
    return ledger, unavailable


def read_statement(file, digest, parse):
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as pdf:
        if hashlib.file_digest(pdf, 'sha256').hexdigest() != digest:
            raise ValueError('Statement changed during scan')
        pdf.seek(0)
        raw = subprocess.check_output([site.PDFTEXT, '-layout', '-', '-'], stdin=pdf,
                                      stderr=subprocess.DEVNULL, timeout=20).decode()
    return parse(raw)


def reconcile(year, cards, pdfs):
    owners = card_files(pdfs)
    archive_years = (str(year - 1), str(year))
    reports = {y: [] for y in archive_years}
    statements = []
    for account, pattern, parse in [(site.AMEX,'* American Express.pdf',amex),
                                    (site.ADVANZIA,'* Advanzia Bank DEU-*_NORMAL.pdf',advanzia)]:
        # Count identical copies once, preferring the explicitly reserved filename.
        # Advanzia archives by spending month. The preceding December can close in January.
        files = []
        for path in pdfs:
            if path.parent.parent != ROOT or not path.match(pattern):
                continue
            december = path.parent.name == str(year - 2) and path.name.startswith(f'{year - 2}-12-')
            if path.parent.name in archive_years or (parse is advanzia and december):
                files.append(path)
        files.sort()
        selected = {pdfs[p]: p for p in files if account in cards and owners.get(p) == account}
        unbound = {pdfs[p]: p for p in files if pdfs[p] not in selected}
        for file in unbound.values():
            stamp = file.name[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}', file.name[:10]) else '–'
            reports.setdefault(file.parent.name, []).append(
                dict(account=account, date=stamp, error=True, unbound=True))
        if not selected:
            continue
        binding = dict(account=account, account_key=cards[account][1])
        periods = {}
        for digest, file in selected.items():
            try:
                end, entries = read_statement(file, digest, parse)
            except (ValueError, TypeError, IndexError, ArithmeticError, OSError, subprocess.SubprocessError):
                reports.setdefault(file.parent.name, []).append(dict(**binding, date=file.name[:10], error=True))
                continue
            # Never choose between distinct statements for the same closing date.
            periods[end] = entries if end not in periods else None
        for end, entries in sorted(periods.items()):
            if end.year < year - 1:
                continue
            if entries is None:
                reports.setdefault(str(end.year), []).append(
                    dict(**binding, date=end.isoformat(), error=True, conflict=True))
            else:
                statements.append((binding, end, entries))

    # Consume each booked occurrence once across both closing years.
    years = {day.year for _, _, entries in statements for day, _, _ in entries}
    ledger, unavailable = card_bookings(years, cards)
    for binding, end, entries in statements:
        group = reports.setdefault(str(end.year), [])
        if any(day.year in unavailable for day, _, _ in entries):
            group.append(dict(**binding, date=end.isoformat(), error=True, incomplete_export=True))
            continue
        missing = []
        for day, amount, _ in entries:
            key = binding['account_key'], day.isoformat(), amount
            if ledger[key]:
                ledger[key] -= 1
            else:
                # The v1 client expects a string. Never send PDF text to the API.
                missing.append(dict(day=day.isoformat(), amount=str(amount), merchant='–'))
        group.append(dict(**binding, date=end.isoformat(), count=len(entries), missing=missing))
    return reports


DKB_AMOUNT = r'(-?(?:[0-9]{1,3}(?:\.[0-9]{3})*|[0-9]+),[0-9]{2})'
DKB_DAY = r'([0-9]{2}\.[0-9]{2}\.[0-9]{4})'
FIELDS = ('name', 'purpose', 'end_to_end_reference')
# Bump when changing the supported layouts or proof rules, independently of the wire format.
PROOF_RULES = 3
PDF_LIMIT = 4 * 1024 * 1024


def iso(text):
    return datetime.strptime(text, '%d.%m.%Y').date().isoformat()


def parse_dkb(text):
    """Accept only the complete two-column EUR layout, including continuation pages."""
    # Poppler terminates every physical page with a form feed, even a blank page.
    if not text.endswith('\f') or text.count('\f') > 32:
        raise ValueError('Incomplete or oversized DKB statement')
    pages = text[:-1].split('\f')
    headers = set()
    body = []
    close = re.compile(r' +Kontostand am ' + DKB_DAY + r' um \d\d:\d\d Uhr +' + DKB_AMOUNT)
    closing = None
    for i, page in enumerate(pages, 1):
        header, = re.finditer(r'^ *Kontoauszug +(\d+/\d{4}) +Seite (\d+) von (\d+) *\n'
                              r' *(?:Girokonto|Tagesgeld) (\d{10}), (DE\d\d(?: \d{4}){4} \d\d)'
                              r'(?:, *[^\n]*)? *$', page, re.M)
        iban = header[5].replace(' ', '')
        if int(header[2]) != i or int(header[3]) != len(pages) or iban[-10:] != header[4]:
            raise ValueError('Inconsistent DKB header')
        headers.add((header[1], iban))
        footer, = re.finditer(r'^ *Deutsche Kreditbank AG +.+BIC: BYLADEM1001 *$', page, re.M)
        if footer.start() <= header.end():
            raise ValueError('Misplaced DKB footer')
        table = page[header.end():footer.start()]
        title = re.search(r'^( *)Datum +Erläuterung +(Betrag Soll EUR) +(Betrag Haben EUR) *$', table, re.M)
        head = page[:header.end() + title.start()] if title else page[:header.end()]
        if len(re.findall(r'DE\d{20}', head.replace(' ', ''))) != 1:
            raise ValueError('Ambiguous DKB account')
        if not title:
            appendix = re.search(r'^ *(?:Hinweise\b|Rechnungsabschluss:)|\bSoll +EUR +Anzahl +.*Haben +EUR +Anzahl',
                                 table, re.M)
            if not closing or not appendix or re.search(r'^ *' + DKB_DAY + r' +', table, re.M):
                raise ValueError('Unexpected DKB appendix')
            continue
        if closing:
            raise ValueError('Unexpected table after DKB closing balance')
        credit_column = title.start(3) - title.start() - len(title[1])
        for line in table[title.end():].splitlines():
            if line.strip():
                line = line.removeprefix(title[1]).rstrip()
                if closing:
                    if re.match(DKB_DAY, line.lstrip()) or close.fullmatch(line):
                        raise ValueError('Unexpected activity after DKB closing balance')
                elif not (closing := close.fullmatch(line)):
                    body.append((line, credit_column))
    (_, iban), = headers
    first = re.fullmatch(r' +Kontostand am ' + DKB_DAY + r', Auszug Nr\. *\d+ +' + DKB_AMOUNT, body[0][0])
    if not first or not closing:
        raise ValueError('Missing DKB balance')
    start, end = iso(first[1]), iso(closing[1])
    entries = []
    for line, credit_column in body[1:]:
        match = re.fullmatch(DKB_DAY + r' +\S.*? {2,}' + DKB_AMOUNT, line)
        if match:
            day, amount = iso(match[1]), value(match[2])
            if not start < day <= end or match.start(2) < 60 or (amount < 0) != (len(line) < credit_column):
                raise ValueError('Unexpected DKB booking')
            entries.append((day, amount, []))
        elif entries and line.startswith(' ' * 14) and not line[14].isspace():
            entries[-1][2].append(line.strip())
        else:
            raise ValueError('Unrecognized DKB statement line')
    if value(first[2]) + sum(amount for _, amount, _ in entries) != value(closing[2]):
        raise ValueError('DKB balances differ')
    return iban, end, entries


def normalize(text):
    return ' '.join((text or '').casefold().split())


def meaningful(text):
    token = re.sub(r'[\W_]+', '', normalize(text))
    return len(token) >= 6 and token not in {
        'notprovided', 'notavailable', 'nonref', 'unknown', 'nichtangegeben', 'nichtvorhanden',
        'sonstige', 'zahlung', 'kartenzahlung', 'basislastschrift', 'echtzeitüberweisung',
        'dauerauftrag', 'gutschrift', 'überweisung', 'lastschrift'
    } and bool(token.strip('0'))


def fingerprint(data):
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def strong_reference(ref, text):
    if not meaningful(ref) or not re.fullmatch(r'[A-Za-z0-9./_-]{10,35}', ref):
        return False
    # Plain numbers need a long, distinct identifier in the terminal reference position.
    if ref.isdigit():
        return len(ref) >= 15 and len(set(ref)) >= 6 and text.endswith(' ' + ref)
    return (re.search('[a-zA-Z]', ref) and len(set(ref)) >= 4
            and len(re.findall(r'\d', ref)) >= 3 and ref in text.split())


def dkb_candidate(path):
    name = path.name.lower()
    return name.endswith('.pdf') and 'dkb' in name and 'kontoauszug' in name


def verify_inventory(candidates):
    """Path.glob suppresses scan errors. Independently check the evidence inputs before publishing."""
    roots = [(ROOT, '[0-9][0-9][0-9][0-9]')]
    roots.extend((ROOT.parent, pattern) for pattern in site.EXTRA_ARCHIVES)
    seen = set()
    for root, pattern in roots:
        folders = [root]
        for part in Path(pattern).parts:
            if part == '**':
                raise ValueError('Recursive archive patterns cannot be verified')
            folders = [p for folder in folders for p in folder.iterdir()
                       if p.match(part) and stat.S_ISDIR(p.stat().st_mode)]
        for folder in folders:
            for path in folder.iterdir():
                if dkb_candidate(path) and stat.S_ISREG(path.lstat().st_mode):
                    seen.add(path)
    if seen != candidates.keys():
        raise ValueError('Incomplete DKB inventory')
    for path, (_, before) in candidates.items():
        after = path.lstat()
        if (not os.path.samestat(before, after) or before.st_size != after.st_size
                or before.st_ctime_ns != after.st_ctime_ns):
            raise ValueError('DKB inventory changed during scan')


def document_index(candidates, previous):
    """Corroborate existing bookings only. Cache on document contents and relevant export fields."""
    identity = ledger_module().identity
    active = [json.loads(line) for line in (EXPORT / 'Konten.jsonl').read_text().splitlines()]
    active = [a for a in active if 'Gelöscht' not in a['group']]
    counts = Counter(a['number'] for a in active)
    names = {a['number']: a['name'] for a in active if counts[a['number']] == 1
             and a.get('bank_code') == 'BYLADEM1001' and a.get('currency') == 'EUR' and a['number']}
    ledger = defaultdict(list)
    refs = Counter()
    ids = Counter()
    inputs = []
    for path in sorted(p for p in EXPORT.iterdir() if re.fullmatch(r'[0-9]{4}\.jsonl', p.name)):
        for line in path.read_text().splitlines():
            row = json.loads(line, parse_float=Decimal)
            number = row['account_number']
            if number not in names or not row['booked'] or row['currency'] != 'EUR':
                continue
            ledger[number, row['booking_date'], row['amount']].append(row)
            refs[number, row.get('end_to_end_reference')] += 1
            ids[number, row['id']] += 1
            inputs.append([identity(row), row['id'], str(row['amount']), row.get('source_conflict'),
                           row.get('mandate_reference'), row.get('creditor_id'), row.get('counterparty_account'),
                           *[row.get(k) for k in FIELDS]])
    extractor = Path(shutil.which(site.PDFTEXT)).resolve(strict=True)
    pdfs = {digest: path for path, (digest, info) in candidates.items() if info.st_size <= PDF_LIMIT}
    stamp = fingerprint([PROOF_RULES, str(extractor), extractor.stat().st_mtime_ns, sorted(pdfs), names, inputs])
    if (isinstance(previous, dict) and previous.get('version') == 1 and previous.get('stamp') == stamp
            and isinstance(previous.get('rows'), dict)):
        return previous

    documents = defaultdict(list)
    tokens = Counter()
    deadline = time.monotonic() + 45

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError('DKB scan budget exceeded')
        return seconds

    for expected, path in pdfs.items():
        remaining()
        with path.open('rb') as stream:
            data = stream.read(PDF_LIMIT + 1)
        if len(data) > PDF_LIMIT or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError('DKB input changed during scan')
        try:
            # Inspect one extra page so a truncated document cannot pass as complete.
            raw = subprocess.check_output([extractor, '-layout', '-l', '33', '-', '-'], input=data,
                                          stderr=subprocess.DEVNULL, timeout=min(5, remaining()))
            number, end, entries = parse_dkb(raw.decode())
        except subprocess.CalledProcessError as error:
            # With in-memory input only Poppler's input and PDF permission failures
            # are document-specific. Signals and operational failures invalidate the scan.
            if error.returncode not in (1, 3):
                raise
            continue
        except (ValueError, IndexError):
            continue  # Unsupported or corrupt documents never supply evidence.
        for day, amount, detail in entries:
            text = ' '.join(detail)
            documents[number, day, amount].append((end, text))
            tokens.update((number, word) for word in text.split())

    proofs = {}
    for key, items in documents.items():
        if len(items) != 1 or len(ledger[key]) != 1:
            continue
        row, = ledger[key]
        number = key[0]
        if (row['account'] != names[number] or row.get('source_conflict') or not row['amount']
                or type(row['id']) is not int or ids[number, row['id']] != 1):
            continue
        end, text = items[0]
        name, purpose, ref = fields = [row.get(k) for k in FIELDS]
        if any(field is not None and not isinstance(field, str) for field in fields):
            continue
        exact = normalize(text) in {normalize(name), normalize(purpose), normalize(f'{name or ""} {purpose or ""}')}
        reference = (strong_reference(ref, text) and refs[number, ref] == tokens[number, ref] == 1
                     and ref not in (row.get('mandate_reference'), row.get('creditor_id'), row.get('counterparty_account')))
        if (exact and meaningful(text)) or reference:
            proofs[identity(row)] = dict(date=end, fingerprint=fingerprint(fields))
    verify_inventory(candidates)
    remaining()
    return dict(version=1, stamp=stamp, generated_at=datetime.now(timezone.utc).isoformat(), rows=proofs)


def update_documents(candidates):
    path = site.CHECKS.with_name('document-evidence.json')
    try:
        previous = json.loads(path.read_bytes())
    except (OSError, ValueError):
        previous = None
    try:
        index = document_index(candidates, previous)
    except Exception as error:
        # A partial scan could make a duplicate look unique. Keep the last complete snapshot.
        print('Document confirmation refresh failed, snapshot unchanged', type(error).__name__, file=sys.stderr)
        return
    if index == previous:
        return
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
        try:
            json.dump(index, f)
            os.fchmod(f.fileno(), 0o640)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


if __name__ == '__main__':
    if not EXPORT.is_absolute() or not (EXPORT / 'Konten.jsonl').is_file():
        raise ValueError('Expected an absolute export directory containing Konten.jsonl')
    output = site.CHECKS
    year = date.today().year
    # Hash as the archive owner. The privileged comparator never opens user-selected PDFs.
    inventory = {}
    pdfs = {}
    candidates = {}
    files = list(ROOT.glob('[0-9][0-9][0-9][0-9]/*'))
    for pattern in site.EXTRA_ARCHIVES:
        files.extend(ROOT.parent.glob(pattern + '/*'))
    for path in files:
        if path.suffix.lower() != '.pdf' or path.is_symlink() or not path.is_file():
            continue
        with path.open('rb') as pdf:
            info = os.fstat(pdf.fileno())
            digest = hashlib.file_digest(pdf, 'sha256').hexdigest()
        pdfs[path] = digest
        if dkb_candidate(path):
            candidates[path] = digest, info
        inventory[digest] = path.name[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}', path.name[:10]) else "–"
    with tempfile.NamedTemporaryFile('w', dir=output.parent, delete=False) as f:
        json.dump(inventory, f)
        os.fchmod(f.fileno(), 0o640)
    os.replace(f.name, output.with_name('inventory.json'))
    cards = card_bindings()
    report = reconcile(year, cards, pdfs)
    with tempfile.NamedTemporaryFile('w', dir=output.parent, delete=False) as f:
        json.dump(report, f)
        os.fchmod(f.fileno(), 0o640)
    os.replace(f.name,output)
    for y, reports in report.items():
        reasons = ('unbound', 'conflict', 'incomplete_export')
        errors = Counter(next((k for k in reasons if r.get(k)), 'unreadable') for r in reports if r.get('error'))
        print(y, len(reports), 'documents,', sum(r.get('count',0) for r in reports), 'entries,',
              sum(len(r.get('missing',[])) for r in reports), 'unmatched,',
              errors['unbound'], 'unbound,', errors['conflict'], 'conflicts,',
              errors['incomplete_export'], 'incomplete export,', errors['unreadable'], 'unreadable')
    try:
        update_documents(candidates)
    except OSError:
        print('Unable to publish document confirmations', file=sys.stderr)
