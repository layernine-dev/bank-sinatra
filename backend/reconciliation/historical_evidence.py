"""Corroborate imported bookings without replacing their identity or content."""

from collections import Counter, defaultdict
from decimal import Decimal
import re


def card_fields(description):
    """Split the merchant from the original currency amount in a nameless FinTS card entry."""
    parts = re.split(r'\s+(?=[A-Z]{3} [\d.]+,\d{2} Umsatz vom )', description, maxsplit=1)
    if len(parts) == 2:
        return tuple(parts)
    if description.startswith('Abrechnung vom '):
        return description, None
    return None, description


def _formatted_pair(row, direct, issuer):
    if (row.get('booked') is not True or direct.get('booked') is not True
            or not row.get('account_number') or row['account_number'] != direct.get('account_number')
            or row['account'] != direct.get('account', row['account'])
            or not (row.get('value_date') or '').strip() or row['value_date'] != direct.get('value_date')):
        return False
    for field in ('counterparty_account', 'creditor_id', 'mandate_reference'):
        if row.get(field) and direct.get(field) and row[field] != direct[field]:
            return False
    name, other = row.get('name') or '', direct.get('name') or ''
    purpose = row.get('purpose') or ''
    if not name.strip() or not purpose.strip():
        return False
    if issuer == 'raisin':
        # portal_session.publish uses the sole portal day for both dates. This
        # constrains the import, but is not a second independent portal date.
        return (re.fullmatch(r'raisin:[0-9a-f]{64}:1', direct['id'])
                and direct['value_date'] == direct['booking_date']
                and direct.get('purpose') is None and other == name + ' · ' + purpose)

    iban = row.get('counterparty_account') or ''
    token = re.sub('[^a-z0-9]', '', purpose.casefold())
    return (direct['id'].startswith('ais:') and direct['id'][4:].strip()
            and re.fullmatch('[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}', iban)
            and iban == direct.get('counterparty_account')
            and purpose == direct.get('purpose') and len(token) >= 8 and token.strip('0')
            and token not in {'notprovided', 'notavailable', 'nichtangegeben', 'nichtvorhanden'}
            and name.split() == other.replace('.', ' ').split())


def formatted_links(imported, direct, issuer, usable_reference):
    """Prove a full bijection in one account/day/amount/currency/status bucket.

    An empty mapping leaves ordinary matching intact. None vetoes conflicting
    references, including a reference that would otherwise win on rank.
    """
    if (issuer not in ('DKB', 'raisin') or len(imported) != len(direct)
            or issuer == 'raisin' and len(direct) != 1
            or (issuer == 'DKB' and not any('.' in (r.get('name') or '') for r in direct)
                and not any(r.get('source_conflict') for r in imported))
            or any(type(r.get('id')) is not int for r in imported)
            or any(not isinstance(r.get('id'), str) or r.get('source_conflict') for r in direct)
            or any(len({r['id'] for r in side}) != len(side) for side in (imported, direct))):
        return {}
    links = {}
    for i, row in enumerate(imported):
        matches = [j for j, candidate in enumerate(direct) if _formatted_pair(row, candidate, issuer)]
        ref = _normalized(row.get('end_to_end_reference') or '')
        if usable_reference(ref) and len(matches) == 1:
            for j, other in enumerate(direct):
                other_ref = _normalized(other.get('end_to_end_reference') or '')
                if usable_reference(other_ref) and (ref == other_ref) != (j == matches[0]):
                    return None
        if len(matches) == 1 and matches[0] not in links.values():
            links[i] = matches[0]
    return links if len(links) == len(imported) else {}


def _bucket(row):
    return (row['account_number'], row['account'], row['booking_date'],
            Decimal(str(row['amount'])), row['currency'])


def _normalized(text):
    return ' '.join(text.casefold().split())


def _marker_matches(imported, direct):
    left, right = imported.split(), direct.split()
    if left.count('TAN:') != 1 or 'TAN:' in right:
        return False
    # Keep the following token case-sensitive even though the writer folds case.
    index = left.index('TAN:')
    if (index + 1 >= len(left) or index >= len(right) or left[index + 1] != right[index]
            or not re.search(r'(?<!\S)TAN: \S', imported)):
        return False
    del left[index]
    return ' '.join(left).casefold() == _normalized(direct)


def _same_party(combined, single):
    parts = combined.split(' / ')
    return len(parts) == 2 and all(part.strip() for part in parts) and single in parts


def _matches(row, direct, booking_links):
    if not (row.get('value_date') or '').strip() or row['value_date'] != direct.get('value_date'):
        return False
    if booking_links([row], [direct]):
        return True

    # Permit the two import formatting differences only with independent anchors.
    if (not (row.get('counterparty_account') or '').strip()
            or row['counterparty_account'] != direct.get('counterparty_account')):
        return False
    name, other = row.get('name') or '', direct.get('name') or ''
    purpose, original = row.get('purpose') or '', direct.get('purpose') or ''
    if not all(text.strip() for text in (name, other, purpose, original)):
        return False
    marker = _normalized(purpose) != _normalized(original)
    if marker and not _marker_matches(purpose, original):
        return False
    comparison = dict(row, purpose=original)
    target = direct
    if _same_party(name, other):
        comparison['name'] = other
    elif _same_party(other, name):
        target = dict(direct, name=name)
    elif not marker or _normalized(name) != _normalized(other):
        return False
    # Keep all writer vetoes, including conflicting references and mandates.
    return bool(booking_links([comparison], [target]))


def _has_id(row):
    identifier = row.get('id')
    return type(identifier) is int or (isinstance(identifier, str) and bool(identifier.strip()))


def _confirmed(rows, evidence, booking_links):
    if len(rows) != len(evidence) or any(row.get('source_conflict') for row in rows):
        return False
    if not all(map(_has_id, rows)) or len({row['id'] for row in rows}) != len(rows):
        return False
    if any(row.get('additional_sources') is not None
           and not isinstance(row['additional_sources'], list) for row in rows):
        return False
    # Evaluate all pairs independently. A higher-ranked match must never hide
    # another possible partner in a repeated-amount group.
    used = set()
    for row in rows:
        candidates = [i for i, direct in enumerate(evidence) if _matches(row, direct, booking_links)]
        if len(candidates) != 1 or candidates[0] in used:
            return False
        used.add(candidates[0])
    return True


def annotate(records, direct_rows, booking_links):
    """Mark uniquely corroborated rows in place and return the number newly marked.

    direct_rows contains parsed converted() lines strictly before each account's
    cutoff. The caller owns the cutoff and supplies the writer's booking_links.
    """
    evidence, history = defaultdict(list), defaultdict(list)
    occurrences = Counter()
    for row in direct_rows:
        if _has_id(row):
            occurrences[row['account_number'], row['id']] += 1
        evidence[_bucket(row)].append(row)
    for row in records:
        if row.get('booked') and (key := _bucket(row)) in evidence:
            history[key].append(row)

    count = 0
    for key, rows in history.items():
        direct = evidence[key]
        if any(not r.get('booked') or r.get('direct_source') != 'FinTS'
               or not _has_id(r) or r.get('source_conflict')
               or occurrences[r['account_number'], r['id']] != 1 for r in direct):
            continue
        if not _confirmed(rows, direct, booking_links):
            continue
        for row in rows:
            additional = row.get('additional_sources') or []
            if row.get('direct_source') == 'FinTS' or 'FinTS' in additional:
                continue
            if row.get('direct_source'):
                row['additional_sources'] = [*additional, 'FinTS']
            else:
                row['direct_source'] = 'FinTS'
            count += 1
    return count
