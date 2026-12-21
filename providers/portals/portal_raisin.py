from datetime import datetime
import json
import os
import re
import time
import provider_settings as site
from amazon import amount
from portal_session import PROMPT, REPLY, open_page, prompt, publish, run, submit, wait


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


def raisin():
    origin = 'https://www.raisin.com'
    open_page(origin + '/de-de/login/')
    wait("document.querySelector('#username')")
    submit(origin, "await page.fill('#username',$user);await page.fill('#password',$password);await page.press('Enter')")
    try:
        otp = 'input#otp-code, input[autocomplete=one-time-code]'
        wait(f"document.querySelector('{otp}')||location.pathname.startsWith('/de-de/dashboard')", 60)
        if run(f"return await page.evaluate(()=>location.origin==='{origin}'&&!!document.querySelector('{otp}'))"):
            code = mtan()
            PROMPT.unlink(missing_ok=True)
            submit(origin, f"await page.fill('{otp}',{json.dumps(code)});await page.press('Enter')")
        wait("location.pathname.startsWith('/de-de/dashboard')&&document.body.innerText.includes('Mein Raisin-Konto')", 60)
        run("""await page.evaluate(()=>document.querySelector('#trigger-customerPrivateMenu').click());await sleep(600)
          await page.evaluate(()=>document.querySelector('a[href*="account-transactions"]').click());return true""")
        wait("location.pathname==='/de-de/account-transactions/'&&document.querySelector('tr td')")
        raisin_data(run(r"""return await page.evaluate(()=>{
 if(location.origin!=='https://www.raisin.com'||location.pathname!=='/de-de/account-transactions/')throw Error('origin')
 const rows=[...document.querySelectorAll('tr')].filter(e=>e.offsetWidth).map(e=>[...e.cells].map(c=>c.innerText.trim()))
 return {total:document.body.innerText.split('Raisin-Konto:')[1].trim().split('\n')[0],rows}
})"""))
    finally:
        PROMPT.unlink(missing_ok=True)
        REPLY.unlink(missing_ok=True)
        run("""await page.evaluate(()=>document.querySelector('#trigger-customerPrivateMenu')?.click());await sleep(600)
          await page.evaluate(()=>[...document.querySelectorAll('a,button')].find(e=>e.textContent.trim()==='Abmelden')?.click())
          return true""")
        wait("location.pathname==='/de-de/login/'")
