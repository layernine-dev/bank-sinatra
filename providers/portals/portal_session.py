import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

import provider_settings as site
import bank_transactions as bank

BOT = site.BOT
CLI = BOT + [site.ARDIA]
DOWNLOAD = site.DOWNLOAD
provider: str
owned = []


class BrowserCommandError(RuntimeError):
    def __init__(self, action, code):
        super().__init__(f'{provider} browser command failed: {action} ({code})')
        self.code = code


def command(*args, script=None):
    p = subprocess.run(CLI + ['--session', 'banking-' + provider, 'browse', *args, '--json'],
                       input=script, cwd='/var/tmp', capture_output=True, text=True, timeout=60)
    if p.returncode:
        # Never pass Ardia messages through: they can include script inputs.
        try:
            code = json.loads(p.stdout.strip().split('\n')[-1]).get('code')
        except (ValueError, IndexError, AttributeError):
            code = None
        if not isinstance(code, str) or not re.fullmatch('[a-zA-Z_]{1,48}', code):
            code = f'exit {p.returncode}'
        raise BrowserCommandError(args[0], code)
    return json.loads(p.stdout.strip().split('\n')[-1])['data']


def run(source):
    return command('script', script=source)['value']


def tabs():
    return {t['tabId']: t['url'] for t in command('tab', 'list')['tabs']}


def select(before, *origins):
    for _ in range(40):
        for key, url in tabs().items():
            if key not in before and '/'.join(url.split('/')[:3]) in origins:
                command('tab', key)
                owned.append(key)
                # Another reader's window may cover this one. Input needs a page that counts as visible.
                command('cdp', 'Emulation.setFocusEmulationEnabled', '--param', 'enabled:=true')
                return key
        time.sleep(.4)
    # A redirect to another host still leaves a tab behind.
    fresh = [t['tabId'] for t in command('tab', 'list')['tabs'] if t['tabId'] not in before and not t.get('usedBy')]
    if len(fresh) == 1:
        owned.append(fresh[0])
    raise RuntimeError(f'{provider} portal did not open')


def open_page(url, *redirects):
    """Open url in a visible tab. The portal may redirect to other origins before the tab is first seen."""
    before = tabs()
    subprocess.run(CLI + ['open-visible', url], cwd='/var/tmp', capture_output=True, check=True, timeout=30)
    return select(before, '/'.join(url.split('/')[:3]), *redirects)


def wait(condition, seconds=25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if run('return await page.evaluate(()=>!!(' + condition + '))'):
                return
        except RuntimeError:
            pass  # The execution context can disappear during a provider redirect.
        time.sleep(1)
    raise RuntimeError(f'{provider} timed out waiting for {condition[:60]}')


class SessionExpired(Exception):
    """The portal needs an owner-started login."""


class PortalMaintenance(Exception):
    """The provider announces on its own page that the login is switched off until a date not yet passed."""


# The visible button that accepts every cookie in the consent banners of the portals.
CONSENT = """[['#usercentrics-root','[data-testid=uc-accept-all-button]'],['#usercentrics-cmp-ui','button#accept'],
  ['body','#ppms_cm_agree-to-all']].map(([host,button])=>{
    const root=document.querySelector(host)
    return (root?.shadowRoot||root)?.querySelector(button)
  }).find(button=>button?.offsetWidth)"""


def accept_cookies():
    """Without a stored choice a banner covers the login form. Accept everything, so that the portal can
    recognize the browser. The choice is stored with the profile."""
    accepted = run(f"""for(let i=0;i<10;i++){{
      if(await page.evaluate(()=>{{
        const button={CONSENT}
        button?.click()
        return !!button
      }}))return true
      await sleep(500)
    }}
    return false""")
    if accepted:
        wait(f'!({CONSENT})', 10)


def pending_login():
    return site.STATE.with_name(provider + '-login-pending')


def require_owner():
    site.STATE.with_name(provider + '-session').unlink(missing_ok=True)


def confirmed_login():
    pending_login().unlink(missing_ok=True)
    site.STATE.with_name(provider + '-session').touch(mode=0o600)


def auth(event):
    print(f'{provider} auth={event}', flush=True)


def submit(origin, source):
    creds = json.loads(site.CARDS.read_text())
    values = {k: creds[provider + '_' + k] for k in ('user', 'password')}
    if '$otp' in source:
        key = creds[provider + '_totp'].upper().replace(' ', '').rstrip('=')
        if time.time() % 30 > 24:
            time.sleep(6)
        digest = hmac.digest(base64.b32decode(key + '=' * (-len(key) % 8)),
                             struct.pack('>Q', int(time.time() // 30)), 'sha1')
        off = digest[-1] & 15
        values['otp'] = f'{(int.from_bytes(digest[off:off+4], "big") & 0x7fffffff) % 1000000:06}'
    run(f"if(await page.evaluate(()=>location.origin)!=={json.dumps(origin)})throw Error('origin')\n" +
        re.sub(r'\$(user|password|otp)', lambda m: json.dumps(values[m[1]]), source) + '\nreturn true')


def login_marker():
    return site.STATE.with_name(provider + '-unconfirmed')


def unconfirmed_logins():
    try:
        return int(login_marker().read_text())
    except FileNotFoundError:
        return 0


def sign_in(origin, fill, button):
    """Submit a login that scheduled reads repeat. It counts as unconfirmed until the portal shows the account."""
    button = json.dumps(button)
    submit(origin, f"{fill};if(!await page.evaluate(()=>!!document.querySelector({button})))throw Error('button')")
    # Everything before this point leaves the count unchanged. Nothing was submitted yet.
    bank.write(login_marker(), str(unconfirmed_logins() + 1).encode(), 0o600)
    submit(origin, f'await page.click({button})')


def publish(name, balance, rows, *, sutor_positions=None):
    account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text(encoding='utf-8')))
                if a['name'] == name)
    account['balances'] = [dict(currency='EUR', amount=bank.money(balance))]
    account['refreshed_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    items = []
    copies = Counter()
    for day, merchant, value in rows:
        key = hashlib.sha256(json.dumps([day.isoformat(), merchant, bank.money(value)]).encode()).hexdigest()
        copies[key] += 1
        items.append(dict(booking_date=day.isoformat(), value_date=day.isoformat(), account=name,
                          account_number=account['number'], amount=bank.money(value), name=merchant, purpose=None,
                          id=f'{provider}:{key}:{copies[key]}', currency='EUR', booked=True, category=[]))
    path = bank.STORE / provider / 'window.json'
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if sutor_positions is not None:
        account['refreshed_at'] = sutor_positions['as_of']
        save_positions('sutor-positions.json', sutor_positions)
    bank.write(path, bank.encode(dict(account=account, transactions=items)).encode(), 0o600)
    print(f'{name}: {len(items)} transactions')
    print(bank.install(None))


def download(name, click, *, validate=None):
    folder = DOWNLOAD / provider
    subprocess.run(BOT + ['mkdir', '-p', '-m700', str(DOWNLOAD), str(folder)], cwd='/var/tmp', check=True)
    command('cdp', 'Page.setDownloadBehavior', '--param', 'behavior=allow', '--param', 'downloadPath=' + str(folder))
    before = set(folder.iterdir())
    run(click + ';return true')
    for _ in range(30):
        files = [p for p in set(folder.iterdir()) - before if p.suffix.lower() == '.pdf' and p.is_file()]
        if len(files) == 1:
            path, = files
            pdf = subprocess.check_output(BOT + ['cat', str(path)], cwd='/var/tmp', timeout=15)
            if pdf.startswith(b'%PDF-') and b'%%EOF' in pdf[-1024:]:
                try:
                    if validate:
                        name = validate(pdf)
                    target = Path(name)
                    if target.exists() and target.read_bytes() != pdf:
                        raise ValueError('Conflicting statement')
                    bank.write(target, pdf, 0o600)
                finally:
                    # Never keep a rejected statement in the download directory.
                    subprocess.run(BOT + ['rm', str(path)], cwd='/var/tmp', check=True)
                return pdf
        time.sleep(1)
    raise RuntimeError('No unambiguous PDF download')


def save_positions(filename, snapshot):
    save_snapshots(filename, [snapshot])


def save_snapshots(filename, snapshots):
    """Publish a file next to `INVENTORY` that the viewer can read."""
    dest = site.INVENTORY.with_name(filename)
    data = json.dumps(snapshots).encode()
    if site.GROUP:
        sys.path.insert(0, str(Path(bank.__file__).resolve().parent))
        from reconciliation import publish as publish_positions
        publish_positions(dest, data)
    else:
        bank.write(dest, data, 0o600)


PROMPT = site.batch_file('challenge')
REPLY = site.STORE / 'challenge.reply'


def prompt(message):
    import grp
    import secrets
    import tempfile
    # The callback service may read the prompt as soon as it appears.
    with tempfile.NamedTemporaryFile('w', dir=PROMPT.parent, delete=False) as f:
        json.dump(dict(provider=provider, message=message, nonce=secrets.token_hex(16), expires=time.time()+180), f)
        if site.GROUP:
            os.fchown(f.fileno(), -1, grp.getgrnam(site.GROUP).gr_gid)
        os.fchmod(f.fileno(), 0o640)
    os.replace(f.name, PROMPT)
