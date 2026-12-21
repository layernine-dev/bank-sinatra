from datetime import datetime
import json
import os
from pathlib import Path
import provider_settings as site
import bank_transactions as bank
from portal_session import download, open_page, run, wait


DATA_AUTH = 'BestSign möglich'
DOCUMENT_AUTH = 'BestSign separat'


def miles_statements():
    account, = (a for a in map(json.loads, (bank.TARGET / bank.ACCOUNTS).read_text().splitlines())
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


def miles():
    origin = 'https://banking.miles-and-more-kreditkarte.com'
    open_page(origin + '/')
    overview = "document.querySelector('[data-test=metaNavBarMenuMessagesMetaItem]')?.offsetWidth"

    def enter(field, key):
        value = json.loads(site.MILES_LOGIN.read_text())[key]
        run(f"""if(await page.evaluate(()=>location.origin)!=={json.dumps(origin)})throw Error('origin')
          await page.fill('input[name={field}]',{json.dumps(value)})
          await page.press('Enter')
          return true""")

    try:
        wait(f"document.querySelector('input[name=oneid]')||{overview}")
        if run("return await page.evaluate(()=>!!document.querySelector('input[name=oneid]'))"):
            enter('oneid', 'FINTS_USER_ID')
            wait(f"document.querySelector('input[name=password]')||{overview}")
            if run("return await page.evaluate(()=>!!document.querySelector('input[name=password]'))"):
                enter('password', 'FINTS_PIN')
        site.batch_step('bestSign')
        wait(overview, 210)
        site.batch_step('documents')
        run("await page.evaluate(()=>document.querySelector('[data-test=metaNavBarMenuMessagesMetaItem]').click());return true")
        miles_statements()
    finally:
        if run("return await page.evaluate(()=>!!document.querySelector('[data-test=metaNavBarMenuLogout]')?.offsetWidth)"):
            run("await page.evaluate(()=>document.querySelector('[data-test=metaNavBarMenuLogout]').click());return true")
            wait("location.hash.startsWith('#/login')||document.querySelector('input[name=oneid]')")
