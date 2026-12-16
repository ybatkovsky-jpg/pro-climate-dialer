import {useEffect,useRef,useState,type FormEvent} from 'react';
import {api,ApiError,type Organization} from './api';
import {Problem} from './Problem';
import {type KnowledgeVersion,kinds as knowledgeKinds} from './knowledgeTypes';
import {type Draft,type Graph,type Profile,kinds,outcomes,edges,textFor} from './graph';

type Brief={goal:string;product:string;facts:string;tone:'business'|'friendly'|'expert';constraints:string};
type Alternative={id:string;text:string;rationale:string};
type Proposal={graph:Graph;alternatives:Alternative[];objections:{label:string;node_id:string}[];critique:string[]};
type Status='running'|'ready'|'failed'|'applied'|'rejected';
type JobSummary={id:string;status:Status;base_revision:number;provider:string;created_at:number};
type Job=JobSummary&{scenario_id:string;org_id:string;base_digest:string;base_graph:Graph;brief:Brief;proposal:Proposal|null;error_code:string|null;deadline:number;applied_revision:number|null;selected_alternative:string|null;knowledge:KnowledgeVersion[]};
const labels:Record<Status,string>={running:'Выполняется',ready:'Готово к рассмотрению',failed:'Ошибка генерации',applied:'Применено к черновику',rejected:'Отклонено'};
const empty:Brief={goal:'',product:'',facts:'',tone:'business',constraints:''};
const providerLabel=(p:string)=>p==='mock-v1'?'Офлайн-шаблон (без ИИ)':p==='openai-opt-in-v1'?'Внешний ИИ':'Провайдер '+p;
function selectedGraph(p:Proposal,alternative:string):Graph{
 const text=p.alternatives.find(a=>a.id===alternative)?.text;
 const entry=p.graph.nodes.find(n=>n.id===p.graph.entry);
 return {...p.graph,utterances:p.graph.utterances.map(u=>u.id===entry?.utterance_id&&text?{...u,text}:u)};
}
function stable(value:unknown):string{
 if(Array.isArray(value)){
  const items=value.map(stable).sort();return '['+items.join(',')+']';
 }
 if(value!==null&&typeof value==='object'){
  const obj=value as Record<string,unknown>;return '{'+Object.keys(obj).sort().map(k=>JSON.stringify(k)+':'+stable(obj[k])).join(',')+'}';
 }
 return JSON.stringify(value);
}
function diff(before:Graph,after:Graph){
 const result:{kind:string;id:string;before:string;after:string}[]=[];
 for(const field of ['nodes','utterances'] as const){
  const old=new Map(before[field].map(x=>[x.id,stable(x)])),next=new Map(after[field].map(x=>[x.id,stable(x)]));
  for(const id of new Set([...old.keys(),...next.keys()])){
   if(old.get(id)!==next.get(id))result.push({kind:field==='nodes'?'Блок':'Текстовка',id,before:old.get(id)??'—',after:next.get(id)??'—'});
  }
 }
 for(const field of ['entry','voice_profile_id','global_routes','limits'] as const){
  if(stable(before[field])!==stable(after[field]))result.push({kind:'Правило',id:field,before:JSON.stringify(before[field]),after:JSON.stringify(after[field])});
 }
 return result;
}
export function Generator({draft,org,onClose,onDraft}:{draft:Draft;org:Organization;onClose:()=>void;onDraft:(d:Draft)=>void}){
 const [current,setCurrent]=useState(draft),[brief,setBrief]=useState<Brief>(empty),[profile,setProfile]=useState(draft.graph.voice_profile_id??''),[profiles,setProfiles]=useState<Profile[]>([]);
 const [history,setHistory]=useState<JobSummary[]>([]),[offset,setOffset]=useState(0),[job,setJob]=useState<Job|null>(null),[choice,setChoice]=useState(''),[confirmed,setConfirmed]=useState(false);
 const [busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null),[message,setMessage]=useState(''),[refresh,setRefresh]=useState(0);
 const [profileLabel,setProfileLabel]=useState('');
 const [knowledge,setKnowledge]=useState<KnowledgeVersion[]>([]),[picked,setPicked]=useState<KnowledgeVersion[]>([]),[knowledgeOffset,setKnowledgeOffset]=useState(0),[knowledgeError,setKnowledgeError]=useState<unknown>(null);
 useEffect(()=>{const ctl=new AbortController();setKnowledgeError(null);api<{items:KnowledgeVersion[]}>('/knowledge/approved?'+new URLSearchParams({org_id:org.id,limit:'20',offset:String(knowledgeOffset)}),{signal:ctl.signal}).then(r=>{if(!ctl.signal.aborted)setKnowledge(r.items)}).catch(e=>{if(!ctl.signal.aborted){setKnowledge([]);setKnowledgeError(e)}});return()=>ctl.abort()},[org.id,knowledgeOffset,refresh]);
 const pending=useRef<{key:string;body:unknown}|null>(null),active=useRef(true),controller=useRef<AbortController|null>(null);
 const title=useRef<HTMLHeadingElement>(null);
 const path='/generation/jobs';
 useEffect(()=>{active.current=true;title.current?.focus();return()=>{active.current=false;controller.current?.abort()}},[]);
 useEffect(()=>{const ctl=new AbortController();
  Promise.all([api<{items:Profile[]}>('/voice-profiles?'+new URLSearchParams({org_id:org.id,limit:'200'}),{signal:ctl.signal}),
    api<{items:JobSummary[]}>(path+'?'+new URLSearchParams({scenario_id:draft.id,limit:'20',offset:String(offset)}),{signal:ctl.signal})])
    .then(([p,j])=>{if(!ctl.signal.aborted){setProfiles(p.items);setHistory(j.items)}})
    .catch(e=>{if(!ctl.signal.aborted)setError(e)});
  return()=>ctl.abort();
 },[org.id,draft.id,offset,refresh]);
 function display(j:Job){if(j.scenario_id!==draft.id||j.org_id!==org.id)throw new ApiError(404,'not_found');setJob(j);setChoice(j.selected_alternative??j.proposal?.alternatives[0]?.id??'');setConfirmed(false);}
 useEffect(()=>{
  if(job?.status!=='running')return;
  const ctl=new AbortController();
  const timer=window.setInterval(()=>{api<Job>(path+'/'+job.id,{signal:ctl.signal}).then(j=>{if(!ctl.signal.aborted&&j.status!=='running'){display(j);setRefresh(x=>x+1)}}).catch(e=>{if(!ctl.signal.aborted)setError(e)})},1500);
  return()=>{ctl.abort();window.clearInterval(timer)};
 },[job?.id,job?.status]);
 async function perform(fn:(signal:AbortSignal)=>Promise<void>){
  if(busy)return;setBusy(true);setError(null);setMessage('');
  const ctl=new AbortController();controller.current=ctl;
  const timer=window.setTimeout(()=>ctl.abort(),35000);
  try{await fn(ctl.signal)}catch(e){if(active.current){setError(ctl.signal.aborted?new ApiError(504,'generation_timeout'):e);
   if(e instanceof ApiError&&e.jobId){try{const j=await api<Job>(path+'/'+e.jobId,{signal:ctl.signal});if(active.current){display(j);if(j.status!=='running')pending.current=null}}catch{/* original error retained */}}
  }}finally{window.clearTimeout(timer);if(active.current){setBusy(false);setRefresh(x=>x+1)}}
 }
 function field<K extends keyof Brief>(key:K,value:Brief[K]){setBrief(b=>({...b,[key]:value}));pending.current=null;setConfirmed(false)}
 async function generate(e:FormEvent){e.preventDefault();await perform(async signal=>{
  if(!pending.current)pending.current={key:crypto.randomUUID(),body:{scenario_id:draft.id,voice_profile_id:profile,expected_revision:current.revision,brief,knowledge:picked.map(v=>({version_id:v.id,digest:v.digest}))}};
  const request=pending.current;const j=await api<Job>(path,{method:'POST',body:{...request.body as object,idempotency_key:request.key},signal});
  if(active.current){display(j);pending.current=null}
 })}
 async function open(id:string){await perform(async signal=>{const j=await api<Job>(path+'/'+id,{signal});if(active.current){display(j);setBrief(j.brief);setPicked(j.knowledge??[]);setProfile(j.proposal?.graph.voice_profile_id??profile);pending.current=null}})}
 async function makeProfile(){await perform(async signal=>{const p=await api<Profile>('/voice-profiles',{method:'POST',body:{org_id:org.id,label:profileLabel.trim()},signal});if(active.current){setProfiles(x=>[p,...x]);setProfile(p.id);setProfileLabel('');pending.current=null;setMessage('Создан профиль, согласие диктора не подтверждено.')}})}
 async function reloadDraft(){await perform(async signal=>{const d=await api<Draft>('/scenarios/'+draft.id,{signal});if(active.current){if(d.org_id!==org.id)throw new ApiError(404,'not_found');setCurrent(d);onDraft(d);setConfirmed(false);pending.current=null;setMessage('Загружена актуальная сохранённая редакция. Предложение не изменено.')}})}
 async function apply(){if(!job||!confirmed)return;await perform(async signal=>{
  const d=await api<Draft>(path+'/'+job.id+'/apply',{method:'POST',body:{expected_revision:job.base_revision,expected_digest:job.base_digest,alternative_id:choice},signal});
  if(active.current){setCurrent(d);onDraft(d);setJob(j=>j?{...j,status:'applied',applied_revision:d.revision,selected_alternative:choice}:j);setMessage('Предложение применено: редакция '+d.revision+'. Не утверждено и не опубликовано.');setConfirmed(false)}
 })}
 async function reject(){if(!job)return;await perform(async signal=>{const j=await api<Job>(path+'/'+job.id+'/reject',{method:'POST',signal});if(active.current){display(j);setMessage('Предложение отклонено. Черновик не изменён.')}})}
 const proposal=job?.proposal,graph=proposal?selectedGraph(proposal,choice):null,changes=graph?diff(current.graph,graph):[],stale=job?.base_revision!==current.revision||job?.base_digest!==current.graph_digest;
 return <section className="panel generator" aria-label="Генератор сценариев">
  <div className="section-heading"><div><h2 ref={title} tabIndex={-1}>Генератор сценариев</h2><p className="muted fine">Сохранённая редакция {current.revision} · Предложения не публикуются автоматически</p></div><button className="secondary" disabled={busy} onClick={onClose}>Вернуться в редактор</button></div>
  <div className="notice">По умолчанию используется детерминированный офлайн-шаблон, а не LLM. Внешний провайдер доступен только при явной настройке оператора. Не вводите секреты или персональные данные.</div>
  <Problem error={error}/>{message&&<p role="status" className="notice">{message}</p>}
  {error instanceof ApiError&&(error.status===409||error.status===0||error.status===504)&&<button className="secondary" disabled={busy} onClick={()=>void reloadDraft()}>Загрузить актуальный черновик</button>}
  <form className="generator-form" onSubmit={generate}><fieldset disabled={busy}><legend>Бриф</legend>
   <label className="field">Цель разговора (до 500 символов)<textarea required maxLength={500} value={brief.goal} onChange={e=>field('goal',e.target.value)}/></label>
   <label className="field">Продукт или услуга (до 200 символов)<input required maxLength={200} value={brief.product} onChange={e=>field('product',e.target.value)}/></label>
   <label className="field">Сведения брифа, не проверены (до 2000 символов)<textarea maxLength={2000} value={brief.facts} onChange={e=>field('facts',e.target.value)}/></label>
   <label className="field">Тон<select aria-label="Тон" value={brief.tone} onChange={e=>field('tone',e.target.value as Brief['tone'])}><option value="business">Деловой</option><option value="friendly">Дружелюбный</option><option value="expert">Экспертный</option></select></label>
   <label className="field">Ограничения (до 1000 символов)<textarea maxLength={1000} value={brief.constraints} onChange={e=>field('constraints',e.target.value)}/></label>
   <label className="field">Голосовой профиль<select aria-label="Голосовой профиль" required value={profile} onChange={e=>{setProfile(e.target.value);pending.current=null}}><option value="">Выберите профиль</option>{profile&&!profiles.some(p=>p.id===profile)&&<option value={profile}>{profile}</option>}{profiles.map(p=><option key={p.id} value={p.id}>{p.label} · {p.consent_state}</option>)}</select></label>
   <div className="toolbar"><label className="field">Новый профиль<input maxLength={200} value={profileLabel} onChange={e=>setProfileLabel(e.target.value)}/></label><button type="button" className="secondary" disabled={!profileLabel.trim()} onClick={()=>void makeProfile()}>Создать профиль</button></div>
   <section className="graph-settings"><h3>Утверждённые знания</h3><p className="muted fine">До 8 версий. Исследования и гипотезы — контекст, только факт компании — утверждённые корпоративные сведения. Офлайн-шаблон не интерпретирует содержание.</p><Problem error={knowledgeError}/>{knowledge.length===0?<p className="muted">Нет утверждённых знаний на этой странице.</p>:knowledge.map(v=><label className="alternative" key={v.id}><input type="checkbox" checked={picked.some(p=>p.id===v.id)} disabled={picked.length>=8&&!picked.some(p=>p.id===v.id)} onChange={e=>{setPicked(p=>e.target.checked?[...p,v]:p.filter(x=>x.id!==v.id));pending.current=null;setConfirmed(false)}}/><span><strong>{v.card.title}</strong><small>{knowledgeKinds[v.card.kind]} · версия {v.version} · {v.card.source.title}, {v.card.source.year}</small></span></label>)}<div className="toolbar"><button type="button" className="secondary compact" disabled={knowledgeOffset===0} onClick={()=>setKnowledgeOffset(x=>x-20)}>Предыдущие знания</button><button type="button" className="secondary compact" disabled={knowledge.length<20} onClick={()=>setKnowledgeOffset(x=>x+20)}>Следующие знания</button></div><p>Выбрано: {picked.length}/8</p>{picked.map(v=><div className="toolbar" key={v.id}><span className="fine">{v.card.title} · v{v.version}</span><button type="button" className="secondary compact" onClick={()=>{setPicked(p=>p.filter(x=>x.id!==v.id));pending.current=null}}>Убрать {v.card.title}</button></div>)}</section>
   <div className="toolbar"><button className="primary" type="submit" disabled={!profile||!brief.goal.trim()||!brief.product.trim()||job?.status==='running'}>{busy?'Выполняется…':pending.current?'Повторить запрос':'Сформировать предложение'}</button><span className="muted fine">Лимит провайдера 30 секунд; при неизвестном результате повтор использует тот же ключ.</span></div>
  </fieldset></form>
  <section className="graph-settings"><h3>История заданий</h3>{history.length===0?<p className="muted">Нет заданий.</p>:<ul className="scenario-list">{history.map(j=><li key={j.id}><div><strong>{labels[j.status]}</strong><p className="fine muted">Редакция {j.base_revision} · {providerLabel(j.provider)}</p></div><button className="secondary compact" disabled={busy} onClick={()=>void open(j.id)}>Открыть задание</button></li>)}</ul>}<div className="toolbar"><button className="secondary compact" disabled={offset===0||busy} onClick={()=>setOffset(x=>x-20)}>Назад</button><button className="secondary compact" disabled={history.length<20||busy} onClick={()=>setOffset(x=>x+20)}>Далее</button><button className="secondary compact" disabled={busy} onClick={()=>setRefresh(x=>x+1)}>Обновить</button></div></section>
  {job&&<section className="graph-settings"><h3>Предложение · {labels[job.status]}</h3><p className="muted">{providerLabel(job.provider)} · основа {job.base_revision}</p>{job.status==='failed'&&<Problem error={new ApiError(job.error_code==='generation_timeout'?504:422,job.error_code??'generation_invalid')}/>}
   <h3>Источники задания ({job.knowledge?.length??0})</h3>{(job.knowledge??[]).map(v=><details key={v.id}><summary>{v.card.title} · {knowledgeKinds[v.card.kind]} · версия {v.version}</summary><p>{v.card.statement}</p><p className="muted fine">{v.card.source.title} · {v.card.source.year} · {v.card.source.url}</p><p className="fine digest">SHA-256: {v.digest}</p></details>)}
   {job.status==='running'&&<p role="status">Задание выполняется. Статус обновляется.</p>}
   {proposal&&graph&&<><h3>Варианты вступления ({proposal.alternatives.length})</h3><fieldset disabled={busy||job.status!=='ready'} className="alternatives"><legend>Выберите один вариант</legend>{proposal.alternatives.map(a=><label key={a.id} className="alternative"><input type="radio" name="intro" value={a.id} checked={choice===a.id} onChange={()=>{setChoice(a.id);setConfirmed(false)}}/><span><strong>{a.text}</strong><small>{a.rationale}</small></span></label>)}</fieldset>
   <h3>Ветви и возражения</h3><ul className="plain-list">{graph.nodes.map(n=><li key={n.id}><div><strong>{n.id} · {kinds[n.type]}</strong><p>{textFor(graph,n)||'Без реплики'}</p><small>{n.type==='end'?outcomes[n.outcome]:edges(graph).filter(e=>e.from===n.id).map(e=>e.label+' → '+e.to).join('; ')}</small></div></li>)}</ul><p className="fine muted">Глобальные правила: отказ, запрет контакта, небезопасная ситуация.</p><ul>{proposal.objections.map((o,i)=><li key={i}>{o.label} → {o.node_id}</li>)}</ul>
   <h3>Критика предложения</h3><ul>{proposal.critique.map((c,i)=><li key={i}>{c}</li>)}</ul>
   <h3>Реплики для проверки и записи ({graph.utterances.length})</h3><p className="muted fine">Наличие готового аудио не проверено. Это список текстов, а не подтверждённая запись.</p><ul className="plain-list">{graph.utterances.map(u=><li key={u.id}>{u.text}</li>)}</ul>
   <h3>Различия с сохранённым графом</h3><p className="muted fine">Текущий черновик: редакция {current.revision}. Применение заменяет граф целиком.</p><div className="generation-diff">{changes.length===0&&<p className="muted">Различий нет.</p>}{changes.map(d=><details key={d.kind+d.id}><summary>{d.kind} · {d.id}</summary><div className="compare"><div><h4>Сейчас</h4><pre>{d.before}</pre></div><div><h4>Предложение</h4><pre>{d.after}</pre></div></div></details>)}</div>
   {job.status==='ready'&&<>{stale&&<p role="alert" className="notice error">Основа устарела. Сформируйте новое предложение для актуальной редакции. Ваше предложение сохранено в истории.</p>}<label className="check-label"><input type="checkbox" checked={confirmed} disabled={busy||stale} onChange={e=>setConfirmed(e.target.checked)}/>Я проверил различия и подтверждаю замену черновика.</label><div className="toolbar"><button className="primary" disabled={busy||stale||!choice||!confirmed} onClick={()=>void apply()}>Применить к черновику</button><button className="secondary" disabled={busy} onClick={()=>void reject()}>Отклонить</button><button className="secondary" disabled={busy} onClick={()=>void reloadDraft()}>Проверить актуальную редакцию</button></div></>}
   </>}
  </section>}
 </section>
}
