"""Sync FinTS transactions and card balances. Approval requires --tan or a confirmed owner batch."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import bank_transactions
import provider_settings as site
from provider_settings import LOGIN, TOOL, MILES_ENABLED, MILES_COMMAND, MILES_LOGIN
# Only accounts without a completed cursor need the initial overlap.
INITIAL_OVERLAP_DAYS = 14
COMPANY_ONLY = tuple(bank_transactions.CONFIG.get('company_only', []))
COMPANY_SHARED = tuple(iban for iban, account in bank_transactions.FINTS.items() if account.company)
TIMEOUT = 15 * 60
OWNER_TIMEOUT = 420
ACCOUNT_PAUSE = bank_transactions.STORE / 'approval-required'
DIALOG_REFUSAL = ACCOUNT_PAUSE.with_name('dialog-refused')
ACCOUNT_NOTICE = 'FinTS account reads paused. Use the owner batch or run fints_sync.py --tan.'
CARD_PAUSE = bank_transactions.MILES.parent / 'approval-required'
CARD_NOTICE = 'Miles reads paused. Use the owner batch or run fints_sync.py --miles --tan.'

# Rejected or locked credentials. Every further attempt can count towards a bank lockout.
CREDENTIAL_CODES = frozenset(('3938', '9330', '9340', '9910', '9930', '9931', '9942'))
APPROVAL_WINDOW = 180
SCHEDULED_READ = 20  # Internal preflight exit status. Only a verified skip returns zero.


DATA_AUTH = 'Automatisch'
DOCUMENT_AUTH = None


def offer_saved_method(card):
    return site.SCHEDULED_CARD_HKTAN if card else site.RECENT_CAMT and site.SCHEDULED_ACCOUNT_HKTAN


def plain_read_blocker(bpd, card):
    """Match python-fints 5.0.1 get_transactions: MT940 first, otherwise CAMT."""
    hipins, = bpd.find_segments('HIPINS', 1)
    bookings = 'HKKAZ' if bpd.find_segment_first('HIKAZS', (5, 6, 7)) else 'HKCAZ'
    required = []
    for command in (('HKIDN', 'HKKKU') if card else ('HKIDN', 'HKSPA', bookings, 'HKSAL')):
        flags = [v.tan_required for v in hipins.parameter.transaction_tans_required if v.transaction == command]
        if command == 'HKIDN' and not flags:
            continue  # Banks commonly omit dialog initialization from HIPINS.
        if len(flags) != 1 or type(flags[0]) is not bool:
            raise RuntimeError('Missing or ambiguous HIPINS policy')
        if flags[0] and not (site.SCHEDULED_CARD_HKTAN if card else command == 'HKCAZ' and site.RECENT_CAMT):
            required.append(command)
    return ', '.join(required) + ' requires HKTAN' if required else None


class EvidenceError(Exception):
    """Only static, non-identifying messages may reach the service journal."""


def evidence(path, label):
    try:
        return path.read_bytes()
    except OSError as error:
        raise EvidenceError(f'{label} unavailable ({type(error).__name__})') from None


def amount(row):
    value = Decimal(str(row['amount']))
    if not value.is_finite() or not row['currency']:
        raise EvidenceError('Invalid balance or booking')
    return value, row['currency']


def sync_evidence(run, records, wanted, allow_receipt):
    if run['mode'] != 'sync' or run['dry_run'] is not False:
        raise EvidenceError('Not a live account sync')
    started = datetime.fromisoformat(run['started_at'])
    finished = datetime.fromisoformat(run['finished_at'])
    if not started <= finished <= datetime.now(timezone.utc):
        raise EvidenceError('Invalid account sync interval')
    if (run['status'] == 'ok' and len(run['accounts']) == len(wanted)
            and sorted(a['account'] for a in run['accounts'] if a['status'] == 'ok') == wanted):
        counts = {a['account']: a['existing_transactions_before'] + a['new_transactions'] for a in run['accounts']}
        return started, finished, counts

    # A rejected dialog has no booking response. Verify the untouched prior
    # windows against the export and use the oldest balance, never the failure time.
    if (run['status'] == 'error' and run.get('error_type') == 'FinTSDialogInitError'
            and run.get('accounts') == [] and run.get('allow_tan') is False):
        stamps = [datetime.fromisoformat(r['balance']['fetched_at']) for r in records]
        if max(stamps) >= started or max(stamps) - min(stamps) > timedelta(seconds=OWNER_TIMEOUT):
            raise EvidenceError('Inconsistent balances after dialog refusal')
        if any(date.fromisoformat(r['synced_through']) != t.astimezone().date()
               for r, t in zip(records, stamps)):
            raise EvidenceError('Booking cursor does not match balance date')
        return min(stamps), max(stamps), None

    # Older timers overwrote last-run.json even when bootstrap stopped before the dialog.
    # Only this exact refusal can fall back to the independent owner worker receipt.
    directory = os.getenv('BANK_REFRESH_DIR')
    if not (allow_receipt and directory and run['status'] == 'error' and run.get('allow_tan') is False
            and run.get('accounts') == [] and run.get('error_type') == 'RuntimeError'
            and run.get('error') == 'Owner start required by bank parameters'):
        raise EvidenceError('Incomplete account sync')
    receipt = json.loads(evidence(Path(directory) / 'status', 'owner refresh receipt'))
    end = datetime.fromisoformat(receipt['accounts_at'])
    if receipt['accounts'] != 'ok' or receipt['active'] is not None or end > started:
        raise EvidenceError('No completed owner read before the policy refusal')
    # Receipt resolution is one second. Never use the refusal or receipt time as data age.
    oldest = min(datetime.fromisoformat(r['balance']['fetched_at']) for r in records)
    earliest = end - timedelta(seconds=OWNER_TIMEOUT)
    first_day, last_day = earliest.astimezone().date(), end.astimezone().date()
    if oldest < earliest or any(not first_day <= date.fromisoformat(r['synced_through']) <= last_day
                                for r in records):
        raise EvidenceError('Account data predates the confirmed read')
    print('accounts: verifying owner receipt after legacy pre-dialog refusal', flush=True)
    return oldest, min(started, end + timedelta(seconds=1)), None


def last_fetch(card, *, allow_receipt=False):
    """Verify the private source and its corresponding publication, never a fallback balance."""
    bank = bank_transactions
    decode = partial(json.loads, parse_float=Decimal)
    exported = bank.current()
    if bank.ACCOUNTS not in exported or not any(bank.YEAR_FILE.fullmatch(k) for k in exported):
        raise EvidenceError('Missing published account list or year files')
    # Use the writer's duplicate and UUID checks on the actual publication.
    _, published, ambiguous, _ = bank._account_bindings(bank.lines(exported[bank.ACCOUNTS]), {})
    if card:
        window = decode(evidence(bank.MILES, 'card window.json'))
        account = window['account']
        if account['name'] != site.MILES or not account['balances'] or not isinstance(window['transactions'], list):
            raise EvidenceError('Incomplete card window')
        key = account['name'], account['number']
        bindings = {key}
    else:
        # A renamed import can retain the previous account. As in install(None),
        # the configured name must match the published name, even after a rename.
        bindings = {(configured.name, iban) for iban, configured in bank.FINTS.items()}
    if not bindings.issubset(published):
        if card:
            raise EvidenceError('Card name and number missing from published export')
        raise EvidenceError('Configured FinTS account name and number must match the published account')
    if bindings & ambiguous:
        raise EvidenceError('Ambiguous direct account in published export')
    # Imports can enrich or replace a row. Check booked multiplicity using the writer's groups.
    booked = Counter()
    for row in map(decode, bank.year_lines(exported)):
        if 'account' not in row:
            raise EvidenceError('Missing account name in published bookings')
        binding = row['account'], row.get('account_number')
        if binding in bindings and row['booked'] is True:
            booked[binding, row['booking_date'], amount(row)] += 1

    def check_export(binding, stamp, balance, source):
        match = decode(published[binding])
        bic = match.get('bank_code')
        if card:
            if bic != source.get('bank_code') or (match.get('uuid') or None) != (source.get('uuid') or None):
                raise EvidenceError('Card identity mismatch')
        elif bic and source.get('bic') and bic != source['bic']:
            raise EvidenceError('Account bank code mismatch')
        direct = match.get('direct') or {}
        if not match['balances']:
            raise EvidenceError('Missing published balance')
        actual = amount(match['balances'][0])
        at = stamp.replace(microsecond=0)
        if direct.get('method') != 'FinTS' or datetime.fromisoformat(direct['at']) != at:
            raise EvidenceError('Direct export mismatch')
        # A newer imported balance can coexist with the direct source timestamp.
        refreshed = datetime.fromisoformat(match['refreshed_at'])
        if not at <= refreshed <= datetime.now(timezone.utc) or (refreshed <= stamp and actual != balance):
            raise EvidenceError('Published balance or currency mismatch')

    if card:
        for row in window['transactions']:
            if (not row['id'] or (row.get('account'), row.get('account_number')) != key
                    or row['booked'] is not True):
                raise EvidenceError('Invalid card booking')
            booked[key, row['booking_date'], amount(row)] -= 1
        if -booked:
            raise EvidenceError('Card bookings missing from published year files')
        stamp = datetime.fromisoformat(account['refreshed_at'])
        # A legacy failure can leave an older card window intact without a read-incomplete flag.
        if allow_receipt and (directory := os.getenv('BANK_REFRESH_DIR')):
            path = Path(directory) / 'status'
            if path.exists():
                receipt = decode(evidence(path, 'owner refresh receipt'))
                if receipt['miles'] in ('failed', 'running'):
                    when = receipt['miles_at'] if receipt['miles'] == 'failed' else receipt['updated']
                    if datetime.fromisoformat(when) >= stamp:
                        raise EvidenceError('No verified card read after unsuccessful owner attempt')
        check_export(key, stamp, amount(account['balances'][0]), account)
        return stamp

    run = json.loads(evidence(bank.STORE / 'last-run.json', 'last-run.json'))
    wanted = sorted((*bank.FINTS, *COMPANY_ONLY))
    records = decode(evidence(bank.STORE / 'accounts.json', 'accounts.json'))
    if sorted(r['iban'] for r in records) != wanted:
        raise EvidenceError('Incomplete account metadata')
    started, finished, counts = sync_evidence(run, records, wanted, allow_receipt)
    company = COMPANY_SHARED + COMPANY_ONLY
    if company:
        target = Path(bank.CONFIG['company_export'])
        export = decode(evidence(target / 'accounts.json', 'company accounts.json'))
        if export != [r for r in records if r['iban'] in company]:
            raise EvidenceError('Company export mismatch')
    for record in records:
        iban = record['iban']
        configured = bank.FINTS.get(iban)
        key = (configured.name, iban) if configured else None
        balance = amount(record['balance'])
        stamp = datetime.fromisoformat(record['balance']['fetched_at'])
        if not started <= stamp <= finished:
            raise EvidenceError('Balance outside successful sync')
        path = bank.STORE / f'{iban}.jsonl'
        data = evidence(path, 'account bookings')
        rows = data.splitlines()
        if counts is None:
            # fints-backup atomically writes even empty booking files before fetching the balance.
            written = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if not finished - timedelta(seconds=OWNER_TIMEOUT + 1) <= written <= stamp:
                raise EvidenceError('Booking file outside confirmed read')
        elif len(rows) != counts[iban]:
            raise EvidenceError('Account booking count differs from last sync')
        for row in map(decode, rows):
            day = bank.booking_day(row)
            value = Decimal(str(row['amount']))
            if not row['id'] or not value.is_finite():
                raise EvidenceError('Invalid account booking')
            if configured and day >= configured.since.isoformat():
                booked[key, day, (value, row['raw'].get('currency') or 'EUR')] -= 1
        if iban in company and data != evidence(target / f'{iban}.jsonl', 'published company bookings'):
            raise EvidenceError('Company bookings mismatch')
        if configured:
            check_export(key, stamp, balance, record)
    if -booked:
        raise EvidenceError('Account bookings missing from published year files')
    return started


def inspect_state(card, *, scheduled=False):
    """Offline preflight in the FinTS interpreter. No login, client, transport or writer."""
    from fints.client import DATA_BLOB_MAGIC, SYSTEM_ID_UNASSIGNED, DescriptionRequired, SegmentSequence
    from fints.utils import decompress_datablob

    label, marker = ('miles', CARD_PAUSE) if card else ('accounts', ACCOUNT_PAUSE)
    reason = 'missing or invalid saved FinTS state or bank parameters'
    try:
        _, state = decompress_datablob(DATA_BLOB_MAGIC, marker.with_name('.fints-client-state').read_bytes())
        with open(os.devnull, 'w') as sink, redirect_stderr(sink):
            bpd = SegmentSequence(state['bpd_bin'])
        blocker = plain_read_blocker(bpd, card)
        method = state.get('selected_security_function')
        if method in (None, '', '999') or state.get('system_id') in (None, '', SYSTEM_ID_UNASSIGNED):
            raise ValueError('Incomplete login state')
        if blocker or offer_saved_method(card):
            reason = 'missing or ambiguous saved approval method in HITANS v7'
            selected, = (p for segment in bpd.find_segments('HITANS', 7)
                         for p in segment.parameter.twostep_parameters if p.security_function == method)
            if selected.zka_id != 'Decoupled' or not selected.automated_polling_allowed:
                raise EvidenceError('Saved approval method unavailable for confirmed reads')
            # The card worker takes its medium from the private login file, never opened here.
            if (not card and (selected.supported_media_number or 0) > 1
                    and selected.description_required == DescriptionRequired.MUST
                    and not state.get('selected_tan_medium')):
                raise EvidenceError('Missing saved approval medium')
        policy = blocker or ('saved HKTAN, wait for a requested approval' if offer_saved_method(card)
                             else 'plain read candidate')
        print(f"{label}: paused={marker.exists()} policy={policy}", flush=True)
        hours = site.CARD_HOURS if card else site.ACCOUNT_HOURS
        from bank_planning import read_slots
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(site.SCHEDULE_ZONE))
        incomplete = (marker.with_name('read-incomplete').exists()
                      and not marker.with_name('dialog-refused').exists())
        if 'slots' in site.HOURS:
            # A delayed lock acquisition must never turn a retry into a full run.
            elapsed = [(now.hour - h) * 60 + now.minute - m for h, m in read_slots('fints', hours)]
            if os.getenv('BANK_RETRY_INCOMPLETE') == '1':
                due = incomplete and any(60 <= minutes < 180 for minutes in elapsed)
            else:
                due = any(0 <= minutes < 90 for minutes in elapsed)
        else:
            due = now.hour in hours or (incomplete and (now.hour - 1) % 24 in hours)
        if scheduled and not marker.exists() and not blocker and due:
            return SCHEDULED_READ
        else:
            reason = 'missing, unreadable or empty login file'
            if any(not p.is_file() or not p.stat().st_size or not os.access(p, os.R_OK)
                   for p in ([LOGIN, MILES_LOGIN] if card else [LOGIN])):
                raise ValueError('Login file unavailable')
            reason = ('missing or invalid card window or direct export' if card else
                      'missing or failed last-run.json, account data or matching export')
            stamp = last_fetch(card, allow_receipt=bool(blocker))
            age = datetime.now(timezone.utc) - stamp
            limit = timedelta(hours=(site.CARD_MAX_HOURS if card else site.ACCOUNT_MAX_HOURS) + site.READ_GRACE_HOURS)
            detail = (f'last verified read={stamp.isoformat()} age={age.total_seconds()/3600:.2f}h '
                      f'limit={limit.total_seconds()/3600:g}h')
            if timedelta() <= age <= limit:
                action = 'skipped without bank contact' if scheduled else 'offline inspection'
                print(f'{label}: {action}, {detail}', flush=True)
                return 0
            reason = (f'stale data, {detail}. Start FinTS in Bank Sinatra with owner confirmation'
                      if age > limit else f'future timestamp, {detail}')
    except EvidenceError as error:
        reason = str(error)
    except Exception as error:
        reason += f' ({type(error).__name__})'
    hint = ' Inspect offline with --status before retrying.' if scheduled else ''
    print(f'{label}: {reason}.{hint}', file=sys.stderr)
    return 1


def deferred(card):
    """Whether a failed read can wait for the next slot. Report it once the published data is too old."""
    bank = bank_transactions
    names = {site.MILES} if card else {account.name for account in bank.FINTS.values()}
    limit = timedelta(hours=(site.CARD_MAX_HOURS if card else site.ACCOUNT_MAX_HOURS) + site.READ_GRACE_HOURS)
    try:
        if not (CARD_PAUSE if card else ACCOUNT_PAUSE).with_name('read-incomplete').exists():
            return False
        stamps = [datetime.fromisoformat(account['direct']['at'])
                  for account in map(json.loads, bank.lines(bank.current()[bank.ACCOUNTS]))
                  if account['name'] in names and (account.get('direct') or {}).get('method') == 'FinTS']
        return len(stamps) == len(names) and timedelta() <= datetime.now(timezone.utc) - min(stamps) <= limit
    except (OSError, KeyError, ValueError):
        return False


def preflight(card, *, scheduled):
    flag = '--preflight' if scheduled else '--inspect-state'
    return subprocess.run([site.FINTS_PYTHON or sys.executable, '-IB', str(Path(__file__).absolute()),
                           flag, 'miles' if card else 'accounts'], timeout=60).returncode


def require_batch():
    if os.environ.get('BANK_OWNER_STARTED') != '1':
        raise SystemExit('FinTS batch requires a fresh owner request')


def document_pause(reader):
    """Return the pause marker of an opted-in scheduled document read. Anything else needs the owner batch."""
    if sys.argv[1:] == ['--scheduled'] and reader in site.SCHEDULED_DOCUMENTS:
        return site.documents_pause(reader)
    if sys.argv[1:]:
        raise SystemExit(f'{reader} documents are not scheduled')
    require_batch()
    return None


@contextmanager
def pause_rejected_login(pause):
    """Never repeat a rejected login unattended. python-fints hides its codes from callbacks during initialization."""
    from fints.exceptions import FinTSClientPINError, FinTSClientTemporaryAuthError

    try:
        yield
    except (FinTSClientPINError, FinTSClientTemporaryAuthError):
        if pause:
            pause.touch(mode=0o600)
        raise


def wait_for_app(client, response, allow_tan=True, *, scheduled=False):
    """Poll only a requested decoupled approval. Never print the challenge.

    A scheduled caller needs the owner's private opt-in and must pause before it waits.
    """
    from fints.camt_parser import camt053_to_dict
    from fints.models import Transaction
    import fints_backup as core

    if not scheduled:
        require_batch()
    method = client.get_tan_mechanisms()[client.get_current_tan_mechanism()]
    if not allow_tan or not response.decoupled or not method.automated_polling_allowed:
        raise RuntimeError('Manual approval required')
    site.batch_step('approval')
    interval = method.wait_before_next_poll or 5
    polls = method.decoupled_max_poll_number
    if polls == 0:  # The bank sets no limit.
        polls = max(1, APPROVAL_WINDOW // interval)
    time.sleep(method.wait_before_first_poll or 5)
    for attempt in range(polls or 1):
        if attempt:
            time.sleep(interval)
        result = client.send_tan(response, '')
        if not isinstance(result, core.NeedTANResponse):
            site.batch_step('transactions')
            # Resuming HKCAZ bypasses get_transactions' booked-only conversion.
            # fints-backup would flatten both the booked and pending XML lists
            # and silently drop XML without a leading declaration.
            if response.command_seg is not None and response.command_seg.header.type == 'HKCAZ':
                booked, _pending = result
                return [Transaction(row) for stream in booked if stream for row in camt053_to_dict(stream)]
            return result
        if not result.decoupled or result.tan_request.task_reference != response.tan_request.task_reference:
            raise RuntimeError('Unexpected approval continuation')
        response = result
    raise TimeoutError('App approval still pending')


def wait_on_schedule(marker, client, response, allow_tan=True):
    """Wait for a scheduled approval. The reader stays paused if the owner misses it."""
    marker.touch(mode=0o600)
    result = wait_for_app(client, response, allow_tan, scheduled=True)
    marker.unlink(missing_ok=True)
    return result


def restrict_to_reads(client, approval_required, *, card=False, batch=False):
    """Guard the transport before python-fints can open even its first dialog."""
    from fints.client import SYSTEM_ID_UNASSIGNED

    selected = client.get_current_tan_mechanism()
    if selected in (None, '', '999') or client.system_id in (None, '', SYSTEM_ID_UNASSIGNED):
        approval_required()
    if batch:
        require_batch()
    else:
        blocker = plain_read_blocker(client.bpd, card)
        if blocker:
            print(f'Unattended FinTS read unavailable: {blocker}. Use the owner batch.', file=sys.__stderr__)
            raise RuntimeError('Owner start required by bank parameters')
    offer_method = batch or offer_saved_method(card)
    if offer_method:
        # deconstruct() saves the selection but omits allowed_security_functions.
        # Restore just that method, never discover or switch methods here.
        client.allowed_security_functions = [selected]
        method = client.get_tan_mechanisms().get(selected)
        if (not method or method.VERSION != 7 or method.zka_id != 'Decoupled'
                or not method.automated_polling_allowed
                or (client.is_tan_media_required() and not client.selected_tan_medium)):
            approval_required()
    else:
        client.allowed_security_functions = []
        if not card and site.RECENT_CAMT:
            # Request only a recent CAMT window without offering a TAN process.
            needs_tan = client._need_twostep_tan_for_segment
            client._need_twostep_tan_for_segment = lambda seg: (
                seg.header.type != 'HKCAZ' and needs_tan(seg))
    send = client.connection.send
    reads = {'HKKKU'} if card else {'HKSPA', 'HKKAZ', 'HKCAZ', 'HKSAL'}
    envelope = {'HNHBK', 'HNVSK', 'HNVSD', 'HNSHK', 'HNSHA', 'HNHBS'}

    stop_codes = ('9075', '3957') if offer_method else ('9075', '0030', '3955', '3956', '3957')

    def read_only(message):
        # An app challenge is polled with process S. A typed TAN is never sent here.
        if any(s.user_defined_signature.tan for s in message.find_segments('HNSHA')):
            approval_required()
        segments = [s for s in message.find_segments() if s.header.type not in envelope]
        commands = [s.header.type for s in segments]
        if client.get_current_tan_mechanism() != selected:
            approval_required()
        if offer_method and commands and commands[-1] == 'HKTAN':
            tan = segments[-1]
            if tan.header.version != 7:
                approval_required()
            if tan.tan_process == '4':
                commands.pop()
                if not commands or tan.segment_type != commands[0] or commands[0] not in reads | {'HKIDN'}:
                    approval_required()
            elif tan.tan_process != 'S' or commands != ['HKTAN'] or not tan.task_reference:
                approval_required()
        if not (commands in (['HKIDN', 'HKVVB'], ['HKEND']) or (offer_method and commands == ['HKTAN'])
                or (len(commands) == 1 and commands[0] in reads)):
            approval_required()
        if not batch and commands[0] in reads and plain_read_blocker(client.bpd, card):
            approval_required()
        if not batch and commands == ['HKCAZ']:
            start = segments[0].date_start
            if not start or not 0 <= (date.today() - start).days <= 89:
                approval_required()
        response = send(message)
        codes = {item.code for segment in response.find_segments(('HIRMG', 'HIRMS')) for item in segment.responses}
        if offer_method and commands[0] in reads | {'HKIDN'}:
            if codes & {'0030', '3955'}:
                print(f'FinTS {commands[0]}: approval requested', file=sys.__stderr__)
            elif '3076' in codes:
                print(f'FinTS {commands[0]}: approval waived', file=sys.__stderr__)
        # Retry an isolated initialization refusal only at scheduled slots.
        if (not batch and not card and commands == ['HKIDN', 'HKVVB']
                and '9075' in codes and not codes.intersection({'0030', '3955', '3956', '3957'})
                and all(c in ('9075', '9800') for c in codes if c.startswith('9'))):
            try:
                DIALOG_REFUSAL.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass  # Keep the first rejection time across retries.
            if time.time() - DIALOG_REFUSAL.stat().st_mtime < site.READ_GRACE_HOURS * 3600:
                print('FinTS initialization refused (9075), retry at next scheduled slot', file=sys.__stderr__)
                raise RuntimeError('Dialog initialization refused')
        if refused := sorted(codes & CREDENTIAL_CODES):
            print(f'FinTS login refused ({", ".join(refused)}). Check the saved login before the next owner start.',
                  file=sys.__stderr__)
            approval_required()
        # A general 9xxx failure can precede the specific SCA response.
        for code in stop_codes:
            if code in codes:
                print(f'FinTS read stopped on response code {code}', file=sys.__stderr__)
                approval_required()
        if failures := sorted(code for code in codes if code.startswith('9')):
            known = ', '.join(code for code in failures if len(code) == 4 and code.isdecimal())
            print(f'FinTS read failed on response code {known or "unknown"}', file=sys.__stderr__)
            raise RuntimeError('Bank declined FinTS read')
        return response

    client.connection.send = read_only


def read_accounts(batch):
    # Dedicated fints-backup process. --no-tan alone declines only after sending.
    if not batch and ACCOUNT_PAUSE.exists():
        raise SystemExit(ACCOUNT_NOTICE)
    import fints_backup as core

    def require_owner():
        ACCOUNT_PAUSE.touch(mode=0o600)
        raise RuntimeError(ACCOUNT_NOTICE)

    def bootstrap(client):
        restrict_to_reads(client, require_owner, batch=batch)

    core.bootstrap_client = bootstrap
    waits = batch or offer_saved_method(False)
    if waits:
        core.ask_for_tan = wait_for_app if batch else partial(wait_on_schedule, ACCOUNT_PAUSE)
    core.sync('sync', allow_tan=waits)


def private_worker(operation):
    # fints-backup prints account identifiers and python-fints logs bank text.
    with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            operation()
        except (Exception, SystemExit) as error:
            print(f'FinTS reader stopped ({type(error).__name__})', file=sys.__stderr__)
            raise SystemExit(1) from None


def login() -> dict[str, str]:
    values = {}
    for line in LOGIN.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            key, _, value = line.partition('=')
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in '"\'':
                value = value[1:-1]
            values[key.strip()] = value
    return values


def miles(tan: bool, batch: bool) -> None:
    store = bank_transactions.MILES.parent
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (tan or batch) and CARD_PAUSE.exists():
        raise RuntimeError(CARD_NOTICE)
    credentials = json.loads(MILES_LOGIN.read_text())
    environment = {
        'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8',
        'FINTS_BLZ': '50070439', 'FINTS_SERVER': 'https://fints.miles-and-more-kreditkarte.com/',
        'FINTS_USER_ID': credentials['FINTS_USER_ID'], 'FINTS_PIN': credentials['FINTS_PIN'],
        'FINTS_PRODUCT_ID': login()['FINTS_PRODUCT_ID'],
    }
    for key in ('BANK_LIB', 'BANK_WRITER_CONFIG', 'BANK_BATCH_SLOT'):
        if key in os.environ:
            environment[key] = os.environ[key]
    command = MILES_COMMAND
    if '--tan' in command or '--owner-started' in command:
        raise ValueError('MILES_COMMAND must not include approval flags')
    if batch:
        environment['BANK_OWNER_STARTED'] = '1'
        command = command + ['--owner-started']
    subprocess.run(command + (['--tan'] if tan else []), cwd=store, env=environment,
                   check=True, timeout=240, stdin=None if tan else subprocess.DEVNULL)


def accounts(tan: bool, batch: bool) -> None:
    store = bank_transactions.STORE
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (tan or batch) and ACCOUNT_PAUSE.exists():
        raise RuntimeError(ACCOUNT_NOTICE)
    first = min(account.since for account in bank_transactions.FINTS.values())
    environment = {
        'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8',
        **login(),
        'FINTS_ACCOUNTS': ','.join((*bank_transactions.FINTS, *COMPANY_ONLY)), 'FINTS_BALANCES': 'true',
        'FINTS_BACKUP_DIR': str(store), 'FINTS_STATE_FILE': str(store / '.fints-client-state'),
        # The store starts two weeks before the first account's switch, so the switch day is covered.
        'FINTS_INITIAL_START_DATE': (first - timedelta(days=INITIAL_OVERLAP_DAYS)).isoformat(),
        'FINTS_SYNC_FROM_LAST_FETCH': 'true',
        # FinTS accepts calendar dates. Include the cursor day for later same-day bookings.
        'FINTS_SYNC_LOOKBACK_DAYS': '0',
    }
    if tan:
        command = ([TOOL] if TOOL else [site.FINTS_PYTHON or sys.executable, '-IB',
                                       str(Path(__file__).absolute().with_name('fints_backup.py'))])
        command.append('sync')
    else:
        environment['BANK_LIB'] = os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent))
        for key in ('BANK_WRITER_CONFIG', 'BANK_BATCH_SLOT'):
            if key in os.environ:
                environment[key] = os.environ[key]
        command = [site.FINTS_PYTHON or sys.executable, '-I',
                   str(Path(__file__).absolute()), '--read-accounts']
        if batch:
            environment['BANK_OWNER_STARTED'] = '1'
            command.append('--owner-started')
    subprocess.run(command, env=environment, cwd=store, check=True, timeout=OWNER_TIMEOUT if batch else TIMEOUT,
                   stdin=None if tan else subprocess.DEVNULL)
    if tan or batch:
        ACCOUNT_PAUSE.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--status', action='store_true', help='check policy, pauses and published freshness offline')
    mode.add_argument('--owner-started', action='store_true', help='run one confirmed batch reader')
    mode.add_argument('--tan', action='store_true',
                      help='allow requesting and completing approval in the selected bank app')
    parser.add_argument('--miles', action='store_true', help='only fetch Miles & More')
    args = parser.parse_args()
    os.umask(0o077)
    if args.owner_started:
        require_batch()
    completed = []
    failed = False
    if args.miles:
        jobs = [miles]
    elif args.tan or args.owner_started:
        jobs = [accounts]
    else:
        jobs = [accounts] if bank_transactions.FINTS else []
        if MILES_ENABLED:
            jobs.append(miles)
        if not jobs:
            parser.error('No enabled FinTS source')
    company = ()
    for job in jobs:
        try:
            card = job is miles
            if not (args.owner_started or args.tan):
                result = preflight(card, scheduled=not args.status)
                if args.status or result != SCHEDULED_READ:
                    if result and not args.status and deferred(card):
                        print(f'{job.__name__}: earlier read incomplete, published data still current', flush=True)
                    else:
                        failed |= result != 0
                    continue
            # Remains until this attempt's publication is verified. Only a pause stops scheduled reads.
            pending = (CARD_PAUSE if card else ACCOUNT_PAUSE).with_name('read-incomplete')
            pending.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            pending.touch(mode=0o600)
            started = datetime.now(timezone.utc)
            job(args.tan, args.owner_started)
            completed.append((job, pending, started))
            if job is accounts:
                company = COMPANY_SHARED + COMPANY_ONLY
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            reason = str(error) if str(error) in (CARD_NOTICE, ACCOUNT_NOTICE) else type(error).__name__
            if not (args.tan or args.owner_started) and deferred(card):
                print(f'{job.__name__}: read deferred ({reason}), published data still current', flush=True)
                continue
            failed = True
            print(f'{job.__name__}: {reason}', file=sys.stderr)
    if completed:
        try:
            bank_transactions.install(None, company=company)
        except Exception as error:
            print(f'FinTS export failed ({type(error).__name__})', file=sys.stderr)
            return 1
        for job, pending, started in completed:
            try:
                stamp = last_fetch(job is miles)
                # The card reader records whole seconds.
                earliest = started.replace(microsecond=0) if job is miles else started
                if not earliest <= stamp <= datetime.now(timezone.utc):
                    raise EvidenceError('No fresh publication for this attempt')
                if job is accounts:
                    DIALOG_REFUSAL.unlink(missing_ok=True)
                pending.unlink()
                print(f'{job.__name__}: FinTS export verified', flush=True)
            except Exception as error:
                failed = True
                reason = str(error) if isinstance(error, EvidenceError) else type(error).__name__
                print(f'{job.__name__}: export verification or completion failed ({reason})', file=sys.stderr)
    return int(failed)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] in ('--inspect-state', '--preflight') and sys.argv[2] in ('accounts', 'miles'):
        raise SystemExit(inspect_state(sys.argv[2] == 'miles', scheduled=sys.argv[1] == '--preflight'))
    elif sys.argv[1:] in (['--read-accounts'], ['--read-accounts', '--owner-started']):
        private_worker(lambda: read_accounts('--owner-started' in sys.argv))
    else:
        raise SystemExit(main())
