// Start authorization and the encrypted read while the rest of the UI loads.
// Only the first version request can consume this response.
window.bankCache=(()=>{
  let generation=0,disabled=false,checkpoint,inflight,idle,writing=Promise.resolve()
  const name='bank-sinatra.ledger'
  const encoder=new TextEncoder(),decoder=new TextDecoder()
  const secure=window.isSecureContext&&!!crypto.subtle
  const controller=new AbortController()
  const timeout=setTimeout(()=>controller.abort(),30000)
  let early=fetch('/api/v1/version?observations=1&recent=1',{
    cache:'no-store',mode:'same-origin',redirect:'error',signal:controller.signal
  }).catch(()=>null).finally(()=>clearTimeout(timeout))
  let encrypted=secure?transaction('readonly',store=>store.getAll()).catch(()=>[]):null
  function invalidate(){
    generation++
    // A superseded or locked snapshot must not start encrypting later.
    if(idle?.callback)cancelIdleCallback(idle.id)
    else if(idle)clearTimeout(idle.id)
    idle=null
  }
  function discard(ownerChanged=false){
    // Erase only our own commits: the published checkpoint and a commit whose
    // writes are already queued but not yet confirmed. Another tab's state stays.
    const own=ownerChanged?[checkpoint?.scope&&checkpoint.serial,inflight].filter(Boolean):[]
    disabled=true
    invalidate()
    controller.abort()
    early=encrypted=null
    checkpoint=null
    if(own.length)return erase(own)
  }
  window.addEventListener('pagehide',()=>{
    controller.abort()
    early=encrypted=null
  },{once:true})
  function takeVersion(signal){
    const first=early
    early=null
    if(!first||signal.aborted)return
    signal.addEventListener('abort',()=>controller.abort(),{once:true})
    return first
  }
  function transaction(mode,action){
    return new Promise((resolve,reject)=>{
      const open=indexedDB.open(name,1)
      // Some browsers never answer. The online view must not wait for them.
      let expired=false
      const timer=setTimeout(()=>{expired=true;reject(Error('Cache unavailable'))},3000)
      open.onupgradeneeded=()=>open.result.createObjectStore('snapshot')
      open.onerror=open.onblocked=()=>reject(Error('Cache unavailable'))
      open.onsuccess=()=>{
        const db=open.result
        clearTimeout(timer)
        if(expired)return db.close()
        try{
          const tx=db.transaction('snapshot',mode)
          const request=action(tx.objectStore('snapshot'))
          tx.oncomplete=()=>resolve(request?.result)
          tx.onabort=()=>reject(Error('Cache transaction cancelled'))
        }catch(error){reject(error)}
        finally{db.close()}
      }
    })
  }
  function supported(version){
    return !!(secure&&version?.cache_key)
  }
  function key(version){
    const bytes=Uint8Array.from(atob(version.cache_key),c=>c.charCodeAt(0))
    return crypto.subtle.importKey('raw',bytes,'AES-GCM',false,['encrypt','decrypt'])
  }
  function params(version,iv,slot,hash){
    const kind=slot==='manifest'?'manifest':slot==='header'?'header':'rows'
    const additionalData=encoder.encode(JSON.stringify([2,version.scope,kind,kind==='rows'?slot:'',hash]))
    return {name:'AES-GCM',iv,additionalData}
  }
  function fingerprint(version,slot){
    return slot==='header'?version.header:version.parts[slot]
  }
  // Give input and paint a turn between years. The crypto operations are
  // asynchronous, but turning a year's worth of JSON into objects is not.
  function background(){
    return window.scheduler?.postTask?scheduler.postTask(()=>{},{priority:'background'}):
      new Promise(resolve=>setTimeout(resolve,0))
  }
  async function decode(secret,version,record,slot,hash){
    const bytes=await crypto.subtle.decrypt(params(version,record.iv,slot,hash),secret,record.body)
    if(slot!=='manifest')await background()
    return JSON.parse(decoder.decode(bytes))
  }
  async function restore(version){
    const found=new Map(),ticket=generation
    // Keep the encrypted read until assembly succeeds: on a 409 recheck
    // each part against the replacement version before reusing it.
    const records=encrypted
    if(!records||disabled||!supported(version))return found
    try{
      const cached=new Map((await records).map(record=>[record.id,record]))
      const manifest=cached.get('manifest')
      if(!manifest)return found
      if(ticket!==generation)return found
      // Only opaque random IDs and ciphertext are stored outside the manifest.
      const saved={serial:manifest.serial,entries:new Map()}
      checkpoint=saved
      if(!manifest.body)return found
      const secret=await key(version)
      const index=await decode(secret,version,manifest,'manifest',manifest.serial)
      saved.scope=version.scope
      await Promise.all(index.entries.map(async ([slot,hash,id])=>{
        if(fingerprint(version,slot)!==hash)return
        try{
          const part=await decode(secret,version,cached.get(id),slot,hash)
          if(ticket!==generation)return
          found.set(slot,part)
          saved.entries.set(slot,{hash,id})
        }catch{} // Fetch just the unreadable year or header.
      }))
      if(found.size===index.entries.length)saved.revision=index.revision
    }catch{} // Unknown schema, owner change or unavailable storage.
    return ticket===generation?found:new Map()
  }

  // Group by booking year, never by the value date. Empty years are real parts.
  function split(rows,years){
    const groups=new Map(years.map(year=>[year,[]]))
    for(const row of rows){
      const bucket=groups.get(row.booking_date.slice(0,4))
      if(!bucket)throw Error('Unexpected booking year')
      bucket.push(row)
    }
    return groups
  }
  function headerOf(snapshot){
    const {scope,revision,loaded_years,rows,...header}=snapshot
    return header
  }
  async function save(ticket,version,snapshot){
    const stale=()=>ticket!==generation||snapshot.revision!==version.revision
    if(stale()||checkpoint?.scope===version.scope&&checkpoint.revision===version.revision)return
    const secret=await key(version)
    if(stale())return
    const previous=checkpoint
    // Another tab may already have saved this revision. Authenticate its
    // manifest against our fresh version before reusing the matching IDs.
    if(previous?.refresh){
      try{
        const index=await decode(secret,version,previous.refresh,'manifest',previous.serial)
        if(stale())return
        previous.entries=new Map(index.entries.map(([slot,hash,id])=>[slot,{hash,id}]))
        previous.scope=version.scope
        previous.revision=index.revision
        delete previous.refresh
        if(index.revision===version.revision)return
      }catch{if(stale())return}
    }
    const entries=new Map(),updates=[]
    const years=Object.keys(version.parts)
    let groups
    async function encode(id,slot,hash,value){
      if(slot!=='manifest')await background()
      if(stale())return
      const iv=crypto.getRandomValues(new Uint8Array(12))
      const body=await crypto.subtle.encrypt(params(version,iv,slot,hash),secret,encoder.encode(JSON.stringify(value)))
      return {id,iv,body}
    }
    for(const slot of ['header',...years]){
      const hash=fingerprint(version,slot)
      const prior=previous?.scope===version.scope?previous.entries.get(slot):null
      if(prior?.hash===hash){
        entries.set(slot,prior)
        continue
      }
      const id=crypto.randomUUID()
      const value=slot==='header'?headerOf(snapshot):(groups??=split(snapshot.rows,years)).get(slot)
      entries.set(slot,{hash,id})
      updates.push(encode(id,slot,hash,value))
    }
    const serial=crypto.randomUUID(),revision=version.revision
    const index={revision,entries:Array.from(entries,([slot,{hash,id}])=>[slot,hash,id])}
    const records=await Promise.all([...updates,encode('manifest','manifest',serial,index)])
    if(stale())return
    let committed=false
    try{await transaction('readwrite',store=>{
      const check=store.get('manifest')
      check.onsuccess=()=>{
        // Do not undo a clear or replace another tab's more recent commit.
        if(stale())return
        if(check.result?.serial!==previous?.serial){
          // A different tab won. Drop all old entry references; only a
          // subsequent online confirmation can authorize another attempt.
          if(!check.result?.body)disabled=true
          else checkpoint={serial:check.result.serial,entries:new Map(),refresh:check.result}
          return
        }
        const keep=new Set(Array.from(entries.values(),part=>part.id))
        const keys=store.getAllKeys()
        keys.onsuccess=()=>{
          if(stale())return
          inflight=serial
          for(const id of keys.result)if(!keep.has(id))store.delete(id)
          for(const record of records){
            if(record.id==='manifest')record.serial=serial
            store.put(record,record.id)
          }
          committed=true
        }
      }
    })}finally{if(inflight===serial)inflight=null}
    if(committed&&!disabled)checkpoint={scope:version.scope,serial,revision,entries}
  }
  function schedule(version,snapshot){
    encrypted=null
    invalidate()
    const ticket=generation
    if(disabled||!supported(version)||!version.parts||!version.header)return
    const persist=()=>{
      idle=null
      if(ticket===generation)writing=writing.then(()=>save(ticket,version,snapshot)).catch(()=>{})
    }
    idle=window.requestIdleCallback?{callback:true,id:requestIdleCallback(persist,{timeout:3000})}:
      {callback:false,id:setTimeout(persist,250)}
  }
  function erase(serials){
    // IndexedDB orders this after a save transaction that is still running.
    return transaction('readwrite',store=>{
      const check=store.get('manifest')
      check.onsuccess=()=>{
        if(serials&&!serials.includes(check.result?.serial))return
        store.clear()
        // Even a tab that started with an empty store must observe the clear.
        store.put({id:'manifest',serial:crypto.randomUUID()},'manifest')
      }
    })
  }
  async function clear(){
    discard()
    await erase()
  }
  const needsRefresh=()=>!!checkpoint?.refresh&&!disabled
  return {takeVersion,restore,split,headerOf,schedule,clear,supported,discard,invalidate,needsRefresh}
})()
async function clearBankCache(){
  await bankCache.clear()
}
