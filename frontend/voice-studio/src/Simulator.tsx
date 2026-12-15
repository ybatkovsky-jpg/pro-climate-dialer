import {useEffect,useRef,useState} from 'react';
import {api,ApiError,type Organization} from './api';
import {Problem} from './Problem';

type Version={version_id:string;name:string;version:number;manifest_digest:string};
type Turn={text:string;intent:string;confidence:number;barge_in:boolean};
type Event={node:string|null;utterance:string|null;asset:string|null;sha256:string|null;reason:string;delivery:string};
type Result={events?:Event[];classifications?:{turn:number;intent:string;confidence:number}[];outcome:string;terminal:boolean;termination?:string;error?:string;flushes?:number;barge_in?:number;manifest_digest?:string};
type Run={id:string;version_id:string;status:string;result:Result;created_at?:number};
const intents:Record<string,string>={unknown:'Неизвестно / fallback',interested:'Интерес',price:'Цена',busy:'Занят',details:'Детали',conditioning:'Кондиционирование',ventilation:'Вентиляция',opt_out:'Не звонить',refusal:'Отказ',unsafe:'Небезопасное событие'};
const outcomes:Record<string,string>={needs_review:'Требуется проверка',completed:'Завершено',declined:'Отказ',do_not_contact_requested:'Запрет контакта',unsafe:'Небезопасное событие',technical_failure:'Техническое завершение'};
const deliveries:Record<string,string>={delivered:'Проиграно',interrupted:'Прервано',failed:'Ошибка',not_required:'Без клипа',pending:'Ожидание'};
const errors:Record<string,string>={missing_clip:'Отсутствует клип',changed_clip:'Нарушена целостность клипа / QC',consent_required:'Нет действующего согласия',clip_unavailable:'Клип недоступен',audio_mode_required:'Для перебивания нужен аудиорежим',simulation_failed:'Симуляция безопасно остановлена'};
const blank=():Turn=>({text:'',intent:'unknown',confidence:1,barge_in:false});

export function Simulator({org,onExpired}:{org:Organization;onExpired:()=>void}){
 const [versions,setVersions]=useState<Version[]>([]),[history,setHistory]=useState<Run[]>([]),[version,setVersion]=useState('');
 const [mode,setMode]=useState<'text'|'audio'>('text'),[turns,setTurns]=useState<Turn[]>([blank()]),[selected,setSelected]=useState<Run|null>(null);
 const [busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null),[notice,setNotice]=useState(''),[revision,setRevision]=useState(0);
 const request=useRef<AbortController|null>(null),alive=useRef(true);
 function fail(e:unknown){if(e instanceof ApiError&&e.status===401)onExpired();else setError(e)}
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;request.current?.abort()}},[]);
 useEffect(()=>{const ctl=new AbortController();const q='?org_id='+encodeURIComponent(org.id)+'&limit=50';
  Promise.all([api<{items:Version[]}>('/publications'+q,{signal:ctl.signal}),api<{items:Run[]}>('/simulations'+q,{signal:ctl.signal})])
  .then(([v,h])=>{if(!ctl.signal.aborted){setVersions(v.items);setHistory(h.items);setVersion(old=>v.items.some(x=>x.version_id===old)?old:v.items[0]?.version_id??'')}})
  .catch(e=>{if(!ctl.signal.aborted)fail(e)});
  return()=>ctl.abort();
 },[org.id,revision]);
 function update(i:number,patch:Partial<Turn>){setTurns(old=>old.map((t,j)=>i===j?{...t,...patch}:t))}
 async function execute(){
  if(request.current||!version||turns.some(t=>!t.text.trim()))return;
  const ctl=new AbortController();request.current=ctl;setBusy(true);setError(null);setNotice('');setSelected(null);
  try{
   const r=await api<Run>('/simulations',{method:'POST',body:{version_id:version,mode,turns:turns.map(t=>({...t,text:t.text.trim(),barge_in:mode==='audio'&&t.barge_in}))},signal:ctl.signal});
   if(alive.current&&!ctl.signal.aborted){setSelected(r);setNotice('Офлайн-прогон завершён.');setRevision(n=>n+1)}
  }catch(e){if(alive.current&&!ctl.signal.aborted)fail(e)}
  finally{if(request.current===ctl){request.current=null;if(alive.current)setBusy(false)}}
 }
 function stop(){request.current?.abort();setNotice('Ожидание результата остановлено. Серверный офлайн-прогон может завершиться в пределах лимита; проверьте историю.');setRevision(n=>n+1)}
 const r=selected?.result;
 return <div className="content-stack">
  <section className="welcome"><div><p className="eyebrow">Проверка сценария</p><h2>Офлайн-симуляция звонка</h2><p>Проверяйте опубликованные сценарии без телефонии. Намерения задаются вручную; аудиорежим использует синтетический вход PCM, а не микрофон.</p></div><span className="pill">Без звонков</span></section>
  <section className="panel"><Problem error={error}/>{notice&&<p role="status" className="notice">{notice}</p>}
   <fieldset disabled={busy} className="recording-fields"><label className="field">Опубликованная версия<select aria-label="Опубликованная версия" value={version} onChange={e=>{setVersion(e.target.value);setSelected(null)}}><option value="">Выберите версию</option>{versions.map(v=><option key={v.version_id} value={v.version_id}>{v.name} · v{v.version}</option>)}</select></label>
   {!versions.length&&<p className="muted">Нет опубликованных версий. Подготовьте манифест и опубликуйте сценарий в Студии записи.</p>}
   <label className="field">Режим<select aria-label="Режим" value={mode} onChange={e=>setMode(e.target.value as 'text'|'audio')}><option value="text">Текстовый</option><option value="audio">Аудио (синтетический PCM)</option></select></label>
   <h3>Реплики пользователя</h3>
   {turns.map((t,i)=><section className="graph-settings" key={i}><h4>Реплика {i+1}</h4><label className="field">Текст реплики {i+1}<textarea maxLength={1000} value={t.text} onChange={e=>update(i,{text:e.target.value})}/></label>
    <label className="field">Намерение {i+1}<select aria-label={'Намерение '+(i+1)} value={t.intent} onChange={e=>update(i,{intent:e.target.value})}>{Object.entries(intents).map(([v,label])=><option key={v} value={v}>{label}</option>)}</select></label>
    <label className="field">Уверенность {i+1} ({t.confidence.toFixed(2)})<input aria-label={'Уверенность '+(i+1)} type="range" min="0" max="1" step=".05" value={t.confidence} onChange={e=>update(i,{confidence:Number(e.target.value)})}/></label>
    {mode==='audio'&&<label className="check-label"><input type="checkbox" checked={t.barge_in} onChange={e=>update(i,{barge_in:e.target.checked})}/>Перебить предыдущую реплику (barge-in)</label>}
    <button className="secondary compact" onClick={()=>setTurns(old=>old.filter((_,j)=>j!==i))}>Удалить реплику {i+1}</button></section>)}
   <button className="secondary" disabled={turns.length>=30} onClick={()=>setTurns(old=>[...old,blank()])}>Добавить реплику</button>
   </fieldset><div className="toolbar"><button className="primary" disabled={busy||!version||turns.some(t=>!t.text.trim())} onClick={()=>void execute()}>{busy?'Выполняется…':'Запустить симуляцию'}</button><button className="secondary" disabled={!busy} onClick={stop}>Остановить ожидание</button></div>
  </section>
  {r&&<section className="panel" aria-label="Результат симуляции"><h2>Результат симуляции</h2><p><strong>{outcomes[r.outcome]??r.outcome}</strong> · {r.terminal?'Терминальное состояние':'Не завершено'}</p>{r.error&&<p role="alert" className="notice error">{errors[r.error]??'Ошибка симуляции'} ({r.error})</p>}
  {r.termination&&<p className="muted">Причина: {r.termination} · Barge-in: {r.barge_in??0} · Flush: {r.flushes??0}</p>}
  {r.manifest_digest&&<p className="fine digest">Манифест SHA-256: {r.manifest_digest}</p>}
  <h3>Маршрут</h3><ol className="plain-list">{r.events?.map((e,i)=><li key={i}><div><strong>{e.node??'Завершение'} · {deliveries[e.delivery]??e.delivery}</strong><p>{e.reason} · {e.utterance??'Без реплики'}</p>{e.asset&&<small className="fine digest">Asset: {e.asset}<br/>SHA-256: {e.sha256}</small>}</div></li>)}</ol>
  <h3>Классификация</h3><ul className="plain-list">{r.classifications?.map(c=><li key={c.turn}>{c.turn}. {intents[c.intent]??c.intent} · {c.confidence.toFixed(2)}</li>)}</ul></section>}
  <section className="panel"><div className="section-heading"><h2>История запусков</h2><button className="secondary compact" disabled={busy} onClick={()=>setRevision(n=>n+1)}>Обновить историю</button></div>{history.length===0?<p className="muted">Запусков пока нет.</p>:<ul className="scenario-list">{history.map(h=><li key={h.id}><div className="scenario-name"><strong>{outcomes[h.result.outcome]??h.result.outcome}</strong><small>{h.created_at?new Date(h.created_at*1000).toLocaleString('ru-RU'):''} · {h.status}</small><small className="digest">{h.id}</small></div><button className="secondary compact" disabled={busy} onClick={()=>setSelected(h)}>Открыть результат</button></li>)}</ul>}</section>
 </div>
}
