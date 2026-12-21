import base64
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import subprocess
import provider_settings as site
import bank_transactions as bank
from portal_session import BOT, command, open_page, run, save_positions, select, tabs, wait


DATA_AUTH = '2FA · App'
DOCUMENT_AUTH = 'Gemeinsame App-Freigabe'


def tr_snapshot(wealth, cash, day):
    def number(value):
        return Decimal(value.replace('.', '').replace(',', '.'))

    if day.strftime('%d.%m.%Y') not in wealth or 'KONTOÜBERSICHT' not in cash:
        raise ValueError('Missing statement date or summary')
    balance = re.search(r'Cashkonto\s+([\d.,]+) EUR', wealth)
    closing = re.search(r'Cashkonto[^\n]*\s([\d.,]+) €\s*$', cash, re.M)
    if not balance or not closing or number(balance[1]) != number(closing[1]):
        raise ValueError('Statement cash balances disagree')
    rows = re.findall(r'^\s*([\d.,]+) Stk\.\s+(.+?)\s+([\d.,]+)\s+([\d.,]+)\s*\n'
                      r'(?=(?:[^\n]*\n)?[^\n]*?(\d\d\.\d\d\.\d{4}))(?:[^\n]*\n)?\s*ISIN: ([A-Z]{2}[A-Z0-9]{9}\d)', wealth, re.M)
    positions = [dict(isin=isin, name=name, quantity=str(number(quantity)), price=str(number(price)),
                      currency='EUR', value=str(number(value)), value_currency='EUR',
                      quote_date=datetime.strptime(quoted, '%d.%m.%Y').date().isoformat())
                 for quantity, name, price, value, quoted, isin in rows]
    total = re.search(r'ANZAHL POSITIONEN:\s*(\d+)\s+([\d.,]+) EUR', wealth)
    if (not positions or not total or len(positions) != int(total[1])
            or len({r['isin'] for r in positions}) != len(positions)
            or sum(Decimal(r['value']) for r in positions) != number(total[2])):
        raise ValueError('Incomplete portfolio statement')
    return dict(account=site.TR_ACCOUNT, source='Trade Republic', as_of=datetime.now(timezone.utc).isoformat(),
                positions=positions, cash_eur=str(number(balance[1])))


def tr_statement(tab, label):
    wait(f"[...document.querySelectorAll('body *')].some(e=>e.offsetWidth&&e.innerText?.trim()==={json.dumps(label)})")
    tr_click(label)
    create = """()=>{
      if(location.origin!=='https://app.traderepublic.com')return null
      const matches=[...document.querySelectorAll('button:enabled,[role=button]')].filter(e=>
        e.offsetWidth&&e.offsetHeight&&e.getAttribute('aria-disabled')!=='true'&&
        ['Create','Erstellen'].includes(e.getAttribute('aria-label')||e.innerText?.trim()))
      return matches.length===1?matches[0]:null
    }"""
    wait(f"({create})()", 60)
    previous = tabs()
    run(f"await page.evaluate(()=>({create})().click());return true")
    select(previous, 'https://api.traderepublic.com')
    try:
        wait("document.contentType==='application/pdf'")
        pdf = base64.b64decode(run("""return await page.evaluate(async()=>{
          if(location.origin!=='https://api.traderepublic.com')throw Error('origin')
          const r=await fetch(location.href,{credentials:'include'})
          if(!r.ok||!r.headers.get('content-type')?.includes('application/pdf'))throw Error('Statement unavailable')
          const buf=new Uint8Array(await r.arrayBuffer())
          let text='';for(let i=0;i<buf.length;i+=16384)text+=String.fromCharCode(...buf.subarray(i,i+16384))
          return btoa(text)
        })"""), validate=True)
        if not pdf.startswith(b'%PDF-'):
            raise ValueError('Invalid Trade Republic statement')
        text = subprocess.check_output(BOT + [site.PDFTEXT, '-layout', '-', '-'], input=pdf,
                                       stderr=subprocess.DEVNULL, cwd='/var/tmp', timeout=30).decode()
        return pdf, text
    finally:
        command('cdp', 'Page.close')
        command('tab', tab)
        run("await page.evaluate(()=>document.querySelector('[aria-label=Back]').click());return true")


def tr_click(label):
    run("""await page.evaluate(label=>{
      if(location.origin!=='https://app.traderepublic.com')throw Error('origin')
      const target=[...document.querySelectorAll('body *')].filter(e=>e.offsetWidth&&e.innerText?.trim()===label).at(-1)
      if(!target)throw Error('Missing control')
      target.click()
    },LABEL);return true""".replace('LABEL', json.dumps(label)))


def tr():
    origin = 'https://app.traderepublic.com'
    site.batch_step('openPortal')
    tab = open_page(origin + '/login')
    creds = json.loads(site.TR_LOGIN.read_text())
    if not re.fullmatch(r'\+49\d+', creds['phone']):
        raise ValueError('Expected German phone number')
    # A previous interrupted logout can leave a signed-in tab or a PIN-only login.
    phone = 'input[name=username],input[autocomplete=tel],input[autocomplete=tel-national]'
    pin = 'input[type=password],input[autocomplete=current-password]'
    profile = '.appProfileButton'
    for stage, selector, value in [('phone', phone, creds['phone'][3:]), ('pin', pin, creds['pin'])]:
        site.batch_step(stage)
        allowed = [profile] + ([phone] if stage == 'phone' else []) + [pin]
        visible = f"""()=>location.origin==={json.dumps(origin)}&&{json.dumps(allowed)}.find(
          s=>[...document.querySelectorAll(s)].some(e=>e.offsetWidth&&e.offsetHeight&&!e.disabled))"""
        wait(f"({visible})()", 45)
        current = run(f"return await page.evaluate({visible})")
        if current == profile:
            break
        if stage == 'phone' and current == pin:
            continue
        if current != selector:
            raise RuntimeError('Unexpected login transition')
        run(f"""if(await page.evaluate({visible})!=={json.dumps(selector)})throw Error('Login changed')
            await page.fill({json.dumps(selector)},{json.dumps(value)})
            await page.press('Enter')
            return true""")
    else:
        site.batch_step('approval')
        wait("document.querySelector('.appProfileButton')", 180)
    site.batch_step('statementMenu')
    try:
        day = date.today()
        run("await page.click('.appProfileButton');return true")
        wait("document.body.innerText.includes('Statements')")
        tr_click('Statements')
        site.batch_step('wealth')
        wealth, summary = tr_statement(tab, 'Net Worth')
        site.batch_step('cash')
        cash, statement = tr_statement(tab, 'Account statements')
        site.batch_step('validate')
        snapshot = tr_snapshot(summary, statement, day)
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        for label, pdf, name in [('Vermögensübersicht', wealth, site.TR_ACCOUNT), ('Kontoauszug', cash, site.TR_CASH)]:
            if targets is not None and name not in targets:
                continue
            target = Path(f'{day} Trade Republic {label}.pdf')
            if target.exists() and target.read_bytes() != pdf:
                raise ValueError('Conflicting staged Trade Republic statement')
            bank.write(target, pdf, 0o600)
        save_positions('positions.json', snapshot)
        site.batch_step('logout')
    finally:
        command('tab', tab)
        for _ in range(4):
            if run("""return await page.evaluate(()=>{
              const visible=el=>el.offsetWidth&&el.offsetHeight
              if([...document.querySelectorAll('body *')].some(e=>visible(e)&&e.innerText?.trim()==='Settings'))return true
              const back=[...document.querySelectorAll('[aria-label=Back]')].find(visible)
              ;(back||document.querySelector('.appProfileButton'))?.click()
              return false
            })"""):
                break
            run("await sleep(600);return true")
        wait("document.body.innerText.includes('Settings')")
        tr_click('Settings')
        wait("document.body.innerText.includes('Log out')")
        tr_click('Log out')
        wait("location.pathname==='/login'")
    if site.TR_CASH:
        bank.install(None)
