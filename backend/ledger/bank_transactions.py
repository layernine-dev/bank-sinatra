"""Single locked publisher for MoneyMoney, FinTS, portal and PSD2 data.

The operator supplies private account mappings and destinations. Keep history
outside rolling bank windows and prefer the richer export on overlap.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import fcntl
import json
import category_filters as cf
import historical_evidence
try:
    import banking_ledger
except ModuleNotFoundError:
    import ledger as banking_ledger
import os
from pathlib import Path
import pwd
import provider_settings as site
import re
import stat
import subprocess
import tempfile
import time

CONFIG = json.loads(Path(os.environ.get('BANK_WRITER_CONFIG', '/etc/banking/writer.json')).read_text(encoding='utf-8'))
TARGET = Path(CONFIG['export'])
LOCK = Path(CONFIG['lock'])
ACCOUNTS = 'Konten.jsonl'
YEAR_FILE = re.compile(r'\d{4}\.jsonl')
TEMPORARY = '.bank-transactions-'
# fints-backup's files: <IBAN>.jsonl with every booking it fetched, accounts.json with the balances.
STORE = Path(CONFIG['store'])
MILES = STORE / 'miles' / 'window.json'
AMEX = STORE / 'amex' / 'window.json'
AMAZON = STORE / 'amazon' / 'window.json'


@dataclass(frozen=True)
class Account:
    name: str    # the account's name in the export, which finanzen's and budget's settings use
    since: date  # the first booking day taken from FinTS
    kind: str = "Girokonto"
    company: bool = False


FINTS = {number: Account(item['name'], date.fromisoformat(item['since']),
                         item.get('kind', 'Girokonto'), item.get('company', False))
         for number, item in CONFIG.get('fints', {}).items()}

# Keys of the export that not every booking has, in the export's order; the values come from the
# bank's CAMT data that fints-backup keeps in `raw`.
PARTY = 'EntryDetails.TransactionDetails.RelatedParties.'
AGENT = 'EntryDetails.TransactionDetails.RelatedAgents.{}Agent.FinancialInstitutionIdentification.BICFI'
REMITTANCE = 'EntryDetails.TransactionDetails.RemittanceInformation.Unstructured'
MANDATE = 'EntryDetails.TransactionDetails.References.MandateIdentification'
SURROGATE = re.compile('[\ud800-\udfff]')
# The bank appends the SEPA fields to the remittance text ("… EREF: … IBAN: … BIC: … ABWA: …"); the
# export has them in fields of their own, as MoneyMoney writes the purpose without them.
SEPA_FIELDS = re.compile(r'\s+(?:EREF|MREF|CRED|IBAN|BIC|ABWA|ABWE|KREF|COAM|OAMT|DEBT|PURP|SVWZ):\s.*$', re.S)


class Number(str):
    """A decimal amount to serialize as a JSON number without rounding through float."""


def money(value: Decimal) -> Number:
    number = f'{value:.2f}'
    return Number('0.00' if number == '-0.00' else number)


def encode(value) -> str:
    """JSON in insertion order with amounts as written by `money`, as the MoneyMoney export writes it."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError('Non-finite amount')
        return money(value)
    if isinstance(value, Number):
        return value
    if isinstance(value, dict):
        return '{' + ','.join(f'{json.dumps(key)}:{encode(item)}' for key, item in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ','.join(map(encode, value)) + ']'
    if isinstance(value, str):
        # Providers can cut an emoji in half. UTF-8 cannot represent the remaining surrogate.
        value = SURROGATE.sub('\ufffd', value)
    return json.dumps(value, ensure_ascii=False)


def sort_key(row: dict) -> tuple:
    """The export's order: booking day, account, account number, id (MoneyMoney's numbers first)."""
    identifier = row.get('id')
    return (row['booking_date'], row.get('account') or '', row.get('account_number') or '',
            (0, identifier, '') if isinstance(identifier, int) else (1, 0, str(identifier)))


def lines(text: str) -> list[str]:
    # Bank text can contain U+2028 or U+0085, which splitlines would treat as the end of a record.
    return [line + '\n' for line in text.split('\n') if line.strip()]


def text(raw: dict, key: str) -> str | None:
    value = raw.get(key)
    return value.strip() or None if isinstance(value, str) else None


def booking_day(row: dict) -> str:
    raw = row.get('raw') or {}
    return (raw.get('entry_date') or raw.get('BookingDate.Date') or row['booking_date'])[:10]


def purpose(raw: dict) -> str | None:
    remittance = text(raw, REMITTANCE) or text(raw, 'purpose')
    return SEPA_FIELDS.sub('', remittance).strip() or None if remittance else None


def converted(row: dict, iban: str, account: Account) -> str:
    """A booking of the FinTS store as a line of the export."""
    raw = row['raw']
    if raw.get('Status.Code', 'BOOK') != 'BOOK':
        raise ValueError(f'FinTS entry for {account.name} is not booked: {raw.get("Status.Code")}')
    outgoing = raw.get('CreditDebitIndicator') == 'DBIT'
    # The other side, as MoneyMoney names it: "<ultimate party> / <party>" when the bank names one.
    party = text(raw, 'applicant_name')
    sides = ('Creditor', 'Debtor') if outgoing else ('Debtor', 'Creditor')
    ultimate = next((name for side in sides if (name := text(raw, f'{PARTY}Ultimate{side}.Party.Name'))), None)
    name = f'{ultimate} / {party}' if party and ultimate else party or ultimate
    description = purpose(raw)
    if account.kind == 'Kreditkarte' and not name and description:
        name, description = historical_evidence.card_fields(description)
    bic = text(raw, AGENT.format(sides[0]))
    if bic and len(bic) == 11 and bic.endswith('XXX'):
        bic = bic[:8]
    reference = text(raw, 'end_to_end_reference')
    optional = {
        'counterparty_account': text(raw, 'applicant_iban'),
        'counterparty_bank': bic,
        'booking_text': text(raw, 'AdditionalEntryInformation'),
        'end_to_end_reference': None if reference == 'NOTPROVIDED' else reference,
        'mandate_reference': text(raw, MANDATE),
        'creditor_id': text(raw, 'applicant_creditor_id'),
        'return_reason': next((text(raw, key) for key in sorted(raw) if 'ReturnInformation' in key and key.endswith('Code')), None),
    }
    line = {
        'booking_date': booking_day(row), 'account': account.name, 'account_number': iban, 'id': row['id'],
        'value_date': (raw.get('ValueDate.Date') or raw.get('date') or booking_day(row))[:10],
        'amount': money(Decimal(row['amount'])), 'currency': raw.get('currency') or 'EUR', 'booked': True,
        'name': name, 'purpose': description, 'category': [], 'direct_source': 'FinTS',
        **{key: value for key, value in optional.items() if value},
    }
    return encode(line) + '\n'


def fints_lines(iban: str, account: Account, earlier=None) -> list[str]:
    path = STORE / f'{iban}.jsonl'
    if not path.is_file():
        raise RuntimeError(f'fints-transactions has not fetched {account.name} yet')
    rows = [json.loads(line) for line in lines(path.read_text(encoding='utf-8'))]
    result = []
    for row in rows:
        if booking_day(row) >= account.since.isoformat():
            result.append(converted(row, iban, account))
        elif earlier is not None and row['raw'].get('Status.Code', 'BOOK') == 'BOOK':
            earlier.append(json.loads(converted(row, iban, account), parse_float=Number))
    return result


def booking_links(before, after):
    """Match within a day/amount bucket, never by order or amount alone."""
    def evidence(a, b):
        def normalized(row, key):
            return ' '.join((row.get(key) or '').casefold().split())
        usable = banking_ledger.usable_reference
        if a['account'] != b['account'] or a['account_number'] != b['account_number']:
            return 0
        for field in ('counterparty_account', 'creditor_id', 'mandate_reference'):
            if a.get(field) and b.get(field) and a[field] != b[field]:
                return 0
        refs = [normalized(row, 'end_to_end_reference') for row in (a, b)]
        if all(map(usable, refs)) and refs[0] != refs[1]:
            return 0
        if a['id'] == b['id'] and usable(a['id']):
            return 3
        payments = [row.get('paypal_payment') or row.get('paypal_event') for row in (a, b)]
        if payments[0] and payments[0] == payments[1]:
            return 3
        if all(map(usable, refs)):
            return 2 if refs[0] == refs[1] else 0
        names = [normalized(row, 'name') for row in (a, b)]
        if all(names) and names[0] != names[1]:
            return 0
        descriptions = [normalized(row, 'purpose') for row in (a, b)]
        if all(descriptions) and descriptions[0] != descriptions[1]:
            return 0
        return int(all(map(usable, names)) or all(map(usable, descriptions)))

    scores = {(i, j): evidence(a, b) for i, a in enumerate(before) for j, b in enumerate(after)}
    links = {}
    for score in (3, 2, 1):
        possible = [(i, j) for (i, j), rank in scores.items()
                    if rank == score and i not in links and j not in links.values()]
        for i, j in possible:
            if sum(x == i or y == j for x, y in possible) == 1:
                links[i] = j
    return links


def corrected(prior, current):
    """The same source reports one booking under another day or amount.

    An id can be reused, and a merchant can charge the same amount again. Require a matching
    purpose or payment reference as well."""
    if (type(prior['id']) is not type(current['id']) or prior['id'] != current['id']
            or not banking_ledger.usable_reference(prior['id']) or prior['currency'] != current['currency']):
        return False
    days = abs((date.fromisoformat(prior['booking_date']) - date.fromisoformat(current['booking_date'])).days)
    repriced = Decimal(prior['amount']) != Decimal(current['amount'])
    if days > 7 or bool(days) == repriced:
        return False
    a, b = dict(prior, id=None), dict(current, id=None)
    return bool(booking_links([a], [b])) and corroborated(a, b)


def corroborated(a, b):
    """Independent payment evidence beyond a shared merchant name."""
    usable = banking_ledger.usable_reference
    def token(value):
        return ''.join(c for c in str(value or '').casefold() if c.isalnum())
    if usable(a['id']) and a['id'] == b['id']:
        return True
    # Compare against both names so the result never depends on argument order.
    merchants = {token(r.get('name')) for r in (a, b)} - {''}
    return any(usable(a.get(field)) and a[field] == b.get(field) and token(a[field]) not in merchants
               for field in ('end_to_end_reference', 'purpose'))


def combine_evidence(primary, other, *, inherit_category=False):
    """Keep the selected row and its identity. Never increase bucket multiplicity."""
    if primary.get('source_conflict') or other.get('source_conflict'):
        return
    if type(primary['id']) is not int and (type(other['id']) is int or other.get('also_imported')):
        primary['also_imported'] = True
    methods = list(dict.fromkeys(method for row in (primary, other)
                                 for method in (row.get('direct_source'), *(row.get('additional_sources') or []))
                                 if method))
    if methods:
        primary['direct_source'] = methods[0]
    if len(methods) > 1:
        primary['additional_sources'] = methods[1:]
    # A merchant-only union may merge sources for display, but its digests
    # never become evidence for a later decision link. Serialize sorted so a
    # fresh import and a republished row stay byte-identical.
    if primary['booked'] == other['booked'] and corroborated(primary, other):
        own = banking_ledger.settlement_hint(primary)
        linked = banking_ledger.settlement_hint(other)
        alternatives = (banking_ledger.references(own) | banking_ledger.references(linked)) - {own['reference']}
        if alternatives:
            primary['corroborated_references'] = sorted(alternatives)
    if methods and inherit_category and not primary['category']:
        # A published funding debit shows Umbuchungen. Only its earlier category is a source value.
        category = other.get('original_category', other.get('paypal_original', other['category']))
        if category:
            primary['category'] = category
            contributors = ['MoneyMoney'] if type(other['id']) is int else other.get('enriched_by') or []
            if contributors:
                primary['enriched_by'] = list(dict.fromkeys([*(primary.get('enriched_by') or []), *contributors]))


def link_decisions(records, published, choices):
    """Retain a decision across a provider id change only on reciprocal evidence.

    Returns the ids of rows that carried fields from a publication outside their bucket.
    """
    def bucket(row):
        return row['account_number'], row['account'], row['booking_date'], Decimal(row['amount']), row['currency']
    def evidence(row):
        return banking_ledger.references(banking_ledger.settlement_hint(row))
    before, after = defaultdict(list), defaultdict(list)
    for row in records:
        row.pop('decision_origin', None)
        if row['booked']:
            after[bucket(row)].append(row)
    waiting, seen, carried = defaultdict(list), Counter(), set()
    for line in published:
        row = json.loads(line, parse_float=Number)
        if row['booked']:
            before[bucket(row)].append(row)
        else:
            waiting[banking_ledger.identity(row)].append(row)
    own = {banking_ledger.identity(row) for rows in before.values() for row in rows}

    def origin_of(row):
        uid = banking_ledger.identity(row)
        inherited = row.get('decision_origin') or row.get('settled_from')
        # A decision belongs to the booking that is published under its key again.
        return uid if uid in choices or not inherited or inherited in own else inherited
    # A pending row keeps its own identity while it waits. Carry an earlier key
    # (read state) and an owner's decision origin from its last publication,
    # e.g. after an account rename, but only on one unconflicted match.
    for row in records:
        if not row['booked']:
            seen[banking_ledger.identity(row)] += 1
    for row in records:
        uid = banking_ledger.identity(row)
        if row['booked'] or row.get('source_conflict') or seen[uid] != 1 or len(waiting[uid]) != 1:
            continue
        prior, = waiting[uid]
        if prior.get('source_conflict'):
            continue
        chain = [row.get('previous_key'), *row.get('previous_keys', []),
                 prior.get('previous_key'), *prior.get('previous_keys', [])]
        chain = [k for k in dict.fromkeys(k for k in chain if k) if k != uid]
        if chain:
            row['previous_key'] = chain[0]
            if len(chain) > 1:
                row['previous_keys'] = chain
            carried.add(id(row))
        origin = prior.get('decision_origin')
        if origin in choices and uid not in choices:
            row['decision_origin'] = origin
            carried.add(id(row))

    def by_id(groups):
        index = defaultdict(list)
        for row in (row for rows in groups.values() for row in rows):
            index[row['account_number'], row['account'], type(row['id']), row['id']].append(row)
        return index

    def alike(row, rows):
        return sum(bool(booking_links([dict(row, id=None)], [dict(other, id=None)])) for other in rows)
    # A correction moves a booking to another bucket under its own id. Its earlier
    # version makes no claim on the bookings that remain in the bucket it left.
    # If that bucket still holds as many similar bookings, the id may have been reused.
    corrections, final = {}, by_id(after)
    for key, old in by_id(before).items():
        new = final.get(key, [])
        old = [row for row in old if len(new) == 1 and corrected(row, new[0])]
        if (len(old) == 1
                and alike(old[0], after[bucket(old[0])]) < alike(old[0], before[bucket(old[0])])):
            corrections[id(old[0])] = old[0], new[0]
    for key, old in before.items():
        old = [row for row in old if id(row) not in corrections]
        new = after.get(key, [])
        if not (old and new):
            continue
        origins = [origin_of(row) for row in old]
        links = booking_links(old, new)
        # A reciprocal name match can corroborate an observation but cannot
        # move an owner's category to a different booking by itself.
        for i, j in list(links.items()):
            if origins[i] not in choices:
                continue
            a, b = old[i], new[j]
            if banking_ledger.identity(a) == banking_ledger.identity(b):
                continue
            # Only versioned references from corroborated unions count here.
            if not (evidence(a) & evidence(b) or corroborated(a, b)):
                del links[i]
        disputed = any(origin in choices and i not in links for i, origin in enumerate(origins))
        if disputed:
            # Decide the entire bucket before copying any predecessor links.
            if (len(old) == len(new) and not any(banking_ledger.identity(row) in choices for row in new)
                    and not any(row.get('paypal_status') for row in old)):
                for row, prior in zip(new, old):
                    row.clear()
                    row.update(prior, source_conflict=True)
                continue
            for row in new:
                row['source_conflict'] = True
        for i, j in links.items():
            prior, current = old[i], new[j]
            if prior.get('source_conflict') or current.get('source_conflict'):
                continue
            # The viewer may skip several publications. Keep every distinct
            # reciprocal predecessor, then exclude the final key after PayPal.
            chain = [banking_ledger.identity(prior), prior.get('previous_key'), *prior.get('previous_keys', [])]
            current['previous_keys'] = list(dict.fromkeys(k for k in chain if k))
            combine_evidence(current, prior)
        if not any(k in choices for k in origins):
            continue
        for i, origin in enumerate(origins):
            if origin not in choices or i not in links:
                continue
            row = new[links[i]]
            if old[i].get('source_conflict') or row.get('source_conflict'):
                if (old[i].get('decision_origin') == origin
                        and banking_ledger.identity(row) == banking_ledger.identity(old[i])):
                    row['decision_origin'] = origin
                continue
            if banking_ledger.identity(row) not in choices:
                row['decision_origin'] = origin
    # The earlier keys and the owner's decision follow the corrected booking. Its own id proves the
    # link, so a conflict between sources about the rest of the bucket does not matter here.
    for prior, current in corrections.values():
        uid = banking_ledger.identity(prior)
        chain = [uid, prior.get('previous_key'), *prior.get('previous_keys', []),
                 current.get('previous_key'), *current.get('previous_keys', [])]
        current['previous_keys'] = list(dict.fromkeys(k for k in chain if k))
        origin = origin_of(prior)
        if (origin in choices and 'decision_origin' not in current
                and banking_ledger.identity(current) not in choices):
            current['decision_origin'] = origin
        carried.add(id(current))
    return carried


def fints_overlay(iban: str, account: Account, source: list[dict], earlier=None) -> list[str]:
    """Enrich FinTS without dropping newer export rows or repeating them on settlement."""
    direct, imported = defaultdict(list), defaultdict(list)
    pending, unrelated = [], []
    def key(row):
        return row['booking_date'], row['currency'], Decimal(row['amount'])

    for line in fints_lines(iban, account, earlier):
        row = json.loads(line, parse_float=Number)
        direct[key(row)].append(row)
    for row in source:
        if (row['account'], row['account_number']) != (account.name, iban):
            unrelated.append(row)
            continue
        if row['booking_date'] < account.since.isoformat():
            continue
        if row['booked']:
            imported[key(row)].append(row)
        else:
            pending.append(row)
    for group, rows in imported.items():
        matches = direct[group]
        links = booking_links(rows, matches)
        keep_import = len(rows) > len(matches) and all(isinstance(r['id'], int) for r in rows)
        incomplete = len(links) < min(len(rows), len(matches))
        for i, j in (() if incomplete else links.items()):
            previous = rows[i]
            if keep_import:
                combine_evidence(previous, matches[j])
                continue
            combine_evidence(matches[j], previous, inherit_category=True)
        if incomplete:
            for row in (rows if keep_import else matches):
                row['source_conflict'] = True
        if keep_import:
            # A card may already charge the balance for a future booking.
            direct[group] = rows
    result = [row for rows in direct.values() for row in rows]
    settled = {row['id'] for row in result if banking_ledger.usable_reference(row['id'])}
    result.extend(row for row in pending if row['id'] not in settled)
    result.extend(unrelated)
    return [encode(r) + '\n' for r in result]


def history(iban: str, account: Account, published: list[str]) -> list[str]:
    rows = [line for line in published if (row := json.loads(line)).get('account_number') == iban
            and row['account'] == account.name and row['booking_date'] < account.since.isoformat()]
    if (not rows and CONFIG['fints'][iban].get('require_history', True)) or any(
            json.loads(line).get('booked') is False for line in rows):
        raise RuntimeError(f'Missing or unsettled history for {account.name} before {account.since}')
    return rows


def balance_line(iban: str, account: Account, previous: str | None, stored: dict) -> str:
    """The account's line of Konten.jsonl with the balance FinTS reported."""
    balance = stored.get('balance')
    if not balance:
        raise RuntimeError(f'{STORE / "accounts.json"} holds no balance of {account.name}')
    line = json.loads(previous, parse_float=Decimal) if previous else {
        'name': account.name, 'number': iban, 'bank_code': stored.get('bic'), 'owner': None,
        'type': account.kind, 'group': [], 'currency': balance['currency'], 'balances': [], 'portfolio': False,
        'refreshed_at': None, 'uuid': None}
    fetched = datetime.fromisoformat(balance['fetched_at']).astimezone(timezone.utc)
    stamp = fetched.isoformat(timespec='seconds').replace('+00:00', 'Z')
    if not line['refreshed_at'] or datetime.fromisoformat(line['refreshed_at']) <= fetched:
        line['balances'] = [{'amount': money(Decimal(balance['amount'])), 'currency': balance['currency']}]
        line['refreshed_at'] = stamp
    line['direct'] = dict(method='FinTS', at=stamp, capabilities=['balance', 'bookings'])
    return encode(line) + '\n'


def year_lines(files: dict[str, str]) -> list[str]:
    return [line for name, content in files.items() if YEAR_FILE.fullmatch(name) for line in lines(content)]


class SnapshotError(ValueError):
    """A PSD2 snapshot that cannot be published. The message contains no booking text."""


def linked_lines(data: dict, account: dict) -> tuple[list[str], str]:
    iban = account['number']
    if account['bank_code'] == 'TRBKDEBB':
        available, = (x['balance_amount'] for x in data['balances']['balances']
                      if x['name'] == 'Balance of type "AVAILABLE"' and x['balance_amount']['currency'] == 'EUR')
        account['available'] = money(Decimal(available['amount']))
        account['available_at'] = data['fetched_at']
        entries = []
        occurrences = defaultdict(int)
        for t in data['transactions']:
            # Only booked rows are published. No other state can affect the account.
            if t['status'] != 'BOOK':
                continue
            if t['credit_debit_indicator'] not in ('DBIT', 'CRDT') or not t['booking_date']:
                raise SnapshotError('missing booking date or debit/credit indicator')
            currency = t['transaction_amount']['currency']
            value = abs(Decimal(t['transaction_amount']['amount']))
            signed = money(-value if t['credit_debit_indicator'] == 'DBIT' else value)
            day = date.fromisoformat(t['booking_date']).isoformat()
            key = f'tr:{day}:{currency}:{signed}'
            occurrences[key] += 1
            entries.append(encode(dict(booking_date=day, value_date=t['value_date'] or day,
                account=account['name'], account_number=iban, amount=signed, currency=currency,
                id=f'{key}:{occurrences[key]}', booked=True, name=None,
                purpose='Trade Republic · Buchung ohne Verwendungszweck', category=[])) + '\n')
        return entries, encode(account) + '\n'
    balance = next((x['balance_amount'] for x in data['balances']['balances']
                    if x['balance_type'] == 'CLBD' and x['balance_amount']['currency'] == account['currency']), None)
    if not balance:
        raise SnapshotError('missing closing balance')
    account['balances'] = [dict(amount=money(Decimal(balance['amount'])), currency=balance['currency'])]
    account['refreshed_at'] = datetime.fromisoformat(data['fetched_at']).isoformat(timespec='seconds').replace('+00:00', 'Z')
    result = []
    for t in data['transactions']:
        # A skipped row could hide a booking. Refuse every state that is neither booked nor pending.
        if t['status'] not in ('BOOK', 'PDNG'):
            state = t['status'] if re.fullmatch('[A-Z]{4}', str(t['status'])) else 'missing'
            raise SnapshotError(f'unexpected booking state ({state})')
        if t['credit_debit_indicator'] not in ('DBIT', 'CRDT'):
            raise SnapshotError('missing debit or credit indicator')
        debit = t['credit_debit_indicator'] == 'DBIT'
        side = 'creditor' if debit else 'debtor'
        amount = abs(Decimal(t['transaction_amount']['amount']))
        if not t['entry_reference'] or not t['booking_date']:
            raise SnapshotError('missing booking reference or date')
        row = dict(booking_date=date.fromisoformat(t['booking_date']).isoformat(), account=account['name'], account_number=iban,
                   id='ais:' + t['entry_reference'], value_date=t['value_date'] or t['booking_date'],
                   amount=money(-amount if debit else amount), currency=t['transaction_amount']['currency'],
                   booked=t['status'] == 'BOOK', name=(t[side] or {}).get('name'),
                   purpose=' '.join(t['remittance_information'] or []) or None, category=[])
        other = (t[side + '_account'] or {}).get('iban')
        if other:
            row['counterparty_account'] = other
        result.append(encode(row) + '\n')
    return result, encode(account) + '\n'


def _account_bindings(accounts, existing):
    """Rows identify an account by name and number. Metadata must agree across exports."""
    previous, incoming, ambiguous = {}, {}, set()
    owners, identities = {}, {}
    by_bank = defaultdict(set)
    for source, index in ((lines(existing.get(ACCOUNTS, '')), previous), (accounts, incoming)):
        for line in source:
            account = json.loads(line)
            key = account['name'], account['number']
            by_bank[account['number'], account.get('bank_code')].add(key)
            identity = account.get('bank_code'), account.get('uuid') or None
            known = identities.setdefault(key, identity)
            # A FinTS-only account has no import UUID until its first export.
            first_import = (key[1] in FINTS and FINTS[key[1]].name == key[0]
                            and index is incoming and key in previous and identity[0] and identity[1]
                            and known == (identity[0], None)
                            and (json.loads(previous[key]).get('direct') or {}).get('method') == 'FinTS')
            if not all(key) or key in index or (known != identity and not first_import):
                ambiguous.add(key)
            if uid := account.get('uuid'):
                other = owners.setdefault(uid, key)
                if other != key:
                    ambiguous.update((key, other))
            index[key] = line
    return previous, incoming, ambiguous, by_bank


def _verified_rename(iban, accounts, existing):
    """The published and the imported binding of one MoneyMoney account that changed only its name.

    Both sides must hold exactly one account with this number, the same non-empty UUID and the
    same bank code, and no other account may carry that UUID. Anything else stays ambiguous.
    """
    sides = [[json.loads(line) for line in lines(existing.get(ACCOUNTS, ''))], [json.loads(line) for line in accounts]]
    found = [[a for a in side if a.get('number') == iban] for side in sides]
    if any(len(group) != 1 for group in found):
        return None
    (old,), (new,) = found
    uid = old.get('uuid')
    if (not uid or new.get('uuid') != uid or not old.get('name') or not new.get('name')
            or old['name'] == new['name'] or old.get('bank_code') != new.get('bank_code')):
        return None
    if sum(a.get('uuid') == uid for side in sides for a in side) != 2:
        return None
    return (old['name'], iban), (new['name'], iban)


def _relabel(files, binding, name, choices=None):
    """Move one binding of `files` to `name`. With `choices`, rows keep their earlier key.

    The earlier identity goes into `previous_key` (read state) and, when the owner decided on it,
    into `decision_origin`, so link_decisions and settled_choices carry decisions to the new key.
    """
    moved = {}
    for file, content in files.items():
        if file != ACCOUNTS and not YEAR_FILE.fullmatch(file):
            moved[file] = content
            continue
        result, changed = [], False
        for line in lines(content):
            row = json.loads(line, parse_float=Number)
            if file == ACCOUNTS:
                if (row.get('name'), row.get('number')) == binding:
                    if choices is not None:
                        # Rules are keyed by account name. Keep earlier names, newest first.
                        earlier = [binding[0], *(row.get('previous_names') or [])]
                        row['previous_names'] = [n for n in dict.fromkeys(earlier) if n != name]
                    line, changed = encode(dict(row, name=name)) + '\n', True
            elif (row.get('account'), row.get('account_number')) == binding:
                if choices is not None:
                    prior = banking_ledger.identity(row)
                    chain = [prior, row.get('previous_key'), *row.pop('previous_keys', [])]
                    chain = list(dict.fromkeys(k for k in chain if k))
                    # The format compose publishes: one predecessor in previous_key.
                    row['previous_key'] = chain[0]
                    if len(chain) > 1:
                        row['previous_keys'] = chain
                    # The row's own decision outranks an inherited origin, as in link_decisions.
                    if prior in choices:
                        row['decision_origin'] = prior
                row['account'] = name
                line, changed = encode(row) + '\n', True
            result.append(line)
        moved[file] = ''.join(result) if changed else content
    return moved


def _pending_category(source, selected, observed, details, choices):
    """Prove a common category for an entire DKB authorization bucket, never a pairing."""
    if len(source) < 2 or len(source) != len(selected) or len(source) != len(observed):
        return
    before, after, direct = ([json.loads(line, parse_float=Number) for line in group]
                             for group in (source, selected, observed))
    category = before[0]['category']
    if (not isinstance(category, list) or not category
            or not all(isinstance(part, str) and part.strip() for part in category)
            or category[0].strip().casefold() == 'umbuchungen'
            or any(r['category'] != category for r in before) or any(r['category'] for r in after)):
        return
    ids = {r['id'] for r in direct}
    if (len(ids) != len(direct) or {r['id'] for r in after} != ids
            or len({r['id'] for r in before}) != len(before)):
        return
    # Compare the complete observations, including fields omitted by linked_lines.
    # Only the import can have individual references. They never leave this bucket.
    raw = [details.get(uid) for uid in ids]
    if any(not t or t.get('value_date') or t.get('creditor_account') or t.get('reference_number')
           or t.get('creditor_account_additional_identification') or t.get('credit_debit_indicator') != 'DBIT'
           or t.get('end_to_end_reference') or t.get('mandate_reference') or t.get('creditor_id')
           or t.get('transaction_id') for t in raw):
        return
    observations = [{k: v for k, v in t.items() if k != 'entry_reference'} for t in raw]
    if any(t != observations[0] for t in observations):
        return
    fields = {'account', 'account_number', 'booking_date', 'value_date', 'booked', 'amount',
              'currency', 'name', 'purpose', 'id', 'category'}
    imported = all(type(r['id']) is int for r in before)
    if imported:
        if (any(r.keys() - fields - {'booking_text', 'end_to_end_reference'} for r in before)
                or len({r.get('booking_text') for r in before}) != 1):
            return
    else:
        # A newer bank-only refresh may retain the prior group evidence only
        # for the same complete set of still-pending direct IDs.
        if ({r['id'] for r in before} != ids or any(
                not r.get('source_conflict') or r.get('enriched_by') != ['MoneyMoney'] for r in before)):
            return
    for r in after + direct + ([] if imported else before):
        if (r.get('direct_source') != 'PSD2'
                or r.keys() - fields - {'direct_source', 'source_conflict', 'enriched_by'}):
            return
    for r in before + after + direct:
        if (not banking_ledger.usable_reference(r['id']) or banking_ledger.identity(r) in choices
                or r['value_date'] != r['booking_date'] or Decimal(r['amount']) >= 0):
            return
        for field in ('name', 'purpose'):
            value = ' '.join((r.get(field) or '').split())
            if not banking_ledger.usable_reference(value) or value != ' '.join((before[0].get(field) or '').split()):
                return
    return category, ids


def merge_linked(rows: list[str], accounts: list[str], existing: dict[str, str], choices, *, excluded=(), notes=None):
    """Overlay rolling bank windows without discarding history or repeating equal payments.

    With `notes`, an unusable PSD2 snapshot only skips its own account, which stays as published.
    """
    def protected(group):
        # A category override (including a filter) can have an empty original.
        fields = ('source_conflict_protected', 'direct_source', 'additional_sources', 'previous_key',
                  'previous_keys', 'decision_origin', 'settled_from', 'original_category')
        return any(r.get('source_conflict') for r in group) and any(
            banking_ledger.identity(r) in choices or any(k in r for k in fields) for r in group)

    previous, incoming, ambiguous, by_bank = _account_bindings(accounts, existing)
    ambiguous.update(excluded)
    templates = {**incoming, **previous}
    snapshots = {}
    issuers = {}
    newest, ties = {}, set()
    for bank, bic in [('DKB', 'BYLADEM1001'), ('FYRST', 'PBNKDEFF'), ('Trade Republic', 'TRBKDEBB')]:
        for path in Path(CONFIG['ais']).glob(f'{bank}-*.json'):
            if path.is_symlink() or not path.is_file():
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            number = (data['account'].get('account_id') or {}).get('iban')
            candidates = by_bank[number, bic]
            if len(candidates) != 1:
                continue
            key, = candidates
            try:
                stamp = datetime.fromisoformat(data.get('fetched_at'))
                if stamp.tzinfo is None:
                    raise ValueError('Missing AIS timezone')
            except (TypeError, ValueError):
                ambiguous.add(key)
                continue
            if key not in newest or stamp > newest[key]:
                newest[key] = stamp
                ties.discard(key)
                snapshots[key] = data
                issuers[key] = bank
            elif stamp == newest[key] and data != snapshots[key]:
                ties.add(key)
    ambiguous.update(ties)
    pending_sources = set()
    capabilities = {key: (["available", "bookings"] if issuers[key] == 'Trade Republic'
                          else ["balance", "bookings", "pending"]) for key in snapshots}
    methods = {key: 'PSD2' for key in snapshots}
    portals = [STORE / name / 'window.json' for name in ('schwaebisch', 'sutor', 'advanzia', 'raisin')]
    for path in (MILES, AMAZON, AMEX, *portals):
        if path.exists():
            card = json.loads(path.read_text(encoding='utf-8'), parse_float=Number)
            account = card['account']
            key = account['name'], account['number']
            if key not in templates:
                continue
            template = json.loads(templates[key])
            if (key in snapshots or account.get('bank_code') != template.get('bank_code')
                    or any((row.get('account'), row.get('account_number')) != key for row in card['transactions'])
                    or (account.get('uuid') or None) != (template.get('uuid') or None)):
                ambiguous.add(key)
                continue
            snapshots[key] = card
            issuers[key] = path.parent.name
            features = ['balance']
            if path.parent.name != 'sutor':
                features.append('bookings')
            if path == AMEX or (path == AMAZON and card.get('pending_supported') is True):
                features.append('pending')
                pending_sources.add(key)
            if path != STORE / 'raisin' / 'window.json' and (path != MILES or 'Miles & More' in site.COMMANDS):
                features.append('documents')
            capabilities[key] = features
            methods[key] = 'FinTS' if path == MILES else 'Portal'
    def group(source):
        by_account = defaultdict(list)
        for line in source:
            row = json.loads(line)
            by_account[row['account'], row.get('account_number')].append(line)
        return by_account

    base, old = group(rows), group(year_lines(existing))
    categories = {}
    overlaid, skipped = set(), set()

    def refreshed(line):
        # MoneyMoney leaves the time empty until an account's first refresh.
        stamp = json.loads(line).get('refreshed_at')
        return datetime.fromisoformat(stamp) if stamp else datetime.min.replace(tzinfo=timezone.utc)

    def without_corrected(items, source, since=''):
        """Drop earlier copies of bookings that `source` now reports under another day or amount."""
        reported = defaultdict(list)
        for row in (json.loads(line, parse_float=Number) for line in source):
            if row['booked']:
                reported[type(row['id']), row['id']].append(row)
        # A source can deliver less than requested. Before its first booking nothing is proven.
        since = max(since, min((rows[0]['booking_date'] for rows in reported.values()), default=since))
        kept = []
        for line in items:
            row = json.loads(line, parse_float=Number)
            found = reported.get((type(row['id']), row['id']), ())
            if not (row['booked'] and row['booking_date'] >= since and len(found) == 1 and corrected(row, found[0])):
                kept.append(line)
        return kept

    for binding, data in snapshots.items():
        if binding in ambiguous:
            continue
        template = templates[binding]
        bic = json.loads(template).get('bank_code')
        if 'balances' not in data:
            direct = [encode(r) + '\n' for r in data['transactions']]
            balance = encode(data['account']) + '\n'
        else:
            try:
                # Cancelled and rejected transactions are not bookings.
                data = dict(data, transactions=[t for t in data['transactions'] if t['status'] not in ('CNCL', 'RJCT')])
                direct, balance = linked_lines(data, json.loads(template, parse_float=Number))
            except (ValueError, KeyError, TypeError, ArithmeticError) as error:
                if notes is None:
                    raise
                # Other messages can quote the bank's value.
                reason = error if isinstance(error, SnapshotError) else f'invalid data ({type(error).__name__})'
                notes.append(f'PSD2 skipped for {binding[0]}, keeping the published account: {reason}')
                skipped.add(binding)
                continue
        issuer = issuers[binding]
        # linked_lines supplies a display date even if AIS omitted the value date.
        # Only the original observation can corroborate an imported booking.
        details = {}
        if 'balances' in data and issuer != 'Trade Republic':
            for t in data['transactions']:
                uid = 'ais:' + t['entry_reference']
                details[uid] = None if uid in details else t
        old[binding] = without_corrected(old[binding], base[binding])
        if details:
            # Only inside the requested range does a missing earlier version prove the correction.
            since = (datetime.fromisoformat(data['fetched_at']).date() - timedelta(days=89)).isoformat()
            for published in (base, old):
                published[binding] = without_corrected(published[binding], direct, since)
        sources = [(incoming.get(binding), base[binding]), (previous.get(binding), old[binding]), (balance, direct)]
        try:
            timed = [(refreshed(line), line, items) for line, items in sources if line]
        except (TypeError, ValueError):
            continue
        if any(stamp.tzinfo is None for stamp, _, _ in timed):
            continue
        _, latest, current = max(timed, key=lambda source: source[0])
        # Booked-only feeds, including older Amazon snapshots, cannot expire pending entries.
        if 'balances' not in data and current is direct and binding not in pending_sources:
            current = base[binding] if binding in incoming else old[binding]
        # Preserve a complete set per booking day, signed amount and currency. Prefer
        # categorized export rows on ties. Pending entries expire with their source.
        booked, pending, enriched, observed = {}, {}, {}, {}
        originals = {}
        disputed = set()
        for _, items in sources:
            groups = defaultdict(list)
            for line in items:
                r = json.loads(line, parse_float=Decimal)
                if items is direct:
                    r = json.loads(line, parse_float=Number)
                    line = encode(dict(r, direct_source=methods[binding])) + '\n'
                groups[r['booked'], r['booking_date'], Decimal(r['amount']), r['currency']].append(line)
            for key, entries in groups.items():
                if key[0]:
                    prior = booked.get(key, [])
                    selected = entries if len(entries) > len(prior) else prior
                    if prior and prior != entries:
                        a, b = ([json.loads(line, parse_float=Number) for line in group]
                                for group in (prior, entries))
                        links = booking_links(a, b)
                        chosen = b if selected is entries else a
                        supported = issuer in ('DKB', 'raisin')
                        if supported and items is old[binding] and any(r.get('source_conflict') for r in b):
                            # Keep fresh import fields, including upstream categories.
                            # Retain predecessor keys only on the very same identity.
                            for i, j in links.items():
                                if chosen is a and a[i]['id'] == b[j]['id']:
                                    for field in ('previous_key', 'previous_keys'):
                                        if field in b[j]:
                                            a[i][field] = b[j][field]
                            if (len(a) != len(b) or len(links) != len(a)
                                    or any(a[i]['id'] != b[j]['id'] for i, j in links.items())):
                                disputed.add(key)
                            for row in chosen:
                                row['source_conflict'] = True
                        if supported and (protected(a) or protected(b)):
                            # Protection must survive a change in group size or selection.
                            disputed.add(key)
                            for row in chosen:
                                row.update(source_conflict=True, source_conflict_protected=True)
                        if items is direct and supported and key not in disputed and len(a) == len(b):
                            proof = b
                            if issuer == 'DKB':
                                proof = [dict(row, value_date=t.get('value_date'),
                                              end_to_end_reference=t.get('end_to_end_reference'))
                                         for row in b if (t := details.get(row['id']))]
                            complete = historical_evidence.formatted_links(
                                a, proof, issuer, banking_ledger.usable_reference)
                            if complete is None or (complete and not links.items() <= complete.items()):
                                links = {}
                            elif complete:
                                links = complete
                                for row in a:
                                    row.pop('source_conflict', None)
                        if (len(links) < min(len(a), len(b))
                                or supported and chosen is b
                                and any(row.get('source_conflict') for row in a)):
                            disputed.add(key)
                            # One source's multiplicity remains authoritative. Never
                            # add an uncertain second expense to a Budget bucket.
                            for row in chosen:
                                row['source_conflict'] = True
                        elif not any(row.get('source_conflict') for row in a + b):
                            for i, j in links.items():
                                if chosen is b:
                                    combine_evidence(b[j], a[i], inherit_category=True)
                                else:
                                    combine_evidence(a[i], b[j])
                        selected = [encode(row) + '\n' for row in chosen]
                    booked[key] = selected
                else:
                    if issuer == 'DKB' and items is base[binding] and len(entries) > 1:
                        originals[key] = entries
                    if items is direct:
                        observed[key] = entries
                    if all(isinstance(json.loads(line)['id'], int) for line in entries):
                        enriched.setdefault(key, entries)
                    if items is current:
                        pending[key] = entries
        for key, entries in pending.items():
            if len(enriched.get(key, [])) == len(entries):
                a, b = ([json.loads(line, parse_float=Number) for line in group] for group in (entries, enriched[key]))
                links = booking_links(a, b)
                if len(links) == len(entries):
                    for i, j in links.items():
                        combine_evidence(b[j], a[i])
                    pending[key] = [encode(row) + '\n' for row in b]
                elif entries != enriched[key]:
                    pending[key] = [encode(dict(row, source_conflict=True)) + '\n' for row in a]
            if key in observed and current is not direct:
                # Only annotate current authorizations. The direct feed must
                # never revive an expired authorization or replace this set.
                a, b = ([json.loads(line, parse_float=Number) for line in group]
                        for group in (pending[key], observed[key]))
                links = booking_links(a, b)
                if len(links) == min(len(a), len(b)) and not any(row.get('source_conflict') for row in a + b):
                    for i, j in links.items():
                        combine_evidence(a[i], b[j])
                pending[key] = [encode(row) + '\n' for row in a]
            if key in originals and key in observed and (True, *key[1:]) not in booked:
                proof = _pending_category(originals[key], pending[key], observed[key], details, choices)
                if proof:
                    categories[binding, key] = proof
        # A newer card window can settle an authorization before the next export.
        # A full merchant match still needs independent payment evidence.
        for key, entries in enriched.items():
            closed = booked.get((True, *key[1:]), [])
            if key in pending or len(entries) != 1 or len(closed) != 1:
                continue
            prior = json.loads(entries[0])
            final = json.loads(closed[0], parse_float=Number)
            proof = final
            if final.get('direct_source') == 'PSD2':
                raw = details.get(final['id'])
                if not raw or raw['status'] != 'BOOK':
                    continue
                # The selected booking may be historical. Require the current
                # window to confirm the same row before using its extra fields.
                current_row = next(r for line in direct if (r := json.loads(line, parse_float=Number))['id'] == final['id'])
                if (any(final.get(k) != current_row.get(k) for k in current_row if k != 'category')
                        or not booking_links([prior], [final])):
                    continue
                proof = dict(current_row, end_to_end_reference=raw.get('end_to_end_reference'),
                             creditor_id=raw.get('creditor_id'), mandate_reference=raw.get('mandate_reference'))
            names = [' '.join((row.get('name') or '').casefold().split()) for row in (prior, final)]
            source_category = prior.get('original_category', prior['category'])
            merchant = ''.join(c for c in names[0] if c.isalnum())
            corroborated = any(
                banking_ledger.usable_reference(prior.get(field)) and prior[field] == proof.get(field)
                and ''.join(c for c in str(prior[field]).casefold() if c.isalnum()) != merchant
                for field in ('end_to_end_reference', 'purpose'))
            if (source_category and not final['category'] and not isinstance(final['id'], int)
                    and not prior.get('source_conflict') and not final.get('source_conflict')
                    and corroborated and names[0] == names[1] and banking_ledger.usable_reference(names[0])
                    and len(re.findall(r'\w+', names[0])) >= 2 and booking_links([prior], [proof])):
                final['category'] = source_category
                final['enriched_by'] = list(dict.fromkeys([*(final.get('enriched_by') or []), 'MoneyMoney']))
                closed[0] = encode(final) + '\n'
        settled = {uid for entries in booked.values() for line in entries
                   if banking_ledger.usable_reference(uid := json.loads(line)['id'])}
        base[binding] = [line for entries in booked.values() for line in entries]
        base[binding].extend(line for entries in pending.values() for line in entries
                             if json.loads(line)['id'] not in settled)
        combined = json.loads(latest, parse_float=Number)
        direct_account = json.loads(balance, parse_float=Number)
        combined['direct'] = dict(method=methods[binding], capabilities=capabilities[binding],
                                  at=data.get('fetched_at') or direct_account['refreshed_at'])
        if bic == 'TRBKDEBB':
            # Available cash can differ from the booked closing balance. Preserve both timestamps.
            combined.update({k: direct_account[k] for k in ('available', 'available_at')})
            # Roll the last closing balance forward only when the new booked
            # movements independently explain the bank's available amount.
            if (binding in previous and latest == previous[binding] and combined['refreshed_at']
                    and datetime.fromisoformat(data['fetched_at']) > datetime.fromisoformat(combined['refreshed_at'])
                    and [b['currency'] for b in combined['balances']] == ['EUR']):
                def booked_euros(lines):
                    entries = (json.loads(line, parse_float=Decimal) for line in lines)
                    return sum((r['amount'] for r in entries if r['booked'] and r['currency'] == 'EUR'), Decimal(0))

                balance_eur = Decimal(combined['balances'][0]['amount'])
                projected = balance_eur + booked_euros(base[binding]) - booked_euros(old[binding])
                if projected == Decimal(combined['available']):
                    combined['balances'][0]['amount'] = money(projected)
                    combined['refreshed_at'] = data['fetched_at']

        latest = encode(combined) + '\n'
        overlaid.add(binding)
        if binding in incoming:
            accounts[accounts.index(incoming[binding])] = latest
        else:
            accounts.append(latest)

    # An import holds no bookings that only a direct source supplied. Keep them while that source's
    # window is missing or unusable, e.g. after the account was renamed or created again.
    for binding in incoming.keys() & previous.keys() - overlaid - set(excluded):
        imported, published = (json.loads(index[binding], parse_float=Number) for index in (incoming, previous))
        if (binding[1] in FINTS or imported.get('type') == 'PayPal'
                or base[binding] == old[binding] and binding not in skipped
                or imported.get('bank_code') != published.get('bank_code')):
            continue
        groups = defaultdict(lambda: ([], []))
        for side, items in enumerate((base[binding], without_corrected(old[binding], base[binding]))):
            for line in items:
                row = json.loads(line, parse_float=Decimal)
                if row['booked']:
                    groups[row['booking_date'], Decimal(row['amount']), row['currency']][side].append(line)
        retained = False
        for present, earlier in groups.values():
            if len(earlier) > len(present) and any(isinstance(json.loads(line)['id'], str) for line in earlier):
                # As above, the larger source remains authoritative for the entire group.
                base[binding] = [line for line in base[binding] if line not in present] + earlier
                retained = True
        fields = []
        if retained and refreshed(previous[binding]) > refreshed(incoming[binding]):
            fields += ['balances', 'refreshed_at']
        if binding in skipped:
            # The last usable read still supplies these rows. Keep its time as well.
            fields += [k for k in ('direct', 'available', 'available_at') if k in published]
        if fields:
            imported.update({k: published[k] for k in fields})
            accounts[accounts.index(incoming[binding])] = encode(imported) + '\n'
    rows[:] = [line for items in base.values() for line in items]
    return categories


def statement_balances(accounts):
    """Apply a newer verified statement without changing the PSD2 available amount or bookings."""
    if not site.TR_CASH:
        return
    path = site.INVENTORY.with_name('positions.json')
    try:
        stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8')
    except FileNotFoundError:
        return
    with stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError('Untrusted statement snapshot')
        snapshot, = json.load(stream)
    if snapshot['account'] != site.TR_ACCOUNT or snapshot['source'] != 'Trade Republic':
        raise ValueError('Unexpected statement source')
    stamp = snapshot['as_of']
    fetched = datetime.fromisoformat(stamp)
    if fetched > datetime.now(timezone.utc) or not snapshot['positions']:
        raise ValueError('Invalid statement date or holdings')
    values = [Decimal(r['value']) for r in snapshot['positions'] if r['value_currency'] == 'EUR']
    if len(values) != len(snapshot['positions']):
        raise ValueError('Unsupported portfolio currency')
    updates = [(site.TR_ACCOUNT, True, sum(values))]
    if 'cash_eur' in snapshot:
        updates.append((site.TR_CASH, False, Decimal(snapshot['cash_eur'])))
    for name, portfolio, value in updates:
        indices = [i for i, line in enumerate(accounts) if json.loads(line)['name'] == name]
        if not indices:
            continue
        i, = indices
        account = json.loads(accounts[i], parse_float=Number)
        if account['portfolio'] != portfolio or [b['currency'] for b in account['balances']] != ['EUR']:
            raise ValueError('Statement account mismatch')
        if not account['refreshed_at'] or datetime.fromisoformat(account['refreshed_at']) <= fetched:
            account.update(balances=[dict(currency='EUR', amount=value)], refreshed_at=stamp)
        if portfolio:
            account['direct'] = dict(method='Portal', at=stamp, capabilities=['balance', 'holdings', 'documents'])
        accounts[i] = encode(account) + '\n'


def retain_payments(records, published, snapshot, bindings):
    """Restore PayPal links that the payment window no longer lists.

    Imports and direct rows do not know them. Without its funding leg an expense would count
    twice, so restore a payment only if each of its original bookings is still present.
    An import can supply the wallet's own booking later. It then takes over the link, for a match
    by the same rule as inside the window, otherwise only if there is a single counterpart.
    """
    def value(row):
        return row['account_number'], row['account'], row['booking_date'], Decimal(row['amount']), row['currency']
    def key(row):
        return *value(row), type(row['id']), row['id']
    def is_derived(row):
        return str(row['id']).startswith(('paypal:', 'paypal-funding:'))
    archived = banking_ledger.paypal_archive(snapshot, published)
    payments, present = defaultdict(list), defaultdict(list)
    for row in published:
        if id(row) in archived and (event := row.get('paypal_payment') or row.get('paypal_event')):
            payments[event].append(row)
    if not payments:
        return
    own = defaultdict(list)
    for row in records:
        present[key(row)].append(row)
        if row['booked'] and not is_derived(row):
            own[value(row)].append(row)
    claims = Counter(value(row) for rows in payments.values() for row in rows)
    linked, merchants = set(), defaultdict(set)
    for rows in payments.values():
        for row in rows:
            linked.update(id(current) for current in present[key(row)])
            if row.get('paypal_payment'):
                merchants[value(row)].add(banking_ledger.merchant(row['name']))
    for _, rows in sorted(payments.items()):
        derived = [row for row in rows if is_derived(row)]
        legs = [(row, present[key(row)]) for row in rows if row not in derived]
        matched = any(row.get('paypal_status') == 'matched' for row in rows)
        if not matched and any(len(own[value(row)]) * claims[value(row)] > 1 for row in derived):
            continue
        supplied = []
        for row in derived:
            free = [r for r in own[value(row)] if id(r) not in linked]
            supplied.append((row, banking_ledger.wallet_purchase(free, row['name'], merchants[value(row)])
                             if row.get('paypal_payment') else banking_ledger.wallet_transfer(free)))
        if (any(len(found) != 1 for _, found in legs)
                or any((row['account'], row['account_number']) not in bindings for row in derived)
                or any(found is None or any(r.get('source_conflict') for r in found) for _, found in supplied)):
            continue
        supplied = [(row, found) for row, found in supplied if found]
        linked.update(id(current) for _, (current,) in supplied)
        replaced = {}
        for row, (current,) in legs + supplied:
            if not current.get('paypal_status'):
                current['paypal_original'] = current.get('original_category', current['category'])
                current.update({k: v for k, v in row.items()
                                if k in ('category', 'pair', 'pair_key') or k.startswith('paypal_') and k != 'paypal_original'})
            replaced[banking_ledger.identity(row)] = banking_ledger.identity(current)
        for _, (current,) in legs + supplied:
            if current.get('pair_key') in replaced:
                current['pair_key'] = replaced[current['pair_key']]
        taken = [row for row, _ in supplied]
        records.extend(row for row in derived if row not in taken and not present[key(row)])


def retain_matches(records, published, snapshot, wallet, choices):
    """Mark the bookings of published PayPal matches inside the payment window.

    Imports and direct reads do not know them. project_paypal then keeps a match although
    another equal payment or debit has appeared.
    """
    def bucket(row):
        return row['account_number'], row['account'], row['booking_date'], Decimal(row['amount']), row['currency']
    def scheme(row):
        return str(row['id']).partition(':')[0] if ':' in str(row['id']) else type(row['id'])
    active = {payment['id'] for payment in snapshot['payments'] if payment.get('id')}
    before, after, by_id = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in published:
        if row['booked']:
            before[bucket(row)].append(row)
    for row in records:
        if row['booked']:
            after[bucket(row)].append(row)
            by_id[row['account_number'], row['account'], type(row['id']), row['id']].append(row)
    known = {(type(row['id']), row['id']) for row in published}
    taken = set()

    def successor(row):
        same = by_id[row['account_number'], row['account'], type(row['id']), row['id']]
        exact = [new for new in same if bucket(new) == bucket(row)]
        if len(exact) == 1:
            return exact[0]
        if (row['account'], row['account_number']) == wallet:
            return None
        if len(same) == 1 and corrected(row, same[0]):
            return same[0]
        old, new = before[bucket(row)], after[bucket(row)]
        links = booking_links(old, new)
        i = next(i for i, other in enumerate(old) if other is row)
        if i in links:
            return new[links[i]]
        # Another source names the same bookings by other ids. Equal PayPal debits
        # of one day are interchangeable, but a new id of the same source is a new booking.
        free = [r for j, r in enumerate(new) if j not in links.values() and id(r) not in taken
                and (type(r['id']), r['id']) not in known and scheme(r) != scheme(row)
                and 'paypal' in f"{r['name']} {r['purpose']}".casefold()]
        return min(free, key=lambda r: str(r['id']), default=None)

    for row in published:
        event = row.get('paypal_payment') or row.get('paypal_event')
        if (row.get('paypal_status') != 'matched' or event not in active
                or str(row['id']).startswith(('paypal:', 'paypal-funding:'))):
            continue
        uid = banking_ledger.identity(row)
        if not row.get('paypal_payment') and uid in choices and 'pending:' + uid not in choices:
            continue
        current = successor(row)
        if current is None or id(current) in taken:
            continue
        taken.add(id(current))
        if not current.get('paypal_status'):
            field = 'paypal_payment' if row.get('paypal_payment') else 'paypal_event'
            current.update({field: event, 'paypal_status': 'matched',
                            'paypal_original': current.get('original_category', current['category'])})
    for event, bookings in banking_ledger.published_matches(snapshot, records, wallet, choices, {}, {}).items():
        for field, row in zip(('paypal_payment', 'paypal_event'), bookings):
            if row and not row.get('paypal_status'):
                row.update({field: event, 'paypal_status': 'matched',
                            'paypal_original': row.get('original_category', row['category'])})


def compose(files: dict[str, str], existing: dict[str, str], notes: list[str] | None = None, *,
            deferred: list[str] | None = None) -> dict[str, str]:
    """The folder's files from MoneyMoney's `files` and the FinTS store.

    With `notes`, an account whose FinTS part cannot be composed keeps its rows and balance as the
    folder holds them (`existing`) and the reason is added to `notes`, so MoneyMoney's other accounts
    still arrive; fints-transactions' own check reports the cause. Without, the error is raised.
    With `deferred` only, a writer.json name that the export does not hold yet for a single
    MoneyMoney account (a rename the next export brings) or an unusable PSD2 snapshot keeps that
    account as published and adds a note to `deferred`; every other error is still raised.
    """
    try:
        with os.fdopen(os.open(CONFIG['choices'], os.O_RDONLY | os.O_NOFOLLOW), encoding='utf-8') as stream:
            choices = json.load(stream)
    except FileNotFoundError:
        choices = {}
    # A MoneyMoney rename of a FinTS account (see _verified_rename) is published under the name
    # configured in writer.json, which finanzen's and budget's settings use:
    # - configured old name: the import's rows and account line move back to the old name, so the
    #   published history, keys and decisions stay as they are;
    # - configured new name: the published rows and account line move to the new name once; each
    #   row keeps its earlier key in previous_key and an owner's decision in decision_origin.
    # Either way only one binding remains, so neither the old binding nor an old direct window can
    # reappear next to it. Several candidates or a differing UUID or bank code stay ambiguous.
    accounts = lines(files.get(ACCOUNTS) or existing.get(ACCOUNTS) or '')
    for iban, account in FINTS.items():
        if ACCOUNTS not in files or not (rename := _verified_rename(iban, accounts, existing)):
            continue
        old, new = rename
        if account.name == new[0]:
            existing = _relabel(existing, old, new[0], choices)
        elif account.name == old[0]:
            files = _relabel(files, new, old[0])
            accounts = lines(files[ACCOUNTS])
    # Every other account takes the export's name. Its history, keys and decisions follow.
    for number in {json.loads(line).get('number') for line in accounts} - FINTS.keys() - {None, ''}:
        if ACCOUNTS in files and (rename := _verified_rename(number, accounts, existing)):
            old, new = rename
            existing = _relabel(existing, old, new[0], choices)
    published = year_lines(existing or files)
    base = year_lines(files)
    previous, incoming, ambiguous, _ = _account_bindings(accounts, existing)
    known = previous.keys() | incoming.keys()
    bindings, renamed = {}, set()
    for iban, account in FINTS.items():
        binding = account.name, iban
        if binding not in known and any(number == iban for _, number in known):
            # A FinTS-only run cannot see MoneyMoney's rename before its next export.
            holders = [key for key in known if key[1] == iban]
            holder = (previous.get(holders[0]) or incoming[holders[0]]) if len(holders) == 1 else None
            if notes is None and (deferred is None or not holder or not json.loads(holder).get('uuid')):
                raise ValueError('Configured FinTS account name does not match the export')
            (deferred if notes is None else notes).append(
                'FinTS skipped: configured account name does not match the export')
            continue
        # An unverified rename with the same UUID stays ambiguous. Keep the published
        # account and leave the import's binding out, never both next to each other.
        if binding in ambiguous and (binding in previous) != (binding in incoming):
            uid = json.loads(previous.get(binding) or incoming[binding]).get('uuid')
            old, new = ([key for key, line in index.items()
                         if uid and key[1] == iban and json.loads(line).get('uuid') == uid]
                        for index in (previous, incoming))
            if len(old) == len(new) == 1 and old[0] != new[0]:
                binding = old[0]
                renamed.add(new[0])
        if (binding not in incoming and not any(number == iban for _, number in renamed)
                and any(number == iban for _, number in incoming)):
            # Do not recreate an old account alongside an unverified replacement.
            if notes is None:
                raise ValueError('Ambiguous FinTS account replacement')
            notes.append('FinTS skipped: ambiguous account replacement, keeping import')
            continue
        bindings[binding] = account
    store = defaultdict(list)
    if bindings:
        try:
            records = json.loads((STORE / 'accounts.json').read_text(encoding='utf-8'))
            if not isinstance(records, list) or not all(
                    isinstance(record, dict) and isinstance(record.get('iban'), (str, type(None)))
                    for record in records):
                raise ValueError('Invalid FinTS account list')
            for record in records:
                store[record.get('iban')].append(record)
        except (OSError, ValueError):
            if notes is None:
                raise
            notes.append('FinTS account list unavailable')
    rows = []
    supplied = defaultdict(list)
    for line in base:
        row = json.loads(line, parse_float=Number)
        binding = row['account'], row.get('account_number')
        if binding in renamed:
            continue
        if binding in bindings:
            supplied[binding].append(row)
        else:
            rows.append(line)
    kept, balances = set(), {}
    evidence = []
    for binding, account in bindings.items():
        _, iban = binding
        try:
            if binding in ambiguous or len(store[iban]) != 1:
                raise ValueError('Missing or ambiguous FinTS account binding')
            source, = store[iban]
            template = incoming.get(binding) or previous.get(binding)
            bic = json.loads(template).get('bank_code') if template else None
            if bic and source.get('bic') and bic != source['bic']:
                raise ValueError('Conflicting FinTS bank code')
            # Validate the balance before accepting any bookings from this window.
            balance = balance_line(iban, account, template, source)
            earlier = []
            source_rows = [dict(row) for row in supplied[binding]]
            rows += history(iban, account, published) + fints_overlay(iban, account, source_rows, earlier)
            balances[binding] = balance
            evidence.extend(earlier)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, ArithmeticError) as error:
            if notes is None:
                raise
            # The path of a FinTS file contains the account number.
            error = error.strerror if isinstance(error, OSError) else error
            if binding in previous:
                notes.append(f'FinTS skipped, keeping published account: {error}')
                balances[binding] = previous[binding]
                rows += [line for line in year_lines(existing)
                         if ((row := json.loads(line))['account'], row.get('account_number')) == binding]
            else:
                notes.append(f'FinTS skipped, keeping import: {error}')
                rows.extend(encode(row) + '\n' for row in supplied[binding])
            kept.add(binding)
    def set_balance(binding, line):
        if binding in incoming:
            accounts[accounts.index(incoming[binding])] = line
        else:
            accounts.append(line)

    # Keep both original identities visible until AIS has resolved its candidates.
    for binding, line in balances.items():
        if binding not in kept:
            set_balance(binding, line)
    # A stale window can still match the old BIC or UUID after the import
    # replaces a configured FinTS account. Never append that account again.
    imported_ibans = {number for _, number in incoming if number in FINTS}
    retired = {key for key in previous.keys() - incoming.keys() if key[1] in imported_ibans}
    # A verified rename is one binding in both indexes by now and never retired. An
    # unverified one keeps its published binding: never retire a configured binding.
    retired -= bindings.keys()
    categories = merge_linked(rows, accounts, existing, choices, excluded=kept | renamed | retired,
                              notes=deferred if notes is None else notes)
    for key in renamed:
        accounts.remove(incoming[key])
    for binding, line in balances.items():
        if binding in kept:
            set_balance(binding, line)
    statement_balances(accounts)
    records = [json.loads(line, parse_float=Number) for line in rows]
    for row in records:
        # Unversioned lists may stem from a merchant-only union. They never
        # supported a decision on their own; drop them on republication.
        row.pop('settlement_references', None)
    if categories:
        transfers = cf._transfers(records, {json.loads(line)['number'] for line in accounts})
        groups = defaultdict(list)
        for row in records:
            if row['booked']:
                continue
            binding = row['account'], row['account_number']
            key = row['booked'], row['booking_date'], Decimal(row['amount']), row['currency']
            groups[binding, key].append(row)
        for key, (category, ids) in categories.items():
            group = groups[key]
            if (len(group) == len(ids) and {r['id'] for r in group} == ids
                    and not any(id(r) in transfers for r in group)):
                for row in group:
                    row.update(category=category, source_conflict=True, enriched_by=['MoneyMoney'])
    last_publication = published if existing else ()
    snapshot = None
    if CONFIG.get('paypal') and Path(CONFIG['paypal']).is_file():
        with os.fdopen(os.open(CONFIG['paypal'], os.O_RDONLY | os.O_NOFOLLOW), encoding='utf-8') as stream:
            snapshot = json.load(stream)
        previous_rows = [json.loads(line, parse_float=Number) for line in last_publication]
        listed = {(account['name'], account['number']): account for account in map(json.loads, accounts)}
        retain_payments(records, previous_rows, snapshot, listed.keys())
        wallets = [key for key, account in listed.items()
                   if account.get('type') == 'PayPal' and 'Gelöscht' not in account['group']]
        if len(wallets) == 1:
            retain_matches(records, previous_rows, snapshot, wallets[0], choices)
    carried = link_decisions(records, last_publication, choices)
    historical_evidence.annotate(records, evidence, booking_links)
    cf.reset(records)
    previous_rows = (json.loads(line, parse_float=Number) for line in last_publication)
    confirmed = {}
    choices, aliases = banking_ledger.settled_choices(records, choices, previous_rows, confirmed=confirmed)
    for row in records:
        row.pop('settled_from', None)
        if confirmed and (prior := confirmed.get(banking_ledger.identity(row))):
            row['settled_from'] = prior
    # MoneyMoney's account line has no previous_names. Keep them from the publication.
    earlier = {(a['name'], a['number']): a for a in map(json.loads, previous.values()) if a.get('previous_names')}
    for i, line in enumerate(accounts):
        account = json.loads(line, parse_float=Number)
        prior = earlier.get((account['name'], account['number']))
        if (prior and 'previous_names' not in account and prior.get('uuid')
                and prior['uuid'] == account.get('uuid')):
            account['previous_names'] = prior['previous_names']
            accounts[i] = encode(account) + '\n'
    metadata = [json.loads(line, parse_float=Number) for line in accounts]
    renamed_accounts = banking_ledger.previous_names(metadata)
    if snapshot:
        banking_ledger.project_paypal(snapshot, metadata, records, choices, aliases=aliases)
        accounts = [encode(a) + '\n' if a.get('type') == 'PayPal' else line
                    for a, line in zip(metadata, accounts)]
    years: dict[str, list[tuple[tuple, str]]] = {}
    for row in records:
        if row.get('previous_keys') or row.get('previous_key'):
            key = banking_ledger.identity(row)
            chain = row.get('previous_keys') or [row['previous_key']]
            predecessors = [k for k in chain if k != key]
            if predecessors:
                row['previous_key'] = predecessors[0]
            else:
                row.pop('previous_key', None)
            if len(predecessors) > 1:
                row['previous_keys'] = predecessors
            else:
                row.pop('previous_keys', None)
        if not row.get('paypal_status'):
            banking_ledger.apply(row, choices, renamed=renamed_accounts)
        if id(row) in carried:
            # A MoneyMoney import adds these to a carried pending row in this order;
            # a FinTS-only refresh reads them back in another. Publish one order.
            for field in ('previous_key', 'previous_keys', 'decision_origin', 'settled_from', 'original_category'):
                if field in row:
                    row[field] = row.pop(field)
    cf.apply(records, metadata, choices)
    for row in records:
        years.setdefault(row['booking_date'][:4], []).append((sort_key(row), encode(row) + '\n'))
    composed = {f'{year}.jsonl': ''.join(line for _, line in sorted(entries)) for year, entries in years.items()}

    composed[ACCOUNTS] = ''.join(accounts)
    return composed


def stage(folder: Path, data: bytes, mode: int, owner: pwd.struct_passwd | None = None) -> str:
    """A complete temporary file. Its owner and mode are set on the descriptor, never through a path
    that the folder's owner could replace."""
    handle, temporary = tempfile.mkstemp(prefix=TEMPORARY, dir=folder)
    try:
        with os.fdopen(handle, 'wb') as file:
            file.write(data)
            file.flush()
            if owner:
                os.fchown(file.fileno(), owner.pw_uid, owner.pw_gid)
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
    except BaseException:
        os.unlink(temporary)
        raise
    return temporary


def write(path: Path, data: bytes, mode: int = 0o644, owner: pwd.struct_passwd | None = None) -> None:
    temporary = stage(path.parent, data, mode, owner)
    try:
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def current() -> dict[str, str]:
    if not TARGET.is_dir():
        return {}
    return {path.name: path.read_text(encoding='utf-8') for path in sorted(TARGET.iterdir())
            if (path.name == ACCOUNTS or YEAR_FILE.fullmatch(path.name)) and path.is_file() and not path.is_symlink()}


def publish_cards(target, accounts):
    """Project company-only cards into an optional standalone viewer feed."""
    destination = getattr(site, 'CARD_EXPORT', None)
    if not destination:
        return
    cards, rows = [], []
    selected = set(CONFIG.get('company_only', []))
    for stored in accounts:
        number = stored['iban']
        if number not in selected or number in FINTS:
            continue
        card = Account(f'{site.CARD_LABEL} · {number[-4:]}', date.min, 'Kreditkarte')
        cards.append(json.loads(balance_line(number, card, None, stored), parse_float=str))
        with (target / f'{number}.jsonl').open(encoding='utf-8') as stream:
            for line in stream:
                rows.append(json.loads(converted(json.loads(line), number, card), parse_float=str))
    if len(cards) != len(selected) or len({a['name'] for a in cards}) != len(cards):
        raise ValueError('Missing or ambiguous card')
    content = json.dumps(dict(accounts=cards, rows=rows)).encode()
    if not destination.exists() or destination.read_bytes() != content:
        write(destination, content, mode=0o640)


def publish_company(ibans: tuple[str, ...], owner: pwd.struct_passwd) -> list[str]:
    """Publish only company bookings and balances. Keep login state and loans private."""
    target = Path(CONFIG['company_export'])
    if target.resolve() != target:
        raise RuntimeError(f'Unexpected symlink in {target}')
    records = json.loads((STORE / 'accounts.json').read_bytes())
    accounts = [record for record in records if record['iban'] in ibans]
    if sorted(record['iban'] for record in accounts) != sorted(ibans):
        raise RuntimeError('Incomplete company account list')
    data = {f'{iban}.jsonl': (STORE / f'{iban}.jsonl').read_bytes() for iban in ibans}
    data['accounts.json'] = (json.dumps(accounts, ensure_ascii=False, indent=2) + '\n').encode()
    target.mkdir(exist_ok=True, mode=0o750)
    os.lchown(target, owner.pw_uid, owner.pw_gid)
    changes = []
    for name, content in data.items():
        path = target / name
        if not path.is_symlink() and path.is_file() and path.read_bytes() == content:
            continue
        write(path, content, mode=0o640, owner=owner)
        changes.append(f'{target.name}/{name}')
    publish_cards(target, accounts)
    return changes


def record_valuations(composed, imported=None):
    """Called under the export lock, including when no viewer is running."""
    import positions
    path = site.VALUATIONS
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise PermissionError('Untrusted valuation file')
            previous = stream.read()
    except FileNotFoundError:
        previous = '{}'
    history = json.loads(previous)

    def accounts(content):
        return (json.loads(line, parse_float=Decimal) for line in lines(content))

    positions.observe(history, accounts(composed[ACCOUNTS]), imported=accounts(imported or ''))
    data = json.dumps(history)
    if previous != data:
        if site.GROUP:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from reconciliation import publish
            publish(path, data.encode())
        else:
            write(path, data.encode(), 0o600)


def install(files: dict[str, str] | None, *, company: tuple[str, ...] = ()) -> str:
    """Compose and write the folder from MoneyMoney's `files`, or from the files it holds when None
    (a new FinTS fetch); returns what changed.

    The lock file is empty unless a run still owes the steps after the replacement: valuations, the
    company export and `after_write`. The next run then repeats them, even without a change."""
    os.umask(0o022)
    changes = []
    account = pwd.getpwnam(CONFIG['owner']) if CONFIG.get('owner') else pwd.getpwuid(os.getuid())
    failure = None

    def attempt(step, *args):
        """One failed step must not keep the others from running."""
        nonlocal failure
        try:
            return step(*args)
        except Exception as error:
            failure = failure or error

    with LOCK.open('a+', encoding='utf-8', errors='replace') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock.seek(0)
        owed = due = lock.read()
        if 'company' in owed and not company:
            company = (*(iban for iban, item in FINTS.items() if item.company), *CONFIG.get('company_only', []))
        existing = current()
        if files is None and (ACCOUNTS not in existing or not year_lines(existing)):
            raise RuntimeError(f'{TARGET} holds no complete export yet; MoneyMoney\'s first export writes it')
        if files is not None and not year_lines(files):
            raise ValueError('The import holds no bookings; publishing it would remove every year file')
        notes: list[str] = []
        composed = (compose(existing, existing, deferred=notes) if files is None
                    else compose(files, existing, notes))
        TARGET.mkdir(parents=True, exist_ok=True, mode=0o750)
        for path in TARGET.glob(TEMPORARY + '*'):
            path.unlink()  # A killed run left it behind. The lock excludes a concurrent one.
        owner = account if os.getuid() != account.pw_uid else None
        staged = []
        try:
            # Finish every file before replacing the first, so that a full disk changes none.
            for name, content in sorted(composed.items()):
                data = content.encode()
                path = TARGET / name
                if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
                    continue
                staged.append((stage(TARGET, data, 0o644, owner), path))
            removed = [path for path in sorted(TARGET.iterdir())
                       if YEAR_FILE.fullmatch(path.name) and path.name not in composed and not path.is_dir()]
            if staged or removed or company:
                # Append, so that an interrupted write keeps what an earlier run owes.
                due += f"{time.time_ns()}{' company' if company else ''}\n"
                lock.write(due[len(owed):])
                lock.flush()
                os.fsync(lock.fileno())
            while staged:
                os.replace(*staged[0])
                changes.append(staged.pop(0)[1].name)
        except BaseException:
            for temporary, _ in staged:
                Path(temporary).unlink(missing_ok=True)
            raise
        for path in removed:
            path.unlink()
            changes.append(f'{path.name} (removed)')
        for path in [TARGET, *(TARGET / name for name in composed)]:
            if os.getuid() != account.pw_uid:
                os.lchown(path, account.pw_uid, account.pw_gid)
        if site.VALUATIONS:
            attempt(record_valuations, composed, files.get(ACCOUNTS) if files is not None else None)
        if company:
            changes.extend(attempt(publish_company, company, account) or ())
    if (changes or owed) and CONFIG.get('after_write'):
        attempt(lambda: subprocess.run(CONFIG['after_write'], check=True))
    if failure:
        raise failure
    if due:
        with LOCK.open('a+', encoding='utf-8', errors='replace') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            lock.seek(0)
            if lock.read() == due:  # Otherwise a later run owes its own steps.
                lock.truncate(0)
    if owed:
        notes.append('repeated the unfinished steps of an earlier run')
    return (f'Export changed: {", ".join(changes) or "nothing"}'
            + ''.join(f'; {note}' for note in notes))
