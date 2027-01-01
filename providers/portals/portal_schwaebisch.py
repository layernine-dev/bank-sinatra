import json
import os
import re
from datetime import date, datetime
import time
import provider_settings as site
from amazon import amount
from portal_session import PortalMaintenance, auth, command, download, login_marker, open_page, publish, run, select, sign_in, submit, tabs, wait
from statement_batch import scheduled_delivery, scheduled_targets


HALL = 'https://www.schwaebisch-hall.de'
AUTH = 'https://login.schwaebisch-hall.de'


DATA_AUTH = 'OTP automatisch'
DOCUMENT_AUTH = 'Gemeinsamer Login'


def hall_data(data):
    year, total = data['header'][:4], data['header'][4:].strip()
    if int(year) != date.today().year:
        raise ValueError('Unexpected statement year')
    rows = []
    month = None
    for fields in data['rows']:
        if len(fields) == 4:
            month = 'JAN FEB MRZ APR MAI JUN JUL AUG SEP OKT NOV DEZ'.split().index(fields[0].upper()) + 1
        day, name, value = fields[-3:]
        rows.append((date(int(year), month, int(day)), name, amount(value.replace(' ', ''))))
    publish(site.HALL, amount(total.replace(' ', '')), rows)


MONTHS = 'Januar Februar März April Mai Juni Juli August September Oktober November Dezember'.split()


def maintenance_end(text):
    """Last day of an announced login outage, or None. Other dated notices on the page do not count."""
    days = []
    for day, month, year in re.findall(
            r'dieser Service\b[^\n]{0,60}?\bbis (\d{1,2})\. ?(\d{1,2}\.|[A-Zä-ü][a-zä-ü]+ )(\d{4})[^\n]{0,30}?nicht zur Verfügung',
            text.replace('\xa0', ' ')):
        name = month.strip(' .')
        if name.isdigit() or name in MONTHS:
            days.append(date(int(year), int(name) if name.isdigit() else MONTHS.index(name) + 1, int(day)))
    return max(days, default=None)


def hall(*, documents=True):
    main = open_page(HALL + '/meinkonto/login-mein-konto.html')
    overview = "document.querySelector('.cmp-contract-list__details')"
    try:
        wait(f"({overview})||document.querySelector('button[id^=submit_azure_button]')")
    except RuntimeError:
        # During maintenance the page replaces the login button with a notice.
        end = maintenance_end(run('return await page.evaluate(()=>document.body.innerText)'))
        if end and end >= date.today():
            raise PortalMaintenance(end.isoformat()) from None
        raise
    if run(f"return await page.evaluate(()=>!!({overview}))"):
        auth('session')
    else:
        before = tabs()
        run("await page.click('button[id^=submit_azure_button]');return true")
        popup = select(before, AUTH)
        for _ in range(25):
            if popup not in tabs():
                auth('session')
                break
            try:
                form = run("return await page.evaluate(()=>!!document.querySelector('#signInName'))")
            except RuntimeError:
                time.sleep(1)
                continue
            if form:
                auth('login')
                sign_in(AUTH, "await page.fill('#signInName',$user);await page.fill('#password',$password)", '#next')
                break
            time.sleep(1)
        for _ in range(25):
            if popup not in tabs():
                break
            try:
                code = run("""return await page.evaluate(()=>!!document.querySelector('input[autocomplete=one-time-code],#otpCode'))""")
            except RuntimeError:
                code = False  # A completed sign-in closes the popup.
            if code:
                auth('automatic-otp')
                submit(AUTH, """await page.fill('input[autocomplete=one-time-code],#otpCode',$otp);await page.press('Enter')""")
                break
            time.sleep(1)
    command('tab', main)
    try:
        wait(overview)
    except RuntimeError:
        # The authentication popup can finish without updating its opener.
        # Reopen the landing page once without resubmitting credentials.
        main = open_page(HALL + '/meinkonto/login-mein-konto.html')
        wait(overview)
        auth('session-recovered')
    login_marker().unlink(missing_ok=True)
    run("await page.click('.cmp-contract-list__details');return true")
    wait("document.querySelector('td.month')")
    hall_data(run("""return await page.evaluate(()=>{
 const tables=[...document.querySelectorAll('table')].filter(e=>e.offsetWidth&&e.querySelector('td.month'))
 if(tables.length!==1||location.pathname!='/mein-konto/vertraege.html')throw Error('Ambiguous contract')
 const t=tables[0]
 return {header:t.parentElement.previousElementSibling.innerText.trim(),rows:[...t.rows].map(r=>[...r.cells].map(c=>c.innerText.trim()))}
})"""))
    if documents:
        hall_statement()
    elif missing := scheduled_targets('Schwäbisch Hall'):
        with scheduled_delivery('Schwäbisch Hall', missing):
            hall_statement()


def hall_statement():
    run("await page.evaluate(()=>document.querySelector('.js-mailbox').click());return true")
    wait("document.querySelector('.messages-list a')")
    info = run(r"""return await page.evaluate(()=>{
      const link=[...document.querySelectorAll('.messages-list a')].find(x=>x.innerText.includes('Jahreskontoauszug'))
      if(!link)return null
      const text=link.innerText
      link.click()
      return text
    })""")
    if not info:
        if os.getenv('BANK_STATEMENT_TARGETS'):
            return
        raise ValueError('Missing annual statement')
    day = datetime.strptime(info.split()[0], '%d.%m.%Y').date()
    targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
    year = int(info.split()[-1])
    if targets is not None and targets.get(site.HALL) not in (str(year), day.isoformat()[:7]):
        return
    wait("document.querySelector('button.download')")
    download(f'{day} Schwäbisch Hall Kontoauszug {year}.pdf', "await page.click('button.download')")
