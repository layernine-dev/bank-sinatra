"""DKB PDF mailbox for the owner batch or, with SCHEDULED_DOCUMENTS, for missing statements on schedule."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from dotenv import dotenv_values
from fints.client import FinTS3PinTanClient, NeedTANResponse
from fints.fields import DataElementField, DataElementGroupField
from fints.formals import KTI1, ReportPeriod2
from fints.segments.base import FinTS3Segment

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
from fints_backup import atomic_write, read_state
from fints_sync import document_pause, pause_rejected_login, private_worker, wait_for_app
import provider_settings as site


class HKEKP2(FinTS3Segment):
    account = DataElementGroupField(type=KTI1)
    number = DataElementField(type='num', max_length=5, required=False)
    year = DataElementField(type='num', max_length=4, required=False)
    limit = DataElementField(type='num', max_length=4, required=False)
    offset = DataElementField(type='an', max_length=35, required=False)


class HIEKP2(FinTS3Segment):
    pdf = DataElementField(type='bin')
    period = DataElementGroupField(type=ReportPeriod2)
    created = DataElementField(type='dat', required=False)
    year = DataElementField(type='num', max_length=4, required=False)
    number = DataElementField(type='num', max_length=5, required=False)
    iban = DataElementField(type='an', max_length=34, required=False)
    bic = DataElementField(type='an', max_length=11, required=False)
    name = DataElementField(type='an', max_length=35, required=False)
    name2 = DataElementField(type='an', max_length=35, required=False)
    name3 = DataElementField(type='an', max_length=35, required=False)
    filename = DataElementField(type='an', max_length=256, required=False)
    receipt = DataElementField(type='bin', required=False)


class HKQTG1(FinTS3Segment):
    receipt = DataElementField(type='bin')


class Mailbox(FinTS3PinTanClient):
    pause = None  # Marker of a scheduled read

    def resolve(self, result):
        if isinstance(result, NeedTANResponse):
            if self.pause:
                # Set before the wait, so that a missed approval is never requested again unattended.
                self.pause.touch(mode=0o600)
            result = wait_for_app(self, result, scheduled=bool(self.pause))
        site.batch_step('documents')
        return result

    def request(self, segment):
        with self._get_dialog() as dialog:
            return self.resolve(self._send_with_possible_retry(dialog, segment, self.checked))

    def checked(self, command, response):
        # Also called by send_tan when a decoupled request resumes.
        for segment in response.find_segments():
            if segment.header.type in ('HIRMG', 'HIRMS'):
                for item in segment.responses:
                    if item.code.startswith('9') or item.code in ('0030', '3955', '3956'):
                        raise RuntimeError('Unsuccessful mailbox response')
        return response

    def newest(self, account):
        self._find_highest_supported_command(HKEKP2)
        entries, seen = [], set()
        offset = None
        while True:
            command = HKEKP2(account=KTI1(iban=account.iban, bic=account.bic or 'BYLADEM1001'), offset=offset)
            response = self.request(command)
            for entry in response.find_segments('HIEKP'):
                if entry.header.reference != command.header.number:
                    raise ValueError('Unrelated statement response')
                if not isinstance(entry, HIEKP2) or (entry.iban and entry.iban != account.iban):
                    raise ValueError('Unexpected statement response')
                entries.append(entry)
            more = [r for r in response.responses(command) if r.code == '3040']
            if not more:
                break
            continuation, = more
            offset = continuation.parameters[0]
            if not offset or offset in seen:
                raise ValueError('Invalid statement continuation')
            seen.add(offset)
        return max(entries, key=lambda e: (e.year or 0, e.number or 0, e.period.end_date or e.created),
                   default=None)

    def acknowledge(self, receipt):
        command = HKQTG1(receipt=receipt)
        response = self.request(command)
        if not any(r.code in ('0010', '0020') for r in response.responses(command)):
            raise RuntimeError('No positive statement receipt')


def durable(path, data):
    atomic_write(path, data, mode=0o600)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ledger(path):
    records = json.loads(path.read_bytes()) if path.exists() else {}
    for record in records.values():
        if (type(record['receiptConfirmed']) is not bool or not re.fullmatch('[a-f0-9]{64}', record['sha256'])
                or Path(record['filename']).name != record['filename']):
            raise ValueError('Invalid DKB receipt record')
    return records


def store(client, folder, records, iban, entry):
    date = entry.period.end_date or entry.created
    if not date:
        raise ValueError('Missing statement date')
    original = entry.filename or f'Kontoauszug_{entry.number or 0}_{entry.year or 0}.pdf'
    key = (f'{iban}:{entry.year}:{entry.number}' if entry.year and entry.number
           else f'{iban}:{date}:{original}')
    name = re.split(r'[/\\\\]', original)[-1].lstrip('.').strip()
    if not name or not name.isprintable():
        raise ValueError('Invalid statement name')
    if not name.lower().endswith('.pdf'):
        name += '.pdf'
    target = folder / f'{date} DKB {name}'
    pdf = entry.pdf
    if not pdf.startswith(b'%PDF-'):
        pdf = base64.b64decode(b''.join(pdf.split()), validate=True)
    if not pdf.startswith(b'%PDF-') or b'%%EOF' not in pdf[-1024:]:
        raise ValueError('Incomplete statement PDF')
    digest = hashlib.sha256(pdf).hexdigest()
    prior = records.get(key)
    if prior and prior['sha256'] != digest:
        raise ValueError('Statement identity conflict')
    if target.is_symlink() or (target.exists() and target.read_bytes() != pdf):
        raise ValueError('Statement file conflict')
    # Batch delivery consumes *.pdf even when another step fails. Keep the
    # document outside that glob until the bank has confirmed the receipt.
    pending = folder / '.dkb-pending'
    durable(pending, pdf)
    if pending.read_bytes() != pdf:
        raise OSError('Statement readback failed')
    if not (prior and prior['receiptConfirmed']):
        record = records[key] = dict(filename=target.name, sha256=digest, receiptConfirmed=False)
        path = folder / '.dkb-kontoauszug.json'
        durable(path, json.dumps(records).encode())
        if entry.receipt:
            # Preserve the old ledger schema. Never repeat an uncertain send.
            client._find_highest_supported_command(HKQTG1)
            durable(folder / '.dkb-sending', key.encode())
            client.acknowledge(entry.receipt)
        record['receiptConfirmed'] = True
        durable(path, json.dumps(records).encode())
    durable(target, pdf)
    (folder / '.dkb-sending').unlink(missing_ok=True)
    pending.unlink()


def recover(folder, records):
    marker = folder / '.dkb-sending'
    if not marker.exists():
        return
    record = records[marker.read_text()]
    if not record['receiptConfirmed']:
        raise RuntimeError('Unresolved statement receipt')
    pending = folder / '.dkb-pending'
    target = folder / record['filename']
    data = (pending if pending.exists() else target).read_bytes()
    if hashlib.sha256(data).hexdigest() != record['sha256']:
        raise ValueError('Pending statement checksum mismatch')
    if target.is_symlink() or (target.exists() and target.read_bytes() != data):
        raise ValueError('Pending statement conflict')
    durable(target, data)
    marker.unlink()
    pending.unlink(missing_ok=True)
    return True


def collect():
    pause = document_pause('DKB')
    folder = Path(os.environ['DEST_FOLDER']).resolve(strict=True)
    if folder != Path.cwd() or os.environ.get('DEST_YEAR') != 'false':
        raise ValueError('Expected the persistent batch directory')
    selected = os.environ['BANK_STATEMENT_IBANS'].split(',')
    if not all(selected) or len(set(selected)) != len(selected):
        raise ValueError('Explicit account selection required')
    with (folder / '.dkb.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = ledger(folder / '.dkb-kontoauszug.json')
        if recover(folder, records):
            return  # Deliver the recovered PDF before opening another dialog.
        values = dotenv_values(folder / '.env', interpolate=False)
        if not all(values.get(k) for k in ('DKB_USER', 'DKB_PASSWORD', 'FINTS_PRODUCT_ID')):
            raise ValueError('Missing mailbox credentials')
        state = folder / '.dkb-client-state'
        client = Mailbox('12030000', values['DKB_USER'], values['DKB_PASSWORD'], 'https://fints.dkb.de/fints',
                         product_id=values['FINTS_PRODUCT_ID'], from_data=read_state(state))
        client.pause = pause
        selected_method = client.get_current_tan_mechanism()
        if not selected_method:
            client.fetch_tan_mechanisms()
        elif selected_method == '940' and not client.allowed_security_functions:
            # Public client state retains the selection and bank parameters,
            # but omits the allowed list. Restore only the saved app method.
            client.allowed_security_functions = [selected_method]
        if '940' not in client.get_tan_mechanisms():
            raise RuntimeError('DKB app approval unavailable')
        client.set_tan_mechanism('940')
        if client.is_tan_media_required() and client.selected_tan_medium is None:
            _, media = client.get_tan_media()
            if media:
                medium, = media
                client.set_tan_medium(medium)
            else:
                client.selected_tan_medium = ''
        with pause_rejected_login(pause), client:
            client.resolve(client.init_tan_response)
            accounts = client.resolve(client.get_sepa_accounts())
            for iban in selected:
                account, = (a for a in accounts if a.iban == iban)
                entry = client.newest(account)
                if entry is not None:
                    store(client, folder, records, iban, entry)
        durable(state, client.deconstruct())


if __name__ == '__main__':
    os.umask(0o077)
    private_worker(collect)
