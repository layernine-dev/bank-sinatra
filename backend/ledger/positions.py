"""Import complete, dated securities snapshots without changing the cash ledger."""
import argparse
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


def _calendar_day(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _decimal(value):
    return isinstance(value, str) and re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', value)


def _alternatives(point, *extra, storing=False):
    """Project only documented evidence, keeping the original decimal spelling."""
    items = point.get('alternatives')
    currency = point.get('currency')
    if not isinstance(currency, str) or not re.fullmatch('[A-Z]{3}', currency):
        return []
    if not isinstance(items, list):
        items = []
    unique = {}
    latest = None
    for item in [*items, *extra]:
        if not isinstance(item, dict) or item.get('currency') != currency:
            continue
        source, value = item.get('source'), item.get('value')
        if source not in ('MoneyMoney', 'Kontenexport', 'Depotauszug'):
            continue
        if not _decimal(value):
            continue
        detail = dict(source=source, value=value, currency=currency)
        if 'quote_date' in item:
            if not _calendar_day(item['quote_date']) or item['quote_date'] > point['date']:
                continue
            detail['quote_date'] = item['quote_date']
        elif source == 'MoneyMoney' and 'at' in item:
            # Compare raw refreshes separately from documented historical evidence.
            try:
                stamp = datetime.fromisoformat(item['at'])
            except (TypeError, ValueError):
                continue
            if stamp.tzinfo is None or stamp.date().isoformat() != point['date']:
                continue
            if latest is None or stamp > latest[0]:
                if storing:
                    detail['at'] = item['at']
                latest = stamp, detail
            continue
        unique.setdefault((source, Decimal(value), item.get('quote_date')), detail)
    if latest:
        detail = latest[1]
        key = ('MoneyMoney', Decimal(detail['value']), detail.get('at'))
        unique.setdefault(key, detail)
    return list(unique.values())


def _portfolios(rows, blocked):
    """A name shared with an archived portfolio cannot identify a history."""
    portfolios = {}
    for row in rows:
        if row.get('portfolio') is not True:
            continue
        name = row['name']
        if name in portfolios or 'Gelöscht' in row['group']:
            blocked.add(name)
        portfolios[name] = row
    return {name: row for name, row in portfolios.items()
            if name not in blocked and row.get('refreshed_at') and len(row['balances']) == 1}


def _point(row, source):
    balance, = row['balances']
    stamp = row['refreshed_at']
    day = datetime.fromisoformat(stamp).date().isoformat()
    return dict(date=day, at=stamp, value=format(Decimal(str(balance['amount'])), 'f'),
                currency=balance['currency'], source=source)


def observe(history, rows, *, imported=()):
    """Keep the last actual valuation per day. Do not interpolate missing dates."""
    # A provider overlay may have hidden a conflicting name from the raw export.
    blocked = set()
    original = _portfolios(imported, blocked)
    published = _portfolios(rows, blocked)
    for name, row in published.items():
        point = _point(row, 'Kontenexport')
        day = point['date']
        account = history.setdefault(name, {})
        previous = account.get(day)
        if previous:
            if previous['source'] == 'Depotauszug':
                continue
            if datetime.fromisoformat(previous['at']) >= datetime.fromisoformat(point['at']):
                continue
            if previous.get('date') == day and previous['currency'] == point['currency']:
                extra = [previous] if previous['source'] == 'MoneyMoney' else []
                if details := _alternatives(previous, *extra, storing=True):
                    point['alternatives'] = details
        account[day] = point

    # Only the original export can attest to a MoneyMoney balance before overlays.
    for name, row in original.items():
        current = published.get(name)
        if not current or not isinstance(row.get('uuid'), str) or not row['uuid'].strip() or any(
                row.get(k) != current.get(k) for k in ('uuid', 'number', 'bank_code')):
            continue
        imported_point = _point(row, 'MoneyMoney')
        day = imported_point['date']
        primary = history[name].get(day)
        if not primary:
            history[name][day] = imported_point
        elif primary.get('date') == day and primary['currency'] == imported_point['currency']:
            if primary['source'] == 'MoneyMoney':
                if datetime.fromisoformat(imported_point['at']) > datetime.fromisoformat(primary['at']):
                    primary.update(imported_point)
            elif details := _alternatives(primary, imported_point, storing=True):
                primary['alternatives'] = details


def attach_history(db, snapshots, history):
    """Only snapshots bound to an active account may use the name-based history."""
    db.execute("""create table if not exists valuations(
        account text, day text, currency text, value text, source text,
        primary key(account, day, currency))""")
    for snapshot in snapshots:
        if snapshot.get('unbound') or not snapshot.get('account_key'):
            snapshot['history'] = []
            continue
        name = snapshot['account']
        current = {}
        for day, point in history.get(name, {}).items():
            if point.get('date') != day or not _calendar_day(day):
                continue
            primary = day, point['currency'], point['value'], point['source']
            current[day] = point
            db.execute("""insert into valuations values(?,?,?,?,?)
                on conflict(account,day,currency) do update set value=excluded.value, source=excluded.source
                where valuations.source != 'Depotauszug' or excluded.source = 'Depotauszug'""",
                       (name, *primary))
        # A currency correction can leave an older row under another SQLite key.
        daily = {}
        for day, currency, value, source in db.execute(
                'select day,currency,value,source from valuations where account=? order by day,currency', (name,)):
            point = current.get(day, {})
            matches = (currency, value, source) == (point.get('currency'), point.get('value'), point.get('source'))
            rank = source == 'Depotauszug', matches
            if day in daily and daily[day][0] >= rank:
                continue
            row = dict(date=day, currency=currency, value=value, source=source)
            if matches and point.get('alternatives') and _decimal(value):
                amount = Decimal(value)
                details = [item for item in _alternatives(point) if Decimal(item['value']) != amount]
                if details:
                    row['alternatives'] = details
            daily[day] = rank, row
        snapshot['history'] = [row for _, row in daily.values()]


def validate(data):
    if not isinstance(data, dict) or set(data) != {'account', 'as_of', 'positions'}:
        raise ValueError('Expected account, as_of and positions')
    if not isinstance(data['account'], str) or not data['account'].strip():
        raise ValueError('Missing account')
    stamp = datetime.fromisoformat(data['as_of'])
    if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
        raise ValueError('Expected a nonfuture timestamp with an explicit UTC offset')
    data['as_of'] = stamp.astimezone(timezone.utc).isoformat(timespec='microseconds')
    if not isinstance(data['positions'], list):
        raise ValueError('Expected a complete list of positions')
    seen = set()
    for row in data['positions']:
        if not isinstance(row, dict) or set(row) != {'isin', 'name', 'quantity', 'price', 'currency'}:
            raise ValueError('Expected isin, name, quantity, price and currency per position')
        if not all(isinstance(v, str) and v.strip() for v in row.values()):
            raise ValueError('Position fields must be nonempty strings')
        if not re.fullmatch('[A-Z]{2}[A-Z0-9]{9}[0-9]', row['isin']) or row['isin'] in seen:
            raise ValueError('Invalid or duplicate ISIN')
        seen.add(row['isin'])
        if not re.fullmatch('[A-Z]{3}', row['currency']):
            raise ValueError('Invalid currency')
        for field in ('quantity', 'price'):
            if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', row[field]):
                raise ValueError('Expected a nonnegative decimal string')
    data['positions'].sort(key=lambda row: row['isin'])
    return data


def read(directory):
    latest = {}
    for path in sorted(Path(directory).glob('*.json')):
        snapshot = validate(json.loads(path.read_bytes()))
        key = snapshot['account']
        if key not in latest or snapshot['as_of'] > latest[key]['as_of']:
            latest[key] = snapshot
    return list(latest.values())


def store(directory, data):
    snapshot = validate(data)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = json.dumps([snapshot['account'], snapshot['as_of']]).encode()
    target = directory / (hashlib.sha256(identity).hexdigest() + '.json')
    with tempfile.NamedTemporaryFile(dir=directory) as stream:
        stream.write(json.dumps(snapshot, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())
        try:
            os.link(stream.name, target)
        except FileExistsError:
            if json.loads(target.read_bytes()) != snapshot:
                raise ValueError('Conflicting snapshot for this account and instant') from None
    print(f"Stored {len(snapshot['positions'])} positions at {snapshot['as_of']}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['import'])
    parser.add_argument('file', type=Path)
    parser.add_argument('--store', required=True, type=Path)
    args = parser.parse_args()
    store(args.store, json.loads(args.file.read_bytes()))
