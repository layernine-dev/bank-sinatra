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


def portfolio():
    def number(text):
        if not re.fullmatch(r'\d+(?:,\d{3})*(?:\.\d+)?', text):
            raise ValueError('Unexpected portfolio number')
        return Decimal(text.replace(',', ''))

    def listing():
        wait("document.querySelector('.portfolioPositionListItem')?.offsetWidth")
        return run("""return await page.evaluate(()=>{
          if(location.origin!=='https://app.traderepublic.com')throw Error('origin')
          const rows=[...document.querySelectorAll('.portfolioPositionListItem')].filter(e=>e.offsetWidth)
          return {total:document.querySelector('.portfolioHeader__valueSection .typography').innerText.trim(),
            rows:rows.map(e=>[e.closest('[data-value]').dataset.value,e.querySelector('.list-item__title').innerText,
              e.querySelector('.list-item__subtitle').innerText])}
        })""")

    first = listing()
    positions = []
    for key, name, value in first['rows']:
        if not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d-brokerage', key) or not value.startswith('€'):
            raise ValueError('Unsupported portfolio entry')
        selector = f'[data-value="{key}"] .portfolioPositionListItem'
        run(f"await sleep(600);await page.click({json.dumps(selector)});return true")
        try:
            wait("[...document.querySelectorAll('.list-row__title')].some(e=>e.innerText==='Shares')")
            shares = run("""return await page.evaluate(()=>{
              const rows=[...document.querySelectorAll('.list-row')].filter(e=>e.offsetWidth&&
                e.querySelector('.list-row__title')?.innerText==='Shares')
              if(rows.length!==1)throw Error('Ambiguous position')
              return rows[0].innerText.split('\\n').at(-1).trim()
            })""")
            quantity = number(shares)
            amount = number(value[1:])
            if quantity <= 0:
                raise ValueError('Missing share quantity')
            positions.append(dict(isin=key[:12], name=name, quantity=str(quantity),
                                  price=str(amount / quantity), currency='EUR', value=str(amount),
                                  value_currency='EUR', quote_date=date.today().isoformat()))
        finally:
            run("await sleep(500);await page.click('[aria-label=Back]');return true")
        if [r[0] for r in listing()['rows']] != [r[0] for r in first['rows']]:
            raise ValueError('Portfolio changed during read')
    if (not positions or len({r['isin'] for r in positions}) != len(positions)
            or not first['total'].startswith('€')
            or abs(sum(Decimal(r['value']) for r in positions) - number(first['total'][1:])) > Decimal('.01')):
        raise ValueError('Incomplete portfolio')
    return dict(account=site.TR_ACCOUNT, source='Trade Republic', as_of=datetime.now(timezone.utc).isoformat(),
                positions=positions)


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
    run("await sleep(700);await page.click('button[aria-label=Create]');return true")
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
        run("await page.click('[aria-label=Back]');await sleep(700);return true")


def tr_click(label):
    wait(f"""[...document.querySelectorAll('body *')].some(e=>{{
      if(!e.offsetWidth||e.innerText?.trim()!=={json.dumps(label)})return false
      const r=e.getBoundingClientRect()
      return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
    }})""")
    run(f"""await sleep(600);if(await page.evaluate(()=>location.origin)!=='https://app.traderepublic.com')throw Error('origin')
        await page.click({json.dumps('text=' + label)})
        return true""")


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
    try:
        site.batch_step('portfolio')
        wait("document.querySelector('button[aria-label=Wealth]')?.offsetWidth")
        run("await sleep(700);await page.click('button[aria-label=Wealth]');return true")
        snapshot = portfolio()
        save_positions('positions.json', snapshot)
        if site.TR_CASH:
            bank.install(None)
        run("await page.press('Escape');await sleep(650);return true")
        day = date.today()
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        reports = [('wealth', 'Net Worth', 'Vermögensübersicht', site.TR_ACCOUNT),
                   ('cash', 'Account statements', 'Kontoauszug', site.TR_CASH)]
        for step, control, label, name in reports:
            if targets is not None and name not in targets:
                continue
            if not run("return await page.evaluate(()=>document.body.innerText.includes('Net Worth'))"):
                site.batch_step('statementMenu')
                run("await page.click('.appProfileButton');return true")
                tr_click('Statements')
            site.batch_step(step)
            pdf, text = tr_statement(tab, control)
            if ((step == 'wealth' and day.strftime('%d.%m.%Y') not in text)
                    or (step == 'cash' and 'KONTOÜBERSICHT' not in text)):
                raise ValueError('Unexpected statement')
            target = Path(f'{day} Trade Republic {label}.pdf')
            if target.exists() and target.read_bytes() != pdf:
                raise ValueError('Conflicting staged Trade Republic statement')
            bank.write(target, pdf, 0o600)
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
