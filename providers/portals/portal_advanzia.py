from datetime import date
import re
import os
import json
import subprocess
import time
import provider_settings as site
import portal_session as session
from amazon import MONTHS, amount
from portal_session import SessionExpired, accept_cookies, auth, BOT, PROMPT, download, open_page, prompt, publish, run, submit, wait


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


def advanzia_data(data, pdf, month):
    entries = advanzia_entries(pdf, month)
    site.batch_step('publish')
    # The portal shows the balance without a currency sign.
    publish(site.ADVANZIA, -amount(data['total'] + '€'), [(day, merchant, value) for day, value, merchant in entries])


def parse_balance(text):
    """The balance stands before the limit, as in "0 / 1.000,00 €". Whole amounts have no decimals."""
    match = re.match(r'\s*([+\-−]?)\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?\s*(?:€|EUR)?\s*/\s*[\d.]*[1-9]', text)
    return match and f"{match[1].replace('−', '-')}{match[2]},{(match[3] or '').ljust(2, '0')}"


def balance():
    """The dashboard loads its amounts after the page itself. Accept a value once it is stable."""
    previous = None
    for _ in range(25):
        text = run("""return await page.evaluate(()=>{
          if(location.origin!=='https://mein.gebuhrenfrei.com')throw Error('origin')
          return document.body.innerText.split('Saldo').slice(1).map(t=>t.slice(0,80))
        })""")
        found = next(filter(None, map(parse_balance, text)), None)
        if found and found == previous:
            return found
        previous = found
        time.sleep(1)
    # Report the layout only, never amounts or names.
    shapes = [re.sub(r'\d', '9', re.sub(r'[^\W\d_]', 'a', part)) for part in text]
    raise ValueError(f'Advanzia balance not recognized: {shapes}')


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
        data = dict(total=balance())
        run("await page.click('text=Auszüge');return true")
        wait("document.body.innerText.includes('Monatsabrechnung')")
        text = run("return await page.evaluate(()=>document.body.innerText.split('Monatsabrechnung')[0].trim().split('\\n').at(-1))")
        month, year = text.split()
        day = date(int(year), MONTHS.index(month.upper()) + 1, 1)
        # The same closing statement can supply bookings over several balance reads.
        # Read archived files as the archive owner, never as the privileged collector.
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        if session_only or targets is not None:
            prefix = f'{day} Advanzia Bank DEU-{day:%Y-%m}'
            for folder in (site.INBOX, site.ARCHIVE / str(day.year)):
                matches = [p for p in folder.glob(prefix + '*_NORMAL.pdf')
                           if re.fullmatch(re.escape(prefix) + r'(?:-\d{7})?_NORMAL\.pdf', p.name)]
                if len(matches) == 1 and not matches[0].is_symlink():
                    pdf = subprocess.check_output(BOT + ['cat', str(matches[0])], timeout=15)
                    advanzia_data(data, pdf, day)
                    return
        if session_only:
            raise RuntimeError('Missing archived statement for session read')
        run("await page.click('text=Monatsabrechnung');return true")
        wait("document.body.innerText.includes('Herunterladen PDF')")
        name = f'{day} Advanzia Bank DEU-{day:%Y-%m}_NORMAL.pdf'

        def validate(pdf):
            # The batch delivers every staged file, even after a failed read.
            advanzia_entries(pdf, day)
            return name

        pdf = download(name, r"""
          await page.evaluate(()=>{
            if(location.origin!=='https://mein.gebuhrenfrei.com')throw Error('origin')
            const visible=[...document.querySelectorAll('body *')].filter(e=>
              e.offsetWidth&&e.offsetHeight&&e.innerText?.trim().replace(/\s+/g,' ')==='Herunterladen PDF')
            const leaves=visible.filter(el=>!visible.some(other=>other!==el&&el.contains(other)))
            const controls=new Set(leaves.map(el=>el.closest('button,a,[role=button]')||el))
            if(controls.size!==1)throw Error('ambiguous download')
            const [control]=controls
            control.scrollIntoView({block:'center'})
            control.click()
          })""", validate=validate)
        advanzia_data(data, pdf, day)
    finally:
        if not session_only:
            PROMPT.unlink(missing_ok=True)
