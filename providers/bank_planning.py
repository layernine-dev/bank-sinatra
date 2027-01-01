"""Offline scheduling and statement coverage for configured readers."""
import json
import os
from pathlib import Path
import subprocess


def tailnet_url():
    """Resolve the current callback host only when a reminder needs it."""
    host = json.loads(subprocess.check_output(['tailscale', 'status', '--json']))['Self']['DNSName'].rstrip('.')
    return f'https://{host}:{os.environ["BANK_LINK_PORT"]}'

def session_ready(reader):
    import provider_settings as site
    return site.STATE.with_name(site.COMMANDS[reader][-1] + '-session').exists()


def weekly_deadline():
    import provider_settings as site
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    if site.BUNDLE_WEEKLY:
        # Automatic reads must not postpone the owner's document collection.
        state = json.loads(site.STATE.read_text()) if site.STATE.exists() else {}
        # A single read keeps the deadline of the last complete batch.
        started = state['bundle_started_at'] if 'bundle_started_at' in state else state.get('started_at')
        if not started:
            return now
        return datetime.fromtimestamp(started, timezone.utc) + timedelta(hours=site.WEEKLY_HOURS)
    stamps = []
    for reader, source in site.WEEKLY.items():
        if session_ready(reader):
            continue
        depot = source == 'positions'
        path = site.INVENTORY.with_name('positions.json') if depot else site.WINDOWS / source / 'window.json'
        try:
            data = json.loads(path.read_text())
            stamp = datetime.fromisoformat(data[0]['as_of'] if depot else data['account']['refreshed_at'])
            if stamp > now:
                return now
            stamps.append(stamp)
        except (OSError, KeyError, ValueError, TypeError, IndexError):
            return now
    return min(stamps) + timedelta(hours=site.WEEKLY_HOURS) if stamps else None


def account_start_due():
    import provider_settings as site
    import time
    try:
        paused_at = (site.WINDOWS / 'approval-required').stat().st_mtime
    except FileNotFoundError:
        return False
    # Delayed escalation of a repeated dialog refusal uses the first refusal.
    try:
        paused_at = min(paused_at, (site.WINDOWS / 'dialog-refused').stat().st_mtime)
    except FileNotFoundError:
        pass
    return time.time() - paused_at >= site.READ_GRACE_HOURS * 3600


def weekly_reads():
    import provider_settings as site
    from datetime import datetime, timezone
    if site.BUNDLE_WEEKLY:
        # The batch adds paused readers and outstanding documents at confirmation.
        if weekly_deadline() > datetime.now(timezone.utc):
            return set()
        return {reader for reader in site.WEEKLY if not session_ready(reader)}
    due = {reader for reader, source in [('Amex', 'amex'), ('Amazon Visa', 'amazon')]
           if site.STATE.with_name(source + '-paused').exists()}
    for reader, source in [('Sutor', 'sutor'), ('Schwäbisch Hall', 'schwaebisch')]:
        try:
            # The portals pause after two logins without confirmation.
            if int(site.STATE.with_name(source + '-unconfirmed').read_text()) >= 2:
                due.add(reader)
        except (OSError, ValueError):
            pass
    if (site.WINDOWS / 'miles/approval-required').exists():
        due.add(site.CARD_READER)
    deadline = weekly_deadline()
    if due or (deadline and deadline <= datetime.now(timezone.utc)):
        due.update(reader for reader in site.WEEKLY if not session_ready(reader))
    if account_start_due():
        due.add(site.ACCOUNT_READER)
    return due.intersection(site.COMMANDS.keys() | site.FINTS_READERS.keys() | ({'Amex'} if site.AMEX_COMMAND else set()))


def ais_history():
    import provider_settings as site
    path = site.STORE / 'fetch-times.json'
    return json.loads(path.read_text()) if path.exists() else []


def allowed(history, slot):
    recent = [t for t in history if t > slot - 86400]
    return len(recent) < 4 and all(slot - t >= 3600 for t in recent)


def read_slots(reader, hours):
    """Use shared local wall times when configured, otherwise legacy reader offsets."""
    import provider_settings as site
    if 'slots' in site.HOURS:
        return sorted((hour, minute) for hour, minute in site.HOURS['slots'] if hour in hours)
    return [(hour, site.HOURS['minutes'].get(reader, 0)) for hour in sorted(hours)]


def ais_slots(now):
    """Project the rolling background-read allowance across schedule changes."""
    import provider_settings as site
    from datetime import timedelta
    history = ais_history()
    slots = []
    for day in range(3):
        for hour, minute in read_slots('ais', site.DAYTIME):
            slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=day)
            if slot <= now:
                continue
            if allowed(history, slot.timestamp()):
                slots.append(slot)
                history.append(slot.timestamp())
    return slots


def statement_plan():
    import provider_settings as site
    import re
    from datetime import date, timedelta
    from stat import S_ISREG
    today = date.today()
    config = json.loads(Path(os.environ.get('BANK_WRITER_CONFIG', '/etc/banking/writer.json')).read_text())
    rows = [json.loads(line) for line in (Path(config['export']) / 'Konten.jsonl').read_text().splitlines()]
    names = {a['name']: a['number'] for a in rows if a.get('direct')}
    files = {}
    for folder in (site.INBOX, site.ARCHIVE / str(today.year), site.ARCHIVE / str(today.year - 1)):
        if folder.is_dir():
            for p in folder.iterdir():
                if p.suffix.lower() == '.pdf' and S_ISREG(p.lstat().st_mode) and p.lstat().st_size:
                    files[p.name] = p
    result = {}
    loan_text = {}

    def has_loan_report(iban, year):
        for filename, path in files.items():
            if not (filename.startswith((str(year) + '-12-', str(year + 1) + '-01-'))
                    and 'VR Bank' in filename and ('Kontoauszug' in filename or 'Jahresbestätigung' in filename)):
                continue
            if path not in loan_text:
                try:
                    text = subprocess.check_output(site.BOT + [site.PDFTEXT, '-layout', str(path), '-'],
                                                   cwd='/', stderr=subprocess.DEVNULL, timeout=5)
                    loan_text[path] = re.sub(r'\s+', '', text.decode(errors='replace'))
                except (OSError, subprocess.SubprocessError):
                    loan_text[path] = ''
            text = loan_text[path]
            if iban in text and f'31.12.{year}' in text and (
                    'neuerKontostandvom' in text or 'JahresbestätigungfürIhrKonto' in text):
                return True
        return False

    def add(name, reader, pattern, day=1, iban=None):
        if not name:
            return
        day = site.STATEMENT_DAYS.get(name, day)
        interval = site.STATEMENT_MONTHS.get(name, 1)
        if not interval:
            return
        if interval not in (1, 2, 3, 4, 6, 12) or not 1 <= day <= 28:
            raise ValueError("Invalid statement interval or issue day")
        start = today.replace(day=1)
        offset = (start.month - 1) % interval
        if not offset and today.day < day:
            offset = interval
        for _ in range(offset):
            start = (start - timedelta(days=1)).replace(day=1)
        period = start.isoformat()[:7]
        matches = [f for f in files if re.fullmatch(period + r'-\d{2} ' + pattern + r'\.pdf', f)]
        received = bool(matches)
        # These reports are issued after the period closes. Match their coverage
        # even if the portal publishes the file later than the usual month.
        closed = start - timedelta(days=1)
        if name == site.SUTOR and interval == 3:
            period = f'{closed.year}-Q{(closed.month - 1) // 3 + 1}'
            received = any(f.endswith(f' Sutor Depotauszug per {closed:%d.%m.%Y}.pdf') for f in files)
        elif name == site.HALL and interval == 12:
            period = str(closed.year)
            received = any(f.endswith(f' Schwäbisch Hall Kontoauszug {period}.pdf') for f in files)
        elif reader == 'Volksbank' and interval == 12:
            period = str(closed.year)
            received = has_loan_report(iban, closed.year)
        if reader == 'Trade Republic' or reader in ('Volksbank', 'FYRST') and interval == 1:
            # Statements are dated at month end. Only a closed month can be missing.
            period = closed.isoformat()[:7]
            received = any(re.fullmatch(period + r'-\d{2} ' + pattern + r'\.pdf', f) for f in files)
        not_expected = False
        if reader == 'Advanzia':
            period = closed.isoformat()[:7]
            received = any(re.fullmatch(period + r'-\d{2} Advanzia Bank DEU-' + period
                                        + r'(?:-\d{7})?_NORMAL\.pdf', f) for f in files)
            ledger = Path(config['export']) / f'{closed.year}.jsonl'
            if not received and ledger.is_file():
                with ledger.open() as stream:
                    not_expected = not any(row['account'] == name and row['booking_date'].startswith(period)
                                           for row in map(json.loads, stream))
        # Volksbank supplies no reliable issue deadline. Keep missing PDFs open.
        result[name] = dict(reader=reader, not_expected=not_expected, period=period, received=received, iban=iban,
                            overdue=not not_expected and reader != 'Volksbank' and not received and (today - start.replace(day=day)).days >= 7)

    add(site.FYRST, 'FYRST', r'Postbank (?:FYRST Kontoauszug|Kontoauszug_.*)')
    for name in site.DKB_ACCOUNTS:
        number = names[name]
        add(name, 'DKB', r'DKB Kontoauszug_.*_zu_Konto_0*' + re.escape(number[-10:].lstrip('0')), 5, number)
    for iban, entry in (config.get('fints', {}) if site.VR_NAME else {}).items():
        add(entry['name'], 'Volksbank', re.escape(site.VR_NAME) + ' Kontoauszug xx' + iban[-4:] + r' \d{4}-\d+', 1, iban)
    add(site.AMEX, 'Amex', 'American Express', 11)
    add(site.AMAZON, 'Amazon Visa', 'Openbank Kartenabrechnung Amazon Visa', 25)
    add(site.MILES, 'Miles & More', 'Deutsche Bank Kreditkartenabrechnung Miles & More', 25)
    add(site.ADVANZIA, 'Advanzia', 'Advanzia Bank .*', 3)
    add(site.TR_ACCOUNT, 'Trade Republic', 'Trade Republic Vermögensübersicht')
    add(site.TR_CASH, 'Trade Republic', 'Trade Republic Kontoauszug')
    add(site.SUTOR, 'Sutor', r'Sutor Depotauszug per .*', 18)
    add(site.HALL, 'Schwäbisch Hall', r'Schwäbisch Hall Kontoauszug \d{4}', 13)
    return result
