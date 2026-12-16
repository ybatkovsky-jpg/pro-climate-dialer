import {test,expect,type Page} from '@playwright/test';
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания F15'});
}
async function csrf(page:Page){return page.evaluate(()=>document.cookie.split(';').map(x=>x.trim()).find(x=>x.startsWith('__Host-studio-csrf='))!.split('=')[1])}
async function post(page:Page,path:string,body:unknown,status=201,method='POST'){
 const r=await page.request.fetch(P+path,{method,headers:{'X-CSRF-Token':await csrf(page)},data:body});expect(r.status(),await r.text()).toBe(status);return r.json();
}
async function get(page:Page,path:string){const r=await page.request.get(P+path);expect(r.status(),await r.text()).toBe(200);return r.json()}
function wave():Buffer{
 const data=Buffer.alloc(8044);data.write('RIFF',0);data.writeUInt32LE(8036,4);data.write('WAVEfmt ',8);
 data.writeUInt32LE(16,16);data.writeUInt16LE(1,20);data.writeUInt16LE(1,22);data.writeUInt32LE(8000,24);
 data.writeUInt32LE(16000,28);data.writeUInt16LE(2,32);data.writeUInt16LE(16,34);data.write('data',36);data.writeUInt32LE(8000,40);
 for(let i=0;i<4000;i++)data.writeInt16LE(Math.round(1000*Math.sin(i*Math.PI/10)),44+i*2);return data;
}
// Self-contained published fixture; never depends on recording.spec execution order.
async function publish(page:Page,d:Page,org:string){
 const profile=await post(page,'/voice-profiles',{org_id:org,label:'F15 Synthetic profile'});
 const draft=await post(page,'/scenarios',{org_id:org,name:'F15 Synthetic scenario'});
 const job=await post(page,'/generation/jobs',{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Учебный тест F15',product:'Учебный продукт',tone:'business'}});
 const saved=await post(page,'/generation/jobs/'+job.id+'/apply',{expected_revision:1,expected_digest:job.base_digest,alternative_id:job.proposal.alternatives[0].id},200);
 const version=await post(page,'/scenarios/'+draft.id+'/versions',{expected_revision:2,expected_digest:saved.graph_digest});
 await post(page,'/versions/'+version.id+'/approve',{expected_digest:version.graph_digest},200);
 const people=await get(page,'/recording/people?org_id='+org);
 const dictor=people.items.find((x:{login:string})=>x.login==='studio-finance-dictor');
 expect(dictor).toBeTruthy();
 const consent=await post(page,'/recording/profiles/'+profile.id+'/consent?org_id='+org,{dictor_id:dictor.id,expected_version:1,reference:'Synthetic F15 voice consent',signed_on:'2024-01-01',expires_on:'2099-12-31',confirmed:true},200);
 expect(consent.status).toBe('active');
 const required=(await get(page,'/recording/versions/'+version.id+'/utterances')).items as {id:string}[];
 expect(required.length).toBeGreaterThan(0);
 for(const u of required){
  const a=await post(page,'/recording/assignments',{version_id:version.id,utterance_id:u.id,dictor_id:dictor.id});
  const q=new URLSearchParams({assignment_id:a.id,idempotency_key:await d.evaluate(()=>crypto.randomUUID())});
  const uploaded=await d.request.post(P+'/audio/assets?'+q,{headers:{'X-CSRF-Token':await csrf(d),'Content-Type':'application/octet-stream'},data:wave()});
  expect(uploaded.status(),await uploaded.text()).toBe(201);
  const original=await uploaded.json();
  const pcm=await post(page,'/audio/assets/'+original.id+'/process',{},200);
  expect(pcm.qc_state).toBe('passed');
 }
 const m=await post(page,'/recording/versions/'+version.id+'/prepare',{},200);
 expect(m.ready).toBe(true);
 const p=await post(page,'/versions/'+version.id+'/publish-offline',{expected_digest:m.graph_digest,expected_manifest_digest:m.digest},200);
 expect(p.offline_only).toBe(true);
 return p;
}

test('F15 offline CRM confirmation and finance attribution with real assignments',async({page,browser},info)=>{
 test.setTimeout(120_000);
 await page.setViewportSize({width:1440,height:1000});
 const dc=await browser.newContext({baseURL:'http://localhost:5173'}),mc=await browser.newContext({baseURL:'http://localhost:5173'});
 try{
  await login(page,'studio-finance-owner');
  const d=await dc.newPage(),manager=await mc.newPage();
  await login(d,'studio-finance-dictor');await login(manager,'studio-finance-manager');
  const org=await page.getByLabel('Организация',{exact:true}).inputValue();
  const pub=await publish(page,d,org);
  const campaign=await post(page,'/campaigns',{org_id:org,version_id:pub.version_id,
   graph_digest:pub.graph_digest,manifest_digest:pub.manifest_digest,
   draft:{name:'F15 Учебная кампания',purpose:'consultation',scope:'ventilation',
    timezone:'Asia/Vladivostok',windows:Array.from({length:7},(_,weekday)=>({weekday,start_minute:0,end_minute:1440})),
    max_contacts:10,max_attempts:10,max_total_seconds:300,seconds_per_contact:30,
    budget_micro_rub:900000,planned_micro_rub_per_contact:100000}});
  const phone='+12025550101',now=Math.floor(Date.now()/1000);
  await post(page,'/campaigns/'+campaign.id+'/contacts/import',{contacts:[phone,'+12025550102'].map(identity=>({
    identity,basis:'explicit_consent',evidence_ref:'Synthetic F15 consent',granted_at:now-3600,
    expires_at:now+86400,purpose:'consultation',scope:'ventilation'}))},200);
  const assigned=await post(page,'/campaigns/'+campaign.id+'/runs',{
    request_key:await page.evaluate(()=>crypto.randomUUID()),expected_revision:campaign.revision,
    expected_digest:campaign.draft_digest,mode:'assign'});
  expect(assigned.live_authorized).toBe(false);
  const assignments=await get(page,'/campaigns/'+campaign.id+'/assignments');
  expect(assignments.items).toHaveLength(2);
  const button=(name:string)=>page.getByRole('button',{name,exact:true});
  const field=(name:string)=>page.getByLabel(name,{exact:true});
  const call=async(name:string,path:string,status=201)=>{
   const pending=page.waitForResponse(r=>r.url().endsWith(path)&&r.request().method()==='POST');
   await button(name).click();const response=await pending;
   expect(response.status(),await response.text()).toBe(status);return response.json();
  };
  await button('Интеграции с системой учёта').click();
  await expect(page.getByRole('heading',{name:'Синтетический fake-адаптер',exact:true})).toBeVisible();
  await field('Портал CRM').fill('synthetic-f15');
  await field('Внешняя организация').fill('fixture');
  const binding=await call('Создать привязку','/crm/bindings');
  await expect(field('Привязка операции')).toHaveValue(binding.id);
  await field('Тип операции').selectOption('read_contact');
  await field('Контакт операции (E.164)').fill(phone);
  const operation=await call('Выполнить чтение','/crm/operations');
  expect(operation.status).toBe('applied');expect(operation.adapter).toBe('fake');
  expect(operation.readback.found).toBe(false);
  const operations=page.getByRole('region',{name:'CRM-операции',exact:true});
  await expect(operations).toContainText(operation.operation_id);
  await expect(operations).toContainText('Выполнено локально');
  await expect(operations).toContainText('Запись истории: 2');
  await expect(operations).toContainText('"found": false');
  await expect(operations.getByRole('button',{name:'Безопасный повтор',exact:true})).toBeDisabled();
  const readback=await call('Проверить readback','/crm/operations/'+operation.operation_id+'/readback',200);
  expect(readback).toEqual(operation);
  await expect(button('Выполнить чтение')).toBeEnabled();
  await operations.screenshot({path:info.outputPath('27-f15-crm-operations.png')});
  await field('Тип операции').selectOption('reconcile');
  await field('ID сделки операции').fill('D1');
  const reconcile=await call('Выполнить чтение','/crm/reconcile');
  expect(reconcile.input.fields.read_only).toBe(true);
  await expect(button('Выполнить чтение')).toBeEnabled();
  await field('Тип операции').selectOption('stage_result');
  await field('Контакт операции (E.164)').fill(phone);
  await field('ID сделки операции').fill('D2');
  await field('Сумма операции, ₽').fill('12,345678');
  const stageOperation=await call('Выполнить fake-операцию','/crm/operations');
  expect(stageOperation.input.fields.amount_micro_rub).toBe(12345678);
  expect(stageOperation.readback.fields.amount_micro_rub).toBe(12345678);
  await expect(operations).toContainText('"amount_rub": "12,345678 ₽"');
  await expect(operations).not.toContainText('amount_micro_rub');
  await expect(field('Привязка результата')).toHaveValue(binding.id);
  await field('ID сделки результата').fill('D1');
  await field('Контакт результата (E.164)').fill(phone);
  await field('Сумма результата, ₽').fill('0,0000001');
  expect(await field('Сумма результата, ₽').evaluate(el=>(el as HTMLInputElement).checkValidity())).toBe(false);
  await field('Сумма результата, ₽').fill('0,500000');
  await field('Кампания результата').selectOption(campaign.id);
  await button('Текущее время').click();
  const pending=await call('Импортировать результат','/crm/outcomes');
  expect(pending.status).toBe('pending');expect(pending.amount_micro_rub).toBe(500000);
  await expect(field('Сумма результата, ₽')).toHaveValue('0,5');
  const before=await get(page,'/crm/finance/report?org_id='+org+'&campaign_id='+campaign.id);
  expect(before.total.cost_micro_rub).toBe(200000);
  expect(before.total.revenue_micro_rub).toBeNull();expect(before.total.margin_micro_rub).toBeNull();
  const outcomes=page.getByRole('region',{name:'Результаты CRM',exact:true});
  await expect(outcomes).toContainText('Ожидает');
  await expect(outcomes).toContainText('Сумма: 0,5 ₽');
  await expect(button('Подтвердить результат D1')).toBeDisabled();
  await field('Проверены назначение, стадия и сумма').check();
  const confirmed=await call('Подтвердить результат D1','/crm/outcomes/'+pending.operation_id+'/confirm',200);
  expect(confirmed.status).toBe('confirmed');expect(confirmed.digest).toBe(pending.digest);
  await expect(outcomes).toContainText('Подтверждено');
  await expect(button('Импортировать результат')).toBeEnabled();
  await outcomes.screenshot({path:info.outputPath('28-f15-crm-outcomes.png')});
  await button('Финансы').click();
  await field('Фильтр кампании').selectOption(campaign.id);
  await button('Сформировать отчёт').click();
  const finance=page.getByRole('region',{name:'Итоговый финансовый отчёт',exact:true});
  await expect(finance).toContainText('Плановая стоимость F11');
  const metric=(label:string)=>finance.locator('dl > div').filter({has:page.getByText(label,{exact:true})}).locator('dd');
  const normalize=(text:string)=>text.replace(/\s/g,'');
  for(const [label,value] of [['Плановая стоимость F11','0,2₽'],
     ['Выручка подтверждённых сделок','0,5₽'],['Расчётная маржа','0,3₽'],
     ['Бюджет — верхний лимит','0,9₽'],['Назначенные в кампании','2'],
     ['Ответившие в кампании','Нетданных'],['Подтверждённые известные суммы','1']]){
   await expect(metric(label)).toBeVisible();
   expect(normalize(await metric(label).innerText())).toBe(value);
  }
  await expect(finance).toContainText('Фактическое списание: Нет данных');
  await expect(finance).toContainText('Полученные деньги: Нет данных');
  const report=await get(page,'/crm/finance/report?org_id='+org+'&campaign_id='+campaign.id);
  expect(report.total).toMatchObject({campaign_assigned:2,campaign_answered:null,confirmed_known_amounts:1,
    cost_micro_rub:200000,revenue_micro_rub:500000,margin_micro_rub:300000,
    budget_cap_micro_rub:900000,actual_debit_micro_rub:null});
  await finance.screenshot({path:info.outputPath('29-f15-finance-report.png')});
  await manager.getByRole('button',{name:'Интеграции с системой учёта',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Результаты CRM',exact:true})).toContainText('Подтверждено');
  await expect(manager.getByText('Только чтение. Управление и подтверждение доступны владельцу и администратору.',{exact:true})).toBeVisible();
  for(const name of ['Создать привязку','Выполнить чтение','Импортировать результат','Подтвердить результат D1','Проверить readback'])
   await expect(manager.getByRole('button',{name,exact:true})).toHaveCount(0);
  await post(manager,'/crm/operations',{org_id:org,operation:{...operation.input,operation_id:await manager.evaluate(()=>crypto.randomUUID())}},403);
  await post(manager,'/crm/outcomes/'+pending.operation_id+'/confirm',{org_id:org,expected_digest:pending.digest},403);
  await manager.getByRole('button',{name:'Финансы',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Итоговый финансовый отчёт',exact:true})).toContainText('Расчётная маржа');
  for(const name of ['Финансы','Интеграции с системой учёта'])
   await expect(d.getByRole('button',{name,exact:true})).toHaveCount(0);
  for(const path of ['/crm/bindings','/crm/operations','/crm/outcomes','/crm/finance/report'])
   expect((await d.request.get(P+path+'?org_id='+org)).status()).toBe(403);
  await info.attach('f15-offline-attribution.json',{body:JSON.stringify({campaign,assignments,binding,operation,reconcile,pending,confirmed,before,report},null,2),contentType:'application/json'});
 }finally{await dc.close();await mc.close()}
});
