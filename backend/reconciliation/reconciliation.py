"""Read-only comparison of the MoneyMoney export, shared ledger and Budget page."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import fcntl
import glob
import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from contextlib import ExitStack, contextmanager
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


@contextmanager
def reference_lock(path, mode):
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, mode)
        yield
    finally:
        os.close(directory)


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


def valuation(snapshot, entries, before, after):
    if not snapshot or not entries or len(before) != 1 or len(after) != 1:
        return None
    current = snapshot['positions']
    def lots(items):
        return Counter((r.get('isin'), Decimal(str(r['quantity']))) for r in items)
    if lots(entries) != lots(current) or not all(r.get('isin') for r in entries):
        return None
    def priced(items, currency, value, value_currency, expected):
        total = Decimal(0)
        for row in items:
            if row[currency] != 'EUR' or row[value_currency] != 'EUR':
                return False
            v = Decimal(str(row['price'])) * Decimal(str(row['quantity']))
            recorded = Decimal(str(row[value]))
            # MoneyMoney retains sub-cent precision on individual lots.
            if v.quantize(Decimal('0.01'), ROUND_HALF_UP) != recorded.quantize(Decimal('0.01'), ROUND_HALF_UP):
                return False
            total += recorded
        return expected == Counter([('EUR', total.quantize(Decimal('0.01'), ROUND_HALF_UP))])
    if not (priced(entries, 'currencyOfPrice', 'amount', 'currencyOfAmount', before)
            and priced(current, 'currency', 'value', 'value_currency', after)):
        return None
    old = {date.fromisoformat(r['tradeTimestamp'][:10]) for r in entries}
    new = {date.fromisoformat(r['quote_date']) for r in current}
    return ('Beide Depotwerte anhand der Kurse nachgerechnet · ' +
            ('unterschiedliche Kurstage' if old != new else 'gleiche Kurstage'))


def compare(record, original, published, positions, snapshots, labels):
    before, old = original
    after, new = published
    names = Counter(name for name, number in before.keys() | after.keys())
    for key, label in labels.items():
        historical = all('Gelöscht' in accounts[key]['group'] for accounts in (before, after) if key in accounts)
        name = f'Archiv · {label}' if historical else label

        def add(area, status, detail, code='reference_comparison'):
            record(area, status, detail, code, scope='historical' if historical else 'active')

        if key not in before or key not in after:
            add(name, 'warning', 'Nur in Bank Sinatra' if key in after else 'Nur in den Vergleichsdaten', 'reference_account')
            continue
        a, b = before[key], after[key]
        left, right = balances(a), balances(b)
        state = 'warning' if left != right else 'ok' if left else 'unknown'
        detail = ('Bank Sinatra und die Vergleichsdaten stimmen überein.' if state == 'ok'
                  else 'Kontostand fehlt' if not left and not right else 'Betrag oder Währung weicht ab.')
        if state == 'warning' and left.total() == right.total() == 1:
            (currency, start), = left
            (other, end), = right
            def booked_sum(rows):
                return sum(amount(r) for r in rows if r['booked'] and r['currency'] == currency)
            if currency == other and booked_sum(new[key]) - booked_sum(old[key]) == end - start:
                detail = 'Gebuchte Umsätze erklären die Abweichung.'
        entries = [r for r in positions if r['accountUuid'] == a.get('uuid')] if a['portfolio'] else []
        reason = valuation(snapshots.get(a['name']), entries, left, right) if left != right else None
        add(name + ' · Kontostand', state, reason or detail, 'reference_balance')
        x, y = a['refreshed_at'], b['refreshed_at']
        state = 'unknown' if not x or not y else 'warning' if datetime.fromisoformat(y) < datetime.fromisoformat(x) else 'ok'
        add(name + ' · Datenstand', state, {'ok': 'Mindestens so aktuell wie die Vergleichsdaten',
            'warning': 'Älter als die Vergleichsdaten', 'unknown': 'Zeitangabe fehlt'}[state], 'reference_time')
        if a['portfolio'] or b['portfolio']:
            totals = Counter()
            for r in entries:
                totals[r['currencyOfAmount']] += Decimal(str(r['amount']))
            expected_values = Counter((c, v.quantize(Decimal('0.01'), ROUND_HALF_UP)) for c, v in totals.items())
            if a['portfolio'] != b['portfolio']:
                add(name + ' · Depot', 'warning', 'Nur eine Seite führt das Konto als Depot.')
            elif entries:
                equal = expected_values == right
                positions_label = quantity(len(entries), 'Position', 'Positionen')
                add(name + ' · Depot', 'ok' if equal or reason else 'warning',
                    f'{positions_label} in den Vergleichsdaten · ' +
                    (('Summe entspricht dem Depotwert' if equal else 'Beide Depotwerte nachgerechnet')
                     if equal or reason else 'Summe weicht vom Depotwert ab'))
                snapshot = snapshots.get(a['name'])
                if snapshot and names[a['name']] == 1:
                    positions_now = snapshot['positions']
                    if all(r.get('isin') for r in entries):
                        def lots(items):
                            return Counter((r['isin'], Decimal(str(r['quantity']))) for r in items)
                        match = lots(positions_now) == lots(entries)
                        fields = 'ISIN und Stückzahlen'
                    else:
                        def named(items):
                            return Counter((r['name'], Decimal(str(r['quantity']))) for r in items)
                        match = (len({r['name'] for r in entries}) == len(entries)
                                 and named(positions_now) == named(entries)
                                 and all(not r.get('isin') or any(p['name'] == r['name'] and p['isin'] == r['isin']
                                         for p in positions_now) for r in entries))
                        fields = 'Wertpapiernamen und Stückzahlen (ISIN in den Vergleichsdaten unvollständig)'
                    add(name + ' · Wertpapiere', 'ok' if match else 'warning',
                        f'{positions_label} · ' +
                        fields + (' identisch' if match else ' nicht eindeutig oder abweichend'))
                else:
                    add(name + ' · Wertpapiere', 'unknown', 'Kein Vergleich mit den Beständen der Depotbank möglich')
            else:
                empty = historical and left and left == right and all(v == 0 for c, v in left)
                add(name + ' · Depot', 'unknown', 'Die Vergleichsdaten enthalten keine einzelnen Wertpapiere.',
                    'archived_zero_portfolio' if empty else 'reference_comparison')
        source, target = old[key], new[key]
        expected, actual = Counter(map(booking, source)), Counter(map(booking, target))
        missing, extra = expected - actual, actual - expected
        def describe(delta):
            pending = sum(n for k, n in delta.items() if not k[-1])
            return f'{delta.total() - pending} gebucht, {pending} vorgemerkt'
        total = quantity(len(source), 'Umsatz', 'Umsätze')
        if missing or extra:
            detail = (f'{total} in den Vergleichsdaten · Nur dort ({describe(missing)}) · '
                      f'Nur in Bank Sinatra ({describe(extra)})')
        else:
            detail = (f'{total} · Buchungsdatum, Betrag, Währung und Status stimmen überein'
                      if source else 'Auf beiden Seiten gibt es keine Umsätze.')
        add(name + ' · Umsätze', 'warning' if missing or extra else 'ok', detail, 'reference_bookings')
        if not source and not target:
            record(name + ' · Kategorien', 'unknown', 'Nicht zutreffend · Auf beiden Seiten gibt es keine Umsätze',
                   'reference_categories', scope='not_applicable')
            continue
        # Compare only overlapping occurrences. A saved override retains the upstream category.
        def categorized(rows):
            return Counter((booking(r), tuple(r.get('original_category', r.get('paypal_original', r['category'])))) for r in rows)
        overlap = (expected & actual).total()
        changed = overlap - (categorized(source) & categorized(target)).total()
        overrides = sum(r.get('original_category', r.get('paypal_original', r['category'])) != r['category'] for r in target)
        add(name + ' · Kategorien', 'warning' if changed else 'ok' if overlap else 'unknown',
            f"{quantity(overlap, 'vergleichbarer Umsatz', 'vergleichbare Umsätze')} · "
            f"{quantity(changed, 'Abweichung', 'Abweichungen')} · "
            f"{quantity(overrides, 'Änderung', 'Änderungen')} in Bank Sinatra",
            'reference_categories')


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


def documents(add, reports, labels, active, reference, current, today, monthly):
    from ledger import account_key

    # Match the statement writer's binding against the current export, including archived names.
    names = Counter(a['name'] for a in current.values())
    ids = {key: account_key(a) for key, a in current.items()}
    occurrences = Counter(ids.values())
    cards = {a['name']: key for key, a in current.items()
             if a['name'] and names[a['name']] == 1 and 'Gelöscht' not in a['group']
             and a.get('currency') == 'EUR' and ids[key] and occurrences[ids[key]] == 1}
    known_names = Counter(name for name, number in labels)
    groups = defaultdict(list)
    for year in reports.values():
        for report in year:
            groups[report['account']].append(report)
    covered = set()
    for i, (name, entries) in enumerate(groups.items(), 1):
        key = cards.get(name)
        # A legacy name alone requires the same unique card in both exports.
        legacy = (key in reference and known_names[name] == 1 and 'Gelöscht' not in reference[key]['group']
                  and reference[key].get('currency') == 'EUR' and account_key(reference[key]) == ids[key])
        bound = [r for r in entries if key and not r.get('unbound')
                 and (r['account_key'] == ids[key] if 'account_key' in r else legacy)]
        unbound = len(entries) - len(bound)
        errors = sum(bool(r.get('error')) for r in entries)
        valid = [r for r in bound if not r.get('error')]
        missing = sum(len(r['missing']) for r in valid)
        days = {date.fromisoformat(r['date']) for r in valid}
        count = sum(r['count'] for r in valid)
        status = 'warning' if unbound or errors or missing or len(days) != len(valid) else 'unknown'
        area = labels[key] if bound else f'Auszugsgruppe {i}'
        if days and not 0 <= (today - max(days)).days <= monthly:
            add(area + ' · Auszugsdatum', 'warning',
                'Das Datum des letzten auswertbaren Kontoauszugs liegt in der Zukunft.' if max(days) > today
                else f"Der letzte auswertbare Kontoauszug ist älter als {quantity(monthly, 'Tag', 'Tage')}.", 'statement_age')
        periods = {d.year * 12 + d.month for d in days}
        gaps = max(periods) - min(periods) + 1 - len(periods) if periods else 0
        if gaps:
            add(area + ' · Abschlussdaten', 'unknown',
                f"{quantity(gaps, 'Kalendermonat', 'Kalendermonate')} ohne Abschlussdatum in den auswertbaren Auszügen. "
                'Ein späterer Auszug kann Buchungen aus dieser Zeit enthalten. '
                'Ob Buchungen oder Auszüge fehlen, lässt sich daran allein nicht erkennen.', 'statement_gaps')
        if key in active and count > 0 and status != 'warning':
            status = 'ok'
            covered.add(key)
        add(area + ' · Buchungen auf Auszügen', status,
            f"{quantity(len(days), 'Auszugstag', 'Auszugstage')} · {errors} Fehler · "
            f"{quantity(count, 'Position', 'Positionen')} · {missing} ohne passende Buchung"
            + (' · Mehrere Auszüge haben dasselbe Datum' if len(days) != len(valid) else '')
            + (f" · {quantity(unbound, 'Auszug', 'Auszüge')} ohne eindeutige Zuordnung zur aktuellen Karte"
               if unbound else ''),
            'statement_entries')
    add('Auszüge · Aktive Konten', 'ok' if covered and covered == active else 'unknown',
        f'Abgleich der Buchungen auf vorhandenen Auszügen · {len(covered)} von {len(active)}',
        'statement_scope')


def inventory_check(add, inventory, reference):
    if not reference or not isinstance(inventory, dict):
        add('PDF-Archiv', 'unknown', 'Die Dateilisten können nicht verglichen werden.', 'archive_missing')
        return
    for i, hashes in enumerate(reference.values(), 1):
        expected = set(hashes)
        if not expected or not all(re.fullmatch('[a-f0-9]{64}', h) for h in expected):
            add(f'PDF-Archiv {i}', 'unknown', 'Die Prüfliste der PDF-Dateien fehlt oder ist ungültig.', 'archive_missing')
            continue
        found = expected.intersection(inventory)
        add(f'PDF-Archiv {i}', 'ok' if found == expected else 'warning',
            f'PDF-Dateien aus der Vergleichsliste unverändert im Archiv · {len(found)} von {len(expected)}',
            'archive_hashes')


def paypal(add, snapshot, published):
    """Verify the published graph against the entire observation window, including unpublished rows."""
    import ledger
    accounts, groups = published
    wallet, = [k for k, a in accounts.items() if a.get('type') == 'PayPal' and 'Gelöscht' not in a['group']]
    rows = [r for group in groups.values() for r in group]
    purchases = defaultdict(list)
    for r in rows:
        if r.get('paypal_payment'):
            purchases[r['paypal_payment']].append(r)
    events = list(ledger.paypal_candidates(snapshot, rows, wallet))
    ids = Counter(p.get('id') for p, *_ in events)
    amounts = Counter((p['day'], p['currency'], v) for p, v, *_ in events)
    claimed = set()
    unresolved = refunds = invalid = 0
    for p, value, debit, status in events:
        if p.get('credit'):
            refunds += 1
            continue
        key = p.get('id')
        linked = purchases.get(key, [])
        payment = (p['day'], p['currency'], value)
        if (status != 'matched' or ids[key] != 1 or amounts[payment] != 1 or len(linked) != 1
                or linked[0].get('paypal_status') != 'matched'):
            unresolved += 1
            continue
        purchase, = linked
        def wallet_rows(v):
            return [r for r in groups[wallet] if booking(r) == (p['day'], p['currency'], v, True)]
        transfers = wallet_rows(-value)
        legs = [debit, *transfers]
        # With a wallet transfer the debit points to that transfer, otherwise to the purchase.
        opposite = transfers[0] if transfers else purchase
        if (wallet_rows(value) != [purchase] or purchase.get('booking_text') not in ('Payment', 'Purchase')
                or purchase['category'][:1] == ['Umbuchungen']
                or len(transfers) > 1 or (transfers and opposite.get('booking_text') != 'Transfer')
                or any(r.get('paypal_status') != 'matched' or r['category'] != ['Umbuchungen']
                       or id(r) in claimed for r in legs)
                or any(r.get('source_conflict') for r in [purchase, *legs])
                or debit.get('pair_key') != ledger.identity(opposite)
                or any(r.get('pair_key') != ledger.identity(debit) for r in [purchase, *transfers])):
            unresolved += 1
            invalid += 1
            continue
        claimed.update(map(id, legs))
    orphaned = sum(r.get('paypal_status') == 'matched' and not r.get('paypal_payment')
                   and id(r) not in claimed for r in rows)
    extras = sum(len(v) for k, v in purchases.items() if k not in ids)
    add('PayPal · Abbuchungen', 'warning' if unresolved else 'ok' if len(events) > refunds else 'unknown',
        f'Zahlungen ohne eindeutig zugeordnete Abbuchung · {unresolved} von {len(events) - refunds}',
        'paypal_funding')
    add('PayPal · Gegenbuchungen', 'warning' if invalid or orphaned or extras else 'ok' if claimed else 'unknown',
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
            balances=balances(a), rows=data['transactions'], rolling=path.parent.name == 'miles',
            issuer=path.parent.name))

    def fints(number, settings, accounts):
        if not re.fullmatch('[A-Za-z0-9]+', number):
            raise ValueError('Invalid account file')
        a, = [a for a in accounts if a.get('iban') == number]
        balance = a['balance']
        rows = []
        for line in read(store / (number + '.jsonl'), {}, 'window').splitlines():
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
            method='FinTS', balances=balances(dict(balances=[balance])), rows=rows))

    def ais(path, bic, issuer):
        data = load(path)
        number = data['account']['account_id']['iban']
        rows = []
        counts = Counter(t.get('entry_reference') for t in data['transactions'])
        for t in data['transactions']:
            side = t['credit_debit_indicator']
            if t['status'] not in ('BOOK', 'PDNG') or side not in ('DBIT', 'CRDT'):
                raise ValueError('Unexpected AIS status')
            value = t['transaction_amount']
            party = t.get('creditor' if side == 'DBIT' else 'debtor') or {}
            rows.append(dict(booking_date=t['booking_date'], currency=value['currency'], name=party.get('name'),
                account_number=number, value_date=t.get('value_date') if counts[t.get('entry_reference')] == 1 else None,
                id='ais:' + t['entry_reference'] if t.get('entry_reference') else None,
                purpose=' '.join(t.get('remittance_information') or []),
                counterparty_account=(t.get('creditor_account' if side == 'DBIT' else 'debtor_account') or {}).get('iban'),
                end_to_end_reference=t.get('end_to_end_reference'),
                amount=abs(amount(value)) * (-1 if side == 'DBIT' else 1), booked=t['status'] == 'BOOK'))
        closing = [b['balance_amount'] for b in data['balances']['balances'] if b['balance_type'] == 'CLBD']
        windows[number].append(dict(bic=bic, at=data['fetched_at'], method='PSD2', rolling=True, issuer=issuer,
                                    balances=balances(dict(balances=closing)), rows=rows))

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
    return windows


def statement_texts(pattern, user):
    """Only the archive reader opens PDFs. Keep paths, diagnostics and text out of reports."""
    credentials = {}
    if user:
        reader = pwd.getpwnam(user)
        if not reader.pw_uid:
            raise ValueError('Expected an unprivileged archive reader')
        credentials = dict(user=reader.pw_uid, group=reader.pw_gid, extra_groups=[])
    elif os.geteuid() == 0:
        raise PermissionError('Missing archive reader')
    found = False
    for filename in glob.iglob(pattern):
        path = Path(filename)
        if path.is_symlink() or not path.is_file():
            continue
        try:
            found = True
            yield subprocess.check_output(
                ['pdftotext', '-layout', '-enc', 'UTF-8', str(path.absolute()), '-'],
                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, **credentials).decode()
        except subprocess.SubprocessError:
            raise ValueError('Statement extraction failed') from None
    if not found:
        raise ValueError('No matching statements')


def statement_proofs(pattern, user, original, published, windows, previous):
    import ledger
    from statement_evidence import covered_day, miles_evidence
    cards = [(w, number) for number, sources in windows.items() for w in sources
             if w.get('rolling') and w['method'] == 'FinTS']
    if not cards:
        return previous
    (card, number), = cards
    key = card['name'], number
    if not any(w['method'] == 'PSD2' and w['rows'] for sources in windows.values() for w in sources):
        raise ValueError('No funding window')
    fresh = miles_evidence(statement_texts(pattern, user), key, original, published, windows, ledger.identity)
    # Recheck the covered period, including any new contradictions. Older proofs
    # survive when direct data rolls off and still require all exact ledger rows.
    as_of = datetime.fromisoformat(card['at']).date()
    retained = {token: proof for token, proof in previous.items()
                if not covered_day(date.fromisoformat(proof['date']), as_of)}
    return retained | fresh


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


def coverage(add, label, key, original, published, maximum, monthly, now, windows, snapshot, wallet, proofs):
    import ledger
    from statement_evidence import confirmed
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

    conflicts = sum(bool(r.get('source_conflict')) for r in published[1][key])
    if conflicts:
        check('source_conflict', 'warning',
              f"{quantity(conflicts, 'Buchung', 'Buchungen')} mit widersprüchlichen Angaben")
    stamp = direct.get('at')
    if snapshot and 'cash_eur' in snapshot and not os.getenv('BANK_SCHEDULE'):
        maximum = monthly * 24
    status = freshness(stamp, maximum, now) if method else 'unknown'
    channel = 'Online-Portal' if method == 'Portal' else method
    check('direct_age', status, f'Letzter Bankabruf ({channel}) · ' + age_detail(status, stamp, maximum, now)
          if method else 'Die Herkunft der Bankdaten ist unklar.')
    status = freshness(a.get('refreshed_at'), maximum, now)
    check('balance_age', status, 'Kontostand in Bank Sinatra · ' + age_detail(status, a.get('refreshed_at'), maximum, now))
    ref = original[0].get(key)
    if not ref or 'Gelöscht' in ref['group'] or ref['portfolio'] != a['portfolio'] or ref.get('bank_code') != a.get('bank_code'):
        check('reference_identity', 'warning', 'Kein passendes aktives Konto in den Vergleichsdaten')
    if a.get('type') == 'PayPal':
        check('wallet_scope', 'unknown', 'Mit Zahlungen und voraussichtlichem Kontostand allein '
              'lässt sich der Kontoverlauf nicht vollständig prüfen.')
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
        if any(not 0 <= (now.date() - day).days <= monthly for day in dates):
            details = []
            if max(dates) > now.date():
                details.append('Mindestens ein Kursdatum liegt in der Zukunft.')
            if (now.date() - min(dates)).days > monthly:
                details.append(f"Mindestens ein Kurs ist älter als {quantity(monthly, 'Tag', 'Tage')}.")
            check('quote_age', 'warning', ' '.join(details))
        total = sum(Decimal(str(r['value'])) for r in lots).quantize(Decimal('.01'), ROUND_HALF_UP)
        priced = all(r['currency'] == r['value_currency'] == 'EUR' and
            date.fromisoformat(r['quote_date']) <= datetime.fromisoformat(snapshot['as_of']).date() and
            (Decimal(str(r['price'])) * Decimal(str(r['quantity']))).quantize(Decimal('.01'), ROUND_HALF_UP)
            == Decimal(str(r['value'])).quantize(Decimal('.01'), ROUND_HALF_UP) for r in lots)
        match = priced and balances(a) == Counter([('EUR', total)])
        check('holdings_value', 'ok' if match else 'warning',
              'Kurswerte und Depotwert stimmen überein.' if match else 'Prüfe Kurse, Kursdatum, Währung und Depotwert.')
        if not all(r.get('isin') for r in lots) or len({r.get('isin') for r in lots}) != len(lots):
            check('holdings_identity', 'unknown', 'Wertpapierkennung fehlt oder ist mehrdeutig.')
        if published[1][key] or original[1][key]:
            check('holdings_activity', 'unknown', 'Mit dem Depotbestand allein lassen sich Depotumsätze nicht prüfen.')
        return evidence
    if 'pending' not in caps:
        check('pending_scope', 'unknown', 'Vorgemerkte Umsätze lassen sich mit diesem Bankabruf nicht prüfen.')
    if 'available' in caps:
        check('available_only', 'unknown', 'Der verfügbare Betrag allein reicht nicht aus, '
              'um Kontostand und Buchungstexte zu prüfen.')
    candidates = [w for w in windows.get(key[1], []) if key[1] and w['method'] == method
                  and w.get('name', key[0]) == key[0]
                  and (w['bic'] == a.get('bank_code') or (w.get('configured') and not a.get('bank_code')))]
    if len(candidates) != 1:
        check('direct_identity', 'unknown', 'Dem Konto lässt sich kein Bankabruf eindeutig zuordnen.')
        return evidence
    source, = candidates
    if source.get('configured') and not a.get('bank_code'):
        check('direct_bank_code', 'unknown', 'Bankkennung (BIC) fehlt · Konto anhand von IBAN und Namen zugeordnet (FinTS)')
    if (not stamp or datetime.fromisoformat(source['at']).replace(microsecond=0)
            != datetime.fromisoformat(stamp).replace(microsecond=0)):
        check('direct_version', 'warning', 'Der Abrufzeitpunkt in Bank Sinatra fehlt oder weicht von den Bankdaten ab.')
    if 'balance' in caps and source['balances']:
        same = source['balances'] == balances(a)
        check('direct_balance', 'ok' if same else 'warning',
              'Kontostand und Währung stimmen überein.' if same else 'Kontostand oder Währung weicht ab.')
    else:
        check('direct_balance', 'unknown', 'Kein vergleichbarer Kontostand im Bankabruf')
    observed = Counter(map(booking, source['rows']))
    if 'bookings' not in caps or not any(k[-1] for k in observed):
        check('direct_bookings', 'unknown', 'Keine gebuchten Umsätze aus dem Bankabruf zum Vergleich')
        return evidence
    days = [date.fromisoformat(k[0]) for k in observed if k[-1]]
    evidence['observed_days_span'] = (max(days) - min(days)).days + 1
    # A requested range is known for AIS and the FinTS card. Else compare the observed span.
    if source.get('rolling'):
        end = datetime.fromisoformat(source['at']).date()
        start = end - timedelta(days=89)
    else:
        start, end = min(days), max(days)
    evidence['window'] = 'rolling_90d' if source.get('rolling') else 'observed'
    for target, label_text, data in [('published', 'Bank Sinatra', published), ('reference', 'Vergleichsdaten', original)]:
        if key not in data[0]:
            continue
        rows = data[1][key]
        summaries = confirmed(rows, proofs, ledger.identity)
        if summaries:
            payments = sum(proofs[token]['payments'] for token in summaries)
            check('statement_summaries', 'ok',
                  f"{label_text} · {quantity(len(summaries), 'Abrechnungssumme', 'Abrechnungssummen')} gesondert geprüft · "
                  f"{quantity(payments, 'Einzelzahlung', 'Einzelzahlungen')} durch Auszüge und Bankabrufe belegt")
            rows = [r for r in rows if id(r) not in summaries.values()]
        expected = Counter(map(booking, rows))
        missing, extra = expected - observed, observed - expected
        evidence[target] = dict(outside_direct=missing.total(), only_direct=extra.total(),
                                statement_summaries=len(summaries))
        inside = sum(n for k, n in missing.items() if k[-1] and start <= date.fromisoformat(k[0]) <= end)
        pending = sum(n for k, n in missing.items() if not k[-1])
        unclear = identity_gaps(source['rows'], rows, source.get('issuer'))
        evidence[target].update(missing_in_window=inside, missing_pending=pending, identity_unverified=unclear)
        if unclear:
            check('direct_identity_gap', 'unknown',
                  f"{label_text} · {quantity(unclear, 'Umsatz', 'Umsätze')} mit gleichem Betrag und Buchungsdatum, "
                  'aber ohne eindeutige Zuordnung')
        if inside:
            check('direct_window_gap', 'warning', f'{label_text} · '
                  f"{quantity(inside, 'gebuchter Umsatz fehlt', 'gebuchte Umsätze fehlen')} "
                  'im Bankabruf für den geprüften Zeitraum')
        status = 'warning' if extra or inside or pending else 'unknown' if missing or unclear or not expected else 'ok'
        check('direct_' + target, status,
              f"{label_text} · {quantity(missing.total(), 'Umsatz', 'Umsätze')} ohne Treffer im Bankabruf, "
              f'davon {inside} im geprüften Zeitraum gebucht und {pending} vorgemerkt · {extra.total()} nur im Bankabruf')
    return evidence


def read(path, metadata, key, local=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Expected regular file')
        if key in ('reference', 'audit'):
            verify(info, local)
        metadata[key] = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
        return stream.read().decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local', action='store_true', help='Offline owner-only reference and report (0600)')
    for key in ('export', 'reference', 'output'):
        parser.add_argument('--' + key, type=Path, required=True)
    for key in ('budget', 'budget-config', 'documents', 'lock', 'writer-config'):
        parser.add_argument('--' + key, type=Path)
    parser.add_argument('--miles-pdfs', help='Private glob for archived Miles & More statements')
    parser.add_argument('--pdf-user', help='Unprivileged account that opens PDFs in fleet mode')
    parser.add_argument('--max-age-hours', type=float, help='Daily feed and generated report age limit')
    parser.add_argument('--statement-max-age-days', type=int, default=45, help='Monthly statement and quote limit')
    parser.add_argument('--holdings', type=Path, action='append', default=[])
    args = parser.parse_args()
    if not args.local and not all((args.lock, args.documents, args.budget, args.budget_config)):
        parser.error('Fleet mode requires --lock, --documents, --budget and --budget-config')
    if args.miles_pdfs and (not args.writer_config or (not args.local and not args.pdf_user)):
        parser.error('Statement evidence needs --writer-config and in fleet mode --pdf-user')
    if bool(args.budget) != bool(args.budget_config):
        parser.error('Supply --budget and --budget-config together')
    if args.statement_max_age_days <= 0:
        parser.error('Expected a positive statement age limit')
    destination = args.output.resolve()
    inputs = [args.reference, args.lock, args.writer_config, args.budget, args.budget_config, args.documents,
              *args.holdings]
    if args.documents:
        inputs.append(args.documents.with_name('inventory.json'))
    if (any(destination == p.resolve() for p in inputs if p)
            or destination.parent == args.export.resolve() and
            (destination.name == ACCOUNTS or YEAR.fullmatch(destination.name))):
        parser.error('Report and input files must be separate')
    checks, modified = [], {}

    def add(area, status, detail, code='reference_comparison', *, scope='active'):
        informational = (scope == 'not_applicable'
                         or (status == 'unknown' and code == 'statement_gaps')
                         or (scope == 'historical' and status == 'unknown'
                             and code in ('reference_time', 'archived_zero_portfolio')))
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
        stack.enter_context(reference_lock(args.reference, fcntl.LOCK_SH))
        if args.lock:
            lock = stack.enter_context(args.lock.open('rb'))
            fcntl.flock(lock, fcntl.LOCK_SH)
        envelope = attempt('Vergleichsdaten', lambda: load(args.reference, 'reference')) or {}
        original = attempt('Konten und Umsätze der Vergleichsdaten', lambda: parse(envelope['files']))
        published = attempt('Bank Sinatra', load_export)
        if args.budget:
            budget = attempt('Budget', lambda: load(args.budget, 'budget'))
            config = attempt('Budget-Einstellungen', lambda: tomllib.loads(read(args.budget_config, modified, 'config')))
        if args.writer_config:
            writer = attempt('Einstellungen für den Bankabruf', lambda: load(args.writer_config, 'writer_config')) or {}
            windows = attempt('Daten aus dem Bankabruf', lambda: source_windows(writer, attempt)) or {}
            if writer.get('paypal'):
                wallet = attempt('PayPal', lambda: load(Path(writer['paypal']), 'paypal'))
    # Preserve proofs beyond rolling provider windows. Never replace unreadable private state.
    proofs = {}
    if args.miles_pdfs:
        try:
            previous = json.loads(read(args.output, {}, 'audit', args.local))
            proofs = previous.get('statement_evidence', {})
        except FileNotFoundError:
            pass
        if original and published:
            updated = attempt('Kartenabrechnungen', lambda: statement_proofs(
                args.miles_pdfs, args.pdf_user, original, published, windows, proofs))
            if updated is not None:
                proofs = updated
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
        schedule = attempt('Abrufplan', lambda: json.loads(Path(os.environ['BANK_SCHEDULE']).read_text())) or {}
    monthly = args.statement_max_age_days
    before, after = (original or ({},))[0], (published or ({},))[0]
    keys = sorted(before.keys() | after.keys(), key=lambda k: (str(k[0]), str(k[1])))
    labels = {key: f'Konto {i}' for i, key in enumerate(keys, 1)}
    active = {k for group in (before, after) for k, a in group.items() if 'Gelöscht' not in a['group']}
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
        if key not in after or 'Gelöscht' in after[key]['group']:
            add(label, 'warning', 'Konto fehlt in Bank Sinatra oder ist dort nicht aktiv.', 'active_missing')
        else:
            if names[key[0]] != 1:
                add(label, 'unknown', 'Kontoname mehrdeutig', 'account_ambiguous')
            snapshot = snapshots.get(key[0]) if names[key[0]] == 1 else None
            plan = schedule.get(key[0], {}) if names[key[0]] == 1 else {}
            maximum = plan.get('hours', args.max_age_hours)
            if plan.get('required_since'):
                maximum = (now - datetime.fromisoformat(plan['required_since'])).total_seconds()/3600
            if plan.get('paused'):
                add(label, 'warning', 'Abruf pausiert · Anmeldung oder Freigabe prüfen', 'refresh_paused')
            evidence = attempt(label, lambda: coverage(add, label, key, original or ({}, defaultdict(list)),
                published, maximum, monthly, now, windows, snapshot, wallet, proofs)) or {}
        reasons = sorted({c['code'] for c in checks[start:] if c['blocking']})
        accounts.append(dict(account=label, reasons=reasons, **evidence))
    funding = None
    if published and wallet:
        funding = attempt('PayPal · Abbuchungen', lambda: paypal(add, wallet, published))
    elif any(a.get('type') == 'PayPal' and 'Gelöscht' not in a['group'] for a in after.values()):
        add('PayPal · Abbuchungen', 'unknown', 'Zahlungsdaten fehlen', 'paypal_window')
    if original and published:
        attempt('Vergleich mit Bank Sinatra', lambda: compare(add, original, published,
                envelope.get('portfolio', {}).get('portfolio', []), snapshots, labels))
    if published and budget and config:
        attempt('Budget · Kontostände', lambda: budget_balances(add, budget, published, config))
        attempt('Budget · Monatssummen', lambda: spending(add, budget, published, config))
    else:
        add('Budget', 'unknown', 'Kein vollständiger Budgetvergleich möglich', 'budget_missing')
    add('Budget · Einzelbuchungen', 'unknown',
        'Mit den Budgetdaten allein lassen sich einzelne Buchungen nicht prüfen und die Prognose nicht nachrechnen.',
        'budget_lineage')
    if args.documents:
        attempt('PDF-Archiv', lambda: inventory_check(add,
            load(args.documents.with_name('inventory.json'), 'inventory'), envelope.get('documents')))
        attempt('Auszüge', lambda: documents(add, load(args.documents, 'documents'), labels, active,
                                             before, after, now.date(), monthly))
    else:
        add('Dokumente', 'unknown', 'Kein Archiv- oder Auszugsabgleich', 'documents_missing')
    add('Kontoauszüge · Zustellung', 'unknown', 'Ob für jeden Abrechnungszeitraum ein Auszug eingegangen ist, '
        'bleibt offen. Prüfe, wann die Bank für das jeweilige Konto Auszüge erstellt.',
        'document_delivery')
    for key, label in [('reference', 'Vergleichsdaten'), ('documents', 'PDF-Prüfung'),
                       ('inventory', 'PDF-Verzeichnis'), ('budget', 'Budgetdaten')]:
        if key in modified:
            status = freshness(modified[key], args.max_age_hours, now)
            add(label, status, age_detail(status, modified[key], args.max_age_hours, now), key + '_age')
    add('Optionaler Vergleich · Prüfzeitraum', 'unknown',
        'Eine einzelne Prüfung zeigt nicht, ob deine Entscheidungen über einen ganzen Abrechnungszeitraum '
        'und beim nächsten Bankabruf erhalten bleiben.',
        'parallel_cycle')
    reasons = sorted({c['code'] for c in checks if c['blocking']})
    cutover = dict(ready=not reasons, decision='keep_reference' if reasons else 'review', reasons=reasons)
    add('Optionaler Vergleich · Gesamtergebnis', 'warning' if reasons else 'ok',
        'Es gibt Abweichungen oder offene Prüfungen.' if reasons else 'Alle Prüfungen bestanden.', 'cutover')
    report = dict(generated_at=now.isoformat(), modified=modified, checks=checks,
                  coverage=accounts, paypal=funding, cutover=cutover, statement_evidence=proofs)
    publish(args.output, (json.dumps(report, ensure_ascii=False) + '\n').encode(), local=args.local)


if __name__ == '__main__':
    if sys.flags.isolated:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
