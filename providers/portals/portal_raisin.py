from datetime import date, timedelta
import json
import os
import re
import time
import provider_settings as site
import portal_session as session
from amazon import exact
from portal_session import SessionExpired, accept_cookies, auth, PROMPT, REPLY, open_page, prompt, publish, run, submit, wait


DATA_AUTH = 'mTAN möglich'
DOCUMENT_AUTH = None


def raisin_data():
    """Balance and booked transactions of the last 90 days from the service that the portal itself uses."""
    data = run("""return await page.evaluate(async since=>{
      if(location.origin!=='https://www.raisin.com')throw Error('origin')
      const token=JSON.parse(localStorage.auth_token).access_token
      const claims=JSON.parse(atob(token.split('.')[1].replace(/-/g,'+').replace(/_/g,'/')))
      const load=async path=>{
        const r=await fetch('https://api2.weltsparen.de/tams/v1/accounts'+path,
          {headers:{Authorization:'Bearer '+token},signal:AbortSignal.timeout(15000)})
        if(!r.ok)throw Error('Account service unavailable')
        return r.json()
      }
      const accounts=await load('?'+new URLSearchParams({filter:`customerId eq ${claims.bac_number} & type eq TA_INTERNAL`}))
      if(accounts.length!==1)throw Error('Ambiguous account')
      const path='/'+accounts[0].id,account=await load(path+'?embed=balance'),rows=[]
      for(let offset=0;;offset+=100){
        const page=await load(`${path}/transactions?offset=${offset}&limit=100&date_from=${since}`)
        rows.push(...page)
        if(page.length<100)break
        if(offset>=2000)throw Error('Incomplete transactions')
      }
      return {currency:account.currencyCode,balance:account.balance.current,
        rows:rows.map(r=>[r.status,r.currencyCode,r.bookingDate,r.counterpartyName,r.referenceText,r.amount])}
    },""" + json.dumps((date.today() - timedelta(days=90)).isoformat()) + ")")
    if not data['rows'] or data['currency'] != 'EUR' or any(r[1] != 'EUR' for r in data['rows']):
        raise ValueError('Raisin returned no readable transactions')
    # publish() marks every transaction as booked.
    publish(site.RAISIN, exact(data['balance']),
            [(date.fromisoformat(day[:10]), ' · '.join(filter(None, (name, text))), exact(value))
             for status, _, day, name, text, value in data['rows'] if status == 'BOOKED'])


def mtan():
    REPLY.unlink(missing_ok=True)
    prompt('Raisin · Gib den 6-stelligen Code aus der SMS ein.')
    challenge = json.loads(PROMPT.read_bytes())
    while time.time() < challenge['expires']:
        if REPLY.exists():
            with os.fdopen(os.open(REPLY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
                REPLY.unlink()
                answer = json.loads(f.read(256))
            if answer['nonce'] == challenge['nonce'] and re.fullmatch('[0-9]{6}', answer['code']):
                return answer['code']
        time.sleep(1)
    raise RuntimeError('Raisin approval expired')


def raisin(*, session_only=False, scheduled=False):
    origin = 'https://www.raisin.com'
    site.batch_step('openPortal')
    open_page(origin + '/de-de/login/')
    site.batch_step('raisinForm')
    otp = ('input#otp-code, #otp-code input, input[autocomplete=one-time-code], '
           'input[name=otp], input[name=otpCode], input[name=mtan], input[name=tan], '
           'input[id*=otp i], input[name*=verificationCode i]')
    # Only export fixed state names. Never return page text, input contents or URLs.
    inspect = f"""()=>{{
      if(location.origin!=={json.dumps(origin)})return 'redirect'
      const visible=s=>[...document.querySelectorAll(s)].some(e=>e.offsetWidth&&e.offsetHeight)
      if(document.querySelector('#trigger-customerPrivateMenu')||visible('[aria-label="Open customer menu"]'))return 'dashboard'
      if(visible('{otp}'))return 'sms'
      if([...document.querySelectorAll('form [role=alert],.invalid-feedback')].some(e=>e.offsetWidth&&e.innerText.trim()))return 'rejected'
      if(visible('iframe[src*=captcha]'))return 'captcha'
      if(visible('#username')&&visible('#password')){{
        // The page shows its form for a moment while it renews a session it still holds.
        const held=JSON.parse(localStorage.auth_token||'null')?.refresh_token?.split('.')[1]
        return held&&JSON.parse(atob(held.replace(/-/g,'+').replace(/_/g,'/'))).exp>Date.now()/1000?'renewing':'form'
      }}
      return 'unknown'
    }}"""
    try:
        try:
            wait(f"['dashboard','sms','form'].includes(({inspect})())", 45)
        except RuntimeError:
            if run(f"return await page.evaluate({inspect})") != 'renewing':
                raise
        initial = run(f"return await page.evaluate({inspect})").replace('renewing', 'form')
        if initial == 'dashboard':
            auth('session')
        elif session_only and initial != 'sms':
            raise SessionExpired
        if initial == 'form':
            auth('login')
            accept_cookies()
            submit(origin, "await page.fill('#username',$user);await page.fill('#password',$password)")
            session.pending_login().touch(mode=0o600)
            submit(origin, """await page.evaluate(()=>{
                const field=document.querySelector('#password')
                const form=field.form
                const button=form?.querySelector('button[type=submit],input[type=submit]')
                if(button&&!button.disabled)button.click()
                else if(form)form.requestSubmit()
                else throw Error('Login form unavailable')
              })""")
            site.batch_step('raisinLogin')
            try:
                wait(f"['dashboard','sms','rejected'].includes(({inspect})())", 90)
            except RuntimeError:
                state = run(f"return await page.evaluate({inspect})")
                site.batch_step({'form':'loginUnchanged','renewing':'loginUnchanged','captcha':'captcha','redirect':'redirect'}.get(state,'raisinLogin'))
                raise
        state = run(f"return await page.evaluate({inspect})")
        if state == 'rejected':
            session.require_owner()
            site.batch_step('rejected')
            raise RuntimeError('Portal reported a login error')
        if state == 'sms':
            session.require_owner()
            if session_only:
                raise SessionExpired
            auth('sms-required')
            site.batch_step('sms')
            code = mtan()
            PROMPT.unlink(missing_ok=True)
            count = run(f"return await page.evaluate(()=>document.querySelectorAll('{otp}').length)")
            if count == 1:
                submit(origin, f"await page.fill('{otp}',{json.dumps(code)});await page.press('Enter')")
            elif count == 6:
                submit(origin, f"""await page.evaluate(()=>document.querySelector('{otp}').focus())
                    for(const digit of {json.dumps(code)}){{
                      if(!await page.evaluate(()=>location.origin==='{origin}'&&document.activeElement.matches('{otp}')))throw Error('SMS field lost focus')
                      await page.press(digit)
                    }}""")
            else:
                raise RuntimeError('Ambiguous SMS fields')
            site.batch_step('afterSms')
        wait(f"location.origin==='{origin}'&&document.querySelector('#trigger-customerPrivateMenu')", 60)
        session.confirmed_login()
        if not session_only:
            auth('dashboard-confirmed')
        site.batch_step('transactions')
        # The page renews a stored token that has run out.
        wait("""(()=>{
          const token=JSON.parse(localStorage.auth_token||'null')?.access_token
          return token&&JSON.parse(atob(token.split('.')[1].replace(/-/g,'+').replace(/_/g,'/'))).exp>Date.now()/1000+60
        })()""")
        raisin_data()
    finally:
        if not session_only:
            PROMPT.unlink(missing_ok=True)
            REPLY.unlink(missing_ok=True)
