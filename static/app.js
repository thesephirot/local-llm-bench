// LLM Benchmark Dashboard
let presets={},running=false,sortCol='created_at',sortDir='desc',allResults=[],chartInstances={},allChainConfigs=[],compareSelected=[],chainSelected=new Set(),chainCfgSelected=[];
let presetSteps=[];  // steps editor state
const $=s=>document.getElementById(s);
const esc=s=>{const d=document.createElement('div');d.textContent=s;return d.innerHTML};
const fmt=d=>d?new Date(d).toLocaleString():'—';
const fmtMs=v=>v!=null?v.toFixed(0)+' ms':'—';
const fmtSec=v=>v!=null?(v/1000).toFixed(2)+' s':'—';
const fmtNum=v=>v!=null&&v!==''?Number(v).toLocaleString():'—';
const fmtDec=(v,d=1)=>v!=null?v.toFixed(d):'—';
const fmtPct=v=>v==null?'—':Math.round(v*100)+'%';
const qualityCls=v=>v==null?'':v>=0.8?'text-green-400':v>=0.5?'text-amber-400':'text-red-400';
const Q_BAR_COLORS={'text-green-400':'#22c55e','text-amber-400':'#f59e0b','text-red-400':'#ef4444','':'#06b6d4'};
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
  if(n==='dashboard')loadDashboard();if(n==='history')loadHistory();if(n==='compare')loadCompare();if(n==='charts')loadCharts();
}
function closeModal(id){$(id).classList.add('hidden')}

// Presets CRUD
async function loadPresets(){
  presets=await api('/api/presets');
  const list=$('presetList'),sel=$('selPreset');list.innerHTML='';sel.innerHTML='<option value="">— preset —</option>';
  for(const[k,p]of Object.entries(presets)){
    const judgeBadge=p.grader==='judge'?`<span class="text-[9px] text-amber-400 ml-1" title="graded by LLM judge">judge</span>`:'';
    const stepBadge=(p.steps&&p.steps.length>1)?`<span class="text-[9px] text-gray-600 ml-1">· ${p.steps.length} steps</span>`:'';
    const btn=document.createElement('button');btn.className='w-full text-left px-3 py-1.5 rounded-lg text-sm hover:bg-surface-300 transition-colors preset-btn group relative';
    btn.dataset.key=k;btn.innerHTML=`<div class="font-medium text-xs truncate">${p.name}${judgeBadge}${stepBadge}</div><div class="text-[10px] text-gray-500 truncate">${p.description}</div><span class="hidden group-hover:flex absolute right-1 top-1 gap-0.5"><button onclick="event.stopPropagation();editPreset('${p.id}','${k}')" class="text-gray-500 hover:text-gray-300 text-[10px] px-1">✏️</button><button onclick="event.stopPropagation();removePreset('${p.id}')" class="text-red-500 hover:text-red-400 text-[10px] px-1">✕</button></span>`;
    btn.onclick=()=>selectPreset(k);list.appendChild(btn);
    const opt=document.createElement('option');opt.value=k;opt.textContent=p.name;sel.appendChild(opt);
  }
  sel.onchange=()=>selectPreset(sel.value);populateChainConfigPresets();
}
function selectPreset(key){
  Object.keys(presets).forEach(k=>{const b=document.querySelector(`.preset-btn[data-key="${k}"]`);if(b){b.classList.toggle('bg-surface-300',k===key);b.classList.toggle('ring-1',k===key);b.classList.toggle('ring-cyan-500',k===key)}});
  $('selPreset').value=key;checkReady();
}
function showPresetModal(){$('presetModal').classList.remove('hidden');$('presetModalTitle').textContent='Add Preset';$('presetId').value='';$('presetKey').value='';$('presetName').value='';$('presetDesc').value='';$('presetGrader').value='';$('presetExpected').value='';$('presetRubric').value='';$('presetTestCases').value='';updatePresetGraderHints();$('presetKey').disabled=false;presetSteps=[''];renderPresetSteps()}
function editPreset(id,key){const p=presets[key];if(!p)return;$('presetModal').classList.remove('hidden');$('presetModalTitle').textContent='Edit Preset';$('presetId').value=id;$('presetKey').value=key;$('presetName').value=p.name;$('presetDesc').value=p.description;$('presetGrader').value=p.grader||'';$('presetExpected').value=p.expected_answer||'';$('presetRubric').value=p.rubric||'';$('presetTestCases').value=(p.test_cases&&p.test_cases.length)?JSON.stringify(p.test_cases,null,1):'';updatePresetGraderHints();$('presetKey').disabled=true;presetSteps=(p.steps&&p.steps.length)?[...p.steps]:[p.prompt||''];renderPresetSteps()}
// Placeholder hints per grader for the preset modal's Expected Answer / Rubric inputs.
const GRADER_HINTS={'':['',''],answer:['expected answer, e.g. 9','no config needed'],contains:['comma-separated keywords','no config needed'],json:['no config needed','no config needed'],length:['no config needed','min=1500 or max=500'],code:['no config needed','no config needed'],chrf:['reference translation (exact text)','not used'],refusal:['no config needed','no config needed'],judge:['not used','grading criteria for the judge, empty = default rubric']};
function updatePresetGraderHints(){const h=GRADER_HINTS[$('presetGrader').value]||['',''];$('presetExpected').placeholder=h[0];$('presetRubric').placeholder=h[1]}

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
async function savePreset(){const id=$('presetId').value;const steps=[...document.querySelectorAll('.preset-step-input')].map(t=>t.value.trim()).filter(Boolean);if(!steps.length){alert('At least one step is required');return}const tcRaw=$('presetTestCases').value.trim();let test_cases=[];if(tcRaw){try{test_cases=JSON.parse(tcRaw)}catch(e){alert('Test Cases (JSON) is invalid: '+e.message);return}}const body={key:$('presetKey').value,name:$('presetName').value,prompt:steps[0],description:$('presetDesc').value,grader:$('presetGrader').value,expected_answer:$('presetExpected').value,rubric:$('presetRubric').value,steps,test_cases};if(id){body.id=id;await api('/api/presets/'+id,{method:'PUT',body:JSON.stringify(body)})}else await api('/api/presets',{method:'POST',body:JSON.stringify(body)});closeModal('presetModal');await loadPresets();checkReady()}
async function removePreset(id){if(!confirm('Delete preset?'))return;await api('/api/presets/'+id,{method:'DELETE'});await loadPresets()}

// Endpoints
async function loadEndpoints(){
  const eps=await api('/api/endpoints'),list=$('endpointList'),sel=$('selEndpoint');list.innerHTML='';sel.innerHTML='<option value="">— endpoint —</option>';
  for(const ep of eps){
    const div=document.createElement('div');div.className='group flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm hover:bg-surface-300 cursor-pointer';
    div.innerHTML=`<span class="flex-1 truncate" onclick="selEndpoint('${ep.id}')">${esc(ep.name)}</span><button onclick="editEndpoint('${ep.id}')" class="hidden group-hover:inline text-gray-500 hover:text-gray-300 text-xs">✏️</button><button onclick="removeEndpoint('${ep.id}')" class="hidden group-hover:inline text-red-500 hover:text-red-400 text-xs">🗑️</button>`;
    list.appendChild(div);const opt=document.createElement('option');opt.value=ep.id;opt.textContent=ep.name;sel.appendChild(opt);
  }
  populateChainConfigEndpoints();checkReady();
}
function selEndpoint(id){$('selEndpoint').value=id;onEndpointChange()}
function onEndpointChange(){$('selModel').innerHTML='<option value="">— model —</option>';loadModels();checkReady()}
function showEndpointModal(){$('endpointModal').classList.remove('hidden');$('modalTitle').textContent='Add Endpoint';$('epId').value='';$('epName').value='';$('epUrl').value='';$('epKey').value='';$('epHeaders').value='{}'}
async function saveEndpoint(){const id=$('epId').value,body={name:$('epName').value,base_url:$('epUrl').value,api_key:$('epKey').value,extra_headers:$('epHeaders').value};if(id){body.id=id;await api('/api/endpoints/'+id,{method:'PUT',body:JSON.stringify(body)})}else await api('/api/endpoints',{method:'POST',body:JSON.stringify(body)});closeModal('endpointModal');await loadEndpoints();checkReady()}
async function editEndpoint(id){const ep=(await api('/api/endpoints')).find(e=>e.id===id);if(!ep)return;$('epId').value=ep.id;$('epName').value=ep.name;$('epUrl').value=ep.base_url;$('epKey').value=ep.api_key;$('epHeaders').value=ep.extra_headers;$('endpointModal').classList.remove('hidden');$('modalTitle').textContent='Edit Endpoint'}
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

// Judge (LLM-as-judge) global config — endpoint+model used to grade presets whose grader is 'judge'
function populateJudgeEndpoints(){const sel=$('judgeEndpoint');if(!sel)return;sel.innerHTML='<option value="">— endpoint —</option>';document.querySelectorAll('#selEndpoint option').forEach(o=>{if(o.value){const opt=document.createElement('option');opt.value=o.value;opt.textContent=o.textContent;sel.appendChild(opt)}})}
async function showJudgeModal(){$('judgeModal').classList.remove('hidden');populateJudgeEndpoints();try{const cfg=await api('/api/judge');if(cfg.endpoint_id){$('judgeEndpoint').value=cfg.endpoint_id;await loadJudgeModels();$('judgeModel').value=cfg.model||''}else loadJudgeModels()}catch(e){loadJudgeModels()}}
async function loadJudgeModels(){const epId=$('judgeEndpoint').value,sel=$('judgeModel');if(!epId){sel.innerHTML='<option value="">— pick endpoint first —</option>';return}sel.innerHTML='<option value="">— loading… —</option>';try{const models=await api('/api/models?endpoint_id='+encodeURIComponent(epId));sel.innerHTML='<option value="">— model —</option>';models.forEach(m=>{const o=document.createElement('option');o.value=m.id;o.textContent=m.id;sel.appendChild(o)})}catch(e){sel.innerHTML=`<option value="">⚠ ${esc(e.message)}</option>`}}
async function saveJudge(){const epId=$('judgeEndpoint').value,model=$('judgeModel').value;if(!epId||!model){alert('Pick both an endpoint and a model for the judge.');return}await api('/api/judge',{method:'POST',body:JSON.stringify({endpoint_id:epId,model})});closeModal('judgeModal');const btn=$('btnJudge');btn.textContent='Saved';setTimeout(()=>btn.textContent='⚙ Judge',1500)}
async function testJudge(){
  const epId=$('judgeEndpoint').value,model=$('judgeModel').value,box=$('judgeTestResult'),btn=$('btnTestJudge');
  if(!epId||!model){alert('Pick both an endpoint and a model, then Test.');return}
  btn.disabled=true;const old=btn.textContent;btn.textContent='Testing…';
  box.classList.remove('hidden');box.innerHTML='<span class="text-gray-400">Sending a test grading request…</span>';
  try{
    const r=await api('/api/test-judge',{method:'POST',body:JSON.stringify({})});
    if(r.ok&&r.verdict){
      const dims=Object.entries(r.verdict.dimensions||{}).map(([k,v])=>`${esc(k)}: ${Math.round(Number(v)*100)}%`).join(' · ');
      box.innerHTML=`<div class="text-green-400 font-semibold mb-1">✓ Judge works (score ${Math.round(r.verdict.overall*100)}%)</div>`
        +(dims?`<div class="text-gray-400 mb-1">${dims}</div>`:'')
        +(r.verdict.rationale?`<div class="text-gray-300 mb-1">${esc(r.verdict.rationale)}</div>`:'')
        +`<details class="text-gray-500"><summary class="cursor-pointer">raw reply</summary><pre class="whitespace-pre-wrap max-h-40 overflow-y-auto mt-1">${esc(r.raw_excerpt||'')}</pre></details>`;
    }else{
      box.innerHTML=`<div class="text-red-400 font-semibold mb-1">✕ Judge test failed</div><div class="text-gray-300 mb-1">${esc(r.error||'Unknown error')}</div>`
        +(r.raw_excerpt?`<details class="text-gray-500"><summary class="cursor-pointer">raw reply</summary><pre class="whitespace-pre-wrap max-h-40 overflow-y-auto mt-1">${esc(r.raw_excerpt)}</pre></details>`:'')
        +'<div class="text-gray-500 mt-1">Tip: reasoning models may need a larger judge budget, or the model may not follow the JSON verdict format.</div>';
    }
  }catch(e){box.innerHTML=`<div class="text-red-400">Test failed: ${esc(e.message)}</div>`}
  finally{btn.disabled=false;btn.textContent=old}
}
async function disableJudge(){if(!confirm('Disable judge grading? Presets with grader judge will stay ungraded.'))return;await api('/api/judge',{method:'POST',body:JSON.stringify({endpoint_id:'',model:''})});closeModal('judgeModal')}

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
  const br=data.benchmark_result;
  let metrics=br?` · ${fmtDec(br.tokens_per_second)} tok/s · ${fmtMs(br.total_time_ms)}`:'';
  if(br&&br.quality_score!=null)metrics+=` · <span class="${qualityCls(br.quality_score)}">Q ${Math.round(br.quality_score*100)}%</span>`;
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
    else{renderRunResult(res)}}
  catch(e){$('panel-dashboard').innerHTML=`<div class="text-center py-24 text-red-400"><p class="text-lg">Error</p><p class="text-sm mt-1">${esc(e.message)}</p></div>`}
  finally{running=false;checkReady();$('btnRun').textContent='Run'}
}

// Post-run summary: stats + quality (incl. the judge's opinion) without losing the response
function renderRunResult(res){const stats=[{l:'TTFT',v:fmtMs(res.time_to_first_token_ms)},{l:'Total',v:fmtSec(res.total_time_ms)},{l:'Tok/s',v:fmtDec(res.tokens_per_second)},{l:'Tokens',v:fmtNum(res.completion_tokens)},{l:'Quality',v:fmtPct(res.quality_score),c:qualityCls(res.quality_score)}].map(s=>`<div class="bg-surface-200 border border-surface-300 rounded-xl p-3 text-center"><div class="text-lg font-bold ${s.c||'text-cyan-400'}">${s.v}</div><div class="text-[10px] text-gray-500">${s.l}</div></div>`).join('');
const q=(res.quality_score!=null)?`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4 mt-3">${qualityHtml(res)}</div>`:'';
$('panel-dashboard').innerHTML=`<div class="max-w-3xl mx-auto space-y-4 fade-in"><div class="flex items-center justify-between"><h2 class="text-lg font-semibold">Benchmark Result</h2><button onclick="loadDashboard()" class="px-3 py-1.5 text-xs bg-surface-200 hover:bg-surface-300 border border-surface-400 rounded-lg">← Dashboard</button></div><div class="text-xs text-gray-500">${esc(res.model)} · ${esc(res.preset_name)} · ${fmt(res.created_at)}</div><div class="grid grid-cols-2 md:grid-cols-5 gap-3">${stats}</div>${q}<div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h4 class="text-xs font-semibold text-gray-400 uppercase mb-1">Response</h4><div class="text-sm text-gray-200 whitespace-pre-wrap leading-relaxed max-h-72 overflow-y-auto">${esc(res.response||'')}</div></div><button onclick="showDetail('${res.id}')" class="px-3 py-1.5 text-xs bg-cyan-600 hover:bg-cyan-500 text-white rounded-lg">Open full details</button></div>`}

// Dashboard
async function loadDashboard(){
  historyFilterSrc=null; // new runs may have added models/presets
  const[summary,bestWorst]=await Promise.all([api('/api/summary'),api('/api/best-worst')]);
  const panel=$('panel-dashboard'),s=summary;
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-5 fade-in">
    <div class="grid grid-cols-2 md:grid-cols-5 gap-3">
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-cyan-400">${s.total_runs||0}</div><div class="text-xs text-gray-500 mt-1">Total Runs</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-blue-400">${s.avg_latency_ms?s.avg_latency_ms.toFixed(0)+' ms':'—'}</div><div class="text-xs text-gray-500 mt-1">Avg Latency</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-green-400">${s.avg_ttfb_ms?s.avg_ttfb_ms.toFixed(0)+' ms':'—'}</div><div class="text-xs text-gray-500 mt-1">Avg TTFT</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold text-amber-400">${s.avg_tps?s.avg_tps.toFixed(1)+' tok/s':'—'}</div><div class="text-xs text-gray-500 mt-1">Avg Throughput</div></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold ${qualityCls(s.avg_quality)}">${fmtPct(s.avg_quality)}</div><div class="text-xs text-gray-500 mt-1">Avg Quality</div></div>
    </div>`+buildBestWorst(bestWorst)+buildModelTable(s)+buildPresetQualityTable(s);
}
function buildBestWorst(bw){
  if(!bw||!Object.keys(bw).length)return '';
  const items=[{l:'Throughput',b:bw.best_tps,w:bw.worst_tps,m:'tokens_per_second'},{l:'Latency',b:bw.best_latency,w:bw.worst_latency,m:'total_time_ms'},{l:'TTFT',b:bw.best_ttfb,w:bw.worst_ttfb,m:'time_to_first_token_ms'}].filter(x=>x.b||x.w);
  return `<div class="grid grid-cols-1 md:grid-cols-3 gap-3">${items.map(i=>`<div class="bg-surface-200 border border-surface-300 rounded-xl p-3"><h4 class="text-xs font-semibold text-gray-400 uppercase mb-2">${i.l}</h4><div class="grid grid-cols-2 gap-2">${i.b?`<div class="rounded-lg p-2 badge-best"><div class="text-xs font-medium">${fmtDec(i.b[i.m],1)}</div><div class="text-[10px] text-gray-500 truncate">${esc(i.b.model.split('/').pop())}</div></div>`:''}${i.w?`<div class="rounded-lg p-2 badge-worst"><div class="text-xs font-medium">${fmtDec(i.w[i.m],1)}</div><div class="text-[10px] text-gray-500 truncate">${esc(i.w.model.split('/').pop())}</div></div>`:''}</div></div>`).join('')}</div>`;
}
function buildModelTable(s){
  if(!s.model_stats?.length)return '<div class="bg-surface-200 border border-surface-300 rounded-xl p-12 text-center"><p class="text-sm text-gray-500">Run a benchmark to see stats</p></div>';
  return `<div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden"><div class="px-4 py-3 border-b border-surface-300"><h3 class="text-xs font-semibold text-gray-400 uppercase">Model Averages</h3></div><div class="overflow-x-auto"><table class="w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80"><th class="text-left px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Model</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Runs</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Latency</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg TTFT</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Tok/s</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Quality</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Min Lat</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Max Lat</th></tr></thead><tbody class="divide-y divide-surface-300/50">${s.model_stats.map(m=>`<tr class="hover:bg-surface-300/50"><td class="px-4 py-2 text-xs font-medium">${esc(m.model.split('/').pop())}</td><td class="px-4 py-2 text-xs text-right">${m.count}</td><td class="px-4 py-2 text-xs text-right">${(m.avg_latency_ms||0).toFixed(0)}ms</td><td class="px-4 py-2 text-xs text-right">${(m.avg_ttfb_ms||0).toFixed(0)}ms</td><td class="px-4 py-2 text-xs text-right text-cyan-400 font-medium">${(m.avg_tps||0).toFixed(1)}</td><td class="px-4 py-2 text-xs text-right ${qualityCls(m.avg_quality)}">${fmtPct(m.avg_quality)}</td><td class="px-4 py-2 text-xs text-right text-green-400">${(m.min_latency||0).toFixed(0)}ms</td><td class="px-4 py-2 text-xs text-right text-red-400">${(m.max_latency||0).toFixed(0)}ms</td></tr>`).join('')}</tbody></table></div></div>`;
}
// Per-preset aggregates (Phase 4): quality/throughput/latency per preset, hidden when there are no runs.
function buildPresetQualityTable(s){
  if(!s.preset_stats?.length)return '';
  return `<div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden"><div class="px-4 py-3 border-b border-surface-300"><h3 class="text-xs font-semibold text-gray-400 uppercase">Quality by Preset</h3></div><div class="overflow-x-auto"><table class="w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80"><th class="text-left px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Preset</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Runs</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Quality</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Tok/s</th><th class="text-right px-4 py-2 text-xs font-semibold text-gray-400 uppercase">Avg Latency</th></tr></thead><tbody class="divide-y divide-surface-300/50">${s.preset_stats.map(p=>`<tr class="hover:bg-surface-300/50"><td class="px-4 py-2 text-xs font-medium">${esc(p.preset)}</td><td class="px-4 py-2 text-xs text-right">${p.count}</td><td class="px-4 py-2 text-xs text-right ${qualityCls(p.avg_quality)}">${fmtPct(p.avg_quality)}</td><td class="px-4 py-2 text-xs text-right text-cyan-400 font-medium">${p.avg_tps!=null?p.avg_tps.toFixed(2):'—'}</td><td class="px-4 py-2 text-xs text-right">${p.avg_latency_ms!=null?p.avg_latency_ms.toFixed(0)+'ms':'—'}</td></tr>`).join('')}</tbody></table></div></div>`;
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
  const cl={created_at:'Date',endpoint_name:'Endpoint',model:'Model',preset_name:'Preset',total_time_ms:'Latency',time_to_first_token_ms:'TTFT',tokens_per_second:'Tok/s',quality_score:'Quality',completion_tokens:'Tokens',output_length:'Len'},lc=['created_at','endpoint_name','model','preset_name'];
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-4 fade-in"><div class="flex items-center justify-between"><h2 class="text-lg font-semibold">History (${allResults.length} runs)</h2><div class="flex gap-2"><button onclick="historyFilterSrc=null;loadHistory()" class="px-3 py-1.5 text-xs bg-surface-200 hover:bg-surface-300 border border-surface-400 rounded-lg">↻ Refresh</button><button onclick="regradeResults()" class="px-3 py-1.5 text-xs bg-amber-900/30 hover:bg-amber-900/50 border border-amber-800/50 text-amber-400 rounded-lg">Re-grade All</button><button onclick="clearAllResults()" class="px-3 py-1.5 text-xs bg-red-900/30 hover:bg-red-900/50 border border-red-800/50 text-red-400 rounded-lg">Clear All</button></div></div><div class="flex flex-wrap gap-3"><select id="filterModel" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs"><option value="">All Models</option></select><select id="filterPreset" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs"><option value="">All Presets</option></select><select id="filterEndpoint" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs"><option value="">All Endpoints</option></select><input type="date" id="filterFrom" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs" title="From"><input type="date" id="filterTo" onchange="loadHistory()" class="bg-surface-200 border border-surface-400 rounded-lg px-3 py-1.5 text-xs" title="To"></div><div class="bg-surface-200 border border-surface-300 rounded-xl overflow-hidden"><div class="overflow-x-auto"><table class="sortable w-full text-sm"><thead><tr class="border-b border-surface-300 bg-surface/80">${Object.keys(cl).map(c=>`<th class="text-${lc.includes(c)?'left':'right'} px-4 py-2 text-xs font-semibold text-gray-400 uppercase" onclick="handleSort('${c}')">${cl[c]}${sortCol===c?(sortDir==='asc'?' ▲':' ▼'):''}</th>`).join('')}<th class="px-4 py-2"></th></tr></thead><tbody class="divide-y divide-surface-300/50">${sorted.length?sorted.map(r=>`<tr class="hover:bg-surface-300/50"><td class="px-4 py-2 text-xs text-gray-300">${r.success?'':`<span class="text-red-400" title="${esc(r.error||'failed').replace(/"/g,'&quot;')}">⚠ </span>`}${fmt(r.created_at)}</td><td class="px-4 py-2 text-xs">${esc(r.endpoint_name)}</td><td class="px-4 py-2 text-xs font-medium">${esc(r.model)}</td><td class="px-4 py-2 text-xs text-gray-400">${esc(r.preset_name)}</td><td class="px-4 py-2 text-xs text-right">${fmtSec(r.total_time_ms)}</td><td class="px-4 py-2 text-xs text-right">${fmtMs(r.time_to_first_token_ms)}</td><td class="px-4 py-2 text-xs text-right text-cyan-400 font-medium">${fmtDec(r.tokens_per_second)}</td><td class="px-4 py-2 text-xs text-right ${qualityCls(r.quality_score)}" title="${esc(qualityTip(r)).replace(/"/g,'&quot;')}">${fmtPct(r.quality_score)}</td><td class="px-4 py-2 text-xs text-right">${fmtNum(r.completion_tokens)}</td><td class="px-4 py-2 text-xs text-right">${fmtNum(r.output_length)}</td><td class="px-4 py-2 text-right whitespace-nowrap"><button onclick="toggleResultRow('${r.id}')" class="text-gray-400 hover:text-cyan-300 text-xs mr-2" title="Show results inline">Results</button><button onclick="showDetail('${r.id}')" class="text-cyan-400 hover:text-cyan-300 text-xs mr-2">View</button><button onclick="deleteResult('${r.id}')" class="text-red-500 hover:text-red-400 text-xs">✕</button></td></tr><tr id="xrow-${r.id}" class="hidden"><td colspan="11" class="px-4 py-2 bg-surface-300/20"><div class="text-xs text-gray-500">Loading…</div></td></tr>`).join(''):'<tr><td colspan="11" class="text-center py-12 text-gray-600 text-sm">No results</td></tr>'}</tbody></table></div></div></div>`;
}
function handleSort(c){if(sortCol===c)sortDir=sortDir==='asc'?'desc':'asc';else{sortCol=c;sortDir='desc'}renderHistoryTable()}
// Human-readable highlights for the graded result's quality_detail object.
const QUALITY_DETAIL_LABELS={extracted:'Extracted answer',last_number:'Last number',best_similarity:'Similarity',found:'Found keywords',missing:'Missing keywords',parsed_type:'Parsed JSON',length:'Response chars',blocks:'Code blocks',parsed:'Parsed blocks',syntax_errors:'Syntax errors',refusal_phrases:'Refusal phrases',error:'Error'};
function parseQualityDetail(r){let d=r.quality_detail||{};if(typeof d==='string'){try{d=JSON.parse(d)}catch(e){d={}}}return d&&typeof d==='object'?d:{}}
function qualityTip(r){if(r.quality_score==null)return'Not graded (no grader on this preset, or judge grading failed)';const d=parseQualityDetail(r);if(r.grader_type==='judge')return 'Judge: '+(d.judge_model||'?')+(d.rationale?'\n'+d.rationale:'');const parts=Object.entries(QUALITY_DETAIL_LABELS).filter(([k])=>d[k]!=null).map(([k,l])=>{const v=Array.isArray(d[k])?(d[k].length?d[k].join(', '):'none'):d[k];return l+': '+v});return 'Grader: '+(r.grader_type||'')+(parts.length?'\n'+parts.join('\n'):'')}
function qualityHtml(r){const d=parseQualityDetail(r);const head=`<div class="flex items-center gap-2 mb-2"><span class="text-xs font-semibold text-gray-400 uppercase">Quality</span><span class="text-[10px] bg-cyan-500/20 text-cyan-400 px-1.5 py-0.5 rounded">${esc(r.grader_type||'—')}</span><span class="text-sm font-bold ${qualityCls(r.quality_score)}">${fmtPct(r.quality_score)}</span></div>`;
if(r.grader_type==='judge'){const dims=(d.dimensions&&typeof d.dimensions==='object'&&!Array.isArray(d.dimensions))?Object.entries(d.dimensions).map(([k,v])=>{const pct=Math.round(Number(v)*100),cls=qualityCls(Number(v));return`<div class="flex items-center gap-2"><span class="text-xs text-gray-400 w-32 truncate" title="${esc(k)}">${esc(k)}</span><div class="flex-1 h-1.5 bg-surface-300 rounded overflow-hidden"><div class="h-full rounded" style="width:${pct}%;background:${Q_BAR_COLORS[cls]||'#06b6d4'}"></div></div><span class="text-xs ${cls} w-10 text-right">${pct}%</span></div>`}).join(''):'';
return head+(dims?`<div class="space-y-1 mb-1.5">${dims}</div>`:'')+(d.rationale?`<div class="mt-1"><div class="text-[10px] font-semibold text-gray-500 uppercase mb-0.5">Judge opinion</div><p class="text-xs text-gray-300 leading-relaxed">${esc(d.rationale)}</p></div>`:'')+(d.judge_model?`<div class="text-[10px] text-gray-600 mt-1.5">judge: ${esc(d.judge_model)}${d.judge_endpoint?' via '+esc(d.judge_endpoint):''}</div>`:'')}
const pairs=Object.entries(QUALITY_DETAIL_LABELS).filter(([k])=>d[k]!=null).map(([k,l])=>{const v=Array.isArray(d[k])?(d[k].length?d[k].join(', '):'none'):d[k];return`<div class="text-xs"><span class="text-gray-500">${l}:</span> <span class="text-gray-300">${esc(String(v))}</span></div>`}).join('');
let tests='';const t=d.tests;if(t&&Array.isArray(t.results)&&t.results.length){const lines=t.results.map(x=>{if(!x)return'';const ok=!!x.ok;return`<div class="text-xs"><span class="${ok?'text-green-400':'text-red-400'}">${ok?'PASS':'FAIL'}</span> <span class="text-gray-300">${esc(String(x.name||x.call||''))}</span>${(!ok&&x.got!=null&&x.got!=='')?` <span class="text-gray-500">(got: ${esc(String(x.got))})</span>`:''}</div>`}).join('');tests+=`<div class="mt-1.5 space-y-0.5">${lines}</div>`;if(typeof t.pass_rate==='number')tests+=`<div class="text-xs mt-1"><span class="text-gray-500">Tests:</span> <span class="text-gray-300">${t.results.filter(x=>x&&x.ok).length}/${t.results.length} passed</span></div>`}
if(t&&t.error)tests+=`<div class="text-xs text-gray-500 mt-1">${esc(String(t.error))}</div>`;
return head+(pairs?`<div class="flex flex-wrap gap-x-4 gap-y-0.5">${pairs}</div>`:'')+(tests?`<div class="mt-2">${tests}</div>`:'')}
function renderQualityDetail(r){const el=$('detailQuality');if(!el)return;if(r.quality_score==null){el.classList.add('hidden');el.innerHTML='';return}el.innerHTML=qualityHtml(r);el.classList.remove('hidden')}
// Inline "Results" expander in History: lazily fetches the full result and
// renders quality (incl. the judge's opinion), steps, prompt and response.
async function toggleResultRow(id){const row=$('xrow-'+id);if(!row)return;const inner=row.querySelector('div');if(!row.dataset.loaded){row.dataset.loaded='1';try{const full=await api('/api/results/'+id);inner.innerHTML=renderResultPanel(full)}catch(e){inner.innerHTML='<span class="text-red-400 text-xs">Failed to load: '+esc(e.message)+'</span>'}}row.classList.toggle('hidden')}
function renderResultPanel(r){const q=(r.quality_score!=null)?`<div class="bg-surface rounded-lg p-3 mb-2">${qualityHtml(r)}</div>`:'<div class="text-xs text-gray-600 mb-2">Not graded — this preset has no grader (or judge grading failed).</div>';
const steps=(r.steps&&r.steps.length>1)?`<div class="mb-2 space-y-1">${r.steps.map((s,i)=>`<div class="bg-surface rounded-lg p-2"><div class="text-[10px] font-semibold text-gray-500 uppercase mb-0.5">Step ${i+1}</div><p class="text-xs text-gray-400 whitespace-pre-wrap mb-1">${esc(s.prompt)}</p><div class="text-xs text-gray-300 whitespace-pre-wrap">${esc(s.response)}</div></div>`).join('')}</div>`:'';
return `<div class="p-3">${q}${steps}<div class="bg-surface rounded-lg p-2 mb-1"><div class="text-[10px] font-semibold text-gray-500 uppercase mb-0.5">Prompt</div><p class="text-xs text-gray-400 whitespace-pre-wrap">${esc(r.prompt||'')}</p></div><div class="flex items-start justify-between gap-2 bg-surface rounded-lg p-2"><div class="flex-1 min-w-0"><div class="text-[10px] font-semibold text-gray-500 uppercase mb-0.5">Response</div><div class="text-xs text-gray-300 whitespace-pre-wrap max-h-60 overflow-y-auto">${esc(r.response||'')}</div></div><button onclick="toggleResultRow('${r.id}')" class="text-gray-500 hover:text-gray-300 text-xs shrink-0">✕ Close</button></div></div>`}
async function showDetail(id){const r=await api('/api/results/'+id);$('detailTitle').textContent=r.endpoint_name+' / '+r.model;$('detailMeta').textContent=r.preset_name+' · '+fmt(r.created_at);$('detailStats').innerHTML=[{l:'TTFT',v:fmtMs(r.time_to_first_token_ms)},{l:'Total',v:fmtSec(r.total_time_ms)},{l:'Tok/s',v:fmtDec(r.tokens_per_second)},{l:'Tokens',v:fmtNum(r.completion_tokens)},{l:'Output',v:(r.output_length||0).toLocaleString()+' ch'},{l:'Quality',v:fmtPct(r.quality_score),c:qualityCls(r.quality_score)}].map(s=>`<div class="bg-surface rounded-lg p-2 text-center"><div class="text-base font-bold ${s.c||'text-cyan-400'}">${s.v}</div><div class="text-xs text-gray-500">${s.l}</div></div>`).join('');renderQualityDetail(r);const ds=$('detailSteps');if(r.steps&&r.steps.length>1){ds.classList.remove('hidden');ds.innerHTML=r.steps.map((s,i)=>`<div class="bg-surface rounded-lg p-3"><h4 class="text-xs font-semibold text-gray-400 uppercase mb-1">Step ${i+1} Prompt</h4><p class="text-sm text-gray-300 whitespace-pre-wrap mb-2">${esc(s.prompt)}</p><h4 class="text-xs font-semibold text-gray-400 uppercase mb-1">Step ${i+1} Response</h4><div class="text-sm text-gray-200 whitespace-pre-wrap leading-relaxed">${esc(s.response)}</div></div>`).join('')}else{ds.classList.add('hidden');ds.innerHTML=''}$('detailPrompt').textContent=r.prompt;$('detailResponse').textContent=r.response;$('detailModal').classList.remove('hidden')}
async function deleteResult(id){await api('/api/results/'+id,{method:'DELETE'});historyFilterSrc=null;loadHistory()}
async function clearAllResults(){if(!confirm('Clear all?'))return;await api('/api/results',{method:'DELETE'});historyFilterSrc=null;loadHistory()}
async function regradeResults(){
  if(!confirm('Re-grade ALL stored results? Judge-graded presets will make one LLM call per result and this can take minutes.'))return;
  const r=await api('/api/regrade',{method:'POST',body:JSON.stringify({})});
  alert(`Re-graded ${r.updated}/${r.total} results (${r.skipped} skipped, ${r.failed} failed).`);
  historyFilterSrc=null;loadHistory();
}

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
  const metrics=[{k:'total_time_ms',l:'Latency',f:v=>fmtSec(v)},{k:'time_to_first_token_ms',l:'TTFT',f:v=>fmtMs(v)},{k:'tokens_per_second',l:'Tok/s',f:v=>fmtDec(v)},{k:'quality_score',l:'Quality',f:v=>fmtPct(v)},{k:'completion_tokens',l:'Tokens',f:v=>fmtNum(v)},{k:'output_length',l:'Length',f:v=>fmtNum(v)}];
  const colors=['text-cyan-400','text-amber-400','text-green-400','text-pink-400','text-blue-400','text-purple-400'];
  el.innerHTML=`<div class="mt-6 space-y-4 fade-in"><h3 class="text-sm font-semibold text-gray-300">Comparison</h3><div class="grid grid-cols-1 md:grid-cols-${Math.min(results.length,4)} gap-4">${results.map((r,i)=>{
    let bc=0;metrics.forEach(m=>{if(r[m.k]==null)return;const vals=results.map(x=>x[m.k]).filter(v=>v!=null).map(Number);if(!vals.length)return;const v=Number(r[m.k]);if(v===Math.max(...vals)||v===Math.min(...vals))bc++});
    return`<div class="comparison-card bg-surface-200 border border-surface-300 rounded-xl p-4 ${bc>0?'ring-1 ring-cyan-500/30':''}"><div class="flex items-center justify-between mb-3"><h4 class="font-semibold ${colors[i%colors.length]} text-sm">${esc(r.model.split('/').pop())}</h4>${bc>0?'<span class="text-[10px] bg-cyan-500/20 text-cyan-400 px-1.5 py-0.5 rounded">best×'+bc+'</span>':''}</div><div class="text-[10px] text-gray-500 mb-3">${esc(r.endpoint_name)} · ${esc(r.preset_name)}<br>${fmt(r.created_at)}</div>${metrics.map(m=>`<div class="flex justify-between py-1 border-b border-surface-300/50 text-xs"><span class="text-gray-400">${m.l}</span><span class="font-medium ${colors[i%colors.length]}">${m.f(r[m.k])}</span></div>`).join('')}</div>`;
  }).join('')}</div></div>`;
}

// Charts / Trends
// Rotating point colors for the Quality-vs-Speed scatter (one color per model).
const PALETTE=['#06b6d4','#f59e0b','#22c55e','#ec4899','#8b5cf6','#3b82f6','#ef4444','#14b8a6'];
async function loadCharts(){
  const summary=await api('/api/summary'),latest=await api('/api/latest');
  const trends=await api('/api/trends?group_by=day');
  renderCharts(summary,latest,trends);
}
async function renderCharts(summary,latest,trends){
  const panel=$('panel-charts');const old=Object.values(chartInstances);chartInstances={};old.forEach(c=>{try{c.destroy()}catch(e){}});
  const graded=(await api('/api/history?limit=500')).filter(r=>r.quality_score!=null);
  const byModel={};graded.forEach(r=>{(byModel[r.model]=byModel[r.model]||[]).push(r)});
  const scatterDatasets=Object.entries(byModel).map(([model,rows],i)=>({label:model.split('/').pop(),data:rows.map(r=>({x:r.tokens_per_second,y:Math.round(r.quality_score*100),model,preset:r.preset_name})),pointRadius:5,backgroundColor:PALETTE[i%PALETTE.length]}));
  const scatterCard=graded.length?`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><div class="flex items-center justify-between mb-3"><h3 class="text-xs font-semibold text-gray-400 uppercase">Quality vs Speed</h3><span class="text-[10px] text-gray-500">${graded.length} graded</span></div><canvas id="chartScatter"></canvas></div>`:`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Quality vs Speed</h3><div class="h-[220px] flex items-center justify-center"><p class="text-sm text-gray-500">No graded runs yet</p></div></div>`;
  const cards=[{l:'Total Runs',v:summary.total_runs||0,c:'text-cyan-400'},{l:'Avg Latency',v:summary.avg_latency_ms?summary.avg_latency_ms.toFixed(0)+' ms':'—',c:'text-blue-400'},{l:'Avg TTFT',v:summary.avg_ttfb_ms?summary.avg_ttfb_ms.toFixed(0)+' ms':'—',c:'text-green-400'},{l:'Avg Throughput',v:summary.avg_tps?summary.avg_tps.toFixed(1)+' tok/s':'—',c:'text-amber-400'}];
  panel.innerHTML=`<div class="max-w-7xl mx-auto space-y-4 fade-in">
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3">${cards.map(c=>`<div class="bg-surface-200 border border-surface-300 rounded-xl p-4 text-center"><div class="text-2xl font-bold ${c.c}">${c.v}</div><div class="text-xs text-gray-500 mt-1">${c.l}</div></div>`).join('')}</div>
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Latency Trend (ms)</h3><canvas id="chartLatency"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Throughput Trend (tok/s)</h3><canvas id="chartThroughput"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">TTFT Trend (ms)</h3><canvas id="chartTTFT"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Runs Over Time</h3><canvas id="chartRuns"></canvas></div>
      <div class="bg-surface-200 border border-surface-300 rounded-xl p-4"><h3 class="text-xs font-semibold text-gray-400 uppercase mb-3">Quality Trend (%)</h3><canvas id="chartQuality"></canvas></div>
      <div id="scatterCardWrap">${scatterCard}</div>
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
  chartInstances.quality=new Chart(gc('chartQuality'),{type:'line',data:{labels,datasets:[{label:'Quality (%)',data:reversed.map(r=>r.quality_score!=null?Math.round(r.quality_score*100):null),borderColor:'#ec4899',backgroundColor:'rgba(236,72,153,0.1)',fill:true,tension:0.3,pointRadius:3,pointBackgroundColor:'#ec4899'}]},options:bo});
  if(graded.length)chartInstances.scatter=new Chart(gc('chartScatter'),{type:'scatter',data:{datasets:scatterDatasets},options:{...bo,plugins:{...bo.plugins,tooltip:{callbacks:{title:items=>{const raw=items[0]&&items[0].raw;return raw?raw.model:''},label:item=>`${item.raw.preset}: ${item.parsed.y}% @ ${item.parsed.x} tok/s`}}},scales:{x:{...bo.scales.x,title:{display:true,text:'tok/s',color:'#6b7280',font:{size:10}}},y:{...bo.scales.y,min:0,max:100,title:{display:true,text:'quality %',color:'#6b7280',font:{size:10}}}}}});
  if(trends?.length){
    const tLabels=trends.map(t=>t.period),tCounts=trends.map(t=>t.count);
    chartInstances.runs=new Chart(gc('chartRuns'),{type:'bar',data:{labels:tLabels,datasets:[{label:'Runs',data:tCounts,backgroundColor:'rgba(139,92,246,0.6)',borderColor:'#8b5cf6',borderWidth:1}]},options:bo});
  }
}
