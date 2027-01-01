// The ledger arrives in descending booking order. Build other orders on demand
// for matching rows only. Retain the result when changing views or columns.
const byKey=new Map(),orders=new Map()
let searchable=new WeakMap()
const formatted=new WeakMap()
const searchResults=new Map()
let searchScope
const collate=new Intl.Collator('de',{numeric:true}).compare
const filterButtons=[...document.querySelectorAll('[data-filter]')]
const quickFilter=document.getElementById('quickFilter')
for(const b of filterButtons){
  const f=b.dataset.filter
  b.dataset.label=b.textContent
  quickFilter.add(new Option(b.textContent,f))
  b.onclick=()=>{
    filter=f==='all'||filter==='!'+f?'all':filter===f?'!'+f:f
    render()
  }
}
// Native selects do not emit a change when the same option is picked twice.
for(const b of filterButtons.slice(1))quickFilter.add(new Option('Ausblenden · '+b.textContent,'!'+b.dataset.filter))
function quickName(value=filter){return value.startsWith('!')?value.slice(1):value}
quickFilter.onchange=()=>{filter=quickFilter.value;render()}
const mobileRail=window.matchMedia('(max-width:790px)')
const tree=document.getElementById('tree')
const treeKey='bank-sinatra.category-panel'
try{tree.open=localStorage.getItem(treeKey)!=='closed'}catch{}
tree.addEventListener('toggle',()=>{
  if(!mobileRail.matches){
    try{localStorage.setItem(treeKey,tree.open?'open':'closed')}catch{}
  }
})
function setupSplit(){
  const panes=document.getElementById('panes'), split=document.getElementById('split')
  const key='bank-sinatra.account-height'
  function set(value){
    const percent=Math.max(15,Math.min(85,Math.round(value)))
    panes.style.setProperty('--accounts-height',percent+'%')
    split.setAttribute('aria-valuenow',percent)
  }
  function save(){
    try{localStorage.setItem(key,split.getAttribute('aria-valuenow'))}catch{}
  }
  try{set(Number(localStorage.getItem(key))||53)}catch{}
  split.onpointerdown=e=>{
    if(e.button!==0||!e.isPrimary)return
    split.setPointerCapture(e.pointerId)
  }
  split.onpointermove=e=>{
    if(!split.hasPointerCapture(e.pointerId))return
    const bounds=panes.getBoundingClientRect()
    set(100*(e.clientY-bounds.top-split.offsetHeight/2)/bounds.height)
  }
  split.onlostpointercapture=save
  split.onkeydown=e=>{
    const current=Number(split.getAttribute('aria-valuenow'))
    const next={ArrowUp:current-5,ArrowDown:current+5,Home:15,End:85}[e.key]
    if(typeof next!=='number')return
    e.preventDefault()
    set(next)
    save()
  }
}
setupSplit()
let desktopTreeOpen=tree.open
function fitTree(){
  if(mobileRail.matches){
    desktopTreeOpen=tree.open
    tree.open=false
  }else tree.open=desktopTreeOpen
}
fitTree()
mobileRail.addEventListener('change',fitTree)
// A phone, also held sideways, starts with the chart above the list collapsed.
const phone=window.matchMedia('(max-width:790px),(max-height:500px) and (pointer:coarse)')
phone.addEventListener('change',()=>{
  if(data&&mode!=='trend')bankViews.overview()
})
tree.addEventListener('click',event=>{
  if(mobileRail.matches&&event.target.closest('[data-category]')){
    tree.open=false
    tree.querySelector('summary').focus({preventScroll:true})
  }
})
const list=document.getElementById('list')
let resultKey
let listStatus='',noMatch=false,selectable=0,counts,activeCategory
const filteredKeys=new Set()
function discardTransactions(){
  list.hidden=true
  // The reused spacer rows would otherwise keep the detached body and its rows alive.
  document.getElementById('rows')?.replaceChildren()
  topGap.remove()
  bottomGap.remove()
  list.replaceChildren()
  tree.replaceChildren()
  quickFilter.replaceChildren()
  closingBalances.clear()
  shown=[]
  offsets=[]
  windowStart=windowEnd=-1
  labelAccounts=null
  accountLabels=new WeakMap()
  activeCategory=resultKey=searchScope=headerKey=waitingRead=null
  listStatus=''
  for(const collection of [byKey,orders,searchResults,filteredKeys,selected,mounted,plannedReads])collection.clear()
}
// Account labels number equal names (#2) across the whole account list. Rows can
// outlive a refresh, so tie these labels to the account list they came from.
let labelAccounts,accountLabels=new WeakMap()
function display(row,k){
  if(k==='account'){
    const accounts=(data||opening).accounts
    if(labelAccounts!==accounts){
      labelAccounts=accounts
      accountLabels=new WeakMap()
    }
    let label=accountLabels.get(row)
    if(label===undefined)accountLabels.set(row,label=accountLabel(row))
    return label
  }
  let fields=formatted.get(row)
  if(!fields)formatted.set(row,fields={})
  return fields[k]??=value(row,k)
}
function searchDay(d){
  return d?d.slice(8)+'.'+d.slice(5,7)+'.'+d.slice(0,4):''
}
// Words cannot occur in a German euro amount. Keep other currency symbols
// searchable and format amounts only for terms the plain index missed.
const searchMoney=new WeakMap()
function moneyMatches(r,term){
  if(r.currency==='EUR'&&/[a-zäöüß]/i.test(term))return false
  let text=searchMoney.get(r)
  if(text===undefined){
    const amount=euros(r.amount,r.currency).toLowerCase()
    text=amount+' '+amount.replaceAll('.','')
    searchMoney.set(r,text)
  }
  return text.includes(term)
}
function searchText(r){
  const cached=searchable.get(r)
  if(cached!==undefined)return cached
  const amount=String(r.amount)
  const purpose=value(r,'purpose'),booking=value(r,'booking_text')
  const sameDate=r.value_date===r.booking_date
  const text=[r.account,accountsByKey.get(r.account_key)?.display_name,r.name,r.purpose,purpose===r.purpose?'':purpose,r.booking_text,booking===r.booking_text?'':booking,
    r.booking_date,searchDay(r.booking_date),sameDate?'':r.value_date,sameDate?'':searchDay(r.value_date),
    amount,amount.replace('.',','),r.currency,path(r.category),
    r.counterparty_account,r.counterparty_bank,r.comment,r.end_to_end_reference,r.mandate_reference,
    r.creditor_id,r.return_reason,r.source,r.sources,r.enriched_by,value(r,'source'),value(r,'status'),value(r,'assignment')].join(' ').toLowerCase()
  searchable.set(r,text)
  return text
}
const closingBalances=new Map()
function indexTransactions(){
  searchable=new WeakMap()
  indexRows()
  closingBalances.clear()
  for(const r of data.rows){
    if(r.day_balance==null||!r.booked||informational(r))continue
    if(!closingBalances.has(r.account_key))closingBalances.set(r.account_key,new Map())
    const days=closingBalances.get(r.account_key)
    if(!days.has(r.booking_date))days.set(r.booking_date,new Map())
    days.get(r.booking_date).set(r.currency,{amount:r.day_balance,currency:r.currency})
  }
  indexProfileBalances()
}
// A category write replaces rows but keeps every amount and account name.
// Balances and the search text of all other rows remain valid.
function indexRows(){
  orders.clear()
  searchResults.clear()
  byKey.clear()
  const rows=data.rows
  resultKey=null
  for(const r of rows)byKey.set(r.key,byKey.has(r.key)?null:r)
  let i=0
  function prepare(){
    if(rows!==data?.rows)return
    const end=Math.min(i+400,rows.length)
    for(;i<end;i++){
      searchText(rows[i])
      decimalParts(rows[i])
    }
    if(i<rows.length)(window.requestIdleCallback||setTimeout)(prepare)
  }
  ;(window.requestIdleCallback||setTimeout)(prepare)
}
// Roll back the complete profile once per day, independently of visible filters.
// A mixed set with missing closing balances cannot yield a reliable total.
function indexProfileBalances(){
  const accounts=profileAccounts()
  const days=new Map()
  closingBalances.set('',days)
  if(accounts.some(a=>!a.booked_balance))return
  const balances=new Map(accounts.map(a=>[a.account_key,a.balances[0]]))
  for(const r of data.rows){
    if(!inProfile(r)||!r.booked||informational(r))continue
    const balance=balances.get(r.account_key)
    if(r.day_balance==null||r.currency!==balance?.currency)break
    if(!days.has(r.booking_date))days.set(r.booking_date,new Map(balances))
    const amount=String(r.amount)
    balances.set(r.account_key,{currency:r.currency,amount:decimalSum([balance,
      {amount:amount.startsWith('-')?amount.slice(1):'-'+amount.replace(/^\+/,'')}])})
  }
}
function orderedRows(){
  if(!orders.has(sort)){
    const numeric=sort==='amount'
    const entries=orders.get('booking_date').map(r=>({r,key:numeric?Number(r.amount):sort.endsWith('_date')?r[sort]||'':value(r,sort)}))
    entries.sort(numeric?(a,b)=>a.r.currency===b.r.currency?b.key-a.key:collate(b.r.currency,a.r.currency):
      (a,b)=>collate(b.key,a.key))
    orders.set(sort,entries.map(entry=>entry.r))
  }
  const ordered=orders.get(sort)
  return direction===-1?ordered:ordered.slice().reverse()
}
function filterCounts(){
  for(const b of filterButtons){
    const {filter:f,label}=b.dataset
    const excluded=filter==='!'+f,active=filter===f||excluded
    const count=whole(counts[f])
    b.classList.toggle('active',active)
    b.classList.toggle('excluded',excluded)
    b.classList.toggle('missing',!excluded&&f==='open'&&counts[f]>0)
    b.setAttribute('aria-pressed',String(active))
    b.title=excluded?'Ausgeblendet · Alle anzeigen':active&&f!=='all'?label+' ausblenden':label+' anzeigen'
    b.replaceChildren((excluded?'− ':'')+label+' ',node('span',count))
    if(excluded)b.setAttribute('aria-label',label+' ausgeblendet ('+count+')')
    else b.removeAttribute('aria-label')
  }
  for(const option of quickFilter.options){
    const f=quickName(option.value)
    option.dataset.label??=option.textContent
    option.textContent=option.dataset.label+' ('+(option.disabled?'–':whole(counts[f]))+')'
  }
  quickFilter.value=filter
  quickFilter.classList.toggle('excluded',filter.startsWith('!'))
  quickFilter.classList.toggle('missing',filter==='open'&&counts.open>0)
}
// The bookings behind one row of the evaluation. It has checked their kind and
// amount, and its categories do not include the bookings of subcategories.
function inDrill(r){
  return r.booked&&!isTransfer(r)&&!informational(r)&&r.currency===drill.currency&&Math.sign(Number(r.amount))===drill.sign&&
    r.category.length===drill.category.length&&drill.category.every((v,i)=>v===r.category[i])
}
// Project the latest inventory into the list only. It never enters the
// booking cache, read queue or balance calculations.
const bankDay=new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Berlin'})
function plannedTransfers(today=bankDay.format()){
  const rows=[]
  for(const a of profileAccounts()){
    const snapshot=a.scheduled_transfers
    if(!snapshot||account&&!isCurrentAccount(a))continue
    for(const [i,t] of snapshot.orders.entries()){
      if(t.execution_date<today)continue
      rows.push({...t,planned:true,as_of:t.as_of||snapshot.as_of,booked:false,category:t.category||[],source:t.source||'FinTS',
        key:t.key&&!t.ambiguous?t.key:'unassigned:'+a.account_key+':'+i,account:a.name,account_key:a.account_key,
        booking_date:t.execution_date,name:t.recipient,purpose:t.purpose,booking_text:t.booking_text||'Terminüberweisung',
        amount:'-'+t.amount,currency:t.currency})
    }
  }
  return rows
}
function insertPlanned(rows,planned){
  for(const r of planned){
    const i=rows.findIndex(other=>other.booking_date<=r.booking_date)
    rows.splice(i<0?rows.length:i,0,r)
  }
}
// A selected booking counts as read. Keep it in the unread view while it is
// selected, otherwise its details would close as soon as they open.
function filterRows(held){
  const name=quickName(),exclude=filter.startsWith('!')
  const keep=(filter==='unread'||filter==='!read')&&held?.size?held:null
  function accepts(row,state,open){
    if(name==='all')return true
    const match=name===state||name==='open'&&open||name==='pending'&&!row.planned&&!row.booked||
      name==='planned'&&!!row.planned||name==='transfer'&&isTransfer(row)||name==='unmatched'&&!!row.transfer_unmatched
    return exclude?!match:match
  }
  const q=el('search').value.toLowerCase().trim().split(/\s+/).filter(Boolean)
  // Both full snapshots and in-place read updates advance the revision.
  const today=bankDay.format()
  const scope=JSON.stringify([today,mode,data.revision,profile?.name,unboundDepot,accountKey,account,category,advanced.signature(),drill?.key])
  const query=q.join(' '),key=JSON.stringify([scope,filter,query])
  if(!keep&&key===resultKey)return
  resultKey=keep?null:key
  if(scope!==searchScope){
    searchResults.clear()
    searchScope=scope
  }
  // Cached matches precede the quick filters so their counts remain correct.
  // Adding characters to an AND query can only narrow the result.
  let candidates=searchResults.get(query)
  const collect=query&&!candidates?[]:null
  if(collect)for(const [prefix,hits] of searchResults){
    if(query.startsWith(prefix)&&(!candidates||hits.length<candidates.length))candidates=hits
  }
  const result=[]
  filteredKeys.clear()
  counts={all:0,open:0,unread:0,read:0,pending:0,planned:0,transfer:0,unmatched:0}
  let proposals=0,summaries=0,observations=0
  const standalone=unboundDepot||account&&!accountKey&&!data.accounts.some(isCurrentAccount)
  for(const r of standalone?[]:candidates||data.rows){
    if(!candidates){
      if(!inProfile(r))continue
      if(accountKey?accountKey!==r.account_key:account&&account!==r.account)continue
      if(category.length&&!category.every((v,i)=>v===r.category[i]))continue
      if(!advanced.matches(r)||drill&&!inDrill(r))continue
    }
    if(collect){
      const text=searchText(r)
      if(!q.every(word=>text.includes(word)||moneyMatches(r,word)))continue
      collect.push(r)
    }
    if(informational(r)){
      if(filter==='all'||exclude){
        if(r.observation_only)observations++
        else summaries++
        result.push(r)
      }
      continue
    }
    const open=lacksCategory(r)
    const state=r.read?'read':'unread'
    filteredKeys.add(r.key)
    counts.all++
    counts[state]++
    if(open)counts.open++
    if(isTransfer(r))counts.transfer++
    if(r.transfer_unmatched)counts.unmatched++
    if(!r.booked)counts.pending++
    if(accepts(r,state,open)||keep?.has(r.key)){
      result.push(r)
      if(r.suggestion)proposals++
    }
  }
  if(collect){
    if(searchResults.size>=4)searchResults.delete(searchResults.keys().next().value)
    searchResults.set(query,collect)
  }
  selectable=result.length-summaries-observations
  let plannedCount=0
  if(!standalone&&!drill&&mode==='transactions'){
    const planned=plannedTransfers(today).filter(r=>advanced.matches(r)&&
      category.every((v,i)=>v===r.category[i])&&q.every(word=>searchText(r).includes(word)||moneyMatches(r,word)))
    counts.planned=planned.length
    counts.open+=planned.filter(lacksCategory).length
    counts.transfer+=planned.filter(isTransfer).length
    const visible=planned.filter(r=>accepts(r,null,lacksCategory(r)))
    plannedCount=visible.length
    insertPlanned(result,visible)
  }
  noMatch=!standalone&&!result.length&&(!!drill||isFiltered())
  if(standalone)listStatus='Diesem Depot sind keine Buchungen eindeutig zugeordnet.'
  else if(!result.length)listStatus=noMatch?'Keine passenden Buchungen':'Noch keine Buchungen vorhanden'
  else listStatus=[
    selectable&&counted(selectable,'Buchung','Buchungen'),
    plannedCount&&counted(plannedCount,'geplante Buchung','geplante Buchungen'),
    proposals&&counted(proposals,'Kategorievorschlag','Kategorievorschläge'),
    observations&&counted(observations,'PayPal-Nachweis','PayPal-Nachweise'),
    summaries&&counted(summaries,'Kartenabrechnung','Kartenabrechnungen')+' nicht mitgezählt'
  ].filter(Boolean).join(' · ')
  filterCounts()
  orders.clear()
  orders.set('booking_date',result)
}
function isFiltered(){
  return filter!=='all'||!!category.length||!!el('search').value.trim()||advanced.isActive()
}
// An empty table does not tell why. Name the filters and offer the way back.
function showEmpty(){
  const box=el('empty')
  box.hidden=list.hidden||!!shown.length
  if(box.hidden)return
  box.replaceChildren(node('strong',listStatus))
  if(!noMatch)return
  const query=el('search').value.trim(),period=periodLabel()
  const terms=[drill?.label,query&&'Suche „'+query+'“',filter!=='all'&&quickFilter.selectedOptions[0].dataset.label,path(category),
    period!=='Alle Jahre'&&period,...advanced.describe()].filter(Boolean)
  box.append(node('span','Aktiv: '+terms.join(' · ')))
  if(isFiltered())box.append(button('Filter zurücksetzen',clearFilters))
}
function clearFilters(){
  filter='all'
  category=[]
  el('search').value=''
  advanced.reset()
  // The button just used is now disabled or gone.
  ;(list.hidden?el('year'):list).focus({preventScroll:true})
}
function render(reset=true){
  if(!data)return
  if(advanced.rollForward())yearOptions()
  const a=data.accounts.find(isCurrentAccount)
  el('title').textContent=a?accountLabel(a):account||'Alle Konten'
  const id=JSON.stringify(category)
  if(!activeCategory?.isConnected||activeCategory.dataset.category!==id){
    if(activeCategory)setCurrent(activeCategory,false)
    activeCategory=[...el('categories').querySelectorAll('[data-category]')].find(item=>item.dataset.category===id)
    if(activeCategory)setCurrent(activeCategory,true)
  }
  el('clear').hidden=!category.length
  el('clear').textContent=path(category)+' ×'
  el('clear').title='Filter für '+path(category)+' entfernen'
  el('clear').setAttribute('aria-label',el('clear').title)
  el('available').textContent=a?.available!=null?'Verfügbar'+(a.available_at?' (Stand '+date(a.available_at)+')':'')+' · '+euros(a.available,a.available_currency||'EUR'):''
  if(mode!=='drill')drill=null
  // The evaluation covers all booked transactions, whether read or not, and
  // no transfers. Filters without an effect there must not narrow it unseen.
  const hidden=f=>f==='open'&&!categoriesEnabled()||f==='planned'&&mode!=='transactions'||
    mode==='breakdown'&&f!=='all'&&f!=='open'||mode==='drill'&&(f==='transfer'||f==='unmatched')
  if(hidden(quickName()))filter='all'
  for(const b of filterButtons)b.hidden=hidden(b.dataset.filter)
  for(const option of quickFilter.options)option.hidden=option.disabled=hidden(quickName(option.value))
  el('resetFilters').disabled=!isFiltered()
  const previous=reset||list.hidden?null:captureSelection()
  // Only a portfolio has a history view. All others show their chart above the list.
  const depot=data.holdings?.some(d=>matchesDepot(d))
  el('trend').hidden=!depot
  if(mode==='trend'&&!depot)mode='transactions'
  if(mode==='trend'){
    bankViews.overview()
    showEmpty()
    return hideTable()
  }
  filterRows(previous?.keys)
  const before=shown,prior=cursor
  shown=mode==='breakdown'?orders.get('booking_date'):orderedRows()
  bankViews.overview()
  showEmpty()
  if(list.hidden)return hideTable()
  table(previous)
  if(reading||!saving||!previous?.keys.size||!selectable)return
  if(selected.size){
    if(cursor!==prior)reveal(cursor)
    return
  }
  // A rule or bulk edit can remove neighbours as well. Continue in the old
  // reading order from the first selected booking that left the result.
  const start=before.findIndex(row=>previous.keys.has(row.key))
  // Avoid indexing the entire result when only the current row disappeared.
  if(shown[start]&&!informational(shown[start])&&shown[start].key===before[start+1]?.key)return choose(start)
  const remaining=new Map()
  shown.forEach((row,i)=>{if(!informational(row))remaining.set(row.key,i)})
  for(let i=start+1;i<before.length;i++){
    const next=remaining.get(before[i].key)
    if(next!==undefined)return choose(next)
  }
  for(let i=start-1;i>=0;i--){
    const previousIndex=remaining.get(before[i].key)
    if(previousIndex!==undefined)return choose(previousIndex)
  }
  choose(remaining.values().next().value)
}
function hideTable(){
  selected.clear()
  cursor=anchor=-1
  list.removeAttribute('aria-activedescendant')
  el('inspector').hidden=true
}
function captureSelection(){
  const first=indexAt(list.scrollTop)
  return {
    keys:new Set(Array.from(selected,i=>shown[i].key)),
    cursor:shown[cursor]?.key,anchor:shown[anchor]?.key,backwards:anchor>cursor,
    first:list.scrollTop?shown[first]?.key:null,offset:list.scrollTop-(offsets[first]||0),top:list.scrollTop
  }
}
function table(previous=captureSelection()){
  if(list.hidden)return
  selected.clear()
  cursor=anchor=-1
  let first=-1,lastSelected=-1
  if(previous)for(let i=0;i<shown.length;i++){
    if(selected.size===previous.keys.size&&(first>=0||previous.first==null)&&
      (cursor>=0||previous.cursor==null)&&(anchor>=0||previous.anchor==null))break
    const r=shown[i]
    if(r.key===previous.first)first=i
    if(r.key===previous.cursor)cursor=i
    if(r.key===previous.anchor)anchor=i
    if(!informational(r)&&previous.keys.has(r.key)){
      selected.add(i)
      lastSelected=i
    }
  }
  if(selected.size&&(anchor<0||cursor<0)){
    const firstSelected=selected.values().next().value
    if(anchor<0)anchor=previous.backwards?lastSelected:firstSelected
    if(cursor<0)cursor=previous.backwards?firstSelected:lastSelected
  }
  buildHeader()
  inspect()
  layout()
  const target=first<0?previous?.top||0:offsets[first]+previous.offset
  const top=Math.max(0,Math.min(target,offsets[shown.length]+el('head').offsetHeight-list.clientHeight))
  paint(top,true)
  list.scrollTop=top
  lastTop=list.scrollTop
  mark()
}
function sortTransactions(column,order){
  sort=column
  direction=order
  if(list.hidden)return
  const previous=captureSelection()
  previous.top=0
  previous.first=null
  shown=orderedRows()
  table(previous)
  reveal(cursor)
  // Nobody has seen the bookings between the top and the selection.
  lastTop=list.scrollTop
}
// Day headings already show the date, so the rows below them leave it out.
// The chosen columns stay complete for copying and for all other orders.
function grouped(){
  return sort==='booking_date'&&prefs.days!==false
}
function visibleColumns(chosen=columns){
  return chosen.filter(k=>profileColumn(k)&&(!grouped()||k!=='booking_date'))
}
let headerKey
function buildHeader(){
  const signature=[...columns,categoriesEnabled(),grouped(),sort,direction].join()
  if(signature===headerKey)return
  headerKey=signature
  const visible=visibleColumns(),dated=visible.includes('booking_date')
  list.classList.toggle('standard',visible.join()===visibleColumns(defaults).join())
  list.classList.toggle('grouped',grouped())
  const head=node('tr')
  head.setAttribute('role','row')
  head.setAttribute('aria-rowindex',1)
  function heading(k){
    const cell=node('th','',k)
    cell.setAttribute('role','columnheader')
    if(k===sort)cell.setAttribute('aria-sort',direction===1?'ascending':'descending')
    cell.append(button(labels[k]+(k===sort?(direction===1?' ↑':' ↓'):''),()=>{
      sortTransactions(k,k===sort?-direction:1)
      el('head').querySelector('[aria-sort] button').focus({preventScroll:true})
    }))
    return cell
  }
  // Without a date column, the space above the row buttons sorts by date.
  const first=dated?node('th'):heading('booking_date')
  first.setAttribute('role','columnheader')
  if(dated)first.setAttribute('aria-label','Aktionen')
  head.append(first)
  const start=dated?55:76
  let min=start
  const widths=visible.map(k=>{
    const size={booking_date:104,value_date:118,amount:142,category:146,party:185}[k]||150
    min+=size
    return 'minmax('+size+'px,'+(k==='party'?4:k==='category'?1.5:1)+'fr)'
  })
  list.style.setProperty('--tracks',start+'px '+widths.join(' '))
  list.style.setProperty('--minimum',min+'px')
  head.append(...visible.map(heading))
  el('head').replaceChildren(head)
}

// Fixed grid tracks make scroll offsets independent of the currently mounted
// rows. Day headers have their own height and belong to the first row of a day.
let offsets=[],dayHeight,rowHeight,windowStart=-1,windowEnd=-1
const mounted=new Map()
function startsDay(i){
  return grouped()&&shown[i].booking_date!==shown[i-1]?.booking_date
}
function layout(){
  const style=getComputedStyle(list)
  dayHeight=parseFloat(style.getPropertyValue('--day-height'))
  rowHeight=parseFloat(style.getPropertyValue('--row-height'))
  offsets=new Float64Array(shown.length+1)
  let days=0
  for(let i=0;i<shown.length;i++){
    if(startsDay(i))days++
    offsets[i+1]=(i+1)*rowHeight+days*dayHeight
  }
  list.setAttribute('aria-rowcount',1+shown.length+days)
}
function indexAt(y){
  let lo=0,hi=shown.length
  while(lo<hi){
    const mid=(lo+hi)>>1
    if(offsets[mid+1]<=y)lo=mid+1
    else hi=mid
  }
  return lo
}
function dayHeader(i){
  const day=shown[i].booking_date
  const header=node('tr','','day'),cell=node('th'),line=node('div','','line')
  header.setAttribute('role','row')
  cell.setAttribute('role','rowheader')
  cell.colSpan=visibleColumns().length+1
  const stamp=weekday.format(new Date(day+'T12:00:00'))
  line.append(node('span',stamp))
  const balances=closingBalances.get(accountKey)?.get(day)
  if(balances){
    const total=node('b','Saldo ')
    total.append(...totals([...balances.values()]))
    line.append(total)
  }
  line.title=[...line.children].map(c=>c.textContent).join(' · ')
  cell.append(line)
  header.append(cell)
  return header
}
function readButton(b,r){
  b.classList.toggle('unread',!r.read)
  b.title=r.read?'Gelesen · Als ungelesen markieren':'Ungelesen · Als gelesen markieren'
  b.setAttribute('aria-label',b.title)
}
function mount(i){
  const r=shown[i],tr=node('tr','','entry')
  tr.id='entry-'+i
  tr.setAttribute('role','row')
  const cell=node('td','','rowControls')
  cell.setAttribute('role','gridcell')
  // The keyboard moves from row to row, past the day headings.
  if(grouped())cell.append(node('span',display(r,'booking_date'),'rowDate'))
  const copy=button('',e=>{
    e.stopPropagation()
    copyRows([r])
  })
  copy.className='copyRow'
  copy.title=r.planned?'Geplante Buchung kopieren':'Buchung kopieren (Strg/⌘ + C)'
  copy.setAttribute('aria-label',copy.title)
  copy.tabIndex=-1
  cell.append(copy)
  const read=button('',e=>{
    e.stopPropagation()
    setRead([r])
  })
  read.className='read'
  read.tabIndex=-1
  read.disabled=!!opening
  if(!r.planned&&!informational(r)){
    readButton(read,r)
    cell.append(read)
  }
  tr.append(cell)
  for(const k of visibleColumns()){
    const text=display(r,k)
    const td=node('td',text,k+(k!=='amount'||Number(r.amount)<0?'':Number(r.amount)>0?' positive':' zero'))
    td.setAttribute('role','gridcell')
    td.title=text
    if(k==='category'&&!informational(r)&&(!isTransfer(r)||r.category.length&&r.category[0]!=='Umbuchungen')){
      const tag=button(r.category.at(-1)||(r.category_optional?'Nicht nötig':'Zuordnen …'),e=>{
        e.stopPropagation()
        if(!selected.has(i))choose(i)
        pickCategory()
      })
      tag.className='ribbon'+(r.category.length?'':' empty')
      tag.dataset.tone=tone(r.category)
      // Enter opens it from the grid. A tab stop per row would never end.
      tag.tabIndex=-1
      tag.disabled=!!opening
      tag.title=r.category.length?text:r.category_optional?'Laut Profil ist keine Kategorie nötig':'Kategorie zuordnen'
      td.replaceChildren(tag)
    }
    if(k==='party'&&isTransfer(r)&&(!visibleColumns().includes('category')||r.category.length&&r.category[0]!=='Umbuchungen')){
      td.prepend(node('span','↔ ','reserved'))
      td.title='Umbuchung · '+td.title
    }
    if(k==='party'&&r.purpose){
      td.append(node('small',display(r,'purpose')))
      td.title+='\n'+display(r,'purpose')
    }
    if(k==='amount'){
      if(r.planned){
        td.classList.add('reserved')
        if(!columns.includes('status'))td.append(node('small',value(r,'status')))
        td.title+=' · '+value(r,'status')
      }else if(r.observation_only){
        td.classList.add('noticeAmount')
        td.append(node('small','PayPal-Nachweis'))
        td.title+=' · Nicht mitgezählt'
      }else if(!r.booked&&!columns.includes('status'))td.append(node('small','Vorgemerkt','reserved'))
      if(r.source_conflict){
        const flag=node('span','!','conflict')
        flag.title='Die Quellen stimmen bei dieser Buchung nicht überein'
        flag.setAttribute('role','img')
        flag.setAttribute('aria-label',flag.title)
        td.prepend(flag)
      }
    }
    tr.append(td)
  }
  tr.onclick=e=>{
    list.focus({preventScroll:true})
    choose(i,e.shiftKey,e.ctrlKey||e.metaKey)
    if(mobileRail.matches&&e.detail&&!e.shiftKey&&!e.ctrlKey&&!e.metaKey&&!el('inspector').hidden)
      el('inspector').scrollIntoView({block:'nearest'})
  }
  const heading=startsDay(i)?dayHeader(i):null
  const position=2+i+(offsets[i+1]-(i+1)*rowHeight)/dayHeight
  tr.setAttribute('aria-rowindex',position)
  heading?.setAttribute('aria-rowindex',position-1)
  return {tr,read,heading}
}
const topGap=document.createElement('tr'),bottomGap=document.createElement('tr')
for(const spacer of [topGap,bottomGap]){
  spacer.className='gap'
  spacer.setAttribute('aria-hidden','true')
}
function paint(top=list.scrollTop,force=false){
  if(list.hidden)return
  const start=Math.max(0,indexAt(top)-6)
  const end=Math.min(shown.length,indexAt(top+list.clientHeight)+7)
  if(!force&&start===windowStart&&end===windowEnd)return
  windowStart=start
  windowEnd=end
  const body=el('rows'),focused=body.contains(document.activeElement)
  if(force){
    mounted.clear()
    body.replaceChildren(topGap,bottomGap)
  }
  for(const [i,item] of mounted){
    if(i>=start&&i<end)continue
    item.tr.remove()
    item.heading?.remove()
    mounted.delete(i)
  }
  let before=bottomGap
  for(let i=end-1;i>=start;i--){
    if(!mounted.has(i)){
      const item=mount(i)
      mounted.set(i,item)
      body.insertBefore(item.tr,before)
      if(item.heading)body.insertBefore(item.heading,item.tr)
      markRow(i)
    }
    const item=mounted.get(i)
    before=item.heading||item.tr
  }
  topGap.style.height=offsets[start]+'px'
  bottomGap.style.height=(offsets[shown.length]-offsets[end])+'px'
  if(focused&&!body.contains(document.activeElement))list.focus({preventScroll:true})
  syncCursor()
}
function syncCursor(){
  const item=mounted.get(cursor)
  if(item)list.setAttribute('aria-activedescendant',item.tr.id)
  else list.removeAttribute('aria-activedescendant')
}
let lastTop=0
list.addEventListener('scroll',()=>{
  if(list.hidden||!offsets.length)return
  const top=list.scrollTop
  const height=list.clientHeight-el('head').offsetHeight
  const edge=y=>indexAt(y+height+rowHeight-0.01)
  if(top>lastTop)setRead(shown.slice(indexAt(lastTop),indexAt(top)),true)
  else if(top<lastTop)setRead(shown.slice(edge(top),edge(lastTop)),true)
  lastTop=top
  paint()
},{passive:true})
new ResizeObserver(()=>{
  if(!offsets.length||list.hidden)return
  const style=getComputedStyle(list)
  if(rowHeight!==parseFloat(style.getPropertyValue('--row-height'))||
      dayHeight!==parseFloat(style.getPropertyValue('--day-height')))table()
  else paint()
}).observe(list)
function reveal(i){
  if(!shown[i])return
  const end=offsets[i+1],height=list.clientHeight-el('head').offsetHeight
  if(offsets[i]<list.scrollTop)list.scrollTop=offsets[i]
  else if(end>list.scrollTop+height)list.scrollTop=end-height
  paint()
}
function choose(i,range=false,toggle=false){
  if(!shown[i]||toggle&&informational(shown[i]))return
  const prior=cursor,small=(!selected.size||selected.size===1&&selected.has(prior))&&!toggle&&!range
  cursor=i
  if(!toggle)selected.clear()
  if(range&&anchor>=0){
    for(let n=Math.min(i,anchor);n<=Math.max(i,anchor);n++)if(!informational(shown[n]))selected.add(n)
  }else{
    anchor=i
    if(selected.has(i))selected.delete(i)
    else if(!informational(shown[i]))selected.add(i)
  }
  mark(small?[prior,i]:mounted.keys())
  inspect()
  reveal(cursor)
  if(selected.has(i))setRead(range?[...selected].map(n=>shown[n]):[shown[i]],true)
}
function selectAll(on){
  selected.clear()
  if(on)setRead(shown,true)
  if(on)shown.forEach((row,i)=>{if(!informational(row))selected.add(i)})
  cursor=anchor=selected.values().next().value??-1
  mark()
  inspect()
}
function markRow(i){
  const item=mounted.get(i)
  if(!item)return
  item.tr.classList.toggle('selected',selected.has(i)||cursor===i&&informational(shown[i]))
  if(!informational(shown[i]))item.tr.setAttribute('aria-selected',String(selected.has(i)))
}
function mark(indices=mounted.keys()){
  syncCursor()
  for(const i of indices)markRow(i)
}
// Sequence rapid toggles against the last requested state, including writes
// waiting in the queue. Persist and display only server-confirmed changes.
// Scrolling adds to the waiting batch instead of queueing a request per frame.
const plannedReads=new Map()
let waitingRead
function setRead(rows,read){
  rows=rows.filter(r=>!r.planned)
  if(opening){
    if(read)for(const r of rows)if(!r.read&&!informational(r))opening.seen.add(r.key)
    return
  }
  const state=r=>plannedReads.get(r.key)?.read??r.read
  read??=rows.some(r=>!state(r))
  const keys=rows.filter(r=>r&&byKey.get(r.key)&&!informational(r)&&state(r)!==read).map(r=>r.key)
  if(!keys.length)return
  if(keys.length>4000){
    for(let i=0;i<keys.length;i+=4000)setRead(keys.slice(i,i+4000).map(k=>byKey.get(k)),read)
    return
  }
  const joined=waitingRead?.read===read&&waitingRead.keys.length+keys.length<=4000
  const body=joined?waitingRead:{keys:[],read}
  body.keys.push(...keys)
  for(const key of keys)plannedReads.set(key,body)
  if(joined)return
  waitingRead=body
  refresh({endpoint:'read',body}).finally(()=>{
    for(const key of body.keys)if(plannedReads.get(key)===body)plannedReads.delete(key)
  })
}
function updateReadState({keys,read}){
  profileBar()
  if(list.hidden)return
  if(['read','unread'].includes(quickName()))return render(false)
  for(const [i,item] of mounted)readButton(item.read,shown[i])
  for(const key of keys)if(filteredKeys.has(key))counts.read+=read?1:-1
  counts.unread=counts.all-counts.read
  filterCounts()
  inspect()
}

async function copyRows(rows){
  const money=new Intl.NumberFormat('en-US',{useGrouping:false,minimumFractionDigits:2,maximumFractionDigits:20})
  // Payers choose names and purposes. Keep a spreadsheet from running them as a formula.
  const plain=v=>String(v??'').replace(/[\r\n\t]+/g,' ').replace(/^(?=\s*[=+\-@＝＋－＠])/,"'")
  const text=rows.map(r=>{
    const amount=money.format(r.amount)
    if(prefs.copy==='amount')return amount
    if(prefs.copy==='purpose')return plain(r.purpose)
    if(prefs.copy==='columns')return columns.filter(profileColumn).map(k=>k==='amount'?display(r,k):
      plain(k==='party'&&r.purpose?display(r,k)+' · '+display(r,'purpose'):display(r,k))).join('\t')
    const clean=[...[r.booking_date,r.name,r.purpose,r.counterparty_account,r.counterparty_bank].map(plain),amount]
    if(prefs.copy==='csv'){
      clean[5]=amount.replace('.',',')
      return clean.map(v=>'"'+v.replaceAll('"','""')+'"').join(';')
    }
    return clean.join('\t')
  }).join('\n')
  try{
    if(navigator.clipboard)await navigator.clipboard.writeText(text)
    else{
      const field=node('textarea')
      field.value=text
      const previous=document.activeElement
      document.body.append(field)
      try{
        field.select()
        if(!document.execCommand('copy'))throw Error('Copy unavailable')
      }finally{field.remove();previous?.focus({preventScroll:true})}
    }
    announce(counted(rows.length,'Buchung','Buchungen')+' kopiert')
  }catch{announce('Kopieren fehlgeschlagen. Bitte prüfe die Zwischenablage-Berechtigung.',el('info'),true)}
}
