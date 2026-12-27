import base64
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import subprocess
import provider_settings as site
import portal_session as session
import bank_transactions as bank
from portal_session import SessionExpired, auth, BOT, command, open_page, run, save_positions, select, tabs, wait


DATA_AUTH = 'App'
DOCUMENT_AUTH = 'App'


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
        detail = """[...document.querySelectorAll('.list-row__title')].some(
          e=>e.offsetWidth&&e.innerText.trim()==='Shares')"""
        back = """document.querySelector('[aria-label=Back]')?.offsetWidth"""
        wait(f"!({detail})&&document.querySelector({json.dumps(selector)})?.offsetWidth")
        run(f"await sleep(600);await page.click({json.dumps(selector)});return true")
        try:
            wait(detail)
        except RuntimeError:
            # Retry a missed click only on the original list, never on a detail screen.
            retried = run(f"""return await page.evaluate(()=>{{
              if(location.origin!=='https://app.traderepublic.com'||({detail})||({back}))return false
              const rows=[...document.querySelectorAll({json.dumps(selector)})].filter(e=>e.offsetWidth)
              if(rows.length!==1)return false
              rows[0].click()
              return true
            }})""")
            if retried:
                print('Portfolio navigation retried from list', flush=True)
            wait(detail)
        shares = run("""return await page.evaluate(()=>{
          const rows=[...document.querySelectorAll('.list-row')].filter(e=>e.offsetWidth&&
            e.querySelector('.list-row__title')?.innerText.trim()==='Shares')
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
        wait(back)
        run("await page.click('[aria-label=Back]');return true")
        wait(f"!({detail})")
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


def tr(*, session_only=False, scheduled=False):
    origin = 'https://app.traderepublic.com'
    site.batch_step('openPortal')
    tab = open_page(origin + '/login')
    creds = {} if session_only else json.loads(site.TR_LOGIN.read_text())
    if not (scheduled or session_only) and not re.fullmatch(r'\+49\d+', creds['phone']):
        raise ValueError('Expected German phone number')
    # An existing profile can resume directly or require only the PIN.
    phone = 'input[name=username],input[autocomplete=tel],input[autocomplete=tel-national]'
    pin = 'input[type=password],input[autocomplete=current-password]'
    profile = '.appProfileButton'
    challenge = r"""document.querySelector('input[autocomplete=one-time-code]')?.offsetWidth||
          /(?:confirm|approve|verify|bestätig)[^\n]{0,100}\b(?:app|device|gerät)\b/i.test(document.body.innerText)"""

    def login_state(allowed, timeout):
        inspect = f"""()=>{{
          if(location.origin!=={json.dumps(origin)})return null
          return {json.dumps(allowed)}.find(s=>[...document.querySelectorAll(s)].some(
            e=>e.offsetWidth&&e.offsetHeight&&!e.disabled))||(({challenge})?'approval':null)
        }}"""
        wait(f"({inspect})()", timeout)
        state = run(f"return await page.evaluate({inspect})")
        if state == 'approval':
            session.require_owner()
            if session_only:
                raise SessionExpired
            auth('approval-required')
            site.batch_step('approval')
            wait("location.origin==='https://app.traderepublic.com'&&document.querySelector('.appProfileButton')", 180)
            return profile
        if not state:
            raise RuntimeError('Unexpected login transition')
        return state

    for stage, selector, value in [('phone', phone, creds.get('phone', '')[3:]), ('pin', pin, creds.get('pin'))]:
        site.batch_step(stage)
        current = login_state([profile, phone, pin] if stage == 'phone' else [profile, pin], 45)
        if current == profile:
            auth('session' if stage == 'phone' else 'login-confirmed')
            break
        if session_only or (scheduled and current == phone):
            raise SessionExpired
        if stage == 'phone' and current == pin:
            continue
        if current != selector:
            raise RuntimeError('Unexpected login transition')
        auth(stage)
        visible = f"""()=>location.origin==={json.dumps(origin)}&&
          [...document.querySelectorAll({json.dumps(selector)})].some(e=>e.offsetWidth&&e.offsetHeight&&!e.disabled)"""
        # The last PIN digit may submit the form before Enter returns.
        if stage == 'pin':
            session.pending_login().touch(mode=0o600)
        try:
            run(f"""if(!await page.evaluate({visible}))throw Error('Login changed')
                await page.fill({json.dumps(selector)},{json.dumps(value)})
                return true""")
        except session.BrowserCommandError as error:
            if stage == 'pin' and error.code in ('covered', 'not_found'):
                session.pending_login().unlink(missing_ok=True)
            raise
        run(f"""if(await page.evaluate({visible}))await page.press('Enter')
            return true""")
    else:
        auth('waiting-for-profile')
        # A delay alone is not evidence that the bank requested approval.
        login_state([profile], 180)
    session.confirmed_login()
    if not session_only:
        auth('profile-confirmed')
    site.batch_step('portfolio')
    wait("document.querySelector('button[aria-label=Wealth]')?.offsetWidth")
    run("await sleep(700);await page.click('button[aria-label=Wealth]');return true")
    snapshot = portfolio()
    save_positions('positions.json', snapshot)
    if site.TR_CASH:
        bank.install(None)
    if session_only or scheduled:
        return
    day = date.today()
    targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
    reports = [('wealth', 'Net Worth', 'Vermögensübersicht', site.TR_ACCOUNT),
               ('cash', 'Account statements', 'Kontoauszug', site.TR_CASH)]
    if targets is not None:
        reports = [report for report in reports if report[3] in targets]
    if not reports:
        return
    command('tab', tab)
    run("await page.press('Escape');await sleep(650);return true")
    for step, control, label, name in reports:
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
