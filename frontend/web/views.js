// Classic deferred script. App state and helpers are available when a view opens.
window.bankViews=(()=>{
  const types=[['auto','Automatisch'],['turnover','Tagesumsätze']]
  const spacings=[['8','Eng'],['16','Normal'],['32','Weit']]
  function select(label,choices,value,change){
    const field=node('select')
    field.setAttribute('aria-label',label)
    for(const [key,text] of choices)field.add(new Option(text,key,false,key===value))
    field.onchange=()=>change(field.value)
    return field
  }
  function save(){
    el('viewSaveError')?.remove()
    try{localStorage.setItem('bank-sinatra.view',JSON.stringify(prefs))}
    catch{
      const notice=node('p','Der Browser konnte die Einstellungen nicht speichern.')
      notice.id='viewSaveError'
      notice.setAttribute('role','alert')
      const panel=el('popup').open?el('content'):el('chart')
      panel.prepend(notice)
    }
  }
  // Legacy snapshots without opaque keys must never change global defaults.
  const temporary=new WeakMap()
  const override=a=>a?.account_key?prefs.graphs?.[a.account_key]||{}:temporary.get(a)||{}
  function configure(a,key,value){
    if(a){
      const graph={...override(a)}
      if(value==='')delete graph[key]
      else graph[key]=value
      if(!a.account_key)return temporary.set(a,graph)
      prefs.graphs={...prefs.graphs,[a.account_key]:graph}
      if(!Object.keys(graph).length)delete prefs.graphs[a.account_key]
    }else prefs[key]=value
  }
  // Without a choice, a phone keeps its space for the list. A portfolio's history
  // view has no list, so its chart starts open everywhere.
  const visible=(a,depot)=>override(a).chart??prefs.chart??(!!depot||!phone.matches)
  const chartType=a=>override(a).type||prefs.type||'auto'
  const stamp=p=>date(p.date+'T12:00:00')
  const byDay=(a,b)=>a.date<b.date?-1:a.date>b.date?1:0
  const valid=value=>value!=null&&String(value).trim()!==''&&Number.isFinite(Number(value))
  const booked=r=>r.booked&&!r.statement_summary&&r.observation_only!==true

  // The canonical result is independent of the current table sort. A new
  // filter or snapshot replaces it. Category edits replace whole rows.
  const lastResult=new WeakMap()
  function cashSource(key){
    const rows=orders.get('booking_date')||shown
    const previous=lastResult.get(key)
    if(previous===rows||previous?.length===rows.length&&rows.every((r,i)=>r===previous[i]))return previous
    lastResult.set(key,rows)
    return rows
  }

  const seriesCache=new WeakMap()
  function cashSeries(rows){
    if(seriesCache.has(rows))return seriesCache.get(rows)
    const series=new Map()
    for(const r of rows){
      if(!booked(r))continue
      let entry=series.get(r.currency)
      if(!entry)series.set(r.currency,entry={rows:[],hasBalances:false})
      const last=entry.rows[entry.rows.length-1]
      if(last&&last.booking_date<r.booking_date)entry.unsorted=true
      entry.rows.push(r)
      if(!entry.hasBalances&&valid(r.day_balance))entry.hasBalances=true
    }
    seriesCache.set(rows,series)
    return series
  }

  // Group only the displayed currency and metric. In particular, account
  // balances never require parsing or adding individual transaction amounts.
  function dailyPoints(entry,flow){
    const metric=flow?'turnover':'balances'
    if(entry[metric])return entry[metric]
    const rows=entry.rows,points=[]
    // The ledger arrives newest first. Only the private currency bucket
    // may need sorting if the caller supplied a differently ordered list.
    if(entry.unsorted){
      rows.sort((a,b)=>b.booking_date.localeCompare(a.booking_date))
      entry.unsorted=false
    }
    for(let end=rows.length;end>0;){
      const date=rows[end-1].booking_date
      let start=end-1
      while(start>0&&rows[start-1].booking_date===date)start--
      if(flow){
        const value=decimalSum(rows.slice(start,end))
        points.push({date,value,count:end-start})
      }else{
        for(let i=end-1;i>=start;i--){
          const value=rows[i].day_balance
          if(!valid(value))continue
          points.push({date,value})
          break
        }
      }
      end=start
    }
    entry[metric]=points
    return points
  }

  const histories=new WeakMap()
  function depotHistory(depot){
    if(!histories.has(depot)){
      const history=(depot.history||[]).filter(p=>p.date&&p.currency&&valid(p.value)).sort(byDay)
      histories.set(depot,history.reverse())
    }
    return histories.get(depot)
  }
  function depotSeries(depot){
    if(seriesCache.has(depot))return seriesCache.get(depot)
    const series=new Map(),history=depotHistory(depot)
    for(let i=history.length-1;i>=0;i--){
      const p=history[i]
      if(!series.has(p.currency))series.set(p.currency,[])
      series.get(p.currency).push(p)
    }
    seriesCache.set(depot,series)
    return series
  }

  // Preserve differences smaller than the standard currency precision.
  const formats=new Map()
  function valuation(value,currency){
    if(!formats.has(currency))formats.set(currency,new Intl.NumberFormat('de-DE',{
      style:'currency',currency,maximumFractionDigits:20
    }))
    return formats.get(currency).format(value)
  }
  const scale=new Intl.NumberFormat('de-DE',{minimumFractionDigits:2,maximumFractionDigits:4,trailingZeroDisplay:'stripIfInteger'})
  let dispose=()=>{}
  function chart(points,currency,caption,flow,bar){
    const panel=el('chart'),last=points.length-1
    const details=node('span','','graph-detail')
    const plot=node('div','','graph-plot')
    const axis=node('div','','graph-axis')
    const scroller=node('div','','graph-scroll')
    const strip=node('div','','graph-strip')
    const svg=tag=>document.createElementNS('http://www.w3.org/2000/svg',tag)
    const graph=svg('svg'),baseline=svg('path'),positive=svg('path'),negative=svg('path'),marker=svg('path'),ticks=svg('g')
    const above=svg('path'),below=svg('path')
    graph.setAttribute('aria-hidden','true')
    baseline.setAttribute('class','baseline')
    negative.setAttribute('class','outflow')
    marker.setAttribute('class','marker')
    above.setAttribute('class','tip')
    below.setAttribute('class','tip outflow')
    graph.append(baseline,positive,negative,above,below,marker,ticks)
    strip.append(graph)
    scroller.append(strip)
    plot.append(axis,scroller)
    const back=button('←',()=>move(index-page(),true)),forward=button('→',()=>move(index+page(),true))
    back.setAttribute('aria-label',back.title='Frühere Tage')
    forward.setAttribute('aria-label',forward.title='Spätere Tage')
    bar.append(details,back,forward)
    panel.append(plot)
    scroller.tabIndex=0
    scroller.setAttribute('role','slider')
    scroller.setAttribute('aria-label',caption+' in '+currency+' · '+stamp(points[0])+(last?' bis '+stamp(points[last]):''))
    scroller.setAttribute('aria-valuemin','1')
    scroller.setAttribute('aria-valuemax',String(points.length))

    let low=flow?0:Infinity,high=flow?0:-Infinity
    for(const p of points){
      low=Math.min(low,Number(p.value))
      high=Math.max(high,Number(p.value))
    }
    // One salary or purchase would flatten all other days. Limit the axis to
    // twice the value that nine out of ten days stay below.
    if(flow&&points.length>=10){
      const sizes=points.map(p=>Math.abs(Number(p.value))).sort((a,b)=>a-b)
      let limit=2*sizes[Math.floor(sizes.length*.9)]
      const digit=10**Math.floor(Math.log10(limit||1))
      limit=Math.ceil(limit/digit)*digit
      if(limit&&high>1.5*limit)high=limit
      if(limit&&low<-1.5*limit)low=-limit
    }
    axis.append(node('span',scale.format(high)),node('span',low===high?'':scale.format(low)))
    let width=0,height=0,step=16,index=last,frame,drag
    const page=()=>Math.max(1,Math.floor(width/step)-1)
    const clamp=i=>Math.max(0,Math.min(last,i))
    const x=(i,offset=scroller.scrollLeft)=>(i+.5)*step-offset
    const y=v=>low===high?height/2:5+(height-10)*(high-v)/(high-low)
    function mark(i){
      index=clamp(i)
      const p=points[index]
      const text=[stamp(p),p.alternatives?.length?valuation(p.value,currency):euros(p.value,currency),p.source&&sourceLabel(p.source),
        p.count&&counted(p.count,'Buchung','Buchungen')].filter(Boolean).join(' · ')
      details.textContent=details.title=text
      back.disabled=index===0
      forward.disabled=index===last
      scroller.setAttribute('aria-valuenow',String(index+1))
      scroller.setAttribute('aria-valuetext',text)
      marker.setAttribute('d','M'+x(index)+' 0V'+height)
    }
    // A native scroll strip covers the entire history. Only paint the visible
    // slice, using a fixed number of paths even with many years of bookings.
    function draw(){
      frame=0
      if(!width||height<10)return
      const offset=scroller.scrollLeft
      const first=clamp(Math.floor(offset/step))
      const end=clamp(Math.ceil((offset+width)/step)-1)
      if(x(index)<0||x(index)>width)mark(x(index)<0?Math.min(first+1,end):Math.max(first,end-1))
      else marker.setAttribute('d','M'+x(index)+' 0V'+height)
      const paths=['',''],tips=['',''],labels=document.createDocumentFragment()
      const interval=Math.ceil(112/step)
      for(let i=first;i<=end;i++){
        const point=points[i],v=Number(point.value),left=x(i,offset),top=y(v)
        const side=v<0?1:0
        if(v>high||v<low){
          // The bar goes on beyond the axis: a gap, then an arrowhead at the edge.
          const edge=side?height:0,back=side?-1:1,half=Math.min(5,step/2-.5)
          paths[side]+='M'+left+' '+y(0)+'V'+(edge+back*12)
          tips[side]+='M'+(left-half)+' '+(edge+back*7)+'h'+2*half+'L'+left+' '+edge+'z'
        }else paths[side]+=flow?'M'+left+' '+y(0)+'V'+top:'M'+left+' '+top+'h0'
        if((last-i)%interval===0){
          const label=svg('text')
          label.setAttribute('x',Math.max(37,Math.min(width-37,left)))
          label.setAttribute('y',height+14)
          label.textContent=stamp(point)
          labels.append(label)
        }
      }
      ticks.replaceChildren(labels)
      positive.setAttribute('d',paths[0])
      negative.setAttribute('d',paths[1])
      above.setAttribute('d',tips[0])
      below.setAttribute('d',tips[1])
    }
    function schedule(){if(!frame)frame=requestAnimationFrame(draw)}
    function move(i,paging=false){
      if(paging)scroller.scrollLeft+=(i-index)*step
      mark(i)
      if(!paging){
        if(x(index)<step/2)scroller.scrollLeft=index*step
        else if(x(index)>width-step/2)scroller.scrollLeft=(index+1)*step-width
      }
      schedule()
    }
    const observer=new ResizeObserver(()=>{
      const oldWidth=width
      width=scroller.clientWidth
      height=graph.clientHeight-18
      if(!width||height<10)return
      step=Math.max(spacings.some(([s])=>s===prefs.spacing)?Number(prefs.spacing):16,width/points.length)
      strip.style.width=Math.max(width,step*points.length)+'px'
      graph.style.width=width+'px'
      baseline.setAttribute('d',low<=0&&high>=0?'M0 '+y(0)+'H'+width:'')
      if(oldWidth!==width)scroller.scrollLeft=(index+.5)*step-width/2
      schedule()
    })
    observer.observe(scroller)
    dispose=()=>{observer.disconnect();cancelAnimationFrame(frame)}
    mark(index)
    scroller.onscroll=schedule
    scroller.onkeydown=e=>{
      const keys={ArrowLeft:index-1,ArrowRight:index+1,ArrowUp:index-1,ArrowDown:index+1,
        Home:0,End:last,PageUp:index-page(),PageDown:index+page()}
      if(!Object.hasOwn(keys,e.key))return
      e.stopPropagation()
      if(e.altKey||e.ctrlKey||e.metaKey)return
      e.preventDefault()
      move(keys[e.key],e.key==='PageUp'||e.key==='PageDown')
    }
    scroller.onwheel=e=>{
      if(e.ctrlKey||e.deltaX||!e.deltaY)return
      const before=scroller.scrollLeft
      scroller.scrollLeft+=e.deltaY*(e.deltaMode===1?step:e.deltaMode===2?width:1)
      if(scroller.scrollLeft!==before)e.preventDefault()
    }
    function inspect(e){
      const at=e.clientX-scroller.getBoundingClientRect().left+scroller.scrollLeft
      const next=clamp(Math.floor(at/step))
      if(index!==next)mark(next)
    }
    graph.onpointerdown=e=>{
      if(e.button!==0)return
      // Leave the bottom margin to native overlay scrollbars.
      if(e.pointerType==='mouse'&&e.clientY-graph.getBoundingClientRect().top>height+5)return
      inspect(e)
      if(e.pointerType==='mouse'){
        drag={left:scroller.scrollLeft,x:e.clientX}
        scroller.setPointerCapture(e.pointerId)
      }
    }
    scroller.onlostpointercapture=()=>{drag=null}
    scroller.onpointermove=e=>{
      if(drag)scroller.scrollLeft=drag.left+drag.x-e.clientX
      else if(e.pointerType!=='touch')inspect(e)
    }
  }

  let graphState
  function showGraph(a,depot){
    const panel=el('chart')
    const open=visible(a,depot)
    const source=depot||(open?cashSource(a||data):null)
    const type=chartType(a)
    if(graphState?.source===source&&graphState.account===a&&graphState.open===open&&
        graphState.type===type&&graphState.spacing===prefs.spacing)return
    const preferred=graphState&&graphState.account===a?graphState.currency:null
    graphState={source,account:a,open,type,spacing:prefs.spacing,currency:preferred}
    function draw(focus){
      dispose()
      dispose=()=>{}
      const bar=node('div','','graph-bar')
      const toggle=button('Diagramm',()=>{
        configure(a,'chart',!open)
        showGraph(a,depot)
        if(!a||a.account_key)save()
        panel.querySelector('button').focus({preventScroll:true})
      })
      toggle.title=!a?'Vorgabe für alle Konten ohne eigene Einstellung':
        a.account_key?'Diagramm für dieses Konto':'Nur für diese Ansicht bis zum Neuladen'
      toggle.setAttribute('aria-expanded',String(open))
      bar.append(toggle)
      panel.replaceChildren(bar)
      if(!open)return
      const series=depot?depotSeries(depot):cashSeries(source)
      if(!series.size){
        bar.append(node('span',depot?'Keine Depotwerte erfasst.':'Keine gebuchten Umsätze in dieser Auswahl.'))
        return
      }
      const primary=a?.balances?.[0]?.currency||'EUR'
      const currency=series.has(graphState.currency)?graphState.currency:
        series.has(primary)?primary:[...series.keys()].sort()[0]
      graphState.currency=currency
      const entry=series.get(currency)
      const flow=!depot&&(!a||!entry.hasBalances||type==='turnover')
      const caption=depot?'Depotwert':flow?'Tagesumsätze':'Kontostand'
      if(!depot&&a&&entry.hasBalances){
        bar.append(select('Kontoverlauf für dieses Konto',[['auto','Kontostand'],types[1]],type,value=>{
          configure(a,'type',value)
          showGraph(a,depot)
          if(a.account_key)save()
          barFocus(panel,'type')
        }))
        bar.lastChild.dataset.control='type'
      }else bar.append(node('strong',caption))
      if(series.size>1){
        const currencies=[...series.keys()].sort().map(c=>[c,c])
        const picker=select('Währung',currencies,currency,value=>{graphState.currency=value;draw('currency')})
        picker.dataset.control='currency'
        bar.append(picker)
      }else bar.append(node('span',currency))
      chart(depot?entry:dailyPoints(entry,flow),currency,caption,flow,bar)
      if(focus)barFocus(panel,focus)
    }
    function barFocus(root,key){root.querySelector('[data-control="'+key+'"]')?.focus({preventScroll:true})}
    draw()
  }

  // Evidence belongs to one observation. Never add it to the chart series.
  function historyRow(p){
    const when=node('span',stamp(p))
    const source=node('small',p.source?sourceLabel(p.source):'')
    const alternatives=[]
    if(Array.isArray(p.alternatives)&&p.alternatives.length){
      // Compare decimal strings before currency rounding (including sub-cents).
      const amount=v=>{
        const n=decimalSum([{amount:v}])
        return n.includes('.')?n.replace(/0+$/,'').replace(/\.$/,''):n
      }
      const primary=amount(p.value),seen=new Set()
      for(const item of p.alternatives){
        if(!item?.source||item.currency!==p.currency||!/^[-]?\d+(?:\.\d+)?$/.test(item.value))continue
        const value=amount(item.value)
        if(value===primary)continue
        const day=new Date(item.quote_date+'T00:00:00Z')
        const quoted=Number.isFinite(day.getTime())&&day.toISOString().slice(0,10)===item.quote_date&&item.quote_date<=p.date
        const quote=quoted?'Kurs vom '+date(item.quote_date+'T12:00:00'):''
        const key=JSON.stringify([item.source,value,quote])
        if(seen.has(key))continue
        seen.add(key)
        alternatives.push({source:item.source,value,quote})
      }
    }
    const line=node(alternatives.length?'summary':'div','','holding')
    const format=p.alternatives?.length?valuation:euros
    line.append(when,source,node('b',format(p.value,p.currency)))
    if(!alternatives.length)return line
    const details=node('details','','depot-evidence')
    when.append(node('small',alternatives.length===1?'Abweichender Wert':'Abweichende Werte'))
    details.append(line)
    for(const item of alternatives){
      const row=node('div','','holding')
      row.append(node('span',sourceLabel(item.source)),node('small',item.quote),node('b',format(item.value,p.currency)))
      details.append(row)
    }
    return details
  }

  function holdings(panel,depot){
    const history=depotHistory(depot)
    const query=el('search').value.toLowerCase().trim().split(/\s+/).filter(Boolean)
    const all=depot.positions||[]
    const positions=all.filter(r=>query.every(q=>[r.name,r.isin].join(' ').toLowerCase().includes(q)))
    announce(whole(positions.length)+' von '+counted(all.length,'Position','Positionen'))
    panel.append(node('h2',['Bestand',sourceLabel(depot.source),depot.as_of&&date(depot.as_of)].filter(Boolean).join(' · ')))
    if(!positions.length)panel.append(node('p',query.length?'Keine passenden Positionen.':'Keine Positionen übermittelt.'))
    for(const r of positions){
      const row=node('div','','holding')
      const name=node('strong',r.name||r.isin)
      name.append(node('small',[r.isin,!valid(r.quantity)?'Stückzahl unbekannt':String(r.quantity).replace('.',',')+' Stück'].filter(Boolean).join(' · ')))
      const price=node('span',valid(r.price)&&r.currency?'Kurs '+String(r.price).replace('.',',')+' '+r.currency:'Kurs unbekannt')
      if(r.quote_date)price.append(node('small',date(r.quote_date+'T12:00:00')))
      row.append(name,price,node('b',valid(r.value)&&r.value_currency?euros(r.value,r.value_currency):'–'))
      panel.append(row)
    }
    if(valid(depot.cash)&&!query.length){
      const row=node('div','','holding')
      row.append(node('strong','Guthaben im Depot'),node('span',''),node('b',euros(depot.cash,'EUR')))
      panel.append(row)
    }
    panel.append(node('h2','Depotverlauf · Erfasste Werte'))
    if(!history.length)panel.append(node('p','Keine Depotwerte übermittelt.'))
    const more=button('Ältere Werte anzeigen',appendHistory)
    let offset=0
    function appendHistory(){
      const fragment=document.createDocumentFragment()
      for(const p of history.slice(offset,offset+100))fragment.append(historyRow(p))
      offset+=100
      panel.append(fragment)
      if(offset<history.length)panel.append(more)
      else more.remove()
    }
    appendHistory()
  }

  // A row of the evaluation opens its bookings. All other filters stay, so the
  // list has the count and the sum of the row.
  function openGroup(category,currency,sign,label){
    drill={category,currency,sign,label,key:groupKey(category,currency,sign),
      top:el('portfolio').scrollTop,page:document.querySelector('main').scrollTop}
    mode='drill'
    render()
    list.focus({preventScroll:true})
  }
  function closeGroup(){
    const {key,top,page}=drill,tab=el('breakdown')
    mode='breakdown'
    render()
    el('portfolio').scrollTop=top
    document.querySelector('main').scrollTop=page
    if(document.activeElement===tab)return
    const row=[...el('portfolio').querySelectorAll('[data-group]')].find(b=>b.dataset.group===key)
    ;(row||tab).focus({preventScroll:true})
  }
  const groupKey=(category,currency,sign)=>JSON.stringify([currency,sign,category])

  // Keep the last rendered breakdown across mode changes. Reattaching it also
  // reuses exact totals and formatting.
  let breakdownRows,breakdownView
  function analysis(panel,rows){
    announce('Nur gebuchte Umsätze · ohne Umbuchungen und Summen aus Kartenabrechnungen')
    if(rows===breakdownRows){
      if(panel.firstChild!==breakdownView)panel.replaceChildren(breakdownView)
      return
    }
    const view=node('div','','breakdown')
    // Walk the actual path components instead of serializing each booking.
    // The branch itself may also have bookings, including the empty path.
    const groups=new Map(),items=[]
    for(const r of rows){
      if(!booked(r)||isTransfer(r))continue
      const amount=Number(r.amount)
      if(amount===0)continue
      const key=r.currency+(amount<0?'-':'+')
      let branch=groups.get(key)
      if(!branch)groups.set(key,branch={})
      for(const name of r.category){
        const children=branch.children??=new Map()
        branch=children.get(name)
        if(!branch)children.set(name,branch={})
      }
      if(!branch.group){
        branch.group={category:r.category,currency:r.currency,rows:[]}
        items.push(branch.group)
      }
      branch.group.rows.push(r)
    }
    for(const g of items)g.amount=decimalSum(g.rows)
    // Euro first, like the chart. An empty name sorts before all others.
    const rank=g=>g.currency==='EUR'?'':g.currency
    items.sort((a,b)=>rank(a).localeCompare(rank(b))||Math.abs(b.amount)-Math.abs(a.amount))
    const several=items.some(g=>g.currency!==items[0].currency)
    for(const sign of [-1,1]){
      const title=sign<0?'Ausgaben':'Einnahmen'
      const group=items.filter(g=>sign*Number(g.amount)>0)
      if(!group.length)view.append(node('h2',title+' –'))
      let currency
      for(const g of group){
        if(currency!==g.currency){
          currency=g.currency
          const heading=node('h2',title+(several?' in '+currency:'')+' ')
          heading.append(...totals(group.filter(x=>x.currency===currency)))
          view.append(heading)
        }
        const name=path(g.category)||'Ohne Kategorie'
        const row=button('',()=>openGroup(g.category,g.currency,sign,title+' · '+name))
        row.className='holding'
        row.dataset.group=groupKey(g.category,g.currency,sign)
        row.title='Buchungen anzeigen'
        row.append(node('span',name),node('small',counted(g.rows.length,'Buchung','Buchungen')),node('b',euros(g.amount,g.currency)))
        view.append(row)
      }
    }
    breakdownRows=rows
    breakdownView=view
    panel.replaceChildren(view)
  }

  // A snapshot index is only valid for the current response. Keep source
  // metadata in memory, never stale positions or account names in storage.
  const depotChoices=new Map()
  function overview(){
    const a=data.accounts.find(isCurrentAccount)
    const panel=el('portfolio'),graph=el('chart')
    const requested=data.holdings?.[panel.dataset.depotIndex]
    delete panel.dataset.depotIndex
    const key=unboundDepot?'unbound:'+account:accountKey||'name:'+account
    const choice=depotChoices.get(key)||{account_key:unboundDepot?'':accountKey}
    const depots=mode==='trend'?(data.holdings||[]).filter(d=>matchesDepot(d)):[]
    const matches=depotChoices.has(key)?depots.filter(d=>d.source===choice.source):[]
    const depot=depots.includes(requested)?requested:
      matches.find(d=>d.as_of===choice.as_of)||matches[0]||depots[0]
    if(depot){
      choice.source=depot.source
      choice.as_of=depot.as_of
    }
    const breakdown=mode==='breakdown'
    for(const id of ['transactions','trend','breakdown']){
      const active=mode===id||!!drill&&id==='breakdown'
      el(id).classList.toggle('active',active)
      el(id).setAttribute('aria-pressed',String(active))
    }
    const bar=el('drill')
    bar.hidden=!drill
    el('list').setAttribute('aria-label',['Umsatzliste',drill?.label].filter(Boolean).join(' · '))
    if(drill){
      bar.children[0].onclick=closeGroup
      bar.children[1].textContent=drill.label
      bar.children[2].textContent=euros(decimalSum(shown),drill.currency)
    }
    panel.hidden=!depot&&!breakdown
    el('list').hidden=!panel.hidden
    document.querySelector('.toolbar').hidden=!!depot
    el('summary').classList.toggle('expanded',!!depot)
    const standalone=!a&&!!(account||accountKey)
    if(depot||standalone)depotChoices.set(key,choice)
    if(standalone){
      el('title').textContent=account||depot?.account||'Depot'
      el('available').textContent=''
      el('balance').textContent=''
      el('caption').textContent=unboundDepot?'Separater Import':'Depot ohne eindeutige Kontozuordnung'
    }else{
      el('balance').replaceChildren(...totals(a?a.balances||[]:profileAccounts().flatMap(a=>a.balances||[])))
      el('caption').textContent=a?.updated?'Kontostand vom '+date(a.updated):a?'Kontostand':
        counted(profileAccounts().length,'Konto','Konten')+' · Aktuelle Kontostände'
    }
    el('search').placeholder=depot?'Name oder ISIN':'Suchen'
    el('search').setAttribute('aria-label',depot?'Depotbestand durchsuchen':'Umsätze durchsuchen')
    graph.hidden=breakdown
    const owner=standalone?choice:a
    if(breakdown)return analysis(panel,cashSource(owner||data))
    showGraph(owner,depot)
    if(panel.firstChild)panel.replaceChildren()
    if(depots.length>1){
      const choices=depots.map((d,i)=>[String(i),[sourceLabel(d.source),d.as_of&&date(d.as_of)].filter(Boolean).join(' · ')])
      const picker=select('Quelle des Depotbestands',choices,String(depots.indexOf(depot)),value=>{
        panel.dataset.depotIndex=String(data.holdings.indexOf(depots[Number(value)]))
        overview()
        panel.querySelector('select').focus({preventScroll:true})
      })
      setting(panel,'Quelle des Depotbestands',picker)
    }
    if(depot)holdings(panel,depot)
  }

  function section(panel,title){
    const group=node('div','','view-group')
    group.append(node('h3',title))
    panel.append(group)
    return group
  }
  function setting(group,label,control){
    const row=node('label','','view-setting')
    row.append(node('span',label),control)
    group.append(row)
  }
  function settings(){
    const panel=popup('Einstellungen')
    el('popup').scrollTop=0
    const display=section(panel,'Darstellung')
    setting(display,'Erscheinungsbild',el('theme'))
    setting(display,'Zeilenabstand',select('Zeilenabstand',[['compact','Kompakt'],['regular','Großzügig']],prefs.density,value=>{
      document.documentElement.dataset.density=prefs.density=value
      save()
      if(data)render(false)
    }))
    function check(group,label,key,apply,on=prefs[key]!==false){
      const field=node('input')
      field.type='checkbox'
      field.checked=on
      field.onchange=()=>{
        prefs[key]=field.checked
        save()
        if(data)apply()
      }
      setting(group,label,field)
    }
    setting(display,'Zeilen kopieren',select('Kopierformat',[
      ['money','MoneyMoney · Tabulatoren'],['columns','Sichtbare Spalten · Tabulatoren'],
      ['csv','CSV · Semikolon und Dezimalkomma'],['purpose','Nur Verwendungszweck'],
      ['amount','Nur Betrag']],prefs.copy||'money',v=>{prefs.copy=v;save()}))
    if(data?.profiles?.length){
      const group=section(panel,'Profile · Ungelesene Buchungen anzeigen')
      for(const p of data.profiles){
        const field=node('input')
        field.type='checkbox'
        field.checked=prefs.badges?.[p.name]??p.badge
        field.onchange=()=>{
          prefs.badges={...prefs.badges,[p.name]:field.checked}
          save()
          profileBar()
        }
        setting(group,p.name,field)
      }
    }
    check(display,'Tagesüberschriften bei Sortierung nach Datum','days',()=>render(false))
    if(data)display.append(button('Spalten auswählen und anordnen',()=>el('columns').click()))
    const graphs=section(panel,'Diagramme')
    check(graphs,'Diagramme standardmäßig anzeigen','chart',overview,visible())
    function change(a,key,value){
      configure(a,key,value)
      save()
      if(data)overview()
    }
    setting(graphs,'Kontoverlauf',select('Kontoverlauf',types,chartType(),value=>change(null,'type',value)))
    setting(graphs,'Abstand im Diagramm',select('Abstand im Diagramm',spacings,prefs.spacing||'16',value=>change(null,'spacing',value)))
    graphs.append(node('small','„Automatisch“ zeigt nach Möglichkeit den Kontostand je Tag, sonst die Tagesumsätze. Bei Depots siehst du den Depotwert.'))
    if(data?.accounts?.length){
      const accounts=section(panel,'Einstellungen je Konto')
      const options=node('div')
      function edit(a){
        const values=override(a)
        options.replaceChildren()
        const standard=['','Wie voreingestellt']
        setting(options,'Diagramm',select('Diagramm für dieses Konto',[standard,['on','Einblenden'],['off','Ausblenden']],
          values.chart==null?'':values.chart?'on':'off',v=>change(a,'chart',v===''?'':v==='on')))
        if(data.rows.some(r=>r.account_key===a.account_key&&booked(r)&&valid(r.day_balance)))
          setting(options,'Kontoverlauf',select('Kontoverlauf für dieses Konto',[standard,...types],values.type||'',v=>change(a,'type',v)))
      }
      const list=profileAccounts().filter(a=>a.account_key)
      if(list.length){
        const current=list.find(isCurrentAccount)||list[0]
        setting(accounts,'Konto',select('Konto',list.map(a=>[a.account_key,accountLabel(a)]),current.account_key,
          key=>edit(list.find(a=>a.account_key===key))))
        accounts.append(options)
        edit(current)
      }else accounts.remove()
    }
    if(data&&categoriesEnabled()){
      const categories=section(panel,'Kategorien und Regeln')
      bankCategories.settings(categories)
      categories.append(button('Kategorie anlegen',()=>createCategory()))
    }
    if(data){
      const local=section(panel,'Daten und Speicher')
      if(typeof sources==='function')sources(local)
      if(data.private_diagnostics===true)local.append(button('Diagnose',reports))
      if(bankCache.supported(authVersion)){
        const status=node('small','Der verschlüsselte Zwischenspeicher beschleunigt das Öffnen in diesem Browser. Deine Einstellungen bleiben beim Leeren erhalten.')
        status.setAttribute('role','status')
        const clear=button('Zwischenspeicher leeren',async()=>{
          clear.disabled=true
          try{
            await clearBankCache()
            status.textContent='Zwischenspeicher geleert. Beim nächsten Laden wird er neu angelegt.'
          }catch{
            status.textContent='Der Zwischenspeicher konnte nicht geleert werden.'
          }finally{clear.disabled=false}
        })
        local.append(clear,status)
      }else local.append(node('small',window.isSecureContext?'Der verschlüsselte Zwischenspeicher ist in diesem Browser nicht verfügbar.':'Für den verschlüsselten Zwischenspeicher ist eine sichere Verbindung nötig (HTTPS oder lokal).'))
    }
    panel.append(button('Hilfe und Tastatur',help))
  }

  function help(){
    const panel=popup('Hilfe und Tastatur')
    el('popup').scrollTop=0
    const basics=section(panel,'Grundlagen')
    basics.append(node('p','Vorgemerkte Umsätze sind noch nicht gebucht. Umbuchungen verschieben Geld zwischen eigenen Konten. Du kannst sie in den Buchungsdetails markieren oder aufheben, auch ohne Kategorien.'),
      node('p','Bei Kartenabrechnungen zählt die Auswertung die einzelnen Zahlungen, nicht zusätzlich die Abrechnungssumme.'),
      node('p','Manuell gewählte Kategorien haben Vorrang. Bei Buchungen ohne Kategorie prüft Bank Sinatra zuerst Händlerregeln, dann Kontoregeln und zuletzt Bedingungsregeln.'))
    basics.append(node('p','Ausgewählte und vorbeigescrollte Buchungen gelten als gelesen. Beim Verlassen eines Einzelkontos gilt das für das ganze Konto über alle Jahre.'),
      node('p','Der Tagessaldo berücksichtigt alle gebuchten Umsätze, auch ausgeblendete. Fehlt ein verlässlicher Kontostand, bleibt der Saldo leer.'))
    basics.append(node('p','Ein Klick auf einen Schnellfilter zeigt die Treffer. Ein zweiter blendet sie aus (−), ein dritter zeigt wieder alle Einträge. In der kompakten Liste wähle dafür „Ausblenden“.'))
    const keyboard=section(panel,'Tastatur in der Umsatzliste')
    for(const [keys,action] of [
      ['Strg/⌘ + F oder /','Suchen'],['↑ / ↓','Buchung auswählen'],['Umschalt + ↑ / ↓','Auswahl erweitern'],
      ['Strg/⌘ + C','Auswahl kopieren · Format in den Einstellungen'],
      ['Strg/⌘ + A','Alle Treffer in der Liste auswählen'],['Eingabe','Kategorie wählen'],
      ['M','Auswahl als gelesen oder ungelesen markieren'],['Esc','Auswahl aufheben, Dialog schließen oder zurück zur Auswertung']
    ]){
      const row=node('div','','view-setting')
      row.append(node('kbd',keys),node('span',action))
      keyboard.append(row)
    }
    const graph=section(panel,'Diagramm')
    graph.append(node('p','Das Diagramm zeigt nur Tage mit Daten, jeweils im gleichen Abstand. Punkte zeigen den Kontostand oder Depotwert. Balken zeigen Einnahmen abzüglich Ausgaben je Tag. Eine Pfeilspitze heißt: Der Betrag ist größer, als das Diagramm zeigt. Den genauen Wert siehst du, wenn du den Tag auswählst.'),
      node('p','Filter bestimmen die angezeigten Tage. Der Kontostand gilt für das ganze Konto.'),
      node('p','Zum Blättern ziehst du das Diagramm mit der Maus oder wischst seitwärts. Du kannst auch Mausrad, Trackpad oder die Pfeile im Diagramm nutzen. Bewege den Mauszeiger über einen Wert oder tippe ihn an, um Details zu sehen.'),
      node('p','Mit Tab gelangst du ins Diagramm. ← und ↑ wechseln zum vorigen Tag, → und ↓ zum nächsten. Bild ↑ blättert zurück, Bild ↓ vor. Pos1 und Ende springen zum ersten und letzten Wert.'),
      node('p','Mit „Diagramm“ blendest du es für das gewählte Konto ein oder aus. Unter „Alle Konten“ änderst du die Vorgabe für alle Konten ohne eigene Einstellung. Auf dem Smartphone ist das Diagramm über der Liste anfangs zugeklappt.'))
    const depots=section(panel,'Depots')
    depots.append(node('p','Bei Depots gibt es zusätzlich die Ansicht „Verlauf“ mit Bestand und erfassten Werten. Die Suche filtert dort nur den Bestand. Ein- und Auszahlungen verändern den Depotwert.'),
      node('p','Bei abweichenden Depotwerten kannst du den Tag aufklappen und die Belege vergleichen. Das Diagramm zeigt nur den Wert in der Zeile mit dem Datum.'))
    const filters=section(panel,'Auswertung')
    filters.append(node('p','Suche und Filter grenzen die Auswertung ein. Vorgemerkte Umsätze, Umbuchungen und Abrechnungssummen bleiben außen vor. Beträge werden je Währung getrennt addiert.'),
      node('p','Wähle eine Zeile aus, um ihre Buchungen zu sehen. Mit „← Auswertung“ kommst du zurück.'),
      node('p','Zahlungen im PayPal-Konto sind nur Nachweise. In Diagramm, Summen und Auswertung zählt die Abbuchung auf dem Bankkonto oder der Karte.'))
    panel.append(button('Einstellungen',settings))
  }
  // Release ledger references when the viewer locks.
  function release(){
    dispose()
    dispose=()=>{}
    graphState=breakdownRows=breakdownView=null
    depotChoices.clear()
  }
  return {overview,closeGroup,save,settings,help,dispose:release}
})()
