import {useEffect,useRef,useState} from 'react';
import {API,api,ApiError,type Organization,type Me} from './api';
import {Problem} from './Problem';
import {AudioQC,AudioManifest} from './AudioLibrary';

const MAX_BYTES=20*1024*1024,MAX_MS=60000;
type Consent={profile_id:string;label:string;version:number;status:string;dictor_id:string|null;expires_on:string|null;reference?:string;signed_on?:string};
type Assignment={id:string;org_id:string;version_id:string;utterance_id:string;dictor_id:string;voice_profile_id:string;version:number;text:string;text_digest:string;scenario_name:string;consent:Consent;can_record:boolean;original_count:number};
type Asset={id:string;assignment_id:string;media_type:string;original_size:number;original_sha256:string;duration_ms:number;qc_state:string;created_at:number};
type Person={id:string;login:string;role:string};
type Version={id:string;name:string;version:number;voice_profile_id:string};
type Utterance={id:string;text:string;text_digest:string};
const consentNames:Record<string,string>={pending:'Нет подтверждения',active:'Подтверждено',revoked:'Отозвано',expired:'Истекло'};
const size=(n:number)=>(n/1024).toFixed(1)+' КиБ';
function audioError(e:unknown,stage:string){
 if(e instanceof Error||e instanceof DOMException){
  if(e.name==='NotAllowedError'||e.name==='SecurityError')return 'Доступ к микрофону запрещён. Разрешите его в настройках браузера.';
  if(e.name==='NotFoundError'||e.name==='DevicesNotFoundError')return 'Микрофон не найден.';
  if(e.name==='NotReadableError'||e.name==='AbortError')return 'Микрофон недоступен или занят.';
  if(e.name==='NotSupportedError')return 'Устройство или кодек WebM/Opus не поддерживается.';
  if(e.name==='OverconstrainedError')return 'Микрофон не поддерживает необходимые параметры.';
 }
 const name=e instanceof Error||e instanceof DOMException?e.name:'unknown';
 const safe=/^[A-Za-z]{1,40}$/.test(name)?name:'unknown';
 return 'Не удалось начать запись. Проверьте устройство и поддержку формата. ('+stage+': '+safe+')';
}
async function rawUpload(aid:string,key:string,blob:Blob,signal:AbortSignal){
 const csrf=document.cookie.split(';').map(x=>x.trim()).find(x=>x.startsWith('__Host-studio-csrf='))?.split('=')[1]??'';
 const r=await fetch(API+'/audio/assets?'+new URLSearchParams({assignment_id:aid,idempotency_key:key}),{method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error',headers:{'X-CSRF-Token':csrf,'Content-Type':'application/octet-stream'},body:blob,signal});
 const value=await r.json();if(!r.ok)throw new ApiError(r.status,value.code,value.request_id);
 return value as Asset;
}
export function Recording({org,me,onExpired,onDirty,onSimulator}:{org:Organization;me:Me;onExpired:()=>void;onDirty:(dirty:boolean)=>void;onSimulator:()=>void}){
 const leader=org.role==='owner'||org.role==='admin';
 const [queue,setQueue]=useState<Assignment[]|null>(null),[people,setPeople]=useState<Person[]>([]),[versions,setVersions]=useState<Version[]>([]),[offset,setOffset]=useState(0),[refresh,setRefresh]=useState(0);
 const [manifestRevision,setManifestRevision]=useState(0);
 const [vid,setVid]=useState(''),[uid,setUid]=useState(''),[dictor,setDictor]=useState(''),[utterances,setUtterances]=useState<Utterance[]>([]),[consent,setConsent]=useState<Consent|null>(null);
 const [reference,setReference]=useState(''),[signed,setSigned]=useState(''),[expires,setExpires]=useState(''),[confirmed,setConfirmed]=useState(false);
 const [selected,setSelected]=useState<string|null>(null),[assets,setAssets]=useState<Asset[]>([]),[assetOffset,setAssetOffset]=useState(0),[busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null),[message,setMessage]=useState(''),[mediaError,setMediaError]=useState('');
 const [phase,setPhase]=useState<'idle'|'requesting'|'recording'|'stopping'>('idle'),[elapsed,setElapsed]=useState(0),[candidate,setCandidate]=useState<Blob|null>(null),[preview,setPreview]=useState(''),[savedPreview,setSavedPreview]=useState('');
 const stream=useRef<MediaStream|null>(null),recorder=useRef<MediaRecorder|null>(null),timer=useRef<number|null>(null),started=useRef(0),alive=useRef(true),operation=useRef(0),uploadController=useRef<AbortController|null>(null),key=useRef(''),dirtyRef=useRef(onDirty),expiredRef=useRef(onExpired),fileInput=useRef<HTMLInputElement>(null);
 const a=queue?.find(x=>x.id===selected),version=versions.find(v=>v.id===vid);
 const dirty=phase!=='idle'||candidate!==null||busy;
 function stopTracks(){stream.current?.getTracks().forEach(t=>t.stop());stream.current=null;if(timer.current!==null){window.clearInterval(timer.current);timer.current=null}}
 function resetCapture(){operation.current++;if(recorder.current){recorder.current.ondataavailable=null;recorder.current.onstop=null;recorder.current.onerror=null;if(recorder.current.state!=='inactive')recorder.current.stop();recorder.current=null}stopTracks();setPhase('idle');setCandidate(null);setElapsed(0);setMediaError('');key.current='';if(fileInput.current)fileInput.current.value=''}
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;operation.current++;uploadController.current?.abort();if(recorder.current){recorder.current.onstop=null;recorder.current.ondataavailable=null;recorder.current.onerror=null;if(recorder.current.state!=='inactive')recorder.current.stop()}stopTracks();dirtyRef.current(false)}},[]);
 useEffect(()=>{dirtyRef.current(dirty);const guard=(e:BeforeUnloadEvent)=>{if(dirty){e.preventDefault();e.returnValue=''}};window.addEventListener('beforeunload',guard);return()=>window.removeEventListener('beforeunload',guard)},[dirty]);
 useEffect(()=>{if(!candidate){setPreview('');return}const url=URL.createObjectURL(candidate);setPreview(url);return()=>URL.revokeObjectURL(url)},[candidate]);
 useEffect(()=>()=>{if(savedPreview)URL.revokeObjectURL(savedPreview)},[savedPreview]);
 function failure(e:unknown){if(e instanceof ApiError&&e.status===401)expiredRef.current();else setError(e)}
 useEffect(()=>{
  const ctl=new AbortController();const q=new URLSearchParams({org_id:org.id,limit:'20',offset:String(offset)});
  api<{items:Assignment[]}>('/recording/assignments?'+q,{signal:ctl.signal}).then(r=>{if(!ctl.signal.aborted)setQueue(r.items)}).catch(e=>{if(!ctl.signal.aborted)failure(e)});
  if(leader){Promise.all([api<{items:Person[]}>('/recording/people?org_id='+org.id,{signal:ctl.signal}),api<{items:Version[]}>('/recording/versions?org_id='+org.id+'&limit=50',{signal:ctl.signal})]).then(([p,v])=>{if(!ctl.signal.aborted){setPeople(p.items);setVersions(v.items)}}).catch(e=>{if(!ctl.signal.aborted)failure(e)})}
  return()=>ctl.abort();
 },[org.id,offset,refresh,leader]);
 useEffect(()=>{
  setUtterances([]);setUid('');setDictor('');setConsent(null);setConfirmed(false);setReference('');setSigned('');setExpires('');
  if(!vid||!version)return;const ctl=new AbortController();
  Promise.all([api<{items:Utterance[]}>('/recording/versions/'+vid+'/utterances',{signal:ctl.signal}),api<Consent>('/recording/profiles/'+version.voice_profile_id+'/consent?org_id='+org.id,{signal:ctl.signal})]).then(([u,c])=>{if(!ctl.signal.aborted){setUtterances(u.items);setConsent(c);setDictor(c.dictor_id??'')}}).catch(e=>{if(!ctl.signal.aborted)failure(e)});
  return()=>ctl.abort();
 },[vid,version?.voice_profile_id,org.id]);
 useEffect(()=>{
  setAssets([]);if(!selected)return;const ctl=new AbortController();
  api<{items:Asset[]}>('/audio/assets?'+new URLSearchParams({assignment_id:selected,limit:'20',offset:String(assetOffset)}),{signal:ctl.signal}).then(r=>{if(!ctl.signal.aborted)setAssets(r.items)}).catch(e=>{if(!ctl.signal.aborted)failure(e)});
  return()=>ctl.abort();
 },[selected,assetOffset,refresh]);
 async function perform(fn:()=>Promise<void>){if(busy)return;setBusy(true);setError(null);setMessage('');try{await fn()}catch(e){if(alive.current)failure(e)}finally{if(alive.current)setBusy(false)}}
 async function approve(){if(!version||!consent||!confirmed)return;await perform(async()=>{const c=await api<Consent>('/recording/profiles/'+version.voice_profile_id+'/consent?org_id='+org.id,{method:'POST',body:{dictor_id:dictor,expected_version:consent.version,reference,signed_on:signed,expires_on:expires,confirmed}});if(alive.current){setConsent(c);setConfirmed(false);setReference('');setMessage('Согласие подтверждено.');setRefresh(x=>x+1)}})}
 async function revoke(){if(!version||!consent||!window.confirm('Отозвать согласие на новые записи?'))return;await perform(async()=>{const c=await api<Consent>('/recording/profiles/'+version.voice_profile_id+'/revoke?org_id='+org.id,{method:'POST',body:{expected_version:consent.version}});if(alive.current){setConsent(c);setMessage('Согласие отозвано.');setRefresh(x=>x+1)}})}
 async function assign(){await perform(async()=>{await api('/recording/assignments',{method:'POST',body:{version_id:vid,utterance_id:uid,dictor_id:dictor}});if(alive.current){setMessage('Реплика назначена.');setRefresh(x=>x+1)}})}
 function choose(id:string){if(busy||phase!=='idle')return;if(candidate&&!window.confirm('Удалить локальную непринятую запись?'))return;resetCapture();setSelected(id);setAssets([]);setAssetOffset(0);setSavedPreview('');setMessage('');setError(null)}
 async function record(){
  if(!a?.can_record||busy||phase!=='idle')return;
  if(!navigator.mediaDevices?.getUserMedia||typeof MediaRecorder==='undefined'||!MediaRecorder.isTypeSupported('audio/webm;codecs=opus')){setMediaError('Браузер не поддерживает запись WebM/Opus. Импортируйте WAV PCM16 или WebM/Opus.');return}
  resetCapture();const token=++operation.current;setPhase('requesting');let stage='capture';
  try{
   const mic=await navigator.mediaDevices.getUserMedia({audio:true,video:false});
   if(!alive.current||operation.current!==token){mic.getTracks().forEach(t=>t.stop());return}
   stream.current=mic;stage='encoder';const mr=new MediaRecorder(mic,{mimeType:'audio/webm;codecs=opus'});recorder.current=mr;
   const chunks:Blob[]=[];let total=0,invalid=false;
   mr.ondataavailable=e=>{if(!alive.current||operation.current!==token)return;if(e.data.size){total+=e.data.size;if(total>MAX_BYTES){invalid=true;setMediaError('Превышен размер 20 МиБ. Запишите реплику заново.');if(mr.state!=='inactive')mr.stop()}else chunks.push(e.data)}};
   mr.onerror=()=>{invalid=true;if(alive.current&&operation.current===token){setMediaError('Ошибка записи. Повторите попытку.');if(mr.state!=='inactive')mr.stop();else{stopTracks();setPhase('idle')}}};
   mr.onstop=()=>{stopTracks();recorder.current=null;if(!alive.current||operation.current!==token)return;setPhase('idle');if(!invalid&&total>0&&total<=MAX_BYTES){setCandidate(new Blob(chunks,{type:'audio/webm'}));key.current=crypto.randomUUID()}else if(!invalid)setMediaError('Запись пуста. Повторите попытку.')};
   stage='start';mr.start(250);started.current=performance.now();setPhase('recording');
   timer.current=window.setInterval(()=>{const ms=performance.now()-started.current;setElapsed(Math.min(MAX_MS,ms));if(ms>=MAX_MS-1000&&mr.state==='recording'){setPhase('stopping');mr.stop()}},100);
  }catch(e){if(alive.current&&operation.current===token){stopTracks();setPhase('idle');setMediaError(audioError(e,stage))}}
 }
 function stop(){if(recorder.current?.state==='recording'){setPhase('stopping');recorder.current.stop()}}
 function importFile(file:File|null){if(!file)return;setMediaError('');if(file.size<1||file.size>MAX_BYTES){setMediaError('Файл пуст или превышает 20 МиБ.');return}if(!/\.(wav|webm)$/i.test(file.name)){setMediaError('Поддерживаются только файлы WAV PCM16 и WebM/Opus.');return}setCandidate(new Blob([file],{type:/\.wav$/i.test(file.name)?'audio/wav':'audio/webm'}));key.current=crypto.randomUUID()}
 async function upload(){if(!candidate||!a?.can_record)return;await perform(async()=>{const ctl=new AbortController();uploadController.current=ctl;const timeout=window.setTimeout(()=>ctl.abort(),35000);try{const result=await rawUpload(a.id,key.current,candidate,ctl.signal);if(alive.current){resetCapture();setMessage('Оригинал сохранён: '+size(result.original_size)+'. Ожидает проверки качества.');setAssetOffset(0);setRefresh(x=>x+1)}}catch(e){if(ctl.signal.aborted)throw new ApiError(408,'audio_timeout');throw e}finally{window.clearTimeout(timeout);uploadController.current=null}})}
 async function listen(asset:Asset){await perform(async()=>{const res=await fetch(API+'/audio/assets/'+asset.id+'/original',{credentials:'same-origin',cache:'no-store',redirect:'error'});if(!res.ok){const e=await res.json();throw new ApiError(res.status,e.code,e.request_id)}const blob=await res.blob();if(alive.current)setSavedPreview(URL.createObjectURL(blob))})}
 return <div className="content-stack"><section className="welcome"><div><p className="eyebrow">Человеческий голос</p><h2>Очередь записи реплик</h2><p>Записывайте утверждённые тексты. Оригиналы хранятся приватно; обработка PCM и проверка качества выполняются офлайн.</p></div><span className="pill">Без звонков</span></section><section className="panel recording"><Problem error={error}/>{message&&<p role="status" className="notice">{message}</p>}
 {leader&&<section className="graph-settings"><h3>Назначение и согласие диктора</h3><fieldset disabled={busy||phase!=='idle'} className="recording-fields"><label className="field">Утверждённая версия<select aria-label="Утверждённая версия" value={vid} onChange={e=>setVid(e.target.value)}><option value="">Выберите версию</option>{versions.map(v=><option key={v.id} value={v.id}>{v.name} · v{v.version}</option>)}</select></label><label className="field">Диктор<select aria-label="Диктор" disabled={!consent||consent.profile_id!==version?.voice_profile_id} value={dictor} onChange={e=>{setDictor(e.target.value);setConfirmed(false)}}><option value="">Выберите диктора</option>{people.map(p=><option value={p.id} key={p.id}>{p.login}</option>)}</select></label>{consent&&<><p>Профиль: <strong>{consent.label}</strong> · {consentNames[consent.status]??consent.status}{consent.expires_on?' до '+consent.expires_on:''}</p>{consent.reference&&<p className="fine muted">Документ: {consent.reference} · {consent.signed_on}</p>}<label className="field">Реквизиты документа согласия<input maxLength={300} value={reference} onChange={e=>{setReference(e.target.value);setConfirmed(false)}}/></label><div className="knowledge-grid"><label className="field">Дата согласия<input type="date" value={signed} onChange={e=>{setSigned(e.target.value);setConfirmed(false)}}/></label><label className="field">Действует до<input type="date" value={expires} onChange={e=>{setExpires(e.target.value);setConfirmed(false)}}/></label></div><label className="check-label"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>Я проверил документ и разрешение на офлайн-запись голоса.</label><div className="toolbar"><button className="primary" disabled={!dictor||!reference.trim()||!signed||!expires||!confirmed} onClick={()=>void approve()}>Подтвердить согласие</button><button className="secondary" disabled={consent.status!=='active'} onClick={()=>void revoke()}>Отозвать согласие</button></div></>}<label className="field">Назначаемая реплика<select aria-label="Назначаемая реплика" disabled={!consent||consent.profile_id!==version?.voice_profile_id} value={uid} onChange={e=>setUid(e.target.value)}><option value="">Выберите реплику</option>{utterances.map(u=><option key={u.id} value={u.id}>{u.id} · {u.text.slice(0,100)}</option>)}</select></label><button className="secondary" disabled={!vid||!uid||!dictor||!consent||consent.profile_id!==version?.voice_profile_id} onClick={()=>void assign()}>Назначить реплику</button></fieldset></section>}
 <div className="section-heading"><h3>Назначенные реплики</h3><button className="secondary compact" disabled={busy||phase!=='idle'} onClick={()=>setRefresh(x=>x+1)}>Обновить очередь</button></div>{queue===null?<p role="status">Загружаем очередь…</p>:queue.length===0?<p className="muted">Нет назначенных реплик.</p>:<ul className="scenario-list">{queue.map(q=><li key={q.id}><div className="scenario-name"><strong>{q.scenario_name} · v{q.version} / {q.utterance_id}</strong><span>{q.text}</span><small>{consentNames[q.consent.status]} · оригиналов: {q.original_count}</small></div><button className="secondary compact" disabled={busy||phase!=='idle'} aria-label={'Открыть реплику '+q.utterance_id} onClick={()=>choose(q.id)}>Открыть</button></li>)}</ul>}<div className="toolbar"><button className="secondary compact" disabled={offset===0||dirty} onClick={()=>{setSelected(null);setOffset(x=>x-20)}}>Назад</button><button className="secondary compact" disabled={queue===null||queue.length<20||dirty} onClick={()=>{setSelected(null);setOffset(x=>x+20)}}>Далее</button></div>
 {a&&<section className="graph-settings recording-detail"><h3>Реплика {a.utterance_id}</h3><p className="recording-text">{a.text}</p><p>Согласие: <strong>{consentNames[a.consent.status]}</strong>{a.consent.expires_on?' до '+a.consent.expires_on:''}</p>{!a.can_record?<p className="notice">{a.dictor_id!==me.id?'Запись доступна только назначенному диктору.':'Запись заблокирована: нет действующего согласия для этого диктора.'}</p>:<><p className="muted fine">WebM/Opus или WAV PCM16 · до 20 МиБ · до 60 секунд. Микрофон включается только по кнопке.</p>{mediaError&&<p className="notice error" role="alert">{mediaError}</p>}<div className="toolbar"><button className="primary" disabled={busy||phase!=='idle'} onClick={()=>void record()}>{candidate?'Перезаписать':'Начать запись'}</button><button className="secondary" disabled={phase!=='recording'} onClick={stop}>Остановить запись</button><span role="status">{phase==='requesting'?'Ожидаем разрешение микрофона…':phase==='recording'?'Запись · '+Math.floor(elapsed/1000)+' с':phase==='stopping'?'Завершаем запись…':candidate?'Предпрослушивание готово':'Микрофон выключен'}</span></div><label className="field">Импорт WAV / WebM<input ref={fileInput} type="file" accept=".wav,.webm,audio/wav,audio/webm" disabled={busy||phase!=='idle'} onChange={e=>{importFile(e.target.files?.[0]??null);e.target.value=''}}/></label>{candidate&&preview&&<div className="recording-preview"><h4>Локальное предпрослушивание</h4><audio controls preload="metadata" src={preview} aria-label="Предпрослушивание записи" onError={()=>setMediaError('Браузер не может воспроизвести файл. Проверьте формат.')}/><p className="fine muted">{size(candidate.size)} · ещё не отправлено</p><div className="toolbar"><button className="primary" disabled={busy} onClick={()=>void upload()}>Сохранить оригинал</button><button className="secondary" disabled={busy} onClick={resetCapture}>Удалить локальную запись</button></div></div>}</>}
 <h3>Сохранённые оригиналы</h3>{assets.length===0?<p className="muted">Оригиналов пока нет.</p>:<ul className="plain-list">{assets.map(asset=><li key={asset.id}><div><strong>{asset.media_type} · {(asset.duration_ms/1000).toFixed(2)} с · {size(asset.original_size)}</strong><small className="fine digest">SHA-256: {asset.original_sha256}</small><AudioQC id={asset.id} leader={leader} disabled={dirty} onChange={()=>setManifestRevision(x=>x+1)} onExpired={onExpired}/></div><button className="secondary compact" disabled={busy} onClick={()=>void listen(asset)}>Прослушать оригинал</button></li>)}</ul>}{savedPreview&&<audio controls src={savedPreview} aria-label="Сохранённый оригинал"/>}<div className="toolbar"><button className="secondary compact" disabled={assetOffset===0||busy} onClick={()=>setAssetOffset(x=>x-20)}>Предыдущие оригиналы</button><button className="secondary compact" disabled={assets.length<20||busy} onClick={()=>setAssetOffset(x=>x+20)}>Следующие оригиналы</button></div></section>}
 {leader&&<AudioManifest key={vid||a?.version_id||''} version={vid||a?.version_id||''} revision={manifestRevision+refresh} disabled={dirty} onExpired={onExpired} onSimulator={onSimulator}/>}
 </section></div>
}
