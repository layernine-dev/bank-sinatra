"""Read Deutsche Bank's FinTS HKKKU1 credit card window with fints-backup's client."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys

from fints.formals import SegmentHeader
from fints.segments.base import FinTS3Segment

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import fints_backup as core
import provider_settings as site
import bank_transactions as bank
from fints_sync import CARD_NOTICE, offer_saved_method, private_worker, require_batch, restrict_to_reads, wait_for_app, wait_on_schedule


def signed(amount, sign):
    return Decimal(amount.replace(',', '.')) * {'C': 1, 'D': -1}[sign]


def rows(entries, account):
    copies = Counter()
    for entry in entries:
        day = date.fromisoformat(entry[2]).isoformat()
        amount = signed(entry[9], entry[11])
        merchant = entry[21] if len(entry) > 21 else None
        description = ' '.join(filter(None, entry[12:20]))
        key = hashlib.sha256(json.dumps([day, str(amount), entry[10], merchant, description]).encode()).hexdigest()
        copies[key] += 1
        yield dict(booking_date=day, account=account['name'], account_number=account['number'],
                   id=f'miles:{key}:{copies[key]}', value_date=date.fromisoformat(entry[4] or entry[2]).isoformat(),
                   amount=bank.money(amount), currency=entry[10], booked=True,
                   name=merchant or description, purpose=description if merchant else None, category=[])


def check(response):
    for segment in response.find_segments():
        if segment.header.type in ('HIRMG', 'HIRMS'):
            for item in segment.responses:
                if item.code.startswith('9') or item.code == '3040':
                    raise RuntimeError(f'Miles & More response code {item.code}')
    return response


def fetch(client, account, allow_tan, batch):
    def require_owner():
        Path('approval-required').touch(mode=0o600)
        raise RuntimeError(CARD_NOTICE)

    def approve(request):
        if batch:
            return wait_for_app(client, request)
        if not allow_tan:
            if not offer_saved_method(True):
                require_owner()
            return wait_on_schedule(Path('approval-required').absolute(), client, request)
        return core.ask_for_tan(client, request)

    offer_method = allow_tan or batch or offer_saved_method(True)
    if offer_method:
        if allow_tan and not client.get_current_tan_mechanism():
            client.fetch_tan_mechanisms()
            client.set_tan_mechanism(next(k for k, v in client.get_tan_mechanisms().items()
                                          if v.name == 'BestSign-Push'))
        client.selected_tan_medium = json.loads(site.MILES_LOGIN.read_text())['medium']
        client.allowed_security_functions = [client.get_current_tan_mechanism()]
    if not allow_tan:
        restrict_to_reads(client, require_owner, card=True, batch=batch)
    with client:
        if client.init_tan_response:
            approve(client.init_tan_response)
        mask = account['number']
        card, = (s.account_information for s in client.upd.find_segments('HIUPD')
                 if s.account_type == 50 and s.account_information.account_number.startswith(mask[:4])
                 and s.account_information.account_number.endswith(mask[-4:]))
        number, sub = card.account_number, card.subaccount_number
        bank_id = card.bank_identifier
        kti = ['', '', number, sub, bank_id.country_identifier, bank_id.bank_code]
        today = date.today()
        start = today - timedelta(days=89)
        # python-fints implements DKKKU, a different card protocol. Encode HKKKU v1 directly.
        command = FinTS3Segment(header=SegmentHeader('HKKKU', None, 1))
        command._additional_data = [kti, number, sub, start.strftime('%Y%m%d'), today.strftime('%Y%m%d')]
        if offer_method:
            tan = client._get_tan_segment(command, '4')
            response = check(client._standing_dialog.send(command, tan))
            for status in response.responses(tan):
                if status.code in ('0030', '3955'):
                    # send_tan resolves resume_method by name, also after a pending poll.
                    client.card_result = lambda cmd, result: check(result)
                    response = approve(core.NeedTANResponse(command, response.find_segment_first('HITAN'),
                                       'card_result', client.is_challenge_structured(), status.code == '3955'))
                    break
        else:
            response = check(client._standing_dialog.send(command))
        parts = [s._additional_data for s in response.find_segments('HIKKU')]
        if not parts or any(part[:2] != [number, sub] for part in parts):
            raise RuntimeError('Missing or mismatched Miles & More response')
        balance = parts[0][2]
        account['balances'] = [dict(amount=bank.money(signed(balance[1], balance[0])), currency=balance[2])]
        account['refreshed_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        return dict(account=account, transactions=list(rows((e for part in parts for e in part[5:]), account)))


def collect(allow, batch):
    if batch:
        require_batch()
    marker = Path('approval-required')
    if marker.exists() and not (allow or batch):
        raise SystemExit(CARD_NOTICE)
    account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text(encoding='utf-8')))
                if a['name'] == site.MILES)
    client = core.build_client()
    result = fetch(client, account, allow, batch)
    core.write_state(Path('.fints-client-state'), client.deconstruct())
    core.atomic_write(bank.MILES, bank.encode(result).encode(), mode=0o600)
    if allow or batch:
        marker.unlink(missing_ok=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['--tan']:
        collect(True, False)
    elif sys.argv[1:] in ([], ['--owner-started']):
        private_worker(lambda: collect(False, bool(sys.argv[1:])))
    else:
        raise SystemExit('Usage: miles_card.py [--tan | --owner-started]')
