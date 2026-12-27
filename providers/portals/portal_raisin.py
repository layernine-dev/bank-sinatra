from datetime import datetime
import json
import os
import re
import time
import provider_settings as site
from amazon import amount
from portal_session import SessionExpired, auth, PROMPT, REPLY, open_page, prompt, publish, run, submit, wait


DATA_AUTH = 'mTAN möglich'
DOCUMENT_AUTH = None


def raisin_data(data):
    rows = []
    day = None
    for cells in data['rows']:
        fields = '\n'.join(cells).splitlines()
        if len(fields) == 1 and re.search(r'\d\d\.\d\d\.\d{4}$', fields[0]):
            day = datetime.strptime(fields[0][-10:], '%d.%m.%Y').date()
        elif day:
            value = amount(fields[-1].replace('−', '-').replace('\u2060', ''))
            rows.append((day, ' · '.join(fields[:-1]), value))
    if not rows:
        raise ValueError('Raisin returned no readable transactions')
    publish(site.RAISIN, amount(data['total']), rows)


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


def decline_cookies():
    """Without a stored choice the banner covers the login form. Keep to the necessary cookies."""
    declined = run("""for(let i=0;i<10;i++){
      if(await page.evaluate(()=>{
        const button=document.querySelector('#usercentrics-cmp-ui')?.shadowRoot?.querySelector('button#deny')
        if(!button?.offsetWidth)return false
        button.click()
        return true
      }))return true
      await sleep(500)
    }
    return false""")
    if declined:
        wait("!document.querySelector('#usercentrics-cmp-ui')?.shadowRoot?.querySelector('button#deny')?.offsetWidth", 10)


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
      if(visible('#username')&&visible('#password'))return 'form'
      return 'unknown'
    }}"""
    try:
        wait(f"['dashboard','sms','form'].includes(({inspect})())", 45)
        initial = run(f"return await page.evaluate({inspect})")
        if initial == 'dashboard':
            auth('session')
        elif session_only:
            raise SessionExpired
        if initial == 'form':
            auth('login')
            decline_cookies()
            if scheduled:
                site.STATE.with_name('raisin-session').unlink(missing_ok=True)
            submit(origin, """await page.fill('#username',$user);await page.fill('#password',$password)
              await page.evaluate(()=>{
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
                site.batch_step({'form':'loginUnchanged','captcha':'captcha','redirect':'redirect'}.get(state,'raisinLogin'))
                raise
        state = run(f"return await page.evaluate({inspect})")
        if state == 'rejected':
            site.batch_step('rejected')
            raise RuntimeError('Portal reported a login error')
        if state == 'sms':
            if session_only:
                raise SessionExpired
            if scheduled:
                site.STATE.with_name('raisin-session').unlink(missing_ok=True)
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
        if not session_only:
            site.STATE.with_name('raisin-session').touch(mode=0o600)
            auth('dashboard-confirmed')
        site.batch_step('transactions')
        run("""await page.evaluate(()=>{
          if(location.origin!=='https://www.raisin.com')throw Error('origin')
          document.querySelector('a[href*="account-transactions"]').click()
        });return true""")
        # A separate pending section can load first. Only the booked section
        # may feed publish(), which marks every transaction as booked.
        booked = r"""()=>{
          const tables=[...document.querySelectorAll('table')].filter(table=>{
            if(!table.offsetWidth||!table.querySelector('tbody td'))return false
            for(let section=table.parentElement;section;section=section.parentElement){
              const text=section.innerText
              if(/vorgemerkte\s+Umsätze/i.test(text))return false
              if(/gebuchte\s+Umsätze/i.test(text))return true
            }
            return false
          })
          return tables.length===1?tables[0]:null
        }"""
        wait(f"location.pathname==='/de-de/account-transactions/'&&({booked})()")
        raisin_data(run("return await page.evaluate(()=>{const table=(" + booked + r""")()
 if(location.origin!=='https://www.raisin.com'||location.pathname!=='/de-de/account-transactions/')throw Error('origin')
 const rows=[...table.querySelectorAll('tbody tr')].filter(e=>e.offsetWidth).map(e=>[...e.cells].map(c=>c.innerText.trim()))
 return {total:document.body.innerText.split('Raisin-Konto:')[1].trim().split('\n')[0],rows}
})"""))
    finally:
        if not session_only:
            PROMPT.unlink(missing_ok=True)
            REPLY.unlink(missing_ok=True)
