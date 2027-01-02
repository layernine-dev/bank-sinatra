"""Read the outstanding single-transfer inventory independently of statements."""
from datetime import date, datetime, timezone
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
from dotenv import dotenv_values
from fints.client import NeedTANResponse
from fints.exceptions import FinTSClientPINError
from fints.fields import DataElementField, DataElementGroupField
from fints.formals import KTI1
from fints.segments.base import FinTS3Segment

import bank_transactions as bank
import provider_settings as site
from dkb_statements import Mailbox
from fints_backup import read_state
from fints_sync import CREDENTIAL_CODES, private_worker, require_batch, wait_for_app


class HKCSB1(FinTS3Segment):
    account = DataElementGroupField(type=KTI1)
    format = DataElementField(type='an', max_length=256)
    start = DataElementField(type='dat', required=False)
    end = DataElementField(type='dat', required=False)
    limit = DataElementField(type='num', max_length=4, required=False)
    offset = DataElementField(type='an', max_length=35, required=False)


class HICSB1(FinTS3Segment):
    account = DataElementGroupField(type=KTI1)
    format = DataElementField(type='an', max_length=256, required=False)
    xml = DataElementField(type='bin')
    order_id = DataElementField(type='an', max_length=99, required=False)
    deletable = DataElementField(type='jn', required=False)
    changeable = DataElementField(type='jn', required=False)


def transfer(entry, iban):
    if not isinstance(entry, HICSB1) or entry.account.iban not in (None, '', iban):
        raise ValueError('Unexpected order account')
    payment, = ET.fromstring(entry.xml).findall('.//{*}PmtInf')
    if payment.findtext('{*}DbtrAcct/{*}Id/{*}IBAN', iban) != iban:
        raise ValueError('Unexpected debtor')
    execution = payment.find('{*}ReqdExctnDt')
    day = date.fromisoformat(''.join(execution.itertext()).strip())
    tx, = payment.findall('{*}CdtTrfTxInf')
    amount = tx.find('{*}Amt/{*}InstdAmt')
    value = Decimal(amount.text)
    if amount.get('Ccy') != 'EUR' or not value.is_finite() or value <= 0 or value != value.quantize(Decimal('.01')):
        raise ValueError('Unexpected transfer amount')
    return dict(execution_date=day.isoformat(), amount=format(value, '.2f'), currency='EUR',
                recipient=tx.findtext('{*}Cdtr/{*}Nm') or '',
                purpose=' '.join(t.text for t in tx.findall('{*}RmtInf/{*}Ustrd') if t.text))


class Orders(Mailbox):
    def resolve(self, result):
        if isinstance(result, NeedTANResponse):
            # The pause outlives a missed approval. Only a complete read clears it.
            self.pause.touch(mode=0o600)
            result = wait_for_app(self, result, scheduled=not self.owner)
        return result

    def inventory(self, iban):
        self._find_highest_supported_command(HKCSB1)
        formats = self.bpd.find_segment_first('HISPAS').parameter.supported_sepa_formats
        descriptor = next(f for f in reversed(list(formats)) if 'pain.001.' in f)
        orders, seen = [], set()
        offset = None
        while True:
            command = HKCSB1(account=KTI1(iban=iban, bic='BYLADEM1001'), format=descriptor, offset=offset)
            response = self.request(command)
            codes = list(response.responses(command))
            entries = list(response.find_segments('HICSB'))
            if not entries and not any(r.code in ('3010', '0020') for r in codes):
                raise ValueError('Unconfirmed empty order inventory')
            for entry in entries:
                if entry.header.reference != command.header.number:
                    raise ValueError('Unrelated order response')
                orders.append(transfer(entry, iban))
            more = [r for r in codes if r.code == '3040']
            if not more:
                return sorted(orders, key=lambda row: row['execution_date'])
            continuation, = more
            offset = continuation.parameters[0]
            if not offset or offset in seen:
                raise ValueError('Invalid order continuation')
            seen.add(offset)


def collect():
    owner = sys.argv[1:] == ['--owner-started']
    if owner:
        require_batch()
    elif sys.argv[1:] != ['--scheduled'] or not site.SCHEDULED_DKB_ORDERS:
        raise ValueError('Scheduled order reads disabled')
    pause = site.STATE.with_name('dkb-orders-paused')
    folder = site.PRIVATE
    with (folder / '.dkb.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not owner and pause.exists():
            return
        account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text()))
                    if a['name'] == site.DKB_ORDER_ACCOUNT and a['bank_code'] == 'BYLADEM1001'
                    and 'Gelöscht' not in a['group'])
        values = dotenv_values(folder / '.env', interpolate=False)
        client = Orders('12030000', values['DKB_USER'], values['DKB_PASSWORD'], 'https://fints.dkb.de/fints',
                        product_id=values['FINTS_PRODUCT_ID'], from_data=read_state(folder / '.dkb-client-state'))
        client.owner, client.pause = owner, pause
        if client.get_current_tan_mechanism() != '940':
            raise ValueError('Expected saved app method')
        client.allowed_security_functions = ['940']
        client.set_tan_mechanism('940')

        def observe(_, response):
            if response.code in CREDENTIAL_CODES or response.code in ('0030', '3955', '3956', '3957'):
                pause.touch(mode=0o600)

        client.add_response_callback(observe)
        try:
            with client:
                client.resolve(client.init_tan_response)
                orders = client.inventory(account['number'])
        except FinTSClientPINError:
            # A refusal without an approval request is retried at the next slot.
            pause.touch(mode=0o600)
            raise
        snapshot = dict(account_key=bank.banking_ledger.account_key(account),
                        as_of=datetime.now(timezone.utc).isoformat(), orders=orders)
        bank.write(site.DKB_ORDER_FILE, json.dumps(snapshot).encode(), 0o640)
        pause.unlink(missing_ok=True)
        print(f'Scheduled transfers read: {len(orders)}', file=sys.__stderr__)


if __name__ == '__main__':
    os.umask(0o077)
    private_worker(collect)
