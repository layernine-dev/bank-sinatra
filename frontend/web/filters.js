// Relative months and quarters use the selected year. Explicit ranges and
// rolling presets can request several booking years from the client.
window.createBankFilters = function(root, onChange){
  const key='bank-sinatra.filters.v1'
  let year, active={period:'all'}, predicate=()=>true
  let saved=new Map(),appliedBounds=['',''],damaged=false,appliedName=''
  const conflicts=new Set()
  function stored(){
    const raw=localStorage.getItem(key)
    let entries
    try{entries=JSON.parse(raw??'[]')}catch{}
    damaged=!Array.isArray(entries)
    const result=new Map()
    if(!damaged)for(const item of entries){
      if(Array.isArray(item)&&item.length===2&&typeof item[0]==='string'&&validPreset(item[1]))
        result.set(item[0],item[1])
      else damaged=true
    }
    return result
  }
  const validAmount=v=>/^\d+(?:[.,]\d{1,2})?$/.test(v)&&Number.isFinite(Number(v.replace(',','.')))
  function validDay(value){
    if(!/^\d{4}-\d{2}-\d{2}$/.test(value)||value.startsWith('0000'))return false
    const date=new Date(value+'T00:00:00Z')
    return Number.isFinite(date.getTime())&&date.toISOString().slice(0,10)===value
  }
  function validPreset(c){
    if(!c||typeof c!=='object'||Array.isArray(c)||!Object.values(c).every(v=>typeof v==='string'))return false
    for(const [name,allowed] of fixedOptions)if(c[name]&&!allowed.has(c[name]))return false
    if(c.from&&!validDay(c.from)||c.until&&!validDay(c.until))return false
    if(c.min&&!validAmount(c.min)||c.max&&!validAmount(c.max))return false
    if(!c.category)return true
    try{
      const path=JSON.parse(c.category)
      return Array.isArray(path)&&path.every(v=>typeof v==='string')
    }catch{return false}
  }
  root.classList.add('bf-bar')
  root.innerHTML=`
    <select aria-label="Zeitraum" title="Zeitraum"></select>
    <select aria-label="Umsatzart" title="Umsatzart"></select>
    <button type="button" aria-haspopup="dialog">Weitere Filter …</button>
    <select aria-label="Gespeicherte Filter" title="Gespeicherte Filter"></select>
    <button type="button" hidden aria-label="Erweiterte Filter zurücksetzen" title="Erweiterte Filter zurücksetzen">×</button>
    <dialog aria-label="Umsätze filtern" class="bf-dialog">
      <form>
        <div class="bf-head"><h2>Umsätze filtern</h2><button type="button" name="cancel">Abbrechen</button></div>
        <div class="bf-options">
          <label>Zeitraum<select name="period"></select></label>
          <label>Datum<select name="date"><option value="">Buchungsdatum</option><option value="value_date">Wertstellung</option></select></label>
          <label>Von<input type="date" name="from" max="9999-12-31"></label>
          <label>Bis<input type="date" name="until" max="9999-12-31"></label>
          <label>Umsatzart<select name="flow"></select></label>
          <label>Status<select name="status"><option value="">Alle Buchungen</option><option value="booked">Gebucht</option><option value="pending">Vorgemerkt</option></select></label>
          <label>Betrag ab<input inputmode="decimal" placeholder="0,00" name="min"></label>
          <label>Betrag bis<input inputmode="decimal" placeholder="Unbegrenzt" name="max"></label>
          <label>Währung<select name="currency"></select></label>
          <label>Umbuchungen<select name="transfer"><option value="">Einschließen</option><option value="only">Nur Umbuchungen</option><option value="exclude">Ausschließen</option></select></label>
          <label>Kategorie inkl. Unterkategorien<select name="category"></select></label>
          <label>Zuordnung<select name="assignment"><option value="">Alle</option><option value="none">Ohne Kategorie</option><option value="assigned">Mit Kategorie</option><option value="manual">Manuell</option><option value="rule">Per Regel</option><option value="proposal">Mit Vorschlag</option></select></label>
          <label>Empfänger / Auftraggeber<input name="party" placeholder="Enthält …"></label>
          <label>Verwendungszweck<input name="purpose" placeholder="Enthält …"></label>
          <label>Gegenkonto<input name="iban" placeholder="IBAN oder Teil"></label>
          <label>Quelle<select name="source"></select></label>
        </div>
        <small>Gib Beträge ohne Vorzeichen ein. Unter „Umsatzart“ wählst du Einnahmen oder Ausgaben. Freie Zeiträume können mehrere Jahre umfassen. Lass „Von“ oder „Bis“ für einen offenen Zeitraum leer. Die letzten 12 Monate enden heute.</small>
        <div class="bf-presets">
          <select aria-label="Gespeicherten Filter bearbeiten"></select>
          <button type="button" name="remove">Löschen</button>
          <input name="title" maxlength="64" placeholder="Filtername" aria-label="Filtername">
          <button type="button" name="store">Im Browser speichern</button>
        </div>
        <small>„Anwenden“ gilt nur in diesem Tab. „Im Browser speichern“ legt Suchbegriffe, Namen und Gegenkonten unverschlüsselt im Browser ab. Filter und Einstellungen werden für HTTP und HTTPS getrennt gespeichert.</small>
        <div class="bf-actions">
          <button type="button" name="clear">Zurücksetzen</button>
          <button type="submit" class="active">Anwenden</button>
        </div>
      </form>
    </dialog>`
  const [period,flow,edit,preset,reset,dialog]=root.children
  const form=dialog.querySelector('form'), fields=form.elements
  const selectPreset=dialog.querySelector('.bf-presets select')
  const criteria=[...form.querySelectorAll('.bf-options [name]')]
  const months=Array.from({length:12},(_,i)=>new Date(2020,i,1).toLocaleString('de-DE',{month:'long'}))
  function options(select, choices){
    const current=dialog.open&&select.closest('.bf-options')&&select.selectedOptions[0]
    select.replaceChildren(...choices.map(([value,label])=>new Option(label,value)))
    if(current){
      if(!choices.some(([value])=>value===current.value))select.add(current)
      select.value=current.value
    }
  }
  for(const field of [period, fields.period]){
    options(field,[['','Ganzes Jahr'],['rolling12','Letzte 12 Monate'],['all','Alle Jahre'],['custom','Zeitraum …'],
      ...months.map((label,i)=>['m'+(i+1),label]),
      ...[1,2,3,4].map(q=>['q'+q,q+'. Quartal'])])
  }
  for(const field of [flow, fields.flow])
    options(field,[['','Alle Umsätze'],['in','Einnahmen'],['out','Ausgaben']])
  const fixedOptions=['period','flow','date','status','transfer','assignment'].map(name=>
    [name,new Set(Array.from(fields[name].options,option=>option.value))])
  try{saved=stored()}catch{}

  const acrossYears=p=>['all','custom','rolling12'].includes(p)
  function range(p,anchor=year){
    if(p==='custom'||p==='all')return ['','']
    if(!p)return [anchor+'-01-01',anchor+'-12-31']
    if(p==='rolling12'){
      const now=new Date(),y=now.getFullYear(),m=now.getMonth(),d=now.getDate()
      // Include today and exclude the anniversary. Clamp leap day to February.
      const previous=Math.min(d,new Date(Date.UTC(y-1,m+1,0)).getUTCDate())
      return [Date.UTC(y-1,m,previous+1),Date.UTC(y,m,d)].map(t=>new Date(t).toISOString().slice(0,10))
    }
    const length=p.startsWith('q')?3:1
    const month=(Number(p.slice(1))-1)*length
    return [new Date(Date.UTC(anchor,month,1)),new Date(Date.UTC(anchor,month+length,0))]
      .map(d=>d.toISOString().slice(0,10))
  }
  function bounds(c,anchor=year){
    return c.period==='custom'?[c.from||'',c.until||'']:range(c.period,anchor)
  }
  function compile(c,[start,end]){
    if(c.period==='all'&&Object.keys(c).length===1)return ()=>true
    const category=c.category?JSON.parse(c.category):[]
    const low=c.min?Number(c.min.replace(',','.')):0
    const high=c.max?Number(c.max.replace(',','.')):Infinity
    const party=(c.party||'').trim().toLowerCase(), purpose=(c.purpose||'').trim().toLowerCase()
    const iban=(c.iban||'').replace(/\s/g,'').toUpperCase()
    return row=>{
      const date=row[c.date||'booking_date']
      if((start||end)&&(!date||start&&date<start||end&&date>end))return false
      const amount=Number(row.amount)
      if(Math.abs(amount)<low||Math.abs(amount)>high||
        c.flow&&(!row.planned&&informational(row)||(c.flow==='in'?amount<=0:amount>=0)))return false
      if(row.planned&&c.status)return false
      if(row.observation_only&&(c.status||c.assignment||c.transfer==='only'))return false
      if(c.status&&row.booked!==(c.status==='booked'))return false
      if(c.currency&&row.currency!==c.currency||c.source&&row.source!==c.source)return false
      const transfer=isTransfer(row)
      if(c.transfer&&transfer!==(c.transfer==='only'))return false
      if(!category.every((name,i)=>row.category[i]===name))return false
      switch(c.assignment){
        case 'none':if(!lacksCategory(row))return false;break
        case 'assigned':if(!row.category.length)return false;break
        case 'manual':if(!row.manual)return false;break
        case 'rule':if(!row.automatic&&!row.filter_id&&!row.owner_rule)return false;break
        case 'proposal':if(!row.suggestion)return false;break
      }
      return (!party||(row.name||'').toLowerCase().includes(party))&&
        (!purpose||(row.purpose||'').toLowerCase().includes(purpose)||value(row,'purpose').toLowerCase().includes(purpose))&&
        (!iban||(row.counterparty_account||'').replace(/\s/g,'').toUpperCase().includes(iban))
    }
  }
  function syncPresets(){
    const choices=[['','Gespeicherte Filter'],...[...saved.keys()].sort((a,b)=>a.localeCompare(b,'de')).map(n=>[n,n])]
    for(const field of [preset,selectPreset])options(field,choices)
    preset.hidden=choices.length===1
  }
  const categoryFields=['category','assignment']
  function apply(c,notify=true,name=''){
    active=Object.fromEntries(Object.entries(c).filter(([,v])=>v))
    if(active.category===JSON.stringify(['Umbuchungen'])&&!active.transfer){
      active.transfer='only'
      delete active.category
    }
    if(!categoriesEnabled())for(const key of categoryFields)delete active[key]
    appliedBounds=bounds(active)
    predicate=compile(active,appliedBounds)
    period.value=c.period||''
    period.hidden=acrossYears(c.period)
    flow.value=c.flow||''
    preset.value=appliedName=name
    const extra=Object.keys(active).filter(k=>!['period','flow'].includes(k))
    const custom=c.period==='custom'
    edit.textContent=extra.length?'Filter ('+extra.length+') …':'Weitere Filter …'
    edit.classList.toggle('active',!!extra.length||custom)
    reset.hidden=c.period==='all'&&!extra.length&&!c.flow
    if(notify)onChange()
  }
  function draft(){
    return Object.fromEntries(criteria.filter(f=>f.value&&(!['from','until'].includes(f.name)||fields.period.value==='custom')).map(f=>[f.name,f.value]))
  }
  function validity(){
    const {from,until,min,max}=fields
    from.setCustomValidity(fields.period.value==='custom'&&!from.value&&!until.value?'Bitte gib ein Start- oder Enddatum ein oder wähle „Alle Jahre“.':'')
    until.setCustomValidity(from.value&&until.value&&from.value>until.value?'Das Enddatum darf nicht vor dem Startdatum liegen.':'')
    for(const field of [min,max]){
      field.setCustomValidity(field.value&&!validAmount(field.value)?'Bitte gib einen Betrag ohne Vorzeichen und Tausendertrennzeichen ein, zum Beispiel 1250,00.':'')
    }
    if(max.validity.valid&&max.value&&Number(max.value.replace(',','.'))<Number(min.value.replace(',','.')))
      max.setCustomValidity('„Betrag bis“ darf nicht kleiner sein als „Betrag ab“.')
    fields.title.setCustomValidity('')
    fields.remove.disabled=!selectPreset.value
    fields.store.disabled=!fields.title.value.trim()
    fields.store.textContent=saved.has(fields.title.value.trim())?'Filter überschreiben':'Im Browser speichern'
  }
  function load(c,name=''){
    for(const f of criteria){
      const value=c[f.name]||''
      if(f.tagName==='SELECT'&&![...f.options].some(o=>o.value===value)){
        f.add(new Option(f===fields.category?JSON.parse(value).join(' › '):f===fields.source?sourceLabel(value):value,value))
      }
      f.value=value
    }
    if(c.period!=='custom')[fields.from.value,fields.until.value]=range(c.period)
    fields.title.value=name
    selectPreset.value=name
    validity()
  }
  function open(c=active,name=preset.value){
    notice.textContent=damaged?'Einige gespeicherte Filter sind beschädigt. Beim nächsten Speichern bleiben alle lesbaren Filter erhalten.':''
    load(c,name)
    dialog.showModal()
    if(c.period==='custom')fields.from.focus()
    else fields.period.focus()
  }
  async function save(name,criteria){
    const commit=()=>{
      // Merge edits from other tabs. Never overwrite an unseen same-name edit.
      const next=stored()
      if(conflicts.has(name)||JSON.stringify(saved.get(name))!==JSON.stringify(next.get(name))){
        if(next.has(name))conflicts.add(name)
        else conflicts.delete(name)
        saved=next
        syncPresets()
        notice.textContent=!next.has(name)?'Ein anderer Tab hat diesen Filter gelöscht. Du kannst ihn bei Bedarf neu speichern.':criteria?
          'Ein anderer Tab hat diesen Filter geändert. Wähle den Filter erneut aus oder speichere deinen Entwurf unter einem anderen Namen.':
          'Ein anderer Tab hat diesen Filter geändert. Wähle ihn erneut aus, bevor du ihn löschst.'
        validity()
        return false
      }
      if(criteria)next.set(name,criteria)
      else next.delete(name)
      localStorage.setItem(key,JSON.stringify([...next]))
      saved=next
      syncPresets()
      return true
    }
    try{
      return navigator.locks?await navigator.locks.request(key,commit):commit()
    }catch{
      notice.textContent=criteria?'Der Filter konnte im Browser nicht gespeichert werden. Der Speicher ist voll oder blockiert.':
        'Der Filter konnte im Browser nicht gelöscht werden. Bitte prüfe die Speichereinstellungen.'
      return false
    }
  }
  const notice=document.createElement('small')
  notice.setAttribute('role','alert')
  dialog.querySelector('.bf-presets').after(notice)
  fields.store.onclick=async()=>{
    if(!form.reportValidity())return
    const name=fields.title.value.trim(), c=draft()
    if(!name||!await save(name,c)||!dialog.open)return
    apply(c,true,name)
    dialog.close()
  }
  // Enter would otherwise submit the form and drop the entered name.
  fields.title.onkeydown=e=>{
    if(e.key!=='Enter'||fields.store.disabled)return
    e.preventDefault()
    fields.store.click()
  }
  fields.remove.onclick=async()=>{
    if(await save(selectPreset.value))load(draft())
  }
  function refreshPresets(){
    if(dialog.open)return
    try{
      saved=stored()
      syncPresets()
      if(JSON.stringify(saved.get(appliedName))===JSON.stringify(active))preset.value=appliedName
    }catch{}
  }
  const onStorage=e=>{if(e.key===key||e.key===null)refreshPresets()}
  window.addEventListener('storage',onStorage)
  dialog.onclose=refreshPresets
  fields.cancel.onclick=()=>dialog.close()
  fields.clear.onclick=()=>load({period:'all'})
  dialog.onkeydown=e=>e.stopPropagation()
  form.oninput=e=>{
    if(e.target===fields.from||e.target===fields.until)fields.period.value='custom'
    if(e.target===fields.period)[fields.from.value,fields.until.value]=range(fields.period.value)
    validity()
  }
  form.onsubmit=e=>{
    e.preventDefault()
    const c=draft(), name=selectPreset.value
    apply(c,true,JSON.stringify(saved.get(name))===JSON.stringify(c)?name:'')
    dialog.close()
  }
  period.onchange=()=>{
    const c={...active,period:period.value}
    delete c.from
    delete c.until
    if(period.value==='custom'){
      period.value=active.period||''
      open(c,'')
    }else apply(c)
  }
  flow.onchange=()=>apply({...active,flow:flow.value})
  edit.onclick=()=>open()
  reset.onclick=()=>apply({period:'all'})
  selectPreset.onchange=()=>{
    conflicts.delete(selectPreset.value)
    notice.textContent=''
    load(saved.get(selectPreset.value)||{period:'all'},selectPreset.value)
  }
  preset.onchange=()=>{
    const c=saved.get(preset.value)||{period:'all'}
    load(c,preset.value)
    if(form.checkValidity())apply(draft(),true,preset.value)
    else{
      open(c,preset.value)
      form.reportValidity()
      preset.value=''
    }
  }
  syncPresets()
  root.hidden=true
  return {
    range,
    rollForward(){
      if(active.period!=='rolling12'||appliedBounds[1]===bounds(active)[1])return false
      apply(active,false,preset.value)
      if(dialog.open&&fields.period.value==='rolling12')[fields.from.value,fields.until.value]=appliedBounds
      return true
    },
    // Drop search terms, category names and saved presets when the viewer locks.
    dispose(){
      window.removeEventListener('storage',onStorage)
      dialog.onclose=null
      dialog.close()
      form.reset()
      for(const field of [period,flow,preset,selectPreset,fields.period,fields.flow,fields.currency,fields.source,fields.category])
        field.replaceChildren()
      notice.textContent=''
      root.replaceChildren()
      root.hidden=true
      active={period:'all'}
      appliedBounds=['','']
      predicate=()=>true
      appliedName=''
      saved.clear()
      conflicts.clear()
    },
    signature:()=>[year,active,appliedBounds],
    isActive:()=>!reset.hidden,
    // Years and free periods have their own label.
    describe(){
      const extra=Object.keys(active).filter(k=>!['period','flow','from','until'].includes(k)).length
      return [active.period&&!acrossYears(active.period)&&period.selectedOptions[0].text,
        active.flow&&flow.selectedOptions[0].text,extra&&counted(extra,'weiterer Filter','weitere Filter')]
    },
    matches:row=>predicate(row),
    reset:(notify=true)=>apply({period:'all'},notify),
    isCrossYear:()=>acrossYears(active.period),
    bounds:()=>appliedBounds,
    selectYear(nextYear,all=false){
      year=nextYear
      apply({...active,period:all?'all':acrossYears(active.period)?'':active.period,from:'',until:''},false)
    },
    update(data,nextYear){
      year=nextYear
      for(const key of categoryFields)fields[key].closest('label').hidden=!categoriesEnabled()
      const rows=data.rows
      for(const key of ['currency','source']){
        const present=new Set()
        for(const row of rows)if(row[key])present.add(row[key])
        const values=[...present].sort()
        options(fields[key],[['',key==='source'?'Alle Quellen':'Alle Währungen'],...values.map(v=>[v,key==='source'?sourceLabel(v):v])])
      }
      const categories=new Map()
      for(const path of bankCategories.ordered(data.categories))for(let i=1;i<=path.length;i++){
        const prefix=path.slice(0,i)
        categories.set(JSON.stringify(prefix),prefix.join(' › '))
      }
      options(fields.category,[['','Alle Kategorien'],...categories])
      apply(active,false,preset.value)
      root.hidden=false
    }
  }
}
