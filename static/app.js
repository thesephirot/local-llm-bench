// LLM Benchmark Dashboard
let presets={},running=false,sortCol='created_at',sortDir='desc',allResults=[],chartInstances={},allChainConfigs=[],compareSelected=[],chainSelected=new Set(),chainCfgSelected=[];
let presetSteps=[];  // steps editor state
let evalSuites=[],evalCaps=null,evalTasks=[],evalRuns=[],evalTaskSteps=[''],evalRadar=null,evalRunning=false;
let evalProgressTasks=[],evalProgressLog=[],evalProgressMeta='',evalProgressFinished=false,evalProgressDetailsOpen=false;
let evalResultById={},evalDetailRunId='',evalTrendChart=null,evalTrends=[];
const $=s=>document.getElementById(s);
const esc=s=>{const d=document.createElement('div');d.textContent=s;return d.innerHTML};
const fmt=d=>d?new Date(d).toLocaleString():'—';
const fmtMs=v=>v!=null?v.toFixed(0)+' ms':'—';
const fmtSec=v=>v!=null?(v/1000).toFixed(2)+' s':'—';
const fmtNum=v=>v!=null&&v!==''?Number(v).toLocaleString():'—';
const fmtDec=(v,d=1)=>v!=null?v.toFixed(d):'—';
const api=(p,o={})=>fetch(p,{headers:{'Content-Type':'application/json'},...o}).then(async r=>{if(!r.ok)throw new Error(r.status+': '+await r.text());return r.json()});

(async()=>{await loadPresets();await loadEndpoints();await loadChainConfigs();checkReady();switchTab('dashboard');})();

// Live chain status bar — polls the backend so progress is visible even
// after a page reload mid-chain (execution is server-side).
async function pollChainStatus(){
  const bar=$('chainStatusBar');if(!bar)return;
  try{
    const chains=await api('/api/chain-status');
    if(!chains.length){bar.classList.add('hidden');bar.classList.remove('flex');return}
    const c=chains[0];
    if(c.state==='interrupted'){
      const at=c.current_step_index!=null?`step ${c.current_step_index+1}/${c.total_steps}: ${c.current_model}`:'unknown step';
      bar.innerHTML=`<span>⚠️</span><span>Chain interrupted (server restarted?) — stopped at ${esc(at)} · ${c.steps_done} done · results so far are in History</span><button onclick="dismissChain('${esc(c.chain_id)}')" class="ml-auto text-purple-300 hover:text-white border border-purple-700 hover:border-purple-500 rounded px-2 py-0.5">✕ Dismiss</button>`;
    }else{
      const cur=c.current_step_index!=null?`step ${c.current_step_index+1}/${c.total_steps}: ${c.current_model}`:'starting…';
      bar.innerHTML=`<span class="inline-block w-3 h-3 border-2 border-purple-400 border-t-transparent rounded-full animate-spin shrink-0"></span><span>Chain running — ${esc(cur)} · ${c.steps_done} done · started ${esc((c.started_at||'').slice(11,19))}</span><button onclick="cancelChain('${esc(c.chain_id)}')" class="ml-auto text-purple-300 hover:text-white border border-purple-700 hover:border-purple-500 rounded px-2 py-0.5">✕ Cancel</button>`;
    }
    bar.classList.remove('hidden');bar.classList.add('flex');
  }catch(e){}
}
setInterval(pollChainStatus,5000);pollChainStatus();

async function cancelChain(id){
  if(!confirm('Cancel the running chain immediately? The current step is aborted (partial result discarded) and remaining steps are skipped.'))return;
  try{await api(`/api/chains/${id}/cancel`,{method:'POST'})}catch(e){alert(e.message)}
  pollChainStatus();
}

async function dismissChain(id){
  if(!confirm('Dismiss this interrupted chain? The chain record is deleted; the benchmark results stay in History.'))return;
  try{await api(`/api/chains/${id}`,{method:'DELETE'})}catch(e){alert(e.message)}
  pollChainStatus();
}

function switchTab(n){
  document.querySelectorAll('.tab-panel').forEach(p=>p.classList.add('hidden'));
  document.querySelectorAll('[id^="tab-"]').forEach(t=>{t.classList.remove('tab-active');t.classList.add('tab-inactive')});
  const p=$('panel-'+n),t=$('tab-'+n);
  if(p)p.classList.remove('hidden');if(t){t.classList.remove('tab-inactive');t.classList.add('tab-active')}
  document.querySelectorAll('.sidebar-nav').forEach(b=>{const m=b.dataset.tab===n;b.classList.toggle('text-gray-200',m);b.classList.toggle('bg-surface-300',m);b.classList.toggle('text-gray-400',!m)});
  if(n==='dashboard')loadDashboard();if(n==='history')loadHistory();if(n==='compare')loadCompare();if(n==='charts')loadCharts();if(n==='quality')loadQuality();
}
function closeModal(id){$(id).classList.add('hidden')}

// Presets CRUD
async function loadPresets(){
  presets=await api('/api/presets');
  const list=$('presetList'),sel=$('selPreset');list.innerHTML='';sel.innerHTML='<option value="">— preset —</option>';
  for(const[k,p]of Object.entries(presets)){
    const stepBadge=(p.steps&&p.steps.length>1)?`<span class="text-[9px] text-gray-600 ml-1">· ${p.steps.length} steps</span>`:'';
    const btn=document.createElement('button');btn.className='w-full text-left px-3 py-1.5 rounded-lg text-sm hover:bg-surface-300 transition-colors preset-btn group relative';
    btn.dataset.key=k;btn.innerHTML=`<div class="font-medium text-xs truncate">${p.name}${stepBadge}</div><div class="text-[10px] text-gray-500 truncate">${p.description}</div><span class="hidden group-hover:flex absolute right-1 top-1 gap-0.5"><button onclick="event.stopPropagation();editPreset('${p.id}','${k}')" class="text-gray-500 hover:text-gray-300 text-[10px] px-1">✏️</button><button onclick="event.stopPropagation();removePreset('${p.id}')" class="text-red-500 hover:text-red-400 text-[10px] px-1">✕</button></span>`;
    btn.onclick=()=>selectPreset(k);list.appendChild(btn);
    const opt=document.createElement('option');opt.value=k;opt.textContent=p.name;sel.appendChild(opt);
  }
  sel.onchange=()=>selectPreset(sel.value);populateChainConfigPresets();
}
function selectPreset(key){
  Object.keys(presets).forEach(k=>{const b=document.querySelector(`.preset-btn[data-key="${k}"]`);if(b){b.classList.toggle('bg-surface-300',k===key);b.classList.toggle('ring-1',k===key);b.classList.toggle('ring-cyan-500',k===key)}});
  $('selPreset').value=key;checkReady();
}
function showPresetModal(){$('presetModal').classList.remove('hidden');$('presetModalTitle').textContent='Add Preset';$('presetId').value='';$('presetKey').value='';$('presetName').value='';$('presetDesc').value='';$('presetKey').disabled=false;presetSteps=[''];renderPresetSteps()}
function editPreset(id,key){const p=presets[key];if(!p)return;$('presetModal').classList.remove('hidden');$('presetModalTitle').textContent='Edit Preset';$('presetId').value=id;$('presetKey').value=key;$('presetName').value=p.name;$('presetDesc').value=p.description;$('presetKey').disabled=true;presetSteps=(p.steps&&p.steps.length)?[...p.steps]:[p.prompt||''];renderPresetSteps()}

// Steps editor
function renderPresetSteps(){
  const el=$('presetStepsList');if(!el)return;
  el.innerHTML=presetSteps.map((s,i)=>{
    const canUp=i>0;const canDown=i<presetSteps.length-1;
    const canDel=presetSteps.length>1;
    return`<div class="flex items-start gap-2">
      <span class="text-xs text-gray-500 mt-2 w-4 shrink-0">${i+1}.</span>
      <textarea class="preset-step-input flex-1 bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500" rows="2" oninput="presetSteps[${i}]=this.value">${esc(s)}</textarea>
      <div class="flex flex-col gap-0.5 shrink-0 mt-1">
        <button ${canUp?'':'disabled class="opacity-30"'} onclick="movePresetStep(${i},-1)" class="text-gray-500 hover:text-gray-300 text-[10px] px-1">↑</button>
        <button ${canDown?'':'disabled class="opacity-30"'} onclick="movePresetStep(${i},1)" class="text-gray-500 hover:text-gray-300 text-[10px] px-1">↓</button>
        <button ${canDel?'':'disabled class="opacity-30"'} onclick="removePresetStep(${i})" class="text-red-500 hover:text-red-400 text-[10px] px-1">✕</button>
      </div>
    </div>`;
  }).join('');
}
function addPresetStep(t=''){presetSteps.push(t);renderPresetSteps()}
function removePresetStep(i){presetSteps.splice(i,1);renderPresetSteps()}
function movePresetStep(i,d){const j=i+d;if(j<0||j>=presetSteps.length)return;[presetSteps[i],presetSteps[j]]=[presetSteps[j],presetSteps[i]];renderPresetSteps()}
async function savePreset(){const id=$('presetId').value;const steps=[...document.querySelectorAll('.preset-step-input')].map(t=>t.value.trim()).filter(Boolean);if(!steps.length){alert('At least one step is required');return}const body={key:$('presetKey').value,name:$('presetName').value,prompt:steps[0],description:$('presetDesc').value,steps};if(id){body.id=id;await api('/api/presets/'+id,{method:'PUT',body:JSON.stringify(body)})}else await api('/api/presets',{method:'POST',body:JSON.stringify(body)});closeModal('presetModal');await loadPresets();checkReady()}
async function removePreset(id){if(!confirm('Delete preset?'))return;await api('/api/presets/'+id,{method:'DELETE'});await loadPresets()}

// Endpoints
async function loadEndpoints(){
  const eps=await api('/api/endpoints'),list=$('endpointList'),sel=$('selEndpoint');list.innerHTML='';sel.innerHTML='<option value="">— endpoint —</option>';
  for(const ep of eps){
    const div=document.createElement('div');div.className='group flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm hover:bg-surface-300 cursor-pointer';
    div.innerHTML=`<span class="flex-1 truncate" onclick="selEndpoint('${ep.id}')">${esc(ep.name)}</span>${ep.is_judge?'<span class="text-[9px] text-purple-400 shrink-0">judge</span>':''}<button onclick="editEndpoint('${ep.id}')" class="hidden group-hover:inline text-gray-500 hover:text-gray-300 text-xs">✏️</button><button onclick="removeEndpoint('${ep.id}')" class="hidden group-hover:inline text-red-500 hover:text-red-400 text-xs">🗑️</button>`;
    list.appendChild(div);const opt=document.createElement('option');opt.value=ep.id;opt.textContent=ep.name;sel.appendChild(opt);
  }
  populateChainConfigEndpoints();checkReady();
}
function selEndpoint(id){$('selEndpoint').value=id;onEndpointChange()}
function onEndpointChange(){$('selModel').innerHTML='<option value="">— model —</option>';loadModels();checkReady()}
function showEndpointModal(){$('endpointModal').classList.remove('hidden');$('modalTitle').textContent='Add Endpoint';$('epId').value='';$('epName').value='';$('epUrl').value='';$('epKey').value='';$('epHeaders').value='{}';$('epIsJudge').checked=false}
async function saveEndpoint(){const id=$('epId').value,body={name:$('epName').value,base_url:$('epUrl').value,api_key:$('epKey').value,extra_headers:$('epHeaders').value,is_judge:$('epIsJudge').checked};if(id){body.id=id;await api('/api/endpoints/'+id,{method:'PUT',body:JSON.stringify(body)})}else await api('/api/endpoints',{method:'POST',body:JSON.stringify(body)});closeModal('endpointModal');await loadEndpoints();checkReady()}
async function editEndpoint(id){const ep=(await api('/api/endpoints')).find(e=>e.id===id);if(!ep)return;$('epId').value=ep.id;$('epName').value=ep.name;$('epUrl').value=ep.base_url;$('epKey').value=ep.api_key;$('epHeaders').value=ep.extra_headers;$('epIsJudge').checked=!!ep.is_judge;$('endpointModal').classList.remove('hidden');$('modalTitle').textContent='Edit Endpoint'}
async function removeEndpoint(id){if(!confirm('Delete endpoint?'))return;await api('/api/endpoints/'+id,{method:'DELETE'});await loadEndpoints()}
async function loadModels(){const epId=$('selEndpoint').value,sel=$('selModel');sel.innerHTML='<option value="">— loading… —</option>';try{const models=await api('/api/models?endpoint_id='+epId);sel.innerHTML='<option value="">— model —</option>';models.forEach(m=>{const o=document.createElement('option');o.value=m.id;o.textContent=m.id;sel.appendChild(o)})}catch(e){sel.innerHTML=`<option value="">⚠ ${esc(e.message)}</option>`}sel.onchange=checkReady;checkReady()}
function checkReady(){const ep=$('selEndpoint')?.value||'',md=$('selModel')?.value||'',ps=$('selPreset')?.value||'',btn=$('btnRun');if(btn)btn.disabled=!(ep&&md&&ps)||running}

// Chain Configs
async function loadChainConfigs(){
  allChainConfigs=await api('/api/chain-configs');const list=$('chainConfigList');list.innerHTML='';
  if(!allChainConfigs.length){list.innerHTML='<p class="text-[10px] text-gray-600 px-3">No configs</p>';renderChainConfigList();return}
  for(const cfg of allChainConfigs){
    const div=document.createElement('div');div.className='group flex items-center gap-2 px-2 py-1 rounded text-xs hover:bg-surface-300 cursor-pointer';
    div.innerHTML=`<span class="flex-1 truncate" onclick="loadChainConfig('${cfg.id}')" title="${esc((cfg.models||[]).join(', '))}">${esc(cfg.name)}</span><span class="text-[9px] text-gray-600 truncate max-w-[80px]">×${(cfg.models||[]).length}</span><button onclick="editChainConfig('${cfg.id}')" class="hidden group-hover:inline text-gray-500 hover:text-gray-300 text-[10px]">✏️</button><button onclick="removeChainConfig('${cfg.id}')" class="hidden group-hover:inline text-red-500 hover:text-red-400 text-[10px]">✕</button>`;
    list.appendChild(div);
  }
  renderChainConfigList();
}
function showChainConfigModal(){$('chainConfigModal').classList.remove('hidden');$('chainConfigModalTitle').textContent='Add Chain Config';$('chainCfgId').value='';$('chainCfgName').value='';chainCfgSelected=[];$('chainCfgModelList').innerHTML='<p class="text-gray-600 text-xs">— pick endpoint first —</p>';$('chainCfgMaxTokens').value='2048';$('chainCfgTemp').value='0.7';$('chainCfgNotes').value='';populateChainConfigEndpoints();populateChainConfigPresets()}
async function loadChainCfgModels(){
  const epId=$('chainCfgEndpoint').value,el=$('chainCfgModelList');
  if(!epId){el.innerHTML='<p class="text-gray-600 text-xs">— pick endpoint first —</p>';return}
  el.innerHTML='<p class="text-gray-600 text-xs">— loading… —</p>';
  let models=[];
  try{models=await api('/api/models?endpoint_id='+encodeURIComponent(epId))}
  catch(e){el.innerHTML=`<p class="text-red-400 text-xs">⚠ ${esc(e.message)}</p>`;return}
  // keep saved models the endpoint no longer lists, so they stay editable
  const ids=models.map(m=>m.id);
  chainCfgSelected.filter(m=>!ids.includes(m)).forEach(m=>models.push({id:m}));
  el.innerHTML=models.map(m=>{
    const checked=chainCfgSelected.includes(m.id)?'checked':'';
    return`<label class="flex items-center gap-1.5 cursor-pointer hover:text-gray-200 text-xs"><input type="checkbox" data-model="${esc(m.id)}" ${checked} onchange="toggleChainCfgModel(this)" class="rounded bg-surface border-surface-400 text-cyan-500 focus:ring-cyan-500 w-3 h-3"><span class="flex-1 truncate">${esc(m.id)}</span></label>`;
  }).join('')||'<p class="text-gray-600 text-xs">— no models on this endpoint —</p>';
}
function toggleChainCfgModel(cb){
  const m=cb.dataset.model;
  if(cb.checked){if(!chainCfgSelected.includes(m))chainCfgSelected.push(m)}
  else chainCfgSelected=chainCfgSelected.filter(x=>x!==m);
}
async function editChainConfig(id){const cfg=allChainConfigs.find(c=>c.id===id);if(!cfg)return;$('chainConfigModal').classList.remove('hidden');$('chainConfigModalTitle').textContent='Edit Chain Config';$('chainCfgId').value=id;$('chainCfgName').value=cfg.name;$('chainCfgMaxTokens').value=cfg.max_tokens;$('chainCfgTemp').value=cfg.temperature;$('chainCfgNotes').value=cfg.notes||'';populateChainConfigEndpoints();populateChainConfigPresets();$('chainCfgEndpoint').value=cfg.endpoint_id;$('chainCfgPreset').value=cfg.preset_key;chainCfgSelected=[...(cfg.models||[])];await loadChainCfgModels()}
async function saveChainConfig(){const id=$('chainCfgId').value,body={name:$('chainCfgName').value,endpoint_id:$('chainCfgEndpoint').value,models:[...chainCfgSelected],preset_key:$('chainCfgPreset').value,max_tokens:parseInt($('chainCfgMaxTokens').value)||2048,temperature:parseFloat($('chainCfgTemp').value)||0.7,notes:$('chainCfgNotes').value};if(!body.name||!body.endpoint_id||!body.models.length||!body.preset_key){alert('Name, endpoint, preset and at least one model are required.');return}if(id){body.id=id;await api('/api/chain-configs/'+id,{method:'PUT',body:JSON.stringify(body)})}else await api('/api/chain-configs',{method:'POST',body:JSON.stringify(body)});closeModal('chainConfigModal');await loadChainConfigs()}
async function removeChainConfig(id){if(!confirm('Delete config?'))return;await api('/api/chain-configs/'+id,{method:'DELETE'});await loadChainConfigs()}
async function loadChainConfig(id){const cfg=allChainConfigs.find(c=>c.id===id);if(!cfg)return;$('selEndpoint').value=cfg.endpoint_id;$('selModel').innerHTML='<option value="">— loading… —</option>';await loadModels();$('selModel').value=(cfg.models||[])[0]||'';$('selPreset').value=cfg.preset_key;$('inpMaxTokens').value=cfg.max_tokens;$('inpTemp').value=cfg.temperature;checkReady()}
function populateChainConfigEndpoints(){const sel=$('chainCfgEndpoint');if(!sel)return;sel.innerHTML='<option value="">— endpoint —</option>';document.querySelectorAll('#selEndpoint option').forEach(o=>{if(o.value){const opt=document.createElement('option');opt.value=o.value;opt.textContent=o.textContent;sel.appendChild(opt)}})}
function populateChainConfigPresets(){const sel=$('chainCfgPreset');if(!sel)return;sel.innerHTML='<option value="">— preset —</option>';for(const[k,p]of Object.entries(presets)){const opt=document.createElement('option');opt.value=k;opt.textContent=p.name;sel.appendChild(opt)}}

// ── Chain Benchmark UI ──────────────────────────────────────

function renderChainConfigList(){
  const el=$('chainRunConfigList');if(!el)return;
  if(!allChainConfigs.length){el.innerHTML='<p class="text-gray-600">No chain configs — create one first</p>';return}
  el.innerHTML=allChainConfigs.map(cfg=>{
    const checked=chainSelected.has(cfg.id)?'checked':'';
    return`<label class="flex items-center gap-1.5 cursor-pointer hover:text-gray-200"><input type="checkbox" data-cfg-id="${esc(cfg.id)}" ${checked} onchange="toggleChainConfig(this)" class="rounded bg-surface border-surface-400 text-purple-500 focus:ring-purple-500 w-3 h-3"><span class="flex-1 truncate" title="${esc((cfg.models||[]).join(', '))}">${esc(cfg.name)}</span><span class="text-gray-600 shrink-0">×${(cfg.models||[]).length}</span></label>`;
  }).join('');
}

function toggleChainConfig(cb){
  const id=cb.dataset.cfgId;if(cb.checked)chainSelected.add(id);else chainSelected.delete(id);
  updateRunChainButton();
}

function updateRunChainButton(){
  const btn=$('btnRunChain');if(!btn)return;btn.disabled=chainSelected.size===0||running;
}

async function runChainBenchmarkStream(){
  if(running||chainSelected.size===0)return;
  running=true;updateRunChainButton();
  // Drop configs that were deleted since the page loaded
  try{await loadChainConfigs()}catch(e){}
  const valid=new Set(allChainConfigs.map(c=>c.id));
  chainSelected.forEach(id=>{if(!valid.has(id))chainSelected.delete(id)});
  if(chainSelected.size===0){running=false;updateRunChainButton();switchTab('dashboard');$('panel-dashboard').innerHTML='<div class="text-center py-24 text-gray-400"><p>No valid configs selected — they may have been deleted.</p></div>';return}
  switchTab('dashboard');
  const panel=$('panel-dashboard');
  panel.innerHTML=`<div class="max-w-4xl mx-auto space-y-4 fade-in"><h2 class="text-lg font-semibold">Chain Run</h2><p id="chainSubtitle" class="text-sm text-gray-400">Starting chain…</p><div id="chainProgress"></div></div>`;
  const progress=$('chainProgress');

  try{
    const resp=await fetch('/api/run-chain?stream=true',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({config_ids:[...chainSelected]})});
    if(!resp.ok)throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);

    const reader=resp.body.getReader();
    const decoder=new TextDecoder();
    let buffer='';
    let chainId='';
    let stepCount=0;
    let completedCount=0;
    let failedCount=0;

    while(true){
      const{done,value}=await reader.read();
      if(done)break;
      buffer+=decoder.decode(value,{stream:true});
      // Process complete SSE events (split on double newline)
      const parts=buffer.split('\n\n');
      buffer=parts.pop()||''; // keep incomplete event in buffer

      for(const part of parts){
        const lines=part.trim().split('\n');
        let eventType='';
        let dataStr='';
        for(const line of lines){
          if(line.startsWith('event: '))eventType=line.slice(7).trim();
          else if(line.startsWith('data: '))dataStr=line.slice(6).trim();
        }
        if(!eventType||!dataStr)continue;

        try{
          const data=JSON.parse(dataStr);
          if(eventType==='start'){
            chainId=data.chain_id||'';
            const n=data.total_steps||0,sub=$('chainSubtitle');
            if(sub&&n)sub.textContent=`Running ${n} LLM${n>1?'s':''} in sequence…`;
          }else if(eventType==='step_start'){
            renderStreamStepStart(progress,data);
          }else if(eventType==='step'){
            renderStreamStep(progress,data);
            stepCount++;
          }else if(eventType==='complete'){
            completedCount=data.completed_steps||0;
            failedCount=data.failed_steps||0;
            historyFilterSrc=null;
            renderStreamComplete(progress,completedCount,failedCount,data.cancelled);
          }else if(eventType==='error'){
            progress.innerHTML+=`<div class="text-center py-4 text-red-400"><p>Error: ${esc(data.message)}</p></div>`;
          }
        }catch(parseErr){
          // Skip malformed events
        }
      }
    }
  }catch(e){
    progress.innerHTML+=`<div class="text-center py-12 text-red-400"><p class="text-lg">Error</p><p class="text-sm mt-1">${esc(e.message)}</p></div>`;
  }finally{
    running=false;updateRunChainButton();
  }
}

function renderStreamStepStart(progress,data){
  const card=document.createElement('div');
  card.id='chain-step-'+data.step_index;
  card.className='flex items-center gap-3 bg-surface rounded-lg px-4 py-2 text-sm fade-in border border-cyan-900/40';
  card.innerHTML=`<span class="inline-block w-3 h-3 border-2 border-cyan-500 border-t-transparent rounded-full animate-spin shrink-0"></span><div class="flex-1"><div class="font-medium">${esc(data.config_name)}</div><div class="text-xs text-gray-500">${esc(data.model)} · <span class="chain-step-status">running…</span></div></div><span class="text-xs text-gray-600 shrink-0">step ${data.step_index+1}/${data.total_steps}</span>`;
  progress.appendChild(card);
}

function renderStreamStep(progress,data){
  const icon=data.success?'✅':'❌';
  const status=data.success?'completed':(data.error||'failed');
  const metrics=data.benchmark_result?` · ${fmtDec(data.benchmark_result.tokens_per_second)} tok/s · ${fmtMs(data.benchmark_result.total_time_ms)}`:'';
  const card=document.createElement('div');
  card.className='flex items-center gap-3 bg-surface rounded-lg px-4 py-2 text-sm fade-in';
  card.innerHTML=`<span>${icon}</span><div class="flex-1"><div class="font-medium">${esc(data.config_name)}</div><div class="text-xs text-gray-500">${esc(data.model)} · ${esc(status)}${metrics}</div></div><span class="text-xs text-gray-600 shrink-0">step ${data.step_index+1}</span>`;
  const placeholder=$('chain-step-'+data.step_index);
  if(placeholder)placeholder.replaceWith(card);else progress.appendChild(card);
}

function renderStreamComplete(progress,completedCount,failedCount,cancelled){
  const summary=document.createElement('div');
  summary.className='flex gap-4 mt-4 text-xs text-gray-500';
  summary.innerHTML=`<span>Total: ${completedCount+failedCount}</span><span>Completed: ${completedCount}</span><span>Failed: ${failedCount}</span>${cancelled?'<span class="text-amber-400">⚠ cancelled — remaining steps skipped</span>':''}`;
  progress.appendChild(summary);
}

// Run
async function runBenchmark(){
  if(running)return;const epId=$('selEndpoint').value,model=$('selModel').value,preset=$('selPreset').value;if(!epId||!model||!preset)return;
  running=true;$('btnRun').disabled=true;$('btnRun').textContent='Running…';switchTab('dashboard');
  $('panel-dashboard').innerHTML='<div class="text-center py-24"><div class="inline-block w-10 h-10 border-4 border-cyan-500 border-t-transparent rounded-full animate-spin mb-4"></div><p class="text-sm text-gray-400">Running benchmark on <strong>'+esc(model)+'</strong>…</p></div>';
  try{const res=await api('/api/run',{method:'POST',body:JSON.stringify({endpoint_id:epId,model,preset,max_tokens:parseInt($('inpMaxTokens').value)||2048,temperature:parseFloat($('inpTemp').value)||0.7})});
    if(res&&res.success===false){$('panel-dashboard').innerHTML=`<div class="text-center py-24 text-red-400"><p class="text-lg">Benchmark failed</p><p class="text-sm mt-1">${esc(res.error||'Unknown error')}</p></div>`}
    else{await loadDashboard()}}
  catch(e){$('panel-dashboard').innerHTML=`<div class="text-center py-24 text-red-400"><p class="text-lg">Error</p><p class="text-sm mt-1">${esc(e.message)}</p></div>`}
  finally{running=false;checkReady();$('btnRun').textContent='Run'}
}

// Dashboard
async function loadDashboard(){
  historyFilterSrc=null; // new runs may have added models/presets
  const[summary,bestWorst]=await Promise.all([api('/api/summary'),api('/api/best-worst')]);
  const panel=$('panel-dashboard'),s=summary;
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-5 fade-in">
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-cyan-400">${s.total_runs||0}</div><div class="text-xs text-gray-500 mt-1">Total Runs</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-blue-400">${s.avg_latency_ms?s.avg_latency_ms.toFixed(0)+' ms':'—'}</div><div class="text-xs text-gray-500 mt-1">Avg Latency</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-green-400">${s.avg_ttfb_ms?s.avg_ttfb_ms.toFixed(0)+' ms':'—'}</div><div class="text-xs text-gray-500 mt-1">Avg TTFT</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-amber-400">${s.avg_tps?s.avg_tps.toFixed(1)+' tok/s':'—'}</div><div class="text-xs text-gray-500 mt-1">Avg Throughput</div></div>
    </div>`+buildBestWorst(bestWorst)+buildModelTable(s);
}
function buildBestWorst(bw){
  if(!bw||!Object.keys(bw).length)return '';
  const items=[{l:'Throughput',b:bw.best_tps,w:bw.worst_tps,m:'tokens_per_second'},{l:'Latency',b:bw.best_latency,w:bw.worst_latency,m:'total_time_ms'},{l:'TTFT',b:bw.best_ttfb,w:bw.worst_ttfb,m:'time_to_first_token_ms'}].filter(x=>x.b||x.w);
  return `<div class="grid grid-cols-1 md:grid-cols-3 gap-3">${items.map(i=>`<div class="bg-surface-200 border border-surface-300 rounded-xl p-3"><h4 class="text-xs font-semibold text-gray-400 uppercase mb-2">${i.l}</h4><div class="grid grid-cols-2 gap-2">${i.b?`<div class="rounded-lg p-2 badge-best"><div class="text-xs font-medium">${fmtDec(i.b[i.m],1)}</div><div class="text-[10px] text-gray-500 truncate">${esc(i.b.model.split('/').pop())}</div></div>`:''}${i.w?`<div class="rounded-lg p-2 badge-worst"><div class="text-xs font-medium">${fmtDec(i.w[i.m],1)}</div><div class="text-[10px] text-gray-500 truncate">${esc(i.w.model.split('/').pop())}</div></div>`:''}</div></div>`).join('')}</div>`;
}
function buildModelTable(s){
  if(!s.model_stats?.length)return '<div class="bg-surface-200 border border-surface-300 rounded-xl p-12 text-center"><p class="text-sm text-gray-500">Run a benchmark to see stats</p></div>';
  return `<div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden"><div class="px-4 py-3 border-b border-surface-300"><h3 class="text-xs font-semibold text-gray-400 uppercase">Model Averages</h3></div><div class="overflow-x-auto"><table class="w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80"><th class="text-left px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Model</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Runs</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Latency</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg TTFT</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Tok/s</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Min Lat</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Max Lat</th></tr></thead><tbody class="divide-y divide-surface-300/50">${s.model_stats.map(m=>`<tr class="hover:bg-surface-300/50"><td class="px-4 py-2 text-xs font-medium">${esc(m.model.split('/').pop())}</td><td class="px-4 py-2 text-xs text-right">${m.count}</td><td class="px-4 py-2 text-xs text-right">${(m.avg_latency_ms||0).toFixed(0)}ms</td><td class="px-4 py-2 text-xs text-right">${(m.avg_ttfb_ms||0).toFixed(0)}ms</td><td class="px-4 py-2 text-xs text-right text-cyan-400 font-medium">${(m.avg_tps||0).toFixed(1)}</td><td class="px-4 py-2 text-xs text-right text-green-400">${(m.min_latency||0).toFixed(0)}ms</td><td class="px-4 py-2 text-xs text-right text-red-400">${(m.max_latency||0).toFixed(0)}ms</td></tr>`).join('')}</tbody></table></div></div>`;
}

// History
let historyFilterSrc=null; // unfiltered snapshot backing the filter dropdowns
async function loadHistory(){
  const p=new URLSearchParams();const fm=$('filterModel')?.value,fp=$('filterPreset')?.value,fe=$('filterEndpoint')?.value,fd=$('filterFrom')?.value,td=$('filterTo')?.value;
  if(fm)p.set('model',fm);if(fp)p.set('preset',fp);if(fe)p.set('endpoint',fe);if(fd)p.set('from_date',fd);if(td)p.set('to_date',td);
  if(!historyFilterSrc)historyFilterSrc=await api('/api/history?limit=500');
  allResults=await api('/api/history?'+p.toString());
  renderHistoryTable();
  populateHistoryFilters(fm,fp,fe,fd,td);
}
function populateHistoryFilters(sm,sp,se,sd,std){
  const src=historyFilterSrc||allResults;
  const fm=$('filterModel');if(!fm)return;
  fm.innerHTML='<option value="">All Models</option>'+[...new Set(src.map(r=>r.model))].sort().map(m=>`<option ${m===sm?'selected':''}>${esc(m)}</option>`).join('');
  const fp=$('filterPreset');fp.innerHTML='<option value="">All Presets</option>'+[...new Set(src.map(r=>r.preset_name))].sort().map(p=>`<option ${p===sp?'selected':''}>${esc(p)}</option>`).join('');
  const fe=$('filterEndpoint');fe.innerHTML='<option value="">All Endpoints</option>'+[...new Set(src.map(r=>r.endpoint_id))].sort().map(e=>{const ep=src.find(r=>r.endpoint_id===e);return`<option value="${e}" ${e===se?'selected':''}>${esc(ep?.endpoint_name||e)}</option>`}).join('');
  $('filterFrom').value=sd||'';$('filterTo').value=std||'';
}
function renderHistoryTable(){
  const panel=$('panel-history'),sorted=[...allResults].sort((a,b)=>{let va=a[sortCol],vb=b[sortCol];if(sortCol==='created_at')return sortDir==='asc'?va.localeCompare(vb):vb.localeCompare(va);va=Number(va)||0;vb=Number(vb)||0;return sortDir==='asc'?va-vb:vb-va});
  const cl={created_at:'Date',endpoint_name:'Endpoint',model:'Model',preset_name:'Preset',total_time_ms:'Latency',time_to_first_token_ms:'TTFT',tokens_per_second:'Tok/s',completion_tokens:'Tokens',output_length:'Len'},lc=['created_at','endpoint_name','model','preset_name'];
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-4 fade-in"><div class="flex items-center justify-between"><h2 class="text-lg font-semibold">History (${allResults.length} runs)</h2><div class="flex gap-2"><button onclick="historyFilterSrc=null;loadHistory()" class="px-3 py-1.5 text-xs bg-surface-200 hover:bg-surface-300 border border-surface-400 rounded-lg">↻ Refresh</button><button onclick="clearAllResults()" class="px-3 py-1.5 text-xs bg-red-900/30 hover:bg-red-900/50 border border-red-800/50 text-red-400 rounded-lg">Clear All</button></div></div><div class="flex flex-wrap gap-3"><select id="filterModel" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs"><option value="">All Models</option></select><select id="filterPreset" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs"><option value="">All Presets</option></select><select id="filterEndpoint" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs"><option value="">All Endpoints</option></select><input type="date" id="filterFrom" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs" title="From"><input type="date" id="filterTo" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs" title="To"></div><div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden"><div class="overflow-x-auto"><table class="sortable w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80">${Object.keys(cl).map(c=>`<th class="text-${lc.includes(c)?'left':'right'} px-4 py-2 text-xs font-semibold text-gray-400 uppercase" onclick="handleSort('${c}')">${cl[c]}${sortCol===c?(sortDir==='asc'?' ▲':' ▼'):''}</th>`).join('')}<th class="px-4 py-2"></th></tr></thead><tbody class="divide-y divide-surface-300/50">${sorted.length?sorted.map(r=>`<tr class="hover:bg-surface-300/50"><td class="px-4 py-2 text-xs text-gray-300">${r.success?'':`<span class="text-red-400" title="${esc(r.error||'failed').replace(/"/g,'&quot;')}">⚠ </span>`}${fmt(r.created_at)}</td><td class="px-4 py-2 text-xs">${esc(r.endpoint_name)}</td><td class="px-4 py-2 text-xs font-medium">${esc(r.model)}</td><td class="px-4 py-2 text-xs text-gray-400">${esc(r.preset_name)}</td><td class="px-4 py-2 text-xs text-right">${fmtSec(r.total_time_ms)}</td><td class="px-4 py-2 text-xs text-right">${fmtMs(r.time_to_first_token_ms)}</td><td class="px-4 py-2 text-xs text-right text-cyan-400 font-medium">${fmtDec(r.tokens_per_second)}</td><td class="px-4 py-2 text-xs text-right">${fmtNum(r.completion_tokens)}</td><td class="px-4 py-2 text-xs text-right">${fmtNum(r.output_length)}</td><td class="px-4 py-2 text-right whitespace-nowrap"><button onclick="showDetail('${r.id}')" class="text-cyan-400 hover:text-cyan-300 text-xs mr-2">View</button><button onclick="deleteResult('${r.id}')" class="text-red-500 hover:text-red-400 text-xs">✕</button></td></tr>`).join(''):'<tr><td colspan="10" class="text-center py-12 text-gray-600 text-sm">No results</td></tr>'}</tbody></table></div></div></div>`;
}
function handleSort(c){if(sortCol===c)sortDir=sortDir==='asc'?'desc':'asc';else{sortCol=c;sortDir='desc'}renderHistoryTable()}
async function showDetail(id){const r=await api('/api/results/'+id);$('detailTitle').textContent=r.endpoint_name+' / '+r.model;$('detailMeta').textContent=r.preset_name+' · '+fmt(r.created_at);$('detailStats').innerHTML=[{l:'TTFT',v:fmtMs(r.time_to_first_token_ms)},{l:'Total',v:fmtSec(r.total_time_ms)},{l:'Tok/s',v:fmtDec(r.tokens_per_second)},{l:'Tokens',v:fmtNum(r.completion_tokens)},{l:'Output',v:(r.output_length||0).toLocaleString()+' ch'}].map(s=>`<div class="bg-surface rounded-lg p-2 text-center"><div class="text-base font-bold text-cyan-400">${s.v}</div><div class="text-xs text-gray-500">${s.l}</div></div>`).join('');const ds=$('detailSteps');if(r.steps&&r.steps.length>1){ds.classList.remove('hidden');ds.innerHTML=r.steps.map((s,i)=>`<div class="bg-surface rounded-lg p-3"><h4 class="text-xs font-semibold text-gray-400 uppercase mb-1">Step ${i+1} Prompt</h4><p class="text-sm text-gray-300 whitespace-pre-wrap mb-2">${esc(s.prompt)}</p><h4 class="text-xs font-semibold text-gray-400 uppercase mb-1">Step ${i+1} Response</h4><div class="text-sm text-gray-200 whitespace-pre-wrap leading-relaxed">${esc(s.response)}</div></div>`).join('')}else{ds.classList.add('hidden');ds.innerHTML=''}$('detailPrompt').textContent=r.prompt;$('detailResponse').textContent=r.response;$('detailModal').classList.remove('hidden')}
async function deleteResult(id){await api('/api/results/'+id,{method:'DELETE'});historyFilterSrc=null;loadHistory()}
async function clearAllResults(){if(!confirm('Clear all?'))return;await api('/api/results',{method:'DELETE'});historyFilterSrc=null;loadHistory()}

// Compare
async function loadCompare(){
  compareSelected=[];const h=await api('/api/history?limit=500');const panel=$('panel-compare');
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-4 fade-in"><div class="flex items-center justify-between"><h2 class="text-lg font-semibold">Compare Runs</h2><button onclick="doCompare()" id="btnCompare" disabled class="bg-cyan-600 hover:bg-cyan-500 disabled:opacity-40 text-white font-semibold rounded-lg px-5 py-2 text-sm transition-colors">Compare (${compareSelected.length})</button></div><p class="text-xs text-gray-500">Select 2+ runs below</p><div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden"><div class="overflow-x-auto"><table class="w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80"><th class="px-4 py-2 text-left text-xs font-semibold text-gray-400 uppercase w-10">Sel</th><th class="px-4 py-2 text-left text-xs font-semibold text-gray-400 uppercase">Date</th><th class="px-4 py-2 text-left text-xs font-semibold text-gray-400 uppercase">Endpoint</th><th class="px-4 py-2 text-left text-xs font-semibold text-gray-400 uppercase">Model</th><th class="px-4 py-2 text-left text-xs font-semibold text-gray-400 uppercase">Preset</th><th class="px-4 py-2 text-right text-xs font-semibold text-gray-400 uppercase">Latency</th><th class="px-4 py-2 text-right text-xs font-semibold text-gray-400 uppercase">Tok/s</th></tr></thead><tbody class="divide-y divide-surface-300/50">${h.length?h.map(r=>`<tr class="hover:bg-surface-300/50"><td class="px-4 py-2"><input type="checkbox" data-id="${r.id}" onchange="toggleCompare(this)" class="rounded bg-surface border-surface-400 text-cyan-500 focus:ring-cyan-500"></td><td class="px-4 py-2 text-xs text-gray-300">${fmt(r.created_at)}</td><td class="px-4 py-2 text-xs">${esc(r.endpoint_name)}</td><td class="px-4 py-2 text-xs font-medium">${esc(r.model)}</td><td class="px-4 py-2 text-xs text-gray-400">${esc(r.preset_name)}</td><td class="px-4 py-2 text-xs text-right">${fmtSec(r.total_time_ms)}</td><td class="px-4 py-2 text-xs text-right text-cyan-400 font-medium">${fmtDec(r.tokens_per_second)}</td></tr>`).join(''):'<tr><td colspan="7" class="text-center py-12 text-gray-600">No runs to compare</td></tr>'}</tbody></table></div></div><div id="compareResults"></div></div>`;
}
function toggleCompare(cb){const id=cb.dataset.id;if(cb.checked)compareSelected.push(id);else compareSelected=compareSelected.filter(x=>x!==id);const btn=$('btnCompare');if(btn){btn.disabled=compareSelected.length<2;btn.textContent='Compare ('+compareSelected.length+')'}}
async function doCompare(){
  if(compareSelected.length<2)return;
  const results=await api('/api/compare',{method:'POST',body:JSON.stringify({result_ids:compareSelected})});
  const el=$('compareResults');
  const metrics=[{k:'total_time_ms',l:'Latency',f:v=>fmtSec(v)},{k:'time_to_first_token_ms',l:'TTFT',f:v=>fmtMs(v)},{k:'tokens_per_second',l:'Tok/s',f:v=>fmtDec(v)},{k:'completion_tokens',l:'Tokens',f:v=>fmtNum(v)},{k:'output_length',l:'Length',f:v=>fmtNum(v)}];
  const colors=['text-cyan-400','text-amber-400','text-green-400','text-pink-400','text-blue-400','text-purple-400'];
  el.innerHTML=`<div class="mt-6 space-y-4 fade-in"><h3 class="text-sm font-semibold text-gray-300">Comparison</h3><div class="grid grid-cols-1 md:grid-cols-${Math.min(results.length,4)} gap-4">${results.map((r,i)=>{
    let bc=0;metrics.forEach(m=>{const vals=results.map(x=>Number(x[m.k])||0);if(Number(r[m.k])===Math.max(...vals)||Number(r[m.k])===Math.min(...vals))bc++});
    return`<div class="comparison-card bg-surface-200 border border-surface-300 rounded-xl p-4 ${bc>0?'ring-1 ring-cyan-500/30':''}"><div class="flex items-center justify-between mb-3"><h4 class="font-semibold ${colors[i%colors.length]} text-sm">${esc(r.model.split('/').pop())}</h4>${bc>0?'<span class="text-[10px] bg-cyan-500/20 text-cyan-400 px-1.5 py-0.5 rounded">best×'+bc+'</span>':''}</div><div class="text-[10px] text-gray-500 mb-3">${esc(r.endpoint_name)} · ${esc(r.preset_name)}<br>${fmt(r.created_at)}</div>${metrics.map(m=>`<div class="flex justify-between py-1 border-b border-surface-300/50 text-xs"><span class="text-gray-400">${m.l}</span><span class="font-medium ${colors[i%colors.length]}">${m.f(r[m.k])}</span></div>`).join('')}</div>`;
  }).join('')}</div></div>`;
}

// Charts / Trends
async function loadCharts(){
  const summary=await api('/api/summary'),latest=await api('/api/latest');
  const trends=await api('/api/trends?group_by=day');
  renderCharts(summary,latest,trends);
}
async function renderCharts(summary,latest,trends){
  const panel=$('panel-charts');const old=Object.values(chartInstances);chartInstances={};old.forEach(c=>{try{c.destroy()}catch(e){}});
  const cards=[{l:'Total Runs',v:summary.total_runs||0,c:'text-cyan-400'},{l:'Avg Latency',v:summary.avg_latency_ms?summary.avg_latency_ms.toFixed(0)+' ms':'—',c:'text-blue-400'},{l:'Avg TTFT',v:summary.avg_ttfb_ms?summary.avg_ttfb_ms.toFixed(0)+' ms':'—',c:'text-green-400'},{l:'Avg Throughput',v:summary.avg_tps?summary.avg_tps.toFixed(1)+' tok/s':'—',c:'text-amber-400'}];
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-4 fade-in">
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3">${cards.map(c=>`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold ${c.c}">${c.v}</div><div class="text-xs text-gray-500 mt-1">${c.l}</div></div>`).join('')}</div>
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Latency Trend (ms)</h3><canvas id="chartLatency"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Throughput Trend (tok/s)</h3><canvas id="chartThroughput"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">TTFT Trend (ms)</h3><canvas id="chartTTFT"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Runs Over Time</h3><canvas id="chartRuns"></canvas></div>
    </div>
    ${summary.model_stats?.length?`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Model Comparison</h3><div class="overflow-x-auto"><table class="w-full text-sm"><thead><tr class="border-b border-surface-300"><th class="text-left px-3 py-2 text-xs font-semibold text-gray-400 uppercase">Model</th><th class="text-right px-3 py-2 text-xs font-semibold text-gray-400 uppercase">Runs</th><th class="text-right px-3 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Latency</th><th class="text-right px-3 py-2 text-xs font-semibold text-gray-400 uppercase">Avg TTFT</th><th class="text-right px-3 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Tok/s</th></tr></thead><tbody class="divide-y divide-surface-300/50">${summary.model_stats.map(s=>`<tr><td class="px-3 py-2 text-xs font-medium">${esc(s.model.split('/').pop())}</td><td class="px-3 py-2 text-xs text-right">${s.count}</td><td class="px-3 py-2 text-xs text-right">${(s.avg_latency_ms||0).toFixed(0)} ms</td><td class="px-3 py-2 text-xs text-right">${(s.avg_ttfb_ms||0).toFixed(0)} ms</td><td class="px-3 py-2 text-xs text-right text-cyan-400 font-medium">${(s.avg_tps||0).toFixed(1)}</td></tr>`).join('')}</tbody></table></div></div>`:''}
  </div>`;
  await new Promise(r=>requestAnimationFrame(r))
  if(!latest?.length)return;
  const MAX=50,reversed=[...latest].reverse().slice(0,MAX);
  const labels=reversed.map(r=>r.model.split('/').pop().substring(0,12));
  const bo={responsive:true,maintainAspectRatio:false,animation:false,plugins:{legend:{labels:{color:'#9ca3af',font:{size:11}}}},scales:{x:{ticks:{color:'#6b7280',font:{size:10}},grid:{color:'#1e293b'}},y:{ticks:{color:'#6b7280',font:{size:10}},grid:{color:'#1e293b'}}}};
  const gc=id=>{const el=document.getElementById(id);const ex=Chart.getChart(el);if(ex)ex.destroy();return el.getContext('2d')};
  chartInstances.latency=new Chart(gc('chartLatency'),{type:'bar',data:{labels,datasets:[{label:'Latency (ms)',data:reversed.map(r=>r.total_time_ms),backgroundColor:'rgba(6,182,212,0.6)',borderColor:'#06b6d4',borderWidth:1}]},options:bo});
  chartInstances.ttfb=new Chart(gc('chartTTFT'),{type:'line',data:{labels,datasets:[{label:'TTFT (ms)',data:reversed.map(r=>r.time_to_first_token_ms||r.total_time_ms),borderColor:'#22c55e',backgroundColor:'rgba(34,197,94,0.1)',fill:true,tension:0.3,pointRadius:3,pointBackgroundColor:'#22c55e'}]},options:bo});
  chartInstances.throughput=new Chart(gc('chartThroughput'),{type:'line',data:{labels,datasets:[{label:'Tok/s',data:reversed.map(r=>r.tokens_per_second),borderColor:'#f59e0b',backgroundColor:'rgba(245,158,11,0.1)',fill:true,tension:0.3,pointRadius:3,pointBackgroundColor:'#f59e0b'}]},options:bo});
  if(trends?.length){
    const tLabels=trends.map(t=>t.period),tCounts=trends.map(t=>t.count);
    chartInstances.runs=new Chart(gc('chartRuns'),{type:'bar',data:{labels:tLabels,datasets:[{label:'Runs',data:tCounts,backgroundColor:'rgba(139,92,246,0.6)',borderColor:'#8b5cf6',borderWidth:1}]},options:bo});
  }
}

// ── Quality Evaluation UI ──────────────────────────────────
const EVAL_CATEGORIES=['instruction_following','knowledge','reasoning','structured_output','multilingual','long_context','safety','coding'];
const fmtPct=v=>v==null?'—':(Number(v)*100).toFixed(1)+'%';

function defaultEvalWeights(){
  const equal={};EVAL_CATEGORIES.forEach(c=>{if(c!=='coding')equal[c]=1});
  return {equal,'coding-heavy':{instruction_following:1,knowledge:1,reasoning:2,structured_output:2,multilingual:1,long_context:1,safety:1,coding:3}};
}

async function loadQuality(){
  const panel=$('panel-quality');
  if(evalRadar){try{evalRadar.destroy()}catch(e){}evalRadar=null}
  if(evalTrendChart){try{evalTrendChart.destroy()}catch(e){}evalTrendChart=null}
  panel.innerHTML='<div class="text-center py-24"><div class="inline-block w-10 h-10 border-4 border-cyan-500 border-t-transparent rounded-full animate-spin mb-4"></div><p class="text-sm text-gray-400">Loading quality suites…</p></div>';
  try{
    const[caps,suites,eps]=await Promise.all([api('/api/eval/capabilities'),api('/api/eval/suites'),api('/api/endpoints')]);
    evalCaps=caps;evalSuites=suites;
    const suiteOpts=suites.map(s=>`<option value="${s.id}">${esc(s.name)} (${esc(s.key)} v${s.version})</option>`).join('');
    const epOpts=eps.map(e=>`<option value="${e.id}">${esc(e.name)}</option>`).join('');
    panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div class="flex items-center justify-between">
        <div><h2 class="text-lg font-semibold">Model Quality</h2><p class="text-xs text-gray-500">Graded suites, pass rates and capability breakdowns</p></div>
        <div class="flex gap-2">
          <button onclick="showEvalSuiteModal()" class="px-3 py-1.5 text-xs bg-surface-200 hover:bg-surface-300 border border-surface-400 rounded-lg">+ Suite</button>
          <button onclick="editEvalSuite()" class="px-3 py-1.5 text-xs bg-surface-200 hover:bg-surface-300 border border-surface-400 rounded-lg">Edit suite</button>
          <button onclick="deleteEvalSuite()" class="px-3 py-1.5 text-xs bg-red-900/30 hover:bg-red-900/50 border border-red-800/50 text-red-400 rounded-lg">Delete</button>
        </div>
      </div>
      <div id="evalCapBanner"></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 space-y-3">
        <div class="flex flex-wrap gap-3 items-end">
          <div><label class="block text-xs text-gray-400 mb-1">Suite</label><select id="evalSuite" onchange="loadEvalSuiteData()" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm min-w-[220px] focus:outline-none focus:ring-2 focus:ring-cyan-500">${suiteOpts||'<option value="">— no suites —</option>'}</select></div>
          <div><label class="block text-xs text-gray-400 mb-1">Endpoint</label><select id="evalEndpoint" onchange="loadEvalModels()" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm min-w-[160px] focus:outline-none focus:ring-2 focus:ring-cyan-500">${epOpts||'<option value="">— none —</option>'}</select></div>
          <div><label class="block text-xs text-gray-400 mb-1">Model</label><select id="evalModel" onchange="updateEvalJudgeHint()" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm min-w-[200px] focus:outline-none focus:ring-2 focus:ring-cyan-500"><option value="">— model —</option></select></div>
          <div><label class="block text-xs text-gray-400 mb-1">Repeats</label><input id="evalRepeats" type="number" value="3" min="1" max="20" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm w-20 focus:outline-none focus:ring-2 focus:ring-cyan-500"></div>
          <div><label class="block text-xs text-gray-400 mb-1">Temp</label><input id="evalTemp" type="number" value="0" min="0" max="2" step="0.1" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm w-16 focus:outline-none focus:ring-2 focus:ring-cyan-500"></div>
          <div><label class="block text-xs text-gray-400 mb-1">Tokens</label><input id="evalMaxTokens" type="number" value="2048" min="64" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm w-24 focus:outline-none focus:ring-2 focus:ring-cyan-500"></div>
          <div><label class="block text-xs text-gray-400 mb-1">Weights</label><select id="evalProfile" onchange="loadEvalSuiteData()" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500"></select></div>
          <div><label class="block text-xs text-gray-400 mb-1">Judge Endpoint</label><select id="evalJudgeEndpoint" onchange="loadEvalJudgeModels()" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm min-w-[160px] focus:outline-none focus:ring-2 focus:ring-cyan-500"></select></div>
          <div><label class="block text-xs text-gray-400 mb-1">Judge Model</label><select id="evalJudgeModel" onchange="updateEvalJudgeHint()" class="bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm min-w-[180px] focus:outline-none focus:ring-2 focus:ring-cyan-500"><option value="">— none —</option></select></div>
          <button id="btnRunEval" onclick="runEval()" class="bg-emerald-600 hover:bg-emerald-500 text-white font-semibold rounded-lg px-5 py-2 text-sm transition-colors">Run Eval</button>
        </div>
        <div id="evalJudgeHint" class="text-[10px] text-gray-500"></div>
        <div id="evalProgress" class="text-xs text-gray-500"></div>
      </div>
      <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div class="lg:col-span-2 bg-surface-200 border border-surface-300 rounded-xl overflow-hidden">
          <div class="px-4 py-3 border-b border-surface-300"><h3 class="text-xs font-semibold text-gray-400 uppercase">Leaderboard</h3></div>
          <div id="evalLeaderboard" class="p-3 overflow-x-auto"></div>
        </div>
        <div class="bg-surface-200 border border-surface-300 rounded-xl p-4">
          <h3 class="text-xs font-semibold text-gray-400 uppercase mb-2">Quality Card</h3>
          <div id="evalCard"></div>
          <div class="mt-2" style="height:220px"><canvas id="evalRadarCanvas"></canvas></div>
        </div>
      </div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4">
        <h3 class="text-xs font-semibold text-gray-400 uppercase mb-2">Quality Trend</h3>
        <p id="evalTrendEmpty" class="text-xs text-gray-500 hidden">No completed runs yet.</p>
        <div id="evalTrendWrap" style="height:240px"><canvas id="evalTrendCanvas"></canvas></div>
      </div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden">
        <div class="px-4 py-3 border-b border-surface-300 flex items-center justify-between"><div><h3 class="text-xs font-semibold text-gray-400 uppercase">Recent Runs</h3><p class="text-[10px] text-gray-500">Every run for this suite — the leaderboard only shows the latest per model.</p></div><button onclick="loadEvalRuns()" class="text-cyan-400 hover:text-cyan-300 text-xs">↻ Refresh</button></div>
        <div id="evalRunList" class="p-3 overflow-x-auto"></div>
      </div>
      <div id="evalRunDetail"></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden">
        <div class="px-4 py-3 border-b border-surface-300 flex items-center justify-between"><h3 class="text-xs font-semibold text-gray-400 uppercase">Suite Tasks</h3><div class="flex gap-3"><button onclick="showEvalTaskModal('code_tests')" class="text-cyan-400 hover:text-cyan-300 text-xs">+ Code task</button><button onclick="showEvalTaskModal('llm_judge')" class="text-purple-400 hover:text-purple-300 text-xs">+ Judge task</button><button onclick="showEvalTaskModal()" class="text-gray-400 hover:text-gray-300 text-xs">+ Task</button></div></div>
        <div id="evalTaskList" class="p-3"></div>
      </div>
    </div>`;
    renderEvalCapabilities(caps);
    const judges=caps.judge_endpoints||[];
    const judgeSel=$('evalJudgeEndpoint');
    if(judgeSel)judgeSel.innerHTML='<option value="">— none —</option>'+judges.map(j=>`<option value="${j.id}">${esc(j.name)}</option>`).join('');
    if(suites.length){$('evalSuite').value=suites[0].id;await loadEvalSuiteData()}
    else{renderEvalLeaderboard({entries:[]});renderEvalTasks();renderEvalCard(null)}
    await loadEvalModels();
    await loadEvalJudgeModels();
  }catch(e){
    panel.innerHTML=`<div class="text-center py-24 text-red-400"><p class="text-lg">Failed to load quality suites</p><p class="text-sm mt-1">${esc(e.message)}</p></div>`;
  }
}

function renderEvalCapabilities(caps){
  const el=$('evalCapBanner');if(!el)return;
  const docker=!!caps.docker_available;
  const image=caps.docker_image||'python:3.11-slim';
  const imageOk=!!caps.docker_image_available;
  const ready=docker&&imageOk;
  let msg;
  if(!docker)msg='⚠ Docker unavailable — coding tasks will be skipped (not scored).';
  else if(!imageOk)msg=`⚠ Docker running, but image ${image} is missing — run docker pull ${image}. Coding tasks will be skipped.`;
  else msg=`🐳 Docker ready · ${image}`;
  el.className=`rounded-lg border px-4 py-2 text-xs ${ready?'border-green-800/50 bg-green-900/20 text-green-300':'border-amber-800/50 bg-amber-900/20 text-amber-300'}`;
  const judges=(caps.judge_endpoints||[]).length;
  el.innerHTML=`<span>${esc(msg)}</span><span class="ml-3 text-gray-500">Graders: ${(caps.graders||[]).length} · Judge: ${judges?judges+' endpoint(s)':'not configured'}</span>`;
}

async function loadEvalModels(){
  const ep=$('evalEndpoint')?.value,sel=$('evalModel');if(!sel)return;
  if(!ep){sel.innerHTML='<option value="">— model —</option>';return}
  sel.innerHTML='<option value="">— loading… —</option>';
  try{
    const models=await api('/api/models?endpoint_id='+encodeURIComponent(ep));
    sel.innerHTML='<option value="">— model —</option>'+models.map(m=>`<option value="${esc(m.id)}">${esc(m.id)}</option>`).join('');
  }catch(e){sel.innerHTML=`<option value="">⚠ ${esc(e.message)}</option>`}
}

async function loadEvalJudgeModels(){
  const ep=$('evalJudgeEndpoint')?.value,sel=$('evalJudgeModel');if(!sel)return;
  if(!ep){sel.innerHTML='<option value="">— none —</option>';return}
  sel.innerHTML='<option value="">— loading… —</option>';
  try{
    const models=await api('/api/models?endpoint_id='+encodeURIComponent(ep));
    sel.innerHTML='<option value="">— model —</option>'+models.map(m=>`<option value="${esc(m.id)}">${esc(m.id)}</option>`).join('');
  }catch(e){sel.innerHTML=`<option value="">⚠ ${esc(e.message)}</option>`}
}

async function loadEvalSuiteData(){
  const id=$('evalSuite')?.value;if(!id)return;
  const suite=evalSuites.find(s=>s.id===id);if(!suite)return;
  const profiles=Object.keys(suite.weights||{});if(!profiles.length)profiles.push('equal');
  const sel=$('evalProfile');if(!sel)return;
  const prev=sel.value;
  sel.innerHTML=profiles.map(p=>`<option value="${esc(p)}">${esc(p)}</option>`).join('');
  sel.value=prev&&profiles.includes(prev)?prev:(suite.weights_profile||profiles[0]);
  const profile=sel.value;
  try{
    const[lb,tasks,runs,trends]=await Promise.all([
      api(`/api/eval/leaderboard?suite_id=${encodeURIComponent(id)}&weight_profile=${encodeURIComponent(profile)}`),
      api(`/api/eval/suites/${encodeURIComponent(id)}/tasks`),
      api(`/api/eval/runs?limit=50&suite_id=${encodeURIComponent(id)}`),
      api(`/api/eval/trends?suite_id=${encodeURIComponent(id)}&weight_profile=${encodeURIComponent(profile)}`)
    ]);
    evalTasks=tasks;
    evalRuns=runs;
    evalTrends=trends.points||[];
    renderEvalLeaderboard(lb);
    renderEvalTasks();
    renderEvalRuns();
    renderEvalTrend();
    updateEvalJudgeHint();
    renderEvalCard(lb.entries&&lb.entries.length?lb.entries[0]:null);
  }catch(e){
    const el=$('evalLeaderboard');if(el)el.innerHTML=`<p class="text-red-400 text-xs">${esc(e.message)}</p>`;
  }
}

function renderEvalLeaderboard(data){
  const el=$('evalLeaderboard');if(!el)return;
  const entries=[...(data.entries||[])].sort((a,b)=>b.quality_score-a.quality_score);
  if(!entries.length){el.innerHTML='<p class="text-gray-500 text-xs py-6 text-center">No completed eval runs yet. Run the suite to build a leaderboard.</p>';return}
  const judges=[...new Set(entries.map(e=>e.judge_model).filter(Boolean))];
  const judgeWarn=judges.length>1?`<div class="mb-2 text-[10px] text-amber-400">⚠ Runs use different judge models (${judges.map(esc).join(', ')}) — scores are not directly comparable.</div>`:'';
  el.innerHTML=judgeWarn+`<table class="w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80">
    <th class="text-left px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Model</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Quality</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Pass@k</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Consistency</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Tok/s</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">TTFT</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Repeats</th>
    <th class="px-2 py-2"></th>
  </tr></thead><tbody class="divide-y divide-surface-300/50">${entries.map((e,i)=>`<tr class="hover:bg-surface-300/50">
    <td class="px-2 py-2 text-xs font-medium">${i===0?'🏆 ':''}${esc(e.model)}<div class="text-[9px] text-gray-500">${esc(e.endpoint_name)}</div></td>
    <td class="px-2 py-2 text-xs text-right text-emerald-400 font-bold">${fmtDec(e.quality_score,1)}</td>
    <td class="px-2 py-2 text-xs text-right">${fmtPct(e.pass_at_k)}</td>
    <td class="px-2 py-2 text-xs text-right">${e.consistency==null?'—':fmtPct(e.consistency)}</td>
    <td class="px-2 py-2 text-xs text-right">${fmtDec(e.median_tps,1)}</td>
    <td class="px-2 py-2 text-xs text-right">${fmtMs(e.median_ttft)}</td>
    <td class="px-2 py-2 text-xs text-right">${e.repeats}</td>
    <td class="px-2 py-2 text-right"><button onclick="showEvalRun('${e.run_id}')" class="text-cyan-400 hover:text-cyan-300 text-xs">View</button></td>
  </tr>`).join('')}</tbody></table>`;
}

function renderEvalCard(entry){
  const card=$('evalCard');if(!card)return;
  if(!entry){card.innerHTML='<p class="text-gray-500 text-xs">No run selected.</p>';destroyEvalRadar();return}
  const cats=entry.categories||{};
  card.innerHTML=`<div class="text-2xl font-bold text-emerald-400">${fmtDec(entry.quality_score,1)}<span class="text-xs text-gray-500">/100</span></div>
    <div class="text-[10px] text-gray-500 mt-1">${esc(entry.model)} · ${esc(entry.endpoint_name)}</div>
    <div class="text-[10px] text-gray-500">v${entry.suite_version} · ${esc(entry.weight_profile)} · ${entry.repeats} repeats · ${entry.tasks_graded} graded / ${entry.tasks_skipped} skipped / ${entry.errors} errors</div>
    <div class="mt-2 space-y-1">${Object.entries(cats).map(([c,v])=>`<div class="flex items-center gap-2 text-[10px]"><span class="w-28 truncate text-gray-400">${esc(c)}</span><div class="flex-1 bg-surface rounded h-1.5"><div class="h-1.5 rounded bg-cyan-500" style="width:${(v*100).toFixed(0)}%"></div></div><span class="w-8 text-right">${(v*100).toFixed(0)}%</span></div>`).join('')}</div>`;
  renderEvalRadar(cats);
}

function destroyEvalRadar(){if(evalRadar){try{evalRadar.destroy()}catch(e){}evalRadar=null}}

function renderEvalRadar(cats){
  const el=$('evalRadarCanvas');if(!el)return;
  destroyEvalRadar();
  const labels=Object.keys(cats||{});
  if(!labels.length)return;
  const values=labels.map(k=>Math.round((cats[k]||0)*100));
  evalRadar=new Chart(el.getContext('2d'),{type:'radar',data:{labels:labels.map(l=>l.replace(/_/g,' ')),datasets:[{label:'Score %',data:values,backgroundColor:'rgba(16,185,129,0.15)',borderColor:'#10b981',pointBackgroundColor:'#10b981'}]},options:{responsive:true,maintainAspectRatio:false,animation:false,plugins:{legend:{display:false}},scales:{r:{min:0,max:100,ticks:{color:'#6b7280',backdropColor:'transparent',stepSize:25},grid:{color:'#334155'},pointLabels:{color:'#9ca3af',font:{size:9}}}}}});
}

async function loadEvalRuns(){
  const id=$('evalSuite')?.value;if(!id)return;
  try{
    evalRuns=await api(`/api/eval/runs?limit=50&suite_id=${encodeURIComponent(id)}`);
    renderEvalRuns();
  }catch(e){
    const el=$('evalRunList');if(el)el.innerHTML=`<p class="text-red-400 text-xs">${esc(e.message)}</p>`;
  }
}

function renderEvalRuns(){
  const el=$('evalRunList');if(!el)return;
  if(!evalRuns.length){el.innerHTML='<p class="text-gray-500 text-xs py-4 text-center">No runs for this suite yet.</p>';return}
  el.innerHTML=`<table class="w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80">
    <th class="text-left px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Started</th>
    <th class="text-left px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Model</th>
    <th class="text-left px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Status</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Quality</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Pass@k</th>
    <th class="text-left px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Judge</th>
    <th class="text-right px-2 py-2 text-[10px] font-semibold text-gray-400 uppercase">Graded/Skip/Err</th>
    <th class="px-2 py-2"></th>
  </tr></thead><tbody class="divide-y divide-surface-300/50">${evalRuns.map(r=>{
    const a=r.aggregate||{};
    return `<tr class="hover:bg-surface-300/50">
      <td class="px-2 py-2 text-[10px] text-gray-400">${fmt(r.started_at)}</td>
      <td class="px-2 py-2 text-xs font-medium">${esc(r.model)}<div class="text-[9px] text-gray-500">${esc(r.endpoint_name)}</div></td>
      <td class="px-2 py-2 text-[10px] ${r.status==='complete'?'text-green-400':r.status==='cancelled'?'text-amber-400':'text-red-400'}">${esc(r.status)}</td>
      <td class="px-2 py-2 text-xs text-right text-emerald-400 font-bold">${fmtDec(a.quality_score,1)}</td>
      <td class="px-2 py-2 text-xs text-right">${fmtPct(a.pass_at_k)}</td>
      <td class="px-2 py-2 text-[10px] ${r.judge_model?'text-purple-300':'text-gray-500'}">${esc(r.judge_model||'none')}${r.judge_model&&r.judge_model===r.model?' <span class="text-amber-400">(self)</span>':''}</td>
      <td class="px-2 py-2 text-[10px] text-right">${a.tasks_graded||0}/${a.tasks_skipped||0}/${a.errors||0}</td>
      <td class="px-2 py-2 text-right whitespace-nowrap"><button onclick="showEvalRun('${r.id}')" class="text-cyan-400 hover:text-cyan-300 text-xs mr-2">View</button><button onclick="deleteEvalRun('${r.id}')" class="text-red-500 hover:text-red-400 text-xs">✕</button></td>
    </tr>`;
  }).join('')}</tbody></table>`;
}

async function deleteEvalRun(id){
  if(!confirm('Delete this eval run and its task results?'))return;
  try{await api('/api/eval/runs/'+id,{method:'DELETE'});await loadEvalSuiteData()}catch(e){alert(e.message)}
}

function updateEvalJudgeHint(){
  const el=$('evalJudgeHint');if(!el)return;
  const n=evalTasks.filter(t=>t.grader==='llm_judge').length;
  if(!n){
    el.className='text-[10px] text-amber-400';
    el.textContent='No llm_judge tasks in this suite — the judge selection is not used. Use "+ Judge task" or change a task\'s grader to llm_judge.';
    return;
  }
  const candEp=$('evalEndpoint')?.value||'',candModel=$('evalModel')?.value||'';
  const judgeEp=$('evalJudgeEndpoint')?.value||'',judgeModel=$('evalJudgeModel')?.value||'';
  const selfJudge=judgeEp&&judgeModel&&judgeEp===candEp&&judgeModel===candModel;
  el.className=selfJudge?'text-[10px] text-amber-400':'text-[10px] text-purple-300';
  el.textContent=`${n} llm_judge task(s) — the selected judge endpoint/model will be used.`+(selfJudge?' ⚠ Self-judge: same endpoint/model as the candidate.':'');
}

function renderEvalTasks(){
  const el=$('evalTaskList');if(!el)return;
  if(!evalTasks.length){el.innerHTML='<p class="text-gray-500 text-xs py-4 text-center">No tasks in this suite.</p>';return}
  el.innerHTML=evalTasks.map(t=>`<div class="flex items-center gap-2 px-2 py-1 rounded hover:bg-surface-300 text-xs group">
    <span class="flex-1 truncate">${esc(t.name)}</span>
    <span class="text-[9px] text-gray-500">${esc(t.category)}</span>
    <span class="text-[9px] text-cyan-500">${esc(t.grader)}</span>
    ${t.requires_docker?'<span class="text-[9px] text-amber-400">docker</span>':''}
    ${t.enabled?'':'<span class="text-[9px] text-gray-600">disabled</span>'}
    <button onclick="editEvalTask('${t.id}')" class="hidden group-hover:inline text-gray-500 hover:text-gray-300">✏️</button>
    <button onclick="deleteEvalTask('${t.id}')" class="hidden group-hover:inline text-red-500">✕</button>
  </div>`).join('');
}

function renderEvalTrend(){
  const wrap=$('evalTrendWrap'),empty=$('evalTrendEmpty'),canvas=$('evalTrendCanvas');
  if(!wrap||!canvas)return;
  if(evalTrendChart){try{evalTrendChart.destroy()}catch(e){}evalTrendChart=null}
  if(!evalTrends.length){wrap.classList.add('hidden');if(empty)empty.classList.remove('hidden');return}
  wrap.classList.remove('hidden');if(empty)empty.classList.add('hidden');
  const labels=evalTrends.map(p=>(p.started_at||'').slice(5,16).replace('T',' '));
  const models=[...new Set(evalTrends.map(p=>p.model))];
  const palette=['#06b6d4','#f59e0b','#22c55e','#ec4899','#8b5cf6','#ef4444','#3b82f6'];
  const datasets=models.map((m,i)=>({
    label:m,
    data:evalTrends.map(p=>p.model===m?p.quality_score:null),
    borderColor:palette[i%palette.length],
    backgroundColor:palette[i%palette.length]+'22',
    tension:0.2,spanGaps:true,pointRadius:2,fill:false
  }));
  evalTrendChart=new Chart(canvas.getContext('2d'),{type:'line',data:{labels,datasets},options:{responsive:true,maintainAspectRatio:false,animation:false,plugins:{legend:{labels:{color:'#9ca3af',font:{size:10}}}},scales:{x:{ticks:{color:'#6b7280',font:{size:9},maxRotation:45},grid:{color:'#1e293b'}},y:{min:0,max:100,ticks:{color:'#6b7280',font:{size:9}},grid:{color:'#1e293b'}}}}});
}

function renderEvalComparison(cmp){
  if(!cmp)return '';
  if(!cmp.previous)return '<div class="bg-surface rounded-lg p-3 text-[10px] text-gray-500">No previous completed run for this model / suite version / weight profile.</div>';
  const d=cmp.delta||{};
  const q=Number(d.quality_score)||0;
  const cls=q>0?'text-green-400':q<0?'text-red-400':'text-gray-400';
  const cats=Object.entries(d.categories||{}).map(([c,v])=>{
    const n=Number(v)||0;
    const cc=n>0?'text-green-400':n<0?'text-red-400':'text-gray-400';
    return `<span class="px-1.5 py-0.5 rounded bg-surface ${cc}">${esc(c.replace(/_/g,' '))} ${n>0?'+':''}${(n*100).toFixed(1)}pp</span>`;
  }).join('');
  const regs=(cmp.regressions||[]).map(r=>`<div class="text-[10px] text-red-400">${esc(r.task_name)}: ${fmtPct(r.previous_score)} → ${fmtPct(r.current_score)} (${((Number(r.delta)||0)*100).toFixed(1)}pp)</div>`).join('');
  return `<div class="bg-surface rounded-lg p-3 border border-surface-300/50">
    <div class="flex items-center justify-between"><h4 class="text-[10px] font-semibold uppercase text-gray-400">Compared to previous run</h4><span class="${cls} text-xs font-bold">${q>0?'+':''}${fmtDec(q,1)} quality</span></div>
    <div class="text-[10px] text-gray-500 mt-1">${fmt(cmp.previous.started_at)} · ${esc(cmp.previous.model)}${cmp.judge_model_changed?' · ⚠ judge model changed — not directly comparable':''}</div>
    <div class="mt-2 flex flex-wrap gap-1">${cats||'<span class="text-[10px] text-gray-500">No category deltas</span>'}</div>
    ${regs?`<div class="mt-2 space-y-0.5"><div class="text-[10px] text-red-400 font-semibold">Regressions</div>${regs}</div>`:'<div class="mt-2 text-[10px] text-green-400">No regressions flagged.</div>'}
  </div>`;
}

function showOverrideModal(trId){
  const r=evalResultById[trId];if(!r)return;
  $('evalOverrideId').value=trId;
  $('evalOverrideTask').textContent=`${r.task_name} · repeat ${r.repeat_index+1}`;
  const base=r.override_score!=null?r.override_score:r.normalized_score;
  $('evalOverrideScore').value=(Number(base)*100).toFixed(1);
  $('evalOverrideNote').value=r.override_note||'';
  $('evalOverrideClear').style.display=r.override_score!=null?'':'none';
  $('evalOverrideModal').classList.remove('hidden');
}

async function saveEvalOverride(){
  const id=$('evalOverrideId').value;
  const pct=parseFloat($('evalOverrideScore').value);
  if(!Number.isFinite(pct)||pct<0||pct>100){alert('Score must be between 0 and 100.');return}
  try{
    await api('/api/eval/task-results/'+id+'/override',{method:'POST',body:JSON.stringify({score:pct/100,note:$('evalOverrideNote').value})});
    closeModal('evalOverrideModal');
    await loadEvalSuiteData();
    if(evalDetailRunId)await showEvalRun(evalDetailRunId);
  }catch(e){alert(e.message)}
}

async function clearEvalOverride(){
  const id=$('evalOverrideId').value;
  try{
    await api('/api/eval/task-results/'+id+'/override',{method:'DELETE'});
    closeModal('evalOverrideModal');
    await loadEvalSuiteData();
    if(evalDetailRunId)await showEvalRun(evalDetailRunId);
  }catch(e){alert(e.message)}
}

async function showEvalRun(runId){
  const el=$('evalRunDetail');if(!el)return;
  evalDetailRunId=runId;
  el.innerHTML='<p class="text-xs text-gray-500">Loading run…</p>';
  try{
    const[d,cmp]=await Promise.all([
      api('/api/eval/runs/'+encodeURIComponent(runId)),
      api('/api/eval/runs/'+encodeURIComponent(runId)+'/compare-previous').catch(()=>null)
    ]);
    const run=d.run,agg=run.aggregate||{},results=d.results||[];
    evalResultById={};results.forEach(r=>evalResultById[r.id]=r);
    const byTask={};results.forEach(r=>{(byTask[r.task_id]=byTask[r.task_id]||[]).push(r)});
    const eff=r=>r.override_score!=null?r.override_score:r.normalized_score;
    const effPassed=r=>r.override_score!=null?r.override_score>=0.5:r.passed;
    const cards=[{l:'Quality',v:fmtDec(agg.quality_score,1)},{l:'Pass@k',v:fmtPct(agg.pass_at_k)},{l:'Consistency',v:agg.consistency==null?'—':fmtPct(agg.consistency)},{l:'Median Tok/s',v:fmtDec(agg.median_tps,1)},{l:'Median TTFT',v:fmtMs(agg.median_ttft)},{l:'Tasks',v:`${agg.tasks_graded||0} / ${agg.tasks_skipped||0} / ${agg.errors||0}`}];
    const taskCards=(d.tasks||[]).map(t=>{
      const trs=byTask[t.id]||[];
      const scores=trs.filter(r=>!r.error).map(eff);
      const avg=scores.length?scores.reduce((a,b)=>a+b,0)/scores.length:0;
      const passed=trs.some(effPassed);
      return `<details class="bg-surface rounded-lg p-3">
        <summary class="cursor-pointer flex items-center gap-2 text-xs">
          <span class="font-medium flex-1">${esc(t.name)}</span>
          <span class="text-[9px] text-gray-500">${esc(t.category)}</span>
          <span class="text-[9px] text-cyan-500">${esc(t.grader)}</span>
          <span class="${passed?'text-green-400':'text-red-400'}">${fmtPct(avg)}</span>
          <span class="text-[9px] text-gray-600">${trs.length} repeats</span>
        </summary>
        <div class="mt-2 space-y-2">
          <div class="text-[10px] text-gray-500 uppercase">Prompt</div>
          <div class="text-xs text-gray-300 whitespace-pre-wrap bg-surface-200 rounded p-2">${esc(t.prompt)}</div>
          <div class="text-[10px] text-gray-500 uppercase">Expected / spec</div>
          <pre class="text-[10px] text-gray-400 bg-surface-200 rounded p-2 overflow-x-auto">${esc(JSON.stringify(t.expected||{},null,2))}</pre>
          ${trs.map(r=>{
            const score=eff(r),isOverride=r.override_score!=null,ok=effPassed(r);
            return `<div class="border-t border-surface-300/50 pt-2">
              <div class="flex items-center gap-2 text-[10px]">
                <span class="text-gray-400">Repeat ${r.repeat_index+1}</span>
                <span class="${ok?'text-green-400':'text-red-400'}">${fmtPct(score)}</span>
                ${isOverride?'<span class="text-[9px] text-purple-300">override</span>':''}
                ${r.error?`<span class="text-red-400">${esc(r.error)}</span>`:''}
                ${r.error?'':`<button onclick="showOverrideModal('${r.id}')" class="ml-auto text-[9px] text-cyan-400 hover:text-cyan-300">Override</button>`}
              </div>
              ${isOverride&&r.override_note?`<div class="text-[10px] text-purple-300 mt-1">Note: ${esc(r.override_note)}</div>`:''}
              <div class="text-xs text-gray-200 whitespace-pre-wrap mt-1">${esc(r.response||'—')}</div>
              <div class="text-[10px] text-gray-500 mt-1">${esc((r.grader_detail&&r.grader_detail.reason)||'')}</div>
              ${r.grader_detail&&r.grader_detail.judge_score!=null?`<div class="text-[10px] text-purple-400 mt-1">Judge ${r.grader_detail.judge_score}/${r.grader_detail.scale}${r.grader_detail.rationale?' · '+esc(r.grader_detail.rationale):''}</div>${(r.grader_detail.criteria_met||[]).length?`<div class="text-[10px] text-gray-500">Criteria: ${esc((r.grader_detail.criteria_met||[]).join('; '))}</div>`:''}`:''}
              ${r.grader_detail&&r.grader_detail.tests_total!=null?`<div class="text-[10px] text-cyan-400 mt-1">Tests ${r.grader_detail.tests_passed}/${r.grader_detail.tests_total} passed${r.grader_detail.duration_ms!=null?' · '+r.grader_detail.duration_ms+' ms':''}${r.grader_detail.image?' · '+esc(r.grader_detail.image):''}</div>${(r.grader_detail.failures||[]).length?`<div class="text-[10px] text-red-400">${esc((r.grader_detail.failures||[]).map(f=>f.name+': '+f.error).join(' | '))}</div>`:''}${(r.grader_detail.stdout||r.grader_detail.stderr)?`<details class="mt-1"><summary class="text-[10px] text-gray-500 cursor-pointer">stdout / stderr</summary><pre class="text-[10px] text-gray-400 bg-surface-200 rounded p-2 overflow-x-auto whitespace-pre-wrap">${esc((r.grader_detail.stdout||'')+(r.grader_detail.stderr?('\n--- stderr ---\n'+r.grader_detail.stderr):''))}</pre></details>`:''}`:''}
            </div>`;
          }).join('')}
        </div>
      </details>`;
    }).join('');
    el.innerHTML=`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4 space-y-3 fade-in">
      <div class="flex items-center justify-between gap-2">
        <h3 class="text-sm font-semibold">Run ${esc(run.id)} · ${esc(run.model)}</h3>
        <div class="flex items-center gap-2">
          <span class="text-[10px] text-gray-500">${esc(run.status)} · ${fmt(run.started_at)}</span>
          <a href="/api/eval/runs/${encodeURIComponent(run.id)}/export?format=json" class="px-2 py-1 text-[10px] bg-surface border border-surface-400 rounded hover:bg-surface-300">JSON</a>
          <a href="/api/eval/runs/${encodeURIComponent(run.id)}/export?format=csv" class="px-2 py-1 text-[10px] bg-surface border border-surface-400 rounded hover:bg-surface-300">CSV</a>
        </div>
      </div>
      <div class="grid grid-cols-2 md:grid-cols-6 gap-2">${cards.map(c=>`<div class="bg-surface rounded-lg p-2 text-center"><div class="text-sm font-bold text-emerald-400">${c.v}</div><div class="text-[9px] text-gray-500">${c.l}</div></div>`).join('')}</div>
      <div class="text-[10px] text-gray-500">Suite ${esc(run.suite_key)} v${run.suite_version} · ${esc(run.weight_profile)} · temp ${run.temperature} · ${run.repeats} repeats · judge: ${esc(run.judge_model||'none')}${run.judge_model?(run.judge_model===run.model?' (self-judged)':''):' (deterministic graders only)'}</div>
      ${renderEvalComparison(cmp)}
      <div class="text-[10px] text-gray-600">Expand a task to see its prompt, expected spec, response, and grader reason${run.judge_model?' (including the judge verdict)':''}. Use Override to record a human score.</div>
      <div class="space-y-2">${taskCards||'<p class="text-xs text-gray-500">No task results.</p>'}</div>
    </div>`;
    el.scrollIntoView({behavior:'smooth',block:'start'});
  }catch(e){el.innerHTML=`<p class="text-red-400 text-xs">${esc(e.message)}</p>`}
}

function initEvalProgress(){
  evalProgressTasks=[];evalProgressLog=[];evalProgressMeta='Starting…';
  evalProgressFinished=false;evalProgressDetailsOpen=false;
  $('evalProgress').innerHTML=`<div class="flex items-center justify-between gap-2">
    <div id="evalProgressSummary" class="text-xs text-gray-400"></div>
    <button id="evalProgressToggle" onclick="toggleEvalProgressDetails()" class="text-[10px] text-cyan-400 hover:text-cyan-300 shrink-0">Show details</button>
  </div>
  <div id="evalProgressTasks" class="mt-1 space-y-0.5"></div>
  <div id="evalProgressLog" class="hidden mt-1 max-h-40 overflow-y-auto text-[10px] text-gray-500 font-mono"></div>`;
  renderEvalProgress();
}

function pushEvalProgressLog(line){
  evalProgressLog.push(line);
  if(evalProgressLog.length>200)evalProgressLog.shift();
}

function getEvalProgressTask(taskId,name,index,total){
  let t=evalProgressTasks.find(x=>x.task_id===taskId);
  if(!t){
    t={task_id:taskId,index:typeof index==='number'?index:evalProgressTasks.length,
       name:name||'',total:total||1,done:0,scores:[],errors:0,failed:0};
    evalProgressTasks.push(t);
    evalProgressTasks.sort((a,b)=>a.index-b.index);
  }else{
    if(name)t.name=name;
    if(typeof index==='number')t.index=index;
    if(total)t.total=total;
  }
  return t;
}

function renderEvalProgress(){
  const sum=$('evalProgressSummary');if(sum)sum.innerHTML=evalProgressMeta;
  const tasks=$('evalProgressTasks');
  if(tasks){
    tasks.innerHTML=evalProgressTasks.length?evalProgressTasks.map(t=>{
      const done=t.done||0,total=t.total||1;
      const avg=t.scores.length?t.scores.reduce((a,b)=>a+b,0)/t.scores.length:0;
      let icon,status,cls;
      const skipped=['docker_unavailable','docker_image_missing','judge_unavailable'].includes(t.lastError);
      if(t.errors&&skipped){icon='⏸';status='skipped';cls='text-gray-500'}
      else if(t.errors){icon='✗';status='error';cls='text-red-400'}
      else if(done<total&&!evalProgressFinished){icon='▶';status='running';cls='text-cyan-400'}
      else if(done<total&&evalProgressFinished){icon='⏸';status='stopped';cls='text-gray-500'}
      else if(t.failed){icon='✗';status=fmtPct(avg);cls='text-amber-400'}
      else{icon='✓';status=fmtPct(avg);cls='text-green-400'}
      return `<div class="flex items-center gap-2 text-[10px] py-0.5">
        <span class="${cls} w-3 shrink-0">${icon}</span>
        <span class="flex-1 truncate text-gray-300">${esc(t.name)}</span>
        <span class="text-gray-500 shrink-0">${done}/${total}</span>
        <span class="${cls} w-16 text-right shrink-0">${status}</span>
      </div>`;
    }).join(''):'<div class="text-[10px] text-gray-600">Waiting for first task…</div>';
  }
  const log=$('evalProgressLog');
  if(log){
    log.classList.toggle('hidden',!evalProgressDetailsOpen);
    log.innerHTML=evalProgressLog.map(l=>`<div>${esc(l)}</div>`).join('');
    log.scrollTop=log.scrollHeight;
  }
  const btn=$('evalProgressToggle');
  if(btn)btn.textContent=evalProgressDetailsOpen?'Hide details':'Show details';
}

function toggleEvalProgressDetails(){
  evalProgressDetailsOpen=!evalProgressDetailsOpen;
  renderEvalProgress();
}

async function runEval(){
  if(evalRunning)return;
  const suiteId=$('evalSuite')?.value,epId=$('evalEndpoint')?.value,model=$('evalModel')?.value;
  if(!suiteId||!epId||!model){alert('Pick a suite, endpoint and model first.');return}
  evalRunning=true;const btn=$('btnRunEval');if(btn){btn.disabled=true;btn.textContent='Running…'}
  const judgeEp=$('evalJudgeEndpoint')?.value||'',judgeModel=$('evalJudgeModel')?.value||'';
  if(evalTasks.some(t=>t.grader==='llm_judge')&&(!judgeEp||!judgeModel)){alert('This suite contains llm_judge tasks. Select a judge endpoint and judge model.');evalRunning=false;if(btn){btn.disabled=false;btn.textContent='Run Eval'}return}
  if(judgeEp&&judgeModel&&judgeEp===epId&&judgeModel===model){
    if(!confirm('Self-judge: the same endpoint and model will grade its own answer. Continue?')){evalRunning=false;if(btn){btn.disabled=false;btn.textContent='Run Eval'}return}
  }
  const body={suite_id:suiteId,endpoint_id:epId,model,repeats:parseInt($('evalRepeats').value)||3,temperature:parseFloat($('evalTemp').value)||0,max_tokens:parseInt($('evalMaxTokens').value)||2048,weight_profile:$('evalProfile').value||'equal',judge_endpoint_id:judgeEp,judge_model:judgeModel};
  initEvalProgress();
  try{
    const resp=await fetch('/api/eval/run?stream=true',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!resp.ok)throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
    const reader=resp.body.getReader(),decoder=new TextDecoder();
    let buffer='';
    while(true){
      const{done,value}=await reader.read();if(done)break;
      buffer+=decoder.decode(value,{stream:true});
      const parts=buffer.split('\n\n');buffer=parts.pop()||'';
      for(const part of parts){
        const lines=part.trim().split('\n');let eventType='',dataStr='';
        for(const line of lines){if(line.startsWith('event: '))eventType=line.slice(7).trim();else if(line.startsWith('data: '))dataStr=line.slice(6).trim()}
        if(!eventType||!dataStr)continue;
        let data;try{data=JSON.parse(dataStr)}catch(e){continue}
        if(eventType==='start'){
          evalProgressMeta=`<span class="text-emerald-400">Run ${esc(data.run_id)}</span> · ${data.total_tasks} tasks × ${data.repeats} repeats · Docker ${data.docker_available?'available':'unavailable'}`;
          pushEvalProgressLog(`start · ${data.total_tasks} tasks × ${data.repeats} repeats · Docker ${data.docker_available?'available':'unavailable'}`);
        }else if(eventType==='task_start'){
          getEvalProgressTask(data.task_id,data.name,data.task_index,data.repeats);
          pushEvalProgressLog(`▶ ${data.name} (${data.task_index+1}/${data.total_tasks})`);
        }else if(eventType==='task_result'){
          const t=getEvalProgressTask(data.task_id,data.task_name,undefined,undefined);
          t.done=Math.max(t.done||0,(data.repeat_index||0)+1);
          if(data.error){
            t.errors=(t.errors||0)+1;
            t.lastError=data.error;
          }else{
            t.scores.push(Number(data.normalized_score)||0);
            if(data.passed)t.passed=(t.passed||0)+1;else t.failed=(t.failed||0)+1;
          }
          const sText=data.error?data.error:fmtPct(data.normalized_score);
          pushEvalProgressLog(`✓ ${data.task_name} · repeat ${data.repeat_index+1} · ${sText}`);
        }else if(eventType==='complete'){
          evalProgressFinished=true;
          const a=data.aggregate||{};
          evalProgressMeta+=` · <span class="text-emerald-400">Complete</span> · quality ${fmtDec(a.quality_score,1)} · ${a.tasks_graded||0} graded · ${a.tasks_skipped||0} skipped`;
          pushEvalProgressLog(`Complete · quality ${fmtDec(a.quality_score,1)} · ${a.tasks_graded||0} graded · ${a.tasks_skipped||0} skipped`);
          renderEvalProgress();
          await loadEvalSuiteData();
          if(data.run_id)await showEvalRun(data.run_id);
        }else if(eventType==='error'){
          pushEvalProgressLog(`Error: ${data.message}`);
        }
        renderEvalProgress();
      }
    }
  }catch(e){
    pushEvalProgressLog(`Error: ${e.message}`);
    renderEvalProgress();
  }finally{evalRunning=false;if(btn){btn.disabled=false;btn.textContent='Run Eval'}}
}

// Suite editor
function showEvalSuiteModal(){
  $('evalSuiteModal').classList.remove('hidden');$('evalSuiteModalTitle').textContent='Add Quality Suite';
  $('evalSuiteId').value='';$('evalSuiteKey').value='';$('evalSuiteName').value='';$('evalSuiteDesc').value='';
  $('evalSuiteVersion').value='1';$('evalSuiteProfile').value='equal';$('evalSuiteKey').disabled=false;
  $('evalSuiteWeights').value=JSON.stringify(defaultEvalWeights(),null,2);
}

function editEvalSuite(){
  const id=$('evalSuite')?.value,s=evalSuites.find(x=>x.id===id);if(!s){alert('Select a suite first.');return}
  $('evalSuiteModal').classList.remove('hidden');$('evalSuiteModalTitle').textContent='Edit Quality Suite';
  $('evalSuiteId').value=s.id;$('evalSuiteKey').value=s.key;$('evalSuiteName').value=s.name;$('evalSuiteDesc').value=s.description||'';
  $('evalSuiteVersion').value=s.version;$('evalSuiteProfile').value=s.weights_profile||'equal';
  $('evalSuiteWeights').value=JSON.stringify(s.weights||defaultEvalWeights(),null,2);$('evalSuiteKey').disabled=true;
}

async function saveEvalSuite(){
  const id=$('evalSuiteId').value;
  let weights;try{weights=JSON.parse($('evalSuiteWeights').value||'{}')}catch(e){alert('Weights must be valid JSON');return}
  const body={key:$('evalSuiteKey').value.trim(),name:$('evalSuiteName').value.trim(),description:$('evalSuiteDesc').value,version:parseInt($('evalSuiteVersion').value)||1,weights_profile:$('evalSuiteProfile').value,weights};
  if(!body.key||!body.name){alert('Key and name are required.');return}
  try{
    if(id){body.id=id;await api('/api/eval/suites/'+id,{method:'PUT',body:JSON.stringify(body)})}
    else await api('/api/eval/suites',{method:'POST',body:JSON.stringify(body)});
    closeModal('evalSuiteModal');await loadQuality();
  }catch(e){alert(e.message)}
}

async function deleteEvalSuite(){
  const id=$('evalSuite')?.value;if(!id)return;
  if(!confirm('Delete this suite, its tasks and all of its eval runs?'))return;
  try{await api('/api/eval/suites/'+id,{method:'DELETE'});await loadQuality()}catch(e){alert(e.message)}
}

// Task editor
function populateEvalTaskSelects(){
  const cat=$('evalTaskCategory'),gr=$('evalTaskGrader');
  cat.innerHTML=EVAL_CATEGORIES.map(c=>`<option value="${c}">${c.replace(/_/g,' ')}</option>`).join('');
  const graders=(evalCaps&&evalCaps.graders)||['exact_match','contains_all','regex','numeric','multiple_choice','json_schema','list_match','keyword_f1','refusal_check'];
  gr.innerHTML=graders.map(g=>`<option value="${g}">${g}</option>`).join('');
  gr.onchange=onEvalTaskGraderChange;
}

function onEvalTaskGraderChange(){
  const g=$('evalTaskGrader').value;
  if(g==='code_tests'){
    $('evalTaskDocker').checked=true;
    const cur=$('evalTaskExpected').value.trim();
    if(!cur||cur==='{}'){
      $('evalTaskExpected').value=JSON.stringify({
        language:'python',entrypoint:'',timeout_s:20,
        tests:'def test_example():\n    assert True'
      },null,2);
    }
  }
}

function showEvalTaskModal(grader=''){
  const suiteId=$('evalSuite')?.value;if(!suiteId){alert('Select a suite first.');return}
  $('evalTaskModal').classList.remove('hidden');$('evalTaskModalTitle').textContent='Add Eval Task';
  $('evalTaskId').value='';$('evalTaskSuiteId').value=suiteId;$('evalTaskName').value='';
  $('evalTaskExpected').value='{}';$('evalTaskRubric').value='';$('evalTaskWeight').value='1';$('evalTaskMaxScore').value='1';$('evalTaskTimeout').value='120';
  $('evalTaskDocker').checked=false;$('evalTaskEnabled').checked=true;
  populateEvalTaskSelects();$('evalTaskCategory').value=grader==='code_tests'?'coding':'reasoning';$('evalTaskGrader').value=grader||'numeric';
  if(grader==='code_tests')onEvalTaskGraderChange();
  evalTaskSteps=[''];renderEvalTaskSteps();
}

function editEvalTask(id){
  const t=evalTasks.find(x=>x.id===id);if(!t)return;
  $('evalTaskModal').classList.remove('hidden');$('evalTaskModalTitle').textContent='Edit Eval Task';
  $('evalTaskId').value=t.id;$('evalTaskSuiteId').value=t.suite_id;$('evalTaskName').value=t.name;
  populateEvalTaskSelects();
  $('evalTaskCategory').value=t.category;$('evalTaskGrader').value=t.grader;
  $('evalTaskExpected').value=JSON.stringify(t.expected||{},null,2);$('evalTaskRubric').value=t.rubric||'';
  $('evalTaskWeight').value=t.weight;$('evalTaskMaxScore').value=t.max_score;$('evalTaskTimeout').value=t.timeout_s;
  $('evalTaskDocker').checked=!!t.requires_docker;$('evalTaskEnabled').checked=!!t.enabled;
  evalTaskSteps=(t.steps&&t.steps.length)?[...t.steps]:[t.prompt||''];renderEvalTaskSteps();
}

async function saveEvalTask(){
  const id=$('evalTaskId').value,suiteId=$('evalTaskSuiteId').value;
  const steps=[...document.querySelectorAll('.eval-task-step-input')].map(t=>t.value.trim()).filter(Boolean);
  if(!steps.length){alert('At least one prompt step is required.');return}
  let expected;try{expected=JSON.parse($('evalTaskExpected').value||'{}')}catch(e){alert('Expected must be valid JSON');return}
  const body={name:$('evalTaskName').value.trim(),prompt:steps[0],steps,category:$('evalTaskCategory').value,grader:$('evalTaskGrader').value,expected,rubric:$('evalTaskRubric').value,weight:parseFloat($('evalTaskWeight').value)||1,max_score:parseFloat($('evalTaskMaxScore').value)||1,timeout_s:parseInt($('evalTaskTimeout').value)||120,requires_docker:$('evalTaskDocker').checked,enabled:$('evalTaskEnabled').checked};
  if(!body.name){alert('Task name is required.');return}
  try{
    if(id){body.id=id;await api('/api/eval/tasks/'+id,{method:'PUT',body:JSON.stringify(body)})}
    else await api(`/api/eval/suites/${suiteId}/tasks`,{method:'POST',body:JSON.stringify(body)});
    closeModal('evalTaskModal');await loadEvalSuiteData();
  }catch(e){alert(e.message)}
}

async function deleteEvalTask(id){
  if(!confirm('Delete this task? Existing run results are kept.'))return;
  try{await api('/api/eval/tasks/'+id,{method:'DELETE'});await loadEvalSuiteData()}catch(e){alert(e.message)}
}

function renderEvalTaskSteps(){
  const el=$('evalTaskStepsList');if(!el)return;
  el.innerHTML=evalTaskSteps.map((s,i)=>{
    const canUp=i>0,canDown=i<evalTaskSteps.length-1,canDel=evalTaskSteps.length>1;
    return`<div class="flex items-start gap-2">
      <span class="text-xs text-gray-500 mt-2 w-4 shrink-0">${i+1}.</span>
      <textarea class="eval-task-step-input flex-1 bg-surface border border-surface-400 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500" rows="2" oninput="evalTaskSteps[${i}]=this.value">${esc(s)}</textarea>
      <div class="flex flex-col gap-0.5 shrink-0 mt-1">
        <button ${canUp?'':'disabled class="opacity-30"'} onclick="moveEvalTaskStep(${i},-1)" class="text-gray-500 hover:text-gray-300 text-[10px] px-1">↑</button>
        <button ${canDown?'':'disabled class="opacity-30"'} onclick="moveEvalTaskStep(${i},1)" class="text-gray-500 hover:text-gray-300 text-[10px] px-1">↓</button>
        <button ${canDel?'':'disabled class="opacity-30"'} onclick="removeEvalTaskStep(${i})" class="text-red-500 hover:text-red-400 text-[10px] px-1">✕</button>
      </div>
    </div>`;
  }).join('');
}
function addEvalTaskStep(t=''){evalTaskSteps.push(t);renderEvalTaskSteps()}
function removeEvalTaskStep(i){if(evalTaskSteps.length<=1)return;evalTaskSteps.splice(i,1);renderEvalTaskSteps()}
function moveEvalTaskStep(i,d){const j=i+d;if(j<0||j>=evalTaskSteps.length)return;[evalTaskSteps[i],evalTaskSteps[j]]=[evalTaskSteps[j],evalTaskSteps[i]];renderEvalTaskSteps()}
