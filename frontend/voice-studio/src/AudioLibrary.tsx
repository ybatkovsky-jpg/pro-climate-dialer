import {useEffect,useState} from 'react';
import {API,api,ApiError,errorText} from './api';

type PCM={id:string;sha256:string;size:number;duration_ms:number;qc_state:'passed'|'failed';qc:{reasons:string[];peak:number;rms:number;silence_ratio:number;clipping_ratio:number}};
type Processing={pcm:PCM|null;qc_state:string};
type Entry={utterance_id:string;text_digest:string;original_id?:string;original_sha256?:string;pcm_id?:string;pcm_sha256?:string};
type Manifest={graph_digest:string;version_id:string;voice_profile_id:string;digest:string;entries:Entry[];errors:{utterance_id?:string;code:string}[];ready:boolean;published:boolean};
const reasons:Record<string,string>={format:'Неверный формат',too_short:'Слишком короткая запись',silence:'Тишина',clipping:'Клиппинг',low_peak:'Низкая амплитуда'};
function wavBlob(raw:ArrayBuffer){
 const h=new ArrayBuffer(44),v=new DataView(h),b=new Uint8Array(h);
 for(const [offset,label] of [[0,'RIFF'],[8,'WAVE'],[12,'fmt '],[36,'data']] as const)b.set(new TextEncoder().encode(label),offset);
 v.setUint32(4,36+raw.byteLength,true);v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,8000,true);v.setUint32(28,16000,true);v.setUint16(32,2,true);v.setUint16(34,16,true);v.setUint32(40,raw.byteLength,true);
 return new Blob([h,raw],{type:'audio/wav'});
}
export function AudioQC({id,leader,disabled,onChange,onExpired}:{id:string;leader:boolean;disabled:boolean;onChange:()=>void;onExpired:()=>void}){
 const [state,setState]=useState<Processing|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[preview,setPreview]=useState('');
 useEffect(()=>{const ctl=new AbortController();api<Processing>('/audio/assets/'+id+'/processing',{signal:ctl.signal}).then(x=>{if(!ctl.signal.aborted)setState(x)}).catch(e=>{if(!ctl.signal.aborted)setError(errorText(e))});return()=>ctl.abort()},[id]);
 useEffect(()=>()=>{if(preview)URL.revokeObjectURL(preview)},[preview]);
 async function act(process:boolean){
  if(busy||disabled)return;setBusy(true);setError('');
  try{
   if(process){const p=await api<PCM>('/audio/assets/'+id+'/process',{method:'POST',body:{}});setState({pcm:p,qc_state:p.qc_state});onChange()}
   else{const r=await fetch(API+'/audio/assets/'+id+'/pcm',{credentials:'same-origin',cache:'no-store',redirect:'error'});if(!r.ok){const e=await r.json();throw new ApiError(r.status,e.code,e.request_id)}setPreview(URL.createObjectURL(wavBlob(await r.arrayBuffer())))}
  }catch(e){if(e instanceof ApiError&&e.status===401)onExpired();else setError(errorText(e))}finally{setBusy(false)}
 }
 const p=state?.pcm;
 return <div className="recording-preview" data-testid="audio-qc"><p>QC: <strong>{!state?'Загрузка…':p?.qc_state==='passed'?'Пройден':p?.qc_state==='failed'?'Не пройден':'Ожидает проверки'}</strong></p>{p&&<><p className="fine">PCM16 LE · 8 кГц · mono · {p.duration_ms} мс · {p.size} байт</p><p className="fine digest">PCM SHA-256: {p.sha256}</p><p className="fine">Пик: {p.qc.peak} · RMS: {p.qc.rms} · Тишина: {(p.qc.silence_ratio*100).toFixed(2)}% · Клиппинг: {(p.qc.clipping_ratio*100).toFixed(2)}%</p>{p.qc.reasons.length>0&&<p role="status">{p.qc.reasons.map(x=>reasons[x]??x).join(' · ')}</p>}</>}
 {error&&<p role="alert" className="notice error">{error}</p>}
 <div className="toolbar">{leader&&state&&!p&&<button className="secondary compact" disabled={disabled||busy} onClick={()=>void act(true)}>Обработать PCM</button>}{p&&<button className="secondary compact" disabled={disabled||busy} onClick={()=>void act(false)}>Прослушать PCM</button>}</div>{preview&&<audio controls src={preview} aria-label="Телефонный PCM"/>}</div>
}
type Publication={published:boolean;offline_only:boolean;manifest_digest:string;manifest:Manifest};
export function AudioManifest({version,revision,disabled,onExpired,onSimulator}:{version:string;revision:number;disabled:boolean;onExpired:()=>void;onSimulator:()=>void}){
 const [m,setM]=useState<Manifest|null>(null),[publication,setPublication]=useState<Publication|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[confirmed,setConfirmed]=useState(false),[checked,setChecked]=useState(false);
 useEffect(()=>{setM(null);setPublication(null);setChecked(false);setConfirmed(false);setError('');if(!version)return;const ctl=new AbortController();
 Promise.all([api<Manifest>('/recording/versions/'+version+'/manifest',{signal:ctl.signal}),
 api<Publication>('/versions/'+version+'/publication',{signal:ctl.signal}).catch(e=>{if(e instanceof ApiError&&e.status===404)return null;throw e})])
 .then(([x,p])=>{if(!ctl.signal.aborted){setM(x);setPublication(p);setChecked(true)}})
 .catch(e=>{if(!ctl.signal.aborted){if(e instanceof ApiError&&e.status===401)onExpired();else setError(errorText(e))}});
 return()=>ctl.abort()},[version,revision]);
 async function prepare(){setBusy(true);setError('');setM(null);setConfirmed(false);try{setM(await api<Manifest>('/recording/versions/'+version+'/prepare',{method:'POST',body:{}}))}catch(e){if(e instanceof ApiError&&e.status===401)onExpired();else setError(errorText(e))}finally{setBusy(false)}}
 async function publish(){
 if(!m?.ready||!confirmed||busy||disabled||publication||!checked)return;
 setBusy(true);setError('');
 try{const p=await api<Publication>('/versions/'+version+'/publish-offline',{method:'POST',body:{expected_digest:m.graph_digest,expected_manifest_digest:m.digest}});setPublication(p);setConfirmed(false)}
 catch(e){if(e instanceof ApiError&&e.status===401)onExpired();else{setError(e instanceof ApiError&&e.status===409?'Публикация отклонена (409, '+e.code+'). '+errorText(e):errorText(e));setConfirmed(false)}}finally{setBusy(false)}
 }
 if(!version)return null;
 return <section className="graph-settings" data-testid="audio-manifest"><h3>Манифест аудио</h3><p className="muted fine">Только проверка готовности. Не публикует сценарий и не разрешает звонки.</p><button className="secondary" disabled={disabled||busy} onClick={()=>void prepare()}>Подготовить к публикации</button>{error&&<p role="alert" className="notice error">{error}</p>}{m&&<><p role="status"><strong>{m.ready?'Готов к дальнейшей проверке':'Подготовка заблокирована'}</strong> · {m.entries.filter(e=>e.pcm_id&&!m.errors.some(x=>x.utterance_id===e.utterance_id)).length}/{m.entries.length} реплик · {publication?'Опубликовано офлайн':'Не опубликовано'}</p><p className="fine digest">Digest: {m.digest}</p><p className="fine digest">Профиль: {m.voice_profile_id}</p><ul className="plain-list">{m.entries.map(e=><li key={e.utterance_id}><div><strong>{e.utterance_id}</strong><p className="fine digest">Оригинал: {e.original_sha256??'—'}</p><p className="fine digest">PCM: {e.pcm_sha256??'—'}</p></div></li>)}</ul>{m.errors.map((e,i)=><p key={i} role="alert" className="notice error">{e.utterance_id??'Профиль'}: {errorText(new ApiError(409,e.code))}</p>)}<p className="fine muted">Готовность требует QC-passed PCM для каждой реплики и целостности оригиналов и PCM. Отсутствие подходящей записи блокирует публикацию.</p></>}{publication?<div className="notice" role="status"><strong>Опубликовано офлайн</strong> · published / offline_only<p className="fine digest">Закреплённый манифест: {publication.manifest_digest}</p><p>Снимок неизменяем. Реальные звонки запрещены.</p><button className="secondary" disabled={disabled||busy} onClick={onSimulator}>Перейти в симулятор</button></div>:<><label className="check-label"><input type="checkbox" checked={confirmed} disabled={disabled||busy||!m?.ready||!checked} onChange={e=>setConfirmed(e.target.checked)}/>Подтверждаю неизменяемую офлайн-публикацию текущего манифеста.</label><button className="primary" disabled={disabled||busy||!m?.ready||!confirmed||!checked} onClick={()=>void publish()}>Опубликовать офлайн</button></>}</section>
}
