import base64
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import urlopen
from zoneinfo import ZoneInfo

import provider_settings as site
import portal_session as session
import bank_transactions as bank
from portal_session import SessionExpired, auth, BOT, open_page, run, save_snapshots, wait
from statement_batch import hand_over, scheduled_delivery, scheduled_targets


DATA = 'https://api.traderepublic.com'
DATA_AUTH = 'App'
DOCUMENT_AUTH = 'App'


# Ask the data service from a tab on its own address. Inserted into the scripts below.
ASK = """
      if(location.origin!=='https://api.traderepublic.com')throw Error('origin')
      const ask=questions=>questions.length?new Promise((resolve,reject)=>{
        const socket=new WebSocket('wss://api.traderepublic.com'),answers=new Map()
        const fail=()=>{socket.close();reject(Error('Portal details unavailable'))}
        const timer=setTimeout(fail,15000)
        socket.onerror=fail
        socket.onopen=()=>socket.send('connect 35 '+JSON.stringify(
          {locale:'en',platformId:'webtrading',clientId:'app.traderepublic.com'}))
        socket.onmessage=({data})=>{
          if(data==='connected')return questions.forEach((q,i)=>socket.send(`sub ${i} ${JSON.stringify(q)}`))
          const answer=/^(\\d+) ([AE]) ([^]*)$/.exec(data)
          if(!answer)return
          if(answer[2]==='E')return fail()
          answers.set(Number(answer[1]),JSON.parse(answer[3]))
          if(answers.size<questions.length)return
          clearTimeout(timer)
          socket.close()
          resolve(questions.map((_,i)=>answers.get(i)))
        }
      }):[]
"""


def signed_in():
    """Renew the session and tell whether the server still accepts it. The web page cannot answer that:
    it locks itself after a while and then asks for a PIN and approval although the session still holds."""
    return run("""return await page.evaluate(async()=>{
      if(!['https://app.traderepublic.com','https://api.traderepublic.com'].includes(location.origin))throw Error('origin')
      const r=await fetch('https://api.traderepublic.com/api/v2/auth/web/session',{method:'POST',credentials:'include',
        headers:{'content-type':'application/json'},body:'{}',signal:AbortSignal.timeout(15000)})
      if(!r.ok&&![400,401,403].includes(r.status))throw Error('Session service unavailable')
      return r.ok
    })""")


def portfolio(product, name):
    """Holdings and uninvested cash of one securities account, valued like the portal does. None without one."""
    data = run("return await page.evaluate(async product=>{" + ASK + """
      const [pairs]=await ask([{type:'accountPairs'}])
      const own=pairs.accounts.filter(a=>a.productType===product)
      if(!own.length)return null
      if(own.length!==1)throw Error('Ambiguous securities account')
      const [held,cash=[]]=await ask([{type:'compactPortfolioByType',secAccNo:own[0].securitiesAccountNumber},
        ...product==='DEFAULT'?[]:[{type:'availableCash',accountNumber:own[0].cashAccountNumber}]])
      const positions=held.categories.flatMap(c=>c.positions.map(p=>({category:c.categoryType,...p})))
      const instruments=await ask(positions.map(p=>({type:'instrument',id:p.isin,jurisdiction:'DE'})))
      // The portal values holdings with the prices of its own venue.
      const venue=ids=>ids.includes('TIB')?'TIB':ids[0]
      const quotes=await ask(positions.map((p,i)=>({type:'ticker',id:p.isin+'.'+venue(instruments[i].exchangeIds)})))
      return {number:own[0].securitiesAccountNumber,
        cash:cash.filter(c=>c.accountNumber===own[0].cashAccountNumber).map(c=>[c.currencyId??'EUR',c.amount]),
        positions:positions.map((p,i)=>({category:p.category,isin:p.isin,name:instruments[i].shortName,
          quantity:p.netSize,price:quotes[i].last.price,at:quotes[i].last.time}))}
    },""" + json.dumps(product) + ")")
    if data is None:
        return None
    positions = []
    for row in data['positions']:
        # Other categories can quote in percent or trade without an ISIN.
        if row['category'] != 'stocksAndETFs' or not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d', row['isin']):
            raise ValueError('Unsupported portfolio entry')
        quantity, price = Decimal(row['quantity']), Decimal(row['price'])
        if not row['name'] or not quantity > 0 or not price > 0:
            raise ValueError('Incomplete portfolio entry')
        quoted = datetime.fromtimestamp(row['at'] / 1000, ZoneInfo('Europe/Berlin')).date()
        positions.append(dict(isin=row['isin'], name=row['name'], quantity=format(quantity.normalize(), 'f'),
                              price=format(price.normalize(), 'f'), currency='EUR',
                              value=str((quantity * price).quantize(Decimal('.01'), ROUND_HALF_UP)), value_currency='EUR',
                              quote_date=quoted.isoformat()))
    if len({r['isin'] for r in positions}) != len(positions):
        raise ValueError('Incomplete portfolio')
    snapshot = dict(account=name, source='Trade Republic', as_of=datetime.now(timezone.utc).isoformat(),
                    positions=positions)
    if product == 'DEFAULT':
        # Its cash account is an account of its own. An empty list would be a failed read.
        if not positions:
            raise ValueError('Incomplete portfolio')
        return snapshot
    (currency, cash), = data['cash']
    if currency != 'EUR' or not data['number']:
        raise ValueError('Unsupported portfolio cash')
    return snapshot | dict(number=data['number'],
                           cash=str(Decimal(str(cash)).quantize(Decimal('.01'), ROUND_HALF_UP)))


def portfolios():
    """The regular account first, then the Altersvorsorgedepot, which may still be empty."""
    regular = portfolio('DEFAULT', site.TR_ACCOUNT)
    if not regular:
        raise ValueError('Missing securities account')
    if not site.TR_AVD:
        return [regular]
    try:
        pension = portfolio('TAX_WRAPPER_DE_AVD_TRA', site.TR_AVD)
        if not pension:
            raise ValueError('Missing Altersvorsorgedepot')
    except Exception as error:
        # Never lose the regular holdings. The previous state ages visibly.
        print(f'Altersvorsorgedepot deferred ({type(error).__name__})', flush=True)
        try:
            known = json.loads(site.INVENTORY.with_name('positions.json').read_text())
        except FileNotFoundError:
            known = []
        return [regular] + [s for s in known if s['account'] == site.TR_AVD]
    return [regular, pension]


def fetch_pdf(path):
    """Load a PDF with the session of the tab."""
    pdf = base64.b64decode(run(f"""return await page.evaluate(async()=>{{
      if(location.origin!=={json.dumps(DATA)})throw Error('origin')
      const r=await fetch({json.dumps(path)},{{signal:AbortSignal.timeout(45000)}})
      if(!r.ok||!r.headers.get('content-type')?.includes('application/pdf'))throw Error('Statement unavailable')
      const buf=new Uint8Array(await r.arrayBuffer())
      let text='';for(let i=0;i<buf.length;i+=16384)text+=String.fromCharCode(...buf.subarray(i,i+16384))
      return btoa(text)
    }})"""), validate=True)
    if not pdf.startswith(b'%PDF-'):
        raise ValueError('Invalid Trade Republic statement')
    return pdf


AMOUNT = r'-?\d{1,3}(?:\.\d{3})*,\d{2}'
MONTHS = {'jan': 1, 'feb': 2, 'mär': 3, 'mrz': 3, 'apr': 4, 'mai': 5, 'jun': 6,
          'jul': 7, 'aug': 8, 'sep': 9, 'okt': 10, 'nov': 11, 'dez': 12}
MONTH = r'(?:Jan|Feb|Mär|Mrz|Apr|Mai|Jun|Jul|Aug|Sep|Okt|Nov|Dez)[a-zä]*\.?'


def statement_date(day, month, year):
    return date(int(year), MONTHS[month[:3].casefold()], int(day))


def statement_rows(text, iban):
    """The period and every booking of a cash statement, proven by its running balance."""
    def euros(value):
        return Decimal(value.replace('.', '').replace(',', '.'))

    head, _, table = text.partition('UMSATZÜBERSICHT')
    table = table.partition('BARMITTELÜBERSICHT')[0]
    if re.findall(r'\bIBAN\s+([A-Z]{2}\d{2}[A-Z0-9]+)', head) != [iban]:
        raise ValueError('Unexpected statement account')
    period = re.search(rf'(\d{{2}}) ({MONTH}) (\d{{4}}) - (\d{{2}}) ({MONTH}) (\d{{4}})', head)
    totals = re.search(r'Cashkonto' + rf'\s+({AMOUNT}) €' * 4, head)
    if not period or not totals:
        raise ValueError('Unexpected statement summary')
    since, until = statement_date(*period.groups()[:3]), statement_date(*period.groups()[3:])
    balance, credits, debits, closing = map(euros, totals.groups())
    opening = balance
    rows, parts, content = [], [], []
    # The date column spans several lines, from the day to the year. Text outside such a
    # block is a page header or footer. A missed booking breaks the running balance.
    for line in table.replace('\f', '').splitlines():
        for part in ([r'\d{2}', MONTH, r'\d{4}'][len(parts):]):
            found = re.match(rf'\s{{0,3}}({part})(?=\s|$)', line)
            if not found:
                break
            parts.append(found[1])
            line = line[found.end():]
        if not parts:
            continue
        content.append(line.strip())
        if len(parts) < 3:
            continue
        day = statement_date(*parts)
        amounts = [(i, m) for i, item in enumerate(content)
                   if (m := re.fullmatch(rf'(.*?)\s+({AMOUNT}) €\s+({AMOUNT}) €', item))]
        if len(amounts) != 1 or not since <= day <= until:
            raise ValueError('Unexpected statement booking')
        (index, found), = amounts
        kind, _, content[index] = found[1].partition('  ')
        after = euros(found[3])
        amount = after - balance
        if not amount or abs(amount) != euros(found[2]):
            raise ValueError('Unexpected statement balance')
        rows.append((day, amount, kind, ' '.join(' '.join(content).split())))
        balance, parts, content = after, [], []
    if (parts or balance != closing or sum(r[1] for r in rows if r[1] > 0) != credits
            or opening + credits - debits != closing):
        raise ValueError('Incomplete statement')
    return since, until, rows


def statement_details(text, iban, names):
    """Descriptions for the cash feed. An unknown event keeps its place without a description."""
    since, until, rows = statement_rows(text, iban)
    names = dict(names)
    trade = re.compile(r'(Buy|Sell) trade ([A-Z]{2}[A-Z0-9]{9}\d) (.+), quantity: [\d.,]+')
    dividend = re.compile(r'Cash Dividend for ISIN ([A-Z]{2}[A-Z0-9]{9}\d)')
    transfer = re.compile(r'(?:Incoming|Outgoing) transfer (?:from|to|for) (.+) \(([A-Z]{2}\d{2}[A-Z0-9]+)\)')
    dividends = set()
    for day, amount, _, description in rows:
        if found := trade.fullmatch(description):
            names.setdefault(found[2], found[3])
        elif (found := dividend.fullmatch(description)) and amount > 0:
            dividends.add((day, found[1], amount))
    result = []
    for day, amount, kind, description in rows:
        item = dict(booking_date=day.isoformat(), amount=str(amount), currency='EUR')
        if kind == 'Zinsen' and description == 'Interest payment' and amount > 0:
            item.update(name='Zinsen', purpose='Zinsen')
        elif kind == 'Ertrag' and (found := dividend.fullmatch(description)) and amount > 0:
            name = names.get(found[1], found[1])
            item.update(name=name, purpose=f'Dividende · {name}')
        elif (kind == 'Handel' and (found := trade.fullmatch(description))
              and (found[1] == 'Sell') == (amount > 0)):
            name = names[found[2]]
            event = ('Verkauf' if amount > 0 else 'Wiederanlage Dividende'
                     if (day, found[2], -amount) in dividends else 'Kauf')
            item.update(name=name, purpose=f'{event} · {name}')
        elif (kind == 'Überweisung' and (found := transfer.fullmatch(description))
              and description.startswith('Incoming') == (amount > 0)):
            item.update(name=found[1], purpose='Überweisung', counterparty_account=found[2])
        result.append(item)
    return dict(number=iban, since=since.isoformat(), until=until.isoformat(), bookings=result)


def save_details(current, path):
    """Keep the descriptions of earlier periods. Never log booking text."""
    prior = bank.tr_details(current['number'], path)
    if prior:
        current['bookings'] += [r for r in prior['bookings']
                                if not current['since'] <= r['booking_date'] <= current['until']]
        current['bookings'].sort(key=lambda r: r['booking_date'])
        current['until'] = max(current['until'], prior['until'])
        current['since'] = min(current['since'], prior['since'])
    path.parent.mkdir(mode=0o700, exist_ok=True)
    bank.write(path, bank.encode(current).encode(), 0o600)
    print(f"{len(current['bookings'])} described bookings in {path.name}", flush=True)


def timeline():
    """The latest and the upcoming cash transactions, as the portal lists them."""
    return run("return await page.evaluate(async()=>{" + ASK + """
      const list=async name=>{
        const r=await fetch('/api/v2/timeline/'+name,{signal:AbortSignal.timeout(15000)})
        if(!r.ok)throw Error('Timeline unavailable')
        return r.json()
      }
      const entry=x=>({id:x.id,at:x.timestamp,title:x.title,subtitle:x.subtitle,type:x.eventType,status:x.status,
        cash:x.cashAccountNumber,amount:x.amount?.value,currency:x.amount?.currency})
      const shown=x=>!x.hidden&&!x.deleted&&x.amount
      const [done,next]=await Promise.all([list('transactions'),list('upcoming-transactions')])
      const upcoming=next.items.filter(shown)
      const [pairs,...details]=await ask([{type:'accountPairs'},
        ...upcoming.map(x=>({type:'timelineDetailV2',id:x.id}))])
      return {more:!!done.cursors?.after,done:done.items.filter(shown).map(entry),
        accounts:pairs.accounts.map(a=>[a.securitiesAccountNumber,a.cashAccountNumber,a.productType]),
        upcoming:upcoming.map((x,i)=>({...entry(x),payment:details[i].sections.filter(s=>s.type==='table')
          .flatMap(s=>s.data).find(r=>r.title==='Payment')?.detail?.text??null}))}
    })""")


def booking_day(item):
    return datetime.fromisoformat(item['at']).astimezone(ZoneInfo('Europe/Berlin')).date()


def euros(item):
    amount = Decimal(str(item['amount']))
    if item['currency'] != 'EUR' or not amount or amount != amount.quantize(Decimal('.01')):
        raise ValueError('Unexpected timeline amount')
    return amount.quantize(Decimal('.01'))


def cash_entries(entries, iban):
    """Executed transactions of this cash account. Other products have a cash account of their own."""
    cash, = (cash for securities, cash, product in entries['accounts']
             if product == 'DEFAULT' and iban.endswith(securities))
    return [x for x in entries['done'] if x['cash'] == cash and x['status'] == 'EXECUTED']


def timeline_details(entries, iban):
    """Descriptions for the cash feed. An unknown event keeps its place without a description."""
    rows = [(booking_day(x), euros(x), x) for x in cash_entries(entries, iban)]
    if not rows:
        return None
    since = min(day for day, _, _ in rows)
    if entries['more']:
        # The list can end within its oldest day.
        since += timedelta(days=1)
    dividends = {(day, x['title'], amount) for day, amount, x in rows if x['type'] == 'SSP_CORPORATE_ACTION_CASH'}
    result = []

    def add(day, amount, **text):
        if day >= since:
            result.append(dict(booking_date=day.isoformat(), amount=str(amount), currency='EUR', **text))

    for day, amount, x in rows:
        kind, name = x['type'], x['title']
        if kind == 'INTEREST_PAYOUT' and amount > 0:
            add(day, amount, name='Zinsen', purpose='Zinsen')
        elif kind == 'SSP_CORPORATE_ACTION_CASH' and x['subtitle'] == 'Cash dividend' and amount > 0:
            add(day, amount, name=name, purpose=f'Dividende · {name}')
        elif kind == 'DIVIDEND_REINVESTMENT_TRADE_EXECUTED' and amount < 0:
            add(day, amount, name=name, purpose=f'Wiederanlage Dividende · {name}')
            # The portal shows one entry for the dividend and its reinvestment. The account has two bookings.
            if (day, name, -amount) not in dividends:
                add(day, -amount, name=name, purpose=f'Dividende · {name}')
        elif kind == 'TRADING_TRADE_EXECUTED':
            add(day, amount, name=name, purpose=f"{'Verkauf' if amount > 0 else 'Kauf'} · {name}")
        elif kind == 'BANK_TRANSACTION_INCOMING' and amount > 0:
            add(day, amount, name=name, purpose='Überweisung')
        else:
            add(day, amount)
    return dict(number=iban, since=since.isoformat(), until=date.today().isoformat(), bookings=result)


def planned_payments(entries, accounts, iban):
    """Upcoming debits by the account that pays them. The portal names another bank's account by its last digits."""
    stamp = datetime.now(timezone.utc).isoformat()
    orders = defaultdict(list)
    skipped = 0
    for x in entries['upcoming']:
        amount = euros(x)
        ending = re.search(r'(\d{4})\s*$', x['payment'] or '')
        payers = [a for a in accounts if not a['portfolio'] and 'Gelöscht' not in a['group']
                  and (a['number'].endswith(ending[1]) if ending else a['number'] == iban and not x['payment'])]
        if x['status'] != 'PENDING' or amount > 0 or len(payers) != 1:
            skipped += 1
            continue
        contribution = x['type'] == 'AVD_CONTRIBUTION_PLAN_EXECUTION'
        orders[bank.banking_ledger.account_key(payers[0])].append(dict(
            execution_date=booking_day(x).isoformat(), amount=str(-amount), currency='EUR', recipient=x['title'],
            purpose='Beitrag' if contribution else x['subtitle'] or '', transfer=contribution))
    print(f'Planned payments: {sum(map(len, orders.values()))}, skipped: {skipped}', flush=True)
    return [dict(account_key=key, as_of=stamp, source='Portal', booking_text='Geplante Zahlung', orders=rows)
            for key, rows in orders.items()]


def save_timeline(iban):
    """Publish planned payments and keep descriptions. The caller publishes the bookings."""
    entries = timeline()
    accounts = [json.loads(line) for line in bank.lines(bank.current()[bank.ACCOUNTS])]
    save_snapshots('planned-payments.json', planned_payments(entries, accounts, iban))
    if details := timeline_details(entries, iban):
        save_details(details, bank.TR_TIMELINE)
    return entries


def pdf_text(pdf):
    return subprocess.check_output(BOT + [site.PDFTEXT, '-layout', '-', '-'], input=pdf,
                                   stderr=subprocess.DEVNULL, cwd='/var/tmp', timeout=30).decode()


def interest_received(day):
    """A statement filed by hand counts under any name with this day and bank."""
    for folder in (Path(), site.INBOX, site.ARCHIVE / str(day.year)):
        for path in folder.glob(f'{day} Trade Republic *.pdf'):
            if 'Zinsabrechnung' in path.name or 'ABRECHNUNG ZINSEN' in ' '.join(pdf_text(path.read_bytes()).split()):
                return True
    return False


def interest_statements(entries, iban):
    """Stage the interest statements that the archive lacks."""
    for x in cash_entries(entries, iban):
        day = booking_day(x)
        if x['type'] != 'INTEREST_PAYOUT' or interest_received(day):
            continue
        if not re.fullmatch(r'[0-9a-f-]{36}', x['id']):
            raise ValueError('Unexpected interest entry')
        pdf = fetch_pdf('/api/v2/interest-experience/interest/document/' + x['id'])
        text = ' '.join(pdf_text(pdf).split())
        amount = f'{euros(x):,.2f}'.translate(str.maketrans(',.', '.,'))
        if not all(part in text for part in ('ABRECHNUNG ZINSEN', iban, f'{day:%d.%m.%Y}', amount + ' EUR')):
            raise ValueError('Unexpected interest statement')
        bank.write(Path(f'{day} Trade Republic Zinsabrechnung.pdf'), pdf, 0o600)


def listed_documents():
    """Documents of the last month from the app's inbox and from executed transactions, titled in German."""
    return run("return await page.evaluate(async()=>{" + ASK.replace("locale:'en'", "locale:'de'") + """
      const since=Date.now()-31*864e5,age=x=>Date.parse(x.timestamp)
      // Only the socket turns pages. The web address always answers with the first one.
      const list=async type=>{
        const items=[]
        for(let after;;){
          const [page]=await ask([{type,after}])
          items.push(...page.items)
          after=page.cursors?.after
          if(!after||!page.items.length||age(page.items.at(-1))<since)return items
          if(items.length>2000)throw Error('Unexpected timeline')
        }
      }
      const recent=x=>!x.hidden&&!x.deleted&&x.action?.type==='timelineDetail'&&age(x)>=since
      // Interest statements have a check of their own. Transfers have no documents and refuse details.
      const other=x=>!/^(INTEREST_PAYOUT$|BANK_TRANSACTION_)/.test(x.eventType??'')
      const entries=(await Promise.all(['timelineActivityLog','timelineTransactions'].map(list))).flat().filter(x=>recent(x)&&other(x))
      // One refused answer must not hide the documents of the other entries.
      const details=await Promise.all(entries.map(x=>ask([{type:'timelineDetailV2',id:x.id}]).then(a=>a[0],()=>null)))
      return {unread:details.filter(d=>!d).length,
        documents:entries.flatMap((x,i)=>(details[i]?.sections??[]).filter(s=>s.type==='documents')
          .flatMap(s=>s.data??[]).map(d=>({id:d.id,at:x.timestamp,type:x.eventType,title:d.title,
            about:x.amount||x.eventType?.startsWith('SSP_')?x.title:'',source:d.action?.payload??null})))}
    })""")


def load_document(item):
    """The day, the title and the PDF of a listed document. None if only the app can open it."""
    day, source = booking_day(item), item['source']
    if item['type'] == 'QUARTERLY_NET_WORTH_STATEMENT_CREATED':
        # The list only links to the app. The portal creates the same statement for any day.
        day = date(day.year, (day.month - 1) // 3 * 3 + 1, 1) - timedelta(days=1)
        if known := filed(day, 'Vermögensübersicht'):
            return day, 'Vermögensübersicht', known.read_bytes()
        pdf = fetch_pdf(f'/api/v1/portfolio-analytics/net-worth-statement?statementDate={day}')
        if f'zum {day:%d.%m.%Y}' not in ' '.join(pdf_text(pdf).split()):
            raise ValueError('Unexpected statement')
        return day, 'Vermögensübersicht', pdf
    if isinstance(source, dict) and re.fullmatch(r'api/v\d+/[\w/-]+', source.get('path', '')):
        pdf = fetch_pdf('/' + source['path'])
    elif isinstance(source, str):
        # Public or signed addresses. They need no session.
        address = urlsplit(source)
        if address.scheme != 'https' or not re.fullmatch(
                r'assets\.traderepublic\.com|[a-z0-9.-]+\.amazonaws\.com', address.hostname or ''):
            raise ValueError('Unexpected document address')
        with urlopen(source, timeout=30) as response:
            pdf = response.read()
        if not pdf.startswith(b'%PDF-'):
            raise ValueError('Invalid document')
    else:
        return None
    return day, f"{item['title']} {item['about']}", pdf


def documents():
    """Deliver new documents once. The receipt of each one is kept, because the owner may file it anywhere."""
    site.batch_step('documents')
    found = listed_documents()
    path = bank.TR_DETAILS.with_name('documents.json')
    known = json.loads(path.read_text()) if path.exists() else {}
    limit = (date.today() - timedelta(days=90)).isoformat()
    known = {key: day for key, day in known.items() if day >= limit}
    receipts, failed = [], found['unread']
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='bank-document-') as folder:
        for item in found['documents']:
            if item['id'] in known:
                continue
            try:
                loaded = load_document(item)
                if loaded is None:
                    failed += 1
                    continue
                day, title, pdf = loaded
                name = f'{day} Trade Republic ' + ' '.join(re.sub(r'[^\w.,()&+-]', ' ', title).split())[:100]
                if (site.INBOX / f'{name}.pdf').exists():
                    name += ' ' + re.sub(r'\W', '', item['id'])[:8]
                target = Path(folder, f'{name}.pdf')
                target.write_bytes(pdf)
                receipts.append(hand_over(target))
            except Exception as error:
                # The text could contain a signed address or a file name.
                print(f'Document deferred ({type(error).__name__})', flush=True)
                failed += 1
                continue
            known[item['id']] = date.today().isoformat()
            bank.write(path, json.dumps(known).encode(), 0o600)
    print(f"Documents: {receipts.count(b'delivered')} delivered, {receipts.count(b'duplicate')} already filed, "
          f'{failed} unavailable', flush=True)
    if site.SYNC and b'delivered' in receipts:
        subprocess.run(site.SYNC, check=True)


def filed(day, label):
    """The staged or filed copy of a report that the portal dates on this day."""
    for folder in (Path(), site.INBOX, site.ARCHIVE / str(day.year)):
        path = folder / f'{day} Trade Republic {label}.pdf'
        if path.is_file():
            return path
    return None


def cash_statement(until):
    """Whole months, like the portal's own default: from three months earlier."""
    since = f'{until.year - (until.month <= 3)}-{(until.month - 4) % 12 + 1:02}'
    return f'/api/v1/banking/consumer/accountstatement/statement?fromDate={since}&toDate={until:%Y-%m}'


def statements(entries, number, holdings, due_only):
    """Stage missing statements and describe the bookings that the timeline left open."""
    if entries:
        site.batch_step('documents')
        try:
            interest_statements(entries, number)
        except Exception as error:
            print(f'Interest statements deferred ({type(error).__name__})', flush=True)
    for step, label, name in [('wealth', 'Vermögensübersicht', site.TR_ACCOUNT), ('cash', 'Kontoauszug', site.TR_CASH)]:
        if due_only is not None and name not in due_only:
            continue
        # The plan names the closed month. Without one it is the previous month.
        closed = date.today().replace(day=1) - timedelta(days=1)
        if due_only is not None:
            closed = (date.fromisoformat(due_only[name] + '-01') + timedelta(days=31)).replace(day=1) - timedelta(days=1)
        path = (cash_statement(closed) if step == 'cash' else
                f'/api/v1/portfolio-analytics/net-worth-statement?statementDate={closed}')
        site.batch_step(step)
        known = filed(closed, label)
        # The portal creates a new file on every request. Keep the one that exists.
        pdf = known.read_bytes() if known else fetch_pdf(path)
        if not known:
            text = ' '.join(pdf_text(pdf).split())
            period = re.search(rf' - (\d{{2}}) ({MONTH}) (\d{{4}})', text)
            if (step == 'wealth' and f'zum {closed:%d.%m.%Y}' not in text
                    or step == 'cash' and not (period and statement_date(*period.groups()) == closed)):
                raise ValueError('Unexpected statement')
        bank.write(Path(f'{closed} Trade Republic {label}.pdf'), pdf, 0o600)
    # A statement until today describes the bookings that the timeline left open.
    if site.TR_CASH and (iban := bank.tr_undescribed(site.TR_CASH)):
        site.batch_step('cash')
        try:
            save_details(statement_details(pdf_text(fetch_pdf(cash_statement(date.today()))), iban,
                                           {r['isin']: r['name'] for r in holdings['positions']}), bank.TR_DETAILS)
            bank.install(None)
        except Exception as error:
            # Only descriptions are missing. Holdings and due documents are complete.
            print(f'Cash descriptions deferred ({type(error).__name__})', flush=True)


def sign_in():
    """Sign in on the portal's page. An existing profile can require only the PIN, otherwise one phone login
    asks for app approval. A missed one pauses scheduled reads."""
    origin = 'https://app.traderepublic.com'
    open_page(origin + '/login')
    creds = json.loads(site.TR_LOGIN.read_text())
    if not re.fullmatch(r'\+49\d+', creds['phone']):
        raise ValueError('Expected German phone number')
    phone = 'input[name=username],input[autocomplete=tel],input[autocomplete=tel-national]'
    pin = 'input[type=password],input[autocomplete=current-password]'
    challenge = r"""document.querySelector('input[autocomplete=one-time-code]')?.offsetWidth||
          /(?:confirm|approve|verify|bestätig)[^\n]{0,100}\b(?:app|device|gerät)\b/i.test(document.body.innerText)"""

    def visible(selector):
        return f"""(location.origin==={json.dumps(origin)}&&
          [...document.querySelectorAll({json.dumps(selector)})].some(e=>e.offsetWidth&&e.offsetHeight&&!e.disabled))"""

    for stage, selector, value in [('phone', phone, creds['phone'][3:]), ('pin', pin, creds['pin'])]:
        site.batch_step(stage)
        wait(f'{visible(phone)}||{visible(pin)}' if stage == 'phone' else visible(pin), 45)
        if stage == 'phone' and run(f'return await page.evaluate(()=>{visible(pin)})'):
            continue
        auth(stage)
        # The last PIN digit may submit the form before Enter returns.
        if stage == 'pin':
            session.pending_login().touch(mode=0o600)
        try:
            run(f"""if(!await page.evaluate(()=>{visible(selector)}))throw Error('Login changed')
                await page.fill({json.dumps(selector)},{json.dumps(value)})
                return true""")
        except session.BrowserCommandError as error:
            if stage == 'pin' and error.code == 'element_replaced':
                # The last digit submitted the form and the portal removed the field. Await the
                # confirmation below. Never enter the PIN twice.
                continue
            if stage == 'pin' and error.code in ('covered', 'not_found'):
                session.pending_login().unlink(missing_ok=True)
            raise
        run(f"""if(await page.evaluate(()=>{visible(selector)}))await page.press('Enter')
            return true""")
    auth('waiting-for-session')
    # Only the server confirms the login. The page can keep a loading or lock screen in front of a valid session.
    asked = False
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            if signed_in():
                return
            # A delay alone is not evidence that the bank requested approval.
            if not asked and run(f'return await page.evaluate(()=>!!({challenge}))'):
                asked = True
                session.require_owner()
                auth('approval-required')
                site.batch_step('approval')
        except RuntimeError:
            pass  # The page is navigating or the service did not answer.
        time.sleep(3)
    raise RuntimeError('tr login was not confirmed')


def tr(*, session_only=False, scheduled=False):
    site.batch_step('openPortal')
    # Every read uses the data service. The portal's page is only needed to sign in.
    open_page(DATA + '/api/v1/auth/web/session')
    if signed_in():
        auth('session')
    elif session_only:
        raise SessionExpired
    else:
        sign_in()
        auth('login-confirmed')
        open_page(DATA + '/api/v1/auth/web/session')
    session.confirmed_login()
    site.batch_step('portfolio')
    snapshots = portfolios()
    save_snapshots('positions.json', snapshots)
    entries = None
    number = bank.account_number(site.TR_CASH) if site.TR_CASH else None
    if number:
        site.batch_step('transactions')
        try:
            entries = save_timeline(number)
        except Exception as error:
            # The holdings are complete. The cash feed stays valid without descriptions.
            print(f'Cash timeline deferred ({type(error).__name__})', flush=True)
    if site.TR_CASH:
        bank.install(None)
    if not (session_only or scheduled) or 'Trade Republic' in site.SCHEDULED_DOCUMENTS:
        try:
            documents()
        except Exception as error:
            print(f'Documents deferred ({type(error).__name__})', flush=True)
    if not (session_only or scheduled):
        targets = json.loads(os.getenv('BANK_STATEMENT_TARGETS', 'null'))
        statements(entries, number, snapshots[0], targets)
    elif 'Trade Republic' in site.SCHEDULED_DOCUMENTS:
        missing = scheduled_targets('Trade Republic')
        with scheduled_delivery('Trade Republic', missing):
            statements(entries, number, snapshots[0], missing)
