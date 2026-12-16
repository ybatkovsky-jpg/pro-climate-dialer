import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, ApiError, errorText, type Me, type Organization } from './api';
import { nav, roleNames, type Section } from './navigation';

import { Problem } from './Problem';
import { Dashboard, Scenarios } from './Scenarios';
import { Knowledge } from './Knowledge';
import { Recording } from './Recording';
import { Simulator } from './Simulator';
import { Campaigns } from './Campaigns';
import { Experiments } from './Experiments';
import { Experience } from './Experience';
import { Proposals } from './Proposals';
import { CrmWorkspace, FinanceWorkspace } from './CrmFinance';

function Login({onLogin,notice}:{onLogin:()=>Promise<void>;notice:string}) {
  const [login,setLogin]=useState(''), [password,setPassword]=useState('');
  const [busy,setBusy]=useState(false), [error,setError]=useState<unknown>(null);
  async function submit(event:FormEvent) {
    event.preventDefault(); if(busy)return;
    setBusy(true);setError(null);
    try { await api('/auth/login',{method:'POST',body:{login,password}});setPassword('');await onLogin(); }
    catch(e){setError(e);}finally{setBusy(false);}
  }
  return <main className="login-page"><section className="login-intro"><div className="brand"><span className="brand-mark" aria-hidden="true">П</span><div>Про Климат<small>Студия сценариев</small></div></div><div><p className="eyebrow">Рабочее пространство</p><h1>Управление голосовыми сценариями</h1><p>Создавайте и согласовывайте технологию общения с клиентами. Сейчас доступен офлайн-контур.</p></div><span className="login-foot">Защищённый доступ · Без реальных звонков</span></section><section className="login-right"><form className="panel login-form" onSubmit={submit}><p className="eyebrow">Доступ к системе</p><h2>Вход в приложение</h2><p className="muted">Используйте учётную запись вашей организации.</p>{notice&&<p role="status" className="notice">{notice}</p>}<Problem error={error}/><label htmlFor="login">Логин</label><input id="login" autoComplete="username" required minLength={3} maxLength={64} pattern="[a-z0-9][a-z0-9_.\-]{2,63}" value={login} onChange={e=>setLogin(e.target.value)}/><label htmlFor="password">Пароль</label><input id="password" type="password" autoComplete="current-password" required minLength={12} maxLength={128} value={password} onChange={e=>setPassword(e.target.value)}/><button className="primary" disabled={busy}>{busy?'Вход…':'Войти'}</button><p className="muted fine">Учётные записи создаёт администратор. Самостоятельная регистрация недоступна.</p></form></section></main>;
}
export function App() {
  const [me,setMe]=useState<Me|null>(null), [orgs,setOrgs]=useState<Organization[]>([]);
  const [orgId,setOrgId]=useState(''), [loading,setLoading]=useState(true), [error,setError]=useState<unknown>(null);
  const [section,setSection]=useState<Section>('home'), [busy,setBusy]=useState(false), [message,setMessage]=useState('');
  const [initialScenario,setInitialScenario]=useState<string|undefined>(undefined);
  const mainRef=useRef<HTMLElement>(null), first=useRef(true), editorDirty=useRef(false);
  function leaveEditor(){return !editorDirty.current||window.confirm('Выйти без сохранения изменений графа?')}
  const [sessionNotice,setSessionNotice]=useState('');
  function clearSession(notice='') {setInitialScenario(undefined);setMe(null);setOrgs([]);setOrgId('');setSection('home');setMessage('');setSessionNotice(notice);}
  async function refresh():Promise<boolean> {
    setError(null);
    try {
      const identity=await api<Me>('/me');
      const result=await api<{items:Organization[]}>('/organizations');
      setMe(identity);setOrgs(result.items);setOrgId(old=>result.items.some(o=>o.id===old)?old:result.items[0]?.id??'');return true;
    }catch(e){if(e instanceof ApiError && e.status===401){clearSession();}else {clearSession();setError(e);}return false;}
    finally{setLoading(false);}
  }
  useEffect(()=>{void refresh()},[]);
  useEffect(()=>{if(first.current){first.current=false;return;}mainRef.current?.focus();},[section,orgId]);
  const org=orgs.find(x=>x.id===orgId);
  const allowed=org?nav.filter(n=>n.roles.includes(org.role)):[];
  const selected=allowed.find(n=>n.id===section)??allowed[0];
  async function sessionAction(action:'rotate'|'logout') {
    if(busy||(action==='logout'&&!leaveEditor()))return;setBusy(true);setError(null);setMessage('');
    try {
      await api('/auth/'+action,{method:'POST'});
      if(action==='logout'){clearSession('Вы вышли из приложения.');}
      else {if(await refresh())setMessage('Сеанс обновлён.');}
    }catch(e){if(e instanceof ApiError && e.status===401){clearSession('Сеанс завершён. Войдите снова.');}else setError(e);}
    finally{setBusy(false);}
  }
  if(loading) return <main className="center"><p role="status">Проверяем сеанс…</p></main>;
  if(!me && error) return <main className="center"><section className="panel"><h1>Подключение недоступно</h1><Problem error={error}/><button className="primary" onClick={()=>{setLoading(true);void refresh()}}>Повторить</button></section></main>;
  if(!me) return <Login notice={sessionNotice} onLogin={async()=>{setSessionNotice('');setSection('home');await refresh();}}/>;
  return <div className="shell"><a className="skip" href="#main">К основному содержанию</a><aside className="sidebar"><div className="brand"><span className="brand-mark" aria-hidden="true">П</span><div>Про Климат<small>Студия сценариев</small></div></div><div className="org-box"><label htmlFor="org">Организация</label><select id="org" value={orgId} onChange={e=>{if(!leaveEditor())return;setInitialScenario(undefined);setOrgId(e.target.value);setSection('home');setError(null);setMessage('')}}>{orgs.length===0&&<option value="">Нет доступных организаций</option>}{orgs.map(o=><option key={o.id} value={o.id}>{o.name}</option>)}</select>{org&&<span className="role-label">{roleNames[org.role]}</span>}</div><nav aria-label="Основное меню">{allowed.map(n=><button type="button" key={n.id} className={'nav-link '+(selected?.id===n.id?'active':'')} aria-current={selected?.id===n.id?'page':undefined} onClick={()=>{if(n.id!==section&&!leaveEditor())return;setInitialScenario(undefined);setSection(n.id);setError(null);setMessage('')}}><span className="nav-mark" aria-hidden="true">{n.mark}</span>{n.label}</button>)}</nav><div className="sidebar-foot">Офлайн-контур<br/><small>Телефония не подключена</small></div></aside><div className="workspace"><header className="topbar"><div><span className="muted fine">Рабочее пространство</span><strong>{org?.name??'Нет организации'}</strong></div><div className="account"><span className="account-name">{me.login}</span><button className="secondary compact" onClick={()=>void sessionAction('rotate')} disabled={busy}>Обновить сеанс</button><button className="secondary compact" onClick={()=>void sessionAction('logout')} disabled={busy}>Выйти</button></div></header><main id="main" ref={mainRef} tabIndex={-1} className="main"><header className="page-header"><div><p className="eyebrow">Студия сценариев</p><h1>{selected?.label??'Рабочий стол'}</h1></div><span className="pill">Без звонков</span></header><Problem error={error}/>{message&&<p role="status" className="notice">{message}</p>}{!org?<section className="panel"><h2>Нет доступных организаций</h2><p>Обратитесь к администратору для получения доступа.</p></section>:selected?.id==='home'?<Dashboard key={org.id} org={org} me={me} onOpen={()=>{setSection('scenarios');setMessage('')}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='scenarios'?<Scenarios key={org.id} initialScenario={initialScenario} org={org} onDirty={value=>{editorDirty.current=value}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='recording'?<Recording key={org.id} org={org} me={me} onSimulator={()=>{if(leaveEditor()){setSection('simulation');setMessage('');setError(null)}}} onDirty={value=>{editorDirty.current=value}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='simulation'?<Simulator key={org.id} org={org} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='campaigns'?<Campaigns key={org.id} org={org} onDirty={value=>{editorDirty.current=value}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='lab'?<Experiments key={org.id} org={org} onDirty={value=>{editorDirty.current=value}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='experience'?<Experience key={org.id} org={org} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='proposals'?<Proposals key={org.id} org={org} onDirty={value=>{editorDirty.current=value}} onOpenDraft={id=>{if(leaveEditor()){setInitialScenario(id);setSection('scenarios');setMessage('');setError(null)}}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='finance'?<FinanceWorkspace key={org.id} org={org} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='crm'?<CrmWorkspace key={org.id} org={org} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:selected?.id==='knowledge'?<Knowledge key={org.id} org={org} me={me} onDirty={value=>{editorDirty.current=value}} onExpired={()=>clearSession('Сеанс завершён. Войдите снова.')}/>:<section className="panel"><h2>Раздел в разработке</h2><p>Раздел реализуется в следующих этапах{selected?.stage?' ('+selected.stage+')':''}.</p><p className="muted">Действия пока недоступны. Реальные звонки не запускаются.</p></section>}</main></div></div>;
}
