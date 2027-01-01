// Display order belongs to this browser. Assignment rules belong to the ledger.
window.bankCategories=(()=>{
  const storageKey='bank-sinatra.category-order.v1'
  const id=JSON.stringify
  const compare=new Intl.Collator('de',{numeric:true}).compare
  let order=new Map(), rendered, cache=new WeakMap()
  function readOrder(){
    try{
      const entries=JSON.parse(localStorage.getItem(storageKey))
      order=new Map()
      if(Array.isArray(entries))for(const [k,v] of entries)
        if(typeof k==='string'&&Array.isArray(v)&&v.every(s=>typeof s==='string'))order.set(k,v)
    }catch{}
  }
  readOrder()

  function select(label,options,current){
    const field=node('select')
    field.setAttribute('aria-label',label)
    for(const [key,text] of options)field.add(new Option(text,key,false,key===current))
    return field
  }
  function action(text,label,run){
    const b=button(text,run)
    b.title=label
    b.setAttribute('aria-label',label)
    return b
  }
  function view(title){
    const root=node('div','','catView')
    popup(title).append(root)
    el('popup').scrollTop=0
    root.tabIndex=-1
    root.setAttribute('aria-label',title)
    root.focus({preventScroll:true})
    return root
  }
  function bar(...children){
    const box=node('div','','catBar')
    box.append(...children)
    return box
  }
  function catalog(paths){
    if(cache.has(paths))return cache.get(paths)
    const root={parts:[],key:'[]',children:new Map()}
    for(const parts of paths){
      if(parts[0]==='Umbuchungen')continue
      let branch=root
      for(const name of parts){
        if(!branch.children.has(name)){
          const p=[...branch.parts,name]
          branch.children.set(name,{parts:p,key:id(p),name,children:new Map()})
        }
        branch=branch.children.get(name)
      }
      branch.target=parts
    }
    const branches=[], sorted=[]
    function visit(branch){
      if(branch.target)sorted.push(branch.target)
      if(!branch.children.size)return
      branches.push(branch)
      const ranks=new Map(order.get(branch.key)?.map((name,i)=>[name,i]))
      const rank=name=>ranks.get(name)??Infinity
      branch.items=[...branch.children.values()].sort((a,b)=>rank(a.name)-rank(b.name)||compare(a.name,b.name))
      for(const child of branch.items)visit(child)
    }
    visit(root)
    const result={root,branches,sorted}
    cache.set(paths,result)
    return result
  }
  const ordered=paths=>catalog(paths).sorted.slice()
  const eligible=c=>c[0]!=='Umbuchungen'&&c.length<=32&&c.every(s=>s&&s.trim()===s&&Array.from(s).length<=200)
  function showTree(tree){
    if(rendered===data&&tree.firstChild)return
    rendered=data
    const {root}=catalog(data.categories)
    const rules=categoryRules()
    const choose=c=>{category=c;mode='transactions';render()}
    function item(label,c){
      const b=button(label,()=>choose(c),id(category)===id(c))
      b.dataset.category=id(c)
      b.title=path(c)||label
      return b
    }
    const head=bar(item('Alle Kategorien',[]),button('Sortieren',sortDialog))
    tree.replaceChildren(head)
    branches(tree,root,categoryFolds.closed,(line,child)=>{
      const b=item(child.name,child.parts)
      b.dataset.tone=tone(child.parts)
      line.append(b)
      const used=rules.has(child.key)
      if(used||child.target&&eligible(child.parts)){
        const editButton=action(used?'Regeln':'+ Regel',(used?'Regeln für ':'Regel anlegen für ')+path(child.parts),()=>edit(child.parts))
        editButton.className=used?'catEdit used':'catEdit'
        line.append(editButton)
      }
    },categoryFolds.save)
    tree.append(button('+ Neue Kategorie',()=>createCategory()))
  }

  function branches(parent,branch,closed,fill,save){
    for(const child of branch.items||[]){
      const line=bar()
      parent.append(line)
      if(child.items){
        const group=node('div','','catGroup')
        const toggle=action('▾',path(child.parts),()=>{
          if(group.hidden)closed.delete(child.key)
          else closed.add(child.key)
          update()
          save?.()
        })
        function update(){
          group.hidden=closed.has(child.key)
          toggle.firstChild.textContent=group.hidden?'▸':'▾'
          toggle.setAttribute('aria-expanded',String(!group.hidden))
        }
        toggle.className='catToggle'
        update()
        line.append(toggle)
        branches(group,child,closed,fill,save)
        parent.append(group)
      }
      fill(line,child)
    }
  }
  function picker(list,choices,closed,choice){
    branches(list,catalog(choices).root,closed,(line,child)=>{
      if(child.target)line.append(choice(child.target,child.name))
      else line.firstChild.append(node('span',child.name))
    })
  }

  function sortDialog(){
    const box=view('Kategorien sortieren')
    // Another tab may have sorted a different level in the meantime.
    readOrder()
    const levelsInTree=catalog(data.categories).branches
    const branches=levelsInTree.filter(b=>b.items.length>1)
    if(!branches.length){
      box.append(node('p','Zum Sortieren brauchst du mindestens zwei Kategorien auf derselben Ebene.'),button('Kategorie anlegen',()=>createCategory()))
      return
    }
    const draft=new Map()
    for(const {key,children} of levelsInTree){
      const saved=order.get(key)
      const known=children.size===1?saved:saved?.filter(name=>children.has(name))
      if(known?.length)draft.set(key,known)
    }
    const parent=select('Ebene',branches.map(b=>[b.key,path(b.parts)||'Hauptkategorien']))
    const levels=new Map(branches.map(b=>[b.key,b]))
    const list=node('div'), info=node('small'), error=node('p')
    error.setAttribute('role','alert')
    const reset=button('Diese Ebene A–Z',()=>{draft.delete(parent.value);draw();parent.focus()})
    const resetAll=button('Alle Ebenen A–Z',()=>{draft.clear();draw();parent.focus()})
    function draw(){
      const branch=levels.get(parent.value)
      const custom=draft.get(branch.key)
      const names=[...branch.children.keys()].sort(compare)
      const ranks=new Map(custom?.map((name,i)=>[name,i]))
      if(custom)names.sort((a,b)=>(ranks.get(a)??custom.length)-(ranks.get(b)??custom.length))
      info.textContent=custom?'Eigene Reihenfolge · Neue Kategorien erscheinen am Ende.':'Alphabetisch · Verschiebe Kategorien mit den Pfeilen oder durch Ziehen.'
      reset.disabled=!custom
      resetAll.disabled=!draft.size
      list.replaceChildren()
      names.forEach((name,i)=>{
        function move(to){
          names.splice(i,1)
          names.splice(to,0,name)
          draft.set(branch.key,names)
          draw()
          const line=list.children[to]
          const next=line.querySelector(to>i?'button:last-child':'button:first-of-type')
          ;(next.disabled?line.querySelector('button:enabled'):next).focus()
        }
        const up=action('↑',name+' nach oben',()=>move(i-1))
        const down=action('↓',name+' nach unten',()=>move(i+1))
        up.disabled=i===0
        down.disabled=i===names.length-1
        const title=node('span',name)
        const line=bar(title,up,down)
        line.classList.add('catSort')
        line.draggable=true
        line.ondragstart=e=>e.dataTransfer.setData('text/plain',String(i))
        line.ondragover=e=>e.preventDefault()
        line.ondrop=e=>{
          e.preventDefault()
          const from=e.dataTransfer.getData('text/plain')
          if(!/^\d+$/.test(from)||!names[from]||Number(from)===i)return
          const [source]=names.splice(Number(from),1)
          names.splice(i,0,source)
          draft.set(branch.key,names)
          draw()
        }
        list.append(line)
      })
    }
    parent.onchange=draw
    const save=button('Reihenfolge speichern',()=>{
      try{localStorage.setItem(storageKey,id([...draft]))}
      catch{error.textContent='Die Reihenfolge konnte im Browser nicht gespeichert werden. Der Speicher ist voll oder blockiert.';return}
      order=draft
      cache=new WeakMap()
      rendered=null
      showTree(el('categories'))
      advanced.update(data,year)
      render(false)
      el('popup').close()
    },true)
    box.append(node('small','Die Reihenfolge gilt in diesem Browser. Jede Ebene lässt sich einzeln sortieren.'),
      parent,bar(reset,resetAll),info,list,error,bar(save,button('Abbrechen',()=>el('popup').close())))
    draw()
  }

  const fields={name:'Empfänger / Auftraggeber',purpose:'Verwendungszweck',account_key:'Konto',amount:'Betrag in Euro',direction:'Umsatzart'}
  const operators={contains:'enthält',equals:'ist',gte:'mindestens',lte:'höchstens'}
  const directions={out:'Ausgabe',in:'Einnahme'}
  const opKeys={
    name:['contains','equals'],purpose:['contains','equals'],amount:['equals','gte','lte'],
    direction:['equals'],account_key:['equals']
  }
  function accounts(){
    return new Map(data.accounts.filter(a=>a.account_key).map(a=>[a.account_key,accountLabel(a)]))
  }
  function describe(rule,labels){
    const text=rule.conditions.map(({field,op,value})=>{
      if(field==='account_key')value=labels.get(value)||'Nicht verfügbares Konto'
      if(field==='direction')value=directions[value]
      if(field==='amount')return 'Betrag '+operators[op]+' '+euros(value,'EUR')
      if(field==='name'||field==='purpose')value='„'+value+'“'
      return [field==='name'?'Name':fields[field],operators[op],value].join(' ')
    })
    return text.join(rule.match==='all'?' und ':' oder ')
  }
  function targets(current){
    const list=ordered(data.categories).filter(eligible)
    const field=select('Kategorie',[['','Kategorie wählen …'],...list.map(c=>[id(c),path(c)])],id(current))
    return field
  }
  function moreRows(container,rows,make){
    let start=0
    function more(){
      const stop=Math.min(start+40,rows.length)
      while(start<stop)container.append(make(rows[start++]))
      if(start<rows.length){
        const next=button('Weitere anzeigen · '+whole(rows.length-start)+' übrig',()=>{
          const index=container.children.length-1
          next.remove()
          more()
          const first=container.children[index]
          if(!first.matches('button'))first.tabIndex=-1
          first.focus()
        })
        container.append(next)
      }
    }
    more()
  }
  function booking(r){
    const line=node('div','','catBooking')
    line.append(bar(node('strong',r.name||'Ohne Namen'),node('b',euros(r.amount,r.currency))),
      node('small',[date(r.booking_date+'T12:00:00'),r.booked===false&&'Vorgemerkt',r.account_key?accountLabel(r):r.account,value(r,'purpose')].filter(Boolean).join(' · ')))
    if(Array.isArray(r.after))line.append(node('span',(path(r.category)||'Ohne Kategorie')+' → '+(path(r.after)||'Ohne Kategorie')))
    return line
  }
  function ruleButton(rule,labels){
    const b=button('',()=>editor(rule.category,rule))
    b.className='catRule'
    b.append(node('strong',path(rule.category)),node('small',describe(rule,labels)))
    return b
  }
  function categoryRules(){
    const groups=new Map()
    function add(category,entry){
      const key=id(category)
      if(!groups.has(key))groups.set(key,[])
      groups.get(key).push(entry)
    }
    for(const rule of data.filters||[])add(rule.category,{type:'filter',rule})
    data.ownerRules?.forEach((rule,i)=>add(rule.category,{type:'owner',rule,i}))
    // Only existing rules need a badge. Group all potential matches when
    // opening the rule editor, not on every new ledger.
    const seen=new Set()
    for(const r of data.rows){
      if(!r.can_rule||!r.rule_id||informational(r)||seen.has(r.rule_id))continue
      seen.add(r.rule_id)
      if(r.rule)add(r.rule,{type:'merchant',r})
    }
    return groups
  }
  function ownerList(box,entries,single){
    const counts=new Map()
    for(const row of data.rows)if(row.owner_rule)counts.set(row.owner_rule,(counts.get(row.owner_rule)||0)+1)
    const fields={local_account:'Konto',remote_account:'Gegenkonto',text:'Text',purpose:'Verwendungszweck',
      name:'Name',amount:'Betrag',booking_text:'Buchungstext'}
    for(const {rule,i} of entries){
      const count=counts.get(i+1)||0
      const terms=rule.any.map(all=>all.map(([key,v])=>fields[key]+' „'+v+'“').join(' und '))
      const recheck=rule.recheck&&node('small','Importierte Zuordnungen dieser Kategorie werden erneut geprüft.')
      const oneSided=rule.one_sided&&node('small','Ohne Gegenstelle: Eine Gegenbuchung wird nicht erwartet.')
      if(single){
        const list=node('ul')
        list.append(...terms.map(text=>node('li',text)))
        const block=node('div','','catOwner')
        block.append(node('p',terms.length>1?'Eine dieser Bedingungen genügt:':'Diese Bedingung muss zutreffen:'),list,
          node('small',counted(count,'Buchung','Buchungen')+' automatisch zugeordnet · Rang '+(i+1)))
        if(recheck)block.append(recheck)
        if(oneSided)block.append(oneSided)
        box.append(block)
        continue
      }
      const detail=node('details')
      detail.append(node('summary',(i+1)+'. '+(rule.category[0]==='Umbuchungen'?'Umbuchung erkennen':path(rule.category))+' · '+whole(count)))
      detail.append(...terms.map(text=>node('p',text)))
      if(recheck)detail.append(recheck)
      if(oneSided)detail.append(oneSided)
      box.append(detail)
    }
  }
  function edit(c){
    const entries=categoryRules().get(id(c))||[]
    const box=view('Regeln für '+path(c))
    if(!entries.length)box.append(node('p','Für diese Kategorie gibt es noch keine Regeln.'))
    const owners=entries.filter(e=>e.type==='owner')
    if(owners.length){
      box.append(node('strong','Kontoregeln'),node('small','Die erste passende Regel gilt. Änderungen übernimmt der Agent.'))
      ownerList(box,owners,true)
    }
    const filters=entries.filter(e=>e.type==='filter')
    if(filters.length){
      const labels=accounts()
      box.append(node('strong','Bedingungsregeln'))
      for(const {rule} of filters)box.append(ruleButton(rule,labels))
    }
    const merchants=entries.filter(e=>e.type==='merchant').sort((a,b)=>compare(a.r.name,b.r.name))
    if(merchants.length){
      box.append(node('strong','Händlerregeln'))
      moreRows(box,merchants,({r})=>{
        const b=button('',()=>merchant(r))
        b.className='catRule'
        b.append(node('strong',r.name),node('small',merchantText(r)))
        return b
      })
    }
    if(eligible(c)&&data.categories.some(parts=>id(parts)===id(c))){
      if((data.filters?.length||0)<100)box.append(button('+ Bedingungsregel anlegen',()=>editor(c)))
      else box.append(node('small','Das Limit von 100 Bedingungsregeln ist erreicht.'))
    }
  }

  function conditionRow(condition,labels,remove,changed){
    const row=node('div','','catCondition')
    const field=select('Bedingung',Object.entries(fields),condition.field)
    const drop=action('×','Bedingung entfernen',()=>remove(row))
    let op, input
    function setup(initial){
      const key=field.value
      op=select('Vergleich',opKeys[key].map(k=>[k,operators[k]]),initial?.op)
      op.disabled=opKeys[key].length===1
      if(key==='direction'||key==='account_key'){
        const values=key==='direction'?Object.entries(directions):[...labels]
        input=select(fields[key],[['','Bitte wählen …'],...values],initial?.value)
        if(initial?.value&&!input.value){
          input.add(new Option('Konto nicht verfügbar – bitte neu wählen','',true,true))
        }
      }else{
        input=node('input')
        input.setAttribute('aria-label',fields[key])
        input.maxLength=200
        input.placeholder=key==='amount'?'z. B. 19,90':key==='name'?'z. B. Bäckerei':'z. B. Monatsbeitrag'
        input.value=initial?.value||''
        if(key==='amount'){
          input.inputMode='decimal'
          input.value=input.value.replace('.',',')
        }
      }
      input.required=true
      if(row.firstChild){
        row.children[1].replaceWith(op)
        row.children[2].replaceWith(input)
      }else row.append(field,op,input,drop)
    }
    field.onchange=()=>{setup();changed()}
    setup(condition)
    function read(){
      // Copied rows can contain tabs, which the server rejects.
      const value=input.value.replace(/[\t\n\v\f\r\u2028\u2029]+/g,' ').trim()
      let error=value?'':'Bitte gib einen Wert ein.'
      if(/[\p{Cc}\p{Cf}\p{Cs}\p{Co}]/u.test(value))
        error='Der Text enthält unsichtbare Zeichen. Bitte gib ihn erneut ein.'
      if(value&&field.value==='amount'&&!/^\d{1,12}([.,]\d{1,2})?$/.test(value))
        error=/^\d{13}/.test(value)?'Bitte gib höchstens zwölf Stellen vor dem Komma ein.':
          'Gib den Betrag ohne Minuszeichen oder Tausendertrennzeichen ein, z. B. 19,90. Höchstens zwei Nachkommastellen.'
      input.setCustomValidity(error)
      if(!input.reportValidity())return
      return {field:field.value,op:op.value,value:field.value==='amount'?value.replace(',','.'):value}
    }
    return {row,read,drop}
  }

  // randomUUID is restricted to secure contexts. getRandomValues also works on local HTTP.
  function newId(){
    if(crypto.randomUUID)return crypto.randomUUID()
    const bytes=crypto.getRandomValues(new Uint8Array(16))
    bytes[6]=(bytes[6]&15)|64
    bytes[8]=(bytes[8]&63)|128
    return Array.from(bytes,(b,i)=>([4,6,8,10].includes(i)?'-':'')+b.toString(16).padStart(2,'0')).join('')
  }

  function editor(c,previous=null){
    if(!previous&&data.filters?.length>=100)return manageRules('filters')
    const box=view(previous?'Regel bearbeiten':'Neue Regel')
    const labels=accounts(), target=targets(c)
    const match=select('Bedingungen kombinieren',[['all','Alle Bedingungen treffen zu'],['any','Mindestens eine Bedingung trifft zu']],previous?.match)
    const conditions=node('div','','catConditions'), controls=new Map()
    const result=node('div','','catResult')
    result.setAttribute('aria-live','polite')
    const add=button('+ Bedingung',()=>insert({field:'purpose'}))
    const preview=button('Vorschau',()=>review(false),true)
    const actions=bar(preview)
    const dialog=el('popup')
    let pending
    function changed(){
      pending?.abort()
      result.replaceChildren()
      for(const {drop} of controls.values())drop.disabled=controls.size===1
      match.hidden=controls.size===1
      preview.disabled=!target.value
      add.disabled=controls.size>=10
      add.textContent=add.disabled?'Höchstens zehn Bedingungen':'+ Bedingung'
    }
    function remove(row){
      const neighbor=row.nextElementSibling||row.previousElementSibling
      controls.delete(row)
      row.remove()
      changed()
      neighbor?.firstElementChild.focus()
    }
    function insert(condition){
      const control=conditionRow(condition,labels,remove,changed)
      controls.set(control.row,control)
      conditions.append(control.row)
      changed()
      if(control.row.isConnected)control.row.firstElementChild.focus()
    }
    for(const condition of previous?.conditions||[{field:'name'}])insert(condition)
    box.oninput=box.onchange=changed
    if(previous)actions.append(button('Löschen (Vorschau)',()=>review(true)))
    actions.append(button('Abbrechen',()=>dialog.close()))
    box.append(node('strong','Automatisch zuordnen zu'),target,match,conditions,add,
      node('small','Die Regel gilt für alle Jahre und künftige Buchungen. Beträge gelten nur für Euro-Buchungen und ohne Minuszeichen. 0 € zählen bei dieser Regel weder als Ausgabe noch als Einnahme.'),
      node('small','Schlagen Bedingungsregeln verschiedene Kategorien vor, bleibt die Buchung ohne Kategorie. Manuelle Zuordnungen, importierte Kategorien und Händlerregeln haben Vorrang.'),
      actions,result)
    async function review(deleting){
      changed()
      const entries=[]
      if(!deleting){
        for(const {read} of controls.values()){
          const condition=read()
          if(!condition)return
          entries.push(condition)
        }
      }
      const filter=deleting?null:{id:previous?.id||newId(),category:JSON.parse(target.value),match:match.value,conditions:entries}
      const body={year,previous,filter,preview:true}
      const active=pending=new AbortController()
      const {signal}=active
      const cancel=()=>active.abort()
      dialog.addEventListener('close',cancel,{once:true})
      result.append(node('p','Gespeicherte Buchungen werden geprüft …'))
      try{
        const response=await request('filters',signal,body)
        const report=await response.json()
        if(signal.aborted||!box.isConnected||!dialog.open)return
        if(!report.revision||!Array.isArray(report.rows)||report.rows.some(informational)||
          ![report.count,report.conflicts,report.protected].every(n=>Number.isInteger(n)&&n>=0))throw Error()
        const current=filter||previous
        const title=(deleting?'Regel löschen für ':'Regel für ')+path(current.category)
        const save=button(deleting?'Regel löschen':'Regel speichern',()=>{
          save.disabled=true
          dialog.close()
          refresh({endpoint:'filters',body:{...body,preview:false,revision:report.revision}})
        },true)
        result.replaceChildren(node('strong',title),node('p',describe(current,labels)),
          node('p','Alle Jahre · '+counted(report.count,'Änderung','Änderungen')),
          node('small','Manuelle Zuordnungen und importierte Kategorien bleiben erhalten. Händlerregeln haben Vorrang.'))
        if(report.protected)result.append(node('p',(report.protected===1?'Eine Buchung bleibt':whole(report.protected)+' Buchungen bleiben')+
          ' unverändert, z. B. bei manueller Zuordnung oder Umbuchung.'))
        if(report.conflicts)result.append(node('p',(report.conflicts===1?'Eine Buchung bleibt':whole(report.conflicts)+' Buchungen bleiben')+
          ' ohne Kategorie, weil mehrere Regeln verschiedene Kategorien vorschlagen.'))
        if(!report.count&&!deleting)result.append(node('p','Die Regel kann trotzdem künftige Buchungen zuordnen.'))
        if(deleting)result.append(node('p','Bisherige Zuordnungen dieser Regel entfallen, sofern keine andere Regel sie übernimmt.'))
        result.append(save)
        if(report.rows.length<report.count)result.append(node('small',(report.rows.length===1?'Die Vorschau zeigt die erste Änderung.':'Die Vorschau zeigt die ersten '+report.rows.length+' Änderungen.')))
        moreRows(result,report.rows,booking)
        result.scrollIntoView({block:'nearest'})
      }catch(error){
        if(signal.aborted)return
        result.textContent=error.status===409?'Die Daten haben sich geändert. Bitte lade die Seite neu und prüfe die Regel noch einmal.':
          error.status===400&&!deleting?'Bitte prüfe die Bedingungen und die Kategorie.':
          'Vorschau derzeit nicht verfügbar. Es wurde nichts gespeichert. Bitte versuche es erneut.'
        result.scrollIntoView({block:'nearest'})
      }finally{
        dialog.removeEventListener('close',cancel)
      }
    }
  }

  function merchantText(r){
    return [accountLabel(r),Number(r.amount)<0?'Ausgaben':'Einnahmen (inkl. 0)',r.currency].join(' · ')
  }
  // Only compare facts used for matching, protection, evidence or display.
  // A read marker or a new balance must not invalidate an open preview.
  function reviewFacts(r){
    return id([r.rule_id,r.account_key,r.account,r.group_path,r.name,r.booking_date,r.purpose,
      r.amount,r.currency,r.booked,r.can_rule,informational(r),r.category,
      r.original_category||[],r.owner_rule,r.rule,!!r.manual,!!r.automatic,r.filter_id,r.filter_ids,!!r.filter_conflict,
      !!r.filter_protected,!!r.source_conflict,r.pair,r.pair_key,isTransfer(r),!!r.transfer_manual,!!r.category_optional])
  }
  // A merchant rule would outrank the account rule behind such a scheduled transfer.
  function coversPlannedTransfer(key,source=data){
    return source.accounts.some(a=>a.scheduled_transfers?.orders.some(o=>o.rule_id===key&&o.transfer&&!o.manual))
  }
  function merchantReviewCurrent(snapshot,key,category){
    if(snapshot===data)return true
    if(snapshot.scope!==data.scope||data.loaded_years.join()!==data.years.join())return false
    if(category&&coversPlannedTransfer(key)&&!coversPlannedTransfer(key,snapshot))return false
    if(category&&!data.categories.some(c=>id(c)===id(category)))return false
    const accounts=new Map()
    for(const a of data.accounts)accounts.set(a.account_key,accounts.has(a.account_key)?null:a.name)
    const rows=merchantGroups(snapshot).groups.get(key)
    if(!rows||rows.length!==merchantGroups().groups.get(key)?.length)return false
    // byKey belongs to the current snapshot and maps ambiguous keys to null.
    return rows.every(row=>{
      const current=byKey.get(row.key)
      return current&&accounts.get(row.account_key)===row.account&&
        (row===current||reviewFacts(row)===reviewFacts(current))
    })
  }
  // A merchant rule decides these rows. Manual and imported categories outrank it.
  function followsMerchantRule(r){
    return !r.manual&&!r.original_category?.length&&(!r.category.length||r.automatic||!!r.filter_id||!!r.owner_rule)
  }
  function reviewReason(r){
    return r.source_conflict?'Widersprüchliche Buchungsdaten':r.filter_conflict?'Widersprüchliche Bedingungsregeln':
      r.pair||r.pair_key||isTransfer(r)||r.filter_protected&&!r.category.length?'Mögliche Umbuchung':''
  }
  // All rows of the merchant, if a rule can be set without reviewing them first.
  function merchantRows(rows){
    const key=rows[0].rule_id
    if(!key||rows.some(r=>!r.can_rule||r.rule_id!==key||isTransfer(r)))return null
    const group=merchantGroups().groups.get(key)
    if(!group?.some(r=>byKey.get(r.key)===r)||group.some(r=>followsMerchantRule(r)&&reviewReason(r)))return null
    return coversPlannedTransfer(key)?null:group
  }
  function merchantChange(rows,category){
    // The key of a pending row can change when it is booked.
    const unique=rows.filter(x=>byKey.get(x.key))
    const r=unique.find(x=>x.booked)||unique[0]||rows[0]
    return {key:r.key,year:Number(r.booking_date.slice(0,4)),previous:r.category,category,
      rule:true,previousRule:r.rule??null,expected_rule_id:r.rule_id}
  }
  function merchantEditor(rows,proposed){
    const r=rows[0], box=view('Händlerregel'), snapshot=data
    const target=targets(proposed||r.rule), result=node('div','','catResult')
    result.setAttribute('aria-live','polite')
    const actions=bar(button(proposed?'← Vorschläge':'← Händlerregeln',()=>manageRules(proposed?'proposals':'merchant')))
    if(r.rule)actions.append(button('Regel löschen …',()=>{target.value=id(r.rule);review(null)}))
    box.append(node('strong',r.name),node('small',merchantText(r)))
    if(r.rule)box.append(node('p','Bisher · '+path(r.rule)))
    box.append(target,actions,result)
    target.onchange=()=>{
      if(!target.value||target.value===id(r.rule))result.replaceChildren()
      else review(JSON.parse(target.value))
    }
    function review(category){
      const eligibleRows=rows.filter(followsMerchantRule)
      const affected=eligibleRows.filter(x=>!category||id(x.category)!==id(category))
      const save=button(category?'Regel speichern':'Regel löschen',()=>{
        save.disabled=true
        if(!merchantReviewCurrent(snapshot,r.rule_id,category)){
          result.replaceChildren(node('p','Die Buchungen haben sich geändert. Bitte öffne die Händlerregel erneut.'))
          result.scrollIntoView({block:'nearest'})
          return
        }
        target.disabled=true
        const saved=refresh({endpoint:'category',body:merchantChange(rows,category)})
        if(!proposed)return el('popup').close()
        saved.then(ok=>{
          if(!box.isConnected||!el('popup').open)return
          if(ok&&proposals().length)manageRules('proposals')
          else el('popup').close()
        })
      },true)
      result.replaceChildren(node('p',!affected.length?category?'Gilt für künftige Buchungen.':'Keine Buchung ändert sich.':
        (category?'Ändert ':'Betrifft ')+whole(affected.length)+' von '+counted(rows.length,'Buchung','Buchungen')+
          (category?'.':'. Ohne andere passende Regel entfällt die Kategorie.')))
      if(rows.length>eligibleRows.length)result.append(node('small','Manuelle und importierte Kategorien bleiben erhalten.'))
      if(category&&coversPlannedTransfer(r.rule_id))result.append(node('small','Betrifft auch eine geplante Umbuchung.'))
      result.append(save)
      // Without a change, show the earlier bookings as evidence.
      moreRows(result,affected.length?affected:rows,x=>{
        const row=booking(category&&affected.length?{...x,after:category}:x)
        const reason=category&&affected.length&&reviewReason(x)
        if(reason)row.append(node('small',reason))
        if(!affected.length&&x.category.length)row.append(node('span',path(x.category)))
        return row
      })
      result.scrollIntoView({block:'nearest'})
    }
    if(proposed)review(proposed)
  }
  const merchantCache=new WeakMap()
  function merchantGroups(source=data){
    if(merchantCache.has(source.rows))return merchantCache.get(source.rows)
    const groups=new Map()
    for(const row of source.rows){
      if(informational(row)||!row.can_rule||!row.rule_id)continue
      if(!groups.has(row.rule_id))groups.set(row.rule_id,[])
      groups.get(row.rule_id).push(row)
    }
    const index={groups}
    merchantCache.set(source.rows,index)
    return index
  }
  function merchantIndex(){
    const index=merchantGroups()
    if(index.merchants)return index.merchants
    const names=accounts()
    index.merchants=[...index.groups.values()].map(rows=>{
      const r=rows[0]
      const text=[r.name,names.get(r.account_key)||r.account,path(r.rule||[])].join(' ').toLowerCase()
      return {rows,r,text}
    }).sort((a,b)=>Number(!!b.r.rule)-Number(!!a.r.rule)||compare(a.r.name,b.r.name))
    return index.merchants
  }
  function merchantList(box){
    const merchants=merchantIndex(), snapshot=data
    const search=node('input'), list=node('div')
    search.type='search'
    search.placeholder='Name, Konto oder Kategorie suchen'
    search.setAttribute('aria-label',search.placeholder)
    const all=node('input'), label=node('label')
    all.type='checkbox'
    all.checked=!merchants.some(m=>m.r.rule)
    label.append(all,' Auch Empfänger und Auftraggeber ohne Regel zeigen')
    function draw(){
      const q=search.value.trim().toLowerCase()
      const matches=merchants.filter(m=>(all.checked||m.r.rule)&&m.text.includes(q))
      list.replaceChildren(node('small',whole(matches.length)+' Treffer'))
      moreRows(list,matches,({rows,r})=>{
        const b=button('',()=>snapshot===data?merchantEditor(rows):merchant(r))
        b.className='catRule'
        b.append(node('strong',r.name),node('small',merchantText(r)),node('span',r.rule?path(r.rule):'+ Regel anlegen'))
        return b
      })
    }
    let frame
    search.oninput=()=>{
      cancelAnimationFrame(frame)
      frame=requestAnimationFrame(draw)
    }
    all.onchange=draw
    box.append(node('p','Wähle einen Empfänger oder Auftraggeber aus deinen Buchungen.'),
      explain('Die Regel gilt in allen Jahren für denselben Namen, dasselbe Konto, dieselbe Währung und dieselbe Umsatzart.'),
      search,label,list)
    draw()
  }
  // Merchants that still need manual work although earlier bookings agree on a category.
  function proposals(){
    if(data.loaded_years.join()!==data.years.join())return []
    // Scheduled transfers can change without new rows.
    const allowed=()=>index.proposals.filter(p=>!coversPlannedTransfer(p.rows[0].rule_id))
    const index=merchantGroups(), [start,end]=advanced.range('rolling12')
    if(index.proposals&&index.day===end)return allowed()
    const known=new Set(data.categories.filter(eligible).map(c=>id(c)))
    const blocked=r=>r.rule||r.automatic||r.filter_id||r.owner_rule||
      reviewReason(r)||r.original_category?.length&&id(r.original_category)!==id(r.category)||byKey.get(r.key)!==r
    index.day=end
    index.proposals=[]
    for(const rows of index.groups.values()){
      if(!rows.some(r=>r.booking_date>=start&&r.booking_date<=end&&(r.manual||lacksCategory(r)))||rows.some(blocked))continue
      const evidence=rows.filter(r=>r.booked&&r.category.length)
      const category=evidence[0]?.category
      if(evidence.length>=3&&known.has(id(category))&&rows.every(r=>!r.category.length||id(r.category)===id(category)))
        index.proposals.push({rows,category,n:evidence.length,open:rows.filter(lacksCategory).length})
    }
    index.proposals.sort((a,b)=>b.n-a.n||compare(a.rows[0].name,b.rows[0].name))
    return allowed()
  }
  const conflictCache=new WeakMap()
  function manageRules(tab=data?.ownerRules?.length?'owner':'filters'){
    if(!data)return
    const suggested=proposals()
    if(tab==='owner'&&!data.ownerRules?.length||tab==='proposals'&&!suggested.length)tab='filters'
    const box=view('Automatische Regeln')
    const snapshot=data
    if(!conflictCache.has(data.rows))conflictCache.set(data.rows,data.rows.filter(r=>r.filter_conflict&&!informational(r)))
    const conflicts=conflictCache.get(data.rows)
    const tabs=bar()
    const pages=[['filters','Bedingungsregeln'],['merchant','Händlerregeln'],
      ...suggested.length?[['proposals','Vorschläge · '+suggested.length]]:[],['conflicts','Widersprüche · '+conflicts.length]]
    if(data.ownerRules?.length)pages.unshift(['owner','Kontoregeln · '+data.ownerRules.length])
    for(const [key,text] of pages){
      const b=button(text,()=>{if(tab!==key)manageRules(key)},tab===key)
      b.setAttribute('aria-pressed',String(tab===key))
      tabs.append(b)
    }
    box.append(tabs)
    tabs.querySelector('[aria-pressed=true]').focus({preventScroll:true})
    if(tab==='owner'){
      box.append(node('p','Die erste passende Regel gilt. Änderungen übernimmt der Agent.'),
        explain('Jede Zeile einer Regel ist eine Alternative. Die Zahl nennt die automatischen Zuordnungen über alle Profile und Jahre.',
          'Bereits importierte Kategorien bleiben in der Regel erhalten.'))
      ownerList(box,data.ownerRules.map((rule,i)=>({rule,i})),false)
      return
    }
    if(tab==='merchant')return merchantList(box)
    if(tab==='proposals'){
      moreRows(box,suggested,({rows,category,n,open})=>{
        const b=button('',()=>snapshot===data?merchantEditor(rows,category):manageRules('proposals'))
        b.className='catRule'
        b.append(node('strong',rows[0].name+' → '+path(category)),
          node('small',merchantText(rows[0])+' · '+whole(n)+'-mal zugeordnet'+(open?' · '+whole(open)+' offen':'')))
        return b
      })
      return
    }
    if(tab==='conflicts'){
      box.append(node('p','Wenn Bedingungsregeln verschiedene Kategorien vorschlagen, bleibt die Buchung ohne Kategorie. Schränke eine der Regeln ein oder ordne die Buchung manuell zu.'),
        button('Alle Bedingungsregeln',()=>manageRules('filters')))
      if(!conflicts.length)box.append(node('p','Keine Widersprüche gefunden.'))
      const byId=new Map((data.filters||[]).map(rule=>[rule.id,rule]))
      const labels=accounts()
      moreRows(box,conflicts,row=>{
        const line=booking(row)
        const rules=(row.filter_ids||[]).map(key=>byId.get(key)).filter(Boolean)
        if(rules.length)line.append(node('small','Wähle eine der beteiligten Regeln zum Bearbeiten.'))
        for(const rule of rules)line.append(ruleButton(rule,labels))
        if(typeof pickCategory==='function'&&pickCategory.length>0){
          line.append(button('Manuell zuordnen …',()=>{
            if(data!==snapshot)return manageRules('conflicts')
            pickCategory([row])
          }))
        }
        return line
      })
      return
    }
    const rules=data.filters||[], labels=accounts()
    const create=button('+ Regel anlegen',()=>editor([]),true)
    box.append(node('p','Mit einer Bedingungsregel kannst du zum Beispiel alle Ausgaben mit „Miete“ im Verwendungszweck der Kategorie „Wohnen“ zuordnen.'),
      explain('Manuelle Zuordnungen und importierte Kategorien bleiben erhalten. Händlerregeln haben Vorrang vor Bedingungsregeln.',
        'Schlagen Bedingungsregeln verschiedene Kategorien vor, bleibt die Buchung ohne Kategorie.'))
    if(rules.length<100)box.append(create)
    else box.append(node('p','Das Limit von 100 Bedingungsregeln ist erreicht. Lösche zuerst eine Regel, um eine neue anzulegen.'))
    if(rules.length){
      box.append(node('strong','Gespeicherte Regeln · '+rules.length),node('small','Wähle eine Regel zum Bearbeiten oder Löschen.'))
      const rank=new Map(ordered(data.categories).map((c,i)=>[id(c),i]))
      const search=node('input'), list=node('div')
      search.type='search'
      search.placeholder='Kategorie oder Bedingung suchen'
      search.setAttribute('aria-label',search.placeholder)
      const empty=node('p','Keine passenden Regeln.')
      empty.hidden=true
      const buttons=rules.slice().sort((a,b)=>(rank.get(id(a.category))??Infinity)-(rank.get(id(b.category))??Infinity))
        .map(rule=>ruleButton(rule,labels))
      list.append(...buttons,empty)
      search.oninput=()=>{
        const q=search.value.trim().toLowerCase()
        for(const b of buttons)b.hidden=!b.textContent.toLowerCase().includes(q)
        empty.hidden=buttons.some(b=>!b.hidden)
      }
      box.append(search,list)
    }
  }
  function settings(panel){
    if(!data)return
    panel.append(bar(button('Kategorien sortieren',sortDialog),button('Regeln verwalten',()=>manageRules())))
  }
  function merchant(row){
    if(informational(row))return
    const rows=merchantGroups().groups.get(row.rule_id)
    if(rows)merchantEditor(rows)
    else manageRules('merchant')
  }
  function dispose(){
    rendered=null
    cache=new WeakMap()
  }
  return {render:showTree,picker,dispose,ordered,merchantRows,merchantChange,merchantReviewCurrent,followsMerchantRule,manageRules:()=>manageRules(),edit,settings,merchant,conflicts:()=>manageRules('conflicts')}
})()
