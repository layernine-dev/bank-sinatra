"""Reversible category projections shared by the ledger and the Budget publisher."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from fnmatch import translate
import re
import hmac
import json
import operator
import secrets
import unicodedata
from uuid import UUID


def is_summary(row):
    return (type(row['id']) is int and row['currency'] == 'EUR'
            and Decimal(str(row['amount'])) > 0
            and re.match(r'(?:kredit)?kartenabrechnung\b', row.get('name') or '', re.I))


def closing_summary(row):
    return (row['booked'] and is_summary(row) and row.get('category') == ['Automatisch', 'Einseitige Umbuchungen']
            and re.fullmatch(r'Kreditkartenabrechnung [a-zA-ZäöüÄÖÜ]+ [0-9]{4}', row['name']))


KEY = 'filters:v1'
_PREVIEW_KEY = secrets.token_bytes(32)
_OPS = {'name': ('contains', 'equals'), 'purpose': ('contains', 'equals'),
        'account_key': ('equals',), 'amount': ('equals', 'gte', 'lte'), 'direction': ('equals',)}
_COMPARE = {'contains': operator.contains, 'equals': operator.eq, 'gte': operator.ge, 'lte': operator.le}


def _text(value):
    return ' '.join((value or '').casefold().split())


def _valid(value):
    return (isinstance(value, str) and 1 <= len(value) <= 200 and value.strip() == value
            and all(c.isprintable() or unicodedata.category(c) == 'Zs' for c in value))


def _condition(condition):
    if not isinstance(condition, dict) or set(condition) != {'field', 'op', 'value'}:
        raise ValueError
    field, op, value = condition['field'], condition['op'], condition['value']
    if not isinstance(field, str) or op not in _OPS.get(field, ()) or not _valid(value):
        raise ValueError
    if field == 'amount':
        whole, dot, cents = value.partition('.')
        if (not value.isascii() or not whole.isdigit() or len(whole) > 12
                or dot and (not cents.isdigit() or len(cents) > 2)):
            raise ValueError
        value = Decimal(value)
    elif field == 'direction':
        if value not in ('in', 'out'):
            raise ValueError
    elif field == 'account_key':
        if len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
            raise ValueError
    else:
        value = _text(value)
    return field, _COMPARE[op], value


def _compile(rule):
    if not isinstance(rule, dict) or set(rule) != {'id', 'category', 'match', 'conditions'}:
        raise ValueError
    uid, category, conditions = rule['id'], rule['category'], rule['conditions']
    if (not isinstance(uid, str) or len(uid) != 36 or str(UUID(uid)) != uid
            or not isinstance(category, list) or not 1 <= len(category) <= 32
            or not all(_valid(c) for c in category) or category[0] == 'Umbuchungen'
            or rule['match'] not in ('all', 'any')
            or not isinstance(conditions, list) or not 1 <= len(conditions) <= 10):
        raise ValueError
    combine = all if rule['match'] == 'all' else any
    checks = [_condition(c) for c in conditions]

    def matches(values):
        return combine(values[field] is not None and compare(values[field], expected)
                       for field, compare, expected in checks)

    return matches


def filters(choices):
    rules = choices.get(KEY, [])
    if (not isinstance(rules, list) or len(rules) > 100
            or any(not isinstance(r, dict) or not isinstance(r.get('id'), str) for r in rules)
            or len({r['id'] for r in rules}) != len(rules)):
        raise ValueError
    return rules


def _values(row, account_key):
    amount = Decimal(str(row['amount']))
    return dict(name=_text(row['name']), purpose=_text(row['purpose']), account_key=account_key,
                amount=amount.copy_abs() if row['currency'] == 'EUR' else None,
                direction='in' if amount > 0 else 'out' if amount < 0 else None)


def _resolve(rules, values):
    hits = [rule for rule, matches in rules if matches(values)]
    if not hits:
        return None, None
    if any(rule['category'] != hits[0]['category'] for rule in hits[1:]):
        return None, [rule['id'] for rule in hits]
    return hits[0], None


def reset_transfers(rows):
    """Undo the last publication."""
    for row in rows:
        if 'transfer_category' in row:
            row['category'] = row.pop('transfer_category')
        if 'rule_category' in row:
            row['category'] = row.pop('rule_category')
        row.pop('transfer', None)


def reset(rows):
    reset_transfers(rows)
    for row in rows:
        if 'filter_id' in row:
            if 'original_category' not in row:
                raise ValueError('Missing source category for a projected row')
            row['category'] = row.pop('original_category')
            del row['filter_id']
        row.pop('filter_ids', None)
        row.pop('filter_conflict', None)
        row.pop('filter_protected', None)


def _transfers(rows, numbers):
    # Protect both legs even if only one bank names the opposite account.
    opposite = defaultdict(set)
    protected = set()
    for row in rows:
        other = row.get('counterparty_account')
        if other and other in numbers:
            protected.add(id(row))
            key = other, row['currency'], Decimal(str(row['amount'])).copy_negate()
            day = date.fromisoformat(row['booking_date']).toordinal()
            opposite[key].update(range(day - 3, day + 4))
    if opposite:
        for row in rows:
            key = row['account_number'], row['currency'], Decimal(str(row['amount']))
            days = opposite.get(key)
            if days and date.fromisoformat(row['booking_date']).toordinal() in days:
                protected.add(id(row))
    return protected


def _informational(row):
    return row.get('observation_only') or row.get('statement_summary')


def _protected(row):
    if (row.get('manual') or row['category'] or row.get('original_category') or row.get('source_conflict')):
        return True
    return bool(row.get('pair') or row.get('pair_key'))


def apply(rows, accounts, choices, summaries=None):
    """Run after settlement and ordinary ledger decisions on all years."""
    rules = [(rule, _compile(rule)) for rule in filters(choices)]
    if any('filter_id' in r or 'filter_ids' in r or 'filter_conflict' in r or 'filter_protected' in r
           for r in rows):
        raise ValueError('Reset category filters before applying decisions')
    if not rules and summaries is None:
        return
    # The publisher can install ledger under its compatibility name.
    try:
        from banking_ledger import account_key
    except ModuleNotFoundError as error:
        if error.name != 'banking_ledger':
            raise
        from ledger import account_key

    active = [a for a in accounts if 'Gelöscht' not in a['group']]
    bindings = [((a['name'], a['number']), account_key(a)) for a in active]
    keys = dict(bindings)
    identities = Counter(account for account, _ in bindings)
    references = Counter(key for _, key in bindings)
    # The publisher has no proof index. Keep even possible closing credits
    # out of transfer evidence on both paths. Preserve the ledger's delta guard.
    protected = set(summaries or ())
    protected.update(id(r) for r in rows if _informational(r) or is_summary(r))
    evidence = [r for r in rows if id(r) not in protected and (r['account'], r['account_number']) in keys]
    protected.update(_transfers(evidence, {a['number'] for a in active}))
    for row in rows:
        account = row['account'], row['account_number']
        if (identities[account] != 1 or references[keys[account]] != 1
                or id(row) in protected or _protected(row)):
            if summaries is not None and not row['category']:
                row['filter_protected'] = True
            continue
        if not rules:
            continue
        winner, conflict_ids = _resolve(rules, _values(row, keys[account]))
        if conflict_ids:
            row.update(filter_conflict=True, filter_ids=conflict_ids)
        elif winner:
            row.update(original_category=row['category'], category=winner['category'].copy(), filter_id=winner['id'])


def _normalized(rows, cache, Conflict):
    """A snapshot can reuse normalized values until its next category change."""
    rows = [row for row in rows if row.get('categorization', True) and not _informational(row)]
    if cache:
        if len(cache) != len(rows) or any(row is not saved for row, (saved, _) in zip(rows, cache)):
            raise Conflict
        return cache
    entries = ((row, _values(row, row['account_key'])) for row in rows)
    if cache is None:
        return entries
    cache[:] = entries
    return cache


def _preview(entries, current, previous, proposed, rules):
    scope = [_compile(rule) for rule in (previous, proposed) if rule]
    compiled = [(rule, _compile(rule)) for rule in rules]
    signature = hmac.new(_PREVIEW_KEY, digestmod='sha256')

    def include(value):
        signature.update(json.dumps(value, sort_keys=True, separators=(',', ':')).encode())

    include([current, previous, proposed])
    count = conflicts = protected = 0
    sample = []
    for row, values in entries:
        if _informational(row) or not any(matches(values) for matches in scope):
            continue
        before = row['category']
        blocked = bool(row.get('manual') or row.get('filter_protected') or (before and not row.get('filter_id')))
        winner, conflict_ids = (None, None) if blocked else _resolve(compiled, values)
        after = before if blocked else winner['category'] if winner else []
        protected += blocked
        conflicts += bool(conflict_ids)
        include([row['key'], row['account_key'], row['booking_date'], row['account'], row['name'],
                 row['purpose'], row['amount'], row['currency'], before, after, blocked, conflict_ids,
                 row.get('filter_id'), row.get('filter_ids'), winner and winner['id']])
        if before != after:
            count += 1
            if len(sample) < 100:
                sample.append(dict(booking_date=row['booking_date'], name=row['name'], account=row['account'],
                                   amount=row['amount'], currency=row['currency'], category=before, after=after))
    return dict(count=count, conflicts=conflicts, protected=protected, rows=sample, revision=signature.hexdigest())


def update(change, current, view, save_choices, Conflict, *, cache=None):
    """Caller holds the decisions lock through the preview check and atomic write."""
    required = {'year', 'preview', 'previous', 'filter'}
    if not isinstance(change, dict):
        raise ValueError
    if change.get('preview') is False:
        required.add('revision')
    if change.keys() != required:
        raise ValueError
    year, preview = change['year'], change['preview']
    previous, proposed = change['previous'], change['filter']
    revision = change.get('revision')
    if not preview and (not isinstance(revision, str) or not revision.isascii()):
        raise ValueError
    if (type(year) is not int or not 1 <= year <= 9999 or type(preview) is not bool
            or previous is None and proposed is None):
        raise ValueError
    for rule in (previous, proposed):
        if rule is not None:
            _compile(rule)
    uid = (previous or proposed)['id']
    if proposed and proposed['id'] != uid:
        raise ValueError
    rules = filters(current).copy()
    index = next((i for i, rule in enumerate(rules) if rule['id'] == uid), len(rules))
    if (rules[index] if index < len(rules) else None) != previous:
        raise Conflict
    rules[index:index + 1] = [proposed] if proposed else []
    if len(rules) > 100:
        raise ValueError
    # Settlement only adds or removes top-level aliases. Nested values are read-only.
    data = view(year, current.copy(), year_range=(1, 9999))
    if data['loaded_years'] != data['years']:
        raise Conflict
    if proposed:
        if tuple(proposed['category']) not in {tuple(c) for c in data['categories']}:
            raise ValueError
        accounts = Counter(a['account_key'] for a in data['accounts'])
        if any(c['field'] == 'account_key' and accounts[c['value']] != 1 for c in proposed['conditions']):
            raise ValueError
    entries = _normalized(data['rows'], cache, Conflict)
    result = _preview(entries, current, previous, proposed, rules)
    if preview:
        return result
    if not hmac.compare_digest(revision, result['revision']):
        raise Conflict
    updated = current.copy()
    if rules:
        updated[KEY] = rules
    else:
        updated.pop(KEY)
    save_choices(updated)
    return {}


def _term(field, pattern):
    if field == 'amount':
        return {'>0': lambda v: v[field] > 0, '<0': lambda v: v[field] < 0,
                '<=0': lambda v: v[field] <= 0, '>=0': lambda v: v[field] >= 0}[pattern]
    if field not in ('local_account', 'remote_account', 'text', 'name', 'purpose', 'booking_text'):
        raise ValueError('Unknown rule field')
    account = field.endswith('_account')
    pattern = _text(pattern)
    if not pattern:
        raise ValueError('Empty rule term')
    if account:
        pattern = pattern.replace(' ', '')
    if '*' not in pattern:
        if account:
            return lambda v: pattern == v[field]
        return lambda v: pattern in v[field]
    glob = pattern if account else '*' + pattern + '*'
    match = re.compile(translate(glob.replace('[', '[[]').replace('?', '[?]'))).match
    return lambda v: match(v[field])


def _alternatives(rule):
    """A predicate over _rule_values: any group whose terms all match."""
    groups = [[_term(*term) for term in group] for group in rule['any']]
    if not groups or not all(groups):
        raise ValueError('Empty rule group')
    return lambda values: any(all(term(values) for term in group) for group in groups)


def _rule_values(row):
    values = {k: _text(row.get(k)) for k in ('name', 'purpose', 'booking_text')}
    values['text'] = ' '.join(values.values())
    values.update(amount=Decimal(str(row['amount'])),
                  local_account=''.join(str(row['account_number']).casefold().split()),
                  remote_account=''.join((row.get('counterparty_account') or '').casefold().split()))
    return values


def optional(rules):
    """Whether a booking may stay uncategorized. Each rule has inclusive booking days, alternatives or both."""
    compiled = []
    for rule in rules:
        if not rule or rule.keys() - {'from', 'until', 'any'}:
            raise ValueError('Invalid optional category rule')
        first, last = (date.fromisoformat(rule[k]).isoformat() if k in rule else None for k in ('from', 'until'))
        compiled.append((first, last, _alternatives(rule) if 'any' in rule else None))

    def matches(row):
        day = row['booking_date']
        return any((first is None or first <= day) and (last is None or day <= last)
                   and (terms is None or terms(_rule_values(row))) for first, last, terms in compiled)
    return matches


def owner_rules(rules, rows, choices, keys, summaries):
    """Apply reviewed, ordered alternatives. Never parse imported expressions."""
    for rule in rules:
        one_sided = rule.get('one_sided', False)
        if type(one_sided) is not bool or one_sided and rule['category'] != ['Umbuchungen']:
            raise ValueError('Invalid one-sided rule')
    compiled = [(rule, _alternatives(rule)) for rule in rules]
    review = {tuple(rule['category']) for rule in rules if rule.get('recheck')}
    for row in rows:
        if (id(row) in summaries or keys[id(row)] in choices
                or row.get('source_conflict') or row.get('observation_only')):
            continue
        if row['category']:
            if tuple(row['category']) not in review or 'original_category' in row:
                continue
            row['original_category'], row['category'] = row['category'], []
        values = _rule_values(row)
        for i, (rule, matches) in enumerate(compiled):
            if row.get('transfer') is False and rule['category'][:1] == ['Umbuchungen']:
                continue
            if matches(values):
                row['category'] = rule['category']
                row['owner_rule'] = i + 1
                # The owner's decision on the booking itself takes precedence.
                if rule.get('one_sided') and not row.get('transfer_manual'):
                    row['transfer_one_sided'] = True
                break
