"""Monthly statement collection. Only a fresh button press starts a bank dialog."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import traceback
import threading
import time
from datetime import date, datetime, timezone

import provider_settings as site
from provider_settings import STATE, PRIVATE, ARCHIVE

REQUEST = site.STORE / 'statements.request'
COMMANDS = site.COMMANDS.copy()
MIN_PDFS = site.STATEMENT_MIN_PDFS
AMEX_READY = STATE.with_name('amex-ready')
READ_TIMEOUT = 480
CLEANUP_TIMEOUT = 60
PAUSE_SETTLED = 5 * 60  # Longer than a bank lets an approval wait
ANSWERED = 'answered'  # The owner confirmed the approval, but the document may still be missing. Ask again after a week.
if site.AMEX_COMMAND and AMEX_READY.exists():
    COMMANDS['Amex'] = site.AMEX_COMMAND


def save(state):
    with tempfile.NamedTemporaryFile('w', dir=STATE.parent, delete=False) as f:
        json.dump(state, f)
        if site.GROUP:
            os.fchown(f.fileno(), -1, grp.getgrnam(site.GROUP).gr_gid)
        os.fchmod(f.fileno(), 0o640)
    os.replace(f.name, STATE)


def document_pause(bank):
    """The marker that holds back scheduled documents: its own or that of the reader sharing the login."""
    sibling = {'Volksbank': site.ACCOUNT_READER, 'Miles & More': site.CARD_READER,
               'DKB': next((name for name, command in COMMANDS.items()
                            if 'dkb_orders.py' in [Path(part).name for part in command]), None)}.get(bank)
    for marker in (site.documents_pause(bank), pause_marker(sibling) if sibling in COMMANDS else None):
        try:
            if marker and marker.read_text() != ANSWERED:
                return marker
        except FileNotFoundError:
            pass
    return None


def pause_marker(bank):
    command = [Path(part).name for part in COMMANDS[bank]]
    if bank in site.DOCUMENT_READERS:
        # Without a missing document there is nothing to ask the owner for.
        marker = document_pause(bank) if bank in site.SCHEDULED_DOCUMENTS else None
        return marker if marker and scheduled_targets(bank) else None
    if 'dkb_orders.py' in command:
        return STATE.with_name('dkb-orders-paused')
    if bank in site.FINTS_READERS:
        import fints_sync
        return fints_sync.CARD_PAUSE if '--miles' in command else fints_sync.ACCOUNT_PAUSE
    if bank == 'Amex':
        return STATE.with_name('amex-paused')
    if 'amazon.py' in command:
        return STATE.with_name('amazon-paused')
    if 'portals.py' in command and command[-1] in ('sutor', 'schwaebisch'):
        return STATE.with_name(command[-1] + '-unconfirmed')


def signed_out(bank):
    """A scheduled portal login was missed or refused. Its reader waits for an owner start without a marker."""
    command = [Path(part).name for part in COMMANDS[bank]]
    if 'portals.py' not in command or command[-1] not in site.SCHEDULED_PORTAL_LOGINS:
        return False
    if STATE.with_name(command[-1] + '-session').exists():
        return False
    try:
        # A running read removes its session marker while it waits for the owner.
        with STATE.with_name(command[-1] + '.lock').open() as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        pass
    except BlockingIOError:
        return False
    return True


def paused_readers(minimum_age=0):
    """Readers whose scheduled runs wait for an owner start."""
    result = set()
    for bank in COMMANDS:
        try:
            if signed_out(bank):
                result.add(bank)
                continue
            marker = pause_marker(bank)
            try:
                age = time.time() - marker.stat().st_mtime if marker else -1
            except FileNotFoundError:
                continue
            if (age >= minimum_age
                    # The portals count unconfirmed logins and retry the first one on schedule.
                    and (not marker.name.endswith('-unconfirmed') or int(marker.read_text()) >= 2)):
                result.add(bank)
        except (ImportError, OSError, ValueError, KeyError) as error:
            print(f'Pause state unavailable for {bank} ({type(error).__name__})', file=sys.stderr)
    return result


def automatic_document(item):
    """Scheduled reads fetch it. The owner batch offers it only while its reader is paused."""
    return item['reader'] in site.SCHEDULED_DOCUMENTS


def outstanding(plan, bank):
    return {name: item for name, item in plan.items()
            if item['reader'] == bank and not item['received'] and not item.get('not_expected')}


def target_env(missing):
    return dict(BANK_STATEMENT_IBANS=','.join(item['iban'] for item in missing.values() if item['iban']),
                BANK_STATEMENT_TARGETS=json.dumps({name: item['period'] for name, item in missing.items()}))


def missing_documents():
    return {item['reader'] for item in site.STATEMENT_PLAN().values()
            if not item['received'] and not item.get('not_expected') and not automatic_document(item)}


def scheduled_targets(bank):
    """Missing documents that a scheduled read of this bank may fetch without an approval."""
    if bank not in site.SCHEDULED_DOCUMENTS or not site.STATEMENT_PLAN:
        return {}
    try:
        return {name: item['period'] for name, item in outstanding(site.STATEMENT_PLAN(), bank).items()}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f'{bank} statement plan unavailable ({type(error).__name__})', file=sys.stderr)
        return {}


@contextmanager
def scheduled_delivery(bank, targets):
    """Collect in a private folder and deliver at once. A failure never invalidates the finished data read."""
    os.environ['BANK_STATEMENT_TARGETS'] = json.dumps(targets)
    try:
        # Outside PRIVATE, where an owner batch would claim the files.
        with tempfile.TemporaryDirectory(prefix='bank-statement-') as folder:
            with chdir(folder):
                yield
            receipts = [hand_over(path) for path in sorted(Path(folder).glob('*.pdf'))]
        print(f'{bank} scheduled statements: {receipts.count(b"delivered")} delivered', flush=True)
        if site.SYNC and b'delivered' in receipts:
            subprocess.run(site.SYNC, check=True)
    except Exception as error:
        # The text could contain file names or private commands. Function names locate the failed step.
        steps = ' > '.join(frame.name for frame in traceback.extract_tb(error.__traceback__)[1:])
        print(f'{bank} scheduled statement failed ({type(error).__name__} in {steps})', file=sys.stderr)


def hand_over(path):
    with path.open('rb') as f:
        receipt = subprocess.check_output(
            (site.PUBLISH or [sys.executable, str(Path(__file__).absolute())]) + ['publish', path.name],
            stdin=f, cwd='/').strip()
    if receipt not in (b'delivered', b'duplicate'):
        raise ValueError('Missing publication receipt')
    return receipt


def remind(state, prepare=False, *, preview=False):
    month = date.today().strftime('%Y-%m')
    recurring = site.WEEKLY_READS and not prepare
    due = set(site.WEEKLY_READS()) if recurring else set()
    bundle = site.BUNDLE_WEEKLY and site.STATEMENT_PLAN is not None
    if bundle:
        import bank_planning
        if state.get('status', 'done') == 'done' and not (preview or prepare) and bank_planning.weekly_deadline() > datetime.now(timezone.utc):
            return
        if preview or prepare:
            due.update(bank for bank in site.WEEKLY if not bank_planning.session_ready(bank))
    # `report_pauses` announces a paused reader. The viewer offers it. A running read may set its marker briefly.
    paused = paused_readers(PAUSE_SETTLED) if bundle or preview or prepare or due or not site.BATCH_VIEWER else set()
    due |= paused
    if not state or state['status'] == 'done':
        previous = state if state.get('month') == month else {}
        if previous and not (prepare or recurring or paused or (preview and site.STATEMENT_PLAN)):
            return
        if prepare and (REQUEST.exists() or state.get('active') or state.get('pending') or state.get('delivery')):
            print('Preparation skipped: outstanding statement work', file=sys.stderr)
            return
        counts = previous.get('counts', {})
        outcomes = previous.get('outcomes', {})
        # A skipped Amex read becomes eligible only after explicit setup and preparation.
        resume_amex = prepare and counts.get('Amex') == 'paused' and site.AMEX_COMMAND and AMEX_READY.exists()
        pending = [bank for bank in COMMANDS if bank not in counts or bank in paused or (bank == 'Amex' and resume_amex)]
        if site.STATEMENT_PLAN:
            if not bundle and (preview or prepare):
                due.update(site.WEEKLY)
            if bundle or due or preview or prepare:
                due.update(missing_documents())
            pending = [bank for bank in COMMANDS if bank in due]
        elif recurring:
            if preview:
                due.update(site.WEEKLY)
            monthly = date.today().day >= 8 and (not site.BATCH_VIEWER or bool(due))
            pending = [bank for bank in COMMANDS if bank in due or
                       (monthly and bank in pending and bank not in site.WEEKLY
                        and bank not in site.FINTS_READERS)]
        if not pending:
            if prepare:
                print('Preparation skipped: no additional reads', file=sys.stderr)
            return
        # Older completed batches have counts but no outcomes. Zero is a valid result.
        if (outcomes.keys() | previous.get('recovery', {}).keys()) - counts.keys():
            raise ValueError('Inconsistent completed statement batch')
        for bank, count in counts.items():
            if bank in previous.get('recovery', {}) and (type(count) is not int or count <= 0):
                raise ValueError('Statement recovery requires a positive PDF count')
            if count == 'paused':
                valid = ('paused',)
            elif type(count) is int and count >= 0:
                valid = ('delivered',) if count else ('refreshed', 'no_new')
            else:
                raise ValueError('Invalid completed statement count')
            if bank in outcomes and outcomes[bank] not in valid:
                raise ValueError('Inconsistent completed statement outcome')
        metadata = {key: previous[key] for key in ('recovery', 'sent') if key in previous}
        if 'recovery' in metadata:
            metadata['recovery'] = {k: v for k, v in metadata['recovery'].items() if k not in pending}
        if 'sent' in metadata:
            # Keep the receipt without suppressing a later reminder for the new link.
            metadata['sent_for_previous_link'] = True
        state = dict(metadata, month=month, pending=pending, counts={**counts, **dict.fromkeys(pending)},
                     outcomes={bank: result for bank, result in outcomes.items() if bank not in pending},
                     token=secrets.token_urlsafe(), nonce=secrets.token_urlsafe(), status='ready')
        if preview:
            return state
        save(state)
        if prepare:
            print(f'Prepared a new link (pending reads: {len(pending)}). '
                  'Previous statement links are invalid. Run remind to send the new link.', file=sys.stderr)
            return
    elif preview:
        # A newly paused automatic reader must remain reachable during a portal retry.
        # Only the preview may extend scope, and submit recomputes the same version.
        if bundle:
            # Include newly due documents before confirmation, preserving completed
            # readers on a retry even when a bank has yet to issue its statement.
            completed = set(state.get('readers', [])) - set(state['pending'])
            wanted = (due | missing_documents()) - completed
        else:
            wanted = paused | ((due & site.FINTS_READERS.keys()) - set(site.WEEKLY))
        extra = [bank for bank in COMMANDS if bank in wanted and bank not in state['pending']]
        if extra:
            return dict(state, pending=extra + state['pending'])
        return state
    elif prepare:
        print('Preparation skipped: existing statement batch is not complete', file=sys.stderr)
        return
    if REQUEST.exists():
        return
    if recurring and state['status'] in ('ready', 'failed'):
        # Never change the scope behind a link already sent to the owner.
        if state.get('sent') and not state.get('sent_for_previous_link'):
            if (date.today() - date.fromisoformat(state['sent'])).days < 3:
                return
    if state['status'] == 'running':
        # The exclusive lock proves that an earlier collector was interrupted.
        state.update(status='failed', nonce=secrets.token_urlsafe())
        save(state)
    if state.get('sent') == date.today().isoformat() and not state.get('sent_for_previous_link'):
        return
    url = ('Bank Sinatra öffnen → Bankabruf' if site.BATCH_VIEWER else
           site.public_url() + '/statements/' + state['token'])
    banks = ', '.join(state['pending'])
    if banks:
        additional = state['status'] == 'ready' and state.get('counts', {}).keys() - set(state['pending'])
        scope = 'Zusätzliche Abrufe' if additional else 'Offene Abrufe'
        action = f'{scope} · {banks}\nStarte den Abruf, wenn du deine Bank-Apps zur Hand hast.'
    else:
        action = 'Bitte versuche erneut, den Monatsabruf abzuschließen.'
    message = f'Bank Sinatra · Bankabruf\n{action}\n{url}'
    subprocess.run(site.NOTIFY,
                   input=message, text=True, check=True, stdout=subprocess.DEVNULL, timeout=45)
    state['sent'] = date.today().isoformat()
    state.pop('sent_for_previous_link', None)
    save(state)


def report_pauses():
    """Tell the owner once when an automatic reader starts to wait for them."""
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if state.get('status') == 'running' or REQUEST.exists():
        return
    path = STATE.with_name('pauses-reported')
    reported = set(json.loads(path.read_text())) if path.exists() else set()
    paused = paused_readers(PAUSE_SETTLED)
    if new := [bank for bank in COMMANDS if bank in paused - reported]:
        message = ('Bank Sinatra · Automatischer Abruf pausiert\n' + ', '.join(new)
                   + '\nHier geht es nur mit dir weiter. Starte den Abruf, wenn du deine Bank-Apps zur Hand hast.\n'
                   + 'Bank Sinatra öffnen → Bankabruf')
        subprocess.run(site.NOTIFY, input=message, text=True, check=True, stdout=subprocess.DEVNULL, timeout=45)
    if paused != reported:
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
            json.dump(sorted(paused), f)
        os.replace(f.name, path)


def publish():
    # Run as the archive owner. Never let a user-controlled archive path redirect a privileged write.
    name = Path(sys.argv[2]).name
    year = date.fromisoformat(name[:10]).year
    folder = site.INBOX
    data = sys.stdin.buffer.read()
    if not data.startswith(b'%PDF-') or b'%%EOF' not in data[-1024:]:
        raise ValueError('Invalid PDF')
    digest = hashlib.sha256(data).digest()
    # Amex regenerates PDF metadata on each download. Compare the rendered text
    # for the same statement day before placing another copy in the inbox.
    if name.endswith(' American Express.pdf'):
        def content(pdf):
            return subprocess.check_output([site.PDFTEXT, '-layout', '-', '-'], input=pdf)
        for directory in (folder, ARCHIVE / str(year)):
            existing = directory / name
            if existing.is_file():
                text = content(data)
                if text.strip() and text == content(existing.read_bytes()):
                    return 'duplicate'
                raise ValueError('Different Amex statement for the same date')
    for path in [*folder.glob('*.pdf'), *(ARCHIVE / str(year)).glob('*.pdf')]:
        if path.stat().st_size == len(data) and hashlib.sha256(path.read_bytes()).digest() == digest:
            return 'duplicate'
    with tempfile.NamedTemporaryFile(dir=folder, prefix='.einliefern-', delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.link(f.name, folder / name)
    finally:
        os.unlink(f.name)
    return 'delivered'


def own_folder(bank):
    """These readers keep nothing in their working directory. Others may keep a ledger beside the statements."""
    return bool({Path(part).name for part in COMMANDS[bank]} & {'amazon.py', 'amex.py', 'portals.py'})


def lane(bank):
    """Readers in one lane run one after another, because they share a login or a working directory."""
    command = [Path(part).name for part in COMMANDS[bank]]
    # Portal tabs share browser focus during input. Keep the card reader
    # with its mailbox as they also share a login.
    if 'portals.py' in command or '--miles' in command:
        return 'portals'
    return bank if own_folder(bank) else 'shared'


def staged(folder=None):
    # A retry may atomically replace an existing file under the same name.
    result = {}
    for path in [*folder.glob('*.pdf')] if folder else [*PRIVATE.glob('*.pdf'), *PRIVATE.glob('*/*.pdf')]:
        info = path.stat()
        result[path] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return result


def delivery_key(path):
    # The callback service can read state. Keep statement filenames private.
    return hashlib.sha256(os.fsencode(path.name)).hexdigest()


def read(command, env, folder):
    """Give a reader time to close its tabs. The caller holds the batch lock until the reader has ended."""
    with subprocess.Popen(command, cwd=folder, env=env) as reader:
        try:
            status = reader.wait(READ_TIMEOUT)
        except subprocess.TimeoutExpired:
            reader.terminate()
            try:
                reader.wait(CLEANUP_TIMEOUT)
            except subprocess.TimeoutExpired:
                reader.kill()
            raise
    if status:
        raise subprocess.CalledProcessError(status, command)


def select_reader(state, candidate, bank):
    """Limit a confirmed start to one reader. An unfinished batch keeps its other open readers."""
    unfinished = state.get('status') in ('ready', 'failed')
    # Without a statement plan a finished month offers nothing again, so the others must stay open.
    rest = [b for b in (state if unfinished else candidate)['pending'] if b != bank] if (
        unfinished or not site.STATEMENT_PLAN) else []
    for name in ('counts', 'outcomes'):
        values = candidate.setdefault(name, {})
        # Undo the reset of readers that this start leaves alone.
        for other in set(candidate['pending']) - {bank, *rest}:
            values.pop(other, None)
            if not unfinished and state.get('month') == candidate['month'] and other in state.get(name, {}):
                values[other] = state[name][other]
    started = state['bundle_started_at'] if 'bundle_started_at' in state else state.get('started_at')
    candidate.update(pending=[bank, *rest], only=[bank], bundle_started_at=started)
    if rest:
        candidate['resume'] = state['status'] if unfinished else 'ready'


def collect(state):
    # The request stays visible until the state shows the run. Otherwise the viewer offers another start in between.
    try:
        with os.fdopen(os.open(REQUEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            if not 0 <= time.time() - os.fstat(f.fileno()).st_mtime <= 60:
                return
            nonce = json.loads(f.read(256))
        if not state or state['status'] not in ('ready', 'failed') or nonce != state['nonce']:
            return
        # Private callbacks can fail. Evaluate them before the state claims a running batch.
        plan = site.STATEMENT_PLAN() if site.STATEMENT_PLAN else {}
        # These readers run even if no statement is missing.
        balances = {*site.WEEKLY, *(site.WEEKLY_READS() if site.WEEKLY_READS else ()), *paused_readers(),
                    *(bank for bank, result in state.get('outcomes', {}).items() if result == 'failed')}
        selected = [bank for bank in state['pending'] if bank in state.get('only', state['pending'])]
        readers = selected.copy()
        if site.BUNDLE_WEEKLY:
            # A fresh batch starts without readers. Keep the scope of all attempts
            # so later previews can exclude successes from every previous retry.
            readers = list(dict.fromkeys([*state.get('readers', []), *readers]))
        state.update(status='running', nonce=secrets.token_urlsafe(), readers=readers,
                     started_at=int(time.time()), failures={}, running=[])
        for bank in selected:
            state.get('outcomes', {}).pop(bank, None)
        save(state)
    finally:
        REQUEST.unlink(missing_ok=True)
    errors = []
    state.setdefault('counts', dict.fromkeys(COMMANDS))
    delivery = state.setdefault('delivery', {})
    outcomes = state.setdefault('outcomes', {})
    # Every change of the shared state happens under this lock, together with its save.
    guard = threading.Lock()

    def show_running():
        state['active'] = state['running'][0] if state['running'] else None
        save(state)

    def finish(bank, outcome, count=0):
        state['pending'].remove(bank)
        state['counts'][bank] = count
        outcomes[bank] = outcome

    def attempt(bank):
        if bank == 'Amex' and not AMEX_READY.exists():
            with guard:
                finish(bank, 'paused', 'paused')
                save(state)
            return
        # An interrupted reader can leave its progress and prompt behind.
        for name in ('step', 'challenge'):
            site.batch_file(name, bank).unlink(missing_ok=True)
        with guard:
            state['running'].append(bank)
            show_running()
        automatic = False
        try:
            minimum = MIN_PDFS.get(bank, 1)
            if type(minimum) is not int or minimum < 0:
                raise ValueError('Invalid minimum PDF count')
            reader = bank in site.FINTS_READERS or 'dkb_orders.py' in [Path(arg).name for arg in COMMANDS[bank]]
            folder = PRIVATE
            if own_folder(bank):
                folder = PRIVATE / site.batch_slot(bank)
                folder.mkdir(mode=0o700, exist_ok=True)
            before = {} if reader else staged(folder)
            env = dict(os.environ, DEST_FOLDER=str(folder), DEST_YEAR='false', BANK_OWNER_STARTED='1',
                       BANK_BATCH_SLOT=site.batch_slot(bank))
            if site.STATEMENT_PLAN:
                missing = outstanding(plan, bank)
                env.update(target_env(missing))
                # A successful mailbox check may have no statement yet. The next batch
                # rechecks the actual archive, independently of this run's PDF count.
                minimum = 0
            if not site.STATEMENT_PLAN or missing or reader or bank in balances:
                automatic = bool(site.STATEMENT_PLAN and bank in site.WEEKLY and not missing)
                read(COMMANDS[bank], env, folder)
                automatic = False
                if bank in site.DOCUMENT_READERS and site.documents_pause(bank).exists():
                    site.documents_pause(bank).write_text(ANSWERED)
            files = [] if reader else [p for p, info in staged(folder).items() if before.get(p) != info]
            with guard:
                if len(files) < minimum:
                    outcomes[bank] = 'missing'
                    errors.append(f'{bank}: expected at least {minimum} PDFs, received {len(files)}')
                else:
                    delivery.update({delivery_key(p): bank for p in files})
                    finish(bank, 'refreshed' if reader else 'staged' if files else 'no_new')
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            with guard:
                state['failures'][bank] = current_step(bank) or 'read'
                if bank == 'Amex' and not AMEX_READY.exists():
                    finish(bank, 'paused', 'paused')
                    print(f'Amex paused after unsuccessful collection: {error}', file=sys.stderr)
                elif automatic and STATE.with_name(COMMANDS[bank][-1] + '-session').exists():
                    # The data timer retries technical failures. Do not request
                    # another owner start or claim that a document was collected.
                    finish(bank, 'no_new')
                    print(f'Portal read deferred to schedule ({type(error).__name__})', file=sys.stderr)
                elif site.STATEMENT_PLAN and bank not in balances:
                    # Keep an unavailable document eligible without blocking the next balance batch.
                    finish(bank, 'no_new')
                    print(f'Statement check deferred ({type(error).__name__})', file=sys.stderr)
                else:
                    outcomes[bank] = 'failed'
                    errors.append(f'{bank}: {error}')
        finally:
            with guard:
                state['running'].remove(bank)
                show_running()
            for name in ('step', 'challenge'):
                site.batch_file(name, bank).unlink(missing_ok=True)

    lanes = {}
    for bank in selected:
        lanes.setdefault(lane(bank), []).append(bank)
    if lanes:
        with ThreadPoolExecutor(len(lanes)) as pool:
            for result in [pool.submit(lambda banks: [attempt(bank) for bank in banks], banks) for banks in lanes.values()]:
                result.result()
    state['active'] = 'delivery'
    save(state)
    # A bank may have acknowledged a file before another account failed. Retry delivery independently.
    try:
        staged_paths = list(staged())
        missing = delivery.keys() - {delivery_key(path) for path in staged_paths}
    except OSError as error:
        # A temporarily inaccessible directory is not evidence that a file was lost.
        staged_paths, missing = [], set()
        errors.append(f'Unable to inspect staged statements: {error}')
    for key in missing:
        bank = delivery.pop(key)
        if bank not in state['pending']:
            state['pending'].append(bank)
        outcomes[bank] = 'missing'
        errors.append(f'{bank}: staged statement missing before delivery')
    for path in staged_paths:
        try:
            receipt = hand_over(path)
            bank = delivery.pop(delivery_key(path), None)
            if bank is not None:
                if receipt == b'delivered':
                    state['counts'][bank] += 1
                if bank not in delivery.values() and bank not in state['pending']:
                    outcomes[bank] = 'delivered' if state['counts'][bank] else 'no_new'
                save(state)
            path.unlink()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            errors.append(str(error))
    if delivery:
        errors.append('Statement delivery incomplete')
    if site.SYNC:
        try:
            subprocess.run(site.SYNC, check=True)
        except (OSError, subprocess.SubprocessError):
            errors.append('Unable to queue archive sync')
    state.pop('active', None)
    state.pop('running', None)
    state.pop('only', None)
    resume = state.pop('resume', 'failed')
    state['status'] = ('failed' if errors or set(selected) & set(state['pending']) else
                       resume if state['pending'] else 'done')
    save(state)
    if errors:
        raise SystemExit('\n'.join(errors))


def collect_scheduled(state):
    """Fetch missing documents at the regular slots. The caller holds the batch lock.

    Only a missed approval or a rejected login waits for the owner. Technical failures are retried."""
    if REQUEST.exists() or not site.STATEMENT_PLAN:
        return
    plan = site.STATEMENT_PLAN()
    errors = []
    for bank in COMMANDS:
        if bank not in site.DOCUMENT_READERS or bank not in site.SCHEDULED_DOCUMENTS:
            continue
        pause = site.documents_pause(bank)
        missing = outstanding(plan, bank)
        if not missing:
            pause.unlink(missing_ok=True)
            continue
        if document_pause(bank):
            continue
        if pause.exists():
            if (date.today() - date.fromtimestamp(pause.stat().st_mtime)).days < 7:
                continue
            pause.unlink()
        folder = PRIVATE
        if own_folder(bank):
            folder = PRIVATE / site.batch_slot(bank)
            folder.mkdir(mode=0o700, exist_ok=True)
        env = dict(os.environ, DEST_FOLDER=str(folder), DEST_YEAR='false', **target_env(missing))
        try:
            read(COMMANDS[bank] + ['--scheduled'], env, folder)
            if pause.exists():
                pause.write_text(ANSWERED)
            print(f'{bank} scheduled documents: checked', flush=True)
        except (OSError, subprocess.SubprocessError) as error:
            if pause.exists():
                print(f'{bank} scheduled documents: paused until an owner start', flush=True)
            else:
                errors.append(f'{bank}: {type(error).__name__}')
    # An unfinished owner batch still accounts for its own files.
    claimed = state.get('delivery', {})
    receipts = []
    for path in staged():
        if delivery_key(path) not in claimed:
            try:
                receipts.append(hand_over(path))
                path.unlink()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                errors.append(f'Delivery failed ({type(error).__name__})')
    print(f'Scheduled documents: {receipts.count(b"delivered")} delivered', flush=True)
    if site.SYNC and b'delivered' in receipts:
        subprocess.run(site.SYNC, check=True)
    # The other readers keep a failed document out of their result. Report it here instead of asking the owner.
    paused = paused_readers()
    late = {item['reader'] for item in plan.values()
            if item['overdue'] and automatic_document(item) and item['reader'] not in site.DOCUMENT_READERS}
    errors += [f'{bank}: document overdue' for bank in sorted(late - paused)]
    if errors:
        raise SystemExit('\n'.join(errors))


def current_step(bank):
    try:
        return site.batch_file('step', bank).read_text() or None
    except FileNotFoundError:
        return None


def interrupted():
    """A collector holds the exclusive lock for its entire run. A free lock proves that it stopped."""
    try:
        with (STATE.parent / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            # It may have finished between the first read and this lock.
            return json.loads(STATE.read_text())['status'] == 'running'
    except BlockingIOError:
        return False


def viewer_batch(change):
    """Only expose the reader list, progress and current challenge to the viewer."""
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    action = change.get('action')
    if action == 'status' and state.get('status') == 'running' and interrupted():
        state.update(status='failed')
        state.pop('active', None)
        state.pop('running', None)
    if action == 'status' or action == 'answer':
        result = {key: state.get(key) for key in ('status', 'active', 'pending', 'only', 'outcomes', 'readers', 'started_at', 'failures')}
        if REQUEST.exists():
            result['status'] = 'queued'
        reply = site.STORE / 'challenge.reply'
        running = {}
        for bank in state.get('running') or [] if result['status'] == 'running' else []:
            running[bank] = {'step': current_step(bank)}
            try:
                entry = json.loads(site.batch_file('challenge', bank).read_text())
            except FileNotFoundError:
                continue
            if entry['expires'] > time.time() and not (entry['provider'] == 'raisin' and reply.exists()):
                running[bank]['prompt'] = result['prompt'] = entry['message']
                if entry['provider'] == 'raisin':
                    result['challenge'] = entry['nonce']
        if 'raisin' in site.SCHEDULED_PORTAL_LOGINS and not reply.exists():
            # A timer has no batch slot. The provider lock serializes both SMS flows.
            try:
                entry = json.loads(STATE.with_name('challenge').read_text())
            except FileNotFoundError:
                entry = None
            if entry and entry['provider'] == 'raisin' and entry['expires'] > time.time():
                result['challenge'] = entry['nonce']
                result['scheduled_prompt'] = entry['message']
        if action == 'status':
            if result['status'] == 'running':
                result['running'] = running
                result['step'] = running.get(result['active'], {}).get('step')
            elif result['status'] != 'queued':
                candidate = remind(state, preview=True)
                result['next'] = candidate['pending'] if candidate else None
            # Keep the stored count compatible with older collectors, but distinguish
            # a deferred document check from a successful empty mailbox.
            if result['failures']:
                result['outcomes'] = dict(result['outcomes'] or {})
                for bank in result['failures']:
                    if result['outcomes'].get(bank) == 'no_new':
                        result['outcomes'][bank] = 'deferred'
            result['sources'] = {name: ('miles' if '--miles' in command else 'accounts')
                                 for name, command in site.FINTS_READERS.items()}
            return result
        code = change.get('code')
        if (not result.get('challenge') or change.get('challenge') != result['challenge']
                or not isinstance(code, str) or not code.isascii() or not code.isdigit() or len(code) != 6):
            return {}
        publish_once(reply, dict(code=code, nonce=result['challenge']))
        return {'accepted': True}

    if action not in ('preview', 'submit'):
        return {}
    with (STATE.parent / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if REQUEST.exists():
            return {}
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        candidate = remind(state, preview=True)
        if not candidate:
            return {}
        # Bind confirmation to both the original state and the exact proposed scope.
        readers = candidate['pending']
        version = hashlib.sha256(json.dumps([state.get('nonce'), candidate['month'], readers]).encode()).hexdigest()
        if action == 'preview':
            return dict(version=version, readers=readers)
        if version != change.get('version'):
            return {}
        # The proposal can be the stored state itself.
        candidate = dict(candidate)
        for name in ('only', 'resume', 'bundle_started_at'):
            candidate.pop(name, None)
        single = change.get('reader')
        if single is not None:
            if single not in readers:
                return {}
            select_reader(state, candidate, single)
        candidate.update(status='ready', nonce=secrets.token_urlsafe())
        candidate.pop('active', None)
        candidate.pop('running', None)
        save(candidate)
    # The path unit needs the lock immediately when the request becomes visible.
    publish_once(REQUEST, candidate['nonce'])
    return {'accepted': True}


def publish_once(path, payload):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
        json.dump(payload, f)
    try:
        os.link(f.name, path)
    finally:
        os.unlink(f.name)


def main():
    os.umask(0o077)
    if sys.argv[1] == 'publish':
        print(publish())
    elif sys.argv[1] == 'report-pauses':
        # Without the batch lock: a long scheduled read may hold it.
        report_pauses()
    else:
        with (STATE.parent / 'lock').open('a') as lock:
            if sys.argv[1] == 'collect':
                # Never queue an interactive start behind an earlier bank dialog.
                refused = STATE.with_name('start-refused')
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    refused.touch(mode=0o600)
                    REQUEST.unlink(missing_ok=True)
                    return
                refused.unlink(missing_ok=True)
            elif sys.argv[1] == 'prepare':
                # Never replace the link immediately after an active collection releases the lock.
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise SystemExit('Statement batch is busy') from None
            else:
                fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(STATE.read_text()) if STATE.exists() else {}
            if sys.argv[1] == 'collect':
                collect(state)
            elif sys.argv[1] == 'scheduled-documents':
                collect_scheduled(state)
            elif sys.argv[1] in ('remind', 'prepare'):
                remind(state, sys.argv[1] == 'prepare')


if __name__ == '__main__':
    main()
