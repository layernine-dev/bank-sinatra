import base64
from datetime import date
from pathlib import Path
import re
import os
import json
import subprocess
import bank_transactions as bank
import provider_settings as site
import portal_session as session
from amazon import exact
from portal_session import SessionExpired, accept_cookies, auth, BOT, PROMPT, open_page, prompt, publish, run, submit, wait


DATA_AUTH = 'App'
DOCUMENT_AUTH = 'Gemeinsamer Login'


def advanzia_entries(pdf, month):
    try:
        from banking_statements import advanzia as parse_statement
    except ModuleNotFoundError:
        from statements import advanzia as parse_statement
    text = subprocess.check_output(BOT + [site.PDFTEXT, '-layout', '-', '-'], input=pdf,
                                   cwd='/var/tmp', timeout=20).decode()
    end, entries = parse_statement(text)
    # The portal labels the spending month. The statement closes early next month.
    if (end.year * 12 + end.month) - (month.year * 12 + month.month) != 1:
        raise ValueError('Advanzia statement month differs')
    return entries


def advanzia_data(total, pdf, month):
    entries = advanzia_entries(pdf, month)
    site.batch_step('publish')
    publish(site.ADVANZIA, -total, [(day, merchant, value) for day, value, merchant in entries])


def service(path, pdf=False):
    """Ask the portal's own data service with the session of the page."""
    return run("""return await page.evaluate(async([path,pdf])=>{
      if(location.origin!=='https://mein.gebuhrenfrei.com')throw Error('origin')
      const r=await fetch('/api/'+path,{signal:AbortSignal.timeout(30000),headers:{'X-CorrelationId':crypto.randomUUID()}})
      if(!r.ok)throw Error('Data service unavailable')
      if(!pdf)return r.json()
      const buf=new Uint8Array(await r.arrayBuffer())
      let text='';for(let i=0;i<buf.length;i+=16384)text+=String.fromCharCode(...buf.subarray(i,i+16384))
      return btoa(text)
    },""" + json.dumps([path, pdf]) + ")")


def balance(account):
    """The used part of the credit limit."""
    details = service(f'accounts/{account}/details')
    used = exact(details['balance'])
    # The free amount proves the sign. Open authorizations can only lower it further.
    drawn = exact(details['creditLimit']) - exact(details['openToBuy'])
    if details['currency'] != 'EUR' or used > drawn or used < 0 < drawn:
        raise ValueError('Advanzia balance not recognized')
    return used


def advanzia(*, session_only=False):
    origin = 'https://id.gebuhrenfrei.com'
    open_page('https://mein.gebuhrenfrei.com/', origin)
    dashboard = "location.origin==='https://mein.gebuhrenfrei.com'&&document.body.innerText.includes('Transaktionen')"
    wait(f"({dashboard})||document.querySelector('#username')")
    if run(f"return await page.evaluate(()=>!!({dashboard}))"):
        auth('session')
    elif session_only:
        raise SessionExpired
    else:
        auth('login')
        accept_cookies()
        submit(origin, "await page.fill('#username',$user);await page.fill('#password',$password);await page.press('Enter')")
    try:
        wait("document.body.innerText.includes('Authentifizierung über App')||location.hostname==='mein.gebuhrenfrei.com'")
        if run("return await page.evaluate(()=>location.hostname==='id.gebuhrenfrei.com')"):
            if session_only:
                raise SessionExpired
            session.require_owner()
            auth('app-option-visible')
            site.batch_step('approval')
            run("await page.click('text=Authentifizierung über App');return true")
            auth('app-option-selected')
            wait("document.body.innerText.includes('folgenden Code')||location.hostname==='mein.gebuhrenfrei.com'")
            code = run(r"""return await page.evaluate(()=>document.body.innerText.match(/öffnen:\s*([0-9]\s*[0-9]\s*[0-9])/)?.[1].replace(/\s/g,'')||'')""")
            if re.fullmatch('[0-9]{3}', code):
                auth('comparison-code-visible')
                prompt('Advanzia · Bestätige nur, wenn die App denselben Code zeigt · ' + code)
        wait("location.hostname==='mein.gebuhrenfrei.com'&&document.body.innerText.includes('Transaktionen')",180)
        session.confirmed_login()
        if not session_only:
            PROMPT.unlink(missing_ok=True)
        site.batch_step('transactions')
        held, = service('customers/profile/v2/?refreshCache=true')['customerProfile']['accounts']
        account = held['accountId']
        total = balance(account)
        year, month, identifier = max((s['forYear'], s['forMonth'], s['statementId'])
                                      for s in service(f'accounts/{account}/statements') if s['type'] == 'normal')
        day = date(year, month, 1)
        # The same closing statement can supply bookings over several balance reads.
        # Read archived files as the archive owner, never as the privileged collector.
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        if session_only or targets is not None:
            # The archive may date the file on any day of its month.
            prefix = f'{day:%Y-%m}-?? Advanzia Bank DEU-{day:%Y-%m}'
            for folder in (site.INBOX, site.ARCHIVE / str(day.year)):
                matches = [p for p in folder.glob(prefix + '*_NORMAL.pdf')
                           if re.fullmatch(r'.*' + re.escape(f'DEU-{day:%Y-%m}') + r'(?:-\d{7})?_NORMAL\.pdf', p.name)]
                if len(matches) == 1 and not matches[0].is_symlink():
                    pdf = subprocess.check_output(BOT + ['cat', str(matches[0])], timeout=15)
                    advanzia_data(total, pdf, day)
                    return
        if session_only:
            raise RuntimeError('Missing archived statement for session read')
        pdf = base64.b64decode(service(f'accounts/{account}/statements/{identifier}/download', pdf=True), validate=True)
        if not pdf.startswith(b'%PDF-') or b'%%EOF' not in pdf[-1024:]:
            raise ValueError('Invalid Advanzia statement')
        # The batch delivers every staged file, even after a failed read.
        advanzia_entries(pdf, day)
        target = Path(f'{day} Advanzia Bank DEU-{day:%Y-%m}_NORMAL.pdf')
        if target.exists() and target.read_bytes() != pdf:
            raise ValueError('Conflicting statement')
        bank.write(target, pdf, 0o600)
        advanzia_data(total, pdf, day)
    finally:
        if not session_only:
            PROMPT.unlink(missing_ok=True)
