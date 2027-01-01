"""Owner-only API. Only a confirmed refresh can delegate to the separate bank reader."""
from collections import ChainMap, Counter, OrderedDict, defaultdict
import base64
import gzip
import hashlib
import category_filters as cf
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection, HTTPException
from functools import lru_cache
from datetime import date, datetime
from decimal import Decimal
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import socket
import sqlite3
import ssl
import sys
import tempfile
import time
import zlib
from urllib.parse import urlsplit, parse_qs, urlencode

from ledger import ONE_SIDED, PURCHASE, CategoryIndex, account_key, load, identity, previous_names, references, settlement_hint, settlements
from storage import Changed, Index, stamp as file_stamp
from web_assets import assets
import positions
from reference import supplemental

os.umask(0o077)
root = Path(__file__).parent
folder = Path(os.environ['BANK_EXPORT'])
state = Path(os.environ['STATE_DIRECTORY'])
state.mkdir(mode=0o700, parents=True, exist_ok=True)
choices = state / 'choices.json'
preferences = state / 'preferences.json'
index = Index(state, folder)
lock = threading.Lock()
port = int(os.getenv('PORT', '8083'))
token = None
session = secrets.token_urlsafe(32)
cache_secret = secrets.token_bytes(32)
if 'BANK_TOKEN_FILE' in os.environ:
    path = Path(os.environ['BANK_TOKEN_FILE'])
    if path.stat().st_mode & 0o077:
        raise PermissionError('Restrict the token file to its owner')
    token = path.read_text().strip()
    if len(token) < 32 or not token.isascii():
        raise ValueError('Expected at least 32 ASCII characters')
    address = '127.0.0.1'
    hosts = {f'{name}:{port}' for name in (address, 'localhost')}
else:
    node = json.loads(subprocess.check_output(['tailscale', 'status', '--json']))['Self']
    address = next(ip for ip in node['TailscaleIPs'] if ':' not in ip)
    # Browsers send lowercase names. The MagicDNS name can differ from the system name.
    names = {address, node['HostName'], node['HostName'].lower(), node['DNSName'].rstrip('.'),
             node['DNSName'].partition('.')[0]}
    hosts = {f'{name}:{port}' for name in names if name}
if port == 80:
    hosts.update([name.rsplit(':', 1)[0] for name in hosts])


def decisions():
    return json.loads(choices.read_bytes()) if choices.exists() else {}


def report(name, default):
    path = os.getenv(name)
    return json.loads(Path(path).read_bytes()) if path and Path(path).is_file() else default



def scheduled_reports():
    """Planned payments by account. One account can have orders from its bank and from a portal."""
    result = {}
    for name, label in [('BANK_DKB_ORDERS', 'transfers'), ('BANK_PLANNED', 'payments')]:
        try:
            content = report(name, None) or []
            snapshots = [scheduled_orders(s) for s in ([content] if isinstance(content, dict) else content)]
        except (OSError, KeyError, TypeError, ValueError, ArithmeticError):
            print(f'Scheduled {label} unavailable', file=sys.stderr)
            continue
        for snapshot in snapshots:
            known = result.setdefault(snapshot['account_key'], dict(snapshot, orders=[]))
            known['orders'].extend(snapshot['orders'])
    return list(result.values())


def scheduled_orders(snapshot):
    if (not isinstance(snapshot['account_key'], str) or not isinstance(snapshot['orders'], list)
            or not datetime.fromisoformat(snapshot['as_of']).tzinfo):
        raise ValueError
    # Orders read elsewhere than from the paying bank carry their own origin and time.
    origin = {k: snapshot[k] for k in ('source', 'booking_text') if k in snapshot}
    if not all(isinstance(v, str) for v in origin.values()):
        raise ValueError
    if origin:
        origin['as_of'] = snapshot['as_of']
    orders = []
    for order in snapshot['orders']:
        amount = Decimal(order['amount'])
        if (not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('.01'))
                or order['currency'] != 'EUR' or not isinstance(order['recipient'], str)
                or not isinstance(order['purpose'], str)):
            raise ValueError
        orders.append(dict(execution_date=date.fromisoformat(order['execution_date']).isoformat(),
                           amount=format(amount, '.2f'), currency='EUR', recipient=order['recipient'],
                           purpose=order['purpose'], **origin,
                           **({'transfer': True} if order.get('transfer') is True else {})))
    return dict(account_key=snapshot['account_key'], as_of=snapshot['as_of'], orders=orders)


def audit_report():
    path = os.getenv('BANK_AUDIT')
    if path:
        from reconciliation import read
        try:
            audit = json.loads(read(Path(path), {}, 'audit', local=token is not None))
            if (not isinstance(audit, dict) or not isinstance(audit.get('checks'), list)
                    or not all(isinstance(check, dict) for check in audit['checks'])):
                raise ValueError
            return audit
        except (OSError, ValueError):
            print('Optional audit unavailable', file=sys.stderr)
            return dict(unavailable=True, checks=[dict(status='warning', code='audit_unavailable', blocking=True,
                                     area='Diagnose', detail='Der Prüfbericht ist nicht verfügbar.')])
    return {'checks': []}


def public_audit(audit):
    return {key: audit[key] for key in ('generated_at', 'modified', 'checks', 'coverage', 'cutover')
            if key in audit}


def direct_holdings():
    for filename in os.getenv('BANK_HOLDINGS', '').split(os.pathsep):
        if not filename:
            continue
        try:
            snapshots = json.loads(Path(filename).read_bytes())
            if not isinstance(snapshots, list):
                raise ValueError
            for snapshot in snapshots:
                if (not isinstance(snapshot['account'], str) or not snapshot['account']
                        or not isinstance(snapshot['positions'], list)
                        or datetime.fromisoformat(snapshot['as_of']).tzinfo is None):
                    raise ValueError
                for position in snapshot['positions']:
                    if not isinstance(position['value_currency'], str) or not Decimal(position['value']).is_finite():
                        raise ValueError
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
            print('Optional holdings unavailable', file=sys.stderr)
            continue
        yield from snapshots


def view(year, current, selected_years=None, year_range=None, *, snapshot_cache=None):
    metadata = snapshot_cache.categories.raw if snapshot_cache else None
    audit = audit_report()
    with index.open() as db:
        index.refresh(db)
        reference = Path(os.getenv('BANK_REFERENCE', state / 'reference.json'))
        paths, rules, holdings = [], [], []
        if reference.is_file():
            paths, rules, holdings = supplemental(reference, file_stamp(reference))
        settings = json.loads(preferences.read_bytes()) if preferences.exists() else {}
        # Consolidate historical paths without rewriting imported records.
        merged = settings.get('mergedCategories', [])
        if not all(valid(c) and len(c) > 1 for c in merged):
            raise ValueError('Invalid merged category')
        parents = {tuple(c): c[:-1] for c in merged}
        ordered = settings.get('rules', [])
        profiles = settings.get('profiles', [])
        if not all(valid(r['category']) for r in ordered):
            raise ValueError('Invalid category')
        retired = settings.get('retiredCategories', [])
        if not all(valid(path) for path in retired):
            raise ValueError('Invalid retired category')
        retired = {tuple(path) for path in retired}
        if snapshot_cache:
            snapshot_cache.unavailable_categories = retired.union(parents)
        rules = [r for r in rules if tuple(r['category']) not in retired]
        ordered = [r for r in ordered if tuple(r['category']) not in retired]
        # Refresh can rediscover retired paths in historical source records.
        paths = [path for path in index.categories(db) + paths if tuple(path) not in retired] + [r['category'] for r in ordered]
        paths = [parents.get(tuple(c), c) for c in paths]
        cards = report('BANK_CARDS', None)
        scheduled = scheduled_reports()
        data = load(folder, year, current, extra_categories=paths, reader=index.reader(db),
                    scheduled=scheduled, cards=cards, owner_rules=ordered, profiles=profiles,
                    retired_categories=retired, merged_categories=parents,
                    selected_years=selected_years,
                    year_range=year_range, metadata=metadata,
                    category_index=snapshot_cache.categories if snapshot_cache else None)
        if len({p['name'] for p in profiles}) != len(profiles):
            raise ValueError('Duplicate profile name')
        assigned = set()
        groups = []
        accounts_by_key = {a['account_key']: a for a in data['accounts']}
        for planned in scheduled:
            if planned['account_key'] in accounts_by_key:
                accounts_by_key[planned['account_key']]['scheduled_transfers'] = dict(
                    as_of=planned['as_of'], orders=planned['orders'])
        for profile in profiles:
            if not profile['name'].strip():
                raise ValueError('Invalid profile name')
            members = []
            for entry in profile['accounts']:
                key = entry if isinstance(entry, str) else entry['key']
                if key in assigned:
                    raise ValueError('Invalid account profile')
                assigned.add(key)
                members.append(key)
                if isinstance(entry, dict) and key in accounts_by_key:
                    accounts_by_key[key].update(display_name=entry['label'], display_group=entry['section'])
            groups.append(dict(name=profile['name'], accounts=members, badge=profile.get('badge', True),
                               categorization=profile.get('categorization', True)))
        if groups:
            groups[0]['accounts'].extend(a['account_key'] for a in data['accounts'] if a['account_key'] not in assigned)
            data['profiles'] = groups
        if ordered:
            data['ownerRules'] = ordered
        data['audit'] = public_audit(audit)
        if os.getenv('BANK_AUDIT'):
            data['private_diagnostics'] = True
        direct = list(direct_holdings())
        account_rows = list(index.reader(db)(folder / 'Konten.jsonl'))
        active = [a for a in account_rows if a.get('portfolio') and 'Gelöscht' not in a['group']]
        portfolios = Counter(a['name'] for a in active)
        all_portfolios = Counter(a['name'] for a in account_rows if a.get('portfolio'))
        names = {account_key(a): a['name'] for a in active}
        # A name-based valuation can belong to an archived portfolio. Keep
        # evidence of earlier bindings even if a future export drops that account.
        db.execute('''create table if not exists valuation_bindings(
            name text, account_key text, primary key(name,account_key))''')
        bindings = {(a['name'], account_key(a)) for a in account_rows if a.get('portfolio')}
        # A reused UUID can conceal two distinct records under one digest.
        bindings.update((name, '') for name, count in all_portfolios.items() if count > 1)
        bindings.update((h['account'], h['account_key']) for h in holdings if h.get('account_key'))
        db.executemany('insert or ignore into valuation_bindings values(?,?)', bindings)
        history_keys = defaultdict(set)
        for name, key in db.execute('select name,account_key from valuation_bindings'):
            history_keys[name].add(key)
        # Never change the reference cache or attach a deleted account by name.
        holdings = [h.copy() for h in holdings]
        for snapshot in holdings:
            key = snapshot.get('account_key')
            if key in names:
                snapshot.update(account=names[key], history=[])
            else:
                snapshot.pop('account_key', None)
                snapshot.update(unbound=True, history=[])
        for snapshot in direct:
            matched = [a for a in data['accounts'] if a['name'] == snapshot['account']]
            # A direct snapshot is known by name only. An archived portfolio or
            # an earlier binding under the same name makes it ambiguous: never
            # move its balance or positions onto the active account.
            if (len(matched) != 1 or portfolios[snapshot['account']] != 1
                    or all_portfolios[snapshot['account']] != 1
                    or matched[0]['account_key'] not in names
                    or history_keys[snapshot['account']] != {matched[0]['account_key']}):
                snapshot.pop('account_key', None)
                snapshot.update(unbound=True, history=[])
                continue
            account, = matched
            snapshot.update(account_key=account['account_key'], history=[])
            stamp = snapshot['as_of']
            account['direct'] = dict(method='Portal', at=stamp, capabilities=['holdings', 'balance', 'documents'])
            if not account['updated'] or datetime.fromisoformat(stamp) >= datetime.fromisoformat(account['updated']):
                totals = {}
                if 'cash' in snapshot:
                    totals['EUR'] = Decimal(snapshot['cash'])
                for row in snapshot['positions']:
                    currency = row['value_currency']
                    totals[currency] = totals.get(currency, Decimal(0)) + Decimal(row['value'])
                account.update(updated=stamp, balances=[dict(currency=c, amount=str(v)) for c, v in totals.items()])
                holdings = [h for h in holdings if h.get('account_key') != account['account_key']]
        local = [dict(snapshot, source='Import', unbound=True, history=[])
                 for snapshot in positions.read(state / 'positions')]
        data.update(importedRules=rules, holdings=direct + local + holdings)
        history = report('BANK_VALUATIONS', {})
        positions.observe(history, account_rows)
        bound = [s for s in data['holdings'] if not s.get('unbound')
                 and history_keys[s['account']] == {s['account_key']}]
        positions.attach_history(db, bound, history)
        if metadata is not None:
            rows = data['rows']
            # Repeated keys get no hint of their own, but every repeated row
            # that is not a pure observation still competes for a match.
            competitors = [r for _, r in snapshot_cache.categories.duplicates if not r.get('observation_only')]
            snapshot_cache.pending = pending_hints({k: r for k, r in metadata.items()
                                                     if r and not r.get('observation_only')}, competitors)
            # Equal purchases can be in dispute. The publisher still needs to know
            # that their choices were made on pending rows.
            snapshot_cache.disputed = {
                k: hint for k, r in metadata.items()
                if r and not r['booked'] and r.get('source_conflict') and not r.get('observation_only')
                and (hint := settlement_hint(r)).get('purchase_merchant')}
            attach_read_state(db, rows, metadata, snapshot_cache.pending, snapshot_cache.categories.duplicates,
                              previous_names(account_rows))
            snapshot_cache.db_version = index.version()
            if snapshot_cache.inputs != input_stamps():
                raise Changed
        return data


def valid(category):
    # A lone surrogate is valid JSON, but no later response could encode it.
    return isinstance(category, list) and 0 < len(category) <= 32 and all(
        isinstance(c, str) and c.strip() == c and 0 < len(c) <= 200
        and not any('\ud800' <= char <= '\udfff' for char in c) for c in category)


class Conflict(Exception):
    pass


def input_stamps():
    paths = [choices, preferences, Path(os.getenv('BANK_REFERENCE', state / 'reference.json')),
             *sorted((state / 'positions').glob('*.json'))]
    paths.extend(Path(os.environ[k]) for k in ('BANK_VALUATIONS', 'PAYPAL_WINDOW', 'BANK_CARDS') if os.getenv(k))
    optional = {Path(os.environ[k]) for k in ('BANK_AUDIT', 'BANK_DKB_ORDERS', 'BANK_PLANNED') if os.getenv(k)}
    optional.update(Path(p) for p in os.getenv('BANK_HOLDINGS', '').split(os.pathsep) if p)
    stamps = {}
    for path in [*paths, *optional]:
        try:
            stamps[path] = file_stamp(path)
        except FileNotFoundError:
            stamps[path] = None
        except OSError as error:
            if path not in optional:
                raise
            stamps[path] = ('unavailable', error.errno)
    return index.sources(), stamps


def attach_read_state(db, rows, metadata, pending, duplicates=(), renamed={}):
    def predecessors(raw):
        return {k for k in (raw.get('previous_key'), *raw.get('previous_keys', ()), raw.get('decision_origin'))
                if k and k not in metadata}

    origins = defaultdict(set)
    for row in rows:
        key = row['key']
        raw = metadata[key]
        if not raw or row.get('observation_only'):
            continue
        found = predecessors(raw)
        if row.get('source_conflict'):
            # Conflicting sources prove no predecessor, except the same row under an earlier account name.
            found &= {identity(dict(raw, account=name))
                      for name in renamed.get((raw['account'], raw['account_number']), ())}
        origins[key].update(found)
    # Repeated rows never inherit a state, but still compete for each
    # predecessor so an ambiguous successor cannot take it over.
    competing = Counter()
    for _, raw in duplicates:
        if not raw.get('observation_only'):
            competing.update(predecessors(raw))

    # The expiry clock starts with disappearance, even if the last view
    # stayed in memory for weeks. Retain ambiguous claims for eight days,
    # and a known card purchase for its longer matching window.
    db.execute('create table if not exists pending_read(key text primary key, ref text, day text, expires integer)')
    if 'expires' not in {r[1] for r in db.execute('pragma table_info(pending_read)')}:
        db.execute('alter table pending_read add column expires integer')
    now = int(time.time())
    db.execute('delete from pending_read where expires < ?', (now,))
    db.execute('''update pending_read set expires=case when ref like '%"purchase": "%'
                  or ref like '%"purchase_merchant": "%' then ? else ? end
                  where expires is null''', (now + 31 * 86400, now + 8 * 86400))
    def retain_references(key, hint):
        current = pending[key]
        if current['merchant'] != hint.get('merchant'):
            current['merchant'] = None
        extra = (references(hint) | references(current)) - {current['reference']}
        if extra:
            current['corroborated'] = sorted(extra)

    prior_pending = {}
    for key, ref, day in db.execute('select key, ref, day from pending_read').fetchall():
        # Older indexes stored just the reference digest.
        hint = json.loads(ref) if ref.startswith('{') else dict(day=day, reference=ref, merchant=None)
        if key not in metadata:
            prior_pending[key] = hint
        elif key in pending:
            retain_references(key, hint)
        elif metadata[key] and (metadata[key]['booked'] or metadata[key].get('source_conflict')):
            db.execute('delete from pending_read where key=?', (key,))
    if prior_pending:
        def records():
            yield from ((key, raw) for key, raw in metadata.items() if raw)
            yield from duplicates
        for key, prior in settlements(records(), prior_pending).items():
            origins[key].add(prior)
    claims = Counter(prior for keys in origins.values() for prior in keys)
    claims.update(prior for prior in competing if prior in claims)
    accepted = {k: [v for v in group if claims[v] == 1] for k, group in origins.items() if group}
    index.attach_read_state(db, rows, accepted)
    for key in pending.keys() & accepted.keys():
        for prior in accepted[key]:
            if prior in prior_pending:
                retain_references(key, prior_pending[prior])
    db.executemany('delete from pending_read where key=?', ((k,) for k, count in claims.items() if count == 1))
    db.executemany('insert or replace into pending_read values(?,?,?,null)',
                   ((key, json.dumps(h), h['day']) for key, h in pending.items()))


def pending_hints(metadata, competitors=()):
    pending = {key: settlement_hint(r) for key, r in metadata.items() if not r['booked']}
    if not pending:
        return pending
    counts = Counter(h['merchant'] for h in pending.values())
    counts.update(settlement_hint(r)['merchant'] for r in competitors if not r['booked'])
    purchases = Counter(h.get(field) for h in pending.values() for field in PURCHASE)
    for r in competitors:
        if not r['booked']:
            purchases.update(map(settlement_hint(r).get, PURCHASE))
    # Limit hashing to possible settlements, including across New Year.
    candidates = {(r['account'], r['currency'], r['amount']) for r in metadata.values() if not r['booked']}
    booked = defaultdict(set)
    for r in [*metadata.values(), *competitors]:
        if r['booked'] and (r['account'], r['currency'], r['amount']) in candidates:
            hint = settlement_hint(r)
            booked[hint['merchant']].add(date.fromisoformat(r['booking_date']))
            purchases.update(map(hint.get, PURCHASE))
    for hint in pending.values():
        day = date.fromisoformat(hint['day'])
        if counts[hint['merchant']] > 1 or any(0 <= (d - day).days <= 7 for d in booked[hint['merchant']]):
            hint['merchant'] = None
        for field in PURCHASE:
            if purchases[hint.get(field)] > 1:
                hint[field] = None
    return {key: hint for key, hint in pending.items() if not metadata[key].get('source_conflict')}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, default=str, separators=(',', ':')).encode()


class Snapshot:
    """One coherent all-year projection. All mutations run under the viewer lock."""
    def __init__(self, inputs):
        self.inputs = inputs
        self.choices = decisions()
        self.categories = CategoryIndex()
        self.filter_values = []
        self.data = view(1, self.choices.copy(), year_range=(1, 9999), snapshot_cache=self)
        self.rows = {}
        self.counts = Counter()
        self.planned = {}
        for account in self.data['accounts']:
            for order in account.get('scheduled_transfers', {}).get('orders', ()):
                self.counts[tuple(order['category'])] += 1
                if order['categorization']:
                    self.planned[order['key']] = dict(order, booking_date=order['execution_date'])
        self.by_year = defaultdict(list)
        for row in self.data['rows']:
            key = row['key']
            self.rows[key] = row if key not in self.rows else None
            self.counts[tuple(row['category'])] += 1
            self.by_year[int(row['booking_date'][:4])].append(row)
        self.observation_years = {y for y, rows in self.by_year.items() if any(r.get('observation_only') for r in rows)}
        self.parts = {}
        self.digests = {}
        for year in self.data['years']:
            self.part(year, True)
        self.payloads = OrderedDict()
        self.invalidate()

    def invalidate(self):
        self.payloads.clear()
        self.prepared = None
        self.header_hash = None
        self.recent_rows = None
        self.overviews = {}
        self.revision = secrets.token_hex(16)

    def valid(self):
        return self.inputs == input_stamps() and self.db_version == index.version()

    def version(self, scope):
        return dict(version=1, scope=scope, revision=self.revision)

    def recent(self):
        """A separate first page for each profile, never a partial year or a cache part."""
        if self.recent_rows is None:
            profiles = self.data.get('profiles') or []
            membership = {key: i for i, p in enumerate(profiles) for key in p['accounts']}
            pages = [[] for _ in range(len(profiles) or 1)]
            remaining = len(pages)
            for row in self.data['rows']:
                page = pages[membership.get(row.get('account_key'), 0)]
                if len(page) < 32:
                    page.append(row)
                    if len(page) == 32:
                        remaining -= 1
                        if not remaining:
                            break
            self.recent_rows = pages
        return dict(accounts=self.data['accounts'], profiles=self.data.get('profiles'),
                    pages=self.recent_rows, fints_refresh=bool(refresh_dir))

    def overview(self, all_unread=False, monthly=False):
        month = date.today().isoformat()[:7] if monthly else None
        cache_key = (all_unread, month)
        if cache_key in self.overviews:
            return self.overviews[cache_key]
        totals = defaultdict(lambda: defaultdict(Decimal))
        accounts = {}
        for item in self.data['accounts']:
            accounts[item['account_key']] = dict(
                name=item.get('display_name') or item['name'], updated=item['updated'],
                section=item.get('display_group') or ' › '.join(item.get('group_path') or [item['group']]),
                key=item['account_key'],
                balances=[dict(amount=b['amount'], currency=b['currency']) for b in item['balances']],
                unread=0, preview=[])
        # Ledger order is newest first across all booking years.
        for row in self.data['rows']:
            if row.get('statement_summary') or row.get('observation_only'):
                continue
            if month and row['booked'] and not row.get('transfer') and row['booking_date'].startswith(month) and row['category']:
                totals[row.get('account_key')][tuple(row['category']), row['currency']] += Decimal(row['amount'])
            if row['read']:
                continue
            account = accounts.get(row.get('account_key'))
            if account is None:
                continue
            account['unread'] += 1
            if all_unread or len(account['preview']) < 5:
                account['preview'].append(dict(
                    key=row['key'], booking_date=row['booking_date'], booked=row['booked'],
                    name=(row.get('name') or row.get('purpose') or '')[:100],
                    amount=row['amount'], currency=row['currency']))
        profiles = self.data.get('profiles') or [dict(name='Konten', badge=True, accounts=list(accounts))]
        result = []
        for p in profiles:
            group = dict(name=p['name'], badge=p['badge'],
                         accounts=[accounts[k] for k in p['accounts'] if k in accounts])
            if monthly:
                by_path = {tuple(path): defaultdict(Decimal) for path in self.data['categories'] if path}
                for key in p['accounts']:
                    for (path, currency), amount in totals.get(key, {}).items():
                        by_path.setdefault(path, defaultdict(Decimal))[currency] += amount
                group['monthly'] = [
                    dict(path=path, balances=[dict(currency=c, amount=str(v)) for c, v in values.items()])
                    for path, values in sorted(by_path.items())]
            result.append(group)
        if len(self.overviews) >= 4:
            self.overviews.clear()
        self.overviews[cache_key] = result
        return result

    def part(self, year, observations):
        if year not in self.parts:
            rows = self.by_year[year]
            full = encoded(rows)[1:-1]
            legacy = full
            if year in self.observation_years:
                legacy = encoded([r for r in rows if not r.get('observation_only')])[1:-1]
            self.parts[year] = legacy, full
            digest = hashlib.sha256(full).hexdigest()
            self.digests[year] = (digest if legacy is full else hashlib.sha256(legacy).hexdigest(), digest)
        return self.parts[year][observations]

    def manifest(self, scope, observations):
        if self.header_hash is None:
            self.header_hash = hashlib.sha256(encoded(self.header('0001', '9999'))).hexdigest()
        parts = {}
        for year in self.data['years']:
            self.part(year, observations)
            parts[f'{year:04d}'] = self.digests[year][observations]
        return dict(self.version(scope), header=self.header_hash, parts=parts)

    def recategorize(self, updated):
        changed = {k for k in updated.keys() | self.choices.keys() if updated.get(k) != self.choices.get(k)}
        updates = self.categories.project(self.rows, updated, changed)
        if not self.valid():
            raise Conflict
        save_choices(updated)
        if updates is None:
            return None
        # Only adopt our own replacement. A concurrent import or edit always
        # forces a fresh view, even when it arrives during the file replacement.
        written = file_stamp(choices)
        if decisions() != updated:
            return None
        self.choices = updated
        self.data['filters'] = cf.filters(updated)
        for key, row in updates.items():
            current = self.rows[key]
            self.counts[tuple(current['category'])] -= 1
            self.counts[tuple(row['category'])] += 1
            current.clear()
            current.update(row)
            self.parts.pop(int(row['booking_date'][:4]), None)
        self.filter_values.clear()
        self.inputs[1][choices] = written
        return list(updates.values())

    def add_category(self, path):
        if tuple(path) in self.unavailable_categories:
            raise ValueError
        with index.open() as db:
            if not self.valid():
                raise Conflict
            db.execute('insert or ignore into categories values(?)', (json.dumps(path),))
            version = index.version()
        self.categories.catalog.add(tuple(path))
        self.db_version = version
        return []

    def delta(self, scope, rows, requested, observations=False):
        if rows is None:
            return {}
        previous = self.revision
        self.invalidate()
        active = {path for path, count in self.counts.items() if path and count}
        self.data['categories'] = sorted(self.categories.catalog | active)
        if not requested or not self.valid():
            return {}
        if not observations:
            rows = [r for r in rows if not r.get('observation_only')]
        return dict(self.version(scope), previous_revision=previous, rows=rows,
                    categories=self.data['categories'], filters=self.data['filters'])

    def header(self, start, end):
        data = self.data.copy()
        del data['rows']
        del data['loaded_years']
        data.update(version=1, fints_refresh=bool(refresh_dir), statements=[])
        if 'paypal' in data:
            payments = [p for p in data['paypal']['payments'] if start <= p['day'][:4] <= end]
            data['paypal'] = dict(data['paypal'], payments=payments)
        return data

    def prefix_blocks(self, start, end, observations, row_years=None):
        data = self.header(start, end)
        data['revision'] = self.revision
        data['loaded_years'] = [y for y in data['years'] if int(start) <= y <= int(end)
                                and (row_years is None or y in row_years)]
        # Capture immutable parts under the lock so prewarming can compress
        # them off-lock without copying the entire ledger first.
        # LF is whitespace in JSON and is escaped inside strings. Give the
        # viewer a parse boundary after each complete, nonempty year without
        # changing the document shape or maintaining a second gzip stream.
        blocks = [encoded(data)[:-1], b',"rows":[\n']
        separator = b''
        for year in data['loaded_years']:
            if block := self.part(year, observations):
                blocks.extend((separator, block))
                separator = b'\n,'
        blocks.append(b'\n],"scope":')
        return blocks

    def payload(self, scope, start, end, compressed, observations=False, row_years=None):
        key = scope, start, end, compressed, observations, row_years
        if key in self.payloads:
            self.payloads.move_to_end(key)
            return self.payloads[key]
        suffix = encoded(scope) + b'}'
        if (compressed and row_years is None and start == '0001' and end == '9999' and self.prepared
                and (observations or not self.observation_years)):
            partial, state = self.prepared
            stream = state.copy()
            body = b''.join((*partial, stream.compress(suffix), stream.flush()))
        else:
            blocks = self.prefix_blocks(start, end, observations, row_years)
            blocks.append(suffix)
            if compressed:
                stream = zlib.compressobj(1, wbits=31)
                blocks = [stream.compress(block) for block in blocks]
                blocks.append(stream.flush())
            body = b''.join(blocks)
        self.payloads[key] = body
        if len(self.payloads) > 4:
            self.payloads.popitem(last=False)
        return body

    def mark(self, change, scope, observations=False):
        if 'keys' in change:
            if not isinstance(change['keys'], list) or 'changes' in change or 'key' in change:
                raise ValueError
            items = [dict(read=change['read'], key=k) for k in change['keys']]
            if 'previous' in change:
                for item in items:
                    item['previous'] = change['previous']
        else:
            if 'changes' in change and 'key' in change:
                raise ValueError
            items = change.get('changes', [change])
        if not isinstance(items, list) or not items:
            raise ValueError
        writes = {}
        for item in items:
            key = item['key']
            if (not isinstance(key, str) or key in writes or type(item['read']) is not bool
                    or ('previous' in item and type(item['previous']) is not bool)):
                raise ValueError
            row = self.rows.get(key)
            if (not row or (not observations and row.get('observation_only'))
                    or ('previous' in item and item['previous'] != row['read'])):
                raise Conflict
            writes[key] = item['read']
        previous = self.revision
        with index.open() as db:
            if not self.valid():
                raise Conflict
            edited = db.execute('select max(0,coalesce(max(edited),0))+1 from reading').fetchone()[0]
            db.executemany('update reading set seen=?, edited=? where key=? and seen<>?',
                           ((seen, edited, key, seen) for key, seen in writes.items()))
            version = index.version()
        for key, seen in writes.items():
            row = self.rows[key]
            row['read'] = seen
            self.parts.pop(int(row['booking_date'][:4]), None)
        if version != self.db_version:
            self.db_version = version
            self.invalidate()
        return dict(self.version(scope), previous_revision=previous)


cached = None


def snapshot():
    global cached
    for _ in range(3):
        try:
            if cached is not None and cached.valid():
                return cached
            # Rebuilding can otherwise retain two complete generations.
            cached = None
            cached = Snapshot(input_stamps())
            if cached.valid():
                return cached
        except (Changed, FileNotFoundError):
            continue
        except (OSError, sqlite3.Error, ValueError, LookupError, TypeError, ArithmeticError,
                AttributeError, RuntimeError) as error:
            print(f'Ledger snapshot unavailable ({type(error).__name__})', file=sys.stderr)
            raise Changed from error
    raise Changed


def prewarm():
    with lock:
        current = snapshot()
        if current.prepared:
            return
        revision = current.revision
        blocks = current.prefix_blocks('0001', '9999', True)
    # Compress immutable bytes off-lock. Each authenticated request appends
    # its own scope and finishes a private copy of this gzip stream.
    stream = zlib.compressobj(5, wbits=31)
    partial = [stream.compress(block) for block in blocks]
    with lock:
        if cached is current and current.revision == revision and current.valid():
            current.prepared = partial, stream


def maintain_cache(stop):
    while not stop.is_set():
        try:
            prewarm()
        except Changed:
            pass
        except Exception as error:
            print(f'Cache preparation failed ({type(error).__name__})', file=sys.stderr)
        stop.wait(5)


def update_transfer(change, snapshot):
    entries = change['changes']
    if not isinstance(entries, list) or not 1 <= len(entries) <= 5000:
        raise ValueError
    current = snapshot.choices.copy()
    rows = []
    seen = set()
    for entry in entries:
        key, value = entry['key'], entry['transfer']
        one_sided = entry.get('one_sided', False)
        if type(one_sided) is not bool or one_sided and value is not True:
            raise ValueError
        row = snapshot.rows.get(key)
        if (key in seen or not row or not row['booked'] or row.get('statement_summary') or row.get('observation_only')
                or row.get('source_conflict') or row.get('transfer') is not entry['previous']
                or bool(row.get('transfer_manual')) is not entry['manual']
                or bool(row.get('transfer_one_sided')) is not entry.get('previous_one_sided', False)):
            raise Conflict
        seen.add(key)
        rows.append(row)
        if row.get('transfer_from'):
            current.pop('transfer:' + row['transfer_from'], None)
        if value is None:
            current.pop('transfer:' + key, None)
        elif type(value) is bool:
            current['transfer:' + key] = ONE_SIDED if one_sided else value
        else:
            raise ValueError
    if change.get('pair'):
        if len(rows) != 2:
            raise Conflict
        a, b = rows
        if (a is b or a.get('pair_key') != b['key'] or b.get('pair_key') != a['key']
                or entries[0]['transfer'] is not entries[1]['transfer']):
            raise Conflict
    return snapshot.recategorize(current)


def update(change, snapshot):
    year = int(change['year'])
    changes = change.get('changes', [change])
    if not isinstance(changes, list) or not 1 <= len(changes) <= 5000:
        raise ValueError
    targets = {item['key']: int(item.get('year', year)) for item in changes}
    if any(not 1 <= y <= 9999 for y in targets.values()):
        raise ValueError
    current = snapshot.choices.copy()
    requested = {item['key'] for item in changes}
    rows = ChainMap(snapshot.planned, snapshot.rows)
    if any(not rows.get(key) or rows[key]['booking_date'][:4] != f'{targets[key]:04d}' for key in requested):
        raise Conflict
    if any(rows[key].get('statement_summary') or rows[key].get('observation_only') for key in requested):
        raise Conflict
    pending = {**snapshot.disputed, **snapshot.pending}
    seen = set()
    categories = set(snapshot.data['categories'])
    for item in changes:
        key, category = item['key'], item['category']
        row = rows[key]
        if row.get('categorization') is False:
            raise ValueError('Categorization disabled for this profile')
        if int(item.get('year', year)) != targets[key] or list(row['category']) != item['previous']:
            raise Conflict
        if category is not None and not valid(category):
            raise ValueError
        if item.get('rule'):
            if 'expected_rule_id' in item and item['expected_rule_id'] != row.get('rule_id'):
                raise Conflict
            if not row.get('can_rule'):
                raise ValueError
            key = row['rule_id']
            if not key or (category and category[0] == 'Umbuchungen'):
                raise ValueError
            if current.get(key) != item.get('previousRule'):
                raise Conflict
        elif row.get('settled_from'):
            prior = row['settled_from']
            current.pop(prior, None)
            current.pop('pending:' + prior, None)
        # A category edit must not implicitly cancel an existing transfer.
        if (not item.get('rule') and row.get('booked') and row.get('transfer')
                and not row.get('transfer_manual') and category and category[0] != 'Umbuchungen'):
            current['transfer:' + key] = True
        if key in seen:
            raise ValueError
        seen.add(key)
        if category is None:
            current.pop(key, None)
            current.pop('pending:' + key, None)
        elif tuple(category) in categories or category == row.get('suggestion'):
            current[key] = category
            if key in pending:
                current['pending:' + key] = pending[key]
            else:
                current.pop('pending:' + key, None)
        else:
            raise ValueError
    return snapshot.recategorize(current)


def save_choices(current):
    stream = tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=choices.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(json.dumps(current, ensure_ascii=False))
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(choices)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    directory = os.open(choices.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


refresh_dir = Path(os.environ['BANK_REFRESH_DIR']) if os.getenv('BANK_REFRESH_DIR') else None
refresh_ticket = None
refresh_lock = threading.Lock()


def refresh_status():
    path = refresh_dir / 'status'
    state = json.loads(path.read_bytes()) if path.exists() else {}
    # The clock restarts at boot. A later start time is from an earlier boot.
    if state.get('active') and not 0 <= time.monotonic() - state['started'] <= 900:
        state['active'] = 'interrupted'
    state.pop('started', None)
    state['batch_enabled'] = os.getenv('BANK_BATCH') == '1'
    schedule = refresh_dir / 'schedule'
    if schedule.exists():
        if time.time() - schedule.stat().st_mtime < 900:
            state['schedule'] = json.loads(schedule.read_bytes())
        else:
            state['schedule_stale'] = True
    return state


def batch_request(change):
    if os.getenv('BANK_BATCH') != '1':
        raise ValueError
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(5)
        peer.connect(str(refresh_dir / 'request'))
        peer.sendall(b'batch')
        if peer.recv(16) != b'ready':
            raise Conflict
        peer.sendall(json.dumps(change).encode() + b'\n')
        line = peer.makefile('rb').readline(65536)
        if not line:
            raise OSError
        result = json.loads(line)
        if not result:
            raise Conflict
        return result


def request_refresh(client, change):
    global refresh_ticket
    if isinstance(change, dict) and change.get('action') == 'answer':
        return batch_request(change)
    # An optional reader limits the start to one entry of the proposed list.
    reader = change.get('reader') if isinstance(change, dict) and change.get('action') == 'prepare_batch' else None
    if change in ({'action': 'prepare'}, {'action': 'prepare_batch'}) or (
            isinstance(reader, str) and change == {'action': 'prepare_batch', 'reader': reader}):
        preview = batch_request({'action': 'preview'}) if change['action'] == 'prepare_batch' else {}
        if reader is not None and reader not in preview['readers']:
            raise Conflict
        code = secrets.token_urlsafe(32)
        refresh_ticket = (client, code, time.monotonic() + 60, preview.get('version'), reader)
        return {'nonce': code, 'readers': preview.get('readers')}
    if not isinstance(change, dict) or change.get('action') != 'confirm':
        raise ValueError
    if (not refresh_ticket or refresh_ticket[0] != client or time.monotonic() >= refresh_ticket[2]
            or not hmac.compare_digest(refresh_ticket[1], change.get('nonce', ''))):
        raise Conflict
    version, reader = refresh_ticket[3:]
    refresh_ticket = None
    if version:
        return batch_request(dict(action='submit', version=version, **({'reader': reader} if reader else {})))
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(5)
        peer.connect(str(refresh_dir / 'request'))
        peer.sendall(b'start')
        if peer.recv(16) != b'ready':
            raise Conflict
        peer.sendall(b'confirm')
        if peer.recv(16) != b'accepted':
            raise OSError
    return {'accepted': True}


class Tailscale(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/var/run/tailscale/tailscaled.sock')


def whois(peer):
    source = f'{peer[0]}:{peer[1]}'
    try:
        client = Tailscale('local-tailscaled.sock', timeout=5)
        try:
            client.request('GET', '/localapi/v0/whois?' + urlencode({'addr': source}))
            response = client.getresponse()
            if response.status != 200:
                raise ValueError
            return json.load(response)
        finally:
            client.close()
    except FileNotFoundError:
        return json.loads(subprocess.check_output(['tailscale', 'whois', '--json', source], timeout=5))


def static_file(path, stamp):
    font_digest = None
    if path == root / 'style.css' and os.getenv('BANK_FONT'):
        font = Path(os.environ['BANK_FONT'])
        try:
            _, font_digest, _ = asset_bytes(font, file_stamp(font), None)
        except OSError:
            pass
    return asset_bytes(path, stamp, font_digest)


@lru_cache(maxsize=32)
def asset_bytes(path, stamp, font_digest):
    body = path.read_bytes()
    if path == root / 'style.css':
        if font_digest:
            body = body.replace(b"url('/inter.ttf')", f"url('/inter.ttf?v={font_digest}')".encode())
        else:
            body = body.replace(b"url('/inter.ttf') format('truetype')", b"local('Inter')")
    compressed = gzip.compress(body, compresslevel=1) if len(body) > 1024 else None
    return body, hashlib.sha256(body).hexdigest(), compressed


def versioned_index():
    body = (root / 'index.html').read_bytes()
    for route in assets:
        if route == '/':
            continue
        path = root / route[1:]
        try:
            _, digest, _ = static_file(path, file_stamp(path))
        except FileNotFoundError:
            continue
        body = body.replace(f'"{route}"'.encode(), f'"{route}?v={digest}"'.encode())
    return body


class Server(ThreadingHTTPServer):
    # Up to Python 3.14 the default is five, which stalls bursts of parallel requests.
    request_queue_size = 128

    def handle_error(self, request, client_address):
        # Tracebacks can include private paths and request or ledger values.
        print(f'Request failed ({type(sys.exception()).__name__})', file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    timeout = 20
    # Headers and response bytes are separate writes, including on reused connections.
    disable_nagle_algorithm = True
    protocol_version = 'HTTP/1.1'
    error_message_format = """<!doctype html><html lang="de"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Bank Sinatra</title><h1>Bank Sinatra</h1>
        <p>Fehler %(code)d · %(explain)s</p></html>"""

    def send_error(self, code, message=None, explain=None):
        explanations = {400: 'Die Anfrage ist ungültig.', 403: 'Zugriff verweigert.',
                        404: 'Die Seite wurde nicht gefunden.',
                        415: 'Bitte sende UTF-8-JSON mit dem Typ application/json.',
                        409: 'Die Daten haben sich geändert. Bitte lade die Ansicht neu.',
                        503: 'Die Daten sind vorübergehend nicht verfügbar. Bitte versuche es später erneut.'}
        super().send_error(code, explain=explanations.get(code, 'Die Anfrage konnte nicht verarbeitet werden.'))

    def version_string(self):
        return 'Bank Sinatra'

    def send_response(self, code, message=None, cache='no-store'):
        super().send_response(code, message)
        # Other sites can embed these URLs from an authorized device. Keep the
        # referrer policy at same-origin: no-referrer would turn Origin into null.
        self.send_header('Cache-Control', cache)
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')

    @property
    def scheme(self):
        return 'https' if isinstance(self.connection, ssl.SSLSocket) else 'http'

    def log_request(self, code='-', size='-'):
        self.log_message('%s %s', self.command, code)

    def authorized(self):
        if self.headers.get('Host') not in self.server.hosts:
            return False
        principal = 'local'
        if token:
            if not (hmac.compare_digest(self.headers.get('Authorization', '').encode(), ('Bearer ' + token).encode())
                    or any(hmac.compare_digest(c.strip().encode(), ('bs=' + session).encode())
                           for c in self.headers.get('Cookie', '').split(';'))):
                return False
        else:
            try:
                who = whois(self.client_address)
                user, node = who['UserProfile'], who['Node']
                tag = os.getenv('OWNER_TAG')
                if user.get('LoginName') != os.environ['OWNER'] and not (tag and tag in (node.get('Tags') or [])):
                    return False
                principal = [user.get('ID'), user.get('LoginName'), node['ID']]
            except (OSError, HTTPException, subprocess.SubprocessError, KeyError, ValueError, TypeError, AttributeError):
                return False
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        self.observations = query.get('observations') == ['1']
        context = encoded([self.scheme, self.headers['Host'], principal, self.observations])
        self.scope = hmac.digest(cache_secret, b'scope:' + context, 'sha256').hex()
        return True

    def accepts_gzip(self):
        for entry in self.headers.get('Accept-Encoding', '').lower().split(','):
            name, *params = entry.split(';')
            if name.strip() == 'gzip':
                try:
                    return not params or 0 < float(params[0].strip().removeprefix('q=')) <= 1
                except ValueError:
                    return False
        return False

    def send(self, body, mime='application/json', *, compressed=False, status=200, immutable=False, year_blocks=False):
        if not compressed and len(body) > 1024 and self.accepts_gzip():
            body = gzip.compress(body, compresslevel=1)
            compressed = True
        self.send_response(status, cache='private, max-age=31536000, immutable' if immutable else 'no-store')
        if compressed:
            self.send_header('Content-Encoding', 'gzip')
        if year_blocks:
            self.send_header('Bank-Sinatra-Rows', 'years-v1')
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Content-Type', mime if mime.startswith(('font/', 'image/png')) else mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        view = memoryview(body)
        for offset in range(0, len(body), 65536):
            self.wfile.write(view[offset:offset + 65536])

    def login(self, failed=False):
        error = '<p id="error" role="alert">Zugangsschlüssel ungültig. Bitte versuche es erneut.</p>' if failed else ''
        state = ' aria-invalid="true" aria-describedby="error"' if failed else ''
        html = f"""<!doctype html><html lang="de"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Bank Sinatra</title><link rel="stylesheet" href="/style.css">
            <body class="login"><form method="post" action="/session">
            <h1>Bank Sinatra</h1>{error}<label>Zugangsschlüssel
            <input type="password" name="token" autocomplete="current-password" required autofocus{state}></label>
            <button>Anmelden</button></form></body></html>"""
        self.send(html.encode(), 'text/html', status=403 if failed else 200)

    def asset(self, path, mime, query=''):
        try:
            body, digest, compressed = static_file(path, file_stamp(path))
        except OSError:
            return self.send_error(404)
        if query.startswith('v=') and query != 'v=' + digest:
            return self.send_error(404)
        if compressed and self.accepts_gzip():
            return self.send(compressed, mime, compressed=True, immutable=query == 'v=' + digest)
        self.send(body, mime, immutable=query == 'v=' + digest)

    def do_GET(self):
        if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Length', '0') != '0':
            return self.send_error(400)
        try:
            url = urlsplit(self.path)
        except ValueError:
            return self.send_error(400)
        if token and url.path == '/style.css' and not url.query and self.headers.get('Host') in self.server.hosts:
            return self.asset(root / 'style.css', 'text/css')
        if not self.authorized():
            if token and url.path == '/' and self.headers.get('Host') in self.server.hosts:
                return self.login()
            return self.send_error(403)
        if url.path == '/api/v1/fints' and refresh_dir:
            try:
                result = refresh_status()
                if url.query == 'batch=1' and result['batch_enabled']:
                    result['batch'] = batch_request({'action': 'status'})
            except (Conflict, OSError, ValueError):
                return self.send_error(503)
            return self.send(json.dumps(result).encode())
        if url.path == '/api/v1/overview':
            try:
                with lock:
                    current = snapshot()
                    query = parse_qs(url.query)
                    result = dict(current.version(self.scope), profiles=current.overview(
                        query.get('unread') == ['all'], query.get('categories') == ['month']))
            except Changed:
                return self.send_error(503)
            try:
                schedule = refresh_status().get('schedule', {}) if refresh_dir else {}
                times = (datetime.fromisoformat(plan['next_at']).timestamp()
                         for plan in schedule.values() if plan.get('next_at') and not plan.get('paused'))
                result['next_at'] = min((t for t in times if t > time.time()), default=None)
            except (OSError, ValueError, TypeError):
                result['next_at'] = None
            return self.send(encoded(result))
        if url.path == '/api/v1/version':
            recent = self.observations and parse_qs(url.query, keep_blank_values=True).get('recent') == ['1']
            key = hmac.digest(cache_secret, b'cache:' + self.scope.encode(), 'sha256')
            try:
                with lock:
                    current = snapshot()
                    version = current.manifest(self.scope, self.observations)
                    if recent:
                        version['recent'] = current.recent()
                    body = encoded(dict(version, cache_key=base64.b64encode(key).decode()))
            except Changed:
                return self.send_error(503)
            return self.send(body)
        if url.path in ('/data', '/api/v1/data'):
            query = parse_qs(url.query, keep_blank_values=True)
            year = query.get('year', [''])[0]
            start = query.get('from_year', [year])[0]
            end = query.get('to_year', [year])[0]
            revision = query.get('revision', [None])[0]
            row_years = None
            if len(query.get('revision', [])) > 1 or len(query.get('row_years', [])) > 1:
                return self.send_error(400)
            if 'row_years' in query:
                if not revision or (start, end) != ('0001', '9999'):
                    return self.send_error(400)
                selection = query['row_years'][0]
                row_years = selection.split(',') if selection else []
            if start > end or not all(y.isascii() and y.isdigit() and len(y) == 4
                                      for y in (year, start, end, *(row_years or []))):
                return self.send_error(400)
            if row_years is not None:
                row_years = frozenset(map(int, row_years))
            compressed = self.accepts_gzip()
            try:
                with lock:
                    current = snapshot()
                    if revision is not None and revision != current.revision:
                        raise Conflict
                    body = current.payload(self.scope, start, end, compressed, self.observations, row_years)
                    if revision is not None and not current.valid():
                        raise Conflict
            except Conflict:
                return self.send_error(409)
            except (Changed, OSError, sqlite3.Error):
                return self.send_error(503)
            self.send(body, compressed=compressed, year_blocks=True)
        elif url.path == '/inter.ttf' and os.environ.get('BANK_FONT'):
            self.asset(Path(os.environ['BANK_FONT']), 'font/ttf', url.query)
        elif url.path == '/':
            self.send(versioned_index(), assets['/'])
        elif url.path in assets:
            self.asset(root / url.path[1:], assets[url.path], url.query)
        else:
            self.send_error(404)

    def read_body(self, size):
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError
        return body

    def do_POST(self):
        origin = self.headers.get('Origin')
        if self.headers.get('Host') not in self.server.hosts or (origin != self.scheme + '://' + self.headers['Host'] and
                (origin is not None or self.headers.get('X-Bank-Sinatra') != '1')):
            return self.send_error(403)
        try:
            if 'Transfer-Encoding' in self.headers or len(self.headers.get_all('Content-Length', [])) != 1:
                raise ValueError
            size = int(self.headers['Content-Length'])
            if not 0 < size <= 2097152:
                raise ValueError
            if token and self.path == '/session':
                supplied = parse_qs(self.read_body(size).decode()).get('token', [''])[0]
                if not hmac.compare_digest(supplied.encode(), token.encode()):
                    return self.login(failed=True)
                self.send_response(303)
                secure = '; Secure' if self.scheme == 'https' else ''
                self.send_header('Set-Cookie', f'bs={session}; HttpOnly; SameSite=Strict; Path=/{secure}')
                self.send_header('Location', '/')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if not self.authorized():
                return self.send_error(403)
            charset = self.headers.get_param('charset')
            if (self.headers.get_content_type() != 'application/json'
                    or charset is not None and str(charset).lower() != 'utf-8'):
                return self.send_error(415)
            change = json.loads(self.read_body(size))
            if self.path == '/api/v1/fints' and refresh_dir:
                if origin != self.scheme + '://' + self.headers['Host']:
                    return self.send_error(403)
                try:
                    with refresh_lock:
                        result = request_refresh((self.client_address[0], origin), change)
                except OSError:
                    return self.send_error(503)
                return self.send(json.dumps(result).encode())
            result = {}
            path = urlsplit(self.path).path
            delta = change.pop('delta', False)
            if type(delta) is not bool:
                raise ValueError
            with lock:
                updates = None
                if path == '/api/v1/categories':
                    if not valid(change['category']):
                        raise ValueError
                    current = snapshot()
                    updates = current.add_category(change['category'])
                elif path in ('/category', '/api/v1/category'):
                    current = snapshot()
                    updates = update(change, current)
                elif path == '/api/v1/transfer':
                    current = snapshot()
                    updates = update_transfer(change, current)
                elif path == '/api/v1/read':
                    result = snapshot().mark(change, self.scope, self.observations)
                elif path == '/api/v1/filters':
                    current = snapshot()

                    def save(updated):
                        nonlocal updates
                        updates = current.recategorize(updated)

                    result = cf.update(change, current.choices, lambda *a, **kw: current.data, save, Conflict,
                                       cache=current.filter_values)
                else:
                    return self.send_error(404)
                if updates is not None:
                    result = current.delta(self.scope, updates, delta, self.observations)
        except (Changed, OSError, sqlite3.Error):
            return self.send_error(503)
        except Conflict:
            return self.send_error(409)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            return self.send_error(400)
        self.send(encoded(result))


def start_tls():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(os.environ['BANK_TLS_CERT'], os.environ['BANK_TLS_KEY'])
    tls_port = int(os.environ['BANK_TLS_PORT'])
    if not 1 <= tls_port <= 65535 or tls_port == port:
        raise ValueError
    server = Server((address, tls_port), Handler)
    server.hosts = {f'{name.rsplit(":", 1)[0]}:{tls_port}' for name in hosts}
    if tls_port == 443:
        server.hosts.update(name.rsplit(':', 1)[0] for name in hosts)
    try:
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    except Exception:
        server.server_close()
        raise
    threading.Thread(target=server.serve_forever, daemon=True).start()


if __name__ == '__main__':
    server = Server((address, port), Handler)
    server.hosts = hosts
    if os.getenv('BANK_TLS_PORT'):
        try:
            start_tls()
        except (KeyError, OSError, ValueError) as error:
            server.server_close()
            sys.exit(f'Configured HTTPS listener unavailable ({type(error).__name__})')
    stop = threading.Event()
    worker = threading.Thread(target=maintain_cache, args=(stop,), daemon=True)
    worker.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        worker.join()
