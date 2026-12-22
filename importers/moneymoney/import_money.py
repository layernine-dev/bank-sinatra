"""Normalize saved MoneyMoney plist exports offline. See IMPORT.md."""
import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import plistlib
import shutil
import sys
import tempfile

ACCOUNTS = 'Konten.jsonl'
# Wire format shared with the publisher.
# Output key and MoneyMoney's key of the texts not every transaction has, in the order they are written.
OPTIONAL = (('counterparty_account', 'accountNumber'), ('counterparty_bank', 'bankCode'),
            ('booking_text', 'bookingText'), ('end_to_end_reference', 'endToEndReference'),
            ('mandate_reference', 'mandateReference'), ('creditor_id', 'creditorId'),
            ('return_reason', 'returnReason'), ('comment', 'comment'))
REQUIRED = {'id', 'accountUuid', 'bookingDate', 'valueDate', 'amount', 'currency', 'booked', 'name', 'purpose', 'category'}
# The category again under other keys, and the user's tick mark, which says nothing about the booking.
SKIPPED = {'categoryId', 'categoryUuid', 'checkmark'}


def typed(entry, key, kind, optional=False):
    value = entry.get(key)
    if value is None and optional:
        return None
    # bool is an int in Python, but a flag is never an id or an indentation.
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise TypeError(f'MoneyMoney field {key} is {type(value).__name__}, expected {kind.__name__}')
    return value


def text(entry, key):
    return typed(entry, key, str, optional=True) or None


def day(entry, key):
    return typed(entry, key, datetime).date().isoformat()


def instant(entry, key):
    """A UTC time; MoneyMoney gives 1970 for an account it never refreshed."""
    value = typed(entry, key, datetime, optional=True)
    return f'{value.isoformat(timespec="seconds")}Z' if value and value.year > 1970 else None


class Number(str):
    """An amount as it is written into the JSON."""


def money(value, key):
    """Cent precision; finer amounts (securities, crypto) keep their digits."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise TypeError(f'MoneyMoney field {key} is {type(value).__name__}, expected a number')
    number = f'{value:.2f}'
    # Drop only the noise of binary arithmetic. One satoshi (1e-8) is an amount.
    if abs(float(number) - value) > max(5e-9, 8 * math.ulp(value)):
        number = repr(float(value))
    return Number('0.00' if number == '-0.00' else number)


def encode(value):
    """JSON in insertion order, with amounts as written by `money`."""
    if isinstance(value, Number):
        return value
    if isinstance(value, dict):
        return '{' + ','.join(f'{json.dumps(key)}:{encode(item)}' for key, item in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ','.join(map(encode, value)) + ']'
    return json.dumps(value, ensure_ascii=False)


def account_lines(accounts):
    """One line per account; MoneyMoney lists each group before its indented members."""
    groups = []
    for account in accounts:
        del groups[typed(account, 'indentation', int):]
        if typed(account, 'group', bool):
            groups.append(typed(account, 'name', str))
            continue
        yield encode({
            'name': typed(account, 'name', str), 'number': text(account, 'accountNumber'),
            'bank_code': text(account, 'bankCode'), 'owner': text(account, 'owner'), 'type': text(account, 'type'),
            'group': list(groups), 'currency': text(account, 'currency'),
            'balances': [{'amount': money(amount, 'balance'), 'currency': currency}
                         for amount, currency in typed(account, 'balance', list)],
            'portfolio': typed(account, 'portfolio', bool),
            'refreshed_at': instant(account, 'refreshTimestamp'), 'uuid': typed(account, 'uuid', str)}) + '\n'


def transaction_rows(transactions, accounts):
    """Sort key and line of every transaction."""
    names = {}
    for account in accounts:
        if account['group']:
            continue
        uuid = account['uuid']
        if not uuid or uuid in names:
            raise ValueError('Missing or duplicate account UUID')
        names[uuid] = (account['name'], text(account, 'accountNumber'))
    if len(set(names.values())) != len(names):
        raise ValueError('Ambiguous account name and number in export')
    for index, entry in enumerate(transactions, 1):
        identifier = typed(entry, 'id', int)
        try:
            uuid = typed(entry, 'accountUuid', str)
            if uuid not in names:
                raise ValueError('Unmatched account UUID')
            account, number = names[uuid]
            category = text(entry, 'category')
            row = {'booking_date': day(entry, 'bookingDate'), 'account': account, 'account_number': number,
                   'id': identifier, 'value_date': day(entry, 'valueDate'),
                   'amount': money(entry.get('amount'), 'amount'), 'currency': typed(entry, 'currency', str),
                   'booked': typed(entry, 'booked', bool), 'name': text(entry, 'name'),
                   'purpose': text(entry, 'purpose'),
                   # MoneyMoney separates the levels with a backslash; names may contain a slash.
                   'category': category.split('\\') if category else [],
                   **{key: value for key, source in OPTIONAL if (value := text(entry, source))}}
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f'MoneyMoney transaction at position {index} cannot be exported: {error!r}') from error
        yield (row['booking_date'], account, number or '', identifier), encode(row) + '\n'


def load(path):
    with path.open('rb') as stream:
        try:
            return plistlib.load(stream)
        # plistlib passes on whatever its XML and date parsers raise.
        except Exception as error:
            raise ValueError(f'{path} is not a valid plist ({type(error).__name__})') from error


def read_records(path, key=None):
    data = load(path)
    if key and isinstance(data, dict):
        data = data.get(key)
    if not isinstance(data, list) or not data or not all(isinstance(item, dict) for item in data):
        raise ValueError(f'Expected a nonempty list of {key or "accounts"}')
    return data


def import_files(accounts_path, transactions_path):
    """Return a complete filename-to-UTF-8-text mapping for the bank writer."""
    accounts = read_records(accounts_path)
    transactions = read_records(transactions_path, 'transactions')
    unknown = {key for row in transactions for key in row} - REQUIRED - SKIPPED - {
        source for _, source in OPTIONAL
    }
    if unknown:
        print(f'Warning: ignored {len(unknown)} unrecognized transaction fields', file=sys.stderr)
    files = {ACCOUNTS: ''.join(account_lines(accounts))}
    rows = sorted(transaction_rows(transactions, accounts))
    repeated = len(rows) - len({key[3] for key, _ in rows})
    if repeated:
        print(f'Warning: {repeated} transactions repeat the id of another one', file=sys.stderr)
    years = {}
    for key, line in rows:
        years.setdefault(key[0][:4], []).append(line)
    files.update({f'{year}.jsonl': ''.join(lines) for year, lines in years.items()})
    return files


def check_reference(extra, accounts):
    """Read categories and holdings the way the viewer will, from their JSON text."""
    from reference import catalog, portfolios
    extra = json.loads(json.dumps(extra, allow_nan=False, default=str), parse_float=str)
    try:
        catalog(extra.get('categories', []))
        # Bank text may hold Unicode line separators, which str.splitlines would split on.
        portfolios(extra.get('portfolio', {}), map(json.loads, accounts.split('\n')[:-1]))
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f'Unsupported category or portfolio export: {error!r}') from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('accounts', type=Path)
    parser.add_argument('transactions', type=Path)
    parser.add_argument('output', type=Path, help='new directory under an existing private parent')
    parser.add_argument('--categories', type=Path)
    parser.add_argument('--portfolio', type=Path)
    args = parser.parse_args()
    try:
        files = import_files(args.accounts, args.transactions)
        # Preserve the original JSONL text before the publisher can change the ledger.
        reference = {'files': files}
        if args.categories:
            reference['categories'] = read_records(args.categories)
        if args.portfolio:
            reference['portfolio'] = load(args.portfolio)
        if len(reference) > 1:
            check_reference({key: value for key, value in reference.items() if key != 'files'}, files[ACCOUNTS])
        if os.path.lexists(args.output):
            raise FileExistsError(f'Choose a new output directory instead of {args.output}')
        # The name appears only once the snapshot is complete.
        staging = Path(tempfile.mkdtemp(prefix=f'.{args.output.name}-', dir=args.output.parent))
        try:
            for name in (*files, 'reference.json'):
                fd = os.open(staging / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
                    if name == 'reference.json':
                        json.dump(reference, stream, ensure_ascii=False, allow_nan=False, default=str)
                    else:
                        stream.write(files[name])
            staging.rename(args.output)
        except BaseException:
            shutil.rmtree(staging)
            raise
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as error:
        parser.error(str(error))
    print(f'Wrote {len(files) + 1} files')


if __name__ == '__main__':
    main()
