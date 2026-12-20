"""Recognize card closing summaries without creating or changing any bookings.

Only retain opaque ledger identities and the date and size of each group.
PDF text and the full card number stay in memory in the reconciliation job.
"""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
import re

MONTHS = ('Januar Februar März April Mai Juni Juli August September Oktober November Dezember').split()


def parse_miles(text):
    """Read the printed billing date, not the delivery date or filename."""
    lines = [' '.join(line.split()) for line in text.splitlines()]
    if 'Umsatzabrechnung' not in lines or 'Miles & More MyFlex Credit Card (Kreditkarte)' not in lines:
        return None
    headers = set()
    for line in lines:
        match = re.fullmatch(r'\d+/\d+ ((?:\d{4} ){3}\d{4}) \d+/\d+ \d+ (\d{1,2})\. (\w+) (\d{4})', line)
        if match and match[3] in MONTHS:
            headers.add((match[1].replace(' ', ''), date(int(match[4]), MONTHS.index(match[3]) + 1, int(match[2]))))
    if len(headers) != 1:
        return None
    number, day = headers.pop()

    def charge(label):
        matches = [m[1] for line in lines if (m := re.fullmatch(label + r' -([\d.]+,\d{2})', line))]
        if len(matches) == 1:
            return Decimal(matches[0].replace('.', '').replace(',', '.'))

    closing, collection = charge('Saldo'), charge('Belastungsbetrag')
    if not closing or not collection or collection > closing:
        return None
    return number, day, closing, collection


def euros(row):
    return Decimal(str(row['amount'])) if row['booked'] and row['currency'] == 'EUR' else None


def day_of(row):
    return date.fromisoformat(row['booking_date'])


def is_summary(row):
    return (type(row['id']) is int and (euros(row) or 0) > 0
            and re.match(r'(?:kredit)?kartenabrechnung\b', row.get('name') or '', re.I))


def confirmed(rows, evidence, identity):
    """Map proof keys to the exact row objects, while all linked credits remain unambiguous."""
    if not evidence:
        return {}
    wanted = set(evidence)
    for proof in evidence.values():
        wanted.update(proof['legs'])
    found = {}
    counts = Counter()
    for row in rows:
        if (euros(row) or 0) <= 0:
            continue
        signature = row['account'], row['account_number'], day_of(row), euros(row)
        counts[signature] += 1
        if (token := identity(row)) in wanted and not row.get('source_conflict'):
            found[token] = (row, signature)
    unique = {token: row for token, (row, signature) in found.items() if counts[signature] == 1}
    return {token: id(unique[token]) for token, proof in evidence.items()
            if token in unique and is_summary(unique[token]) and proof['legs']
            and all(leg in unique for leg in proof['legs'])}


def unique_legs(day, closing, collection, number, card_rows, funding):
    """Require one direct collection and all residual transfers with independent opposite legs."""
    credits = [r for r in card_rows if 1 <= (day_of(r) - day).days <= 7 and (euros(r) or 0) > 0]
    if not credits or sum(map(euros, credits)) != closing:
        return None
    debits = set()
    collected = 0
    for credit in credits:
        label = (credit.get('name') or '').strip().upper()
        if 'LASTSCHRIFT' in label and euros(credit) == collection:
            delay = range(0, 8)
            collected += 1
        elif 'ÜBERWEISUNG' in label:
            delay = range(-3, 2)
        else:
            return None
        matches = [i for i, row in enumerate(funding)
                   if euros(row) == -euros(credit) and (day_of(row) - day_of(credit)).days in delay
                   and 'deutsche bank' in (row.get('name') or '').casefold()
                   and number in re.findall(r'(?<!\d)\d{16}(?!\d)', ''.join((row.get('purpose') or '').split()))]
        if len(matches) != 1 or matches[0] in debits:
            return None
        debits.add(matches[0])
    return credits if collected == 1 else None


def covered_day(day, as_of):
    # Allow for a summary booked three days early and credits up to seven days later.
    return 7 <= (as_of - day).days <= 86


def miles_evidence(texts, key, original, published, windows, identity):
    """Use reconciliation.parse results and source_windows. Never trust a label or amount alone."""
    name, number = key
    if (not number or len(number) != 16 or key not in original[0] or key not in published[0]
            or original[0][key]['bank_code'] != published[0][key]['bank_code']):
        return {}
    cards = [w for w in windows.get(number, []) if w.get('rolling') and w.get('method') == 'FinTS'
             and w.get('name') == name and w.get('bic') == original[0][key]['bank_code']]
    if len(cards) != 1:
        return {}
    card, = cards
    as_of = datetime.fromisoformat(card['at']).date()
    funding = [r for account, sources in windows.items() if account != number
               for w in sources if w['method'] == 'PSD2' for r in w['rows']]
    statements = defaultdict(set)
    for text in texts:
        statement = parse_miles(text)
        if not statement:
            continue
        printed, day, closing, collection = statement
        if number in (printed, printed[:4] + '*' * 8 + printed[-4:]):
            statements[day].add(statement)
    candidates = []
    for day, versions in statements.items():
        if len(versions) != 1 or not covered_day(day, as_of):
            continue
        printed, _, closing, collection = next(iter(versions))
        summaries = [r for r in original[1][key] if is_summary(r)
                     and euros(r) == closing and 0 <= (day - day_of(r)).days <= 3]
        if len(summaries) != 1:
            continue
        summary, = summaries
        if any(day_of(r) == day_of(summary) and euros(r) == closing for r in card['rows']):
            continue
        token = identity(summary)
        credits = unique_legs(day, closing, collection, printed, card['rows'], funding)
        if not credits:
            continue
        def signature(row):
            return day_of(row), euros(row)
        required = Counter(map(signature, credits))
        if any(n != 1 for n in required.values()):
            continue
        legs = [identity(row) for row in published[1][key] if signature(row) in required]
        if len(legs) == len(required):
            candidates.append((token, dict(date=day.isoformat(), payments=len(credits), legs=legs)))
    counts = Counter(token for token, _ in candidates)
    uses = Counter(leg for _, proof in candidates for leg in proof['legs'])
    proofs = {token: proof for token, proof in candidates
              if counts[token] == 1 and all(uses[leg] == 1 for leg in proof['legs'])}
    valid = (confirmed(original[1][key], proofs, identity).keys()
             & confirmed(published[1][key], proofs, identity).keys())
    return {token: proofs[token] for token in valid}
