// MoneyMoney expressions are reference text. Only category paths participate in matching.
window.openRuleImport = function(){
  const panel=node('div','','catView')
  popup('Regelvorschläge prüfen').append(panel)
  const dialog=panel.closest('dialog')
  // Use the canonical snapshot even if a caller passed a filtered subset.
  const snapshot=data
  if(snapshot.loaded_years.join()!==snapshot.years.join()){
    panel.append(node('p','Es fehlen Buchungsjahre. Bitte lade die Seite neu, bevor du Vorschläge prüfst.'))
    return
  }
  const targets=new Map()
  for(const {category} of data.importedRules||[]){
    const id=JSON.stringify(category)
    if(!targets.has(id))targets.set(id,{category,items:[]})
  }
  if(!targets.size){
    panel.append(node('p','Keine importierten Regelvorlagen vorhanden.'))
    return
  }

  const catalog=new Set(data.categories.map(c=>JSON.stringify(c)))
  const groups=new Map(), keys=new Map(), selected=new Set()
  const sourceConflicts=new Set()
  let conflictRows=0, ambiguousRows=0
  const scope='Alle Jahre'
  const conditions='Händlerregeln gelten für jeden Betrag und jeden Verwendungszweck. Für genauere Vorgaben kannst du stattdessen eine Bedingungsregel anlegen.'
  const limits='Regeln gelten rückwirkend und für künftige Buchungen in allen Jahren. Sie haben Vorrang vor Konto- und Bedingungsregeln. Manuelle Zuordnungen und importierte Kategorien bleiben erhalten.'
  const numberOfRules=n=>counted(n,'Regel','Regeln')

  // Match Decimal(amount) < 0, including signed zero and decimal exponents.
  function debit(amount){
    const mantissa=String(amount).split(/[eE]/)[0]
    return mantissa.startsWith('-')&&/[1-9]/.test(mantissa)
  }

  function context(r){
    const direction=debit(r.amount)?'Ausgaben':'Einnahmen (inkl. 0)'
    return [accountLabel(r),direction,r.currency].join(' · ')
  }

  function collect(){
    const accounts=new Map()
    for(const a of snapshot.accounts){
      if(a.account_key)accounts.set(a.account_key,accounts.has(a.account_key)?null:a.name)
    }
    for(const r of snapshot.rows){
      if(r.categorization===false)continue
      if(informational(r))continue
      if(!r.can_rule||!r.name||!r.currency||!r.account)continue
      if(!r.rule_id||!r.account_key||accounts.get(r.account_key)!==r.account){
        ambiguousRows++
        continue
      }
      const id=r.rule_id
      // A native rule may reach these rows even though they cannot be evidence.
      if(r.source_conflict){
        conflictRows++
        sourceConflicts.add(id)
        continue
      }
      if(!groups.has(id))groups.set(id,{anchor:r,rows:[],categories:new Map(),open:0,issues:new Set()})
      const g=groups.get(id)
      // The key of a pending row can change when it is booked.
      if(!g.anchor.booked&&r.booked)g.anchor=r
      if(g.anchor.account!==r.account)g.issues.add('Kontobezeichnung hat sich geändert')
      if(!r.key||keys.has(r.key)){
        keys.get(r.key)?.issues.add('Buchung lässt sich nicht eindeutig erkennen')
        g.issues.add('Buchung lässt sich nicht eindeutig erkennen')
        continue
      }
      keys.set(r.key,g)
      if(r.pair||r.pair_key||r.suggestion?.[0]==='Umbuchungen'||isTransfer(r))
        g.issues.add('Mögliche Umbuchung')
      if(r.filter_protected&&!r.category.length)g.issues.add('Geschützte Buchung ohne Kategorie, z. B. mögliche Umbuchung')
      if(r.rule)g.issues.add('Regel vorhanden für „'+path(r.rule)+'“')
      // A merchant rule also outranks an account rule unless a source category exists.
      if(r.automatic||r.filter_id||r.owner_rule&&!r.original_category?.length)g.issues.add('Bereits automatisch zugeordnet')
      if(r.filter_conflict)g.issues.add('Widersprüchliche Bedingungsregeln')
      if(r.original_category?.length&&JSON.stringify(r.original_category)!==JSON.stringify(r.category))
        g.issues.add('Abweichung von der importierten Kategorie „'+path(r.original_category)+'“')
      if(r.category.length&&!r.owner_rule&&!r.automatic&&!r.filter_id){
        // Pending rows receive the rule's category but are no evidence for it.
        if(r.booked){
          const key=JSON.stringify(r.category)
          if(!g.categories.has(key))g.categories.set(key,{category:r.category,n:0})
          g.categories.get(key).n++
        }
      }else if(!r.category.length&&!r.manual&&!r.automatic&&!r.filter_protected)g.open++
      g.rows.push(r)
    }
  }

  function proposals(){
    for(const target of targets.values())target.items=[]
    for(const [groupId,g] of groups){
      if(sourceConflicts.has(groupId))g.issues.add('Widersprüchliche Buchungsdaten')
      for(const [id,{category,n}] of g.categories){
        const target=targets.get(id)
        if(!target)continue
        const reasons=[...g.issues]
        if(!catalog.has(id)||!bankCategories.eligible(category))
          reasons.push('Diese Kategorie ist für Regeln nicht zulässig (z. B. Umbuchungen)')
        if(g.categories.size>1){
          const conflicts=[...g.categories.values()].filter(c=>c.category!==category)
          reasons.push('Auch zugeordnet zu '+conflicts.map(c=>path(c.category)+' ('+c.n+')').join(', '))
        }
        if(n<3)reasons.push('Weniger als drei gebuchte Umsätze')
        target.items.push({g,category,n,reasons})
      }
    }
    for(const t of targets.values()){
      t.items.sort((a,b)=>Number(!!a.reasons.length)-Number(!!b.reasons.length)||b.g.open-a.g.open||b.n-a.n)
    }
  }

  function disclosure(title,fill){
    const d=node('details')
    d.append(node('summary',title))
    d.ontoggle=()=>{
      if(d.open&&d.childElementCount===1)fill(d)
    }
    return d
  }

  function entry(item,review){
    const {g,category,n,reasons}=item
    const r=g.anchor
    const block=node('div','','catBooking'), label=node('label')
    const title=r.name+' → '+path(category)
    if(!review&&!reasons.length){
      const check=node('input')
      check.type='checkbox'
      check.checked=selected.has(item)
      check.onchange=()=>{
        if(check.checked)selected.add(item)
        else selected.delete(item)
        updateSelection()
      }
      label.append(check)
    }
    label.append(node('strong',title))
    label.append(node('small',context(r)+' · '+counted(n,'Buchung','Buchungen')))
    block.append(label,node('p',reasons.length?'Nicht auswählbar · '+reasons.join(' · '):
      g.open?counted(g.open,'Buchung erhält','Buchungen erhalten')+' die Kategorie.':'Alle bisherigen Buchungen haben eine Kategorie. Die Regel gilt für künftige Buchungen.'))
    block.append(disclosure('Buchungen prüfen ('+whole(g.rows.length)+')',d=>{
      for(const row of g.rows){
        const status=row.filter_id?'Bedingungsregel':row.owner_rule?'Kontoregel':row.automatic?'Händlerregel':row.manual?'Manuell':''
        const text=[date(row.booking_date+'T12:00:00'),row.name,euros(row.amount,r.currency),
          path(row.category)||(reasons.length?'Ohne Kategorie':'Neu → '+path(category)),status].filter(Boolean)
        const line=node('p',text.join(' · '))
        if(row.purpose)line.append(node('small',value(row,'purpose')))
        d.append(line)
      }
    }))
    return block
  }

  const search=node('input'), list=node('div')
  search.type='search'
  search.placeholder='Kategorie, Name oder Konto suchen'
  search.setAttribute('aria-label',search.placeholder)
  let frame
  search.oninput=()=>{
    cancelAnimationFrame(frame)
    frame=requestAnimationFrame(draw)
  }
  function draw(){
    const q=search.value.trim().toLowerCase()
    list.replaceChildren()
    for(const t of targets.values()){
      const title=path(t.category)
      const matches=title.toLowerCase().includes(q)
      const items=matches?t.items:t.items.filter(({g})=>
        [g.anchor.name,accountLabel(g.anchor)].some(s=>s.toLowerCase().includes(q)))
      if(!items.length&&!matches)continue
      const available=items.filter(i=>!i.reasons.length).length
      const d=disclosure(title,section=>{
        if(!items.length)section.append(node('p','Keine geeigneten Buchungen mit dieser Kategorie gefunden.'))
        for(const item of items)section.append(entry(item,false))
      })
      const blocked=items.length-available
      d.firstChild.append(node('small',[available&&whole(available)+' auswählbar',blocked&&whole(blocked)+' nicht auswählbar']
        .filter(Boolean).join(' · ')||'Keine Vorschläge'))
      list.append(d)
    }
    if(!list.childElementCount)list.append(node('p','Keine Treffer.'))
  }

  const previews=[button('',preview,true),button('',preview,true)]
  function updateSelection(){
    for(const b of previews){
      b.textContent=selected.size>5000?'Höchstens 5.000 Regeln auswählen':'Vorschau · '+selected.size+' ausgewählt'
      b.disabled=!selected.size||selected.size>5000
    }
    clear.hidden=!selected.size
  }

  const clear=button('Auswahl leeren',()=>{
    selected.clear()
    search.focus()
    updateSelection()
    draw()
  })

  function summary(){
    const box=node('div')
    let available=0,blocked=0
    for(const t of targets.values()){
      const n=t.items.filter(i=>!i.reasons.length).length
      available+=n
      blocked+=t.items.length-n
    }
    box.append(node('p','Vorschläge für Empfänger und Auftraggeber, die in deinen Buchungen immer wieder vorkommen.'),
      node('p',counted(available,'auswählbare Händlerregel','auswählbare Händlerregeln')+
        (blocked?' · '+counted(blocked,'Vorschlag nicht auswählbar','Vorschläge nicht auswählbar'):'')))
    const notes=['Vorgeschlagen werden Kategorien aus importierten Regelvorlagen. Dafür braucht es mindestens drei gebuchte Umsätze mit derselben Kategorie, demselben Namen, demselben Konto, derselben Umsatzart und Währung. Die Regel gilt danach auch für vorgemerkte Umsätze.',
      limits,conditions]
    if(conflictRows)notes.push(counted(conflictRows,'Buchung','Buchungen')+
      ' mit widersprüchlichen Angaben ausgeschlossen. Betroffene Vorschläge sind nicht auswählbar.')
    if(ambiguousRows)notes.push(counted(ambiguousRows,'Buchung','Buchungen')+' ohne eindeutiges Konto ausgeschlossen.')
    box.append(explain(...notes))
    return box
  }

  function show(){
    const actions=node('div','','catBar')
    actions.append(previews[0],clear)
    panel.replaceChildren(summary())
    panel.append(search,actions,list,previews[1])
    updateSelection()
    draw()
    dialog.scrollTop=0
    search.focus({preventScroll:true})
  }

  function preview(){
    const items=[...selected]
    if(!items.length||items.length>5000)return
    const changes=items.map(({g:{anchor:r},category})=>({
      year:Number(r.booking_date.slice(0,4)),key:r.key,previous:r.category,category,
      rule:true,previousRule:r.rule??null,expected_rule_id:r.rule_id??null
    }))
    const affected=items.reduce((sum,i)=>sum+i.g.open,0)
    const back=button('Auswahl ändern',show)
    panel.replaceChildren(node('h2','Vorschau · '+numberOfRules(items.length)),
      node('p','Geprüft · '+scope+' · '+counted(affected,'neue Zuordnung','neue Zuordnungen')),
      node('p',limits),
      node('small',conditions),back)
    for(const item of items)panel.append(entry(item,true))
    const body={year,changes}
    dialog.scrollTop=0
    back.focus({preventScroll:true})
    try{encodeBody({...body,delta:true})}catch{
      back.after(node('p','Die Auswahl ist zu groß. Bitte wähle weniger Regeln aus.'))
      return
    }
    const save=button(numberOfRules(items.length)+' speichern',()=>{
      save.disabled=true
      if(!bankCategories.merchantReviewCurrent(snapshot,body)){
        const error=node('p','Die Buchungen haben sich geändert. Bitte öffne die Vorschläge erneut.')
        error.setAttribute('role','alert')
        save.replaceWith(error)
        error.scrollIntoView({block:'nearest'})
        return
      }
      dialog.close()
      refresh({endpoint:'category',body})
    },true)
    panel.append(save)
  }

  collect()
  proposals()
  show()
}
