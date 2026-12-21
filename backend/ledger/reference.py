"""Read-only MoneyMoney reference data. Never evaluate imported rule text."""
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path

from ledger import account_key


def catalog(entries):
    groups, paths, rules = [], [], []
    for entry in entries:
        depth = entry['indentation']
        if not 0 <= depth <= len(groups):
            raise ValueError('Missing category parent')
        groups = groups[:depth]
        path = groups + [entry['name']]
        if entry['group']:
            groups = path
        else:
            paths.append(path)
        if entry.get('rules', '').strip():
            rules.append(dict(category=path, expression=entry['rules']))
    return paths, rules


def portfolios(data, accounts):
    by_id = {}
    for account in accounts:
        key = account.get('uuid')
        if isinstance(key, str) and key.strip():
            by_id[key] = None if key in by_id else account
    groups = defaultdict(list)
    for row in data.get('portfolio', []):
        key = row.get('accountUuid')
        if not isinstance(key, str) or by_id.get(key) is None:
            raise ValueError('Missing or ambiguous portfolio reference')
        groups[key].append(dict(name=row['name'], isin=row.get('isin'),
            quantity=str(row['quantity']), price=str(row['price']), currency=row['currencyOfPrice'],
            value=str(row['amount']), value_currency=row['currencyOfAmount'],
            quote_date=(row.get('tradeTimestamp') or '')[:10] or None))
    return [dict(account=by_id[key]['name'], account_key=account_key(by_id[key]), as_of=by_id[key]['refreshed_at'],
                 source='MoneyMoney', positions=rows) for key, rows in groups.items()]


@lru_cache(maxsize=1)
def supplemental(path: Path, stamp):
    data = json.loads(path.read_bytes(), parse_float=str)
    categories, rules = catalog(data.get('categories', []))
    # Names may hold Unicode line separators that splitlines would also split on.
    accounts = (json.loads(line) for line in data['files']['Konten.jsonl'].split('\n') if line.strip())
    return categories, rules, portfolios(data.get('portfolio', {}), accounts)
