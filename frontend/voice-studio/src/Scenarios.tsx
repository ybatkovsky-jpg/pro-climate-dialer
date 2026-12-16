import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, ApiError, type Me, type Organization } from './api';
import { canEdit, roleNames } from './navigation';
import { Problem } from './Problem';

interface ScenarioRow { id:string; name:string; revision:number; graph_digest:string; created_at:number; updated_at:number }
import {type Draft} from './graph';
import {GraphEditor} from './GraphEditor';
const PAGE=20;
const date=(seconds:number)=>new Intl.DateTimeFormat('ru-RU',{dateStyle:'medium',timeStyle:'short'}).format(new Date(seconds*1000));
function listPath(org:string,offset:number,limit=PAGE) {
  return '/scenarios?'+new URLSearchParams({org_id:org,limit:String(limit),offset:String(offset)});
}
function expired(e:unknown,onExpired:()=>void) {
  if(e instanceof ApiError && e.status===401){onExpired();return true;}return false;
}
export function Dashboard({org,me,onOpen,onExpired}:{org:Organization;me:Me;onOpen:()=>void;onExpired:()=>void}) {
  const [rows,setRows]=useState<ScenarioRow[]|null>(null),[error,setError]=useState<unknown>(null),[retry,setRetry]=useState(0);
  useEffect(()=>{
    const ctl=new AbortController();setRows(null);setError(null);
    api<{items:ScenarioRow[]}>(listPath(org.id,0,5),{signal:ctl.signal}).then(r=>{if(!ctl.signal.aborted)setRows(r.items)}).catch(e=>{if(!ctl.signal.aborted&&!expired(e,onExpired))setError(e)});
    return ()=>ctl.abort();
  },[org.id,retry]);
  return <div className="content-stack">
    <section className="welcome"><div><p className="eyebrow">Рабочее пространство организации</p><h2>{org.name}</h2><p>Управляйте черновиками сценариев. Подготовка к реальным звонкам пока недоступна.</p></div><button className="primary" onClick={onOpen}>Перейти к сценариям</button></section>
    <div className="summary-grid"><section className="panel metric"><span className="muted fine">Учётная запись</span><strong>{me.login}</strong><span>{roleNames[org.role]}</span></section><section className="panel metric"><span className="muted fine">Режим работы</span><strong>Офлайн</strong><span>Без реальных звонков</span></section><section className="panel metric"><span className="muted fine">Сценарии</span><strong>{rows===null?'—':rows.length===5?'5+':rows.length}</strong><span>В первой выборке (до 5)</span></section></div>
    <section className="panel"><div className="section-heading"><h2>Сценарии организации</h2><button className="secondary compact" onClick={onOpen}>Открыть список</button></div><Problem error={error}/>{error?<button className="secondary" onClick={()=>setRetry(x=>x+1)}>Повторить загрузку</button>:rows===null?<p role="status">Загружаем сценарии…</p>:rows.length===0?<p className="muted">Сценарии ещё не созданы.</p>:<ul className="plain-list">{rows.map(row=><li key={row.id}><strong>{row.name}</strong><span className="muted fine">Редакция {row.revision}</span></li>)}</ul>}</section>
    <section className="panel"><h2>Доступность функций</h2><div className="availability"><span>{canEdit(org.role)?'Создание и просмотр черновиков':'Просмотр черновиков'}</span><strong>Доступно</strong><span>Студия записи</span><span>{org.role==='manager'?'Недоступна':'По назначению и согласию'}</span><span>Обработка PCM и QC, офлайн-симуляция</span><span>{org.role==='owner'||org.role==='admin'?'Доступно':'Недоступно'}</span><span>Кампании, эксперименты, CRM и финансы</span><span>{org.role==='dictor'?'Недоступно':org.role==='manager'?'Просмотр':'Управление офлайн'}</span><span>Реальные звонки</span><span className="muted">Не подключены</span></div></section>
  </div>;
}

export function Scenarios({org,onExpired,onDirty,initialScenario}:{org:Organization;onExpired:()=>void;onDirty:(value:boolean)=>void;initialScenario?:string}) {
  const [rows,setRows]=useState<ScenarioRow[]|null>(null),[error,setError]=useState<unknown>(null),[offset,setOffset]=useState(0),[retry,setRetry]=useState(0);
  const [view,setView]=useState<string|null>(initialScenario??null),[detail,setDetail]=useState<Draft|null>(null),[detailError,setDetailError]=useState<unknown>(null),[detailRetry,setDetailRetry]=useState(0);
  const [creating,setCreating]=useState(false),[name,setName]=useState(''),[busy,setBusy]=useState(false),[createError,setCreateError]=useState<unknown>(null),[notice,setNotice]=useState('');
  const createRef=useRef<HTMLInputElement>(null),detailRef=useRef<HTMLHeadingElement>(null),openRef=useRef<HTMLButtonElement>(null);
  const active=useRef(true); const editorDirty=useRef(false); const updateDirty=useRef((value:boolean)=>{editorDirty.current=value;onDirty(value)}).current;
  useEffect(()=>{active.current=true;return()=>{active.current=false}},[]);
  useEffect(()=>{
    const ctl=new AbortController();setRows(null);setError(null);
    api<{items:ScenarioRow[]}>(listPath(org.id,offset),{signal:ctl.signal}).then(r=>{if(!ctl.signal.aborted)setRows(r.items)}).catch(e=>{if(!ctl.signal.aborted&&!expired(e,onExpired))setError(e)});
    return ()=>ctl.abort();
  },[org.id,offset,retry]);
  useEffect(()=>{
    if(!view)return;
    const ctl=new AbortController();setDetail(null);setDetailError(null);
    api<Draft>('/scenarios/'+encodeURIComponent(view),{signal:ctl.signal}).then(r=>{if(!ctl.signal.aborted){if(r.org_id!==org.id)throw new ApiError(404,'not_found');setDetail(r)}}).catch(e=>{if(!ctl.signal.aborted&&!expired(e,onExpired))setDetailError(e)});
    return ()=>ctl.abort();
  },[view,org.id,detailRetry]);
  useEffect(()=>{if(creating)createRef.current?.focus()},[creating]);
  useEffect(()=>{if(detail)detailRef.current?.focus()},[detail?.id]);
  async function create(event:FormEvent) {
    event.preventDefault();if(busy||!name.trim())return;
    setBusy(true);setCreateError(null);setNotice('');
    try {
      const row=await api<Draft>('/scenarios',{method:'POST',body:{org_id:org.id,name:name.trim()}});
      if(!active.current)return;
      if(row.org_id!==org.id)throw new ApiError(404,'not_found');
      setName('');setCreating(false);setOffset(0);setRetry(x=>x+1);setView(row.id);setNotice('Черновик создан.');
    }catch(e){if(active.current&&!expired(e,onExpired))setCreateError(e)}finally{if(active.current)setBusy(false)}
  }
  function closeCreate(){setCreating(false);setName('');setCreateError(null);requestAnimationFrame(()=>openRef.current?.focus())}
  function back(){if(editorDirty.current&&!window.confirm('Выйти без сохранения изменений графа?'))return;setView(null);setDetail(null);setDetailError(null);setNotice('');setRetry(x=>x+1)}
  if(view) return <div className="content-stack">
    <div className="toolbar"><button className="secondary" onClick={back}>← К списку сценариев</button>{notice&&<p role="status" className="success-text">{notice}</p>}</div>
    <section className="panel detail-panel"><Problem error={detailError}/>{detailError?<button className="secondary" onClick={()=>setDetailRetry(x=>x+1)}>Повторить загрузку</button>:!detail?<p role="status">Загружаем сценарий…</p>:<><div className="section-heading"><h2 ref={detailRef} tabIndex={-1}>{detail.name}</h2><span className="pill neutral">Черновик</span></div><p className="muted">Черновик сценария. Редактирование доступно в редакторе ниже для соответствующих ролей.</p><dl className="detail-grid" aria-label="Сохранённые данные сценария"><div><dt>Редакция</dt><dd>{detail.revision}</dd></div><div><dt>Блоки разговора</dt><dd>{detail.graph.nodes.length}</dd></div><div><dt>Текстовки</dt><dd>{detail.graph.utterances.length}</dd></div><div><dt>Голосовой профиль</dt><dd>{detail.graph.voice_profile_id?'Назначен':'Не назначен'}</dd></div></dl><div className="divider"/><h2>Текстовки</h2>{detail.graph.utterances.length===0?<p className="muted">В черновике пока нет реплик.</p>:<ul className="plain-list">{detail.graph.utterances.map(u=><li key={u.id}>{u.text}</li>)}</ul>}<details><summary>Технические сведения</summary><dl className="technical"><dt>Идентификатор</dt><dd>{detail.id}</dd><dt>Контрольная сумма графа</dt><dd>{detail.graph_digest}</dd></dl></details></>}</section>
    {detail&&canEdit(org.role)&&<GraphEditor key={detail.id} draft={detail} org={org} onDirty={updateDirty} onSaved={setDetail}/>}
  </div>;
  return <div className="content-stack"><section className="panel"><div className="section-heading"><div><h2>Библиотека сценариев</h2><p className="muted">Черновики выбранной организации. Данные загружаются из хранилища.</p></div>{canEdit(org.role)&&!creating&&<button ref={openRef} className="primary" onClick={()=>{setCreating(true);setNotice('')}}>Создать сценарий</button>}</div>{!canEdit(org.role)&&<p className="muted fine">Ваша роль позволяет просматривать сценарии.</p>}
    {creating&&<form className="create-form" onSubmit={create}><h2>Новый сценарий</h2><Problem error={createError}/>{createError instanceof ApiError && createError.status===0&&<p className="muted fine">Результат запроса неизвестен. Перед повторным созданием проверьте список.</p>}<label className="field" htmlFor="scenario-name">Название сценария<input ref={createRef} id="scenario-name" value={name} onChange={e=>setName(e.target.value)} required maxLength={200} disabled={busy}/></label><div className="toolbar"><button type="submit" className="primary" disabled={busy||!name.trim()}>{busy?'Сохраняем…':'Создать черновик'}</button><button type="button" className="secondary" disabled={busy} onClick={closeCreate}>Отмена</button></div></form>}
    <Problem error={error}/>{error?<button className="secondary" onClick={()=>setRetry(x=>x+1)}>Повторить загрузку</button>:rows===null?<p role="status">Загружаем сценарии…</p>:rows.length===0?<div className="empty"><h2>Нет сценариев на этой странице</h2><p className="muted">{offset===0?'Создайте первый черновик или дождитесь его создания менеджером.':'Вернитесь на предыдущую страницу.'}</p></div>:<ul className="scenario-list">{rows.map(row=><li key={row.id}><div className="scenario-name"><strong>{row.name}</strong><span className="muted fine">Редакция {row.revision} · {date(row.updated_at)}</span></div><button className="secondary compact" aria-label={'Открыть '+row.name} onClick={()=>{setView(row.id);setNotice('')}}>Открыть</button></li>)}</ul>}
    <div className="pagination"><button className="secondary compact" disabled={offset===0||rows===null} onClick={()=>setOffset(x=>Math.max(0,x-PAGE))}>Назад</button><span className="muted fine">Страница {offset/PAGE+1}</span><button className="secondary compact" disabled={rows===null||rows.length<PAGE} onClick={()=>setOffset(x=>x+PAGE)}>Далее</button></div></section></div>;
}
