"""Use the configured persistent Ardia profile. Return the last two Amex periods and latest PDF.

The session stays in the profile after the run and its Amex cookies are exported to SESSION, which
restores them into a rebuilt profile. OpenAI vision is optional for reCAPTCHA images."""
import base64
from datetime import datetime, timezone
import json
import os
import random
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.request import Request, urlopen


sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
import provider_settings as site
CLI = [site.ARDIA, '--session', site.PROFILE, 'browse', '--humanize']
LOGIN = 'https://www.americanexpress.com/de-de/account/login'
STATEMENTS = 'https://global.americanexpress.com/activity/statements'
DOWNLOADS = Path.home() / '.local/share/banking-amex/statements'
SESSION = DOWNLOADS.with_name('session.json')
VISION = 'https://api.openai.com/v1/chat/completions'
MODEL = 'gpt-6-luna'
unconfirmed_login = False
unsolved = False
QUESTION = ('This screenshot shows a Google reCAPTCHA image challenge: a {rows}x{cols} grid of equal tiles. '
            'A tile is addressed as [row, column], both 0-based from the top left.\n'
            'Task: "{task}"\n'
            'A tile matches when any part of the requested object is visible in it. These tiles are already '
            'selected and must stay selected: {selected}. {hint}\n'
            'Answer with JSON only: {{"tiles": [[row, column], ...]}} listing every tile that has to be selected.')
CHALLENGE = r"""
  const outer=await page.evaluate(()=>{
    const frame=document.querySelector('iframe[src*="/recaptcha/"][src*="/bframe"]')
    if(!frame || !frame.offsetWidth)return null
    const r=frame.getBoundingClientRect()
    // The frame exists off-screen before a challenge opens.
    if(r.bottom<=0 || r.top>=innerHeight || r.right<=0 || r.left>=innerWidth)return null
    return [r.left,r.top,r.width,r.height]
  })
  if(!outer)return null
  const frame=(await page.frames()).find(f=>/\/recaptcha\/(api2|enterprise)\/bframe/.test(f.url))
  if(!frame)throw Error('Challenge frame not reachable')
  const inner=await frame.evaluate(()=>{
    const box=e=>{const r=e.getBoundingClientRect();return [r.left,r.top,r.width,r.height]}
    const shown=s=>{const e=document.querySelector(s);return !!e&&e.checkVisibility({visibilityProperty:true,opacityProperty:true})}
    const button=document.querySelector('#recaptcha-verify-button')
    return {
      prompt:(document.querySelector('.rc-imageselect-desc-wrapper')?.textContent||'').replace(/\s+/g,' ').trim(),
      size:document.querySelector('.rc-imageselect-table-44')?4:3,
      tiles:[...document.querySelectorAll('td.rc-imageselect-tile')].map(t=>{
        // One image per tile, or one picture behind all tiles with an offset per tile.
        const img=t.querySelector('img'),content=img||t.querySelector('.rc-imageselect-tile-content')
        const style=content&&getComputedStyle(content)
        return {box:box(t),selected:t.classList.contains('rc-imageselect-tileselected'),
                image:!content?null:img?img.src:style.backgroundImage+style.backgroundPosition}
      }),
      verify:button?{box:box(button),disabled:button.disabled||button.classList.contains('rc-button-disabled')}:null,
      more:shown('.rc-imageselect-error-select-more'),
      blocked:shown('.rc-doscaptcha-body')
    }
  })
  return Object.assign(inner,{outer})
"""


def browse(*args, script=None):
    p = subprocess.run([*CLI, *args, '--json'], text=True, input=script, capture_output=True, timeout=60)
    if p.returncode:
        code = 'exit ' + str(p.returncode)
        try:
            code = json.loads(p.stdout.strip().split('\n')[-1]).get('code') or code
        except (ValueError, IndexError):
            pass
        raise RuntimeError(f'Ardia failed during {args[0]} ({code})')
    return json.loads(p.stdout.strip().split('\n')[-1])['data']


def run(source):
    return browse('script', script=source)['value']


def wait(expression, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if run('return await page.evaluate(()=>!!(' + expression + '))'):
                return
        except RuntimeError:
            pass  # the page is navigating
        time.sleep(1)
    raise RuntimeError('Timed out waiting for Amex ' + expression[:42])


def go(url):
    """The visible page navigates itself. A goto of the script API opens a hidden tab of its own instead."""
    run(f"await page.evaluate(()=>location.assign({json.dumps(url)}));return true")


def rows(*, balance=False):
    """Transactions of the open period once the page shows all of them, and its balance if required."""
    for last in (False, True):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                data = run(r"""
                  return await page.evaluate(()=>{
                    const text=document.body.innerText
                    const count=text.match(/Alle ([0-9]+) Transaktionen auswählen/)
                    const rows=[...document.querySelectorAll('tr')]
                      .filter(x=>x.cells.length===5&&x.cells[0].innerText.includes('Select '))
                      .map(({cells})=>[cells[0].innerText.trim().split('\n').at(-1),cells[1].innerText.trim(),
                                     cells[2].innerText.trim().split('\n')[0],cells[4].innerText.trim().split('\n')[0]])
                    if(!count||rows.length!==Number(count[1]))return null
                    return {rows,balance:text.match(/Gesamtsaldo\s+([-0-9.,]+\s*€)/)?.[1]}
                  })
                """)
            except RuntimeError:
                data = None  # the page is navigating
            if data and (data.get('balance') or not balance):
                return data
            time.sleep(1)
        # The balance loads separately and can stay away. A reload keeps the current period and the login,
        # but not necessarily an earlier period.
        if last or not balance:
            break
        run("await page.evaluate(()=>location.reload());return true")
    raise RuntimeError('Timed out waiting for Amex transactions' + (' and balance' if balance else ''))


def login_trace():
    """Only keep status and timing. Never persist raw DevTools events or request data."""
    events = browse('cdp', 'events', '--match', 'Network.*', '--limit', '1000')['events']
    attempts = {}
    for event in events:
        params = event['params']
        request = params.get('request', {})
        if (request.get('url', '').partition('?')[0] ==
                'https://global.americanexpress.com/myca/logon/emea/action/login'
                and request.get('method') in ('OPTIONS', 'POST')):
            attempts[params['requestId']] = dict(method=request['method'], time=params['wallTime'])
    for event in events:
        params = event['params']
        attempt = attempts.get(params.get('requestId'))
        if attempt is None:
            continue
        if event['method'] == 'Network.responseReceivedExtraInfo':
            attempt['http'] = params['statusCode']
        elif event['method'] == 'Network.responseReceived':
            attempt.setdefault('http', params['response']['status'])
        elif event['method'] == 'Network.loadingFailed':
            attempt['failed'] = True
            if 'corsErrorStatus' in params:
                attempt['cors'] = params['corsErrorStatus']['corsError']
    return list(attempts.values())


def login(credentials):
    global unconfirmed_login
    trace = dict(start=datetime.now(timezone.utc).isoformat(), outcome='interrupted', requests=[])
    try:
        browse('cdp', 'Network.enable', '--param', 'maxPostDataSize:=0')
        sign_in(credentials, trace)
        unconfirmed_login = False
    finally:
        print('Amex login ' + json.dumps(trace), file=sys.stderr)
        try:
            browse('cdp', 'reset')
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
            print('Amex diagnostics disconnected during cleanup', file=sys.stderr)


def consent():
    """Without its cookie, after a profile reset, Amex covers the form with its cookie banner."""
    shown = run("""return await page.evaluate(()=>{
      const banner=document.querySelector('#user-consent-management-granular-banner-overlay')
      return !!banner && banner.offsetWidth>0 && banner.checkVisibility()})""")
    if not shown:
        return
    # Accept everything, so that Amex can recognize the browser. The choice is stored with the session.
    run("await page.click('#user-consent-management-granular-banner-accept-all-button');return true")
    wait("!document.querySelector('#user-consent-management-granular-banner-overlay')?.offsetWidth", 10)


def sign_in(credentials, trace):
    global unconfirmed_login, unsolved
    wait("document.querySelector('#eliloPassword')")
    consent()
    run(f"""
      if(await page.url()!=={json.dumps(LOGIN)})throw Error('Unexpected origin')
      await page.fill('#eliloUserID',{json.dumps(credentials['amex_user'])})
      await page.press('Tab')
      await page.fill('#eliloPassword',{json.dumps(credentials['amex_password'])})
      if(!await page.evaluate(()=>document.querySelector('#rememberMe').checked))
        await page.click('label[for=rememberMe]')
      if(!await page.evaluate(()=>!!document.querySelector('#loginSubmit')))throw Error('button')
      return true
    """)
    unconfirmed_login = True
    run(f"""if(await page.url()!=={json.dumps(LOGIN)})throw Error('Unexpected origin')
      await page.click('#loginSubmit');return true""")
    captcha_since = None
    challenges = 0
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        try:
            status = run("""
              return await page.evaluate(()=>{
                if(location.origin==='https://global.americanexpress.com' &&
                   document.querySelector('a[href*="/activity/statements"]'))return 'ready'
                if(location.origin==='https://www.americanexpress.com' &&
                   location.pathname==='/de-de/account/two-step-verification/verify' &&
                   document.querySelector('#trustDevice') && document.querySelector('#device-name-input'))return 'trust'
                if(location.href!=='https://www.americanexpress.com/de-de/account/login')return 'waiting'
                if(document.querySelector('textarea[name="g-recaptcha-response"]')?.value)return 'verified'
                const challenge=document.querySelector('iframe[src*="/recaptcha/"][src*="/bframe"]')
                const opened=challenge?.getBoundingClientRect()
                if(opened?.width && opened.bottom>0 && opened.top<innerHeight &&
                   challenge.checkVisibility({visibilityProperty:true}))return 'challenge'
                const captcha=document.querySelector('iframe[title="reCAPTCHA"]')
                if(captcha?.offsetWidth && captcha.offsetHeight && captcha.checkVisibility({visibilityProperty:true}))
                  return 'captcha'
                return 'waiting'
              })
            """)
        except RuntimeError:
            status = 'waiting'  # the page is navigating
        try:
            requests = login_trace()
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
            trace['incomplete'] = True
            requests = []
        if requests:
            trace['requests'] = requests
        if status == 'trust' and credentials.get('start') == 'automatic':
            raise SystemExit(75)
        if status == 'trust' and not trace.get('deviceSubmitted'):
            run("""
              if(await page.evaluate(()=>location.origin+location.pathname)!=='https://www.americanexpress.com/de-de/account/two-step-verification/verify')throw Error('origin')
              if(!await page.evaluate(()=>document.querySelector('#trustDevice').checked))await page.click('label[for=trustDevice]')
              await page.fill('#device-name-input',DEVICE)
              if(!await page.evaluate(()=>document.querySelector('#trustDevice').checked&&document.querySelector('#device-name-input').value===DEVICE))throw Error('device')
              await page.click('text=Weiter')
              return true
            """.replace('DEVICE', json.dumps(site.PROFILE)))
            trace['deviceSubmitted'] = True
        if status == 'ready':
            trace['outcome'] = 'dashboard'
            return
        if any(r.get('http') in (403, 429) for r in requests):
            trace['outcome'] = 'denied'
            raise SystemExit(75)
        if status == 'verified' and not trace.get('confirmed'):
            time.sleep(2)
            if run("""return await page.evaluate(()=>location.pathname==='/de-de/account/login' &&
                    !!document.querySelector('textarea[name="g-recaptcha-response"]')?.value &&
                    !!document.querySelector('#loginSubmit:enabled'))"""):
                browse('click', '#loginSubmit', '--no-text', '--no-changes')
                trace['confirmed'] = True
        if status == 'challenge':
            # Three wrong answers end the attempt; the next run starts with a new challenge.
            challenges += 1
            try:
                if challenges > 2:
                    raise RuntimeError('challenge-unsolved')
                trace['challenge'] = solve(credentials, deadline)
            except RuntimeError as error:
                trace['outcome'] = str(error) or 'interactive-challenge'
                # Without a key or after a refusal by reCAPTCHA another attempt cannot help.
                unsolved = trace['outcome'] not in ('interactive-challenge', 'challenge-blocked')
                print('Amex CAPTCHA not solved: ' + trace['outcome'], file=sys.stderr)
                raise SystemExit(75)
        # Allow a transient verification frame to disappear during navigation.
        if status != 'captcha':
            captcha_since = None
        elif captcha_since is None:
            captcha_since = time.monotonic()
        elif time.monotonic() - captcha_since >= 2 and not trace.get('checkbox'):
            point = run("""return await page.evaluate(()=>{
              const frame=document.querySelector('iframe[title="reCAPTCHA"]')
              if(!frame || location.origin!=='https://www.americanexpress.com')return null
              const r=frame.getBoundingClientRect()
              const x=Math.round(r.left+28), y=Math.round(r.top+r.height/2)
              if(r.width<150 || r.height<55 || r.height>100 || document.elementFromPoint(x,y)!==frame)return null
              return [x,y]
            })""")
            if not point:
                trace['outcome'] = 'checkbox-unavailable'
                unsolved = True
                raise SystemExit(75)
            browse('mouse', 'click', *map(str, point))
            trace['checkbox'] = True
        elif time.monotonic() - captcha_since >= 20:
            trace['outcome'] = 'captcha'
            unsolved = True
            print('Amex CAPTCHA did not open', file=sys.stderr)
            raise SystemExit(75)
        time.sleep(1)
    trace['outcome'] = 'timeout'
    print('Amex login timed out. Automatic retries suspended.', file=sys.stderr)
    raise SystemExit(75)


def solve(credentials, deadline):
    """Click through the image challenge with answers from OpenAI vision.

    Returns once the token exists, with the number of vision calls and verify attempts. Without a
    key the challenge stays interactive; a RuntimeError names every other reason the token is missing."""
    key = credentials.get('openai_api_key')
    if not key:
        raise RuntimeError('interactive-challenge')
    model = credentials.get('openai_model', MODEL)
    calls = attempts = 0
    hint = ''
    while True:
        state = None
        for _ in range(10):
            state = challenge()
            if state:
                break
            time.sleep(1)
        if not state:
            return dict(calls=calls, attempts=attempts)
        time.sleep(2)  # the challenge opens with a short animation
        state = challenge() or state
        if state['blocked']:
            raise RuntimeError('challenge-blocked')
        if state['more']:
            hint = 'Some matching tiles are still missing.'
        chosen = set()
        for _ in range(6):
            # New images keep appearing in the clicked tiles of some challenges.
            if (calls == 8 or time.monotonic() >= deadline or not state['prompt']
                    or len(state['tiles']) != state['size'] ** 2):
                raise RuntimeError('challenge-unsolved')
            calls += 1
            answer = ask(key, model, *snapshot(state, hint))
            size = state['size']
            chosen = {(r, c) for r, c in answer if isinstance(r, int) and isinstance(c, int)
                      and 0 <= r < size and 0 <= c < size} - selected(state)
            for r, c in sorted(chosen):
                click(state['outer'], state['tiles'][r * size + c]['box'])
                time.sleep(random.uniform(.3, .8))
            hint = ''
            fresh = challenge()
            if not fresh or [t['image'] for t in fresh['tiles']] == [t['image'] for t in state['tiles']]:
                state = fresh or state
                break
            state = fresh
        if attempts == 3 or not chosen or not state['verify'] or state['verify']['disabled']:
            raise RuntimeError('challenge-unsolved')
        attempts += 1
        time.sleep(random.uniform(.6, 1.4))
        click(state['outer'], state['verify']['box'])
        time.sleep(3)
        if token():
            return dict(calls=calls, attempts=attempts)


def challenge():
    """Text and geometry of the visible image challenge, or None."""
    return run(CHALLENGE)


def selected(state):
    return {(i // state['size'], i % state['size']) for i, t in enumerate(state['tiles']) if t['selected']}


def snapshot(state, hint):
    """Screenshot of the grid and the question about it."""
    size = state['size']
    if len(state['tiles']) != size * size:
        raise RuntimeError('challenge-grid')
    # The boxes refer to the visible part, the clip to the whole document. Without the
    # scroll offset the screenshot shows the login page instead of the grid.
    offset = run('return await page.evaluate(()=>[visualViewport.pageLeft,visualViewport.pageTop])')
    left, top = state['outer'][0] + offset[0], state['outer'][1] + offset[1]
    boxes = [t['box'] for t in state['tiles']]
    clip = dict(x=left + min(b[0] for b in boxes), y=top + min(b[1] for b in boxes), scale=1,
                width=max(b[0] + b[2] for b in boxes) - min(b[0] for b in boxes),
                height=max(b[1] + b[3] for b in boxes) - min(b[1] for b in boxes))
    png = browse('cdp', 'Page.captureScreenshot', '--param', 'format=png',
                 '--param', 'clip:=' + json.dumps(clip))['result']['data']
    return png, QUESTION.format(rows=size, cols=size, task=state['prompt'],
                                selected=sorted(selected(state)) or 'none', hint=hint)


def ask(key, model, png, question):
    """Tiles [row, column] that OpenAI vision finds in the grid screenshot."""
    body = dict(model=model, messages=[dict(role='user', content=[
        dict(type='text', text=question),
        dict(type='image_url', image_url=dict(url='data:image/png;base64,' + png, detail='high'))])])
    request = Request(VISION, json.dumps(body).encode(),
                      {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=90) as response:
            content = json.load(response)['choices'][0]['message']['content']
        return json.loads(content[content.index('{'):content.rindex('}') + 1])['tiles']
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise RuntimeError('vision-unavailable') from None


def click(outer, box):
    """Humanized click inside a challenge element, which sits in its own frame, off its exact centre."""
    x = round(outer[0] + box[0] + box[2] / 2 + random.uniform(-.22, .22) * box[2])
    y = round(outer[1] + box[1] + box[3] / 2 + random.uniform(-.22, .22) * box[3])
    if not run(f"""return await page.evaluate(()=>{{
          const frame=document.querySelector('iframe[src*="/recaptcha/"][src*="/bframe"]')
          return !!frame && document.elementFromPoint({x},{y})===frame}})"""):
        raise RuntimeError('challenge-moved')
    browse('mouse', 'click', str(x), str(y), '--humanize')


def token():
    return run("""return await page.evaluate(()=>!!document.querySelector('textarea[name="g-recaptcha-response"]')?.value)""")


def amex_cookies():
    return [c for c in browse('cdp', 'Network.getAllCookies')['result']['cookies']
            if c['domain'].lstrip('.').split('.')[-2:] == ['americanexpress', 'com']]


def amex_host(cookie):
    return cookie.get('domain', '').lstrip('.') or re.sub(r'^https?://', '', cookie.get('url', '')).partition('/')[0]


def save_session():
    """Export the Amex cookies of the signed-in profile; a rebuilt profile restores them instead of a login."""
    cookies = []
    for c in amex_cookies():
        cookie = {k: c[k] for k in ('name', 'value', 'domain', 'path', 'secure', 'httpOnly')}
        cookie.update({k: c[k] for k in ('sameSite', 'expires') if c.get(k) not in (None, -1)})
        # A host-only cookie is set through its URL: a Domain attribute would turn it into a domain cookie.
        cookie['url'] = ('https' if c['secure'] else 'http') + '://' + c['domain'].lstrip('.') + c['path']
        if not c['domain'].startswith('.'):
            del cookie['domain']
        cookies.append(cookie)
    if not cookies:
        raise RuntimeError('Amex session has no cookies')
    DOWNLOADS.parent.mkdir(mode=0o700, exist_ok=True)
    temporary = SESSION.with_suffix('.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(cookies, stream)
    os.replace(temporary, SESSION)


def load_session():
    """Put the exported Amex cookies into the profile; True when one of them was set."""
    try:
        cookies = json.loads(SESSION.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(cookies, list) or not cookies or not all(
            isinstance(c, dict) and amex_host(c).split('.')[-2:] == ['americanexpress', 'com']
            and isinstance(c.get('name'), str) and isinstance(c.get('value'), str) for c in cookies):
        return False
    for cookie in amex_cookies():
        browse('cdp', 'Network.deleteCookies', '--param', 'name=' + cookie['name'],
               '--param', 'domain=' + cookie['domain'], '--param', 'path=' + cookie['path'])
    # any() alone would stop at the first cookie that was set.
    # Other local users can read command arguments, so the values go through stdin.
    return any([browse('cdp', 'Network.setCookie', '--params', '-', script=json.dumps(cookie))['result']['success']
                for cookie in cookies])


def member():
    """Wait for the statements area or the login form; True while the profile is signed in."""
    for _ in range(30):
        try:
            state = run("""return await page.evaluate(()=>{
              if(location.origin==='https://global.americanexpress.com'&&
                 document.querySelector('a[href*="/activity/statements"]'))return 'member'
              if(document.querySelector('#eliloPassword')||location.pathname==='/de-de/account/login')return 'login'
              return 'waiting'})""")
        except RuntimeError:
            state = 'waiting'
        if state != 'waiting':
            return state == 'member'
        time.sleep(1)
    return False


def close(target):
    browse('cdp', 'Target.closeTarget', '--target', 'browser', '--param', 'targetId:=' + json.dumps(target))


def open_page(url):
    """Open url in a visible tab, as input needs one, enlarge its window for a challenge; return its target."""
    before = {t['tabId'] for t in browse('tab', 'list')['tabs']}
    subprocess.run([CLI[0], 'open-visible', url], check=True, capture_output=True, timeout=30)
    for _ in range(40):
        fresh = [t for t in browse('tab', 'list')['tabs']
                 if t['tabId'] not in before and re.search(r'://(www|global)\.americanexpress\.com/', t['url'])]
        if len(fresh) == 1:
            break
        time.sleep(.5)
    else:
        # A redirect to another host still leaves a tab behind.
        fresh = [t for t in browse('tab', 'list')['tabs'] if t['tabId'] not in before and not t.get('usedBy')]
        if len(fresh) == 1:
            close(fresh[0]['targetId'])
        raise RuntimeError('No unique Amex tab')
    target = fresh[0]['targetId']
    try:
        browse('tab', fresh[0]['tabId'])
        # Another reader's window may cover this one. Input needs a page that counts as visible.
        browse('cdp', 'Emulation.setFocusEmulationEnabled', '--param', 'enabled:=true')
        # A challenge with four rows is 579 px tall; the small window of the desktop session cuts it off.
        window = browse('cdp', 'Browser.getWindowForTarget')['result']['windowId']
        browse('cdp', 'Browser.setWindowBounds', '--param', f'windowId:={window}',
               '--param', 'bounds:={"windowState":"normal"}')
        browse('cdp', 'Browser.setWindowBounds', '--param', f'windowId:={window}',
               '--param', 'bounds:={"left":10,"top":0,"width":1300,"height":870}')
        wait('innerHeight>=800', 10)
    except BaseException:
        close(target)
        raise
    return target


def collect(transactions_only=False, optional_statement=False):
    run("""await page.evaluate(()=>document.querySelector('a[href*="/activity/statements"]').click());return true""")
    wait("document.body.innerText.includes('Abrechnungen bis')")
    run("""await page.evaluate(()=>[...document.links].find(x=>x.innerText==='Aktuelle Transaktionen').click());return true""")
    wait("location.pathname==='/activity/recent'")
    current = rows(balance=True)
    run("""await page.click('text=Vorherige Abrechnungszeiträume')
           await page.evaluate(()=>[...document.links].find(x=>x.pathname==='/activity/statement').click())
           return true""")
    wait("location.pathname==='/activity/statement' && document.body.innerText.includes('Abrechnungsbetrag')")
    previous = rows()
    if transactions_only:
        return dict(current=current, previous=previous)
    try:
        return dict(current=current, previous=previous, **download_statement())
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        if not optional_statement:
            raise
        # An unattended read keeps its bookings. The next slot looks for the document again.
        reason = error if isinstance(error, RuntimeError) else type(error).__name__
        print(f'Amex statement unavailable: {reason}', file=sys.stderr)
        return dict(current=current, previous=previous)


def download_statement():
    run("""await page.evaluate(()=>[...document.links].find(x=>x.innerText==='PDF-Abrechnungen').click());return true""")
    wait("document.body.innerText.includes('Abrechnungen bis')")
    DOWNLOADS.mkdir(mode=0o700, exist_ok=True)
    browse('cdp', 'Page.setDownloadBehavior', '--param', 'behavior=allow',
           '--param', 'downloadPath=' + str(DOWNLOADS))
    before = set(DOWNLOADS.glob('*.pdf'))
    run("""await page.evaluate(()=>[...document.querySelectorAll('button')].find(x=>x.innerText==='Herunterladen').click())
           await sleep(600)
           await page.click('[role=dialog] button[id*=confirm-type_pdf]')
           return true""")
    for _ in range(30):
        files = [p for p in set(DOWNLOADS.glob('*.pdf')) - before
                 if re.fullmatch(r'\d{4}-\d{2}-\d{2}(?: \(\d+\))?\.pdf', p.name) and not p.is_symlink()]
        if len(files) == 1:
            pdf = files[0].read_bytes()
            if pdf.startswith(b'%PDF-') and b'%%EOF' in pdf[-1024:]:
                files[0].unlink()
                return dict(day=files[0].name[:10], pdf=base64.b64encode(pdf).decode())
        time.sleep(1)
    raise RuntimeError('Amex PDF download missing or ambiguous')


def read(credentials, *, transactions_only):
    # The session stays in the profile: a signed-in profile collects without a login, and a rebuilt
    # profile first restores the export. Only then does a login with its CAPTCHA become due.
    tab = open_page(STATEMENTS)
    try:
        signed = member()
        source = "session"
        if not signed and load_session():
            source = "restored"
            go(STATEMENTS)
            signed = member()
        if not signed:
            if transactions_only and not credentials:
                raise SystemExit(75)
            go(LOGIN)
            source = "login"
            login(credentials)
            save_session()
        print(f"Amex auth={source}", file=sys.stderr, flush=True)
        data = collect(transactions_only, credentials.get('start') == 'automatic')
        save_session()  # Amex rotates cookies during the visit; keep the newest ones.
        return data
    finally:
        close(tab)


def stop(*_):
    # Close the tab first. A repeated request must not interrupt that.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit('Amex read terminated')


def watch_input():
    """Stop when amex.py closes the input or no longer exists. End hard if the cleanup hangs."""
    # sys.stdin would hold a lock that the interpreter needs on exit.
    while os.read(0, 1):
        pass
    # A signal to the process may miss the main thread and leave its browser command running.
    signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
    time.sleep(45)  # statement_batch.py kills amex.py after 60 seconds
    try:
        os.write(1, json.dumps(dict(unconfirmed_login=unconfirmed_login, unsolved=unsolved)).encode())
    finally:
        os._exit(1)


def main():
    signal.signal(signal.SIGTERM, stop)
    args = sys.argv[1:]
    if args not in (['--transactions'], ['--statements']):
        raise SystemExit('Expected an explicit Amex reader mode from amex.py')
    transactions_only = args == ['--transactions']
    credentials = json.loads(sys.stdin.readline())
    threading.Thread(target=watch_input, daemon=True).start()
    if transactions_only:
        if credentials != {} and credentials.get('start') != 'batch' and not (
                site.CARD_LOGIN and credentials.get('start') == 'automatic'):
            raise SystemExit('Unexpected credentials for Amex session read')
    elif (not isinstance(credentials, dict)
          or credentials.get('start') not in ('batch', 'setup')
          and not (site.CARD_LOGIN and credentials.get('start') == 'automatic')
          or not all(isinstance(credentials.get(key), str) and credentials[key]
                     for key in ('amex_user', 'amex_password'))):
        raise SystemExit('Amex statements require an authorized wrapper request')
    try:
        data = read(credentials, transactions_only=transactions_only)
    except BaseException:
        # The wrapper keeps automatic reads paused unless this rules out an open login.
        print(json.dumps(dict(unconfirmed_login=unconfirmed_login, unsolved=unsolved)))
        raise
    print(json.dumps(data))


if __name__ == '__main__':
    main()
