from datetime import datetime
import json
import os
import re
import subprocess
import time
from pathlib import Path
import provider_settings as site
import bank_transactions as bank
from portal_session import CONSENT, auth, download, open_page, run, wait


DATA_AUTH = 'BestSign möglich'
DOCUMENT_AUTH = 'BestSign möglich'
FYRST_DOCUMENT_AUTH = 'BestSign möglich'


def miles_statements():
    account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text(encoding='utf-8')))
                if a['name'] == site.MILES)
    suffix = account['number'][-4:]
    if not suffix.isdigit():
        raise ValueError('Missing Miles card suffix')
    lookup = r"""()=>{
      if(location.origin!=='https://banking.miles-and-more-kreditkarte.com')throw Error('origin')
      return [...document.querySelectorAll('[data-test=fileRow]')].filter(e=>
        e.innerText.includes('Umsatzabrechnung Miles & More Kreditkarte')&&e.innerText.includes(SUFFIX))
    }""".replace('SUFFIX', json.dumps(suffix))
    wait("document.querySelector('[data-test=fileRow]')")
    dates = run(r"""return await page.evaluate(()=> (LOOKUP)().map(e=>
        e.innerText.match(/\d{2}\.\d{2}\.\d{4}/)?.[0]))""".replace('LOOKUP', lookup))
    if not dates or len(dates) != len(set(dates)):
        raise ValueError('Missing or ambiguous Miles statements')
    targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
    for label in dates:
        day = datetime.strptime(label, '%d.%m.%Y').date()
        if targets is not None and targets.get(site.MILES) != day.isoformat()[:7]:
            continue
        name = f'{day} Deutsche Bank Kreditkartenabrechnung Miles & More.pdf'
        if Path(name).exists():
            pdf = Path(name).read_bytes()
            if not pdf.startswith(b'%PDF-') or b'%%EOF' not in pdf[-1024:]:
                raise ValueError('Invalid staged Miles statement')
            # Report a verified, reused download to the batch on a retry.
            os.utime(name)
            continue
        run("""await page.evaluate(()=> (LOOKUP)().find(e=>e.innerText.includes(DATE))
            .querySelector('[role=button]').click());return true""".replace('LOOKUP', lookup).replace('DATE', json.dumps(label)))
        wait(f"document.body.innerText.includes('{day}')&&[...document.querySelectorAll('canvas')].some(e=>e.offsetWidth)&&[...document.querySelectorAll('button[aria-label=Herunterladen]')].some(e=>e.offsetWidth&&!e.disabled)")
        try:
            download(name, """await page.evaluate(()=>[...document.querySelectorAll('button[aria-label=Herunterladen]')].find(e=>e.offsetWidth).click())""")
        finally:
            run("""await page.evaluate(()=>[...document.querySelectorAll('button[aria-label="Schließen"]')].find(e=>e.offsetWidth).click());return true""")
            wait("![...document.querySelectorAll('button[aria-label=Herunterladen]')].some(e=>e.offsetWidth)")


def fyrst_statements():
    targets = json.loads(os.environ['BANK_STATEMENT_TARGETS'])
    period = targets[site.FYRST]
    account, = (a for a in map(json.loads, bank.lines((bank.TARGET / bank.ACCOUNTS).read_text(encoding='utf-8')))
                if a['name'] == site.FYRST)
    iban = account['number']
    if not re.fullmatch(r'DE[0-9]{20}', iban):
        raise ValueError('Missing statement account')

    def validate(pdf):
        text = subprocess.check_output(site.BOT + [site.PDFTEXT, '-layout', '-', '-'], input=pdf,
                                       cwd='/var/tmp', timeout=20).decode()
        match = re.search(r'Kontoauszug vom \d{2}\.\d{2}\.\d{4} bis (\d{2}\.\d{2}\.\d{4})', text)
        if not match or iban not in re.sub(r'\s', '', text):
            raise ValueError('Unexpected statement account or document')
        day = datetime.strptime(match[1], '%d.%m.%Y').date()
        if day.isoformat()[:7] != period:
            raise ValueError('Unexpected statement period')
        return f'{day} Postbank FYRST Kontoauszug.pdf'

    wait("document.querySelector('[data-test=fileRow]')")
    clicked = run(r"""return await page.evaluate(period=>{
      if(location.origin!=='https://my.fyrst.de')throw Error('origin')
      const matches=[...document.querySelectorAll('[data-test=fileRow]')].filter(e=>{
        const text=e.innerText
        return /Kontoauszug/i.test(text)&&[...text.matchAll(/(\d{2})\.(\d{2})\.(\d{4})/g)]
          .some(m=>m[3]+'-'+m[2]===period)
      })
      if(matches.length>1)throw Error('Ambiguous statement')
      if(!matches.length)return false
      matches[0].querySelector('[role=button]').click()
      return true
    },PERIOD)""".replace('PERIOD', json.dumps(period)))
    if not clicked:
        return
    wait("document.querySelector('canvas')&&document.querySelector('button[aria-label=Herunterladen]:enabled')")
    download(None, """await page.evaluate(()=>document.querySelector('button[aria-label=Herunterladen]:enabled').click())""",
             validate=validate)
    run("""await page.evaluate(()=>document.querySelector('button[aria-label="Schließen"]').click());return true""")


def fyrst(*, scheduled=False):
    mailbox('https://my.fyrst.de', site.FYRST_LOGIN, 'user', 'password', fyrst_statements,
            site.documents_pause('FYRST') if scheduled else None)


def miles(*, scheduled=False):
    mailbox('https://banking.miles-and-more-kreditkarte.com', site.MILES_LOGIN,
            'FINTS_USER_ID', 'FINTS_PIN', miles_statements,
            site.documents_pause('Miles & More') if scheduled else None)


def mailbox(origin, login, username, password, collect, pause=None):
    """A scheduled read passes its pause marker. It stays if the portal does not confirm the login."""
    open_page(origin + '/')
    overview = "document.querySelector('[data-test=metaNavBarMenuMessagesMetaItem]')?.offsetWidth"

    def enter(field, key):
        site.batch_step('mailboxInput')
        # Without a stored choice the consent banner covers the field.
        wait(f'''(()=>{{
          const consent={CONSENT}
          if(consent){{consent.click();return false}}
          const input=document.querySelector('input[name={field}]')
          if(!input||input.disabled||!input.offsetWidth)return false
          input.scrollIntoView({{block:"center",behavior:"instant"}})
          const box=input.getBoundingClientRect()
          return document.elementFromPoint(box.x+box.width/2,box.y+box.height/2)===input
        }})()''')
        value = json.loads(login.read_text())[key]
        if pause:
            # The portal may send the request as soon as it knows the ID.
            pause.touch(mode=0o600)
        run(f"""if(await page.evaluate(()=>location.origin)!=={json.dumps(origin)})throw Error('origin')
          await page.fill('input[name={field}]',{json.dumps(value)})
          await page.press('Enter')
          return true""")

    asked = False

    def confirm(condition):
        nonlocal asked
        site.batch_step('bestSign')
        deadline = time.monotonic() + 210
        while time.monotonic() < deadline:
            try:
                state = run(f"return await page.evaluate(()=>({condition})?'ready':"
                            "/BestSign/i.test(document.body.innerText)?'approval':'')")
                if state == 'ready':
                    return
                if state and not asked:
                    asked = True
                    auth('approval-required')
            except RuntimeError:
                pass  # The page is navigating.
            time.sleep(1)
        raise RuntimeError('Portal login was not confirmed')

    wait(f"document.querySelector('input[name=oneid]')||{overview}")
    if run("return await page.evaluate(()=>!!document.querySelector('input[name=oneid]'))"):
        auth('login')
        enter('oneid', username)
        # The portal may ask for the password or send the BestSign request right after the ID.
        confirm(f"document.querySelector('input[name=password]')||{overview}")
        if run("return await page.evaluate(()=>!!document.querySelector('input[name=password]'))"):
            enter('password', password)
        confirm(overview)
        auth('login-confirmed')
        if pause and not asked:
            pause.unlink(missing_ok=True)
    else:
        auth('session')
    site.batch_step('documents')
    run("await page.evaluate(()=>document.querySelector('[data-test=metaNavBarMenuMessagesMetaItem]').click());return true")
    collect()
