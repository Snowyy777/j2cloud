/* ─── J2 Cloud Client ──────────────────────────────────────────────────────── */
;(function(){
'use strict'

// ─── State ──────────────────────────────────────────────────────────────────
const S = {
  token: localStorage.getItem('j2c_token') || '',
  user: null,
  pathStack: [{name:'Inicio',path:''}],
  currentFiles: [],
  selectedIds: new Set(),
  sort: 'modified_at_desc',
  searchQuery: '',
  page: 1,
  totalPages: 1,
  moveType: 'move',
  moveTargetPath: '',
  moveIdStack: [],
  pendingRenameId: null,
  ctxFileId: null,
  ctxEl: null,
  apiBase: window.location.origin,
  _touchTimer: null,
  _touchTarget: null,
}

// ─── API ────────────────────────────────────────────────────────────────────
async function api(method, path, body) {
  const opts = {method, headers:{'Content-Type':'application/json'}}
  if(S.token) opts.headers['Authorization'] = 'Bearer '+S.token
  if(body !== undefined) opts.body = JSON.stringify(body)
  const r = await fetch(S.apiBase+path, opts)
  if(r.status===401){logout();throw new Error('unauthorized')}
  return r.json().catch(()=>({}))
}

// ─── Token persistence (mirrors server cookie) ──────────────────────────────
function setToken(t){S.token=t;localStorage.setItem('j2c_token',t||'')}

// ─── Init ───────────────────────────────────────────────────────────────────
async function init(){
  // Check stored session
  if(S.token){
    try{
      const u = await api('GET','/api/user/me')
      if(u&&u.id){S.user=u;showApp()}
    }catch(e){}
  }
  if(!S.token) showLogin()
  setupDragDrop()
  document.addEventListener('click',()=>hideCtx())
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){hideCtx();closeAllModals()}})
}

// ─── Auth screens ───────────────────────────────────────────────────────────
window.switchAuthTab = function(tab){
  document.querySelectorAll('.tab-btn').forEach(b=>b.classList.toggle('active',b.dataset.tab===tab))
  document.getElementById('loginForm').classList.toggle('hidden',tab!=='login')
  document.getElementById('registerForm').classList.toggle('hidden',tab!=='register')
  document.getElementById('loginError').textContent=''
  document.getElementById('regError').textContent=''
}

window.handleLogin = async function(e){
  e.preventDefault()
  const err=document.getElementById('loginError'),btn=document.getElementById('loginBtn')
  btn.disabled=true;btn.textContent='Entrando...'
  try{
    const r=await api('POST','/api/auth/login',{username:document.getElementById('loginUsername').value,password:document.getElementById('loginPassword').value})
    if(r.token){setToken(r.token);S.user=r.user;showApp()}
    else err.textContent=r.error||'Erro ao entrar'
  }catch(er){err.textContent='Erro de conexão'}
  btn.disabled=false;btn.textContent='Entrar'
}

window.handleRegister = async function(e){
  e.preventDefault()
  const err=document.getElementById('regError'),btn=document.getElementById('regBtn')
  const p1=document.getElementById('regPassword').value,p2=document.getElementById('regPassword2').value
  if(p1!==p2){err.textContent='Senhas não coincidem';return}
  btn.disabled=true;btn.textContent='Criando...'
  try{
    const r=await api('POST','/api/auth/register',{username:document.getElementById('regUsername').value,password:p1})
    if(r.token){setToken(r.token);S.user=r.user;showApp()}
    else err.textContent=r.error||'Erro ao criar conta'
  }catch(er){err.textContent='Erro de conexão'}
  btn.disabled=false;btn.textContent='Criar conta'
}

window.logout = async function(){
  try{if(S.token)await api('POST','/api/auth/logout')}catch(e){}
  setToken('');S.user=null;S.currentFiles=[];S.selectedIds.clear()
  showLogin()
}

function showLogin(){
  document.getElementById('loginScreen').classList.add('active')
  document.getElementById('appScreen').classList.remove('active')
}
function showApp(){
  document.getElementById('loginScreen').classList.remove('active')
  document.getElementById('appScreen').classList.add('active')
  renderDashboard()
  updateSettings()
}

// ─── Navigation ─────────────────────────────────────────────────────────────
window.navigatePage = function(page){
  document.querySelectorAll('.nav-item').forEach(n=>n.classList.toggle('active',n.dataset.page===page))
  switch(page){
    case 'dashboard':renderDashboard();break
    case 'files':resetNav();loadFiles();break
    case 'photos':resetNav();loadTypeFiles('image');break
    case 'videos':resetNav();loadTypeFiles('video');break
    case 'storage':renderStorage();break
  }
}
function resetNav(){
  document.querySelectorAll('.nav-item').forEach(n=>n.classList.remove('active'))
  document.querySelector('[data-page="files"]').classList.add('active')
}
window.navigateTo = function(idx){
  S.pathStack=S.pathStack.slice(0,idx+1)
  S.page=1;S.selectedIds.clear()
  loadFiles()
}
window.changeSort = function(v){S.sort=v;S.page=1;loadFiles()}

// ─── Render functions ───────────────────────────────────────────────────────
async function renderDashboard(){
  const c=document.getElementById('content')
  c.innerHTML='<div class="loading"><div class="spinner"></div></div>'
  const [files,info]=await Promise.all([api('GET','/api/files?page=1&per_page=10'),api('GET','/api/storage/info')])
  if(!files.files)files.files=[]
  c.innerHTML=`
    <div class="stats-grid">
      <div class="stat-card"><div class="stat-label">Arquivos</div><div class="stat-value">${files.total||0}</div></div>
      <div class="stat-card"><div class="stat-label">Usado</div><div class="stat-value">${fmtSize(info.used)}</div></div>
      <div class="stat-card"><div class="stat-label">Disponível</div><div class="stat-value">${fmtSize(info.free)}</div></div>
      <div class="stat-card"><div class="stat-label">Total</div><div class="stat-value">${fmtSize(info.total)}</div></div>
    </div>
    <h3 style="font-size:15px;margin-bottom:12px;color:var(--text2)">Arquivos recentes</h3>
    ${files.recent&&files.recent.length?`<div class="content-list">${files.recent.map(f=>renderRow(f)).join('')}</div>`
    :'<div class="empty-state"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg><p>Nenhum arquivo ainda</p></div>'}
  `
}

async function renderStorage(){
  const c=document.getElementById('content')
  c.innerHTML='<div class="loading"><div class="spinner"></div></div>'
  const info=await api('GET','/api/storage/info')
  if(!info)return
  const pct=info.total?Math.round(info.used/info.total*100):0
  c.innerHTML=`
    <h3 style="font-size:15px;margin-bottom:16px;color:var(--text2)">Armazenamento</h3>
    <div class="storage-bar-container">
      <div class="storage-bar"><div class="storage-bar-fill" style="width:${pct}%"></div></div>
      <div class="storage-details"><span>${fmtSize(info.used)} usado</span><span>${fmtSize(info.total)} total</span></div>
    </div>
    <div class="stats-grid" style="margin-top:20px">
      <div class="stat-card"><div class="stat-label">Espaço livre</div><div class="stat-value">${fmtSize(info.free)}</div></div>
      <div class="stat-card"><div class="stat-label">Percentual usado</div><div class="stat-value">${pct}%</div></div>
    </div>
    <h3 style="font-size:15px;margin:24px 0 12px;color:var(--text2)">Arquivos por tipo</h3>
    ${renderStorageTypes(info)}
  `
}
function renderStorageTypes(info){
  return '<div class="empty-state"><p>Dados detalhados por tipo em breve</p></div>'
}

// ─── File listing ───────────────────────────────────────────────────────────
async function loadFiles(forcePage){
  if(forcePage!==undefined)S.page=forcePage;else S.page=1
  const c=document.getElementById('content')
  c.innerHTML='<div class="loading"><div class="spinner"></div></div>'
  const params=new URLSearchParams({page:S.page,per_page:50,sort:S.sort.split('_')[0],dir:S.sort.split('_')[1]})
  if(S.searchQuery)params.set('search',S.searchQuery)
  if(S.pathStack.length>1)params.set('path',S.pathStack[S.pathStack.length-1].path)
  const data=await api('GET','/api/files?'+params.toString())
  S.currentFiles=data.files||[]
  S.totalPages=data.pages||1
  renderFiles(c,data)
  updateBreadcrumb()
}

async function loadTypeFiles(type){
  S.pathStack=[{name:'Todos',path:''}];S.page=1;S.selectedIds.clear()
  const c=document.getElementById('content')
  c.innerHTML='<div class="loading"><div class="spinner"></div></div>'
  const params=new URLSearchParams({page:1,per_page:50,sort:'uploaded_at',dir:'desc',type})
  if(S.searchQuery)params.set('search',S.searchQuery)
  const data=await api('GET','/api/files?'+params.toString())
  S.currentFiles=data.files||[]
  S.totalPages=data.pages||1
  renderFiles(c,data)
  updateBreadcrumb()
}

function renderFiles(container,data){
  const isGrid=window.innerWidth>500
  if(!S.currentFiles.length&&!S.searchQuery){
    container.innerHTML=`<div class="empty-state"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg><p>Pasta vazia</p></div>`
    renderPagination(container,data)
    return
  }
  const items=S.currentFiles.map(f=>isGrid?renderCard(f):renderRow(f)).join('')
  container.innerHTML=`${items}`
  storeFileRefs()
  renderPagination(container,data)
}

const DL_BTN='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12.01" y2="3"/></svg>'

function renderCard(f){
  const icon=getIcon(f)
  const checked=S.selectedIds.has(String(f.id))?'selected':''
  const j=jsonAttr(f)
  const downBtn=f.is_folder?'':`<button class="act-btn" onclick="event.stopPropagation();window.location.href=S.apiBase+'/api/download/'+${f.id}+'?token='+encodeURIComponent(S.token)">${DL_BTN}</button>`
  return `<div class="file-card ${checked}" onclick="handleClick(event,${j},this)">${icon}<div class="file-name">${escHtml(f.name)}</div><div class="file-size">${f.is_folder?'Pasta':fmtSize(f.size)}</div>${downBtn}</div>`
}
function storeFileRefs(){
  document.querySelectorAll('.file-card,.file-row').forEach(function(el,i){
    if(S.currentFiles[i])el.__ctxFile=S.currentFiles[i]
  })
}

function renderRow(f){
  const icon=getIcon(f)
  const checked=S.selectedIds.has(String(f.id))?'selected':''
  const j=jsonAttr(f)
  const downBtn=f.is_folder?'':`<button class="act-btn act-btn-sm" onclick="event.stopPropagation();window.location.href=S.apiBase+'/api/download/'+${f.id}+'?token='+encodeURIComponent(S.token)">${DL_BTN}</button>`
  return `<div class="file-row ${checked}" onclick="handleClick(event,${j},this)">${icon}<div class="row-info"><div class="row-name">${escHtml(f.name)}</div><div class="row-meta">${f.is_folder?'Pasta':fmtSize(f.size)+' · '+formatDate(f.modified_at||f.uploaded_at)}</div></div>${downBtn}</div>`
}

function jsonAttr(val){return JSON.stringify(val).replace(/'/g,"\'")}

function getIcon(f){
  if(f.is_folder)return `<div class="file-icon" style="background:rgba(79,142,247,.15)"><svg width="40" height="40" viewBox="0 0 24 24" fill="#4f8ef7" stroke="none"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg></div>`
  const t=f.type||'file'
  const color={image:'#e74c3c',video:'#9b59b6',document:'#3498db',apk:'#2ecc71',archive:'#e67e22'}[t]||'#4f8ef7'
  const svg={image:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-5-5L5 21"/></svg>',video:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>',document:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',apk:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="5" y="2" width="14" height="20" rx="2"/><line x1="12" y1="18" x2="12.01" y2="18"/></svg>',archive:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 8v13H3V8"/><path d="M1 3h22v5H1z"/><path d="M10 12h4"/></svg>'}[t]||''
  return `<div class="file-icon" style="background:rgba(${hexToRgb(color)},.15);color:${color}">${svg}</div>`
}
function hexToRgb(hex){
  const r=parseInt(hex.slice(1,3),16),g=parseInt(hex.slice(3,5),16),b=parseInt(hex.slice(5,7),16)
  return `${r},${g},${b}`
}
function escHtml(s){const d=document.createElement('div');d.textContent=s;return d.innerHTML}
function fmtSize(b){if(!b)return'0 B';if(b<1024)return b+' B';if(b<1024**2)return(b/1024).toFixed(1)+' KB';if(b<1024**3)return(b/1024**2).toFixed(1)+' MB';return(b/1024**3).toFixed(2)+' GB'}
function formatDate(d){if(!d)return'';try{return new Date(d).toLocaleDateString('pt-BR',{day:'2-digit',month:'short',year:'numeric'})}catch(e){return String(d).slice(0,10)}}
function renderPagination(container,data){
  if(!data||data.pages<=1)return
  const pg=document.createElement('div');pg.className='pagination'
  pg.innerHTML=`<button ${data.page<=1?'disabled':''} onclick="loadFiles(${data.page-1})">Anterior</button><span>Pág ${data.page} de ${data.pages}</span><button ${data.page>=data.pages?'disabled':''} onclick="loadFiles(${data.page+1})">Próximo</button>`
  container.appendChild(pg)
}
function updateBreadcrumb(){
  const bc=document.getElementById('breadcrumb')
  bc.innerHTML=S.pathStack.map((p,i)=>i<S.pathStack.length-1?`<button class="bc-item" onclick="navigateTo(${i})">${escHtml(p.name)}</button><span class="bc-sep">›</span>`:`<button class="bc-item" style="color:var(--text);font-weight:600">${escHtml(p.name)}</button>`).join('')
}

// ─── Click & selection ──────────────────────────────────────────────────────
window.handleClick = function(ev,f,el){
  if(ev.detail===2||f.is_folder){openFolder(f);return}
  // toggle selection
  if(ev.ctrlKey||ev.metaKey){
    if(S.selectedIds.has(String(f.id)))S.selectedIds.delete(String(f.id));else S.selectedIds.add(String(f.id))
    el.classList.toggle('selected')
  }else if(S.selectedIds.size>0){
    S.selectedIds.clear();document.querySelectorAll('.selected').forEach(e=>e.classList.remove('selected'));S.selectedIds.add(String(f.id));el.classList.add('selected');showSelBar()
  }else{openFile(f)}
}
window.openFolder = function(f){
  const last=S.pathStack[S.pathStack.length-1]
  const newPath=f.path?f.path+'/'+f.name:last.path+'/'+f.name
  S.pathStack.push({name:f.name,path:newPath})
  S.page=1;S.selectedIds.clear()
  loadFiles()
}
window.openFile = function(f){
  if(f.type==='image'){viewImage(f)}
  else if(f.type==='video'){viewVideo(f)}
  else{downloadFile(f)}
}
function downloadFile(f){
  const w=window.open()
  w.location.href=S.apiBase+'/api/download/'+f.id+'?token='+encodeURIComponent(S.token)
}
function viewImage(f){
  document.getElementById('viewerImage').src=S.apiBase+'/api/media/'+f.id+'?token='+encodeURIComponent(S.token)
  document.getElementById('imageModal').classList.remove('hidden')
}
function viewVideo(f){
  const v=document.getElementById('viewerVideo')
  v.src=S.apiBase+'/api/media/'+f.id+'?token='+encodeURIComponent(S.token)
  document.getElementById('videoModal').classList.remove('hidden')
}

// ─── Context menu ───────────────────────────────────────────────────────────
window.showCtx = function(ev,f){
  ev.preventDefault();ev.stopPropagation()
  hideCtx()
  S.ctxFileId=f.id;S.ctxEl=ev.currentTarget
  const el=S.ctxEl||ev.currentTarget
  const rect=el?el.getBoundingClientRect():{left:0,top:0}
  const x=ev.touches?ev.touches[0].clientX:(ev.clientX||rect.left+rect.width/2)
  const y=ev.touches?ev.touches[0].clientY:(ev.clientY||rect.top+rect.height/2)
  const m=document.getElementById('contextMenu')
  m.classList.remove('hidden')
  m.style.left=Math.min(x,window.innerWidth-200)+'px'
  m.style.top=Math.min(y,window.innerHeight-250)+'px'
}
window.hideCtx=function(){document.getElementById('contextMenu').classList.add('hidden')}

// ─── Touch long-press for mobile context menu ──────────────────────────────
document.addEventListener('touchstart',function(ev){
  const el=ev.target.closest('.file-card,.file-row')
  if(!el)return
  clearTimeout(S._touchTimer)
  S._touchTarget=el
  S._touchTimer=setTimeout(function(){
    if(!S._touchTarget)return
    const f=S._touchTarget.__ctxFile
    if(f)showCtx({preventDefault:function(){},stopPropagation:function(){},currentTarget:S._touchTarget,target:S._touchTarget},f)
    S._touchTarget=null
  },600)
},{passive:true})

document.addEventListener('touchend',function(){clearTimeout(S._touchTimer);S._touchTarget=null},{passive:true})
document.addEventListener('touchmove',function(){clearTimeout(S._touchTimer);S._touchTarget=null},{passive:true})
window.ctxAction = function(action){
  hideCtx()
  const f=S.currentFiles.find(x=>x.id===S.ctxFileId)
  if(!f)return
  switch(action){
    case 'open':openFolder(f);break
    case 'download':downloadFile(f);break
    case 'rename':showRenameModal(f);break
    case 'move':startMoveCopy(f,'move');break
    case 'copy':startMoveCopy(f,'copy');break
    case 'delete':deleteFiles([f.id]);break
  }
}

// ─── Rename ─────────────────────────────────────────────────────────────────
function showRenameModal(f){
  S.pendingRenameId=f.id
  document.getElementById('renameInput').value=f.name
  document.getElementById('renameModal').classList.remove('hidden')
  setTimeout(()=>document.getElementById('renameInput').select(),100)
}
window.saveRename = async function(ev){
  ev.preventDefault()
  const newName=document.getElementById('renameInput').value.trim()
  if(!newName)return
  const id=S.pendingRenameId
  closeModal('renameModal')
  await api('PUT','/api/files/rename/'+id,{name:newName})
  showToast('Nome atualizado','success');loadFiles()
}

// ─── Delete ─────────────────────────────────────────────────────────────────
async function deleteFiles(ids){
  if(!confirm('Excluir '+ids.length+' item(ns)?'))return
  await api('DELETE','/api/files/delete/'+ids.join(','))
  S.selectedIds.clear();hideSelBar();showCtx()
  showToast(ids.length+' arquivo(s) excluído(s)','success')
  loadFiles()
}

// ─── Move / Copy ─────────────────────────────────────────────────────────────
function startMoveCopy(f,type){
  S.moveType=type
  S.moveTargetPath=S.pathStack[S.pathStack.length-1].path
  S.moveIdStack=[String(f.id)]
  document.getElementById('moveTitle').textContent=type==='move'?'Mover para':'Copiar para'
  document.getElementById('moveModal').classList.remove('hidden')
  browseMoveTargets(0)
}
window.browseMoveTargets = async function(idx){
  S.moveIdStack=S.moveIdStack.slice(0,idx+1)
  const bc=document.getElementById('moveBreadcrumb')
  bc.innerHTML=S.moveIdStack.map((_,i)=>i<S.moveIdStack.length-1?`<button class="bc-item" onclick="browseMoveTargets(${i})">${i===0?'Início':S.pathStack[i]?.name||'..'}</button><span class="bc-sep">›</span>`:`<button class="bc-item" style="color:var(--text);font-weight:600">${i===0?'Início':S.pathStack[i]?.name||'..'}</button>`).join('')
  const targetPath=S.moveIdStack[idx]||''
  const data=await api('GET','/api/files?path='+encodeURIComponent(targetPath)+'&per_page=100')
  const cont=document.getElementById('moveTargets')
  cont.innerHTML=(data.files||[]).filter(f=>f.is_folder).map(f=>
    `<div class="file-card" onclick="browseMoveTargets(${idx+1})"><div class="file-icon" style="background:rgba(79,142,247,.15)"><svg width="40" height="40" viewBox="0 0 24 24" fill="#4f8ef7" stroke="none"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg></div><div class="file-name">${escHtml(f.name)}</div></div>`
  ).join('')||'<div class="empty-state"><p>Vazio</p></div>'
}
window.confirmMove = async function(){
  const targetIdx=S.moveIdStack.length-1
  const targetPath=S.moveIdStack[targetIdx]===0?'':(S.moveIdStack[targetIdx]||S.pathStack[S.pathStack.length-1].path)
  await api('POST',`/api/files/${S.moveType}`,{ids:S.moveIdStack.filter(id=>!isNaN(Number(id))).join(','),target_path:targetPath})
  closeModal('moveModal');showCtx();loadFiles()
  showToast(S.moveType==='move'?'Movido':'Copiado','success')
}

// ─── Folder creation ─────────────────────────────────────────────────────────
window.createFolderPrompt = function(){
  document.getElementById('folderNameInput').value=''
  document.getElementById('folderModal').classList.remove('hidden')
  setTimeout(()=>document.getElementById('folderNameInput').focus(),100)
}
window.createFolder = async function(ev){
  ev.preventDefault()
  const name=document.getElementById('folderNameInput').value.trim()
  if(!name)return
  const parentPath=S.pathStack[S.pathStack.length-1].path
  await api('POST','/api/folder/create',{name,parent_path:parentPath})
  closeModal('folderModal');showToast('Pasta criada','success');loadFiles()
}

// ─── Upload ──────────────────────────────────────────────────────────────────
window.showUploadModal = function(){
  document.getElementById('uploadQueue').innerHTML=''
  document.getElementById('fileInput').value=''
  document.getElementById('uploadModal').classList.remove('hidden')
}
window.handleFileSelect = async function(files){
  if(!files.length)return
  const q=document.getElementById('uploadQueue')
  for(const file of files){
    const id='up_'+Math.random().toString(36).slice(2)
    const item=document.createElement('div');item.className='upload-item';item.id=id
    item.innerHTML=`<div class="ui-name">${escHtml(file.name)}</div><div class="ui-progress"><div class="ui-bar"></div></div><div class="ui-pct">0%</div>`
    q.appendChild(item)
    uploadOne(id,file)
  }
}
async function uploadOne(uid,file){
  const bar=document.querySelector('#'+uid+' .ui-bar')
  const pct=document.querySelector('#'+uid+' .pct')
  const form=new FormData()
  const parentPath=S.pathStack[S.pathStack.length-1].path
  form.append('file',file)
  form.append('path',parentPath)
  const xhr=new XMLHttpRequest()
  xhr.open('POST',S.apiBase+'/api/files/upload')
  if(S.token)xhr.setRequestHeader('Authorization','Bearer '+S.token)
  xhr.upload.onprogress=e=>{if(e.lengthComputable){const p=Math.round(e.loaded/e.total*100);bar.style.width=p+'%';pct.textContent=p+'%'}}
  xhr.onload=function(){
    if(xhr.status>=200&&xhr.status<300){bar.style.background='var(--success)';pct.textContent='✓';setTimeout(()=>document.getElementById(uid)?.remove(),1500)}
    else showToast('Falha no upload: '+file.name,'error')
  }
  xhr.onerror=function(){showToast('Erro de conexão','error')}
  xhr.send(form)
}
function setupDragDrop(){
  const zone=document.getElementById('uploadZone')
  if(!zone)return
  zone.addEventListener('dragover',e=>{e.preventDefault();zone.classList.add('dragover')})
  zone.addEventListener('dragleave',()=>zone.classList.remove('dragover'))
  zone.addEventListener('drop',e=>{e.preventDefault();zone.classList.remove('dragover');handleFileSelect(e.dataTransfer.files)})
}

// ─── Modals ──────────────────────────────────────────────────────────────────
window.closeModal = function(id){document.getElementById(id)?.classList.add('hidden')}
window.closeAllModals=function(){document.querySelectorAll('.modal').forEach(m=>m.classList.add('hidden'))}

// ─── Search ──────────────────────────────────────────────────────────────────
window.toggleSearch=function(){
  const sb=document.getElementById('searchBar')
  sb.classList.toggle('hidden')
  if(!sb.classList.contains('hidden'))document.getElementById('searchInput').focus()
}
window.handleSearch=function(q){
  S.searchQuery=q;S.page=1
  clearTimeout(window._srchTimer);window._srchTimer=setTimeout(loadFiles,400)
}

// ─── Settings ────────────────────────────────────────────────────────────────
window.showSettings=function(){document.getElementById('settingsPanel').classList.remove('hidden')}
window.hideSettings=function(){document.getElementById('settingsPanel').classList.add('hidden')}
async function updateSettings(){
  document.getElementById('settingsUsername').textContent=S.user?.username||'-'
  document.getElementById('serverAddr').textContent=window.location.host||'localhost:8080'
  try{const r=await api('GET','/api/sessions/count');if(r&&r.count!==undefined)document.getElementById('sessionCount').textContent=r.count}catch(e){}
}
window.killAllSessions=async function(){
  if(!confirm('Encerrar todas as sessões? Você será desconectado.'))return
  await api('POST','/api/sessions/kill-all')
  showToast('Todas as sessões encerradas','success');logout()
}
window.changePassword=function(){document.getElementById('passModal').classList.remove('hidden')}
window.savePassword=async function(ev){
  ev.preventDefault()
  const cur=document.getElementById('currentPass').value
  const np=document.getElementById('newPass').value
  const np2=document.getElementById('newPass2').value
  if(np!==np2){document.getElementById('passError').textContent='Senhas não coincidem';return}
  const errEl=document.getElementById('passError')
  try{
    const r=await api('POST','/api/auth/change-password',{current_password:cur,new_password:np})
    if(r.ok){errEl.textContent='';closeModal('passModal');showToast('Senha atualizada','success')}
    else errEl.textContent=r.error||'Erro ao alterar senha'
  }catch(e){errEl.textContent='Erro de conexão'}
}

// ─── Toast ───────────────────────────────────────────────────────────────────
function showToast(msg,type=''){
  const t=document.getElementById('toast')
  t.textContent=msg;t.className='toast '+(type||'')
  t.classList.remove('hidden')
  setTimeout(()=>t.classList.add('hidden'),3000)
}

// ─── Selection bar ───────────────────────────────────────────────────────────
function showSelBar(){
  let bar=document.getElementById('selectionBar')
  if(!bar){bar=document.createElement('div');bar.id='selectionBar';bar.className='selection-bar';document.getElementById('content').prepend(bar)}
  bar.innerHTML=`<span class="sel-count">${S.selectedIds.size} selecionado(s)</span><button class="btn-secondary" onclick="downloadSelected()">Baixar</button><button class="btn-secondary" onclick="deleteSelected()">Excluir</button><button class="btn-secondary" onclick="clearSelection()">Cancelar</button>`
}
function hideSelBar(){const b=document.getElementById('selectionBar');if(b)b.remove();S.selectedIds.clear();document.querySelectorAll('.selected').forEach(e=>e.classList.remove('selected'))}
window.clearSelection=hideSelBar
window.downloadSelected=async function(){
  const ids=[...S.selectedIds]
  let skipped=0
  for(const id of ids){
    const f=S.currentFiles.find(x=>x.id==id)
    if(f)downloadFile(f);else skipped++
  }
  clearSelection()
  if(skipped)showToast(skipped+' arquivo(s) não encontrado(s)','error')
}
window.deleteSelected=function(){deleteFiles([...S.selectedIds])}

// ─── Start ───────────────────────────────────────────────────────────────────
init()
})()
