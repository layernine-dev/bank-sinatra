"""Check published bank data against saved direct feeds and Budget."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import fcntl
import grp
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import tomllib
from contextlib import ExitStack
from zoneinfo import ZoneInfo

ACCOUNTS = 'Konten.jsonl'
YEAR = re.compile(r'[0-9]{4}\.jsonl')
INPUT_ERRORS = (OSError, ValueError, TypeError, LookupError, ArithmeticError, AttributeError, ImportError, re.error)


def verify(info, local=False):
    if local:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise PermissionError('Expected owner-only regular file with mode 0600')
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_gid != grp.getgrnam('banking').gr_gid or stat.S_IMODE(info.st_mode) != 0o640):
        raise PermissionError('Expected regular file owned by root:banking with mode 0640')


def publish(path, data, *, local=False):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            if not local:
                os.fchown(fd, 0, grp.getgrnam('banking').gr_gid)
            os.fchmod(fd, 0o600 if local else 0o640)
            os.fsync(fd)
            verify(os.fstat(fd), local)
            os.replace(temp, path)
            info = path.lstat()
            verify(info, local)
            if not os.path.samestat(info, os.fstat(fd)):
                raise OSError('Published file replaced during verification')
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def amount(row):
    value = Decimal(str(row['amount']))
    if not value.is_finite() or not row['currency']:
        raise ValueError('Invalid monetary value')
    return value


def balances(account):
    return Counter((item['currency'], amount(item)) for item in account['balances'])


def parse(files):
    accounts, rows = {}, defaultdict(list)
    for name, content in files.items():
        if not isinstance(content, str) or not content.strip() or (name != ACCOUNTS and not YEAR.fullmatch(name)):
            raise ValueError('Invalid export file')
        for line in content.split('\n'):
            if not line.strip():
                continue
            row = json.loads(line, parse_float=Decimal)
            if name == ACCOUNTS:
                key = row['name'], row['number']
                if (key in accounts or not isinstance(row['portfolio'], bool)
                        or not isinstance(row['group'], list) or not isinstance(row['name'], str)):
                    raise ValueError('Ambiguous or invalid account')
                balances(row)
                if row['refreshed_at'] and datetime.fromisoformat(row['refreshed_at']).tzinfo is None:
                    raise ValueError('Missing refresh timezone')
                accounts[key] = row
            else:
                if (date.fromisoformat(row['booking_date']).year != int(name[:4])
                        or not isinstance(row['booked'], bool) or not isinstance(row['category'], list)
                        or not all(isinstance(part, str) for part in row['category'])):
                    raise ValueError('Invalid booking')
                amount(row)
                rows[row['account'], row['account_number']].append(row)
    if not accounts or not rows or rows.keys() - accounts.keys():
        raise ValueError('Incomplete export or unknown account')
    return accounts, rows


def booking(row):
    return row['booking_date'], row['currency'], amount(row), row['booked']


def quantity(count, singular, plural):
    return f'{count} {singular if count == 1 else plural}'


def cents(row):
    return amount(row).quantize(Decimal('0.01'), ROUND_HALF_UP)


def budget_balances(add, data, published, config):
    accounts, rows = published
    latest = max(r['booking_date'] for group in rows.values() for r in group)
    same = data['dates']['bookings'] == latest
    add('Budget · Buchungsdatum', 'ok' if same else 'warning',
        'Letztes Buchungsdatum stimmt überein.' if same else 'Letztes Buchungsdatum weicht ab.', 'budget_day')
    start = data['budget']['start']
    tiles = list(data['tiles']['balances'])
    settings = config['budget']
    complete = (start['source'] == 'bank' and start['account'] == settings['account']
                and Counter((t['label'], t['name']) for t in tiles)
                == Counter(settings.get('balances', {}).items()))
    add('Budget · Kontenauswahl', 'ok' if complete else 'warning',
        'Startkonto und angezeigte Konten stimmen mit den Einstellungen überein.' if complete
        else 'Prüfe das Startkonto und die Auswahl der angezeigten Konten.',
        'budget_accounts')
    zone = ZoneInfo(config.get('timezone', 'UTC'))
    tiles.insert(0, dict(name=start['account'], amount=start['balance'], as_of=start['date']))
    for i, tile in enumerate(tiles):
        matches = [a for (n, _), a in accounts.items() if n == tile['name']]
        area = 'Budget · ' + (f'Angezeigtes Konto {i}' if i else 'Kontostand zu Beginn')
        if (len(matches) != 1 or len(matches[0]['balances']) != 1 or not matches[0]['refreshed_at']
                or matches[0]['balances'][0]['currency'] != 'EUR'
                or (tile['name'] == start['account'] and start['source'] != 'bank')):
            add(area, 'unknown', 'Kein eindeutiger Kontostand in Euro mit Datum', 'budget_balance')
            continue
        day = datetime.fromisoformat(matches[0]['refreshed_at']).astimezone(zone).date()
        equal = cents(matches[0]['balances'][0]) == Decimal(str(tile['amount'])) and day.isoformat() == tile['as_of']
        add(area, 'ok' if equal else 'warning', 'Kontostand und Datum stimmen überein.' if equal
            else 'Kontostand oder Datum weicht ab.', 'budget_balance')


def spending(add, data, published, config):
    """Match the two separate Budget views. Never sum accounts and categories together."""
    settings = config['spending']
    rows = [r for group in published[1].values() for r in group]
    first = int(settings.get('since', min(int(r['booking_date'][:4]) for r in rows)))
    latest = max(r['booking_date'] for r in rows)
    years = data['spending']['years']
    period = list(range(first, int(latest[:4]) + 1))
    if not period or sorted(y['year'] for y in years) != period:
        add('Budget · Jahre', 'warning', 'Fehlende, doppelte oder unerwartete Jahre', 'budget_years')
    for section, label in [('account', 'Konto'), ('category', 'Kategorie')]:
        rules = settings[section]
        expected = {}
        selected = Counter()
        for rule in rules:
            name = rule.get('name') or rule['account']
            if name in expected:
                raise ValueError('Ambiguous spending row')
            exclude = re.compile(rule['exclude'], re.I) if rule.get('exclude') else None
            sums = expected[name] = Counter()
            for r in rows:
                if int(r['booking_date'][:4]) < first:
                    continue
                if section == 'account':
                    if (r['account'] != rule['account'] or (exclude and exclude.search(r['name'] or ''))
                            or (rule.get('category') and rule['category'] not in r['category'])):
                        continue
                elif not rule['path'] or r['category'][:len(rule['path'])] != rule['path']:
                    continue
                selected[id(r)] += 1
                sums[r['booking_date'][:7]] -= cents(r)
        # One funding debit in an account view is not another category expense.
        conflicts = sum(n > 1 for n in selected.values())
        if section == 'category':
            conflicts += sum(bool(selected[id(r)]) and r['category'][:1] == ['Umbuchungen'] for r in rows)
        if conflicts:
            add('Budget · ' + label, 'warning',
                f"{quantity(conflicts, 'Auffälligkeit', 'Auffälligkeiten')} bei den Ausgaben · "
                'Doppelt gezählte Buchungen oder Umbuchungen',
                'budget_double_count')
        if not rules or not selected:
            add('Budget · ' + label, 'unknown', 'Keine vergleichbaren Zuordnungen', 'budget_scope')
        differences = 0
        for year in years:
            months = [f"{year['year']}-{m:02d}" for m in range(1, 13)]
            if year['months'] != months or year['as_of'] != latest:
                differences += 1
            def values(sums):
                return {m: sums[m] for m in months}
            def matches(item, sums):
                return ({m: Decimal(str(v)) for m, v in item['months'].items()} == sums
                        and Decimal(str(item['sum'])) == sum(sums.values()))
            # Budget omits rows with twelve zero months.
            remaining = {n: values(s) for n, s in expected.items() if any(s[m] for m in months)}
            for item in year['accounts' if section == 'account' else 'categories']:
                sums = remaining.pop(item['name'], None)
                if sums is None or not matches(item, sums):
                    differences += 1
            differences += len(remaining)
            if section == 'category':
                total = {m: sum(s[m] for s in expected.values()) for m in months}
                if not matches(year['total'], total):
                    differences += 1
        add('Budget · ' + label, 'warning' if differences else 'ok' if selected else 'unknown',
            f"{quantity(differences, 'Abweichung', 'Abweichungen')} bei Monatswerten, Jahressummen oder Aufbau",
            'budget_spending')


def paypal(add, snapshot, published):
    """Verify the published graph against the entire observation window, including unpublished rows.

    A matched payment is verified by its own links. Equal payments of one day do not disturb each other.
    """
    import ledger
    accounts, groups = published
    wallet, = [k for k, a in accounts.items() if a.get('type') == 'PayPal' and 'Gelöscht' not in a['group']]
    rows = [r for group in groups.values() for r in group]
    archived = ledger.paypal_archive(snapshot, rows)
    rows = [r for r in rows if id(r) not in archived]
    purchases, fundings = defaultdict(list), defaultdict(list)
    for r in rows:
        if r.get('paypal_payment'):
            purchases[r['paypal_payment']].append(r)
        elif r.get('paypal_event') and (r['account'], r['account_number']) == wallet:
            fundings[r['paypal_event']].append(r)
    events = list(ledger.paypal_candidates(snapshot, rows, wallet, ledger.published_debits(rows, wallet)))
    ids = Counter(p.get('id') for p, *_ in events)
    amounts = Counter((p['day'], p['currency'], v) for p, v, *_ in events)
    booked = Counter(booking(r) for r in rows if (r['account'], r['account_number']) == wallet)
    claimed = set()
    unresolved = refunds = invalid = 0
    for p, value, debit, status in events:
        if p.get('credit'):
            refunds += 1
            continue
        key = p.get('id')
        linked = purchases.get(key, [])
        payment = (p['day'], p['currency'], value)
        if (status == 'unmatched' and ids[key] == amounts[payment] == len(linked) == 1
                and linked[0].get('paypal_status') == 'unmatched'
                and booking(linked[0]) == (*payment, True)
                and not linked[0].get('source_conflict')):
            transfers = [r for r in groups[wallet] if booking(r)[:3] == (p['day'], p['currency'], -value)
                         and r.get('booking_text') == 'Transfer' and not r.get('source_conflict')]
            if len(transfers) == 1 and transfers[0].get('paypal_status') == 'unmatched':
                continue
        if (status != 'matched' or ids[key] != 1 or len(linked) != 1
                or linked[0].get('paypal_status') != 'matched'):
            unresolved += 1
            continue
        purchase, = linked
        transfers = fundings[key]
        inflow = p['day'], p['currency'], -value
        legs = [debit, *transfers]
        # With a wallet transfer the debit points to that transfer, otherwise to the purchase.
        opposite = transfers[0] if transfers else purchase
        if (booking(purchase) != (*payment, True) or purchase.get('booking_text') not in ('Payment', 'Purchase')
                or (purchase['account'], purchase['account_number']) != wallet
                or purchase['category'][:1] == ['Umbuchungen']
                or len(transfers) > 1 or any(booking(r) != (*inflow, True)
                                             or r.get('booking_text') != 'Transfer' for r in transfers)
                # A booking beyond the known payments and credits would count twice.
                or booked[*payment, True] > amounts[payment]
                or booked[*inflow, True] > amounts[payment] + amounts[inflow]
                or any(r.get('paypal_status') != 'matched' or r['category'] != ['Umbuchungen']
                       or id(r) in claimed for r in legs)
                or any(r.get('source_conflict') for r in [purchase, *transfers])
                or debit.get('paypal_event') != key or debit.get('pair_key') != ledger.identity(opposite)
                or any(r.get('pair_key') != ledger.identity(debit) for r in [purchase, *transfers])):
            unresolved += 1
            invalid += 1
            continue
        claimed.update(map(id, legs))
    orphaned = sum(r.get('paypal_status') == 'matched' and not r.get('paypal_payment')
                   and id(r) not in claimed for r in rows)
    extras = sum(len(v) for k, v in purchases.items() if k not in ids)
    add('PayPal · Abbuchungen', 'warning' if unresolved else 'ok',
        f'Zahlungen mit ungeklärter Finanzierung · {unresolved} von {len(events) - refunds}',
        'paypal_funding')
    add('PayPal · Gegenbuchungen', 'warning' if invalid or orphaned or extras else 'ok',
        f"{quantity(invalid, 'fehlerhafte Zuordnung', 'fehlerhafte Zuordnungen')} · "
        f"{quantity(orphaned, 'Gegenbuchung', 'Gegenbuchungen')} ohne bestätigte Zuordnung · "
        f"{quantity(extras, 'Buchung', 'Buchungen')} mit PayPal-Bezug ohne Eintrag in den PayPal-Daten",
        'paypal_legs')
    if refunds:
        add('PayPal · Gutschriften', 'unknown',
            f"{quantity(refunds, 'Gutschrift', 'Gutschriften')} gesondert prüfen", 'paypal_refunds')
    return dict(payments=len(events) - refunds, unresolved=unresolved, refunds=refunds,
                invalid_links=invalid, orphaned_legs=orphaned, extra_payments=extras)


def source_windows(config, attempt):
    """Read only the writer's local data files. Never import collector settings or run commands."""
    import historical_evidence
    windows = defaultdict(list)
    snapshots = defaultdict(list)

    def load(path):
        return json.loads(read(path, {}, 'window'), parse_float=Decimal)

    def card(path):
        data = load(path)
        a = data['account']
        if not a['number'] or any((r['account'], r['account_number']) != (a['name'], a['number'])
                                  for r in data['transactions']):
            raise ValueError('Inconsistent account')
        windows[a['number']].append(dict(name=a['name'], bic=a['bank_code'], at=a['refreshed_at'],
            method='FinTS' if path.parent.name == 'miles' else 'Portal',
            # The card reader requests local calendar days. Its first one can be a day later in UTC.
            balances=balances(a), rows=data['transactions'], rolling=88 if path.parent.name == 'miles' else None,
            issuer=path.parent.name))

    def fints(number, settings, accounts):
        if not re.fullmatch('[A-Za-z0-9]+', number):
            raise ValueError('Invalid account file')
        a, = [a for a in accounts if a.get('iban') == number]
        balance = a['balance']
        rows = []
        for line in read(store / (number + '.jsonl'), {}, 'window').split('\n'):
            if not line.strip():
                continue
            row = json.loads(line, parse_float=Decimal)
            raw = row['raw']
            day = (raw.get('entry_date') or raw.get('BookingDate.Date') or row['booking_date'])[:10]
            if raw.get('Status.Code', 'BOOK') != 'BOOK':
                raise ValueError('Unexpected FinTS status')
            if day >= settings['since']:
                name, purpose = raw.get('applicant_name'), raw.get('purpose')
                rows.append(dict(booking_date=day, currency=raw.get('currency') or 'EUR', id=row['id'],
                                 name=name, purpose=purpose,
                                 end_to_end_reference=raw.get('end_to_end_reference'),
                                 counterparty_account=raw.get('applicant_iban'),
                                 amount=row['amount'], booked=True))
                if (settings.get('kind') == 'Kreditkarte' and not name and purpose
                        and not any(value for k, value in raw.items() if '.Ultimate' in k and k.endswith('.Party.Name'))
                        and raw.get('EntryDetails.TransactionDetails.RemittanceInformation.Unstructured',
                                    purpose) == purpose):
                    rows[-1]['card_fields'] = historical_evidence.card_fields(purpose.strip())
        windows[number].append(dict(name=settings['name'], bic=a.get('bic'), at=balance['fetched_at'], configured=True,
            since=settings['since'], method='FinTS', balances=balances(dict(balances=[balance])), rows=rows))

    def ais(path, bic, issuer):
        data = load(path)
        number = (data['account'].get('account_id') or {}).get('iban')
        if not number:
            return  # The writer cannot bind it either.
        if datetime.fromisoformat(data['fetched_at']).tzinfo is None:
            raise ValueError('Missing AIS timezone')
        window = dict(bic=bic, at=data['fetched_at'], method='PSD2', rolling=89, issuer=issuer)
        snapshots[number, bic].append(window)
        try:
            window.update(contents(data, number, issuer))
        except (ValueError, KeyError, TypeError, ArithmeticError):
            # The writer skips the account too and keeps its last publication.
            window['skipped'] = True

    def contents(data, number, issuer):
        rows = []
        # Like the writer: Trade Republic supplies booked rows only. Elsewhere cancelled and
        # rejected transactions are not bookings, and any other unexpected state is refused.
        booked_only = issuer == 'Trade Republic'
        entries = [t for t in data['transactions']
                   if (t['status'] == 'BOOK' if booked_only else t['status'] not in ('CNCL', 'RJCT'))]
        counts = Counter(t.get('entry_reference') for t in entries)
        for t in entries:
            side = t['credit_debit_indicator']
            if t['status'] not in ('BOOK', 'PDNG') or side not in ('DBIT', 'CRDT'):
                raise ValueError('Unexpected AIS status')
            if not booked_only and not t['entry_reference']:
                raise ValueError('Missing booking reference')
            value = t['transaction_amount']
            party = t.get('creditor' if side == 'DBIT' else 'debtor') or {}
            rows.append(dict(booking_date=date.fromisoformat(t['booking_date']).isoformat(), currency=value['currency'],
                name=party.get('name'), account_number=number,
                value_date=t.get('value_date') if counts[t.get('entry_reference')] == 1 else None,
                id='ais:' + t['entry_reference'] if t.get('entry_reference') else None,
                purpose=' '.join(t.get('remittance_information') or []),
                counterparty_account=(t.get('creditor_account' if side == 'DBIT' else 'debtor_account') or {}).get('iban'),
                end_to_end_reference=t.get('end_to_end_reference'),
                amount=abs(amount(value)) * (-1 if side == 'DBIT' else 1), booked=t['status'] == 'BOOK'))
        closing = [b['balance_amount'] for b in data['balances']['balances'] if b['balance_type'] == 'CLBD']
        available = [b['balance_amount'] for b in data['balances']['balances']
                     if b.get('name') == 'Balance of type "AVAILABLE"' and b['balance_amount']['currency'] == 'EUR']
        if len(available) != 1 if booked_only else not closing:
            raise ValueError('Missing balance')
        return dict(available=balances(dict(balances=available)), balances=balances(dict(balances=closing)), rows=rows)

    store = Path(config['store'])
    for folder in ('miles', 'amazon', 'amex', 'schwaebisch', 'sutor', 'advanzia', 'raisin'):
        path = store / folder / 'window.json'
        if path.exists():
            attempt('Bankabruf (Karte oder Online-Portal)', lambda: card(path))
    if config.get('fints'):
        accounts = attempt('Kontostände (FinTS)', lambda: load(store / 'accounts.json'))
        for number, settings in config['fints'].items():
            attempt('Umsätze (FinTS)', lambda: fints(number, settings, accounts or []))
    # Same issuer bindings as the writer. Do not read session or credential files.
    for issuer, bic in [('DKB', 'BYLADEM1001'), ('FYRST', 'PBNKDEFF'), ('Trade Republic', 'TRBKDEBB')]:
        for path in Path(config['ais']).glob(issuer + '-*.json'):
            attempt('Bankabruf (PSD2)', lambda: ais(path, bic, issuer))
    # A renewed consent leaves the previous snapshot behind. Like the writer, use the newest one.
    for (number, _), found in snapshots.items():
        latest = max(datetime.fromisoformat(w['at']) for w in found)
        windows[number].extend(w for w in found if datetime.fromisoformat(w['at']) == latest)
    return windows


def freshness(stamp, maximum, now):
    if not stamp or not maximum or not 0 < maximum < float('inf'):
        return 'unknown'
    age = (now - datetime.fromisoformat(stamp)).total_seconds() / 3600
    return 'ok' if 0 <= age <= maximum else 'warning'


def age_detail(status, stamp, maximum, now):
    if status == 'unknown':
        if not stamp:
            return 'Zeitangabe fehlt'
        return 'Keine Altersgrenze festgelegt' if maximum is None else 'Ungültige Altersgrenze'
    if status == 'ok':
        return 'Aktuell'
    if datetime.fromisoformat(stamp) > now:
        return 'Zeitangabe liegt in der Zukunft'
    if maximum >= 24 and maximum % 24 == 0:
        return f"Veraltet · älter als {quantity(int(maximum // 24), 'Tag', 'Tage')}"
    hours = format(maximum, 'g').replace('.', ',')
    return f"Veraltet · älter als {hours} {'Stunde' if maximum == 1 else 'Stunden'}"


def identity_gaps(direct, other, issuer=None):
    """Count monetary overlaps without independently identifiable counterparts."""
    import historical_evidence
    import ledger

    def normalized(value):
        return ' '.join(str(value or '').casefold().split())

    def identifier(value):
        text = str(value or '').strip()
        folded = re.sub(r'[^a-z0-9]', '', text.casefold())
        if folded in ('', 'notprovided', 'notavailable', 'none', 'null', 'unknown',
                      'nonref', 'noref', 'na', 'nichtangegeben', 'nichtvorhanden') or not folded.strip('0'):
            return ''
        return text

    def index(rows):
        groups = defaultdict(list)
        counts = Counter()
        for row in rows:
            key = booking(row)
            uid = identifier(row.get('id'))
            # An AIS prefix alone provides no evidence about the entry.
            if uid.startswith('ais:') and not identifier(uid[4:]):
                uid = ''
            if uid:
                uid = (type(row['id']), uid)
            ref = identifier(row.get('end_to_end_reference'))
            if uid:
                counts['id', uid] += 1
            if ref:
                counts['ref', ref] += 1
            groups[key].append((uid, ref, normalized(row.get('counterparty_account')),
                                normalized(row.get('name')), normalized(row.get('purpose')), row))
        return groups, counts

    left, direct_counts = index(direct)
    right, other_counts = index(other)

    def unique(field, value):
        return value and direct_counts[field, value] == other_counts[field, value] == 1

    def score(a, b):
        uid, ref, account, name, purpose, row = a
        if any(x and y and x != y for x, y in ((ref, b[1]), (account, b[2]))):
            return 0
        if uid == b[0] and unique('id', uid):
            return 3
        if ref == b[1] and unique('ref', ref):
            return 2
        fields = [(x, y) for x, y in ((name, b[3]), (purpose, b[4])) if x and y]
        if fields and all(x == y for x, y in fields):
            return 1
        # Compare the alternative as a pair, keeping the original unsplit evidence.
        split = row.get('card_fields')
        return int(bool(split and b[3]) and tuple(map(normalized, split)) == b[3:5])

    gaps = 0
    for key in left.keys() & right.keys():
        a, b = left[key], right[key]
        unresolved = min(len(a), len(b))
        if issuer in ('DKB', 'raisin') and key[-1]:
            imported = [x[-1] for x in b]
            links = historical_evidence.formatted_links(
                imported, [x[-1] for x in a], issuer, ledger.usable_reference)
            if links is None or any(row.get('source_conflict') for row in imported):
                gaps += unresolved
                continue
            if links:
                continue
        for rank in (3, 2, 1):
            if not unresolved:
                break
            candidates = [(i, j) for i, x in enumerate(a) for j, y in enumerate(b)
                          if score(x, y) == rank]
            first = Counter(i for i, j in candidates)
            second = Counter(j for i, j in candidates)
            pairs = [(i, j) for i, j in candidates if first[i] == second[j] == 1]
            if pairs:
                used_a, used_b = map(set, zip(*pairs))
                a = [x for i, x in enumerate(a) if i not in used_a]
                b = [x for j, x in enumerate(b) if j not in used_b]
                unresolved -= len(pairs)
        gaps += unresolved
    return gaps


def coverage(add, label, key, published, maximum, monthly, now, windows, snapshot, wallet):
    from category_filters import closing_summary
    a = published[0][key]
    direct = a.get('direct') or {}
    method = direct.get('method')
    if method not in ('FinTS', 'PSD2', 'Portal'):
        method = None
    caps = sorted(set(direct.get('capabilities', [])) & {
        'balance', 'available', 'bookings', 'pending', 'payments', 'expected_balance', 'holdings', 'documents'})
    evidence = dict(method=method, capabilities=caps)
    def check(code, status, detail):
        add(label + ' · Bankabruf', status, detail, code)

    stamp = direct.get('at')
    if snapshot and 'cash_eur' in snapshot and not os.getenv('BANK_SCHEDULE'):
        maximum = monthly * 24
    status = freshness(stamp, maximum, now) if method else 'unknown'
    channel = 'Online-Portal' if method == 'Portal' else method
    check('direct_age', status, f'Letzter Bankabruf ({channel}) · ' + age_detail(status, stamp, maximum, now)
          if method else 'Die Herkunft der Bankdaten ist unklar.')
    status = freshness(a.get('refreshed_at'), maximum, now)
    check('balance_age', status, 'Kontostand in Bank Sinatra · ' + age_detail(status, a.get('refreshed_at'), maximum, now))
    if a.get('type') == 'PayPal':
        if not wallet or wallet['as_of'] != stamp or not wallet['balances']:
            check('wallet_window', 'unknown', 'Zahlungsdaten oder voraussichtlicher Kontostand fehlen '
                  'oder der Abrufzeitpunkt weicht ab.')
        return evidence
    if a['portfolio']:
        if not snapshot or not snapshot['positions']:
            check('holdings_missing', 'unknown', 'Keine eindeutige Wertpapierliste der Depotbank zum Vergleich verfügbar')
            return evidence
        status = freshness(snapshot['as_of'], maximum, now)
        check('holdings_age', status, 'Depotbestand · ' + age_detail(status, snapshot['as_of'], maximum, now))
        lots = snapshot['positions']
        dates = [date.fromisoformat(r['quote_date']) for r in lots]
        # Portals record local calendar days. Shortly after midnight they are ahead of UTC.
        today = now.astimezone().date()
        if any(not 0 <= (today - day).days <= monthly for day in dates):
            details = []
            if max(dates) > today:
                details.append('Mindestens ein Kursdatum liegt in der Zukunft.')
            if (today - min(dates)).days > monthly:
                details.append(f"Mindestens ein Kurs ist älter als {quantity(monthly, 'Tag', 'Tage')}.")
            check('quote_age', 'warning', ' '.join(details))
        total = sum(Decimal(str(r['value'])) for r in lots).quantize(Decimal('.01'), ROUND_HALF_UP)
        priced = all(r['currency'] == r['value_currency'] == 'EUR' and
            date.fromisoformat(r['quote_date']) <= datetime.fromisoformat(snapshot['as_of']).astimezone().date() and
            (Decimal(str(r['price'])) * Decimal(str(r['quantity']))).quantize(Decimal('.01'), ROUND_HALF_UP)
            == Decimal(str(r['value'])).quantize(Decimal('.01'), ROUND_HALF_UP) for r in lots)
        comparable = datetime.fromisoformat(a['refreshed_at']) == datetime.fromisoformat(snapshot['as_of'])
        match = priced and (not comparable or balances(a) == Counter([('EUR', total)]))
        check('holdings_value', 'ok' if match else 'warning',
              'Bewertung der Depotpositionen ist stimmig.' if match else 'Prüfe Kurse, Kursdatum, Währung und Depotwert.')
        if not all(r.get('isin') for r in lots) or len({r.get('isin') for r in lots}) != len(lots):
            check('holdings_identity', 'unknown', 'Wertpapierkennung fehlt oder ist mehrdeutig.')
        return evidence
    if method in (None, 'PSD2') and any(w.get('skipped') and w['bic'] == a.get('bank_code')
                                        for w in windows.get(key[1], [])):
        check('direct_skipped', 'warning', 'Der letzte Bankabruf ist nicht auswertbar. '
              'Bank Sinatra zeigt den Stand davor.')
        return evidence
    candidates = [w for w in windows.get(key[1], []) if key[1] and w['method'] == method
                  and w.get('name', key[0]) == key[0]
                  and (w['bic'] == a.get('bank_code') or w.get('configured') and not (w['bic'] and a.get('bank_code')))]
    if len(candidates) != 1:
        check('direct_identity', 'unknown', 'Dem Konto lässt sich kein Bankabruf eindeutig zuordnen.')
        return evidence
    source, = candidates
    if (not stamp or datetime.fromisoformat(source['at']).replace(microsecond=0)
            != datetime.fromisoformat(stamp).replace(microsecond=0)):
        check('direct_version', 'warning', 'Der Abrufzeitpunkt in Bank Sinatra fehlt oder weicht von den Bankdaten ab.')
    # An import can be newer than the direct read. It then supplies the balance and later bookings.
    read_at = datetime.fromisoformat(source['at'])
    imported = bool(a.get('refreshed_at')) and datetime.fromisoformat(a['refreshed_at']) > read_at
    if 'available' in caps:
        same = bool(source.get('available')) and source['available'] == Counter([('EUR', a.get('available'))])
        check('direct_available', 'ok' if same else 'warning',
              'Verfügbarer Betrag stimmt überein.' if same else 'Verfügbarer Betrag fehlt oder weicht ab.')
    elif 'balance' in caps and source['balances']:
        same = source['balances'] == balances(a)
        check('direct_balance', 'ok' if same or imported else 'warning',
              'Kontostand und Währung stimmen überein.' if same else
              'Der Kontostand stammt aus einem neueren Import.' if imported else 'Kontostand oder Währung weicht ab.')
    else:
        check('direct_balance', 'unknown', 'Kein vergleichbarer Kontostand im Bankabruf')
    # A feed without pending entries can neither confirm nor refute an imported one.
    # Pending entries come from the newest source.
    direct_rows = [r for r in source['rows'] if r['booked'] or 'pending' in caps]
    observed = Counter(map(booking, direct_rows))
    days = [date.fromisoformat(k[0]) for k in observed if k[-1]]
    if 'bookings' not in caps:
        check('direct_bookings', 'unknown', 'Der Abruf enthält keine Umsatzdaten.')
        return evidence
    # A requested range is known for AIS and the FinTS card. Else compare the observed span.
    # The day of the read stays open if an import could have added later bookings.
    end = read_at.date() - timedelta(days=int(imported))
    if source.get('rolling'):
        start = read_at.date() - timedelta(days=source['rolling'])
    elif days:
        start, end = min(days), min(max(days), end)
    if not days:
        if source.get('since'):
            start = date.fromisoformat(source['since'])
        if source.get('rolling') or source.get('since'):
            if any(r['booked'] and start <= date.fromisoformat(r['booking_date']) <= end
                   for r in published[1][key] if not closing_summary(r)):
                check('direct_window_gap', 'warning', 'Der Bankabruf enthält keine Buchungen für den Zeitraum.')
        if not imported and observed - Counter(map(booking, published[1][key])):
            check('direct_published', 'warning', 'Vorgemerkte Umsätze fehlen in Bank Sinatra.')
        return evidence
    evidence['observed_days_span'] = (max(days) - min(days)).days + 1
    evidence['window'] = 'rolling_90d' if source.get('rolling') else 'observed'
    rows = [r for r in published[1][key] if not closing_summary(r)]
    expected = Counter(map(booking, rows))
    missing, extra = expected - observed, observed - expected
    if imported:
        # It can also have settled an entry that was still pending in the direct read.
        missing -= Counter((*k[:-1], True) for k in observed.elements() if not k[-1])
    inside = sum(n for k, n in missing.items() if k[-1] and start <= date.fromisoformat(k[0]) <= end)
    pending = sum(n for k, n in missing.items() if not k[-1])
    unclear = identity_gaps(direct_rows, rows, source.get('issuer'))
    evidence['published'] = dict(outside_direct=missing.total(), only_direct=extra.total(),
                                 missing_in_window=inside, missing_pending=pending, identity_unverified=unclear)
    comparable = 'pending' in caps and not imported
    unmatched = pending if comparable else 0
    only_direct = sum(n for k, n in extra.items() if k[-1] or comparable)
    status = 'warning' if only_direct or inside or unmatched else 'ok'
    check('direct_published', status,
          f'Im Abrufzeitraum fehlen {inside} gebuchte und {unmatched} vorgemerkte Umsätze im Bankabruf · '
          f'{only_direct} nur im Bankabruf')
    return evidence


def read(path, metadata, key, local=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Expected regular file')
        if key == 'audit':
            verify(info, local)
        metadata[key] = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
        return stream.read().decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local', action='store_true', help='Offline owner-only report (0600)')
    for key in ('export', 'output'):
        parser.add_argument('--' + key, type=Path, required=True)
    for key in ('budget', 'budget-config', 'lock', 'writer-config'):
        parser.add_argument('--' + key, type=Path)
    parser.add_argument('--max-age-hours', type=float, help='Daily feed and generated report age limit')
    parser.add_argument('--quote-max-age-days', type=int, default=45, help='Quote limit')
    parser.add_argument('--holdings', type=Path, action='append', default=[])
    args = parser.parse_args()
    if not args.local and not all((args.lock, args.writer_config, args.budget, args.budget_config)):
        parser.error('Fleet mode requires --lock, --writer-config, --budget and --budget-config')
    if bool(args.budget) != bool(args.budget_config):
        parser.error('Supply --budget and --budget-config together')
    if args.quote_max_age_days <= 0:
        parser.error('Expected a positive quote age limit')
    destination = args.output.resolve()
    inputs = [args.lock, args.writer_config, args.budget, args.budget_config, *args.holdings]
    if (any(destination == p.resolve() for p in inputs if p)
            or destination.parent == args.export.resolve() and
            (destination.name == ACCOUNTS or YEAR.fullmatch(destination.name))):
        parser.error('Report and input files must be separate')
    checks, modified = [], {}

    def add(area, status, detail, code='comparison', *, scope='active'):
        informational = scope == 'not_applicable'
        checks.append(dict(area=area, status=status, detail=detail, code=code, scope=scope,
                           blocking=status != 'ok' and not informational))

    def attempt(area, action):
        try:
            return action()
        except INPUT_ERRORS as error:
            if isinstance(error, FileNotFoundError):
                detail = 'Eine benötigte Datei oder ein Ordner fehlt.'
            elif isinstance(error, PermissionError):
                detail = 'Kein Zugriff auf die benötigten Daten'
            elif isinstance(error, (json.JSONDecodeError, tomllib.TOMLDecodeError, UnicodeDecodeError)):
                detail = 'Das Dateiformat konnte nicht gelesen werden.'
            else:
                detail = 'Daten fehlen oder konnten nicht ausgewertet werden.'
            add(area, 'unknown', detail, 'input_error')

    def load_export():
        return parse({p.name: read(p, modified, p.name) for p in args.export.iterdir()
                      if p.name == ACCOUNTS or YEAR.fullmatch(p.name)})

    def load(path, key):
        data = json.loads(read(path, modified, key, args.local), parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError('Expected JSON object')
        return data

    budget = config = wallet = None
    windows = {}
    with ExitStack() as stack:
        if args.lock:
            lock = stack.enter_context(args.lock.open('rb'))
            fcntl.flock(lock, fcntl.LOCK_SH)
        published = attempt('Bank Sinatra', load_export)
        if args.budget:
            budget = attempt('Budget', lambda: load(args.budget, 'budget'))
            config = attempt('Budget-Einstellungen', lambda: tomllib.loads(read(args.budget_config, modified, 'config')))
        if args.writer_config:
            writer = attempt('Einstellungen für den Bankabruf', lambda: load(args.writer_config, 'writer_config')) or {}
            windows = attempt('Daten aus dem Bankabruf', lambda: source_windows(writer, attempt)) or {}
            if writer.get('paypal'):
                wallet = attempt('PayPal', lambda: load(Path(writer['paypal']), 'paypal'))
    snapshots = {}
    def holdings(path, index):
        for item in json.loads(read(path, modified, f'holdings-{index}')):
            if item['account'] in snapshots:
                snapshots[item['account']] = None
                raise ValueError('Ambiguous holdings')
            snapshots[item['account']] = item
    for i, path in enumerate(args.holdings):
        attempt('Depotabruf', lambda: holdings(path, i))
    now = datetime.now(timezone.utc)
    schedule = {}
    if os.getenv('BANK_SCHEDULE'):
        schedule = attempt('Abrufplan', lambda: json.loads(Path(os.environ['BANK_SCHEDULE']).read_bytes())) or {}
    monthly = args.quote_max_age_days
    after = published[0] if published else {}
    keys = sorted(after, key=lambda k: (str(k[0]), str(k[1])))
    labels = {key: f'Konto {i}' for i, key in enumerate(keys, 1)}
    active = {k for k, a in after.items() if 'Gelöscht' not in a['group']}
    names = Counter(k[0] for k in keys)
    accounts = []
    if not active:
        add('Bankabruf · Konten', 'unknown', 'Keine aktiven Konten gefunden', 'active_missing')
    for key in keys:
        if key not in active:
            continue
        label = labels[key]
        start = len(checks)
        evidence = {}
        if names[key[0]] != 1:
            add(label, 'unknown', 'Kontoname mehrdeutig', 'account_ambiguous')
        snapshot = snapshots.get(key[0]) if names[key[0]] == 1 else None
        plan = schedule.get(key[0], {}) if names[key[0]] == 1 else {}
        maximum = plan.get('hours', args.max_age_hours)
        if plan.get('required_since'):
            maximum = (now - datetime.fromisoformat(plan['required_since'])).total_seconds()/3600
        evidence = attempt(label, lambda: coverage(add, label, key, published, maximum, monthly, now,
                                                   windows, snapshot, wallet)) or {}
        reasons = sorted({c['code'] for c in checks[start:] if c['blocking']})
        accounts.append(dict(account=label, reasons=reasons, **evidence))
    funding = None
    if published and wallet:
        funding = attempt('PayPal · Abbuchungen', lambda: paypal(add, wallet, published))
    elif any(a.get('type') == 'PayPal' and 'Gelöscht' not in a['group'] for a in after.values()):
        add('PayPal · Abbuchungen', 'unknown', 'Zahlungsdaten fehlen', 'paypal_window')
    if published and budget and config:
        attempt('Budget · Kontostände', lambda: budget_balances(add, budget, published, config))
        attempt('Budget · Monatssummen', lambda: spending(add, budget, published, config))
    else:
        add('Budget', 'unknown', 'Kein vollständiger Budgetvergleich möglich', 'budget_missing')
    if 'budget' in modified:
        status = freshness(modified['budget'], args.max_age_hours, now)
        add('Budgetdaten', status, age_detail(status, modified['budget'], args.max_age_hours, now), 'budget_age')
    reasons = sorted({c['code'] for c in checks if c['blocking']})
    cutover = dict(ready=not reasons, decision='review' if reasons else 'ok', reasons=reasons)
    add('Gesamtergebnis', 'warning' if reasons else 'ok',
        'Es gibt Abweichungen oder offene Prüfungen.' if reasons else 'Alle Prüfungen bestanden.', 'cutover')
    report = dict(generated_at=now.isoformat(), modified=modified, checks=checks,
                  coverage=accounts, paypal=funding, cutover=cutover)
    publish(args.output, (json.dumps(report, ensure_ascii=False) + '\n').encode(), local=args.local)


if __name__ == '__main__':
    if sys.flags.isolated:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
