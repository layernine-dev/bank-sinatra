"""Publish the offline refresh schedule without credentials or batch URLs."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
from zoneinfo import ZoneInfo

sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import provider_settings as site
import bank_planning as planning


def main():
    now = datetime.now(ZoneInfo(site.SCHEDULE_ZONE))
    next_ais = next(iter(planning.ais_slots(now)), None)
    batch = json.loads(site.STATE.read_text()) if site.STATE.exists() else {}
    pending = set(batch.get('pending', []))
    config = json.loads(Path(os.environ.get('BANK_WRITER_CONFIG', '/etc/banking/writer.json')).read_text())
    accounts = Path(config['export']) / 'Konten.jsonl'
    plans = {}
    import amazon, amex, enable_banking, fints_sync, vr_statements
    import portal_advanzia, portal_miles, portal_raisin, portal_schwaebisch, portal_sutor, portal_trade_republic

    from statement_batch import automatic_document
    documents = site.STATEMENT_PLAN() if site.STATEMENT_PLAN else {}
    access = {bank: until.isoformat() for bank, until, _ in enable_banking.renewals()}
    ais_banks = {**dict.fromkeys(site.DKB_ACCOUNTS, 'DKB'), site.FYRST: 'FYRST',
                 site.WALLET_LABEL: 'PayPal', site.TR_CASH: 'Trade Republic'}
    grace = timedelta(hours=site.READ_GRACE_HOURS)
    deadline = planning.weekly_deadline()
    weekly_due = set(site.WEEKLY) & pending
    if (not pending or 'bundle_started_at' in batch) and deadline and deadline <= now:
        weekly_due.update(site.WEEKLY)

    paused_readers = set()
    if site.BUNDLE_WEEKLY:
        from statement_batch import PAUSE_SETTLED, paused_readers as settled_pauses
        paused_readers = settled_pauses(PAUSE_SETTLED)

    def statement(doc, paused):
        if not doc:
            return None
        result = {k: doc[k] for k in ('reader', 'period', 'received', 'overdue', 'not_expected')}
        waits = paused or doc['reader'] in paused_readers
        if not waits and automatic_document(doc):
            result['automatic'] = not doc['received'] and not doc['not_expected']
        elif site.BUNDLE_WEEKLY and deadline and not doc['received'] and not doc['not_expected']:
            # Missing documents wait for the same owner start as the weekly readers.
            result['due_at'] = (now if waits or doc['reader'] in pending else deadline).isoformat()
        return result

    def plan(name, module, *, bank=None, reader=None, weekly=None, paused=False):
        if not name or (weekly and weekly not in site.WEEKLY):
            return
        doc = documents.get(name)
        auth = module.DOCUMENT_AUTH if module != enable_banking else None
        if doc and doc['reader'] == 'FYRST':
            auth = portal_miles.FYRST_DOCUMENT_AUTH
        if doc and doc['reader'] == 'DKB':
            auth = enable_banking.DKB_DOCUMENT_AUTH
        if doc and doc['reader'] == 'Volksbank':
            auth = vr_statements.DOCUMENT_AUTH
        if doc and doc['reader'] == 'Trade Republic':
            auth = portal_trade_republic.DOCUMENT_AUTH
        required = next_at = hours = None
        if paused_readers:
            label = {site.MILES: site.CARD_READER, site.SUTOR: 'Sutor', site.HALL: 'Schwäbisch Hall',
                     site.AMEX: 'Amex', site.AMAZON: 'Amazon Visa',
                     site.RAISIN: 'Raisin', site.TR_ACCOUNT: 'Trade Republic', site.TR_AVD: 'Trade Republic'}.get(name)
            if module == fints_sync:
                label = site.ACCOUNT_READER
            if label in paused_readers:
                weekly = label
                paused = True
        if weekly in site.WEEKLY and planning.session_ready(weekly):
            reader = site.COMMANDS[weekly][-1]
            weekly = None
        if weekly:
            rhythm = 'Wöchentlich'
            hours = site.WEEKLY_HOURS + site.READ_GRACE_HOURS
        else:
            slots = site.DAYTIME
            if reader == 'fints':
                slots = site.CARD_HOURS if name == site.MILES else site.ACCOUNT_HOURS
            slots = planning.read_slots(reader, slots)
            rhythm = ', '.join(f'{h:02}:{m:02}' for h, m in slots) + ' Uhr'
            today = now.replace(second=0, microsecond=0)
            times = [today.replace(hour=h, minute=m) + timedelta(days=d)
                     for d in (-3, -2, -1, 0, 1) for h, m in slots]
            # One missed slot is harmless. Only require the last slot at least a day ago.
            required = max((t for t in times if t <= now - grace - timedelta(minutes=25)), default=None)
            next_at = next_ais if reader == 'ais' else min((t for t in times if t > now), default=None)
        if reader == 'fints' and not weekly:
            rhythm = 'ca. ' + rhythm if slots else 'Manuell'
        plans[name] = dict(bank=bank, collector=weekly, rhythm=rhythm, renew_at=access.get(ais_banks.get(name)) if reader == 'ais' else None,
                           auth=module.DATA_AUTH, documents=auth if doc else None,
                           statement=statement(doc, paused),
                           hours=hours, paused=paused, weekly_due=weekly in weekly_due,
                           owner_required=bool(module == fints_sync and planning.account_start_due()),
                           due_at=deadline.isoformat() if weekly and deadline else None,
                           required_since=required.isoformat() if required else None,
                           next_at=next_at.isoformat() if next_at else None)


    for line in accounts.read_text().splitlines():
        a = json.loads(line)
        name = a['name']
        method = (a.get('direct') or {}).get('method')
        if method == 'PSD2':
            plan(name, enable_banking, bank=ais_banks.get(name), reader='ais')
        elif method == 'FinTS' and name != site.MILES:
            plan(name, fints_sync, bank='Volksbank', reader='fints')
    # The same account read also feeds the separate viewer-only cards.
    cards = getattr(site, 'CARD_EXPORT', None)
    if cards and cards.exists():
        for card in json.loads(cards.read_text())['accounts']:
            if card['name'] not in plans:
                plan(card['name'], fints_sync, bank='Volksbank', reader='fints')
    for name, source, module in [(site.AMAZON, 'amazon', amazon), (site.AMEX, 'amex', amex)]:
        plan(name, module, reader=source, paused=site.STATE.with_name(source + '-paused').exists()
             or (source == 'amex' and not site.STATE.with_name('amex-ready').exists()))
    plan(site.MILES, portal_miles, reader='fints',
         weekly=site.CARD_READER if site.CARD_READER in site.WEEKLY else None,
         paused=(site.WINDOWS / 'miles/approval-required').exists())
    plan(site.ADVANZIA, portal_advanzia, weekly='Advanzia')
    plan(site.RAISIN, portal_raisin, weekly='Raisin')
    plan(site.TR_ACCOUNT, portal_trade_republic, weekly='Trade Republic')
    plan(site.TR_AVD, portal_trade_republic, weekly='Trade Republic')
    plan(site.SUTOR, portal_sutor, reader='sutor')
    plan(site.HALL, portal_schwaebisch, reader='schwaebisch')
    target = site.SCHEDULE_FILE
    with tempfile.NamedTemporaryFile(mode='w', dir=target.parent, delete=False) as temp:
        json.dump(plans, temp)
        os.fchmod(temp.fileno(), 0o640)
    os.replace(temp.name, target)


if __name__ == '__main__':
    main()
