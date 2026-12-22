"""Read the shared transaction export and produce explainable category suggestions."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import category_filters as cf


def account_key(account):
    fields = ['uuid', account['uuid']] if account.get('uuid') else [
        'account', account.get('bank_code'), account['number']]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def identity(row):
    identifier = 'paypal:' + row['paypal_payment'] if row.get('paypal_payment') else row['id']
    if not usable_reference(identifier):
        # A provider placeholder is not a stable payment ID. Never reuse
        # the previous ambiguous key across parties or booking states.
        identifier = ['unreferenced', row['booked'], row.get('name'), row.get('purpose'),
                      row.get('counterparty_account'), row.get('end_to_end_reference'),
                      row.get('mandate_reference'), row.get('creditor_id')]
    fields = [row['account_number'], row['account'], identifier, row['booking_date'],
              format(Decimal(str(row['amount'])), '.2f'), row['currency']]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def usable_reference(value):
    token = ''.join(c for c in str(value or '').strip().casefold().removeprefix('ais:') if c.isalnum())
    return bool(token.strip('0')) and token not in {
        'notprovided', 'notavailable', 'none', 'null', 'unknown',
        'nonref', 'noref', 'na', 'nichtangegeben', 'nichtvorhanden'}


def settlement_hint(row):
    """Keep enough evidence for a changed booking id without storing bank text in choices."""
    base = [row['account_number'], row['account'], row['currency'], format(Decimal(str(row['amount'])), '.2f')]
    merchant = ' '.join((row['name'] or '').casefold().split())
    def digest(kind, value):
        return hashlib.sha256(json.dumps([kind, *base, value]).encode()).hexdigest()
    hint = dict(day=row['booking_date'], reference=digest('id', row['id']) if usable_reference(row['id']) else None,
                merchant=digest('name', merchant) if usable_reference(merchant) else None)
    # Only versioned, corroborated references count. Older unversioned
    # lists and hints ('settlement_references', 'additional') are ignored.
    if row.get('corroborated_references') and not row.get('source_conflict'):
        hint['corroborated'] = row['corroborated_references']
    return hint


def references(hint):
    return {token for token in (hint['reference'], *hint.get('corroborated', ())) if token}


def settlements(records, hints, pinned=None):
    """Match both read state and categories by the same reciprocal evidence."""
    pinned = pinned or {}
    if not hints and not pinned:
        return {}
    dates = {prior: date.fromisoformat(h['day']).toordinal() for prior, h in hints.items() if prior not in pinned}
    days = {day for start in dates.values() for day in range(start, start + 8)}
    present = Counter()
    candidates = defaultdict(list)
    for key, row in records:
        present[key] += 1
        if not days or row.get('observation_only'):
            continue
        day = date.fromisoformat(row['booking_date']).toordinal()
        if day not in days:
            continue
        hint = settlement_hint(row)
        for token in references(hint) | {hint['merchant']}:
            if token:
                candidates[token].append((key, day, row['booked'], bool(row.get('source_conflict'))))
    claims = defaultdict(set)
    for prior, key in pinned.items():
        if prior not in present:
            claims[key].add(prior)
    for prior, start in dates.items():
        if prior in present:
            continue
        hint = hints[prior]
        refs = references(hint)
        # A known reference vetoes a match by merchant alone. Conflicting
        # records still compete, but cannot receive a new decision.
        matches = {(key, booked, conflict) for token in refs or {hint['merchant']}
                   for key, day, booked, conflict in candidates.get(token, ()) if 0 <= day - start <= 7}
        if len(matches) == 1:
            (key, booked, conflict), = matches
            if not conflict and (refs or booked):
                claims[key].add(prior)
    return {key: next(iter(owners)) for key, owners in claims.items() if len(owners) == 1 and present[key] == 1}


def sole_claims(rows, field, choices):
    """A decision that several bookings refer to stays unresolved."""
    claims = defaultdict(list)
    for row in rows:
        if row.get(field) in choices:
            claims[row[field]].append(row)
    return {prior: identity(group[0]) for prior, group in claims.items() if len(group) == 1}


def settled_choices(rows, choices, previous=None, *, sensitive=None, confirmed=None):
    """Only the publisher can establish a new link from a previous publication."""
    saved = {k[8:]: v for k, v in choices.items() if k.startswith('pending:') and k[8:] in choices}
    origins = sole_claims(rows, 'decision_origin', choices)
    hints, pinned = {}, {}
    if previous is None:
        # The viewer consumes published decisions. A missing link must stay
        # unresolved even when a later import leaves only one candidate.
        pinned = sole_claims(rows, 'settled_from', choices)
    elif saved:
        predecessors = defaultdict(list)
        pending_refs = Counter()
        current_pending = {identity(r) for r in rows if not r['booked']}
        for row in previous:
            prior = row.get('settled_from')
            if not row['booked']:
                # Count every competing authorization, including undecided
                # ones. An explicit local choice outranks an older alias.
                pending_refs.update(references(settlement_hint(row)))
                own = identity(row)
                if own in choices:
                    prior = own
            if prior in saved:
                predecessors[prior].append(row)
        for prior, group in predecessors.items():
            if len(group) != 1:
                continue
            row, = group
            if row['booked']:
                # Preserve an already confirmed association on the same booking.
                pinned[prior] = identity(row)
            elif not row.get('source_conflict'):
                hint = settlement_hint(row)
                refs = references(hint)
                # Never create a category link from a merchant name alone.
                # Only a previously confirmed link can outlive its evidence.
                if row.get('settled_from') == prior and identity(row) in current_pending:
                    pinned[prior] = identity(row)
                extra = references(saved[prior]) - refs
                if ((refs or extra) and all(pending_refs[t] == 1 for t in refs)
                        and not any(pending_refs[t] for t in extra)):
                    hint['merchant'] = None
                    hint['corroborated'] = sorted((refs | extra) - {hint['reference']})
                    hints[prior] = hint
    pinned.update(origins)
    if not hints and not pinned:
        return choices, {}
    links = settlements(((identity(r), r) for r in rows), hints, pinned)
    if confirmed is not None:
        confirmed.update(links)
    if sensitive is not None:
        # A local override can mask an existing alias until that override is removed.
        sensitive.update(links)
        sensitive.update(links.values())
    if hints:
        for row in rows:
            if row['booked'] or row.get('source_conflict'):
                continue
            key = identity(row)
            prior = key if key in choices else links.get(key, key)
            if prior in hints:
                current = settlement_hint(row)
                extra = (references(hints[prior]) | references(current)) - {current['reference']}
                if extra:
                    row['corroborated_references'] = sorted(extra)
    aliases = {key: prior for key, prior in links.items() if key not in choices}
    return {**choices, **{key: choices[prior] for key, prior in aliases.items()}}, aliases


def rule_key(row):
    if row.get('paypal_status') or cf.is_summary(row):
        return None
    merchant = ' '.join((row['name'] or '').casefold().split())
    if not row['booked'] or not merchant or merchant.startswith(('paypal', 'klarna', 'sumup')):
        return None
    fields = [row['account_number'], row['account'], merchant, row['currency'], Decimal(str(row['amount'])) < 0]
    return 'rule:' + hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def previous_names(accounts):
    """Earlier names of renamed accounts, newest first, as the writer keeps them (WRITER.md)."""
    return {(a['name'], a['number']): a['previous_names'] for a in accounts if a.get('previous_names')}


def rule_keys(row, renamed=None):
    """The rule key of `row`, then the keys the same rule had under earlier account names."""
    key = rule_key(row)
    if key is None:
        return []
    earlier = (renamed or {}).get((row['account'], row['account_number']), ())
    return list(dict.fromkeys([key, *(rule_key(dict(row, account=name)) for name in earlier)]))


def effective_rule(row, choices, renamed=None):
    """The current name's rule wins. Otherwise an owner's rule from an earlier name applies."""
    keys = rule_keys(row, renamed)
    return next((k for k in keys if k in choices), keys[0] if keys else None)


def apply(row, choices, key=None, renamed=None):
    """Keep the upstream value reversible, including across bank-only refreshes."""
    if not choices and 'original_category' not in row:
        return False
    choice = choices.get(key or identity(row))
    if not choice and not row.get('original_category', row['category']):
        choice = choices.get(effective_rule(row, choices, renamed))
    if choice:
        row.setdefault('original_category', row['category'])
        row['category'] = choice
        return True
    if 'original_category' in row:
        row['category'] = row.pop('original_category')
        return True
    return False


def read(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line, parse_float=Decimal)


def provenance(row):
    """Only per-entry evidence can identify a direct observation."""
    identifier = row['id']
    if str(identifier).startswith('paypal-funding:'):
        return dict(source='Berechnet', sources=['Berechnet'], enriched_by=[])
    imported = type(identifier) is int or row.get('also_imported')
    method = row.get('direct_source')
    if not method and isinstance(identifier, str):
        prefix, _, suffix = identifier.partition(':')
        if suffix and prefix in ('ais', 'tr', 'paypal'):
            method = 'PSD2'
        elif suffix and prefix == 'miles':
            method = 'FinTS'
        elif suffix and prefix in ('amex', 'amazon', 'schwaebisch', 'advanzia', 'raisin', 'sutor'):
            method = 'Portal'
    enriched = list(row.get('enriched_by') or [])
    additional = list(row.get('additional_sources') or [])
    if row.get('paypal_payment') and imported:
        if row.get('paypal_verified'):
            if method:
                additional.append('PSD2')
            else:
                method = 'PSD2'
        elif 'PSD2' not in enriched:
            enriched.append('PSD2')
    sources = list(dict.fromkeys(m for m in [method, *additional] if m in ('FinTS', 'PSD2', 'Portal')))
    if imported:
        sources.append('MoneyMoney')
    return dict(source=(sources or ['Import'])[0], sources=sources, enriched_by=enriched)


def merchant_group(row):
    return (row['account'], row['account_number']), (row['name'] or '').strip().casefold(), Decimal(row['amount']) < 0


class CategoryIndex:
    """Reproject decisions that cannot change settlements, transfers or PayPal links."""
    def __init__(self):
        self.raw = {}
        self.duplicates = []
        self.groups = defaultdict(list)
        self.rules = defaultdict(set)
        self.sensitive = set()
        self.owner_rules = ()

    def prepare(self, rows, accounts, keys, summaries, extra_categories, owner_rules=()):
        self.accounts = accounts
        self.owner_rules = owner_rules
        self.renamed = previous_names(accounts)
        self.catalog = {tuple(c) for c in extra_categories if c}
        wallets = {(a['name'], a['number']) for a in accounts if a['type'] == 'PayPal'}
        # Capture eligibility before any owner decisions, including both sides
        # of potential transfers. Subsets alone cannot identify the opposite leg.
        original = []
        for r in rows:
            if not r.get('paypal_status') and 'original_category' in r:
                r = dict(r, category=r['original_category'])
            original.append(r)
        eligible = [r.copy() for r in original]
        cf.apply(eligible, accounts, {}, summaries={id(b) for a, b in zip(rows, eligible) if id(a) in summaries})
        self.blocked = {keys[id(r)] for r, base in zip(rows, eligible) if base.get('filter_protected')}
        for r in rows:
            key = keys[id(r)]
            if id(r) not in summaries and r['booked']:
                self.groups[merchant_group(r)].append(key)
            if (r.get('paypal_status') or (r['account'], r['account_number']) in wallets or r.get('decision_origin')
                    or 'paypal' in ((r['name'] or '') + ' ' + (r['purpose'] or '')).casefold()):
                self.sensitive.add(key)
                self.sensitive.add(rule_key(dict(r, paypal_status=None)))
                self.sensitive.update(rule_keys(dict(r, paypal_status=None), self.renamed))
            if r.get('decision_origin'):
                self.sensitive.add(r['decision_origin'])

    def project(self, rows, choices, changed):
        if not self.raw or None in rows.values() or self.sensitive.intersection(changed):
            return None
        targets = {k for k in changed if k in rows}
        for k in changed:
            targets.update(self.rules.get(k, ()))
        if any(rows[k].get('settled_from') for k in targets):
            return None
        if cf.KEY in changed:
            targets.update(k for k, r in rows.items() if not r.get('filter_protected')
                           and (not r['category'] or r.get('filter_id')))
        work = {k: self.raw[k].copy() for k in targets}
        cf.reset(work.values())
        for k, r in work.items():
            # An account rule leaves no source value on a booking that had no category.
            # A rechecked one keeps it in original_category, which apply() restores.
            if r.pop('owner_rule', None) and 'original_category' not in r:
                r['category'] = []
            if not r.get('paypal_status'):
                apply(r, choices, k, self.renamed)
        if self.owner_rules:
            cf.owner_rules(self.owner_rules, work.values(), choices, {id(r): k for k, r in work.items()},
                           {id(r) for k, r in work.items() if rows[k].get('statement_summary')})
        for k, r in work.items():
            if k in self.blocked and not r['category']:
                r['filter_protected'] = True
        cf.apply([r for k, r in work.items() if k not in self.blocked], self.accounts, choices, summaries=set())
        updates, groups = {}, set()
        for k, raw in work.items():
            old = rows[k]
            row = old.copy()
            if raw.get('counterparty_account') and (old['category'] == ['Umbuchungen']) != (raw['category'] == ['Umbuchungen']):
                return None
            for field in ('category', 'original_category', 'filter_id', 'filter_ids', 'filter_conflict', 'filter_protected',
                          'owner_rule'):
                if field in raw:
                    row[field] = raw[field]
                else:
                    row.pop(field, None)
            if not raw.get('paypal_status'):
                row['manual'] = k in choices
            if row.get('rule_id'):
                # As in load(): a rule under an earlier account name applies until one exists
                # under the current name, so the effective rule can change with `choices`.
                rule = effective_rule(raw, choices, self.renamed)
                row.update(rule_id=rule, rule=choices.get(rule), automatic=rule in choices and not row['manual']
                           and not raw.get('original_category', raw['category']))
            if row != old:
                updates[k] = row
                groups.add(merchant_group(raw))
        for group in groups:
            peers = [updates.get(k, rows[k]) for k in self.groups[group]]
            prior = [tuple(r['category']) for r in peers if r['category'] and r['category'][0] != 'Umbuchungen']
            suggest = group[1] and len(prior) >= 3 and len(set(prior)) == 1
            for r in peers:
                if r.get('paypal_status'):
                    continue
                row = r.copy()
                row.pop('suggestion', None)
                row.pop('matches', None)
                if not row['category']:
                    if row.get('pair_key'):
                        row['suggestion'] = ['Umbuchungen']
                    elif suggest:
                        row.update(suggestion=prior[0], matches=len(prior))
                if r != row:
                    updates[r['key']] = row
        return updates


def load(folder: Path, year, choices, extra_categories=(), reader=read,
         selected_years=None, year_range=None, metadata=None, category_index=None, cards=None, owner_rules=()):
    all_accounts = list(reader(folder / 'Konten.jsonl'))
    if cards:
        all_accounts.extend(cards['accounts'])
    if len({(a['name'], a['number']) for a in all_accounts}) != len(all_accounts):
        raise ValueError('Ambiguous account name and number in export')
    accounts = [a for a in all_accounts if 'Gelöscht' not in a['group']]
    active = {(a['name'], a['number']): dict(account_key=account_key(a), group_path=a['group'] or ['Konten'])
              for a in accounts}
    if len({a['account_key'] for a in active.values()}) != len(active):
        raise ValueError('Ambiguous active account key in export')
    years = sorted([int(f.stem) for f in folder.glob('[0-9][0-9][0-9][0-9].jsonl')], reverse=True)
    records, categories = [], {tuple(c) for c in extra_categories if c}
    history = defaultdict(list)
    amounts = defaultdict(lambda: defaultdict(list))
    known_transfers = set()
    # A range filters output only. Suggestions and their validation on save
    # must use the same history even when the save targets just one year.
    rows = [r for y in years
            for r in reader(folder / f'{y}.jsonl') if (r['account'], r['account_number']) in active]
    if cards:
        for row in cards['rows']:
            row['amount'] = Decimal(row['amount'])
            rows.append(row)
        years = sorted(set(years) | {int(r['booking_date'][:4]) for r in cards['rows']}, reverse=True)
    cf.reset(rows)
    choices, aliases = settled_choices(rows, choices, sensitive=category_index.sensitive if category_index else None)
    snapshot_path = os.environ.get('PAYPAL_WINDOW')
    snapshot = None
    if snapshot_path and Path(snapshot_path).is_file():
        snapshot = json.loads(Path(snapshot_path).read_bytes())
        project_paypal(snapshot, accounts, rows, choices, preview=True, aliases=aliases)
        years = sorted(set(years) | {date.fromisoformat(p['day']).year for p in snapshot['payments']}, reverse=True)
    else:
        retired_purchases(rows, choices, aliases)
    if year_range is not None:
        selected_years = {y for y in years if year_range[0] <= y <= year_range[1]}
    selected = {f'{int(y):04d}' for y in selected_years} if selected_years is not None else {f'{int(year):04d}'}
    summaries = {id(r) for r in rows if cf.closing_summary(r)}
    keys = {id(r): identity(r) for r in rows}
    if category_index is not None:
        category_index.prepare(rows, accounts, keys, summaries, extra_categories, owner_rules)
        category_index.sensitive.update(aliases.values())
    renamed = previous_names(accounts)
    for row in rows:
        if not row.get('paypal_status'):
            apply(row, choices, keys[id(row)], renamed)
    if owner_rules:
        cf.owner_rules(owner_rules, rows, choices, keys, summaries)
    cf.apply(rows, accounts, choices, summaries=summaries)
    for row in rows:
        if row['booking_date'][:4] in selected:
            records.append(row)
        category = tuple(row['category'])
        if category:
            categories.add(category)
        if id(row) in summaries:
            continue
        amount = Decimal(row['amount'])
        if category == ('Umbuchungen',) and row.get('counterparty_account'):
            known_transfers.add(frozenset((row['account_number'], row['counterparty_account'])))
        if row['booked'] and category and category[0] != 'Umbuchungen':
            group = merchant_group(row)
            if group[1]:
                history[group].append(category)
        if row['booked'] and amount:
            amounts[row['currency'], amount][date.fromisoformat(row['booking_date']).toordinal()].append(row)

    def candidates(row):
        days = amounts.get((row['currency'], -row['amount']))
        if not days:
            return
        day = date.fromisoformat(row['booking_date']).toordinal()
        for other in (r for near in range(day - 3, day + 4) for r in days.get(near, ())):
            if (other['account'], other['account_number']) == (row['account'], row['account_number']):
                continue
            if frozenset((row['account_number'], other['account_number'])) not in known_transfers:
                continue
            if any(a.get('counterparty_account') and a['counterparty_account'] == b['account_number']
                   for a, b in [(row, other), (other, row)]):
                yield other

    # Roll back booked cash flows only for accounts with a booked closing balance.
    closing = {}
    for a in accounts:
        method = (a.get('direct') or {}).get('method')
        card = a['type'] == 'Kreditkarte' and method == 'FinTS'
        if not card and a['type'] not in ('Girokonto', 'Sparkonto'):
            continue
        if (len(a['balances']) != 1
                or a.get('available_at') or method not in ('PSD2', 'FinTS')):
            continue
        b = a['balances'][0]
        closing[a['name'], a['number'], b['currency']] = Decimal(b['amount'])
    by_day = defaultdict(Counter)
    for r in rows:
        k = r['account'], r['account_number'], r['currency']
        if r['booked'] and k in closing and id(r) not in summaries:
            by_day[r['booking_date']][k] += Decimal(r['amount'])
    day_balances = {}
    for day in sorted(by_day, reverse=True):
        for k, amount in by_day[day].items():
            day_balances[day, k] = str(closing[k])
            closing[k] -= amount

    result = []
    for row in records:
        key = keys[id(row)]
        item = {k: row[k] for k in ('account', 'booking_date', 'name', 'purpose', 'currency', 'booked', 'category')}
        item.update(active[row['account'], row['account_number']])
        for field in ('return_reason', 'source_conflict', 'value_date', 'counterparty_account', 'counterparty_bank', 'comment',
                      'booking_text', 'creditor_id', 'end_to_end_reference', 'mandate_reference',
                      'paypal_status', 'paypal_payment', 'observation_only', 'pair', 'pair_key', 'original_category',
                      'filter_id', 'filter_ids', 'filter_conflict', 'filter_protected', 'owner_rule'):
            if field in row:
                item[field] = row[field]
        item.update(provenance(row))
        if metadata is not None:
            if category_index is not None and key in metadata:
                if metadata[key] is not None:
                    category_index.duplicates.append((key, metadata[key]))
                category_index.duplicates.append((key, row))
            metadata[key] = row if key not in metadata else None
        balance = day_balances.get((row['booking_date'], (row['account'], row['account_number'], row['currency'])))
        item.update(key=key, amount=str(row['amount']), manual=key in choices)
        if id(row) in summaries:
            item['statement_summary'] = True
            result.append(item)
            continue
        if balance is not None and row['booked']:
            item['day_balance'] = balance
        if key in aliases:
            item['settled_from'] = aliases[key]
        # Offer the rule the owner already set, also under an earlier account name.
        rule = effective_rule(row, choices, renamed)
        if rule:
            if category_index is not None:
                for alias in rule_keys(row, renamed):
                    category_index.rules[alias].add(key)
            item.update(can_rule=True, rule_id=rule, rule=choices.get(rule),
                        automatic=rule in choices and key not in choices and not row.get('original_category', row['category']))
        if row['booked'] and not row.get('paypal_status'):
            matches = list(candidates(row))
            if len(matches) == 1 and len(list(candidates(matches[0]))) == 1:
                item['pair'] = matches[0]['account']
                item['pair_key'] = keys[id(matches[0])]
                if not row['category']:
                    item['suggestion'] = ['Umbuchungen']
            elif not row['category']:
                prior = history[merchant_group(row)]
                if len(prior) >= 3 and len(set(prior)) == 1:
                    item.update(suggestion=prior[0], matches=len(prior))
        result.append(item)
    data = dict(years=years, accounts=[dict(**active[a['name'], a['number']], name=a['name'], group=(a['group'] or ['Konten'])[0], updated=a['refreshed_at'],
                booked_balance=any((a['name'], a['number'], b['currency']) in closing for b in a['balances']),
                balances=a['balances'], direct=a.get('direct'), available=a.get('available'), available_at=a.get('available_at')) for a in accounts], rows=sorted(result[::-1], key=lambda r: r['booking_date'], reverse=True), categories=sorted(categories))
    data['loaded_years'] = [y for y in years if f'{y:04d}' in selected]
    data['filters'] = cf.filters(choices)
    if snapshot:
        data['paypal'] = paypal_matches(snapshot, selected, result)
    return data


def paypal_archive(snapshot, rows):
    """Keep retired payment graphs intact, including debits booked after the window boundary."""
    active = {p['id'] for p in snapshot['payments'] if p.get('id')}
    start = snapshot.get('window_start')
    archived, debits = set(), set()
    for row in rows:
        event = row.get('paypal_payment') or row.get('paypal_event')
        if not event and str(row['id']).startswith(('paypal:', 'paypal-funding:')):
            event = row['id'].partition(':')[2]
        if not event or event in active or (start and row['booking_date'] >= start):
            continue
        archived.add(id(row))
        if row.get('paypal_payment') and row.get('pair_key'):
            debits.add(row['pair_key'])
    # Older publications linked the legs only by their paired keys.
    for row in rows:
        if row.get('paypal_status') and (row.get('pair_key') in debits or identity(row) in debits):
            archived.add(id(row))
    return archived


def payment_value(payment):
    return abs(Decimal(payment['amount'])) * (1 if payment.get('credit') else -1)


def funds(payment, row):
    """A booked PayPal debit of the same amount within seven days, including the day of the purchase."""
    return (row['booked'] and row['currency'] == payment['currency'] and Decimal(row['amount']) == payment_value(payment)
            and 0 <= (date.fromisoformat(row['booking_date']) - date.fromisoformat(payment['day'])).days <= 7
            and 'paypal' in ((row['name'] or '') + ' ' + (row['purpose'] or '')).casefold())


def paypal_candidates(snapshot, rows, wallet, archived=()):
    """Only booked, mutually unique, same-currency funding is eligible. A published match keeps its debit.

    `archived` are the rows of payments outside the window. They still hold their debits.
    """
    retired = {r['paypal_payment']: dict(id=r['paypal_payment'], day=r['booking_date'], currency=r['currency'], amount=r['amount'])
               for r in archived if r.get('paypal_payment') and r.get('paypal_status') == 'matched'}
    funding = defaultdict(list)
    for r in [*rows, *(r for r in archived if r.get('paypal_event') in retired)]:
        if r['booked'] and (r['account'], r['account_number']) != wallet:
            funding[r['currency'], Decimal(r['amount']), r['booking_date']].append(r)
    payments, taken = [], set()
    for payment in [*snapshot['payments'], *retired.values()]:
        value, day = payment_value(payment), date.fromisoformat(payment['day'])
        candidates = [r for n in range(8) for r in funding.get((payment['currency'], value, str(day + timedelta(n))), ())
                      if funds(payment, r)]
        published = [r for r in candidates if payment.get('id') and r.get('paypal_status') == 'matched'
                     and r.get('paypal_event') == payment['id']]
        taken.update(id(r) for r in published)
        payments.append((payment, value, candidates, published))
    uses = Counter(id(r) for _, _, candidates, published in payments if not published for r in candidates)
    matches, holders = [], {}
    for _, _, candidates, published in payments:
        free = published or [r for r in candidates if id(r) not in taken]
        matches.append(free[0] if len(free) == 1 and (published or uses[id(free[0])] == 1) else None)
        if matches[-1]:
            holders[id(matches[-1])] = candidates

    def competing(candidates):
        """Whether another assignment of the matched debits would leave one for this payment."""
        seen, queue = set(), list(candidates)
        for r in queue:
            if id(r) not in holders:
                return True
            if id(r) not in seen:
                seen.add(id(r))
                queue.extend(holders[id(r)])
        return False

    for (payment, value, candidates, published), match in zip(payments[:len(snapshot['payments'])], matches):
        status = 'matched' if match else 'ambiguous' if competing(candidates) else 'unmatched'
        if match and match.get('source_conflict') and not published:
            status = 'review'
        elif payment.get('credit'):
            status = 'refund'
        elif not payment.get('id') or payment.get('code') != 'PAYMENT' or not value:
            status = 'review'
        elif payment['currency'] != 'EUR':
            status = 'currency'
        elif status == 'unmatched' and any(Decimal(b['amount']) for b in snapshot.get('balances', [])
                                           if b['currency'] == payment['currency']):
            status = 'balance'
        yield payment, value, match, status


def separated(funding, transfer, choices, aliases, renamed):
    """An explicit decision or a merchant rule for a funding leg breaks the match."""
    key = identity(funding)
    return bool(key in choices and 'pending:' + aliases.get(key, key) not in choices
                or effective_rule(dict(funding, paypal_status=None), choices, renamed) in choices
                or transfer and identity(transfer) in choices)


def merchant(name):
    return ' '.join((name or '').casefold().split())


def wallet_purchase(bookings, name, others):
    """The wallet's own booking of a purchase: [booking], [] if it has none yet, None if unclear.

    `others` are the merchants of all equal payments of that day. Equal bookings of one
    merchant are interchangeable. Different ones are not.
    """
    found = ([r for r in bookings if merchant(r['name']) == merchant(name)]
             or [r for r in bookings if merchant(r['name']) not in others])
    if (any(r.get('booking_text') not in ('Payment', 'Purchase') for r in found)
            or len({merchant(r['name']) for r in found}) > 1):
        return None
    return sorted(found, key=lambda r: str(r['id']))[:1]


def wallet_transfer(bookings):
    """The wallet's own booking of the funding, with the same results as wallet_purchase."""
    found = [r for r in bookings if r.get('booking_text') == 'Transfer']
    if not found and any(not r.get('booking_text') for r in bookings):
        return None
    return sorted(found, key=lambda r: str(r['id']))[:1]


def published_matches(snapshot, rows, wallet, choices, aliases, renamed):
    """Published matches that still hold, with their wallet bookings: {payment id: (purchase, transfer)}.

    Another equal payment, debit or refund does not undo a match while the payment and its debit
    exist, not even if sources disagree about the number of equal debits. The wallet's own bookings
    can arrive later. Without a clear counterpart there, the match ends rather than count twice.
    """
    def link(row):
        return row.get('paypal_payment') or row.get('paypal_event')
    ids = Counter(p.get('id') for p in snapshot['payments'])
    payments = {p['id']: p for p in snapshot['payments'] if p.get('id') and ids[p['id']] == 1}
    debits, bookings, merchants = defaultdict(list), defaultdict(list), defaultdict(set)
    for payment in payments.values():
        merchants[payment['day'], payment['currency'], payment_value(payment)].add(merchant(payment.get('merchant')))
    for row in rows:
        if (row['account'], row['account_number']) == wallet:
            if row['booked'] and not str(row['id']).startswith(('paypal:', 'paypal-funding:')):
                bookings[row['booking_date'], row['currency'], Decimal(row['amount'])].append(row)
        elif row.get('paypal_status') == 'matched' and row.get('paypal_event') in payments:
            debits[row['paypal_event']].append(row)
    claimed = {id(row) for group in bookings.values() for row in group if link(row) in payments}
    result = {}
    for key in sorted(debits, key=lambda k: (payments[k]['day'], k)):
        payment, value = payments[key], payment_value(payments[key])
        if len(debits[key]) != 1 or not funds(payment, debits[key][0]) or payment.get('code') != 'PAYMENT':
            continue
        slot = payment['day'], payment['currency'], value
        opposite = bookings[payment['day'], payment['currency'], -value]
        purchases = ([r for r in bookings[slot] if r.get('paypal_payment') == key]
                     or wallet_purchase([r for r in bookings[slot] if id(r) not in claimed],
                                        payment.get('merchant'), merchants[slot]))
        transfers = ([r for r in opposite if r.get('paypal_event') == key and not r.get('paypal_payment')]
                     or wallet_transfer([r for r in opposite if id(r) not in claimed]))
        if purchases is None or transfers is None:
            continue
        purchase, transfer = (next(iter(found), None) for found in (purchases, transfers))
        if separated(debits[key][0], transfer, choices, aliases, renamed):
            continue
        if purchase:
            imported = identity(dict(purchase, paypal_payment=None))
            if imported in choices and aliases.get(imported) != identity(dict(purchase, paypal_payment=key)):
                continue
        claimed.update(id(r) for r in (purchase, transfer) if r)
        result[key] = purchase, transfer
    return result


def paypal_matches(snapshot, selected, rows):
    observed = {r['paypal_payment']: r for r in rows if r.get('paypal_payment')}
    payments = []
    for payment in snapshot['payments']:
        if payment['day'][:4] not in selected:
            continue
        row = observed.get(payment.get('id'), {})
        status = row.get('paypal_status', 'review')
        payments.append(dict(payment, source=row.get('pair') if status == 'matched' else None,
                             observation_only=not row or bool(row.get('observation_only')),
                             ambiguous=status == 'ambiguous', status=status))
    return dict(as_of=snapshot['as_of'], payments=payments, balances=snapshot.get('balances', []))


def source_category(row):
    """Linked rows skip apply(). Never keep a choice or rule projected by an earlier publication."""
    if 'original_category' in row:
        row['category'] = row.pop('original_category')


def purchase_category(purchase, funding, own, inherited, choices, aliases):
    """The owner's decision, then the purchase's own source category, then the one of its funding debit."""
    key = identity(purchase)
    if funding:
        debit = identity(funding)
        origin = aliases.get(debit, debit)
        if 'pending:' + origin in choices:
            # A choice on the pending debit describes the purchase. Retain one
            # expense and keep the eventual funding legs as internal transfers.
            selected = choices[origin]
            choices.pop(debit, None)
            aliases.pop(debit, None)
            if key not in choices and selected != ['Umbuchungen']:
                choices[key] = selected
                aliases[key] = origin
    if key in choices:
        return choices[key]
    # A transfer category describes the funding leg, not what was bought.
    if own in ([], ['Automatisch', 'PayPal']) and inherited and inherited[0] != 'Umbuchungen':
        return inherited
    return own


def retired_purchases(rows, choices, aliases):
    """Payments outside the window keep their links, but the owner can still decide on the purchase.

    The published category may be an earlier decision or a transfer category.
    Both legs keep their source category in paypal_original.
    """
    debits = {}
    for row in rows:
        if row.get('paypal_status') == 'matched' and not row.get('paypal_payment'):
            debits[identity(row)] = row
            debits[row.get('paypal_event'), Decimal(row['amount'])] = row
    for row in rows:
        if not row.get('paypal_payment'):
            continue
        funding, inherited = None, []
        if row.get('paypal_status') == 'matched':
            funding = debits.get((row['paypal_payment'], Decimal(row['amount']))) or debits.get(row.get('pair_key'))
            # Without its debit, for example on a deleted account, only the published category is left.
            inherited = funding.get('paypal_original', []) if funding else row['category']
        own = row.get('paypal_original', row['category'])
        row.pop('original_category', None)
        row['category'] = purchase_category(row, funding, own, inherited, choices, aliases)


def project_paypal(snapshot, accounts, rows, choices, *, preview=False, aliases=None):
    """Publish booked payments once, deriving only the wallet side of external funding."""
    if aliases is None:
        aliases = {}
    archived = paypal_archive(snapshot, rows)
    retired_purchases([r for r in rows if id(r) in archived], choices, aliases)
    wallets = [a for a in accounts if a.get('type') == 'PayPal' and 'Gelöscht' not in a['group']]
    if len(wallets) != 1:
        return
    wallet, = wallets
    binding = wallet['name'], wallet['number']
    wallet['direct'] = dict(method='PSD2', at=snapshot['as_of'], scope='payments', capabilities=['payments', 'expected_balance'])
    if snapshot.get('balances') and snapshot['as_of'] > (wallet.get('refreshed_at') or ''):
        balances = [dict(b, amount=Decimal(b['amount'])) for b in snapshot['balances']]
        balances.sort(key=lambda b: b['currency'] != wallet.get('currency'))
        wallet.update(balances=balances, refreshed_at=snapshot['as_of'])
    if not snapshot['payments'] and not snapshot.get('window_start'):
        return
    rows[:] = [r for r in rows if id(r) in archived or (r['account'], r['account_number']) != binding
               or not str(r['id']).startswith(('paypal:', 'paypal-funding:'))]
    def unlink(row):
        if row.pop('paypal_status', None):
            for field in ('pair', 'pair_key', 'paypal_payment', 'paypal_verified', 'paypal_event'):
                row.pop(field, None)
            row['category'] = row.pop('paypal_original')

    current = [r for r in rows if id(r) not in archived]
    renamed = previous_names(accounts)
    kept = published_matches(snapshot, current, binding, choices, aliases, renamed)
    decided = [(row, identity(row)) for row in current if row.get('paypal_payment') and identity(row) in choices]
    for row in current:
        if row.get('paypal_event') not in kept:
            unlink(row)
    events = list(paypal_candidates(snapshot, current, binding, [r for r in rows if id(r) in archived]))
    claimed = {id(row) for pair in kept.values() for row in pair if row}
    by_value = defaultdict(list)
    for row in current:
        unlink(row)
        if (row['account'], row['account_number']) == binding and row['booked'] and id(row) not in claimed:
            by_value[row['booking_date'], row['currency'], Decimal(row['amount'])].append(row)
    counts = Counter((p['day'], p['currency'], amount) for p, amount, _, _ in events if p.get('id') not in kept)
    ids = Counter(p.get('id') for p, *_ in events)
    for p, amount, funding, status in events:
        if not p.get('id') or ids[p['id']] != 1:
            continue
        key = p['day'], p['currency'], amount
        if p['id'] in kept:
            purchases, transfers = ([row] if row else [] for row in kept[p['id']])
        else:
            purchases = by_value[key]
            transfers = by_value[p['day'], p['currency'], -amount]
        if p['id'] not in kept and ((counts[key] > 1 and (purchases or transfers))
                or len(purchases) > 1 or len(transfers) > 1):
            continue
        purchase = purchases[0] if purchases else dict(
            id='paypal:' + p['id'], account=wallet['name'], account_number=wallet['number'],
            booking_date=p['day'], value_date=p['day'], amount=amount, currency=p['currency'],
            category=[], booked=True, purpose=None, name=p['merchant'], booking_text='Payment')
        if purchases and purchase.get('booking_text') not in ('Payment', 'Purchase'):
            continue
        transfer = transfers[0] if transfers else None
        if p['id'] not in kept and any(r and r.get('source_conflict') for r in (purchase, transfer, funding)):
            if purchases:
                # Leave the imported identity and decisions intact. The
                # unmatched provider notice stays in the PayPal window.
                continue
            status = 'review'
        if transfer and transfer.get('booking_text') != 'Transfer':
            status = 'review'
        if status == 'matched' and separated(funding, transfer, choices, aliases, renamed):
            status = 'review'
        if purchases:
            unlinked = identity(purchase)
            if aliases.get(unlinked) == identity(dict(purchase, paypal_payment=p['id'])):
                # An import returned the purchase without its link. The decision already belongs to this payment.
                choices.pop(unlinked)
                aliases.pop(unlinked)
            elif unlinked in choices:
                # Do not replace an earlier explicit MoneyMoney decision with a provider alias.
                continue
        for row in (purchase, transfer, funding if status == 'matched' else None):
            if row:
                source_category(row)
        if not purchases:
            # The payment is booked even if the corresponding card debit
            # has yet to arrive. Competing debits still require review.
            if status not in ('matched', 'unmatched', 'balance'):
                if not preview:
                    continue
                purchase.update(observation_only=True, booked=False)
            rows.append(purchase)
        # Expected funds are not proof of settlement. Show an inferred
        # top-up as pending until a unique booked debit confirms it.
        balances = [Decimal(b['amount']) for b in snapshot.get('balances', [])
                    if b['currency'] == p['currency']]
        if not transfer and (status == 'matched' or (status == 'unmatched' and balances == [0])):
            transfer = dict(id='paypal-funding:' + p['id'], account=wallet['name'],
                            account_number=wallet['number'], booking_date=p['day'], value_date=None,
                            amount=-amount, currency=p['currency'], category=['Umbuchungen'],
                            booked=status == 'matched', purpose=p['merchant'],
                            name='PayPal-Gegenbuchung', booking_text='Transfer')
            rows.append(transfer)
        if (status == 'unmatched' and transfer and identity(transfer) not in choices
                and transfer['category'] in ([], ['Automatisch', 'PayPal'], ['Umbuchungen'])):
            transfer.update(paypal_original=transfer['category'], category=['Umbuchungen'],
                            paypal_status=status, paypal_event=p['id'])
        purchase.update(paypal_original=purchase['category'], paypal_payment=p['id'], paypal_status=status)
        if purchases and merchant(p.get('merchant')) and merchant(p['merchant']) == merchant(purchase['name']):
            purchase['paypal_verified'] = True
        matched = funding if status == 'matched' else None
        purchase['category'] = purchase_category(purchase, matched, purchase['category'],
                                                 matched['category'] if matched else [], choices, aliases)
        if matched:
            for row, opposite in ((funding, transfer or purchase), (transfer, funding)):
                if row:
                    row.update(paypal_original=row['category'], category=['Umbuchungen'],
                               paypal_status='matched', paypal_event=p['id'],
                               pair=opposite['account'], pair_key=identity(opposite))
            purchase.update(pair=funding['account'], pair_key=identity(funding))
    linked = {identity(row) for row in current if row.get('paypal_payment')}
    for row, key in decided:
        # The owner's decision stays on an imported booking that lost its payment.
        if not row.get('paypal_payment') and key not in linked and identity(row) not in choices:
            choices[identity(row)] = choices[key]
            aliases[identity(row)] = row['decision_origin'] = key
