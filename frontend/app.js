/* ModelHub 前端主逻辑：纯原生 JS，无构建步骤。由 Hub 后端以静态文件方式托管。 */
const MOD={
  llm:{n:'语言',c:'#5E9FE8'}, rag:{n:'嵌入 / 重排',c:'#EAC26B'}, asr:{n:'语音识别',c:'#72BC8F'},
  tts:{n:'语音合成',c:'#4FB9C9'}, audio:{n:'音频处理',c:'#DF84A8'}, vision:{n:'视觉',c:'#BF8EDA'}, gen:{n:'生成',c:'#DE9255'},
};
const ST={running:'推理中',idle:'已加载 · 空闲',loading:'加载中',stopped:'未启用',error:'加载失败',unconfigured:'待配置'};
const APP_COLORS=['#7C5CC4','#2F7ED8','#C2702E','#2F9E6B','#B4487A','#3A8F9E','#8A6D1F'];
const VIEWS={overview:['总览',''],apps:['调用方','管理哪些软件可以调用本地模型'],logs:['日志','模型加载、调用和错误记录'],settings:['设置','网关、显存策略与模型目录']};
let API, ov=null, models=[], apps=[], logs=[], settings=null;
let filt='all', sfilt='all', sel=null, q='', logKind='all', view='overview';
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const loaded=m=>['running','idle','loading'].includes(m.status);
const appColor=id=>APP_COLORS[[...id].reduce((a,c)=>a+c.charCodeAt(0),0)%APP_COLORS.length];
const appById=id=>apps.find(a=>a.id===id)||{id,name:id};
const short=n=>{const c=[...n.replace(/[^\p{L}\p{N}]/gu,'')];return /[\u4e00-\u9fff]/.test(c[0]||'')?c[0]:c.slice(0,2).join('')};
const av=(id,cls='av')=>{const a=appById(id);return `<span class="${cls}" style="background:${appColor(id)}" title="${esc(a.name)}">${esc(short(a.name))}</span>`};
const pill=s=>`<span class="pill st-${s}"><span class="dot"></span>${ST[s]||s}</span>`;
const ico=m=>`<div class="mico" style="background:${(MOD[m.modality]||MOD.llm).c}" aria-hidden="true">${esc(short(m.name.replace(/[^A-Za-z]/g,'')||m.name))}</div>`;
const fmtAgo=s=>s<60?`${s} 秒前`:s<3600?`${Math.round(s/60)} 分钟前`:s<86400?`${Math.round(s/3600)} 小时前`:'很久以前';
function toast(t){const e=$('#toast');e.textContent=t;e.classList.add('show');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('show'),2400)}
async function safe(fn,ok){try{const r=await fn();if(ok)toast(ok);return r}catch(e){toast(e.message||'操作失败')}}

/* ---------- 数据 ---------- */
async function refresh(){
  try{
    [ov,models,apps]=await Promise.all([API.overview(),API.models(),API.apps()]);
    logs=await API.logs({limit:100});
    if(!sel||!models.find(m=>m.id===sel))sel=(models.find(m=>m.status==='running')||models[0]||{}).id;
    render();
  }catch(e){$('#banner').innerHTML=`<div class="banner" style="background:var(--red-s);color:var(--red)"><b>无法连接 Hub 后端</b>${esc(e.message)}</div>`}
}

/* ---------- 渲染：通用 ---------- */
function render(){
  document.querySelectorAll('.view').forEach(v=>v.classList.toggle('on',v.id==='v-'+view));
  document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('on',n.dataset.v===view));
  $('#vTitle').textContent=VIEWS[view][0];
  $('#vSub').textContent=view==='overview'&&ov?`${ov.gpu.name} · ${ov.gpu.total_gb} GB　|　CPU ${ov.cpu_pct}% · 内存 ${ov.ram.used_gb}/${ov.ram.total_gb} GB`:VIEWS[view][1];
  $('#banner').innerHTML=API.mock?'<div class="banner"><b>演示模式</b>未连接 Hub 后端，当前显示的是示例数据（见 frontend/mock.js）。</div>':'';
  $('#navModels').textContent=models.length; $('#navApps').textContent=apps.length;
  if(ov){$('#gwUrl').textContent=ov.gateway.url.replace(/^https?:\/\//,'');$('#gwPill').className='pill '+(ov.gateway.online?'st-running':'st-error');$('#gwPill').lastChild.textContent=ov.gateway.online?'网关在线':'网关离线'}
  document.querySelectorAll('#scan,#addModel').forEach(b=>b.style.display=view==='overview'?'':'none');
  ({overview:renderOverview,apps:renderApps,logs:renderLogs,settings:renderSettings})[view]();
}

/* ---------- 总览 ---------- */
function gpuProcesses(){const seen=new Set();return models.filter(m=>m.device==='gpu'&&loaded(m)&&!seen.has(m.process)&&seen.add(m.process))}
function renderOverview(){
  if(!ov)return;
  const g=ov.gpu, P=gpuProcesses();
  $('#gpuName').textContent='显存占用 · '+g.name;
  $('#vramFree').textContent=`剩余 ${g.free_gb} GB`;
  $('#vramV').innerHTML=`${g.used_gb}<small>/ ${g.total_gb} GB</small>`;
  $('#vramBar').innerHTML=P.map(m=>`<span style="width:${m.vram_gb/g.total_gb*100}%;background:${MOD[m.modality].c};${m.status==='loading'?'opacity:.5':''}" title="${esc(m.name)} ${m.vram_gb} GB"></span>`).join('')+`<span style="width:${g.other_gb/g.total_gb*100}%;background:var(--muted);opacity:.35" title="系统/其他程序"></span>`;
  $('#vramLegend').innerHTML=P.map(m=>`<span><i style="background:${MOD[m.modality].c}"></i>${esc(m.name)} ${m.vram_gb} GB</span>`).join('')+`<span><i style="background:var(--muted);opacity:.35"></i>系统/其他 ${g.other_gb} GB</span>`;
  $('#kInst').textContent=ov.models_total; $('#kDisk').textContent=`占用磁盘 ${ov.disk_total_gb} GB`;
  const procs=new Set(models.filter(loaded).map(m=>m.process)).size, run=models.filter(m=>m.status==='running').length;
  $('#kRun').innerHTML=`${procs}<small>个进程已加载</small>`;
  const idle=models.filter(m=>m.status==='idle'&&m.ttl_s>0).sort((a,b)=>a.idle_unload_in_s-b.idle_unload_in_s);
  $('#kRunD').textContent=`${run} 个模型推理中`+(idle.length?` · ${idle.length} 个空闲，最早 ${Math.ceil(idle[0].idle_unload_in_s/60)} 分钟后卸载`:'');
  $('#kApps').textContent=ov.active_apps; $('#kReq').textContent=`过去 1 分钟 ${ov.req_last_min} 次请求`;
  renderTabs(); renderList(); renderDetail(); renderAppsMini(); renderLogList('#logMini',logs.slice(0,6));
}
function renderTabs(){
  const cnt=k=>models.filter(m=>k==='all'||m.modality===k).length;
  $('#tabs').innerHTML=[['all','全部'],...Object.entries(MOD).map(([k,v])=>[k,v.n])].filter(([k])=>cnt(k)).map(([k,n])=>`<button role="tab" aria-selected="${filt===k}" class="tab ${filt===k?'on':''}" data-k="${k}">${k!=='all'?`<i style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${MOD[k].c};margin-right:6px"></i>`:''}${n}<span class="c">${cnt(k)}</span></button>`).join('');
}
function resCell(m){
  if(m.device==='cpu')return loaded(m)?`内存 ${m.ram_est_gb??'—'} GB<span class="dev">CPU</span>`:`<span class="muted">CPU 运行</span>`;
  return loaded(m)?`${m.vram_gb} GB<div class="mini"><span style="width:${Math.min(100,m.vram_gb/(ov?.gpu.total_gb||16)*100)}%"></span></div>`:`<span class="muted">需 ${m.vram_est_gb} GB</span>`;
}
function actBtn(m){
  if(m.status==='running'||m.status==='idle')return `<button class="abtn stop" data-a="stop" data-id="${m.id}">停止</button>`;
  if(m.status==='loading')return `<button class="abtn" disabled style="opacity:.6">加载中</button>`;
  if(m.status==='unconfigured')return `<button class="abtn" data-sel="${m.id}">配置</button>`;
  if(m.status==='error')return `<button class="abtn" data-a="start" data-id="${m.id}">重试</button>`;
  return `<button class="abtn go" data-a="start" data-id="${m.id}">启动</button>`;
}
function renderList(){
  const order={running:0,loading:1,idle:2,error:3,stopped:4,unconfigured:5};
  const L=models.filter(m=>(filt==='all'||m.modality===filt)&&(sfilt==='all'||(sfilt==='loaded'?loaded(m):!loaded(m)))&&(!q||(m.name+m.id+m.backend+(m.summary||'')+(m.used_by||'')+Object.keys(m.callers).map(k=>appById(k).name).join()).toLowerCase().includes(q))).sort((a,b)=>order[a.status]-order[b.status]);
  $('#list').innerHTML=L.length?L.map(m=>{const cs=Object.keys(m.callers);const sub=m.summary||m.format;const used=m.used_by?` · 给 ${m.used_by} 用`:'';return `
  <div class="row ${m.id===sel?'sel':''}" data-id="${m.id}" tabindex="0" role="button" aria-pressed="${m.id===sel}">
    <div class="mname c-name">${ico(m)}<div><b>${esc(m.name)}</b><div class="meta" title="${esc(sub+used)}">${esc(sub)}${used?`<span style="color:var(--accent)">${esc(used)}</span>`:''}${loaded(m)?` · :${m.port}`:''}</div></div></div>
    <div class="c-mod"><span class="tag"><i style="background:${MOD[m.modality].c}"></i>${MOD[m.modality].n}</span></div>
    <div class="c-be muted" style="font-size:13px">${esc(m.backend)}</div>
    <div class="c-st">${pill(m.status)}<span class="extra">${loaded(m)?(m.device==='cpu'?'CPU':m.vram_gb+' GB'):''}${cs.length?'<span class="callers">'+cs.map(k=>av(k)).join('')+'</span>':''}</span></div>
    <div class="c-vr vr">${resCell(m)}</div>
    <div class="c-act act">${actBtn(m)}</div>
  </div>`}).join(''):'<div class="empty">没有符合条件的模型</div>';
}
function renderDetail(){
  const m=models.find(x=>x.id===sel); if(!m){$('#detail').innerHTML='<div class="empty">选择一个模型查看详情</div>';return}
  const cs=Object.entries(m.callers), sib=models.filter(x=>x.process===m.process&&x.id!==m.id);
  const gw=ov?.gateway.url||'http://127.0.0.1:8800/v1';
  $('#detail').innerHTML=`
  <div class="dh"><div class="mname">${ico(m)}<div><b>${esc(m.name)}</b><div class="meta">${MOD[m.modality].n} · ${esc(m.backend)}</div></div></div>
    <div class="row2">${pill(m.status)}${m.metric&&loaded(m)?`<span class="muted" style="font-size:12.5px">${esc(m.metric)}</span>`:''}${m.status==='idle'&&m.ttl_s>0?`<span class="muted" style="font-size:12.5px">${Math.ceil(m.idle_unload_in_s/60)} 分钟后自动卸载</span>`:''}</div>
    ${sib.length?`<div class="shared">与 ${sib.map(x=>esc(x.name)).join('、')} 共用进程 <span class="mono">${esc(m.process)}</span>，启动/停止会一起生效</div>`:''}</div>
  ${m.error?`<div class="sec"><div class="errbox">${esc(m.error)}</div></div>`:''}
  <div class="sec"><h3>功能备注与归属软件</h3><div class="form" style="gap:8px">
    <div class="fld"><label for="dSummary">大白话功能说明</label><input class="inp" id="dSummary" value="${esc(m.summary||'')}" placeholder="用大白话写清楚这个模型是干嘛的"></div>
    <div class="fld"><label for="dUsedBy">给哪个软件用</label><input class="inp" id="dUsedBy" value="${esc(m.used_by||'')}" placeholder="例如：示例应用、Obsidian、字幕工具"></div>
    <div><button class="btn" id="saveNotes" data-id="${m.id}">保存备注</button></div></div></div>
  <div class="sec"><h3>调用方式</h3><div class="ep"><span class="mono">${esc(gw)} · model=${esc(m.id)}</span><button class="copy" data-copy="${esc(m.id)}">复制 ID</button></div>
    <div class="note">接口：${m.endpoints.map(e=>`<span class="mono">${esc(e)}</span>`).join('、')}<br>网关转发到后端 :${m.port}；模型未加载时，第一次请求会自动拉起。</div></div>
  <div class="sec"><h3>调用方${cs.length?' · '+cs.length:''}</h3>${cs.length?cs.map(([k,r])=>`<div class="cl">${av(k)}<div class="t"><b>${esc(appById(k).name)}</b><span>${r?'正在调用':'最近调用过 · 当前无请求'}</span></div><div class="r">${r?r+' 次/分':'<span class="muted">0</span>'}</div></div>`).join(''):'<div class="muted" style="font-size:13px">还没有软件调用这个模型</div>'}</div>
  <div class="sec"><h3>资源与参数</h3><dl class="kv">
    <dt>设备</dt><dd>${m.device==='gpu'?'GPU':'CPU'}</dd>
    <dt>${m.device==='gpu'?'显存':'内存'}</dt><dd>${m.device==='gpu'?(loaded(m)?m.vram_gb+' GB（已占用）':'预计 '+m.vram_est_gb+' GB'):'约 '+(m.ram_est_gb??'—')+' GB'}</dd>
    <dt>格式</dt><dd>${esc(m.format)}</dd><dt>磁盘</dt><dd>${m.disk_gb} GB</dd>
    <dt>路径</dt><dd class="mono" title="${esc(m.path)}">${esc(m.path)}</dd></dl></div>
  <div class="sec">
    <div class="toggle"><span>空闲 ${Math.round((m.ttl_s||settings?.global_ttl_min*60||600)/60)} 分钟后自动卸载</span><button class="sw" role="switch" aria-checked="${m.ttl_s>0}" data-sw="ttl" data-id="${m.id}" aria-label="空闲自动卸载"></button></div>
    <div class="toggle"><span>随 ModelHub 启动时预加载</span><button class="sw" role="switch" aria-checked="${!!m.autostart}" data-sw="autostart" data-id="${m.id}" aria-label="预加载"></button></div>
  </div>
  <div class="sec dact">${loaded(m)?`<button class="btn" data-a="restart" data-id="${m.id}">重启</button><button class="btn" data-a="stop" data-id="${m.id}" style="color:var(--red)">停止并释放</button>`:m.status==='unconfigured'?`<button class="btn" style="flex:1" onclick="location.hash='#/settings'">去设置</button>`:`<button class="btn pri" data-a="start" data-id="${m.id}">${m.status==='error'?'重试加载':'启动'}</button>`}<button class="btn" data-plog="${m.id}">日志</button></div>`;
}
function renderAppsMini(){
  $('#appsMini').innerHTML=apps.length?apps.map(a=>`<div class="app-row">${av(a.id)}
    <div><b>${esc(a.name)}</b><div class="uses">${a.models.map(id=>`<span class="chip">${esc((models.find(m=>m.id===id)||{name:id}).name)}</span>`).join('')||'<span>暂无</span>'}</div></div>
    <div class="rate">${a.rpm?`${a.rpm} 次/分<span>${fmtAgo(a.last_seen_s)}</span>`:`<span>空闲 · ${fmtAgo(a.last_seen_s)}</span>`}</div></div>`).join(''):'<div class="empty">还没有调用方</div>';
}
function renderLogList(sel,L){
  const col={info:'var(--green-dot)',error:'var(--red-dot)',warn:'var(--orange-dot)',debug:'var(--muted)'};
  $(sel).innerHTML=L.length?L.map(l=>`<div class="li"><time>${esc(l.ts)}</time><span class="d" style="background:${col[l.level]||col.debug}" title="${l.level}"></span><span>${l.text}</span></div>`).join(''):'<div class="empty">暂无记录</div>';
}

/* ---------- 调用方 ---------- */
function renderApps(){
  $('#appsTable').innerHTML=`<div class="trow h"><span>名称</span><span>API Key</span><span>使用的模型</span><span>今日请求</span><span>最近调用</span><span></span></div>`+
  (apps.length?apps.map(a=>`<div class="trow">
    <div class="c-name mname">${av(a.id,'av')}<div><b>${esc(a.name)}</b><div class="meta">创建于 ${esc(a.created_at)}</div></div></div>
    <div class="c-key keybox"><span class="mono">${esc(a.key_prefix)}••••••••</span></div>
    <div class="c-models chips">${a.models.map(id=>`<span class="chip">${esc((models.find(m=>m.id===id)||{name:id}).name)}</span>`).join('')||'<span class="muted" style="font-size:12.5px">暂无</span>'}</div>
    <div class="c-n vr">${a.req_today}<span class="muted"> 次</span></div>
    <div class="c-last muted" style="font-size:13px">${fmtAgo(a.last_seen_s)}</div>
    <div class="c-act act"><button class="abtn" data-rot="${a.id}">轮换 Key</button><button class="abtn stop" data-del="${a.id}">删除</button></div>
  </div>`).join(''):'<div class="empty">还没有调用方，点右上角「新建调用方」</div>');
}
function codeSample(key){const gw=ov?.gateway.url||'http://127.0.0.1:8800/v1';return `from openai import OpenAI
client = OpenAI(
    base_url="${gw}",
    api_key="${key}",
)
client.chat.completions.create(model="qwen3-0.6b",
    messages=[{"role": "user", "content": "你好"}])`}
function showKey(title,key){openModal(`<div class="mh"><h2>${esc(title)}</h2></div>
  <div class="form"><div class="fld"><label>API Key（只显示这一次）</label><div class="keybox" style="height:38px"><span class="mono">${esc(key)}</span><button class="copy" data-copytext="${esc(key)}">复制</button></div></div>
  <div class="fld"><label>在你的软件里这样接入</label><pre class="code">${esc(codeSample(key))}</pre><span class="hint">任何支持 OpenAI 接口的软件，把 Base URL 和 Key 填成上面这两个即可。</span></div></div>
  <div class="mf"><button class="btn pri" data-close>完成</button></div>`)}

/* ---------- 日志 ---------- */
function renderLogs(){
  const K=[['all','全部'],['request','调用'],['model','模型'],['error','错误']];
  $('#logFilter').innerHTML=K.map(([k,n])=>`<button class="tab ${logKind===k?'on':''}" data-lk="${k}">${n}</button>`).join('');
  renderLogList('#logFull',logs.filter(l=>logKind==='all'||(logKind==='error'?l.level==='error':l.kind===logKind)));
}

/* ---------- 设置 ---------- */
async function renderSettings(){
  if(!settings)settings=await API.settings();
  const s=settings;
  $('#settingsForm').innerHTML=`
  <div class="f2"><div class="fld"><label for="s1">网关端口</label><input class="inp" id="s1" name="gateway_port" type="number" value="${s.gateway_port}"><span class="hint">其他软件连接的地址：http://127.0.0.1:端口/v1</span></div>
  <div class="fld"><label for="s2">llama-swap 内部端口</label><input class="inp" id="s2" name="llama_swap_port" type="number" value="${s.llama_swap_port}"><span class="hint">只监听本机，不直接给其他软件用</span></div></div>
  <div class="fld"><label for="s3">llama-swap 可执行文件</label><input class="inp mono" id="s3" name="llama_swap_path" value="${esc(s.llama_swap_path)}"></div>
  <div class="fld"><label for="s4">默认空闲卸载时间（分钟）</label><input class="inp" id="s4" name="global_ttl_min" type="number" min="0" value="${s.global_ttl_min}"><span class="hint">0 表示不自动卸载；单个模型可以在详情里单独设置</span></div>
  <div class="fld"><label>显存不够时</label><div class="radios">
    <label><input type="radio" name="vram_policy" value="evict_lru" ${s.vram_policy==='evict_lru'?'checked':''}>自动卸载最久没用的模型</label>
    <label><input type="radio" name="vram_policy" value="reject" ${s.vram_policy==='reject'?'checked':''}>拒绝并提示</label></div></div>
  <div class="fld"><label>没带 API Key 的请求</label><div class="radios">
    <label><input type="radio" name="allow_anonymous" value="false" ${!s.allow_anonymous?'checked':''}>拒绝</label>
    <label><input type="radio" name="allow_anonymous" value="true" ${s.allow_anonymous?'checked':''}>允许，记为「未识别」</label></div></div>
  <div class="fld"><label for="s5">模型目录（每行一个）</label><textarea class="inp" id="s5" name="model_dirs">${esc(s.model_dirs.join('\n'))}</textarea><span class="hint">点「扫描本地模型」时会遍历这些目录</span></div>
  <div><button class="btn pri" id="saveSettings">保存设置</button></div>`;
}
function collectSettings(){const f=$('#settingsForm'),v=n=>f.querySelector(`[name=${n}]`);
  return {gateway_port:+v('gateway_port').value,llama_swap_port:+v('llama_swap_port').value,llama_swap_path:v('llama_swap_path').value.trim(),global_ttl_min:+v('global_ttl_min').value,
  vram_policy:f.querySelector('[name=vram_policy]:checked').value,allow_anonymous:f.querySelector('[name=allow_anonymous]:checked').value==='true',model_dirs:v('model_dirs').value.split('\n').map(x=>x.trim()).filter(Boolean)}}

/* ---------- 弹窗 ---------- */
function openModal(html){$('#modalBody').innerHTML=html;$('#modal').classList.add('on');setTimeout(()=>$('#modalBody').querySelector('input,button')?.focus(),30)}
function closeModal(){$('#modal').classList.remove('on')}
function addModelModal(){openModal(`<div class="mh"><h2>添加模型</h2></div>
  <div class="form">
    <div class="f2"><div class="fld"><label for="m1">模型 ID</label><input class="inp mono" id="m1" placeholder="例如 qwen3-0.6b"><span class="hint">其他软件请求时填的 model 名</span></div>
    <div class="fld"><label for="m2">显示名称</label><input class="inp" id="m2" placeholder="Qwen3-0.6B"></div></div>
    <div class="f2"><div class="fld"><label for="m3">模态</label><select class="inp" id="m3">${Object.entries(MOD).map(([k,v])=>`<option value="${k}">${v.n}</option>`).join('')}</select></div>
    <div class="fld"><label for="m4">运行设备</label><select class="inp" id="m4"><option value="gpu">GPU</option><option value="cpu">CPU</option></select></div></div>
    <div class="fld"><label for="m5">启动命令</label><textarea class="inp" id="m5" placeholder="llama-server -m models/demo.gguf --port \${PORT}"></textarea><span class="hint">写入 llama-swap 配置，<span class="mono">\${PORT}</span> 会被替换为分配的端口</span></div>
    <div class="f2"><div class="fld"><label for="m6">端口</label><input class="inp" id="m6" type="number" placeholder="9030"></div>
    <div class="fld"><label for="m7">预计显存（GB）</label><input class="inp" id="m7" type="number" step="0.1" placeholder="2.0"></div></div>
  </div>
  <div class="mf"><button class="btn" data-close>取消</button><button class="btn pri" id="doAdd">添加</button></div>`)}

/* ---------- 事件 ---------- */
document.addEventListener('click',async e=>{
  const t=e.target;
  if(t.closest('[data-close]')||t.id==='modal'){closeModal();return}
  const a=t.closest('[data-a]');if(a){e.stopPropagation();await safe(()=>API.action(a.dataset.id,a.dataset.a),{start:'正在启动…',stop:'已停止',restart:'正在重启…'}[a.dataset.a]);refresh();return}
  const sl=t.closest('[data-sel]');if(sl){sel=sl.dataset.sel;renderList();renderDetail();return}
  const tab=t.closest('.tab[data-k]');if(tab){filt=tab.dataset.k;renderOverview();return}
  const lk=t.closest('[data-lk]');if(lk){logKind=lk.dataset.lk;renderLogs();return}
  const sg=t.closest('.seg button');if(sg){sfilt=sg.dataset.s;document.querySelectorAll('.seg button').forEach(b=>b.classList.toggle('on',b===sg));renderList();return}
  const r=t.closest('.row');if(r){sel=r.dataset.id;renderList();renderDetail();return}
  const sw=t.closest('.sw');if(sw){const on=sw.getAttribute('aria-checked')!=='true';sw.setAttribute('aria-checked',on);
    const patch=sw.dataset.sw==='ttl'?{ttl_s:on?(settings?.global_ttl_min||10)*60:0}:{autostart:on};await safe(()=>API.patchModel(sw.dataset.id,patch),'已更新');refresh();return}
  const cp=t.closest('[data-copy]');if(cp){navigator.clipboard?.writeText(cp.dataset.copy);toast('已复制模型 ID');return}
  const ct=t.closest('[data-copytext]');if(ct){navigator.clipboard?.writeText(ct.dataset.copytext);toast('已复制');return}
  const rot=t.closest('[data-rot]');if(rot){const r=await safe(()=>API.rotateApp(rot.dataset.rot));if(r)showKey('新的 API Key',r.api_key);return}
  const del=t.closest('[data-del]');if(del){if(confirm('删除后，这个软件将无法再通过网关调用模型。确定删除？')){await safe(()=>API.deleteApp(del.dataset.del),'已删除');refresh()}return}
  if(t.closest('#newApp')){openModal(`<div class="mh"><h2>新建调用方</h2></div><div class="form"><div class="fld"><label for="an">软件名称</label><input class="inp" id="an" placeholder="例如 Obsidian Copilot"></div></div><div class="mf"><button class="btn" data-close>取消</button><button class="btn pri" id="doNewApp">创建</button></div>`);return}
  if(t.closest('#doNewApp')){const n=$('#an').value.trim();if(!n){toast('请填写软件名称');return}const r=await safe(()=>API.createApp(n));if(r){await refresh();showKey(`已创建「${r.name}」`,r.api_key)}return}
  if(t.closest('#addModel')){addModelModal();return}
  if(t.closest('#doAdd')){const v=id=>$(id).value.trim();if(!v('#m1')||!v('#m5')){toast('模型 ID 和启动命令必填');return}
    const r=await safe(()=>API.addModel({id:v('#m1'),name:v('#m2')||v('#m1'),modality:v('#m3'),device:v('#m4'),cmd:v('#m5'),port:+v('#m6')||null,vram_est_gb:+v('#m7')||0,backend:'自定义命令',path:'—',ttl_s:(settings?.global_ttl_min||10)*60,autostart:false}),'已添加');if(r!==undefined){closeModal();refresh()}return}
  if(t.closest('#saveNotes')){const id=t.closest('#saveNotes').dataset.id;await safe(()=>API.patchModel(id,{summary:$('#dSummary').value.trim(),used_by:$('#dUsedBy').value.trim()}),'备注已保存');refresh();return}
  if(t.closest('#saveSettings')){const s=collectSettings();await safe(()=>API.saveSettings(s),'设置已保存');settings=s;return}
  if(t.closest('[data-plog]')){const id=t.closest('[data-plog]').dataset.plog;const r=await safe(()=>API.processLogs(id));if(r)openModal(`<div class="mh"><h2>进程日志 · ${esc(r.process)}</h2></div><div class="form"><pre class="code" style="max-height:420px;overflow:auto;white-space:pre-wrap">${esc(r.logs||'暂无日志')}</pre></div><div class="mf"><button class="btn pri" data-close>关闭</button></div>`);return}
  if(t.closest('[data-draft-path]')){const b=t.closest('[data-draft-path]');const p=b.dataset.draftPath,fmt=b.dataset.draftFmt;const base=p.split(/[\\/]/).pop().replace(/\.[^.]+$/,'');const id=base.toLowerCase().replace(/[^a-z0-9._-]+/g,'-').replace(/^-|-$/g,'')||'custom-model';addModelModal();$('#m1').value=id;$('#m2').value=base;if(fmt==='gguf')$('#m5').value=`"\${LLAMA_SERVER}" -m "${p}" --host 127.0.0.1 --port \${PORT} -ngl 99`;return}
  if(t.closest('#scan')){toast('正在扫描模型目录…');const r=await safe(()=>API.scan());if(r){if(r.found&&r.new?.length){openModal(`<div class="mh"><h2>发现 ${r.found} 个未登记模型</h2></div><div class="form">${r.new.map(x=>`<div class="cl"><div class="t"><b>${esc(x.path)}</b><span>${esc(x.format)} · ${x.size_gb} GB</span></div><button class="abtn" data-draft-path="${esc(x.path)}" data-draft-fmt="${esc(x.format)}">生成草稿</button></div>`).join('')}</div><div class="mf"><button class="btn" data-close>关闭</button></div>`)}else toast('扫描完成，未发现新模型')}refresh();return}
  if(t.closest('#theme')){const el=document.documentElement;const dark=el.dataset.theme?el.dataset.theme==='dark':matchMedia('(prefers-color-scheme:dark)').matches;el.dataset.theme=dark?'light':'dark';return}
});
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeModal();if((e.key==='Enter'||e.key===' ')&&e.target.classList.contains('row')){e.preventDefault();e.target.click()}});
$('#q').addEventListener('input',e=>{q=e.target.value.trim().toLowerCase();if(view!=='overview')location.hash='#/overview';else renderList()});
function route(){view=(location.hash.match(/#\/(\w+)/)||[])[1];if(!VIEWS[view])view='overview';render()}
window.addEventListener('hashchange',route);

(async()=>{
  const p=new URLSearchParams(location.search);if(p.get('theme'))document.documentElement.dataset.theme=p.get('theme');
  API=await resolveAPI(); settings=await API.settings().catch(()=>null);
  view=(location.hash.match(/#\/(\w+)/)||[])[1]||'overview'; if(!VIEWS[view])view='overview';
  if(p.get('sel'))sel=p.get('sel');
  await refresh();
  setInterval(()=>{const ae=document.activeElement;if(!document.hidden&&!$('#modal').classList.contains('on')&&view!=='settings'&&!(ae&&ae.closest&&ae.closest('#detail')&&(ae.tagName==='INPUT'||ae.tagName==='TEXTAREA')))refresh()},2000);
})();
