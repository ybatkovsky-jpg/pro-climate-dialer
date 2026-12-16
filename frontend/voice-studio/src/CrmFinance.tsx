import {useEffect,useRef,useState,type FormEvent,type ReactNode} from 'react';
import {api,ApiError,type Organization} from './api';
import {Problem} from './Problem';
import {CRM_AMOUNT_MAX,formatMoney as money,parseOptionalRubles,parseFinanceJson,displayMoneyJson} from './money';
import {RublesField} from './RublesField';

type Binding={id:string;portal:string;external_org:string};
type Kind='read_contact'|'read_deal'|'stage_result'|'deliver_recording'|'reconcile';
type Operation={operation_id:string;binding_id:string;kind:Kind;status:string;attempt:number;input_digest:string;readback:unknown;input:{fields:Record<string,unknown>}};
type Outcome={operation_id:string;binding_id:string;deal_id:string;stage:string;amount_micro_rub:number|null;identity:string;session_id:string|null;campaign_id:string|null;experiment_id:string|null;status:string;source:string;digest:string;occurred_at:number};
type Campaign={id:string;draft:{name:string}};
type Experiment={id:string;design:{name:string;arms:{key:string}[]}};
type Metric={campaign_id?:string;experiment_id?:string;arm?:string;campaign_assigned:number;campaign_answered:number|null;experiment_assigned:number;experiment_answered:number;confirmed_outcomes:number;confirmed_known_amounts:number;confirmed_unknown_amounts:number;planned_seconds:number|null;cost_micro_rub:bigint|null;revenue_micro_rub:bigint|null;known_revenue_micro_rub:bigint|null;margin_micro_rub:bigint|null;budget_cap_micro_rub:bigint|null;actual_debit_micro_rub:null;actual_cash_received_micro_rub:null;cost_complete:boolean};
type Report={total:Metric;campaigns:Metric[];experiments:Metric[];arms:Metric[]};
const kinds:Record<Kind,string>={read_contact:'Чтение контакта',read_deal:'Чтение сделки',stage_result:'Результат стадии',deliver_recording:'Синтетическая доставка записи',reconcile:'Сверка (только чтение)'};
const statuses:Record<string,string>={pending:'Ожидает',applied:'Выполнено локально',unknown:'Неизвестный результат',failed:'Ошибка',confirmed:'Подтверждено'};
const stages:Record<string,string>={open:'Открыта',won:'Выиграна',lost:'Проиграна'};
const number=(n:number|null|undefined)=>n==null?'Нет данных':n.toLocaleString('ru-RU');
const now=()=>Math.floor(Date.now()/1000);
const leader=(org:Organization)=>org.role==='owner'||org.role==='admin';
const query=(org:string,extra:Record<string,string>={})=>'?'+new URLSearchParams({org_id:org,...extra});
function Banner(){return <section className="welcome"><div><p className="eyebrow">F15 · Только офлайн</p><h2>Синтетический fake-адаптер</h2><p>Реальных CRM-сетей нет; live-адаптер недоступен. Звонки не выполняются. Подтверждение записи не означает поступление денег.</p></div><span className="pill">Без звонков</span></section>}
function Field({label,value,onChange,type='text',required=false}:{label:string;value:string;onChange:(s:string)=>void;type?:string;required?:boolean}){return <label className="field">{label}<input aria-label={label} type={type} required={required} min={type==='number'?0:undefined} step={type==='number'?1:undefined} value={value} onChange={e=>onChange(e.target.value)}/></label>}
function Choice({label,value,onChange,children,required=false}:{label:string;value:string;onChange:(s:string)=>void;children:ReactNode;required?:boolean}){return <label className="field">{label}<select aria-label={label} required={required} value={value} onChange={e=>onChange(e.target.value)}>{children}</select></label>}
function BindingChoice({rows,value,onChange,label}:{rows:Binding[];value:string;onChange:(s:string)=>void;label:string}){return <Choice label={label} value={value} onChange={onChange} required><option value="">Выберите привязку</option>{rows.map(b=><option key={b.id} value={b.id}>{b.portal} / {b.external_org}</option>)}</Choice>}
function StageChoice({value,onChange,label}:{value:string;onChange:(s:string)=>void;label:string}){return <Choice label={label} value={value} onChange={onChange}>{Object.entries(stages).map(([v,n])=><option key={v} value={v}>{n}</option>)}</Choice>}
function useActions(onExpired:()=>void){
 const [busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null),[notice,setNotice]=useState('');
 const lock=useRef(false),alive=useRef(true);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[]);
 async function act(fn:()=>Promise<void>){if(lock.current)return;lock.current=true;setBusy(true);setError(null);setNotice('');try{await fn()}catch(e){if(alive.current){if(e instanceof ApiError&&e.status===401)onExpired();else setError(e)}}finally{lock.current=false;if(alive.current)setBusy(false)}}
 return {busy,error,notice,setNotice,act,alive};
}
export function CrmWorkspace({org,onExpired}:{org:Organization;onExpired:()=>void}){
 const canManage=leader(org),a=useActions(onExpired);
 const [bindings,setBindings]=useState<Binding[]>([]),[ops,setOps]=useState<Operation[]>([]),[outcomes,setOutcomes]=useState<Outcome[]>([]);
 const [campaigns,setCampaigns]=useState<Campaign[]>([]),[experiments,setExperiments]=useState<Experiment[]>([]);
 const [page,setPage]=useState({bindings:0,operations:0,outcomes:0});
 const [portal,setPortal]=useState(''),[external,setExternal]=useState(''),[bid,setBid]=useState(''),[kind,setKind]=useState<Kind>('read_contact');
 const [phone,setPhone]=useState(''),[deal,setDeal]=useState(''),[stage,setStage]=useState('won'),[sum,setSum]=useState(''),[session,setSession]=useState(''),[asset,setAsset]=useState(''),[assetDigest,setAssetDigest]=useState('');
 const [obid,setObid]=useState(''),[ophone,setOphone]=useState(''),[odeal,setOdeal]=useState(''),[ostage,setOstage]=useState('won'),[osum,setOsum]=useState(''),[osession,setOsession]=useState(''),[campaign,setCampaign]=useState(''),[experiment,setExperiment]=useState(''),[source,setSource]=useState('manual_import'),[sourceId,setSourceId]=useState(''),[occurred,setOccurred]=useState(String(now()));
 const [review,setReview]=useState('');
 // Reuse a UUID for an identical request even after an uncertain HTTP response.
 const ids=useRef<Record<string,{key:string;id:string}>>({});
 function requestId(slot:string,value:unknown){const key=JSON.stringify(value);const old=ids.current[slot];if(old?.key===key)return old.id;const id=crypto.randomUUID();ids.current[slot]={key,id};return id}
 async function refresh(p=page){
  const [b,o,u,c,e]=await Promise.all([
   api<{items:Binding[]}>('/crm/bindings'+query(org.id,{limit:'50',offset:String(p.bindings)})),
   api<{items:Operation[]}>('/crm/operations'+query(org.id,{limit:'20',offset:String(p.operations)})),
   api<{items:Outcome[]}>('/crm/outcomes'+query(org.id,{limit:'20',offset:String(p.outcomes)})),
   api<{items:Campaign[]}>('/campaigns'+query(org.id,{limit:'50'})),
   api<{items:Experiment[]}>('/experiments'+query(org.id,{limit:'50'}))]);
  if(!a.alive.current)return;setBindings(b.items);setOps(o.items);setOutcomes(u.items);setCampaigns(c.items);setExperiments(e.items);setPage(p);
 }
 useEffect(()=>{void a.act(()=>refresh())},[org.id]);
 function submit(e:FormEvent,fn:()=>Promise<void>){e.preventDefault();if(canManage)void a.act(fn)}
 async function createBinding(){
  const raw={portal:portal.trim(),external_org:external.trim()};
  const b=await api<Binding>('/crm/bindings',{method:'POST',body:{org_id:org.id,binding:{...raw,id:requestId('binding',raw)}}});
  setBid(b.id);setObid(b.id);setPortal('');setExternal('');a.setNotice('Локальная привязка создана.');await refresh({...page,bindings:0});
 }
 async function createOperation(){
  const b=bindings.find(x=>x.id===bid);if(!b)throw new ApiError(422,'invalid_request');
  const fields:Record<string,unknown>=kind==='read_contact'?{identity:phone}:kind==='read_deal'?{deal_id:deal}:kind==='reconcile'?{deal_id:deal,read_only:true}:kind==='stage_result'?{identity:phone,deal_id:deal,stage,amount_micro_rub:parseOptionalRubles(sum)}:{identity:phone,session_id:session,asset_id:asset,asset_digest:assetDigest};
  const raw={binding_id:b.id,portal:b.portal,external_org:b.external_org,kind,fields};
  const op=await api<Operation>(kind==='reconcile'?'/crm/reconcile':'/crm/operations',{method:'POST',body:{org_id:org.id,operation:{...raw,operation_id:requestId('operation',raw)}}});
  a.setNotice('Статус операции: '+statuses[op.status]);await refresh({...page,operations:0});
 }
 async function recover(o:Operation,action:'readback'|'retry'){
  const r=await api<Operation>('/crm/operations/'+o.operation_id+'/'+action,{method:'POST',body:{org_id:org.id}});
  a.setNotice('Статус операции: '+statuses[r.status]);await refresh();
 }
 async function importOutcome(){
  const raw={binding_id:obid,identity:ophone,deal_id:odeal,stage:ostage,amount_micro_rub:parseOptionalRubles(osum),source,session_id:osession||null,campaign_id:campaign||null,experiment_id:experiment||null,occurred_at:Number(occurred)};
  await api<Outcome>('/crm/outcomes',{method:'POST',body:{org_id:org.id,outcome:{...raw,operation_id:source==='fake'?sourceId:requestId('outcome',raw)}}});
  a.setNotice('Результат импортирован, требуется ручное подтверждение.');await refresh({...page,outcomes:0,operations:0});
 }
 async function confirm(o:Outcome){
  if(review!==o.operation_id)return;
  await api<Outcome>('/crm/outcomes/'+o.operation_id+'/confirm',{method:'POST',body:{org_id:org.id,expected_digest:o.digest}});
  setReview('');a.setNotice('Запись подтверждена вручную.');await refresh();
 }
 const readonly=kind==='read_contact'||kind==='read_deal'||kind==='reconcile';
 function pager(key:keyof typeof page,length:number,limit:number){return <div className="toolbar"><button className="secondary compact" disabled={a.busy||!page[key]} onClick={()=>void a.act(()=>refresh({...page,[key]:page[key]-limit}))}>Назад</button><span>Страница {page[key]/limit+1}</span><button className="secondary compact" disabled={a.busy||length<limit} onClick={()=>void a.act(()=>refresh({...page,[key]:page[key]+limit}))}>Далее</button></div>}
 return <div className="content-stack"><Banner/><Problem error={a.error}/>{a.notice&&<p role="status" className="notice">{a.notice}</p>}{!canManage&&<p className="notice">Только чтение. Управление и подтверждение доступны владельцу и администратору.</p>}
 <section className="panel" aria-label="Привязки CRM"><div className="section-heading"><h2>Привязки CRM</h2><button className="secondary compact" disabled={a.busy} onClick={()=>void a.act(()=>refresh())}>Обновить</button></div><p className="muted">Имя привязки — portal / external_org. Отдельное поле имени в API F15 не предусмотрено. Только локальные идентификаторы, без URL и секретов.</p>
 {canManage&&<form onSubmit={e=>submit(e,createBinding)}><fieldset disabled={a.busy} className="recording-fields"><Field label="Портал CRM" value={portal} onChange={setPortal} required/><Field label="Внешняя организация" value={external} onChange={setExternal} required/><button className="primary">Создать привязку</button></fieldset></form>}
 <ul className="plain-list">{bindings.map(b=><li key={b.id}><strong>{b.portal} / {b.external_org}</strong><p style={{overflowWrap:'anywhere'}}>{b.id}</p></li>)}</ul>{!bindings.length&&<p>Нет привязок.</p>}{pager('bindings',bindings.length,50)}</section>
 <section className="panel" aria-label="CRM-операции"><h2>Типизированные CRM-операции</h2>{canManage&&<form onSubmit={e=>submit(e,createOperation)}><fieldset disabled={a.busy} className="recording-fields"><BindingChoice label="Привязка операции" rows={bindings} value={bid} onChange={setBid}/><Choice label="Тип операции" value={kind} onChange={v=>setKind(v as Kind)}>{Object.entries(kinds).map(([k,n])=><option key={k} value={k}>{n}</option>)}</Choice>
 {['read_contact','stage_result','deliver_recording'].includes(kind)&&<Field label="Контакт операции (E.164)" value={phone} onChange={setPhone} required/>}{['read_deal','stage_result','reconcile'].includes(kind)&&<Field label="ID сделки операции" value={deal} onChange={setDeal} required/>}
 {kind==='stage_result'&&<><StageChoice label="Стадия операции" value={stage} onChange={setStage}/><RublesField label="Сумма операции, ₽" value={sum} max={CRM_AMOUNT_MAX} onChange={setSum}/></>}
 {kind==='deliver_recording'&&<><Field label="ID сессии операции" value={session} onChange={setSession} required/><Field label="ID PCM-ассета" value={asset} onChange={setAsset} required/><Field label="Digest PCM-ассета" value={assetDigest} onChange={setAssetDigest} required/></>}
 {kind==='reconcile'&&<p>Сверка только для чтения, без изменения результата или финансов.</p>}<button className="primary">{readonly?'Выполнить чтение':'Выполнить fake-операцию'}</button></fieldset></form>}
 {ops.map(o=><article className="panel" key={o.operation_id} style={{overflowWrap:'anywhere'}}><div className="section-heading"><h3>{kinds[o.kind]}</h3><span className="pill neutral">{statuses[o.status]}</span></div><p>ID: {o.operation_id} · Запись истории: {o.attempt}</p><p>Digest: {o.input_digest}</p><details open><summary>Readback — результат проверки</summary><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{o.readback==null?'Нет данных':JSON.stringify(displayMoneyJson(o.readback),null,2)}</pre></details>
 {canManage&&<div className="toolbar"><button className="secondary compact" disabled={a.busy} onClick={()=>void a.act(()=>recover(o,'readback'))}>Проверить readback</button><button className="secondary compact" disabled={a.busy||o.status==='applied'||(o.status!=='failed'&&!['read_contact','read_deal','reconcile'].includes(o.kind))} onClick={()=>void a.act(()=>recover(o,'retry'))}>Безопасный повтор</button></div>}{o.status==='unknown'&&<p>Неизвестный результат не является успехом. Неизвестная мутация без readback не повторяется.</p>}</article>)}{!ops.length&&<p>Нет операций.</p>}{pager('operations',ops.length,20)}</section>
 <section className="panel" aria-label="Результаты CRM"><h2>Результаты CRM и подтверждение</h2>{canManage&&<form onSubmit={e=>submit(e,importOutcome)}><fieldset className="recording-fields" disabled={a.busy}><BindingChoice label="Привязка результата" rows={bindings} value={obid} onChange={setObid}/><Choice label="Источник результата" value={source} onChange={setSource}><option value="manual_import">Ручной импорт</option><option value="fake">Fake-операция</option></Choice>{source==='fake'&&<Choice label="ID применённой операции" value={sourceId} onChange={setSourceId} required><option value="">Выберите операцию</option>{ops.filter(o=>o.kind==='stage_result'&&o.status==='applied'&&o.binding_id===obid).map(o=><option key={o.operation_id} value={o.operation_id}>{o.operation_id}</option>)}</Choice>}
 <Field label="ID сделки результата" value={odeal} onChange={setOdeal} required/><Field label="Контакт результата (E.164)" value={ophone} onChange={setOphone} required/><StageChoice label="Стадия результата" value={ostage} onChange={setOstage}/><RublesField label="Сумма результата, ₽" value={osum} max={CRM_AMOUNT_MAX} onChange={setOsum}/><p className="muted">Пустая сумма — Нет данных, не ноль.</p><Field label="ID сессии результата (необязательно)" value={osession} onChange={setOsession}/><Choice label="Кампания результата" value={campaign} onChange={setCampaign}><option value="">Не выбрана</option>{campaigns.map(c=><option key={c.id} value={c.id}>{c.draft.name}</option>)}</Choice><Choice label="Эксперимент результата" value={experiment} onChange={setExperiment}><option value="">Не выбран</option>{experiments.map(e=><option key={e.id} value={e.id}>{e.design.name}</option>)}</Choice><p>Назначение определяется сервером по выбранной кампании/эксперименту и контакту. Требуется хотя бы одно существующее назначение.</p><Field label="Время результата (Unix, секунды)" type="number" required value={occurred} onChange={setOccurred}/><button type="button" className="secondary compact" onClick={()=>setOccurred(String(now()))}>Текущее время</button><button className="primary" disabled={!campaign&&!experiment}>Импортировать результат</button></fieldset></form>}
 {outcomes.map(o=><article key={o.operation_id} className="panel" style={{overflowWrap:'anywhere'}}><div className="section-heading"><h3>Сделка {o.deal_id}</h3><span className="pill neutral">{statuses[o.status]}</span></div><p>Стадия: {stages[o.stage]} · Сумма: {money(o.amount_micro_rub)}</p><p>Контакт: {o.identity} · Источник: {o.source==='fake'?'Fake':'Ручной импорт'}</p><p>Кампания: {o.campaign_id??'Нет данных'} · Эксперимент: {o.experiment_id??'Нет данных'}</p><p>Сессия: {o.session_id??'Нет данных'} · Время: {new Date(o.occurred_at*1000).toLocaleString('ru-RU')}</p><p>Operation ID: {o.operation_id}</p><p>Digest: {o.digest}</p>{canManage&&o.status==='pending'&&<><label><input type="checkbox" checked={review===o.operation_id} onChange={e=>setReview(e.target.checked?o.operation_id:'')}/> Проверены назначение, стадия и сумма</label><p className="muted">Ручное подтверждение — не получение денег.</p><button className="primary" disabled={a.busy||review!==o.operation_id} onClick={()=>void a.act(()=>confirm(o))}>Подтвердить результат {o.deal_id}</button></>}</article>)}{!outcomes.length&&<p>Нет результатов.</p>}{pager('outcomes',outcomes.length,20)}</section>
 </div>
}
function Metrics({m}:{m:Metric}){return <><dl className="detail-grid"><div><dt>Плановая стоимость F11</dt><dd>{money(m.cost_micro_rub)}</dd></div><div><dt>Выручка подтверждённых сделок</dt><dd>{money(m.revenue_micro_rub)}</dd></div><div><dt>Расчётная маржа</dt><dd>{money(m.margin_micro_rub)}</dd></div><div><dt>Известная часть выручки</dt><dd>{money(m.known_revenue_micro_rub)}</dd></div><div><dt>Бюджет — верхний лимит</dt><dd>{money(m.budget_cap_micro_rub)}</dd></div><div><dt>Плановая длительность</dt><dd>{number(m.planned_seconds)}{m.planned_seconds==null?'':' с'}</dd></div></dl><h4>Раздельные знаменатели</h4><dl className="detail-grid"><div><dt>Назначенные в кампании</dt><dd>{number(m.campaign_assigned)}</dd></div><div><dt>Ответившие в кампании</dt><dd>{number(m.campaign_answered)}</dd></div><div><dt>Назначенные в эксперименте</dt><dd>{number(m.experiment_assigned)}</dd></div><div><dt>Ответившие в эксперименте</dt><dd>{number(m.experiment_answered)}</dd></div><div><dt>Подтверждённые результаты</dt><dd>{number(m.confirmed_outcomes)}</dd></div><div><dt>Подтверждённые известные суммы</dt><dd>{number(m.confirmed_known_amounts)}</dd></div><div><dt>Подтверждённые неизвестные суммы</dt><dd>{number(m.confirmed_unknown_amounts)}</dd></div></dl><p>Фактическое списание: {money(m.actual_debit_micro_rub)} · Полученные деньги: {money(m.actual_cash_received_micro_rub)}</p>{!m.cost_complete&&<p>Стоимость неполна — маржа не определяется.</p>}</>}
export function FinanceWorkspace({org,onExpired}:{org:Organization;onExpired:()=>void}){
 const a=useActions(onExpired);
 const [campaigns,setCampaigns]=useState<Campaign[]>([]),[experiments,setExperiments]=useState<Experiment[]>([]),[campaign,setCampaign]=useState(''),[experiment,setExperiment]=useState(''),[arm,setArm]=useState(''),[from,setFrom]=useState(''),[to,setTo]=useState(''),[report,setReport]=useState<Report|null>(null);
 async function load(extra:Record<string,string>={}){setReport(null);const r=await api<Report>('/crm/finance/report'+query(org.id,extra),{parseJson:parseFinanceJson});if(a.alive.current)setReport(r)}
 useEffect(()=>{void a.act(async()=>{const [c,e]=await Promise.all([api<{items:Campaign[]}>('/campaigns'+query(org.id,{limit:'50'})),api<{items:Experiment[]}>('/experiments'+query(org.id,{limit:'50'}))]);if(a.alive.current){setCampaigns(c.items);setExperiments(e.items)}await load()})},[org.id]);
 function apply(e:FormEvent){e.preventDefault();const p:Record<string,string>={};for(const [k,v] of Object.entries({campaign_id:campaign,experiment_id:experiment,arm,from_at:from,to_at:to}))if(v)p[k]=v;void a.act(()=>load(p))}
 return <div className="content-stack"><Banner/><Problem error={a.error}/><section className="panel"><h2>Финансовая атрибуция</h2><p>Все суммы в рублях (₽). Только плановая стоимость F11 и подтверждённые won-результаты. Бюджет не является расходом. Группы не складываются между собой.</p><form onSubmit={apply}><fieldset disabled={a.busy} className="recording-fields"><Choice label="Фильтр кампании" value={campaign} onChange={setCampaign}><option value="">Все кампании</option>{campaigns.map(c=><option key={c.id} value={c.id}>{c.draft.name}</option>)}</Choice><Choice label="Фильтр эксперимента" value={experiment} onChange={v=>{setExperiment(v);setArm('')}}><option value="">Все эксперименты</option>{experiments.map(e=><option key={e.id} value={e.id}>{e.design.name}</option>)}</Choice><Choice label="Вариант эксперимента" value={arm} onChange={setArm}><option value="">Все варианты</option>{experiments.find(e=>e.id===experiment)?.design.arms.map(v=><option key={v.key} value={v.key}>{v.key}</option>)}</Choice><Field label="Начало периода (Unix, секунды)" type="number" value={from} onChange={setFrom}/><Field label="Конец периода (Unix, секунды)" type="number" value={to} onChange={setTo}/><button className="primary">Сформировать отчёт</button></fieldset></form></section>
 {report&&<><section className="panel" aria-label="Итоговый финансовый отчёт"><h2>Итоговый финансовый отчёт</h2><Metrics m={report.total}/></section>{report.campaigns.map(m=><section className="panel" key={m.campaign_id}><h3>Кампания: {campaigns.find(c=>c.id===m.campaign_id)?.draft.name??m.campaign_id}</h3><Metrics m={m}/></section>)}{report.experiments.map(m=><section className="panel" key={m.experiment_id}><h3>Эксперимент: {experiments.find(e=>e.id===m.experiment_id)?.design.name??m.experiment_id}</h3><Metrics m={m}/></section>)}{report.arms.map(m=><section className="panel" key={m.experiment_id+':'+m.arm}><h3>Вариант {m.arm} · {experiments.find(e=>e.id===m.experiment_id)?.design.name??m.experiment_id}</h3><Metrics m={m}/></section>)}</>}
 </div>
}
