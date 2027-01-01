const el = id => document.getElementById(id)
function node(tag,text='',cls=''){
  const x = document.createElement(tag)
  x.textContent = text
  x.className = cls
  return x
}
function button(label,action,active=false){
  const b=node('button',label,active?'active':'')
  b.onclick=action
  return b
}
// One sentence introduces a page. The rest waits here until someone asks for it.
function explain(...texts){
  const box=node('details','','explain')
  box.append(node('summary','So funktioniert es'),...texts.map(text=>node('p',text)))
  return box
}
// Rebuilding a panel must not send keyboard focus back to the start of the page.
// Return to the same place if the label matches, else to that label, else to the place.
function keepFocus(root,build,fallback){
  const controls=()=>[...root.querySelectorAll('button,summary')]
  const focused=root.contains(document.activeElement)?document.activeElement:null
  const label=focused?.textContent,index=controls().indexOf(focused)
  build()
  if(!focused||root.contains(document.activeElement))return
  const next=controls()
  const same=x=>x?.textContent===label
  const target=!root.hidden&&(same(next[index])?next[index]:next.find(same)||next[index])||fallback
  target?.focus({preventScroll:true})
}
// A live region announces every write, even one with the same text.
function announce(text,region=el('info'),failed=false){
  if(region.textContent!==text)region.textContent=text
  region.classList.toggle('failed',failed)
}
// Without any data the page has nothing to operate. Its status line is inert as well.
function showFailure(text){
  const box=el('failed'),focused=box.contains(document.activeElement)
  box.hidden=!text
  document.querySelector('main').hidden=!!text
  for(const part of document.querySelectorAll('.modes,.search,#bankRefresh'))part.inert=!!text
  if(text)announce(text,box.firstChild)
  else if(focused)el('list').focus({preventScroll:true})
}
const currencies=new Map()
const decimalFormat=new Intl.NumberFormat('de-DE',{minimumFractionDigits:2,maximumFractionDigits:20})
function euros(v,c){
  if(v==null||String(v).trim()===''||!Number.isFinite(Number(v)))return '–'
  if(!currencies.has(c)){
    try{currencies.set(c,new Intl.NumberFormat('de-DE',{style:'currency',currency:c}).format)}
    catch{currencies.set(c,n=>decimalFormat.format(n)+(c?' '+c:''))}
  }
  return currencies.get(c)(v)
}
function informational(row){
  return row?.planned&&row.categorization!==true||!!row?.statement_summary||row?.observation_only===true
}
function isTransfer(row){
  return row.transfer??(row.category[0]==='Umbuchungen')
}
function lacksCategory(row){
  return !isTransfer(row)&&!row.category.length&&!row.category_optional&&row.categorization!==false&&!informational(row)
}
// Do not attach BigInts to the serializable ledger. A replacement row can be
// collected independently, and mutable subtotal objects may change amount.
const decimals=new WeakMap()
function decimalParts(item){
  const amount=item.amount,cached=decimals.get(item)
  if(cached&&cached.amount===amount)return cached
  const raw=String(amount).trim()
  const match=/^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(raw)
  if(!match||!match[2]&&!match[3]||!Number.isFinite(Number(raw)))return
  const fraction=match[3]||'',exp=Number(match[4]||0)
  if(Math.abs(exp)>1000)return
  const places=fraction.length-exp
  let units=BigInt(match[1]+match[2]+fraction)
  if(places<0)units*=10n**BigInt(-places)
  const parts={amount,units,scale:Math.max(0,places)}
  decimals.set(item,parts)
  return parts
}
function decimalSum(items){
  // Align each distinct precision once, even when a group mixes cents,
  // whole units and higher precision values.
  let sum=0n,scale=-1,other
  for(const item of items){
    const parts=decimalParts(item)
    if(!parts)return 'NaN'
    if(scale<0)scale=parts.scale
    if(scale===parts.scale)sum+=parts.units
    else{
      other??=new Map()
      other.set(parts.scale,(other.get(parts.scale)??0n)+parts.units)
    }
  }
  if(scale<0)return '0'
  if(other)for(const [places,units] of other){
    if(places>scale){
      sum*=10n**BigInt(places-scale)
      scale=places
    }
    sum+=places===scale?units:units*10n**BigInt(scale-places)
  }
  const digits=String(sum<0n?-sum:sum).padStart(scale+1,'0')
  return (sum<0n?'-':'')+(scale?digits.slice(0,-scale)+'.'+digits.slice(-scale):digits)
}
// One element per currency. A dot between them would stand next to a minus sign.
function totals(items){
  const groups=new Map()
  for(const entry of items){
    if(entry.planned||informational(entry))continue
    if(!groups.has(entry.currency))groups.set(entry.currency,[])
    groups.get(entry.currency).push(entry)
  }
  return [...groups].flatMap(([currency,rows],i)=>[i?' ':'',node('span',euros(decimalSum(rows),currency),'sum')])
}
const day=new Intl.DateTimeFormat('de-DE',{dateStyle:'medium'})
// Banks also report value dates such as 30 February. Show calendar dates as sent.
const date=d=>{
  const parts=/^(\d{4})-(\d{2})-(\d{2})(?:T12:00:00)?$/.exec(d)
  return parts?parts[3]+'.'+parts[2]+'.'+parts[1]:day.format(new Date(d))
}
const path=c=>c.join(' › ')
const labels={
  booking_date:'Datum',value_date:'Wertstellung',account:'Konto',party:'Empfänger / Auftraggeber',name:'Name',
  purpose:'Verwendungszweck',category:'Kategorie',amount:'Betrag',status:'Status',assignment:'Zuordnung',
  counterparty_account:'Gegenkonto',counterparty_bank:'BIC',comment:'Kommentar',
  booking_text:'Buchungstext',end_to_end_reference:'End-to-End-Referenz',
  mandate_reference:'Mandatsreferenz',creditor_id:'Gläubiger-ID',return_reason:'Rückgabegrund',source:'Quelle'
}
const defaults=['booking_date','party','category','amount']
const weekday=new Intl.DateTimeFormat('de-DE',{weekday:'long',day:'numeric',month:'long',year:'numeric'})
const storage='bank-sinatra.columns'
let columns=defaults.slice()
try{
  const saved=JSON.parse(localStorage.getItem(storage))
  if(Array.isArray(saved)&&saved.includes('amount')&&saved.every(k=>Object.hasOwn(labels,k)))columns=saved
}catch{}
try{
  if(!columns.includes('category')&&!localStorage.getItem('bank-sinatra.columns-v2'))columns.splice(columns.indexOf('amount'),0,'category')
}catch{}
const advanced=window.createBankFilters(el('advancedFilters'),()=>filterChanged())
let mode='transactions'
// The row of the evaluation whose bookings are listed while mode is 'drill'.
let drill=null
const prefs={}
function loadPrefs(){
  let saved
  try{saved=JSON.parse(localStorage.getItem('bank-sinatra.view'))}catch{}
  for(const key of Object.keys(prefs))delete prefs[key]
  // Every save used to include chart:true, so only a hidden chart was a choice.
  if(saved?.chart===true&&!saved.version)delete saved.chart
  Object.assign(prefs,{density:'compact'},saved,{version:2})
  document.documentElement.dataset.density=prefs.density
}
loadPrefs()
// Every save writes all settings. Adopt those of another tab first, or the next
// save here would revert them. Each tab keeps its own profile.
function adoptPrefs(){
  const before=JSON.stringify(prefs),own=prefs.profile
  loadPrefs()
  if(own==null)delete prefs.profile
  else prefs.profile=own
  if(!data||JSON.stringify(prefs)===before)return
  profileBar()
  render(false)
}
window.addEventListener('storage',event=>{
  if(!locked&&event.key==='bank-sinatra.view')adoptPrefs()
})
let unboundDepot=false
let data,opening,account='',accountKey='',category=[],filter='all',year=new Date().getFullYear()
let shown=[],sort='booking_date',direction=-1,cursor=-1,anchor=-1
const selected=new Set()
function popup(title){
  if(!el('themeHolder').contains(el('theme')))el('themeHolder').append(el('theme'))
  el('heading').textContent=title
  el('content').replaceChildren()
  el('popup').scrollTop=0
  // Moving on inside an open dialog removes the control that had focus.
  if(el('popup').open)el('heading').focus({preventScroll:true})
  else el('popup').showModal()
  return el('content')
}
let authVersion,pendingRead,saving=false,reading=false,pageGeneration=0,locked=false
function periodLabel(){
  const [start,end]=advanced.bounds()
  return advanced.isCrossYear()?(start||end?[start?date(start+'T12:00:00'):'…',end?date(end+'T12:00:00'):'…'].join(' – '):'Alle Jahre'):String(year)
}
function yearOptions(){
  const across=advanced.isCrossYear(), label=periodLabel()
  const options=data.years.map(y=>new Option(y,y,false,!across&&y===year))
  options.unshift(new Option('Alle Jahre','all',false,across&&label==='Alle Jahre'))
  if(across&&label!=='Alle Jahre')options.unshift(new Option(label,'',true,true))
  el('year').replaceChildren(...options)
  el('year').title=label
}
function filterChanged(){
  if(!data)return
  yearOptions()
  render()
}
function matchesVersion(snapshot,version){
  return snapshot?.version===1&&snapshot.scope===version.scope&&snapshot.revision===version.revision
}
function lockPage(ownerChanged=false){
  if(locked)return
  locked=true
  pageGeneration++
  document.body.hidden=true
  pendingRead?.abort()
  const removal=bankCache.discard(ownerChanged)
  el('popup').close()
  document.querySelector('.bf-dialog').close()
  clearTimeout(confirmWrite)
  accountsByKey.clear()
  profile=members=undefined
  authVersion=data=opening=undefined
  account=accountKey=''
  category=[]
  drill=null
  discardTransactions()
  advanced.dispose()
  bankCategories.dispose()
  bankViews.dispose()
  document.body.replaceChildren()
  // A blocked IndexedDB connection must not prevent reauthentication.
  const redirect=()=>location.replace('/')
  if(removal)Promise.race([removal,new Promise(resolve=>setTimeout(resolve,500))]).then(redirect,redirect)
  else redirect()
}
function checkedOwner(payload,scope=data?.scope){
  // Some writes return {} and require a fresh GET. An explicit change of
  // owner, however, must lock the old view even if the next GET would fail.
  if(scope&&payload?.scope!=null&&payload.scope!==scope){
    lockPage(true)
    throw Error('Owner changed')
  }
  return payload
}
const whole=new Intl.NumberFormat('de-DE').format
function counted(n,one,many){
  return whole(n)+' '+(n===1?one:many)
}
function encodeBody(body){
  const json=JSON.stringify(body)
  if(new TextEncoder().encode(json).length>2097152)throw Object.assign(Error('Payload too large'),{status:413})
  return json
}
async function request(endpoint,signal,body){
  if(locked)throw Error('Viewer locked')
  const options={cache:'no-store',mode:'same-origin',redirect:'error',signal}
  if(body)Object.assign(options,{method:'POST',headers:{'Content-Type':'application/json'},body:encodeBody(body)})
  // Use the same observation-aware scope for snapshots, version checks and writes.
  if(['version','data','category','categories','filters','read','transfer'].includes(endpoint.split('?',1)[0]))
    endpoint+=(endpoint.includes('?')?'&':'?')+'observations=1'
  const first=endpoint==='version?observations=1'&&!body?bankCache.takeVersion(signal):null
  const response=(await first)??await fetch('/api/v1/'+endpoint,options)
  if([401,403].includes(response.status))lockPage()
  if(!response.ok)throw Object.assign(Error('Request failed'),{status:response.status})
  return response
}
async function versionForOwner(signal,scope=(data||opening)?.scope){
  const version=checkedOwner(await (await request('version',signal)).json(),scope)
  if(version.version!==1||typeof version.scope!=='string'||!version.scope||
     typeof version.revision!=='string'||!version.revision)throw Error('Missing version')
  if(!partYears(version)){
    delete version.parts
    delete version.header
  }
  return version
}
function partYears(version){
  const parts=version?.parts
  if(!parts||typeof parts!=='object'||Array.isArray(parts)||typeof version.header!=='string'||!version.header)return
  const years=Object.keys(parts).sort().reverse()
  if(years.every(y=>/^[0-9]{4}$/.test(y)&&y!=='0000'&&typeof parts[y]==='string'&&parts[y]))return years
}
function sameYears(values,years){
  return Array.isArray(values)&&values.length===years.length&&values.every((v,i)=>v===Number(years[i]))
}
function sameContent(version,previous){
  const years=partYears(version)
  return years&&previous?.scope===version.scope&&previous.header===version.header&&
    Object.keys(previous.parts||{}).length===years.length&&years.every(y=>previous.parts?.[y]===version.parts[y])
}
// Parse completed booking years during transfer. The enclosing object, owner
// and revision are checked before any of these rows are handed to the UI.
async function decodeHistory(response){
  if(response.headers.get('Bank-Sinatra-Rows')!=='years-v1'||!response.body?.getReader)return response.json()
  const reader=response.body.getReader(),decoder=new TextDecoder('utf-8',{fatal:true})
  const rows=[]
  let header,tail=''
  try{
    while(true){
      const {done,value}=await reader.read()
      if(done)break
      const chunk=decoder.decode(value,{stream:true})
      let start=0
      for(let end=chunk.indexOf('\n');end>=0;end=chunk.indexOf('\n',start)){
        const line=tail+chunk.slice(start,end)
        if(header===undefined)header=line
        else if(line){
          if(rows.length&&line[0]!==',')throw Error('Missing booking separator')
          const block=JSON.parse('['+(rows.length?line.slice(1):line)+']')
          for(const row of block)rows.push(row)
        }
        start=end+1
        tail=''
      }
      tail+=chunk.slice(start)
    }
    const snapshot=JSON.parse(header+tail+decoder.decode())
    if(!Array.isArray(snapshot.rows)||snapshot.rows.length)throw Error('Unexpected booking layout')
    snapshot.rows=rows
    return snapshot
  }finally{reader.releaseLock()}
}
async function requestSnapshot(signal,version,missing,pin=true){
  let endpoint='data?year='+String(year).padStart(4,'0')+'&from_year=0001&to_year=9999'
  if(pin)endpoint+='&revision='+encodeURIComponent(version.revision)
  if(missing)endpoint+='&row_years='+missing.join(',')
  const response=await request(endpoint,signal)
  return checkedOwner(await (pin?decodeHistory(response):response.json()),version.scope)
}
function checkSnapshot(snapshot,version,years,requested){
  if(!matchesVersion(snapshot,version)||!Array.isArray(snapshot.rows)||!sameYears(snapshot.years,years)||
      !sameYears(snapshot.loaded_years,requested))throw Error('Inconsistent snapshot')
}
async function assemble(version,years,signal){
  let parts=new Map()
  if(!data)parts=await bankCache.restore(version)
  else if(authVersion?.scope===version.scope&&partYears(authVersion)){
    const prior=bankCache.split(data.rows,Object.keys(authVersion.parts))
    for(const y of years)if(authVersion.parts[y]===version.parts[y])parts.set(y,prior.get(y))
    if(authVersion.header===version.header)parts.set('header',bankCache.headerOf(data))
  }
  signal.throwIfAborted()
  const missing=years.filter(y=>!parts.has(y))
  let header=parts.get('header')
  if(missing.length||!header){
    const snapshot=await requestSnapshot(signal,version,missing.length===years.length?null:missing)
    checkSnapshot(snapshot,version,years,missing)
    header=bankCache.headerOf(snapshot)
    for(const [y,rows] of bankCache.split(snapshot.rows,missing))parts.set(y,rows)
  }
  if(header.version!==1||!sameYears(header.years,years))throw Error('Incomplete snapshot header')
  const rows=[]
  for(const y of years){
    const group=parts.get(y)
    if(!Array.isArray(group))throw Error('Missing booking year')
    for(const row of group)rows.push(row)
  }
  return {...header,scope:version.scope,revision:version.revision,rows,loaded_years:header.years.slice()}
}
// The first page belongs to the online version response. It never participates
// in year assembly, aggregation, edits or storage.
function showRecent({version,scope,revision},page){
  if(!Array.isArray(page.accounts)||el('search').value)return
  const profiles=page.profiles||[]
  const index=Math.max(0,profiles.findIndex(p=>p.name===prefs.profile))
  const rows=page.pages?.[index]
  if(!Array.isArray(rows)||!rows.length)return
  opening={version,scope,revision,profiles,accounts:page.accounts,seen:new Set()}
  resolveProfile()
  shown=rows.filter(inProfile)
  insertPlanned(shown,plannedTransfers())
  recentStatus()
  setOpening(true)
  profileBar()
  accountList()
  el('bankRefresh').hidden=!page.fints_refresh
  el('title').textContent='Alle Konten'
  el('balance').replaceChildren(...totals(profileAccounts().flatMap(a=>a.balances||[])))
  el('caption').textContent=counted(profileAccounts().length,'Konto','Konten')+' · Aktuelle Kontostände'
  el('chart').replaceChildren(node('span','Verlauf wird geladen …'))
  el('chart').classList.toggle('reserve',prefs.chart??!phone.matches)
  el('year').replaceChildren(new Option('Alle Jahre','all'))
  document.querySelector('main').inert=false
  table(null)
}
function recentStatus(){
  listStatus=el('search').value?'Die Suche startet, sobald der Verlauf vollständig ist.':
    'Neueste Buchungen · Gesamter Verlauf wird geladen …'
  announce(listStatus)
}
function setOpening(on){
  document.querySelector('main').toggleAttribute('data-opening',on)
  for(const item of document.querySelectorAll('aside,.toolbar,.modes,#settings,#bankRefresh,#head'))
    item.inert=on
}
async function loadSnapshot(signal,force){
  let version=await versionForOwner(signal)
  signal.throwIfAborted()
  if(version.recent){
    const page=version.recent
    delete version.recent
    if(!data&&!opening)showRecent(version,page)
  }
  if(!force&&(matchesVersion(data,version)||sameContent(version,authVersion))){
    const changed=authVersion.revision!==version.revision||!authVersion.parts
    data.revision=version.revision
    authVersion=version
    if(changed||bankCache.needsRefresh())bankCache.schedule(version,data)
    if(advanced.rollForward()){
      yearOptions()
      render(false)
    }
    if(el('info').dataset.offline){
      delete el('info').dataset.offline
      if(list.hidden)bankViews.overview()
      else announce(listStatus)
    }
    return true
  }
  let snapshot
  for(let attempt=0;attempt<2&&!snapshot;attempt++){
    const years=partYears(version)
    if(!years)break
    try{snapshot=await assemble(version,years,signal)}
    catch(error){
      signal.throwIfAborted()
      if(error.status!==409||attempt===1){
        if(error.status&&error.status!==409)throw error
        break
      }
      version=await versionForOwner(signal,version.scope)
    }
  }
  if(!snapshot){
    // No part support, incomplete cache/response or a second revision race.
    // Retry a complete range and validate the version that actually arrived.
    signal.throwIfAborted()
    snapshot=await requestSnapshot(signal,version,null,false)
    if(!matchesVersion(snapshot,version))version=await versionForOwner(signal,version.scope)
    const years=partYears(version)||snapshot.years
    checkSnapshot(snapshot,version,years,years)
  }
  signal.throwIfAborted()
  bankCache.schedule(version,snapshot)
  delete el('info').dataset.offline
  const initial=!data
  const recent=opening
  if(recent){
    checkedOwner(snapshot,recent.scope)
    opening=undefined
    setOpening(false)
  }
  authVersion=version
  data=snapshot
  if(!data.years.includes(year))year=data.years[0]||year
  el('bankRefresh').hidden=!data.fints_refresh
  updateRefreshBadge()
  resolveProfile()
  if(!profileAccounts().some(isCurrentAccount)&&!data.holdings?.some(d=>matchesDepot(d))){
    account=accountKey=''
    unboundDepot=false
  }
  advanced.update(data,year)
  indexTransactions()
  yearOptions()
  sidebar()
  document.querySelector('main').inert=false
  if(initial)showFailure('')
  const same=recent&&matchesVersion(recent,version)&&!el('search').value&&
    [...selected].every(i=>byKey.get(shown[i].key))
  render(initial&&!same)
  if(recent?.seen.size&&matchesVersion(recent,version))
    setRead([...recent.seen].map(key=>byKey.get(key)).filter(Boolean),true)
  return true
}
function follows(base,result){
  return result?.scope===base.scope&&result.previous_revision===base.revision&&
    typeof result.revision==='string'&&!!result.revision
}
// Category writes can replace complete rows but never insert, remove or move
// bookings. Stage both responses when creating and assigning in one action.
function mergeDelta(base,result){
  if(!base||!follows(base,result)||!Array.isArray(result.rows)||
     !Array.isArray(result.categories)||!result.categories.every(Array.isArray)||
     !Array.isArray(result.filters))return
  const changes=new Map()
  for(const row of result.rows){
    const original=byKey.get(row?.key)
    if(!original||changes.has(row.key)||!Array.isArray(row.category)||row.read!==original.read||
       row.account!==original.account||row.source!==original.source||typeof row.manual!=='boolean'||
       row.observation_only!==original.observation_only||row.statement_summary!==original.statement_summary||
       row.account_key!==original.account_key||row.booking_date!==original.booking_date||
       row.currency!==original.currency||row.amount!==original.amount||row.booked!==original.booked)return
    changes.set(row.key,row)
  }
  const rows=changes.size?base.rows.map(r=>changes.get(r.key)||r):base.rows
  return {...base,rows,revision:result.revision,categories:result.categories,filters:result.filters}
}
function acceptDelta(snapshot,rulesChanged){
  const changedRows=snapshot.rows!==data.rows
  const changedTree=JSON.stringify(snapshot.categories)!==JSON.stringify(data.categories)||
    JSON.stringify(snapshot.filters)!==JSON.stringify(data.filters)
  if(!changedTree)snapshot.categories=data.categories
  data=snapshot
  if(changedRows)indexRows()
  if(changedTree){
    advanced.update(data,year)
  }
  if(changedTree||rulesChanged)categoryTree()
  render(false)
  cacheRevision(snapshot.revision)
}
function cacheRevision(revision){
  data.revision=revision
  // The POST confirmed the delta but supplied no new fingerprints. Wait
  // for a matching authenticated version before persisting this state.
  authVersion={...authVersion,revision,parts:null,header:null}
  bankCache.invalidate()
  clearTimeout(confirmWrite)
  confirmWrite=setTimeout(checkVersion,700)
}
let confirmWrite,writeQueue=Promise.resolve()
function refresh(change,requested,background=false){
  if(!change)return synchronize(null,requested,background)
  const write=()=>{
    // A batch that starts now is sent as it is. Later marks open a new one.
    if(waitingRead===change.body)waitingRead=null
    return synchronize(change,requested,false)
  }
  writeQueue=writeQueue.then(write,write)
  return writeQueue
}
async function synchronize(change,requested,background){
  if(locked||saving||background&&pendingRead)return false
  const generation=pageGeneration
  pendingRead?.abort()
  const controller=pendingRead=new AbortController()
  const {signal}=controller
  const timer=setTimeout(()=>controller.abort(),30000)
  const info=el('info')
  saving=!!change
  reading=change?.endpoint==='read'
  let saved=false,created=false
  // Read marks follow every selection and scroll. Only report their errors.
  if(change&&!reading)announce('Änderung wird gespeichert …')
  try{
    if(change){
      const read=change.endpoint==='read'
      const body=read?change.body:{...change.body,delta:true}
      let base=data
      if(change.create){
        encodeBody(body)
        const response=await request('categories',signal,{category:change.create,delta:true})
        created=true
        base=mergeDelta(data,checkedOwner(await response.json()))
      }
      const response=await request(change.endpoint,signal,body)
      saved=true
      const result=checkedOwner(await response.json())
      if(read){
        if(follows(data,result)&&body.keys.every(key=>byKey.get(key)?.read===!body.read)){
          for(const key of body.keys)byKey.get(key).read=body.read
          cacheRevision(result.revision)
          updateReadState(body)
          return true
        }
      }else{
        const snapshot=mergeDelta(base,result)
        if(snapshot){
          acceptDelta(snapshot,[body,...body.changes||[]].some(c=>c.rule))
          return true
        }
      }
    }
    if(requested&&data?.years.includes(requested)){
      year=requested
      advanced.selectYear(year)
    }
    const ok=await loadSnapshot(signal,!background)
    if(ok&&!document.hidden&&generation===pageGeneration)document.body.hidden=false
    return ok
  }catch(error){
    if(locked||controller!==pendingRead)return false
    if(change&&!signal.aborted&&error.status!==413){
      try{if(await loadSnapshot(signal,true)&&saved)return true}catch{}
    }
    if(!change){
      info.dataset.offline='true'
      if(document.body.hidden)document.documentElement.dataset.offline='true'
    }
    // The next background check must not replace the message about a failed save.
    if(change||!info.classList.contains('failed'))announce(saved?'Gespeichert. Die Ansicht wird in Kürze aktualisiert.':
      error.status===413?'Die Auswahl ist zu groß. Bitte wähle weniger Buchungen aus.':
      created&&error.status?'Kategorie angelegt, aber die Buchungen konnten nicht zugeordnet werden. Bitte prüfe die Auswahl.':
      created?'Kategorie angelegt. Bitte prüfe, ob die Buchungen zugeordnet wurden.':
      error.status===409?'Die Daten wurden inzwischen aktualisiert. Bitte prüfe die Auswahl.':
      change&&error.status?'Die Änderung konnte nicht gespeichert werden. Bitte prüfe die Auswahl.':
      change?'Ob die Änderung gespeichert wurde, ist unklar. Bitte prüfe die Auswahl.':
      'Daten derzeit nicht erreichbar. Neuer Versuch in Kürze.',info,!saved)
    if(!data){
      document.querySelector('main').inert=true
      if(opening)opening.seen.clear()
      showFailure('Daten derzeit nicht erreichbar. Bitte prüfe die Verbindung zum Server.')
    }
    return false
  }finally{
    clearTimeout(timer)
    if(pendingRead===controller){
      saving=reading=false
      pendingRead=null
      if((change||generation!==pageGeneration)&&document.body.hidden)checkVersion()
    }
  }
}
function checkVersion(){
  if(locked||document.hidden||saving||pendingRead)return
  delete document.documentElement.dataset.offline
  refresh(null,null,true)
}
window.addEventListener('focus',checkVersion)
window.addEventListener('online',checkVersion)
document.addEventListener('visibilitychange',checkVersion)
window.addEventListener('pagehide',()=>{
  if(locked)return
  pageGeneration++
  document.body.hidden=true
  el('popup').close()
  document.querySelector('.bf-dialog').close()
})
window.addEventListener('pageshow',event=>{
  if(!event.persisted)return
  if(!locked)adoptPrefs()
  checkVersion()
})
setInterval(checkVersion,20000)
function matchesDepot(d,name=account,key=accountKey,unbound=unboundDepot){
  if(!inProfile(d))return false
  if(unbound||d.unbound)return unbound&&d.unbound===true&&d.account===name
  if(d.account_key)return d.account_key===key
  return !!name&&d.account===name&&(!key||data.accounts.filter(a=>a.name===name).length===1)
}
function isCurrentAccount(a){
  if(unboundDepot)return false
  return accountKey?a.account_key===accountKey:
    a.name===account&&data.accounts.filter(candidate=>candidate.name===account).length===1
}
function accountLabel(a){
  const alias=accountsByKey.get(a.account_key)?.display_name
  if(alias)return alias
  const name=a.account||a.name
  const {accounts}=data||opening
  if(!name||accounts.filter(x=>x.name===name).length<2)return name
  const group=path(a.group_path||[])
  const peers=accounts.filter(x=>x.name===name&&path(x.group_path||[])===group)
  const suffix=peers.length>1?' #'+(1+peers.findIndex(x=>x.account_key===a.account_key)):''
  return [name+suffix,group].filter(Boolean).join(' · ')
}
const accountsByKey=new Map()
let profile, members
function categoriesEnabled(){
  return profile?.categorization!==false
}
function profileColumn(k){
  return categoriesEnabled()||!['category','assignment'].includes(k)
}
function resolveProfile(){
  const source=data||opening
  accountsByKey.clear()
  for(const a of source.accounts)accountsByKey.set(a.account_key,a)
  profile=source.profiles?.find(p=>p.name===prefs.profile)||source.profiles?.[0]
  members=profile?new Set(profile.accounts):null
  for(const id of ['tree','breakdown'])el(id).hidden=!categoriesEnabled()
  if(!categoriesEnabled()){
    category=[]
    if(quickName()==='open')filter='all'
    if(mode==='breakdown'||mode==='drill')mode='transactions'
    drill=null
  }
}
function inProfile(item){
  return !members||(item.account_key?members.has(item.account_key):profile===(data||opening).profiles[0])
}
function profileAccounts(){
  return profile?profile.accounts.map(key=>accountsByKey.get(key)).filter(Boolean):(data||opening).accounts
}
function leaveAccount(){
  if(accountKey)setRead(data.rows.filter(r=>r.account_key===accountKey),true)
}
function activateProfile(next){
  prefs.profile=next.name
  bankViews.save()
  resolveProfile()
  advanced.update(data,year)
  indexProfileBalances()
}
function profileBar(){
  const nav=el('profiles')
  const {profiles}=data||opening
  if(nav.childElementCount!==(profiles?.length||0))nav.replaceChildren()
  nav.hidden=!profiles?.length
  if(nav.hidden)return
  const unread=new Map()
  if(data)for(const r of data.rows)if(!r.read&&!informational(r))unread.set(r.account_key,(unread.get(r.account_key)||0)+1)
  for(const [index,p] of profiles.entries()){
    const b=nav.children[index]||button(p.name)
    b.textContent=p.name
    b.classList.toggle('active',p===profile)
    b.onclick=()=>{
      if(p===profile)return
      leaveAccount()
      activateProfile(p)
      account=accountKey=''
      unboundDepot=false
      category=[]
      mode='transactions'
      sidebar()
      render()
    }
    b.setAttribute('aria-pressed',String(p===profile))
    const count=p.accounts.reduce((sum,key)=>sum+(unread.get(key)||0),0)
    if(count&&(prefs.badges?.[p.name]??p.badge)){
      const badge=node('b',whole(count))
      badge.title=badge.textContent+' ungelesen'
      b.append(badge)
    }
    if(!b.isConnected)nav.append(b)
  }
}
function sidebar(){
  profileBar()
  keepFocus(el('accounts'),accountList)
  categoryTree()
}
function foldedGroups(name){
  const key='bank-sinatra.folded.'+name
  let closed=new Set()
  try{closed=new Set(JSON.parse(localStorage.getItem(key)))}catch{}
  return {closed,save(){
    try{localStorage.setItem(key,JSON.stringify([...closed]))}catch{}
  }}
}
const accountFolds=foldedGroups('accounts')
const categoryFolds=foldedGroups('categories')
function categoryTree(){
  keepFocus(el('categories'),()=>bankCategories.render(el('categories')))
}
function setCurrent(b,on){
  b.classList.toggle('active',on)
  b.setAttribute('aria-current',String(on))
}
function accountList(){
  const nav=el('accounts')
  nav.replaceChildren()
  function add(parent,name,balances=[],updated,key='',label=name,unbound=false){
    const depot=data?.holdings?.some(d=>matchesDepot(d,name,key,unbound))
    const b=button('',()=>{
      if(accountKey!==key)leaveAccount()
      unboundDepot=unbound
      account=name
      accountKey=key
      mode=depot?'trend':'transactions'
      for(const entry of nav.querySelectorAll('button:not(.accountGroup)'))setCurrent(entry,entry===b)
      render()
    })
    setCurrent(b,unboundDepot===unbound&&(accountKey?key===accountKey:account===name&&!key))
    b.classList.toggle('depot',!!depot)
    const icon=node('span','','accountIcon')
    icon.classList.add(!name?'all':b.classList.contains('depot')?'securities':/visa|amex|mastercard|credit|advanzia|karte/i.test(name)?'card':/spar|tagesgeld|festgeld/i.test(name)?'saving':'bank')
    b.append(icon,node('span',label||'Alle Konten'))
    b.title=label||'Alle Konten'
    if(updated)b.title+=' · Stand vom '+date(updated)
    const totals=node('span')
    for(const x of balances)totals.append(node('b',euros(x.amount,x.currency),Number(x.amount)<0?'negative':''))
    b.append(totals)
    parent.append(b)
  }
  add(nav,'')
  const groups=new Map()
  const accountsInProfile=profileAccounts()
  const standalone=new Set()
  for(const d of data?.holdings||[]){
    if(!inProfile(d)||accountsInProfile.some(a=>matchesDepot(d,a.name,a.account_key,false)))continue
    const key=JSON.stringify([!!d.unbound,d.account_key,d.account])
    if(standalone.has(key))continue
    standalone.add(key)
    add(nav,d.account,[],d.as_of,d.account_key||'',d.account,!!d.unbound)
  }
  for(const a of accountsInProfile){
    const label=a.display_group||path(a.group_path||[a.group])
    if(!groups.has(label))groups.set(label,[])
    groups.get(label).push(a)
  }
  for(const [label,accounts] of groups){
    const key=JSON.stringify([profile?.name,label])
    const body=node('div','','accountItems')
    const arrow=node('span')
    const heading=button('',()=>{
      if(body.hidden)accountFolds.closed.delete(key)
      else accountFolds.closed.add(key)
      accountFolds.save()
      update()
    })
    function update(){
      body.hidden=accountFolds.closed.has(key)
      arrow.textContent=body.hidden?'▸':'▾'
      heading.setAttribute('aria-expanded',String(!body.hidden))
    }
    const sums=node('span')
    const balances=new Map()
    for(const a of accounts){
      add(body,a.name,a.balances,a.updated,a.account_key,accountLabel(a))
      for(const entry of a.balances){
        if(!balances.has(entry.currency))balances.set(entry.currency,[])
        balances.get(entry.currency).push(entry)
      }
    }
    for(const [currency,entries] of balances){
      const amount=decimalSum(entries)
      sums.append(node('b',euros(amount,currency),Number(amount)<0?'negative':''))
    }
    heading.className='accountGroup'+(accounts[0].display_group?' customSection':'')
    heading.append(arrow,node('span',label),sums)
    update()
    nav.append(heading,body)
  }
}
function createCategory(assign,option){
  const assigning=typeof assign==='function'
  const panel=popup('Neue Kategorie')
  const form=node('form'),input=node('input')
  input.required=true
  input.maxLength=200
  input.placeholder='Name'
  input.setAttribute('aria-label','Name der Kategorie')
  const parent=node('select')
  parent.setAttribute('aria-label','Übergeordnete Kategorie')
  parent.add(new Option('Hauptkategorie',''))
  const ordered=bankCategories.ordered(data.categories)
  ordered.forEach((c,i)=>parent.add(new Option('Unter '+path(c),i)))
  form.append(parent,input,...option?[option]:[],node('button',assigning?'Anlegen und zuordnen':'Anlegen','active'))
  form.onsubmit=e=>{
    e.preventDefault()
    if(!input.value.trim())return
    const base=parent.value===''?[]:ordered[parent.value]
    if(!base.length&&input.value.trim()==='Umbuchungen'){
      input.setCustomValidity('Umbuchungen ist ein Buchungsfilter.')
      input.reportValidity()
      input.oninput=()=>input.setCustomValidity('')
      return
    }
    el('popup').close()
    const category=[...base,input.value.trim()]
    if(assigning)assign(category,true)
    else refresh({endpoint:'categories',body:{category}})
  }
  panel.append(form)
  input.focus()
}
function sourceLabel(source){
  switch(source){
    case 'PSD2':case 'FinTS':return 'Bankabruf ('+source+')'
    case 'Portal':return 'Online-Portal'
    case 'MoneyMoney':return 'Import aus MoneyMoney'
    case 'Kontenexport':return 'Kontostand'
    default:return source||'Unbekannt'
  }
}
// Show the age only once a weekly read is overdue. Count calendar days at the bank.
function plannedStatus(stamp){
  if(Date.now()-Date.parse(stamp)<=8*86400000)return 'Geplant'
  const days=Math.round((Date.parse(bankDay.format(new Date(stamp)))-Date.parse(bankDay.format()))/86400000)
  return 'Geplant · Stand '+new Intl.RelativeTimeFormat('de').format(days,'day')
}
function value(r,k){
  switch(k){
    case 'booking_date':case 'value_date':return r[k]?date(r[k]+'T12:00:00'):''
    case 'account':return accountLabel(r)
    case 'amount':return (r.statement_summary?'Abrechnung · ':'')+euros(r.amount,r.currency)
    case 'purpose':return r.purpose==='Trade Republic · Buchung ohne Verwendungszweck'?
      'Kein Verwendungszweck von der Bank übermittelt':r.purpose||''
    case 'booking_text':return r.booking_text==='Payment'?'Zahlung':r.booking_text==='Purchase'?'Kauf':
      r.booking_text==='Transfer'?'Übertragung':r.booking_text==='Refund'?'Erstattung':r.booking_text||''
    case 'party':case 'name':return r.name||value(r,'booking_text')||'–'
    case 'category':return isTransfer(r)&&(!r.category.length||r.category[0]==='Umbuchungen')?'Umbuchung':path(r.category)||'–'
    case 'source':return sourceLabel(r.source)
    case 'status':return r.planned?plannedStatus(r.as_of):r.observation_only?'PayPal-Nachweis':r.booked?'Gebucht':'Vorgemerkt'
    case 'assignment':return isTransfer(r)?'Umbuchung':r.observation_only?'Nicht mitgezählt':r.categorization===false?'':r.statement_summary?'Abrechnungssumme':r.manual?'Manuell':
      r.owner_rule?'Kontoregel '+r.owner_rule:r.filter_conflict?'Widerspruch':r.filter_id?'Bedingungsregel':r.automatic?'Händlerregel':
      r.category.length?'Mit Kategorie':r.suggestion?'Vorschlag':r.category_optional?'Keine Kategorie nötig':'Ohne Kategorie'
    default:return r[k]||''
  }
}
function transferActions(panel,selection){
  const eligible=r=>r.booked&&!r.source_conflict&&!informational(r)&&byKey.get(r.key)===r
  if(selection.length>5000||!selection.every(eligible))return
  const row=selection[0],other=byKey.get(row.pair_key)
  const paired=!!(selection.length===1&&other&&other!==row&&other.pair_key===row.key&&
    eligible(other)&&other.account_key!==row.account_key&&inProfile(other))
  const rows=paired?[row,other]:selection
  const active=rows.every(isTransfer)
  function save(transfer,one_sided=false){
    const changes=rows.map(r=>({key:r.key,previous:isTransfer(r),manual:!!r.transfer_manual,
      previous_one_sided:!!r.transfer_one_sided,transfer,one_sided}))
    refresh({endpoint:'transfer',body:{changes,pair:paired}})
  }
  if(rows.every(r=>r.transfer_unmatched)){
    const confirm=button('Ohne Gegenstelle',()=>save(true,true))
    confirm.title='Bleibt eine Umbuchung, erscheint aber nicht mehr unter „Ohne Gegenbuchung“'
    panel.append(confirm)
  }else if(rows.every(r=>r.transfer_one_sided))panel.append(button('Gegenbuchung wieder suchen',()=>save(true)))
  const label=active?(paired?'Umbuchung für beide aufheben':rows.length>1?'Umbuchungen aufheben':'Umbuchung aufheben'):
    (paired?'Beide als Umbuchung markieren':rows.length>1?'Auswahl als Umbuchung markieren':'Als Umbuchung markieren')
  panel.append(button(label,()=>save(!active)))
  if(rows.some(r=>r.transfer_manual))
    panel.append(button(paired?'Automatik für beide verwenden':'Umbuchung automatisch erkennen',()=>save(null)))
}
// A read mark or a background refresh rebuilds the panel for the same booking.
// Keep its open details and scroll position then.
let inspected
function inspect(){
  const panel=el('inspector'),key=selected.size===1?shown[selected.values().next().value].key:null
  const same=key!=null&&key===inspected
  const open=panel.querySelector('details')?.open,top=panel.scrollTop
  inspected=key
  keepFocus(panel,()=>describeSelection(panel),el('list'))
  if(!same)return
  if(open)panel.querySelector('details').open=true
  panel.scrollTop=top
}
function describeSelection(panel){
  panel.replaceChildren()
  const summary=!selected.size&&informational(shown[cursor])
  panel.hidden=!selected.size&&!summary
  if(el('list').hidden){panel.hidden=true;return}
  announce(listStatus)
  if(panel.hidden)return
  const rows=summary?[shown[cursor]]:Array.from(selected,i=>shown[i])
  const single=rows.length===1
  const r=rows[0]
  const line=node('div','','line')
  const amount=node('b',single?value(r,'amount'):'')
  if(!single)for(const [label,booked] of [['Gebucht',true],['Vorgemerkt',false]]){
    const group=rows.filter(row=>!row.planned&&!!row.booked===booked)
    if(!group.length)continue
    const part=node('span',label+' ','sum')
    part.append(...totals(group))
    amount.append(' ',part)
  }
  line.append(node('strong',single?r.name||accountLabel(r):whole(rows.length)+(rows.some(x=>x.planned)?' Einträge ausgewählt':' Buchungen ausgewählt')),
    amount,
    button('Schließen',()=>{selectAll(false);el('list').focus()}))
  panel.append(line)
  panel.scrollTop=0
  if(single&&r.planned){
    panel.append(node('small',[accountLabel(r),value(r,'booking_text'),'Ausführung am '+value(r,'booking_date'),
      value(r,'assignment'),r.category[0]==='Umbuchungen'?'':path(r.category)].filter(Boolean).join(' · ')))
    if(r.purpose)panel.append(node('p',r.purpose))
    const stamp=new Date(r.as_of).toLocaleString('de-DE',{dateStyle:'medium',timeStyle:'short'})
    panel.append(node('small',(r.source==='FinTS'?'FinTS':sourceLabel(r.source))+' · Stand '+stamp+' · Nicht im Kontostand oder in der Auswertung enthalten.'))
    if(r.ambiguous)panel.append(node('small','Gleichlautende Aufträge lassen sich nicht einzeln zuordnen.'))
  }else if(r.observation_only)panel.append(node('p','Diese Zahlung lief über PayPal und dient nur als Nachweis. In Summen und Auswertungen zählt die Abbuchung auf deinem Bankkonto oder deiner Karte.'))
  else if(summary)panel.append(node('p','Diese Kartenabrechnung zählt in Summen und Auswertungen nicht mit, weil die einzelnen Zahlungen bereits enthalten sind.'))
  if(single&&!r.planned){
    panel.append(node('small',[accountLabel(r),value(r,'booking_date'),value(r,'status'),value(r,'assignment'),r.category[0]==='Umbuchungen'?'':path(r.category)].filter(Boolean).join(' · ')))
    if(r.purpose)panel.append(node('p',value(r,'purpose')))
    if(r.source_conflict)panel.append(node('p','Die Quellen stimmen bei dieser Buchung nicht überein. Sie könnte falsche Angaben enthalten oder doppelt erscheinen. Bitte vergleiche sie mit deinem Kontoauszug.'))
    if(r.pair&&!summary&&!opening){
      const other=byKey.get(r.pair_key)
      const title=(isTransfer(r)?'Gegenbuchung auf ':'Mögliche Gegenbuchung auf ')+(other?accountLabel(other):r.pair)
      panel.append(other?button(title,()=>{
        advanced.reset(false)
        yearOptions()
        mode='transactions'
        unboundDepot=false
        if(other.account_key!==accountKey)leaveAccount()
        if(!inProfile(other))activateProfile(data.profiles.find(p=>p.accounts.includes(other.account_key)))
        account=other.account
        accountKey=other.account_key||''
        category=[]
        filter='all'
        el('search').value=''
        sidebar()
        render()
        choose(shown.indexOf(other))
        lastTop=list.scrollTop
        el('list').focus({preventScroll:true})
      }):node('p',title))
    }
    if(r.transfer_unmatched&&!opening)panel.append(node('p','Keine Gegenbuchung innerhalb von drei Wochen gefunden. Sie kann noch fehlen, oder die Buchung ist keine Umbuchung.'))
    if(r.transfer_one_sided&&!opening)panel.append(node('p',r.transfer_manual?'Als Umbuchung ohne Gegenstelle bestätigt.':
      'Durch eine Kontoregel als Umbuchung ohne Gegenstelle erkannt.'))
    const fields=node('details')
    const also=(r.sources||[]).filter(s=>s!==r.source)
    fields.append(node('summary','Buchungsdetails'),node('p','Quelle · '+sourceLabel(r.source)))
    if(also.length)fields.append(node('p','Weitere Quellen · '+also.map(sourceLabel).join(', ')))
    if(r.enriched_by?.length)fields.append(node('p','Ergänzt durch '+r.enriched_by.map(sourceLabel).join(', ')))
    for(const k of ['value_date','booking_text','counterparty_account','counterparty_bank','mandate_reference','creditor_id','end_to_end_reference','return_reason','comment']){
      if(r[k])fields.append(node('p',labels[k]+' · '+value(r,k)))
    }
    panel.append(fields)
  }
  if(summary||opening)return
  transferActions(panel,rows)
  if(!categoriesEnabled()){
    const read=rows.some(x=>!x.read)
    panel.append(button(read?'Als gelesen markieren':'Als ungelesen markieren',()=>setRead(rows,read)))
    return
  }
  const many=rows.length>5000
  if(many)panel.append(node('small','Du kannst höchstens 5.000 Buchungen gleichzeitig kategorisieren.'))
  if(single&&r.matches)panel.append(node('small','Vorschlag aus '+counted(r.matches,'früheren Buchung','früheren Buchungen')))
  if(single&&!r.booked)panel.append(node('small','Deine Kategorie bleibt erhalten, wenn sich die endgültige Buchung eindeutig zuordnen lässt.'))
  const actions=node('div','','actions')
  panel.append(actions)
  function assign(category){
    refresh({endpoint:'category',body:{key:r.key,year:Number(r.booking_date.slice(0,4)),category,previous:r.category}})
  }
  if(!many)actions.append(button('Kategorie wählen …',pickCategory,true))
  if(single&&!r.category.length&&!r.pair&&r.suggestion?.length)
    actions.append(button('„'+path(r.suggestion)+'“ übernehmen',()=>assign(r.suggestion)))
  const bookings=rows.filter(x=>!x.planned)
  if(bookings.length){
    const read=bookings.some(x=>!x.read)
    actions.append(button(read?'Als gelesen markieren':'Als ungelesen markieren',()=>setRead(bookings,read)))
  }
  if(single&&!r.planned&&r.filter_conflict)actions.append(button('Widerspruch klären',()=>bankCategories.conflicts()))
  if(single&&r.filter_id)actions.append(button('Bedingungsregel bearbeiten',()=>bankCategories.edit(r.category)))
  if(single&&r.manual&&r.category[0]!=='Umbuchungen')actions.append(button('Manuelle Kategorie entfernen',()=>assign(null)))
  if(single&&r.can_rule)actions.append(button(r.rule?'Händlerregel bearbeiten':'Händlerregel anlegen',()=>bankCategories.merchant(r)))
  panel.scrollTop=0
}
function sources(panel){
  const accounts=profileAccounts().filter(a=>!account||isCurrentAccount(a))
  if(!accounts.length){
    panel.append(node('small',account?'Dieses Depot ist keinem Konto eindeutig zugeordnet.':'Keine Konten vorhanden.'))
    return
  }
  const details=node('details','')
  const count=accounts.filter(a=>a.direct).length
  const time=d=>new Date(d).toLocaleString('de-DE',{dateStyle:'medium',timeStyle:'short'})
  const title=a=>a.direct?sourceLabel(a.direct.method)+' · '+time(a.direct.at):'Kein Bankabruf'
  details.append(node('summary',account&&accounts.length?title(accounts[0]):
    'Datenquellen · '+count+' von '+counted(accounts.length,'Konto','Konten')+' mit Bankabruf'))
  for(const a of accounts){
    const row=node('p',accountLabel(a)+' · '+title(a))
    const features={bookings:'Buchungen',balance:'Kontostand',pending:'Vormerkungen',available:'Verfügbarer Betrag',payments:'Zahlungen',expected_balance:'Voraussichtlicher Kontostand',holdings:'Depotpositionen',documents:'Dokumente'}
    if(a.direct?.capabilities)row.append(node('small',a.direct.capabilities.map(k=>features[k]||k).join(' · ')))
    if(a.updated&&(!a.direct||Date.parse(a.updated)!==Date.parse(a.direct.at)))
      row.append(node('small','Kontostand vom '+time(a.updated)))
    details.append(row)
  }
  panel.append(details)
}
function reports(){
  if(data?.private_diagnostics!==true)return
  const panel=popup('Diagnose')
  const checks=data.audit?.checks||[]
  const timestamp=data.audit?.generated_at
  const stand=timestamp?new Date(timestamp).toLocaleString('de-DE',{dateStyle:'medium',timeStyle:'short'}):'unbekannt'
  const cutover=data.audit?.cutover
  const reasons=Array.isArray(cutover?.reasons)?cutover.reasons:[]
  const age=Date.now()-Date.parse(timestamp)
  panel.append(node('h2','Bankabruf und Budget'),node('p',cutover?.ready===false?
    'Prüfungen sind noch offen.':
    cutover?.ready===true&&age>=0&&age<86400000&&!reasons.length?
    'Alle Prüfungen bestanden.':'Der Stand des Vergleichs ist noch offen.'),
    node('small','Letzte Prüfung · '+stand))
  if(reasons.length){
    const list=node('ul')
    for(const reason of reasons){
      const affected=checks.filter(c=>c.code===reason&&c.blocking===true&&c.scope!=='not_applicable')
      if(!affected.length)continue
      const first=affected[0]
      const summary=[first.area,first.detail].filter(Boolean).join(' · ')
      const extra=affected.length>1?' (+'+(affected.length-1)+' weitere)':''
      list.append(node('li',summary+extra))
    }
    if(list.childElementCount)panel.append(list)
  }
  panel.append(node('h2','Prüfergebnisse'),node('small','Geprüft werden aktuelle Bankdaten und Budgetwerte.'))
  if(!checks.length)panel.append(node('p','Keine Prüfergebnisse vorhanden.'))
  for(const [status,label] of [['warning','Prüfen'],['unknown','Offen'],['ok','OK'],['not_applicable','Nicht relevant']]){
    const entries=checks.filter(check=>(check.scope==='not_applicable'?'not_applicable':check.status)===status)
    if(!entries.length)continue
    const group=node('details')
    group.open=status==='warning'||status==='unknown'
    group.append(node('summary',label+' · '+entries.length))
    for(const check of entries){
      const line=node('p',check.area)
      line.append(node('small',check.detail))
      group.append(line)
    }
    panel.append(group)
  }
  sources(panel)
}

// Loads the ledger of this server again. It never starts a bank refresh.
el('retry').onclick=()=>{
  announce('Daten werden geladen …',el('failed').firstChild)
  refresh()
}
el('columns').onclick=()=>{
  const panel=popup('Spalten')
  function draw(focus){
    try{localStorage.setItem(storage,JSON.stringify(columns));localStorage.setItem('bank-sinatra.columns-v2','1')}catch{}
    if(!columns.includes(sort)&&sort!=='booking_date')sortTransactions('booking_date',-1)
    else table()
    list()
    // Every change rebuilds the rows. Stay on the control just used.
    const target=panel.querySelector(focus)
    ;(target.disabled?target.parentElement.querySelector('button:enabled'):target).focus()
  }
  function line(k){
    const row=node('div','','line'),label=node('label'),check=node('input')
    row.dataset.column=k
    check.type='checkbox'
    check.checked=columns.includes(k)
    check.disabled=k==='amount'
    check.onchange=()=>{
      columns=check.checked?[...columns,k]:columns.filter(c=>c!==k)
      draw('[data-column='+k+'] input')
    }
    label.append(check,k==='party'?labels[k]+' (mit Verwendungszweck)':k==='name'?'Name (ohne Verwendungszweck)':
      k==='booking_date'&&grouped()?labels[k]+' (steht in den Tagesüberschriften)':labels[k])
    row.append(label)
    panel.append(row)
    return row
  }
  function list(){
    panel.replaceChildren(node('small','Die oberste Spalte steht in der Liste ganz links.'+
      (grouped()&&columns.includes('booking_date')?' Das Datum bekommt eine eigene Spalte, sobald die Liste nicht nach Tagen gruppiert ist.':'')))
    const available=columns.filter(profileColumn)
    available.forEach((k,i)=>{
      const row=line(k)
      for(const [arrow,to,side] of [['↑',i-1,'links'],['↓',i+1,'rechts']]){
        const move=button(arrow,()=>{
          const target=columns.indexOf(available[to])
          columns.splice(columns.indexOf(k),1)
          columns.splice(target,0,k)
          draw('[data-column='+k+'] [data-to='+side+']')
        })
        move.dataset.to=side
        move.title='Spalte '+labels[k]+' weiter nach '+side
        move.setAttribute('aria-label',move.title)
        move.disabled=!available[to]
        row.append(move)
      }
    })
    const more=Object.keys(labels).filter(k=>profileColumn(k)&&!columns.includes(k))
    if(more.length)panel.append(node('h3','Weitere Spalten'))
    more.forEach(line)
    const reset=button('Standard wiederherstellen',()=>{columns=defaults.slice();draw('#columnReset')})
    reset.id='columnReset'
    panel.append(reset)
  }
  list()
}
el('keys').onclick=()=>bankViews.help()
document.onkeydown=e=>{
  if(locked||el('popup').open||document.querySelector('main').inert)return
  const mod=e.ctrlKey||e.metaKey
  if(mod&&e.key.toLowerCase()==='f'||e.key==='/'&&!e.target.matches('input,select')){
    e.preventDefault()
    el('search').focus()
    el('search').select()
    return
  }
  if(!data&&!opening||el('list').hidden||e.target.matches('select,input')&&!(e.target===el('search')&&e.key==='ArrowDown'))return
  if(opening&&(e.target===el('search')&&e.target.value||
     !['ArrowDown','ArrowUp','Escape'].includes(e.key)&&!(mod&&e.key.toLowerCase()==='c')))return
  if(mod&&e.key.toLowerCase()==='c'&&selected.size&&!window.getSelection()?.toString()){
    e.preventDefault()
    copyRows([...selected].sort((a,b)=>a-b).map(i=>shown[i]))
  }else if(e.key==='ArrowDown'||e.key==='ArrowUp'){
    e.preventDefault()
    el('list').focus({preventScroll:true})
    choose(cursor<0?0:cursor+(e.key==='ArrowDown'?1:-1),e.shiftKey)
    if(mobileRail.matches)mounted.get(cursor)?.tr.scrollIntoView({block:'nearest',inline:'nearest'})
  }else if(e.key.toLowerCase()==='m'&&!mod&&!e.altKey&&selected.size&&!e.repeat){
    e.preventDefault()
    const rows=Array.from(selected,i=>shown[i])
    setRead(rows)
  }else if(e.key==='Escape'&&drill&&!selected.size)bankViews.closeGroup()
  else if(e.key==='Escape'){selectAll(false);el('list').focus()}
  else if(e.target===el('list')&&mod&&e.key.toLowerCase()==='a'){
    e.preventDefault()
    selectAll(true)
  }else if(e.key==='Enter'&&e.target===el('list')){
    if(selected.size)pickCategory()
  }
}
function refreshRows(result){
  return data.accounts.filter(a=>a.direct).map(a=>{
    const p=Object.hasOwn(result.schedule||{},a.name)?result.schedule[a.name]:null
    const age=(Date.now()-Date.parse(a.direct.at))/3600000
    const late=p&&(!Number.isFinite(age)||(p.required_since?Date.parse(a.direct.at)<Date.parse(p.required_since):age>p.hours))
    const issue=late?'Überfällig':p?.owner_required?'Manuell starten':p?.weekly_due||p?.paused?'Freigabe fällig':''
    const doc=p?.statement
    const missing=!!doc&&!doc.received&&!doc.not_expected
    // Scheduled reads fetch some documents. The others wait for the shared owner start.
    const open=missing&&!doc.automatic&&!(Date.parse(doc.due_at)>Date.now())
    const rank=late?5:issue?4:open?3:missing?2:p?.due_at?1:0
    return {a,p,issue,doc,missing,open,late,rank}
  }).sort((x,y)=>y.rank-x.rank)
}
async function updateRefreshBadge(){
  if(!data?.fints_refresh||locked||document.hidden)return
  const b=el('bankRefresh')
  try{
    const result=await (await request('fints')).json()
    if(locked)return
    const rows=refreshRows(result)
    const open=openReads(rows).map(([n,one,many])=>counted(n,one,many))
    const label=result.schedule_stale?['Status veraltet']:open
    b.textContent=['Bankabruf',...label].join(' · ')
    b.title=['Bankabruf',...result.schedule_stale?label:open.map(x=>x+' fällig')].join(' · ')
  }catch{b.title=b.textContent='Bankabruf · Status fehlt'}
  b.setAttribute('aria-label',b.title)
}
// Account balances come first. Statements are counted on their own.
function openReads(rows){
  return [[rows.filter(r=>r.issue).length,'Konto','Konten'],
    [rows.filter(r=>r.open).length,'Auszug','Auszüge']].filter(([n])=>n)
}
setInterval(updateRefreshBadge,120000)
el('bankRefresh').onclick=()=>{
  const panel=popup('Bankabruf')
  const status=node('div'),message=node('div'),challenge=node('div')
  status.setAttribute('aria-live','polite')
  status.tabIndex=-1
  const start=button('Abruf starten',()=>startRead(),true)
  const queue=node('div','','readQueue')
  const history=node('div','','readHistory')
  const plan=node('details')
  const banner=node('div','','readBanner')
  banner.append(status,challenge)
  message.setAttribute('role','alert')
  const stamp=t=>new Date(t).toLocaleString('de-DE',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'})
  function relative(t){
    const delta=(Date.parse(t)-Date.now())/1000
    if(!Number.isFinite(delta))return node('span','–')
    const [unit,scale]=Math.abs(delta)<3600?['minute',60]:Math.abs(delta)<86400?['hour',3600]:['day',86400]
    const value=Math.round(delta/scale)
    const time=node('time',value?new Intl.RelativeTimeFormat('de').format(value,unit):'Jetzt')
    time.dateTime=t
    time.title=stamp(t)
    return time
  }
  const month=new Intl.DateTimeFormat('de-DE',{month:'long',year:'numeric'})
  function period(text){
    const [,year,quarter,number]=/^(\d{4})-(Q?)(\d{1,2})$/.exec(text)||[]
    return !year?text:quarter?number+'. Quartal '+year:month.format(new Date(year,number-1))
  }
  // One explanation for all icons of the table, by click, tap or keyboard.
  const tip=node('div','','infoTip')
  tip.popover='auto'
  function hint(text,label){
    const info=button('ⓘ',()=>{tip.textContent=text})
    info.className='infoHint'
    info.title=text
    info.setAttribute('aria-label',label)
    info.popoverTargetElement=tip
    info.onblur=()=>tip.hidePopover()
    return info
  }
  const times=node('div','','refreshGrid')
  const summary=node('p','','refreshSummary')
  const actions=node('div','','settingActions')
  actions.append(start,message)
  const planTitle=node('summary')
  plan.append(planTitle,summary,times,tip)
  plan.hidden=true
  panel.append(banner,actions,queue,history,plan)
  const live=()=>!locked&&el('popup').open&&panel.contains(start)
  let timer,working=false,latest,challengeId,finStarted=false,revision=0
  // Accounts of one bank that share a read also share a row.
  function planGroups(rows){
    const groups=new Map()
    for(const row of rows){
      const {a,p,issue}=row
      const key=p?.bank?JSON.stringify([p.bank,issue,p.next_at,p.due_at,p.auth,p.paused]):a.account_key||a.name
      groups.set(key,[...groups.get(key)||[],row])
    }
    return [...groups.values()]
  }
  // The data and the statement of an account can need different approvals.
  function approval(rows){
    const {p}=rows[0]
    const possible=/^(.+) möglich$/.exec(p?.auth)?.[1]
    const automatic=!p?.auth||possible||/automatisch/i.test(p.auth)
    const document=rows.map(r=>r.p?.documents).find(x=>x&&x!=='Gemeinsamer Login')
    const own=p?.paused?possible||'Freigabe nötig':automatic?'':p.auth
    const text=[own,document&&document!==own&&document+' (nur Auszug)'].filter(Boolean).join(' · ')
    const hints=[]
    if(possible&&!p.paused)hints.push('Manchmal verlangt die Bank auch beim Abruf der Umsätze '+
      ({App:'eine Freigabe in ihrer App',mTAN:'einen Code per SMS',BestSign:'eine Freigabe mit BestSign'}[possible]||'eine Freigabe ('+possible+')')+'.')
    const ends=Date.parse(p?.renew_at)
    if(ends-Date.now()<30*86400000)hints.push('Enable Banking · Zugriff bis '+new Date(ends).toLocaleString('de-DE',{dateStyle:'long',timeStyle:'short',timeZone:'Europe/Berlin'})+' Uhr (Berlin). Danach ist eine neue Bankfreigabe nötig.')
    return {text,hints}
  }
  function showPlan(result){
    latest=result
    const rows=refreshRows(result)
    const open=openReads(rows).map(([n,one,many])=>counted(n,one,many)+' fällig')
    plan.hidden=false
    planTitle.textContent=['Alle Konten',...result.schedule_stale?['Status veraltet']:open.length?open:['Nichts fällig']].join(' · ')
    // The status is polled. Do not take away an explanation that is being read.
    if(tip.matches(':popover-open'))return
    const clock=p=>p?.due_at?'':(p?.rhythm||'').replace(/^ca\. /,'')
    const usual=rows.map(r=>clock(r.p)).find(x=>/Uhr$/.test(x))||''
    summary.textContent=counted(rows.length,'Konto','Konten')+(usual&&' · Automatische Abrufe gegen '+usual)
    const table=node('table')
    const head=table.createTHead().insertRow()
    for(const text of ['Konto','Stand','Nächster Abruf','Auszug','Freigabe']){
      const th=node('th',text);th.scope='col';head.append(th)
    }
    const body=table.createTBody()
    for(const group of planGroups(rows)){
      const {p,issue,late}=group[0]
      const row=body.insertRow()
      const name=node('th',group.length>1?p.bank:accountLabel(group[0].a));name.scope='row'
      if(group.length>1){
        const names=group.map(r=>accountLabel(r.a))
        const small=node('small',counted(group.length,'Konto','Konten')+' ')
        small.append(hint(names.join('\n'),'Konten anzeigen · '+p.bank))
        name.append(small)
      }
      row.append(name)
      const oldest=group.map(r=>r.a.direct.at).reduce((x,y)=>Date.parse(y)<Date.parse(x)?y:x)
      const age=relative(oldest)
      age.className='refreshPill '+(!p?'unknown':late?'error':issue?'late':'ok')
      const state=row.insertCell()
      state.append(age)
      // Color alone does not carry the state.
      if(issue||!p)state.append(node('small',issue||'Kein Zeitplan'))
      const slot=row.insertCell()
      const waits=p?.owner_required||p?.paused||p?.weekly_due
      slot.append(waits?'Sobald du startest':relative(p?.next_at||p?.due_at))
      if(p?.due_at&&!waits)slot.append(node('small','Sammelabruf'))
      else if(!waits&&p&&clock(p)!==usual)slot.append(node('small',p.rhythm))
      const receipt=row.insertCell()
      const missing=group.filter(r=>r.missing),documents=missing.length?missing:group.filter(r=>r.doc)
      if(documents.length){
        const {doc}=documents[0],due=documents.some(r=>r.open)
        receipt.append(node('span',period(doc.period),'refreshPill '+(doc.received?'ok':due?'late':'unknown')))
        const planned=missing.length&&!due&&!doc.automatic&&relative(doc.due_at).textContent
        const note=missing.length?(missing.length>1?missing.length+' fehlen':'Fehlt noch')+(planned?' · Sammelabruf '+planned:doc.automatic?' · kommt automatisch':''):
          doc.not_expected?'Kein Umsatz':''
        if(note)receipt.append(node('small',note))
      }else receipt.textContent='–'
      const {text,hints}=approval(group)
      const auth=row.insertCell()
      auth.textContent=text
      if(hints.length)auth.append(text&&' ',hint(hints.join('\n'),'Hinweis zur Freigabe'))
    }
    keepFocus(times,()=>times.replaceChildren(table))
  }
  // Say what a start fetches from a bank and which approval it will ask for.
  function upcoming(bank,batch){
    const rows=refreshRows(latest)
    const reads=rows.filter(r=>r.p?.collector===bank)
    const documents=rows.filter(r=>r.missing&&!r.doc.automatic&&r.doc.reader===bank)
    const [name,what]=task(bank,batch)
    if(!reads.length&&!documents.length)return {name,what,auth:''}
    const parts=[]
    if(reads.length)parts.push(bank==='Trade Republic'?'Depotbestand':'Kontostand und Umsätze')
    if(documents.length)parts.push((documents.length>1?documents.length+' Auszüge ':'Auszug ')+
      [...new Set(documents.map(r=>period(r.doc.period)))].join(', '))
    const known=x=>x&&!/automatisch|Gemeinsamer Login/i.test(x)
    const needs=[...reads.map(r=>r.p.auth),...documents.map(r=>r.p.documents)].filter(known)
    const sure=needs.find(x=>!/ möglich$/.test(x))
    return {name,what:parts.join(' · '),auth:sure?'Freigabe: '+sure:needs[0]?'Evtl. '+needs[0].replace(/ möglich$/,''):'Ohne Freigabe'}
  }
  function showChallenge(batch){
    if(batch?.challenge===challengeId)return
    challengeId=batch?.challenge
    if(challenge.contains(document.activeElement))status.focus({preventScroll:true})
    challenge.replaceChildren()
    if(!challengeId)return
    const code=node('input')
    code.type='password';code.inputMode='numeric';code.autocomplete='one-time-code'
    code.maxLength=6;code.placeholder='SMS-Code';code.setAttribute('aria-label','SMS-Code')
    const send=button('Code bestätigen',async()=>{
      const complete=/^\d{6}$/.test(code.value)
      message.textContent=complete?'':'Der SMS-Code hat sechs Ziffern.'
      if(!complete)return code.focus()
      send.disabled=true
      try{
        await post({action:'answer',challenge:batch.challenge,code:code.value})
        code.value=''
        if(live()&&challengeId===batch.challenge){
          status.focus({preventScroll:true})
          challenge.textContent='Code übermittelt'
        }
      }catch{send.disabled=false;message.textContent='Code konnte nicht übermittelt werden.'}
    },true)
    code.onkeydown=e=>{if(e.key==='Enter'&&!send.disabled)send.click()}
    challenge.append(code,send)
    code.focus()
  }
  const failureText={
    openPortal:'Das Bankportal konnte nicht geöffnet werden.',
    portfolio:'Depotpositionen konnten nicht vollständig gelesen oder abgeglichen werden.',
    phone:'Weder Telefonfeld noch bestehende Anmeldung erkannt.',
    pin:'Die PIN-Eingabe konnte nicht abgeschlossen werden.',
    mailboxInput:'Das Anmeldefeld war nicht für die Eingabe erreichbar.',
    browser_covered:'Ein anderes Element verdeckte das benötigte Feld oder die Schaltfläche.',
    browser_element_replaced:'Das Portal hat ein Bedienelement während der Eingabe ersetzt.',
    browser_not_found:'Ein benötigtes Feld oder eine Schaltfläche war nicht mehr verfügbar.',
    statementMenu:'Im Profil wurde die Auszugsübersicht nicht gefunden.',
    wealth:'Die Vermögensübersicht konnte nicht erstellt oder geladen werden.',
    cash:'Der Kontoauszug konnte nicht erstellt oder geladen werden.',
    validate:'Depotpositionen und Kontoauszug konnten nicht abgeglichen werden.',
    raisinForm:'Die Eingabe im Anmeldeformular konnte nicht abgeschlossen werden.',
    raisinLogin:'Nach dem Absenden erschienen weder SMS-Feld noch Kontoübersicht.',
    loginUnchanged:'Nach dem Absenden blieb das Anmeldeformular geöffnet.',
    rejected:'Das Portal meldet einen Fehler bei der Anmeldung.',
    captcha:'Das Portal verlangt eine zusätzliche Sicherheitsprüfung.',
    redirect:'Die Anmeldung führte auf eine unbekannte Seite. Keine weitere Eingabe.',
    sms:'Der SMS-Code fehlte, war abgelaufen oder konnte nicht eingetragen werden.',
    afterSms:'Nach dem SMS-Code wurde keine Kontoübersicht erkannt.',
    approval:'Die App-Freigabe konnte nicht bestätigt werden.'}
  const steps={portfolio:'Depotbestand lesen',phone:'Anmeldeseite prüfen',pin:'PIN eingeben',statementMenu:'Auszugsübersicht öffnen',
    raisinForm:'Anmeldeseite öffnen',raisinLogin:'Anmeldung prüfen',afterSms:'SMS-Code prüfen',
    approval:'App-Freigabe prüfen',bestSign:'BestSign prüfen',login:'Anmeldung',
    sms:'SMS-Bestätigung',transactions:'Kontodaten lesen',documents:'Auszüge suchen',
    wealth:'Vermögensübersicht erstellen',cash:'Kontoauszug erstellen',validate:'Depot prüfen',
    publish:'Buchungen speichern',read:'Abruf'}
  const outcomes={refreshed:'Aktualisiert',staged:'Wird gespeichert',delivered:'Gespeichert',
    deferred:'Prüfung fehlgeschlagen',paused:'Pausiert',failed:'Fehlgeschlagen',missing:'Auszug fehlt',no_new:'Kein neuer Auszug'}
  function task(bank,batch){
    const source=batch.sources?.[bank]
    if(source==='accounts')return ['Volksbank','Kontostände und Umsätze · FinTS']
    if(source==='miles')return ['Miles & More','Kartenumsätze · FinTS']
    return ({'DKB · Terminüberweisungen':['DKB','Offene Terminüberweisungen · DKB-App'],
      'Trade Republic':['Trade Republic','Depotbestand · fehlende Auszüge'],
      Advanzia:['Gebührenfrei','Kartensaldo und Buchungen aus der Abrechnung'],
      Raisin:['Raisin','Kontostand und Umsätze'],Volksbank:['Volksbank','Kontoauszüge · FinTS'],
      FYRST:['FYRST','Kontoauszug · BestSign'],DKB:['DKB','Kontoauszüge · App-Freigabe'], 'Miles & More':['Miles & More','Abrechnung · BestSign'],
      Amex:['Amex','Kartenabruf'],'Amazon Visa':['Amazon Visa','Kartenabruf']})[bank]||[bank,'Auszüge']
  }
  function showBatch(batch,running){
    const pending=batch.pending||[], results=batch.outcomes||{}
    const readers=running?batch.only||(batch.status==='queued'?pending:batch.readers||pending):batch.next
    // Several readers run side by side, each with its own step and prompt.
    const active=running?batch.running||{}:{}
    const promptFor=bank=>{
      const {step,prompt}=active[bank]
      if(prompt||!['approval','bestSign'].includes(step)&&bank!=='DKB')return prompt||''
      return bank==='DKB'?'Bitte DKB-App prüfen.':step==='bestSign'||batch.sources?.[bank]==='miles'?'Bitte BestSign prüfen.':
        'Bitte die Freigabe in der Bank-App prüfen.'
    }
    const prompts=Object.keys(active).filter(promptFor)
      .map(bank=>active[bank].prompt?promptFor(bank):task(bank,batch)[0]+' · '+promptFor(bank))
    if(batch.scheduled_prompt)prompts.unshift(batch.scheduled_prompt)
    const retry=batch.status==='failed'
    const resultLabel=(bank,result)=>result==='no_new'&&['Advanzia','Raisin','Trade Republic'].includes(bank)?'Aktualisiert':
      result==='staged'&&!running?'Noch nicht gespeichert':outcomes[result]
    start.hidden=running
    // An earlier refused start no longer matters once a read is running.
    if(running)message.textContent=''
    start.disabled=working||!readers
    start.textContent=readers?.length===0?'Speichern wiederholen':retry?'Offene erneut abrufen':readers?.length>1?'Diese '+readers.length+' Abrufe starten':'Abruf starten'
    banner.classList.toggle('needsAction',!!prompts.length)
    let title=retry?'Letzter Abruf unvollständig':'Sammelabruf'
    let hints=[],hint='Zurzeit gibt es nichts abzurufen.'
    if(running){
      const delivery=batch.active==='delivery'
      title=prompts.length?'Freigabe nötig':delivery?'Auszüge speichern':Object.keys(active).length?'Abruf läuft':'Abruf startet …'
      hint=delivery?'Übertragung läuft …':'Anmeldung und Abruf laufen …'
      hints=prompts
    }else if(retry&&readers?.length===0)hint='Die Bankabrufe sind beendet. Nur die Speicherung ist noch offen.'
    else if(retry)hint='Nur die offenen Aufgaben werden wiederholt.'
    else if(readers){
      const dates=refreshRows(latest).flatMap(r=>r.p?.weekly_due?[Date.now()]:[r.p?.due_at,r.missing&&r.doc.due_at].filter(Boolean).map(Date.parse))
      const deadline=dates.length?Math.min(...dates):NaN
      if(deadline<=Date.now())title='Sammelabruf fällig'
      else if(deadline)title='Nächster Sammelabruf: '+new Date(deadline).toLocaleDateString('de-DE',{weekday:'long',day:'2-digit',month:'2-digit'})
      hint='Holt die Daten und Auszüge der Banken unten. Halte deine Bank-Apps für die Freigaben bereit.'+
        (deadline>Date.now()?' Ein früherer Start aller Abrufe setzt den nächsten Termin neu.':'')
    }
    if(!running&&batch.scheduled_prompt){
      title='Automatischer Abruf · Freigabe nötig'
      hints=prompts
      start.disabled=true
    }else if(retry&&batch.started_at)title+=' · '+stamp(batch.started_at*1000)
    if(!hints.length)hints=[hint]
    if(status.dataset.title!==title+hints.join()){
      status.replaceChildren(node('strong',title),...hints.map(text=>node('div',text)))
      status.dataset.title=title+hints.join()
    }
    keepFocus(queue,()=>{
      queue.replaceChildren()
      for(const bank of readers||[]){
        const {name,what,auth}=running?{name:task(bank,batch)[0],what:task(bank,batch)[1]}:upcoming(bank,batch)
        const current=bank in active, prompt=current&&promptFor(bank), phase=current&&steps[active[bank].step]
        const result=batch.status==='queued'?null:results[bank]
        const failed=(running||retry)&&['failed','missing','deferred'].includes(result)
        const outcome=resultLabel(bank,result)
        const label=current?(prompt?'Freigabe':'Läuft'):failed?outcome:running?(outcome||'Wartet'):auth
        const tone=current?(prompt?'late':'action'):failed?'error':running&&result&&result!=='paused'?'ok':'unknown'
        const row=node('div','','readRow'+(current?' current':''))
        const info=node('div',what)
        if(phase)info.append(node('small',phase,'readPhase'))
        if(failed){
          const step=batch.failures?.[bank]
          const oldLogin=bank==='Raisin'&&step==='login'?'raisinLogin':bank==='Trade Republic'&&step==='read'?'phone':step
          const reason=failureText[oldLogin]||(steps[step]?'Fehler bei „'+steps[step]+'“':'Abruf nicht abgeschlossen.')
          info.append(node('small',reason))
        }
        row.append(node('b',name),info)
        const side=node('span','','readSide')
        if(label)side.append(node('span',label,'refreshPill '+tone))
        if(!running&&readers.length>1){
          const single=button('Nur diesen starten',()=>startRead(bank))
          single.setAttribute('aria-label',name+' · '+what+' · Nur diesen starten')
          single.disabled=start.disabled
          side.append(single)
        }
        row.append(side)
        queue.append(row)
      }
    },status)
    history.replaceChildren()
    if(!running){
      const completed=batch.readers||Object.keys(results)
      for(const bank of completed){
        if(!results[bank]||retry&&pending.includes(bank))continue
        const [name,what]=task(bank,batch)
        const result=results[bank]
        const label=resultLabel(bank,result)
        history.append(node('div',name+' · '+what+' – '+(label||'Unbekannt')))
      }
      if(history.childElementCount)history.prepend(node('b','Letzter Lauf'+(batch.started_at?' · '+stamp(batch.started_at*1000):'')))
    }
    showChallenge(batch)
  }
  async function poll(){
    if(!live()||working)return
    clearTimeout(timer)
    const id=++revision
    try{
      const result=await (await request('fints?batch=1')).json()
      if(!live()||id!==revision)return
      showPlan(result)
      const batch=result.batch
      const running=['queued','running'].includes(batch?.status)
      const busy=result.active&&result.active!=='interrupted'
      if(batch){
        showBatch(batch,running)
        if(running&&!start.dataset.running)plan.open=false
        start.dataset.running=running?'1':''
      }
      else{
        start.disabled=!!busy
        announce(busy?'FinTS läuft · Bank-App prüfen':finStarted?
          ['accounts','miles'].map((key,i)=>(i?'Karte':'Konten')+' · '+
          ({ok:'Erfolgreich',failed:'Fehlgeschlagen'}[result[key]]||'Status prüfen')).join(' / '):'FinTS · Konten und Karte',status)
      }
      if(busy)start.disabled=true
      timer=setTimeout(poll,running||busy||batch?.scheduled_prompt?1500:30000)
    }catch{
      if(!live()||id!==revision)return
      delete status.dataset.title
      // Keep a code the owner is typing. The next answer decides about it.
      announce('Abrufstatus nicht erreichbar.',status)
      start.disabled=true
      timer=setTimeout(poll,5000)
    }
  }
  async function post(body){
    return (await request('fints',undefined,body)).json()
  }
  async function startRead(reader){
    if(working||start.disabled||!live())return
    working=true
    revision++
    clearTimeout(timer)
    start.disabled=true
    for(const b of queue.querySelectorAll('button'))b.disabled=true
    status.focus({preventScroll:true})
    message.textContent='Start läuft …'
    const group=latest.batch_enabled
    try{
      const {nonce,readers}=await post({action:group?'prepare_batch':'prepare',...(reader&&{reader})})
      if(!live())return
      if(group&&(!readers||JSON.stringify(readers)!==JSON.stringify(latest.batch.next))){
        message.textContent='Die Auswahl hat sich geändert. Bitte erneut prüfen.'
      }else{
        await post({action:'confirm',nonce})
        finStarted=!group
        message.textContent=''
      }
    }catch{message.textContent='Start nicht bestätigt. Bitte Status prüfen.'}
    finally{working=false;poll()}
  }
  start.disabled=true
  poll()
}
el('year').onchange=()=>{
  const requested=el('year').value
  if(!requested)return
  if(requested!=='all')year=Number(requested)
  advanced.selectYear(year,requested==='all')
  filterChanged()
}
el('search').oninput=()=>opening?recentStatus():render()
el('resetFilters').onclick=clearFilters
el('clear').onclick=()=>{category=[];render()}

function tone(parts){
  let hash=0
  for(const char of parts.join('/'))hash=(hash*31+char.codePointAt(0))>>>0
  return String(hash%8)
}

function pickCategory(explicit){
  if(!categoriesEnabled())return
  const rows=Array.isArray(explicit)?explicit:Array.from(selected,i=>shown[i])
  if(!rows.length||rows.length>5000||rows.some(informational))return
  const panel=popup(rows.length===1?'Kategorie wählen':whole(rows.length)+' Buchungen kategorisieren')
  const search=node('input')
  search.type='search'
  search.placeholder='Kategorie suchen'
  search.setAttribute('aria-label',search.placeholder)
  const list=node('div','','pickList')
  const covered=rows.length<5000&&bankCategories.merchantRows(rows)
  const snapshot=data
  let always,option
  const apply=(c,create=false)=>{
    const change=r=>({year:Number(r.booking_date.slice(0,4)),key:r.key,category:c,previous:r.category})
    const rule=c&&always?.checked
    const changes=rows.filter(r=>!rule||!bankCategories.followsMerchantRule(r)).map(change)
    el('popup').close()
    if(rule){
      if(!bankCategories.merchantReviewCurrent(snapshot,rows[0].rule_id,create?null:c))
        return announce('Die Daten wurden inzwischen aktualisiert. Bitte prüfe die Auswahl.',el('info'),true)
      changes.push(bankCategories.merchantChange(covered,c))
    }
    refresh({endpoint:'category',body:{year,changes},create:create?c:null})
  }
  const choices=bankCategories.ordered(data.categories)
  const suggested=rows.length===1&&!rows[0].pair&&rows[0].suggestion
  if(suggested?.length&&!choices.some(c=>path(c)===path(suggested)))choices.unshift(suggested)
  const closed=new Set(categoryFolds.closed)
  function choice(c,label){
    const b=button(label,()=>apply(c))
    b.dataset.tone=tone(c)
    if(rows.every(r=>path(r.category)===path(c)))b.append(node('span','✓'))
    return b
  }
  function draw(){
    list.replaceChildren()
    const q=search.value.toLowerCase().trim()
    if(!q)return bankCategories.picker(list,choices,closed,choice)
    for(const c of choices)if(path(c).toLowerCase().includes(q))list.append(choice(c,path(c)))
    if(!list.childElementCount)list.append(node('p','Keine passende Kategorie'))
  }
  search.oninput=draw
  search.onkeydown=e=>{
    if(e.key==='Enter'||e.key==='ArrowDown'){
      e.preventDefault()
      const first=list.querySelector('button')
      if(e.key==='Enter')first?.click()
      else first?.focus()
    }
  }
  list.onkeydown=e=>{
    if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return
    e.preventDefault()
    const buttons=[...list.querySelectorAll('button')].filter(b=>!b.closest('[hidden]'))
    const index=buttons.indexOf(e.target)
    if(e.key==='ArrowDown')buttons[index+1]?.focus()
    else (buttons[index-1]||search).focus()
  }
  panel.append(search)
  if(covered){
    const chosen=new Set(rows), current=rows[0].rule
    const others=covered.filter(r=>!chosen.has(r)&&bankCategories.followsMerchantRule(r)).length
    always=node('input')
    always.type='checkbox'
    option=node('label','','pickAlways')
    option.append(always,(current?'Regel für „'+rows[0].name+'“ ändern · bisher '+path(current):
      'Immer für „'+rows[0].name+'“')+(others?' · auch für '+counted(others,'weitere Buchung','weitere Buchungen'):''))
    panel.append(option)
  }
  panel.append(list)
  if(rows.every(r=>r.manual))panel.append(button('Manuelle Kategorie entfernen',()=>apply(null)))
  panel.append(button('Neue Kategorie …',()=>createCategory(apply,option)))
  draw()
  search.focus()
}

el('settings').onclick=()=>bankViews.settings()
for(const id of ['transactions','trend','breakdown']){
  el(id).onclick=()=>{
    if(drill&&id==='breakdown')return bankViews.closeGroup()
    mode=id
    render()
  }
}
refresh()
