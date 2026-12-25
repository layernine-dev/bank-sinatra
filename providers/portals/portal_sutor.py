import json
import os
from datetime import datetime, timezone
from decimal import Decimal
import re
import provider_settings as site
from amazon import amount
from portal_session import auth, download, login_marker, open_page, publish, run, sign_in, wait
from statement_batch import scheduled_delivery, scheduled_targets


DATA_AUTH = 'Automatisch'
DOCUMENT_AUTH = 'Gemeinsamer Login'


def sutor_snapshot(rows):
    def number(value):
        if not re.fullmatch(r'(?:\d{1,3}(?:\.\d{3})*|\d+),\d{2,4}', value):
            raise ValueError('Unexpected Sutor number format')
        return Decimal(value.replace('.', '').replace(',', '.'))

    if rows[0]['cells'][0] != 'Konto' or rows[-1]['cells'][1] != 'Summe' or number(rows[-1]['cells'][2]):
        raise ValueError('Unexpected Sutor totals or separate cash')
    entries = []
    for row in rows[1:-1]:
        name, _, quantity, price, quoted, cash, value = row['cells']
        isin = row['isin']
        if not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d', isin) or number(cash) or not price.replace('\xa0', ' ').endswith(' EUR'):
            raise ValueError('Invalid instrument or unsupported currency')
        entries.append(dict(name=name, isin=isin, quantity=str(number(quantity)),
                            price=str(number(price[:-4])), currency='EUR', value=str(number(value)),
                            value_currency='EUR', quote_date=datetime.strptime(quoted, '%d.%m.%y').date().isoformat()))
    if (not entries or len(entries) != len({r['isin'] for r in entries})
            or sum(Decimal(r['value']) for r in entries) != number(rows[-1]['cells'][3])):
        raise ValueError('Incomplete Sutor portfolio')
    return dict(account=site.SUTOR, source='Sutor', as_of=datetime.now(timezone.utc).isoformat(), positions=entries)


def sutor_data(data):
    cash, total = [amount(data[k].replace('EUR', '€')) for k in ('cash', 'total')]
    if cash:
        raise ValueError('Sutor cash balance requires separate reconciliation')
    return total


def sutor(*, documents=True):
    origin = 'https://meine.sutorbank.de'
    open_page(origin + '/')
    wait("document.querySelector('#zugangsNummer')||location.pathname==='/vertrag.html'&&document.body.innerText.includes('Depotwert')")
    if run("return await page.evaluate(()=>!!document.querySelector('#zugangsNummer'))"):
        auth('login')
        sign_in(origin, "await page.fill('#zugangsNummer',$user);await page.fill('#kennwort',$password)", '#submit')
    else:
        auth('session')
    wait("location.pathname==='/vertrag.html'&&document.body.innerText.includes('Depotwert')")
    login_marker().unlink(missing_ok=True)
    total = sutor_data(run("""return await page.evaluate(()=>{
 if(location.origin!=='https://meine.sutorbank.de')throw Error('origin');
 const rows=[...document.querySelectorAll('tr')].filter(e=>e.innerText.includes('Rürup')&&e.innerText.includes('Aktiv'))
 if(rows.length!==1)throw Error('ambiguous contract')
 return {cash:rows[0].cells[3].innerText,total:rows[0].cells[4].innerText}
})"""))
    run("""return await page.evaluate(()=>{
      if(location.origin!=='https://meine.sutorbank.de')throw Error('origin');
      [...document.querySelectorAll('tr')].find(e=>e.innerText.includes('Rürup')&&e.innerText.includes('Aktiv')).querySelector('a').click();return true
    })""")
    wait("document.body.innerText.includes('Anteile')&&document.body.innerText.includes('Investment')")
    rows, = run("""return await page.evaluate(()=>
      [...document.querySelectorAll('table')].filter(t=>t.innerText.includes('Investment')&&t.innerText.includes('Anteile'))
        .map(t=>[...t.rows].slice(1).map(r=>({cells:[...r.cells].map(c=>c.innerText.trim()),
          isin:r.querySelector('a[title]')?.title}))))""")
    snapshot = sutor_snapshot(rows)
    if sum(Decimal(r['value']) for r in snapshot['positions']) != total:
        raise ValueError('Sutor overview and holdings disagree')
    publish(site.SUTOR, total, [], sutor_positions=snapshot)
    if documents:
        sutor_statement()
    elif missing := scheduled_targets('Sutor'):
        with scheduled_delivery('Sutor', missing):
            sutor_statement()


def sutor_statement():
    run("await page.evaluate(()=>[...document.links].find(e=>e.innerText==='Postfach').click());return true")
    wait("location.pathname==='/postfach.html'&&document.body.innerText.includes('Depotauszug per')")
    info = run("""return await page.evaluate(()=>[...document.links].find(e=>e.innerText.includes('Depotauszug per')).closest('tr').innerText)""")
    period, published = re.findall(r'\d{2}\.\d{2}\.\d{4}', info)
    day = datetime.strptime(published, '%d.%m.%Y').date()
    targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
    closed = datetime.strptime(period, '%d.%m.%Y').date()
    quarter = f'{closed.year}-Q{(closed.month - 1) // 3 + 1}'
    if targets is not None and targets.get(site.SUTOR) not in (quarter, day.isoformat()[:7]):
        return
    download(f'{day} Sutor Depotauszug per {period}.pdf',
             "await page.evaluate(()=>[...document.links].find(e=>e.innerText.includes('Depotauszug per')).click())")
