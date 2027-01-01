"""Read the shared transaction export and produce explainable category suggestions."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import hashlib
import json
import os
import re
from pathlib import Path
import category_filters as cf

# A loan or card account can book its side of a transfer weeks before the bank account.
# Stay below a month so that monthly transfers do not offset each other's gaps.
TRANSFER_DAYS = 21
# The owner confirmed that a transfer has no counterpart in the ledger.
ONE_SIDED = 'one-sided'


def account_key(account):
    fields = ['uuid', account['uuid']] if account.get('uuid') else [
        'account', account.get('bank_code'), account['number']]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def identity(row):
    identifier = row['id']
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


def purchase_date(row):
    """The day of a DKB card purchase, stated in different words before and after booking."""
    purpose = row.get('purpose') or ''
    if row['booked']:
        found = re.match(r'VISA Debitkartenumsatz vom (\d\d)\.(\d\d)\.(\d{4})\b', purpose)
        return found and '-'.join(reversed(found.groups()))
    found = re.match(r'(\d{4}-\d\d-\d\d)T\d\d:\d\d\s+Debitk\.', purpose)
    return found and found[1]


def settlement_hint(row):
    """Keep enough evidence for a changed booking id without storing bank text in choices."""
    base = [row['account_number'], row['account'], row['currency'], format(Decimal(str(row['amount'])), '.2f')]
    merchant = ' '.join((row['name'] or '').casefold().split())
    def digest(kind, value):
        return hashlib.sha256(json.dumps([kind, *base, value]).encode()).hexdigest()
    hint = dict(day=row['booking_date'], reference=digest('id', row['id']) if usable_reference(row['id']) else None,
                merchant=digest('name', merchant) if usable_reference(merchant) else None)
    # DKB replaces both the id and the merchant text when it books a card payment.
    if purchase := purchase_date(row):
        hint['purchase'] = digest('purchase', purchase)
        # Only the start of the merchant text survives the booking.
        start = ''.join(c for c in merchant if c.isalnum())[:4]
        if len(start) == 4:
            hint['purchase_merchant'] = digest('purchase_merchant', [purchase, start])
    # Only versioned, corroborated references count. Older unversioned
    # lists and hints ('settlement_references', 'additional') are ignored.
    if row.get('corroborated_references') and not row.get('source_conflict'):
        hint['corroborated'] = row['corroborated_references']
    return hint


# From the wider to the narrower evidence of a card purchase.
PURCHASE = 'purchase', 'purchase_merchant'


def references(hint):
    return {token for token in (hint['reference'], *hint.get('corroborated', ())) if token}


def settlements(records, hints, pinned=None):
    """Match both read state and categories by the same reciprocal evidence."""
    pinned = pinned or {}
    if not hints and not pinned:
        return {}
    dates = {prior: date.fromisoformat(h['day']).toordinal() for prior, h in hints.items() if prior not in pinned}
    # The purchase date is exact evidence, so holidays may delay that booking further.
    days = {day for prior, start in dates.items()
            for day in range(start, start + (31 if any(map(hints[prior].get, PURCHASE)) else 8))}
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
        for token in references(hint) | {hint['merchant'], *map(hint.get, PURCHASE)}:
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
        purchase = False
        if not matches:
            # The merchant decides only between equal purchases of one day.
            for token in filter(None, map(hint.get, PURCHASE)):
                purchase = True
                matches = {(key, booked, conflict) for key, day, booked, conflict in candidates.get(token, ())
                           if 0 <= day - start <= 30}
                if len(matches) == 1:
                    break
        if len(matches) == 1:
            (key, booked, conflict), = matches
            if not conflict and (refs or purchase or booked):
                claims[key].add(prior)
    return {key: next(iter(owners)) for key, owners in claims.items() if len(owners) == 1 and present[key] == 1}


def sole_claims(rows, field, choices):
    """A decision that several bookings refer to stays unresolved."""
    claims = defaultdict(list)
    for row in rows:
        if row.get(field) in choices:
            claims[row[field]].append(row)
    return {prior: identity(group[0]) for prior, group in claims.items() if len(group) == 1}


def equal_purchases(rows, previous, saved, choices):
    """Pair indistinguishable card purchases if every pending one has the same category.

    Which one became which booking stays unknown and does not matter for the category.
    Any purchase that was added, dropped or left undecided keeps the group unresolved.
    """
    def group(items):
        found = defaultdict(list)
        for row in items:
            if purchase_date(row) and not row.get('observation_only'):
                if token := settlement_hint(row).get('purchase_merchant'):
                    found[token].append((identity(row), row))
        return found

    before = {token: items for token, items in group(previous).items()
              if len(items) > 1 and any(not row['booked'] for _, row in items)}
    if not before:
        return {}
    after = group(rows)
    pairs = {}
    for token, items in before.items():
        old, new = dict(items), dict(after.get(token, ()))
        if not len(old) == len(items) == len(new) == len(after.get(token, ())):
            continue
        owners = {key: key if key in choices else row.get('settled_from')
                  for key, row in old.items() if not row['booked']}
        if (len(set(owners.values())) != len(owners) or any(prior not in saved for prior in owners.values())
                or len({tuple(choices[prior]) for prior in owners.values()}) != 1):
            continue
        gone = [prior for key, prior in owners.items() if key not in new]
        added = [key for key in new if key not in old]
        if len(gone) == len(added):
            pairs.update(zip(sorted(gone), sorted(added)))
    return pairs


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
        purchases = Counter()
        previous = list(previous)
        current_pending = {identity(r) for r in rows if not r['booked']}
        for row in previous:
            prior = row.get('settled_from')
            # An equal purchase that is already booked competes as well.
            if purchase_date(row):
                purchases.update(filter(None, map(settlement_hint(row).get, PURCHASE)))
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
                for field in PURCHASE:
                    if purchases[hint.get(field)] != 1:
                        hint[field] = None
                if ((refs or extra or any(map(hint.get, PURCHASE))) and all(pending_refs[t] == 1 for t in refs)
                        and not any(pending_refs[t] for t in extra)):
                    hint['merchant'] = None
                    hint['corroborated'] = sorted((refs | extra) - {hint['reference']})
                    hints[prior] = hint
        for prior, key in equal_purchases(rows, previous, saved, choices).items():
            # An arbitrary pair must not pass on the reference of one payment.
            pinned[prior] = key
            hints.pop(prior, None)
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


def planned_key(account, day, row):
    # The inventory has no common transaction ID with the posted transfer.
    # Do not persist the recipient or remittance text in the decisions file.
    fields = [account, day, row['currency'], format(Decimal(str(row['amount'])), '.2f'),
              *(' '.join((row.get(k) or '').casefold().split()) for k in ('name', 'purpose'))]
    return 'planned:' + day + ':' + hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def planned_choices(rows, accounts, choices, aliases):
    """Carry a manual order choice only on a reciprocal, exact match."""
    saved = {k for k in choices if k.startswith('planned:')}
    if not saved:
        return choices
    days = {k.split(':')[1] for k in saved}
    bindings = {(a['name'], a['number']): account_key(a) for a in accounts}
    matches = defaultdict(list)
    claims = Counter()
    present = Counter()
    for row in rows:
        dates = days.intersection((row['booking_date'], row.get('value_date')))
        if not dates:
            continue
        key = identity(row)
        present[key] += 1
        account = bindings.get((row['account'], row['account_number']))
        if not account or not row['booked'] or not usable_reference(row.get('name')):
            continue
        for day in dates:
            prior = planned_key(account, day, row)
            if prior in saved:
                matches[prior].append((key, row))
                claims[key] += 1
    extra = {}
    for prior, group in matches.items():
        if len(group) != 1:
            continue
        (key, row), = group
        if (claims[key] != 1 or present[key] != 1 or key in choices
                or row.get('source_conflict') or row.get('observation_only')):
            continue
        aliases[key] = prior
        extra[key] = choices[prior]
    return {**choices, **extra}


def categorize_orders(snapshot, account, accounts, choices, scope, owner_rules, index):
    """Use the ordinary rule precedence without adding orders to booking history."""
    rows = []
    for order in snapshot['orders']:
        row = dict(id=None, planned=True, booked=False, account=account['name'], account_number=account['number'],
                   booking_date=order['execution_date'], name=order['recipient'], purpose=order['purpose'],
                   booking_text=order.get('booking_text', 'Terminüberweisung'), amount=-Decimal(order['amount']), currency=order['currency'],
                   category=['Umbuchungen'] if order.get('transfer') else [])
        row['key'] = planned_key(snapshot['account_key'], row['booking_date'], row)
        rows.append(row)
    counts = Counter(r['key'] for r in rows)
    renamed = previous_names(accounts)
    managed = [r for r in rows if scope.enabled(r)]
    ambiguous = {key for key, count in counts.items() if count > 1}
    if ambiguous:
        choices = {k: v for k, v in choices.items() if k not in ambiguous}
    for row in managed:
        key = row['key']
        row['ambiguous'] = key in ambiguous
        apply(row, choices, key, renamed)
        row['manual'] = key in choices
        row['automatic'] = bool(row['category'] and not row['manual'])
        if index:
            index.sensitive.update((key, cf.KEY, *rule_keys(row, renamed)))
    if owner_rules:
        cf.owner_rules(owner_rules, managed, choices, {id(r): r['key'] for r in managed}, set())
    cf.apply(managed, accounts, choices, summaries=set())
    for order, row in zip(snapshot['orders'], rows):
        order.update(key=row['key'], category=row['category'], transfer=legacy_transfer(row['category']),
                     categorization=scope.enabled(row) and not row.get('ambiguous'))
        if rule := scope.enabled(row) and effective_rule(row, choices, renamed):
            order['rule_id'] = rule
        if scope.category_optional(row):
            order['category_optional'] = True
        for field in ('manual', 'automatic', 'owner_rule', 'filter_id', 'filter_conflict', 'ambiguous'):
            if row.get(field):
                order[field] = row[field]


def rule_key(row):
    if cf.is_summary(row):
        return None
    merchant = ' '.join((row['name'] or '').casefold().split())
    if not merchant or merchant.startswith(('paypal', 'klarna', 'sumup')):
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
    if choice and not (row.get('transfer') is False and legacy_transfer(choice)):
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
    sources = list(dict.fromkeys(m for m in [method, *additional] if m in ('FinTS', 'PSD2', 'Portal')))
    if imported:
        sources.append('MoneyMoney')
    return dict(source=(sources or ['Import'])[0], sources=sources, enriched_by=enriched)


def merchant_group(row):
    return (row['account'], row['account_number']), (row['name'] or '').strip().casefold(), Decimal(row['amount']) < 0


class CategoryIndex:
    """Reproject decisions that cannot change settlements or transfers."""
    def __init__(self):
        self.raw = {}
        self.duplicates = []
        self.groups = defaultdict(list)
        self.rules = defaultdict(set)
        self.sensitive = set()
        self.owner_rules = ()

    def prepare(self, rows, accounts, keys, summaries, extra_categories, owner_rules=(), scope=None):
        self.accounts = accounts
        self.scope = scope or ProfileScope(accounts, ())
        self.owner_rules = owner_rules
        self.renamed = previous_names(accounts)
        self.catalog = {tuple(c) for c in extra_categories if c}
        # Capture eligibility before any owner decisions, including both sides
        # of potential transfers. Subsets alone cannot identify the opposite leg.
        original = []
        for r in rows:
            if 'original_category' in r:
                r = dict(r, category=r['original_category'])
            original.append(r)
        eligible = [r.copy() for r in original]
        cf.apply(eligible, accounts, {}, summaries={id(b) for a, b in zip(rows, eligible) if id(a) in summaries})
        self.blocked = {keys[id(r)] for r, base in zip(rows, eligible) if base.get('filter_protected')}
        for r in rows:
            key = keys[id(r)]
            if id(r) not in summaries and r['booked']:
                self.groups[merchant_group(r)].append(key)
            if r.get('decision_origin'):
                self.sensitive.update((key, r['decision_origin'], *rule_keys(r, self.renamed)))

    def project(self, rows, choices, changed):
        if any(k.startswith('transfer:') for k in changed):
            return None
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
            if old.get('transfer') or old.get('transfer_manual') or old.get('pair_key') or legacy_transfer(raw['category']):
                return None
            for field in ('category', 'original_category', 'filter_id', 'filter_ids', 'filter_conflict', 'filter_protected',
                          'owner_rule'):
                if field in raw:
                    row[field] = raw[field]
                else:
                    row.pop(field, None)
            row['manual'] = k in choices
            row.pop('category_optional', None)
            if self.scope.category_optional(raw):
                row['category_optional'] = True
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
            prior = [tuple(r['category']) for r in peers if r['category'] and not r.get('transfer')]
            suggest = group[1] and len(prior) >= 3 and len(set(prior)) == 1
            for r in peers:
                row = r.copy()
                row.pop('suggestion', None)
                row.pop('matches', None)
                if not row['category'] and not row.get('transfer') and not row.get('pair_key') and suggest:
                    row.update(suggestion=prior[0], matches=len(prior))
                if r != row:
                    updates[r['key']] = row
        return updates


class ProfileScope:
    """Resolve account bindings once for both publication and display."""
    def __init__(self, accounts, profiles):
        membership = {}
        disabled = set()
        self.optional = {}
        for i, profile in enumerate(profiles):
            enabled = profile.get('categorization', True)
            if not isinstance(enabled, bool):
                raise ValueError('Invalid categorization setting')
            if not enabled:
                disabled.add(i)
            if rules := profile.get('categoryOptional'):
                self.optional[i] = cf.optional(rules)
            for entry in profile['accounts']:
                key = entry if isinstance(entry, str) else entry['key']
                if key in membership:
                    raise ValueError('Duplicate profile binding')
                membership[key] = i
        self.groups = {(a['name'], a['number']): membership.get(account_key(a), 0) for a in accounts}
        self.disabled = disabled
        self.wallets = {(a['name'], a['number']) for a in accounts if a.get('type') == 'PayPal'}

    def group(self, row):
        return self.groups.get((row['account'], row['account_number']), 0)

    def wallet(self, row):
        return (row['account'], row['account_number']) in self.wallets

    def enabled(self, row):
        return self.group(row) not in self.disabled and not self.wallet(row)

    def category_optional(self, row):
        """An uncategorized booking that the owner's profile does not expect to have a category."""
        matches = self.optional.get(self.group(row))
        return not row['category'] and matches is not None and matches(row)


def legacy_transfer(category):
    return category[:1] == ['Umbuchungen']


def transfer_decisions(rows, keys, choices):
    """Project overrides before categories. Preserve the stored choice for reset."""
    effective = choices.copy()
    present = Counter(keys.values())
    origins = Counter(r.get('transfer_origin') for r in rows if r.get('transfer_origin'))
    for row in rows:
        key = keys[id(row)]
        origin = row.get('transfer_origin')
        if (not origin or origins[origin] != 1 or present[origin] or row.get('source_conflict')
                or 'transfer:' + key in choices):
            origin = key
        decision = 'transfer:' + origin
        if decision not in choices or present[key] != 1 or not row['booked']:
            continue
        row.update(transfer=bool(choices[decision]), transfer_manual=True, transfer_from=origin)
        if choices[decision] == ONE_SIDED:
            row['transfer_one_sided'] = True
        if not row['transfer']:
            if legacy_transfer(choices.get(key, [])):
                effective.pop(key)
            if 'original_category' in row:
                row['category'] = row.pop('original_category')
            if legacy_transfer(row['category']):
                row['category'] = []
    return effective


def transfer_pairs(rows, accounts, scope, keys, summaries):
    """Match both directions within a profile. Amount and date alone are insufficient."""
    types = {(a['name'], a['number']): a['type'] for a in accounts}
    unique = Counter(keys.values())
    numbers = Counter(a['number'] for a in accounts)
    buckets = defaultdict(list)
    for row in rows:
        if (row['booked'] and Decimal(row['amount'])
                and not row.get('observation_only') and not scope.wallet(row)):
            buckets[scope.group(row), row['currency'], abs(Decimal(row['amount'])), row['booking_date']].append(row)
    links = {}
    def account(r):
        return r['account'], r['account_number']
    def card_statement(r):
        text = ' '.join(r.get(k) or '' for k in ('name', 'purpose', 'booking_text')).casefold()
        return 'abrechnung' in text and any(m in text for m in ('visa', 'mastercard', 'kreditkarte'))
    def linked(a, b):
        return (numbers[b['account_number']] == 1 and a.get('counterparty_account')
                and a['counterparty_account'] == b['account_number'])
    for group in buckets.values():
        if len(group) < 2:
            continue
        candidates = defaultdict(list)
        for debit in group:
            if Decimal(debit['amount']) >= 0:
                continue
            for credit in group:
                if Decimal(credit['amount']) <= 0 or account(debit) == account(credit):
                    continue
                card = (types[account(debit)] == 'Girokonto' and types[account(credit)] == 'Kreditkarte'
                        and card_statement(debit) and card_statement(credit))
                if id(credit) in summaries and not card:
                    continue
                if card or linked(debit, credit) or linked(credit, debit):
                    candidates[id(debit)].append(credit)
                    candidates[id(credit)].append(debit)
        for row in group:
            matches = candidates[id(row)]
            if len(matches) != 1 or len(candidates[id(matches[0])]) != 1:
                continue
            other = matches[0]
            if any(r.get('source_conflict') or unique[keys[id(r)]] != 1 for r in (row, other)):
                continue
            links[id(row)] = other
    return links


def unmatched_transfers(rows, accounts, scope, summaries, links, archived=(), retired=()):
    """Find booked transfers without an opposite transfer nearby.

    Looser than transfer_pairs: the result is only a hint for review. A transfer
    may also be offset on its own account when money is passed on. Entries of
    archived accounts only serve as counterparts.
    Skip one-sided transfers, confirmed by the owner or by a rule, and those naming an
    own account whose records do not cover the booking date.
    """
    numbers = {a['number'] for a in accounts}
    groups = defaultdict(list)
    def paired(row):
        other = links.get(id(row))
        return other is not None and (id(other) in summaries or other.get('transfer'))
    for row in rows:
        if (row['booked'] and row.get('transfer') and Decimal(row['amount'])
                and not row.get('observation_only') and id(row) not in summaries
                and not row.get('transfer_one_sided') and not paired(row)):
            groups[row['currency'], abs(Decimal(row['amount']))].append(row)
    closed = {id(r) for r in archived}
    for row in archived:
        key = row['currency'], abs(Decimal(row['amount']))
        # Spending is no counterpart. A transfer can carry a retired category.
        category = row['category']
        moved = not category or legacy_transfer(category) or tuple(category) in retired
        if row['booked'] and moved and key in groups:
            groups[key].append(row)
    result = set()
    for group in groups.values():
        debits = [r for r in group if Decimal(r['amount']) < 0]
        credits = [r for r in group if Decimal(r['amount']) > 0]
        days = {id(r): date.fromisoformat(r['booking_date']).toordinal() for r in group}
        options = []
        for i, debit in enumerate(debits):
            for j, credit in enumerate(credits):
                distance = abs(days[id(debit)] - days[id(credit)])
                archives = (id(debit) in closed) + (id(credit) in closed)
                # Archived accounts have no profile binding.
                if (distance > TRANSFER_DAYS or archives == 2
                        or not archives and scope.group(debit) != scope.group(credit)):
                    continue
                sides = [(debit, credit), (credit, debit)]
                if (debit['account'], debit['account_number']) == (credit['account'], credit['account_number']):
                    rank = 2
                elif any(a.get('counterparty_account') in numbers - {b['account_number']} for a, b in sides):
                    # The bank names another of the owner's accounts.
                    continue
                else:
                    rank = 0 if any(a.get('counterparty_account') == b['account_number'] for a, b in sides) else 1
                options.append((rank, distance, i, j))
        open_debits, open_credits = set(range(len(debits))), set(range(len(credits)))
        for _, _, i, j in sorted(options):
            if i in open_debits and j in open_credits:
                open_debits.remove(i)
                open_credits.remove(j)
        result.update(id(debits[i]) for i in open_debits)
        result.update(id(credits[j]) for j in open_credits)
    covered = {}
    for row in (*rows, *archived):
        if row['booked']:
            first, last = covered.get(row['account_number'], (row['booking_date'],) * 2)
            covered[row['account_number']] = min(first, row['booking_date']), max(last, row['booking_date'])
    def uncovered(row):
        number = row.get('counterparty_account')
        if number not in covered:
            return False
        first, last = covered[number]
        # An active account can be quiet at the end. Only an archived one has a last day.
        return row['booking_date'] < first or number not in numbers and row['booking_date'] > last
    return {id(r) for r in rows if id(r) in result and not uncovered(r)}


def publish_projection(records, accounts, scope, choices, settings):
    """Show transfers and account rules to consumers that read only the category.

    The category underneath stays recoverable (see category_filters.reset_transfers).
    """
    active = {(a['name'], a['number']) for a in accounts if 'Gelöscht' not in a['group']}
    sources = [r for r in records if (r['account'], r['account_number']) in active and not scope.wallet(r)
               and not r.get('observation_only')]
    rows = [r.copy() for r in sources]
    cf.reset(rows)
    keys = {id(r): identity(r) for r in rows}
    summaries = {id(r) for r in rows if cf.closing_summary(r)}
    effective = transfer_decisions(rows, keys, choices)
    renamed = previous_names(accounts)
    retired = {tuple(c) for c in settings.get('retiredCategories', ())}
    rules = [r for r in settings.get('rules', ()) if tuple(r['category']) not in retired]
    # As in the viewer, a rule sees the consolidated path of a merged category.
    merged = {tuple(c): c[:-1] for c in settings.get('mergedCategories', ())}
    for row in rows:
        for field in ('category', 'original_category'):
            if parent := merged.get(tuple(row.get(field) or ())):
                row[field] = parent.copy()
        if tuple(row['category']) in retired:
            row['category'] = []
        if tuple(row.get('original_category') or ()) in retired:
            row['original_category'] = []
        apply(row, effective, keys[id(row)], renamed)
    ruled = {}
    if rules:
        before = [row['category'] for row in rows]
        cf.owner_rules(rules, rows, effective, keys, summaries)
        # A rechecked booking can also lose its category.
        ruled = {id(row): row['category'] for row, category in zip(rows, before)
                 if row['category'] != category and scope.enabled(row)}
    if any(r.get('transfer_manual') and not r['transfer'] for r in rows):
        cf.apply([r for r in rows if scope.enabled(r)], accounts, effective, summaries=summaries)
    links = transfer_pairs(rows, accounts, scope, keys, summaries)
    for source, row in zip(sources, rows):
        if id(row) in summaries:
            continue
        transfer = row['booked'] and row.get('transfer', id(row) in links or legacy_transfer(row['category']))
        if not transfer and not row.get('transfer_manual'):
            if id(row) in ruled and ruled[id(row)] != source['category']:
                source['rule_category'] = source['category']
                source['category'] = ruled[id(row)]
            continue
        source['transfer'] = transfer
        # Older readers select spending by category. Undo this presentation
        # before reapplying owner decisions on the next import or in the viewer.
        category = ['Umbuchungen'] if transfer else row['category']
        if transfer and legacy_transfer(source['category']):
            continue
        if category != source['category']:
            source['transfer_category'] = source['category']
            source['category'] = category


def load(folder: Path, year, choices, extra_categories=(), reader=read,
         selected_years=None, year_range=None, metadata=None, category_index=None, cards=None, owner_rules=(),
         profiles=(), retired_categories=(), merged_categories=None, scheduled=None):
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
    rows, archived = [], []
    for y in years:
        for r in reader(folder / f'{y}.jsonl'):
            (rows if (r['account'], r['account_number']) in active else archived).append(r)
    if cards:
        for row in cards['rows']:
            row['amount'] = Decimal(row['amount'])
            rows.append(row)
        years = sorted(set(years) | {int(r['booking_date'][:4]) for r in cards['rows']}, reverse=True)
    cf.reset_transfers(rows)
    unlink_paypal(rows)
    cf.reset(rows)
    if merged_categories:
        for row in rows:
            for field in ('category', 'original_category'):
                if parent := merged_categories.get(tuple(row.get(field) or ())):
                    row[field] = parent.copy()
    snapshot_path = os.environ.get('PAYPAL_WINDOW')
    snapshot = None
    if snapshot_path and Path(snapshot_path).is_file():
        snapshot = json.loads(Path(snapshot_path).read_bytes())
        record_payments(snapshot, accounts, rows)
        years = sorted(set(years) | {date.fromisoformat(p['day']).year for p in snapshot['payments']}, reverse=True)
    choices, aliases = settled_choices(rows, choices, sensitive=category_index.sensitive if category_index else None)
    choices = planned_choices(rows, accounts, choices, aliases)
    scope = ProfileScope(accounts, profiles)
    for planned in scheduled or ():
        for account in accounts:
            if account_key(account) == planned['account_key']:
                categorize_orders(planned, account, accounts, choices, scope, owner_rules, category_index)
                categories.update(tuple(t['category']) for t in planned['orders'] if t['category'])
                break
    # Money moved into the wallet only mirrors a debit that the bank already lists.
    rows = [r for r in rows if not (scope.wallet(r) and r.get('booking_text') == 'Transfer' and r['amount'] > 0)]
    for row in rows:
        if scope.wallet(row):
            row['observation_only'] = True
    if year_range is not None:
        selected_years = {y for y in years if year_range[0] <= y <= year_range[1]}
    selected = {f'{int(y):04d}' for y in selected_years} if selected_years is not None else {f'{int(year):04d}'}
    # Recognize statement summaries from source labels before retiring categories.
    summaries = {id(r) for r in rows if cf.closing_summary(r)}
    keys = {id(r): identity(r) for r in rows}
    choices = transfer_decisions(rows, keys, choices)
    managed = [r for r in rows if scope.enabled(r)]
    # Evaluate historical transfer decisions even when ordinary categories are disabled.
    disabled = [r.copy() for r in rows if not scope.enabled(r) and not scope.wallet(r)]
    renamed = previous_names(accounts)
    for r in disabled:
        apply(r, choices, identity(r), renamed)
    if owner_rules and disabled:
        cf.owner_rules(owner_rules, disabled, choices, {id(r): identity(r) for r in disabled}, set())
    inherited = {identity(r) for r in disabled if legacy_transfer(r['category'])}
    one_sided = {identity(r) for r in disabled if r.get('transfer_one_sided')}
    for row in rows:
        if not scope.enabled(row):
            row['category'] = []
        elif tuple(row['category']) in retired_categories and keys[id(row)] not in choices:
            row['category'] = []
        if tuple(row.get('original_category') or ()) in retired_categories:
            row['original_category'] = []
    if category_index is not None:
        category_index.prepare(managed, accounts, keys, summaries, extra_categories, owner_rules, scope)
        category_index.sensitive.update(aliases.values())
    for row in managed:
        apply(row, choices, keys[id(row)], renamed)
    if owner_rules:
        cf.owner_rules(owner_rules, managed, choices, keys, summaries)
    cf.apply(managed, accounts, choices, summaries=summaries)
    links = transfer_pairs(rows, accounts, scope, keys, summaries)
    for row in rows:
        key = keys[id(row)]
        if not row.get('observation_only') and id(row) not in summaries:
            row.setdefault('transfer', legacy_transfer(row['category']) or key in inherited or id(row) in links)
            if row['transfer'] and not row['category']:
                row['filter_protected'] = True
        if key in one_sided:
            row['transfer_one_sided'] = True
        if id(row) in links and id(links[id(row)]) not in summaries and id(row) not in summaries:
            other = links[id(row)]
            row.update(pair=other['account'], pair_key=keys[id(other)])
            # A rule only assumes that the counterpart is missing.
            if not row.get('transfer_manual'):
                row.pop('transfer_one_sided', None)
    unmatched = unmatched_transfers(rows, accounts, scope, summaries, links, archived, retired_categories)
    for row in rows:
        if row['booking_date'][:4] in selected:
            records.append(row)
        category = tuple(row['category'])
        if category:
            categories.add(category)
        if id(row) in summaries or not scope.enabled(row):
            continue
        amount = Decimal(row['amount'])
        if row.get('transfer') and row.get('counterparty_account'):
            known_transfers.add(frozenset((row['account_number'], row['counterparty_account'])))
        if row['booked'] and category and not row.get('transfer'):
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
            if scope.group(other) != scope.group(row):
                continue
            if (other['account'], other['account_number']) == (row['account'], row['account_number']):
                continue
            if id(other) in links or frozenset((row['account_number'], other['account_number'])) not in known_transfers:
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
                      'observation_only', 'pair', 'pair_key', 'transfer', 'transfer_manual', 'transfer_from', 'transfer_one_sided',
                      'original_category',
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
        if not scope.enabled(row):
            item.update(categorization=False, manual=False, filter_protected=True)
            item.pop('original_category', None)
        if id(row) in summaries:
            item['statement_summary'] = True
            result.append(item)
            continue
        if balance is not None and row['booked']:
            item['day_balance'] = balance
        if id(row) in unmatched:
            item['transfer_unmatched'] = True
        if key in aliases:
            item['settled_from'] = aliases[key]
        if not scope.enabled(row):
            result.append(item)
            continue
        if scope.category_optional(row):
            item['category_optional'] = True
        # Offer the rule the owner already set, also under an earlier account name.
        rule = effective_rule(row, choices, renamed)
        if rule:
            if category_index is not None:
                for alias in rule_keys(row, renamed):
                    category_index.rules[alias].add(key)
            item.update(can_rule=True, rule_id=rule, rule=choices.get(rule),
                        automatic=rule in choices and key not in choices and not row.get('original_category', row['category']))
        if row['booked'] and id(row) not in links:
            matches = list(candidates(row))
            if len(matches) == 1 and len(list(candidates(matches[0]))) == 1:
                item['pair'] = matches[0]['account']
                item['pair_key'] = keys[id(matches[0])]
            elif not row['category'] and not row.get('transfer'):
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
        data['paypal'] = dict(as_of=snapshot['as_of'], balances=snapshot.get('balances', []),
                              payments=[p for p in snapshot['payments'] if p['day'][:4] in selected])
    return data


def unlink_paypal(rows):
    """Undo the matching of earlier publications. It derived counter bookings and moved categories."""
    rows[:] = [r for r in rows if not str(r['id']).startswith('paypal-funding:')]
    for row in rows:
        if row.pop('paypal_status', None):
            row['category'] = row.pop('paypal_original', row['category'])
            for field in ('pair', 'pair_key', 'paypal_payment', 'paypal_verified', 'paypal_event'):
                row.pop(field, None)


def record_payments(snapshot, accounts, rows, earlier=()):
    """List PayPal payments and the balance as evidence. The bank's own debit remains the expense.

    `earlier` holds published rows. Payments that have left the window stay listed after an import.
    """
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

    def reported(row):
        return (row['account'], row['account_number']) == binding and str(row['id']).startswith('paypal:')
    ids = Counter('paypal:' + p['id'] for p in snapshot['payments'] if p.get('id'))
    start = snapshot.get('window_start')
    listed = {r['id']: r for r in [*earlier, *rows] if reported(r) and r['id'] not in ids
              and not (start and r['booking_date'] >= start)}
    for p in snapshot['payments']:
        if not p.get('id') or ids['paypal:' + p['id']] != 1:
            continue
        amount = abs(Decimal(p['amount'])) * (1 if p.get('credit') else -1)
        listed['paypal:' + p['id']] = dict(
            id='paypal:' + p['id'], account=wallet['name'], account_number=wallet['number'],
            booking_date=p['day'], value_date=p['day'], amount=amount, currency=p['currency'],
            category=[], booked=True, purpose=None, name=p['merchant'],
            booking_text='Refund' if p.get('credit') else 'Payment')
    rows[:] = [r for r in rows if not reported(r)]
    # An import can hold the same payment under its own id.
    imported = Counter((r['booking_date'], r['currency'], Decimal(r['amount'])) for r in rows
                       if (r['account'], r['account_number']) == binding)
    for row in listed.values():
        key = row['booking_date'], row['currency'], Decimal(row['amount'])
        if imported[key]:
            imported[key] -= 1
        else:
            rows.append(row)
