/* API 客户端。接口契约见 docs/API.md。
   - 以 file:// 打开、URL 带 ?mock=1、或 /api/health 不通时，自动切换到 MockAPI。 */
(function(){
const base=location.protocol==='file:'?'':location.origin;
async function j(method,path,body){
  const r=await fetch(base+path,{method,headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});
  const data=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(data.detail||data.error||('HTTP '+r.status));
  return data;
}
const Live={
  mock:false,
  health:()=>j('GET','/api/health'),
  overview:()=>j('GET','/api/overview'),
  models:()=>j('GET','/api/models'),
  action:(id,act)=>j('POST',`/api/models/${encodeURIComponent(id)}/${act}`),
  patchModel:(id,patch)=>j('PATCH',`/api/models/${encodeURIComponent(id)}`,patch),
  addModel:m=>j('POST','/api/models',m),
  apps:()=>j('GET','/api/apps'),
  createApp:name=>j('POST','/api/apps',{name}),
  rotateApp:id=>j('POST',`/api/apps/${encodeURIComponent(id)}/rotate`),
  deleteApp:id=>j('DELETE',`/api/apps/${encodeURIComponent(id)}`),
  logs:(q={})=>j('GET','/api/logs?'+new URLSearchParams(q)),
  processLogs:(id,tail=200)=>j('GET',`/api/logs/process/${encodeURIComponent(id)}?tail=${tail}`),
  settings:()=>j('GET','/api/settings'),
  saveSettings:s=>j('PUT','/api/settings',s),
  scan:()=>j('POST','/api/scan'),
};
window.resolveAPI=async function(){
  if(location.protocol==='file:'||new URLSearchParams(location.search).has('mock'))return window.MockAPI;
  try{const c=new AbortController();setTimeout(()=>c.abort(),1500);
    const r=await fetch(base+'/api/health',{signal:c.signal});if(r.ok)return Live;}catch(e){}
  return window.MockAPI;
};
})();
