"""Deployment settings for collectors. Put trusted overrides in banking_site.py alongside this module."""
from pathlib import Path

BASE = Path.home() / '.local/share/bank-sinatra'
CONFIG = Path.home() / '.config/bank-sinatra'
LIB = Path(__file__).parent
STORE = BASE / 'ais'
AIS_CONFIG = CONFIG / 'enablebanking'
PAYPAL_WINDOW = BASE / 'paypal.json'
BANKS = {}
PAGES = {}
STATE = BASE / 'batch/state'
PRIVATE = BASE / 'statements'
ARCHIVE = BASE / 'archive'
EXTRA_ARCHIVES = []
INBOX = BASE / 'inbox'
VALUATIONS = None
INVENTORY = BASE / 'inventory.json'
COMMANDS = {}
FINTS_READERS = {}
STATEMENT_MIN_PDFS = {}
AMEX_COMMAND = []
GROUP = None
PUBLIC_URL = ''
NOTIFY = []
SYNC = []
PUBLISH = []
BOT = []
ARDIA = 'ardia-cli'
PROFILE = 'banking'
DOWNLOAD = BASE / 'downloads'
CARDS = CONFIG / 'cards.json'
# Select exact export account names only in the private site module.
HALL = None
FYRST = None
FYRST_LOGIN = CONFIG / 'fyrst.json'
MILES = None
AMEX = None
AMAZON = None
ADVANZIA = None
SUTOR = None
RAISIN = None
LOGIN = CONFIG / 'fints.env'
TR_LOGIN = CONFIG / 'tr.json'
TR_ACCOUNT = None
TR_CASH = None
TR_AVD = None
MILES_ENABLED = False
RECENT_CAMT = False
SCHEDULED_ACCOUNT_HKTAN = SCHEDULED_CARD_HKTAN = False
ACCOUNT_HOURS = CARD_HOURS = tuple(range(24))
WEEKLY = {}
BUNDLE_WEEKLY = False
SCHEDULED_PORTAL_LOGINS = ()
SCHEDULED_DOCUMENTS = ()
ACCOUNT_MAX_HOURS = 24
CARD_MAX_HOURS = 24
WEEKLY_READS = None
BATCH_VIEWER = False
READ_GRACE_HOURS = 0
STATEMENT_PLAN = None
CARD_LOGIN = False
MILES_LOGIN = CONFIG / 'miles.json'
MILES_COMMAND = ['python3', '-I', str(LIB / 'miles_card.py')]
FINTS_PYTHON = None
TOOL = None
DKB_ACCOUNTS = ()
DKB_ORDER_ACCOUNT = None
DKB_ORDER_FILE = None
SCHEDULED_DKB_ORDERS = False
STATEMENT_MONTHS = {}
STATEMENT_DAYS = {}
WEEKLY_HOURS = 168
WINDOWS = BASE / 'fints'
ACCOUNT_READER = CARD_READER = None
SCHEDULE_FILE = BASE / 'schedule.json'
SCHEDULE_ZONE = 'Europe/Berlin'
HOURS = {'daytime': list(range(24)), 'minutes': {}}
DAYTIME = HOURS['daytime']
WALLET_LABEL = None
VR_NAME = None
PDFTEXT = 'pdftotext'
try:
    from banking_site import *
except ModuleNotFoundError as error:
    if error.name != 'banking_site':
        raise


def public_url():
    if not PUBLIC_URL:
        raise ValueError('Configure PUBLIC_URL before sending reminders')
    return PUBLIC_URL() if callable(PUBLIC_URL) else PUBLIC_URL


# These readers only collect documents. Their pause is independent of the balance reads.
DOCUMENT_READERS = {'Volksbank': 'volksbank', 'DKB': 'dkb', 'FYRST': 'fyrst', 'Miles & More': 'miles'}


def documents_pause(reader):
    return STATE.with_name(DOCUMENT_READERS[reader] + '-documents-paused')


def batch_slot(bank):
    import hashlib
    return hashlib.sha256(bank.encode()).hexdigest()[:12]


def batch_file(name, bank=None):
    """Readers of one batch run side by side. Each keeps its own progress and prompt."""
    import os
    slot = batch_slot(bank) if bank else os.getenv('BANK_BATCH_SLOT')
    return STATE.with_name(f'{name}-{slot}' if slot else name)


def batch_step(step):
    """Report only a fixed phase, never page text or credentials."""
    import os
    if os.getenv('BANK_OWNER_STARTED') == '1':
        batch_file('step').write_text(step)
