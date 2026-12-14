/* 演示数据：当无法连接 Hub 后端（或以 ?mock=1 打开）时使用。
   结构必须与 docs/API.md 保持一致。 */
(function(){
const now=()=>new Date();
const hhmm=d=>String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0');
const S={
  gpu:{name:'NVIDIA GPU (演示)',total_gb:16,other_gb:1.2},
  cpu_pct:23,ram:{used_gb:21.4,total_gb:64},
  settings:{gateway_port:8800,llama_swap_port:8801,llama_swap_path:'bin/llama-swap/llama-swap.exe',global_ttl_min:10,vram_policy:'evict_lru',allow_anonymous:false,model_dirs:['models']},
  models:[
   {id:'qwen3-0.6b',name:'Qwen3-0.6B',modality:'llm',format:'GGUF · F16',summary:'轻量对话助手：本地聊天、问答、摘要和简单文本处理',used_by:'笔记助手',backend:'llama-server',device:'gpu',process:'qwen3-0.6b',status:'running',vram_gb:1.9,vram_est_gb:1.9,port:9001,disk_gb:1.45,path:'models/demo',ttl_s:600,autostart:false,callers:{notes:12},endpoints:['/v1/chat/completions'],metric:'186 tok/s'},
   {id:'qwen3-embedding-0.6b',name:'Qwen3-Embedding-0.6B',modality:'rag',format:'GGUF · F16',backend:'llama-server',device:'gpu',process:'qwen3-embedding-0.6b',status:'idle',vram_gb:1.4,vram_est_gb:1.4,port:9002,disk_gb:1.15,path:'models/demo',ttl_s:600,autostart:false,callers:{rag:0},endpoints:['/v1/embeddings'],idle_unload_in_s:372},
   {id:'qwen3-reranker-0.6b',name:'Qwen3-Reranker-0.6B',modality:'rag',format:'GGUF · F16',backend:'llama-server',device:'gpu',process:'qwen3-reranker-0.6b',status:'idle',vram_gb:1.4,vram_est_gb:1.4,port:9003,disk_gb:1.15,path:'models/demo',ttl_s:600,autostart:false,callers:{rag:0},endpoints:['/v1/rerank'],idle_unload_in_s:372},
   {id:'unlimited-svg',name:'Unlimited-SVG',modality:'gen',format:'待确认',backend:'待定（M0 确认）',device:'gpu',process:'unlimited-svg',status:'stopped',vram_gb:0,vram_est_gb:7.5,port:9004,disk_gb:6.21,path:'models/demo',ttl_s:600,autostart:false,callers:{},endpoints:['/v1/chat/completions']},
   {id:'qwen3-asr-1.7b',name:'Qwen3-ASR-1.7B',modality:'asr',format:'safetensors · BF16',backend:'qwen-asr',device:'gpu',process:'qwen3-asr-1.7b',status:'running',vram_gb:4.6,vram_est_gb:4.6,port:9011,disk_gb:4.38,path:'models/demo',ttl_s:600,autostart:false,callers:{subs:4},endpoints:['/v1/audio/transcriptions'],metric:'实时率 0.08'},
   {id:'qwen3-forced-aligner-0.6b',name:'Qwen3-ForcedAligner-0.6B',modality:'audio',format:'safetensors · BF16',backend:'qwen-asr',device:'gpu',process:'qwen3-forced-aligner-0.6b',status:'idle',vram_gb:2.0,vram_est_gb:2.0,port:9012,disk_gb:1.71,path:'models/demo',ttl_s:600,autostart:false,callers:{subs:0},endpoints:['/v1/audio/align'],idle_unload_in_s:95},
   {id:'faster-whisper-small.en',name:'faster-whisper-small.en',modality:'asr',format:'CTranslate2 · INT8',backend:'faster-whisper',device:'cpu',process:'faster-whisper-small.en',status:'stopped',vram_gb:0,vram_est_gb:0,ram_est_gb:1.1,port:9013,disk_gb:0.92,path:'models/demo',ttl_s:600,autostart:false,callers:{},endpoints:['/v1/audio/transcriptions']},
   {id:'sensevoice-small',name:'SenseVoice-Small',modality:'asr',format:'ONNX · INT8',backend:'sherpa-onnx',device:'cpu',process:'sensevoice-small',status:'running',vram_gb:0,vram_est_gb:0,ram_est_gb:0.6,port:9014,disk_gb:0.23,path:'models/demo',ttl_s:0,autostart:true,callers:{voice:6},endpoints:['/v1/audio/transcriptions'],metric:'实时率 0.03'},
   {id:'breeze-tts-2',name:'Breeze-TTS-2',modality:'tts',format:'safetensors',backend:'Breeze 推理',device:'gpu',process:'breeze-tts-2',status:'error',vram_gb:0,vram_est_gb:8.0,port:9015,disk_gb:7.16,path:'models/demo',ttl_s:600,autostart:false,callers:{voice:0},endpoints:['/v1/audio/speech'],error:'显存不足：需要约 8.0 GB，当前仅剩 3.5 GB。可先卸载 Qwen3-ASR-1.7B，或在设置里开启「自动卸载最久未用」。'},
   {id:'bs-roformer-leap-xe',name:'BS-RoFormer-Leap-XE',modality:'audio',format:'ckpt',backend:'audio-separator',device:'gpu',process:'bs-roformer-leap-xe',status:'stopped',vram_gb:0,vram_est_gb:1.5,port:9016,disk_gb:0.26,path:'models/demo',ttl_s:300,autostart:false,callers:{},endpoints:['/v1/audio/separate']},
   {id:'ccip-caformer',name:'CCIP-CaFormer-b36',modality:'vision',format:'ONNX',backend:'vision-tools',device:'cpu',process:'vision-tools',status:'running',vram_gb:0,vram_est_gb:0,ram_est_gb:0.5,port:9021,disk_gb:0.37,path:'models/demo',ttl_s:900,autostart:false,callers:{gallery:3},endpoints:['/v1/vision/embeddings','/v1/vision/compare']},
   {id:'insightface-buffalo-l',name:'InsightFace buffalo_l',modality:'vision',format:'ONNX',backend:'vision-tools',device:'cpu',process:'vision-tools',status:'running',vram_gb:0,vram_est_gb:0,ram_est_gb:0.4,port:9021,disk_gb:0.18,path:'models/demo',ttl_s:900,autostart:false,callers:{gallery:1},endpoints:['/v1/vision/detect','/v1/vision/face/embed']},
   {id:'anime-face-detect',name:'Anime Face Detection v1.4_s',modality:'vision',format:'ONNX',backend:'vision-tools',device:'cpu',process:'vision-tools',status:'running',vram_gb:0,vram_est_gb:0,ram_est_gb:0.1,port:9021,disk_gb:0.04,path:'models/demo',ttl_s:900,autostart:false,callers:{gallery:2},endpoints:['/v1/vision/detect']},
   {id:'anime-person-detect',name:'Anime Person Detection v1.3_s',modality:'vision',format:'ONNX',backend:'vision-tools',device:'cpu',process:'vision-tools',status:'running',vram_gb:0,vram_est_gb:0,ram_est_gb:0.1,port:9021,disk_gb:0.04,path:'models/demo',ttl_s:900,autostart:false,callers:{},endpoints:['/v1/vision/detect']},
   {id:'charturn-lora',name:'CharTurner LoRA（三视图）',modality:'gen',format:'safetensors · LoRA',backend:'ComfyUI',device:'gpu',process:'comfyui',status:'unconfigured',vram_gb:0,vram_est_gb:5.0,port:9031,disk_gb:0.14,path:'models/demo',ttl_s:600,autostart:false,callers:{},endpoints:['/v1/images/generations'],error:'需要配套的 Stable Diffusion 底模，尚未配置（见计划书 M6）。'},
  ],
  apps:[
   {id:'notes',name:'笔记助手',key_prefix:'mh-notes-',created_at:'2026-12-01',req_today:842,last_seen_s:3,mode:'gateway'},
   {id:'rag',name:'本地知识库 RAG',key_prefix:'mh-rag-',created_at:'2026-12-02',req_today:1290,last_seen_s:228,mode:'gateway'},
   {id:'subs',name:'字幕工具',key_prefix:'mh-subs-',created_at:'2026-12-05',req_today:57,last_seen_s:8,mode:'gateway'},
   {id:'voice',name:'桌面语音助手',key_prefix:'mh-voice-',created_at:'2026-12-06',req_today:311,last_seen_s:2,mode:'gateway'},
   {id:'gallery',name:'图库整理',key_prefix:'mh-gallery-',created_at:'2026-12-08',req_today:96,last_seen_s:5,mode:'gateway'},
  ],
  logs:[
   {ts:'18:26',level:'info',kind:'request',text:'<b>字幕工具</b> 调用 Qwen3-ASR-1.7B 转写 3 分 12 秒音频，耗时 15.4 s'},
   {ts:'18:24',level:'error',kind:'model',text:'Breeze-TTS-2 加载失败：显存不足'},
   {ts:'18:20',level:'info',kind:'model',text:'Qwen3-Embedding-0.6B 进入空闲，10 分钟无请求将自动卸载'},
   {ts:'18:12',level:'info',kind:'request',text:'<b>图库整理</b> 接入，使用 vision-tools'},
   {ts:'18:05',level:'debug',kind:'model',text:'扫描完成：models 下共 15 个模型，无新增'},
  ],
};
const loaded=m=>['running','idle','loading'].includes(m.status);
const clone=o=>JSON.parse(JSON.stringify(o));
const wait=(ms=120)=>new Promise(r=>setTimeout(r,ms));
const usedGpu=()=>{const seen=new Set();return S.models.filter(m=>m.device==='gpu'&&loaded(m)&&!seen.has(m.process)&&seen.add(m.process)).reduce((a,m)=>a+m.vram_gb,0)};
const log=(level,kind,text)=>S.logs.unshift({ts:hhmm(now()),level,kind,text});
const group=id=>{const m=S.models.find(x=>x.id===id);return S.models.filter(x=>x.process===m.process)};
const rnd=()=>Math.random().toString(36).slice(2,10);

window.MockAPI={
  mock:true,
  async health(){return {ok:true,mock:true}},
  async overview(){await wait();const free=S.gpu.total_gb-usedGpu()-S.gpu.other_gb;
    const apps=S.apps.filter(a=>a.last_seen_s<60).length;
    const rpm=S.models.reduce((a,m)=>a+Object.values(m.callers).reduce((x,y)=>x+y,0),0);
    return {gpu:{...S.gpu,used_gb:+(usedGpu()+S.gpu.other_gb).toFixed(1),free_gb:+free.toFixed(1)},cpu_pct:S.cpu_pct,ram:S.ram,models_total:S.models.length,disk_total_gb:+S.models.reduce((a,m)=>a+m.disk_gb,0).toFixed(1),active_apps:apps,req_last_min:rpm,gateway:{online:true,url:'http://127.0.0.1:'+S.settings.gateway_port+'/v1'}}},
  async models(){await wait();return clone(S.models)},
  async action(id,act){await wait(200);const g=group(id),m=g[0];
    if(act==='stop'){g.forEach(x=>{x.status='stopped';x.vram_gb=0});log('info','model',`${m.process} 已停止${m.device==='gpu'?'，释放 '+m.vram_est_gb+' GB 显存':''}`);return {ok:true}}
    if(m.status==='unconfigured')throw new Error(m.error);
    const free=S.gpu.total_gb-usedGpu()-S.gpu.other_gb;
    if(m.device==='gpu'&&act==='start'&&m.vram_est_gb>free){
      g.forEach(x=>{x.status='error';x.error=`显存不足：需要约 ${m.vram_est_gb} GB，当前仅剩 ${free.toFixed(1)} GB。`});log('error','model',`${m.name} 加载失败：显存不足`);throw new Error('显存不足，无法启动')}
    g.forEach(x=>{x.status='loading';x.error=null});log('info','model',`正在加载 ${m.process}…`);
    setTimeout(()=>{g.forEach(x=>{x.status='idle';x.vram_gb=x.vram_est_gb;x.idle_unload_in_s=x.ttl_s});log('info','model',`${m.process} 已就绪 · :${m.port}`)},1600);
    return {ok:true}},
  async patchModel(id,patch){await wait();Object.assign(S.models.find(x=>x.id===id),patch);return {ok:true}},
  async addModel(m){await wait();S.models.push({vram_gb:0,status:'stopped',callers:{},endpoints:[],disk_gb:0,format:'—',process:m.id,...m});log('info','model',`已注册模型 ${m.name}`);return {ok:true}},
  async apps(){await wait();return clone(S.apps.map(a=>({...a,models:S.models.filter(m=>a.id in m.callers).map(m=>m.id),rpm:S.models.reduce((s,m)=>s+(m.callers[a.id]||0),0)})))},
  async createApp(name){await wait();const id=name.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'')||'app-'+rnd().slice(0,4);const key='mh-'+id+'-'+rnd()+rnd();S.apps.push({id,name,key_prefix:'mh-'+id+'-',created_at:new Date().toISOString().slice(0,10),req_today:0,last_seen_s:99999,mode:'gateway'});log('info','app',`新建调用方 ${name}`);return {id,name,api_key:key}},
  async rotateApp(id){await wait();const a=S.apps.find(x=>x.id===id);log('info','app',`已轮换 ${a.name} 的 Key`);return {api_key:a.key_prefix+rnd()+rnd()}},
  async deleteApp(id){await wait();S.apps=S.apps.filter(x=>x.id!==id);S.models.forEach(m=>delete m.callers[id]);return {ok:true}},
  async logs(){await wait();return clone(S.logs)},
  async processLogs(id){await wait();return {process:id,logs:`[演示模式] ${id} 进程日志示例\n[INFO] ready on 127.0.0.1`}},
  async settings(){await wait();return clone(S.settings)},
  async saveSettings(s){await wait();Object.assign(S.settings,s);log('info','system','设置已保存');return {ok:true}},
  async scan(){await wait(900);log('debug','model','扫描完成：未发现新模型');return {found:0}},
};
// 演示用：让空闲倒计时走动
setInterval(()=>S.models.forEach(m=>{if(m.status==='idle'&&m.ttl_s>0){m.idle_unload_in_s=Math.max(0,(m.idle_unload_in_s??m.ttl_s)-2);if(m.idle_unload_in_s===0){m.status='stopped';m.vram_gb=0;log('info','model',`${m.name} 空闲超时，已自动卸载`)}}}),2000);
})();
