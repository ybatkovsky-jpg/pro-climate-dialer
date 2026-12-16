import {test,expect,type Page} from '@playwright/test';
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания'});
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
 const profile=await post(page,'/voice-profiles',{org_id:org,label:'F11 Synthetic profile'});
 const draft=await post(page,'/scenarios',{org_id:org,name:'F11 Synthetic scenario'});
 const job=await post(page,'/generation/jobs',{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Учебный тест F11',product:'Учебный продукт',tone:'business'}});
 const saved=await post(page,'/generation/jobs/'+job.id+'/apply',{expected_revision:1,expected_digest:job.base_digest,alternative_id:job.proposal.alternatives[0].id},200);
 const version=await post(page,'/scenarios/'+draft.id+'/versions',{expected_revision:2,expected_digest:saved.graph_digest});
 await post(page,'/versions/'+version.id+'/approve',{expected_digest:version.graph_digest},200);
 const people=await get(page,'/recording/people?org_id='+org);
 const dictor=people.items.find((x:{login:string})=>x.login==='studio-dictor');
 expect(dictor).toBeTruthy();
 const consent=await post(page,'/recording/profiles/'+profile.id+'/consent?org_id='+org,{dictor_id:dictor.id,expected_version:1,reference:'Synthetic F11 voice consent',signed_on:'2024-01-01',expires_on:'2099-12-31',confirmed:true},200);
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
test('F11 real offline campaigns: CAS, eligibility, assignment, history and roles',async({page,browser},info)=>{
 test.setTimeout(60_000);
 await page.setViewportSize({width:1440,height:1000});
 const dc=await browser.newContext({baseURL:'http://localhost:5173'}),mc=await browser.newContext({baseURL:'http://localhost:5173'});
 try{
  await login(page,'studio-owner');
  const d=await dc.newPage(),manager=await mc.newPage();
  await login(d,'studio-dictor');await login(manager,'studio-manager');
  const org=await page.getByLabel('Организация',{exact:true}).inputValue();
  const publication=await publish(page,d,org);
  await page.getByRole('button',{name:'Кампании',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Только офлайн-план, звонки не выполняются',exact:true})).toBeVisible();
  const field=(name:string)=>page.getByLabel(name,{exact:true});
  const button=(name:string)=>page.getByRole('button',{name,exact:true});
  const call=async(name:string,path:string,method='POST',status=201)=>{
   const pending=page.waitForResponse(r=>r.url().endsWith(path)&&r.request().method()===method);
   await button(name).click();const response=await pending;expect(response.status(),await response.text()).toBe(status);return response.json();
  };
  await field('Опубликованная версия кампании').selectOption(publication.version_id);
  await field('Название кампании').fill('F11 Учебная кампания');
  await field('Цель контакта').fill('consultation');
  await field('Область согласия').fill('ventilation');
  await field('Часовой пояс IANA').fill('Asia/Vladivostok');
  await button('Все дни, 24 часа').click();
  await field('Лимит контактов').fill('5');
  await field('Лимит попыток').fill('5');
  await field('Общая длительность, секунд').fill('300');
  await field('Секунд на контакт').fill('30');
  await field('Бюджет, ₽').fill('0');
  expect(await field('Бюджет, ₽').evaluate(el=>(el as HTMLInputElement).checkValidity())).toBe(false);
  await field('Бюджет, ₽').fill('100000001');
  expect(await field('Бюджет, ₽').evaluate(el=>(el as HTMLInputElement).checkValidity())).toBe(false);
  await field('Бюджет, ₽').fill('1,000001');
  await field('Стоимость контакта, ₽').fill('0,1000001');
  expect(await field('Стоимость контакта, ₽').evaluate(el=>(el as HTMLInputElement).checkValidity())).toBe(false);
  await field('Стоимость контакта, ₽').fill('0,100001');
  const created=await call('Создать кампанию','/campaigns');
  expect(created.draft).toMatchObject({budget_micro_rub:1000001,planned_micro_rub_per_contact:100001});
  expect(created.revision).toBe(1);expect(created.manifest_digest).toBe(publication.manifest_digest);
  const base='/campaigns/'+created.id;
  await expect(button('Открыть F11 Учебная кампания')).toBeVisible();
  await page.screenshot({path:info.outputPath('13-f11-campaign-list.png'),fullPage:true});
  // Real competing API edit, not a mocked 409.
  const newer=await post(page,base+'/draft',{expected_revision:1,expected_digest:created.draft_digest,draft:{...created.draft,name:'F11 Учебная кампания v2'}},200,'PATCH');
  await field('Название кампании').fill('Несохранённое изменение');
  await call('Сохранить черновик',base+'/draft','PATCH',409);
  await expect(page.getByText('Конфликт данных. Перечитайте кампанию перед повтором. Несохранённые поля не перезаписаны.',{exact:true})).toBeVisible();
  await expect(field('Название кампании')).toHaveValue('Несохранённое изменение');
  page.once('dialog',dialog=>dialog.accept());
  await button('Перечитать черновик').click();
  await expect(field('Название кампании')).toHaveValue(newer.draft.name);
  await expect(field('Бюджет, ₽')).toHaveValue('1,000001');
  await expect(field('Стоимость контакта, ₽')).toHaveValue('0,100001');
  await field('Название кампании').fill('F11 Учебная кампания принята');
  const updated=await call('Сохранить черновик',base+'/draft','PATCH',200);
  expect(updated.revision).toBe(3);
  expect(updated.draft).toMatchObject({budget_micro_rub:1000001,planned_micro_rub_per_contact:100001});
  const now=Math.floor(Date.now()/1000);
  const csv=['identity,basis,evidence_ref,granted_at,expires_at,purpose,scope',
   '+12025550101,explicit_consent,synthetic-a,'+(now-3600)+','+(now+86400)+',consultation,ventilation',
   '+12025550102,requested_contact,synthetic-b,'+(now-7200)+','+(now-3600)+',consultation,ventilation',
   '+12025550103,explicit_consent,synthetic-c,'+(now-3600)+','+(now+86400)+',consultation,ventilation',
   '+12025550104,explicit_consent,synthetic-d,'+(now-3600)+','+(now+86400)+',consultation,other'].join('\n');
  await field('CSV контактов').fill(csv);
  expect((await call('Импортировать CSV',base+'/contacts/import','POST',200)).imported).toBe(4);
  await expect(page.getByText('Контактов: 4',{exact:true})).toBeVisible();
  await field('Телефон запрета').fill('+12025550103');
  await field('Причина запрета').selectOption('opt_out');
  await field('Доказательство запрета').fill('Synthetic F11 revocation');
  await call('Добавить в стоп-лист','/campaign-suppressions','POST',200);
  const dry=await call('Проверить допуск (dry-run)',base+'/runs');
  expect(dry.live_authorized).toBe(false);
  expect(dry.planned_micro_rub).toBe(100001);
  expect(dry.items.map((x:{reason:string})=>x.reason)).toEqual(['eligible','basis_expired','suppressed','basis_scope_mismatch']);
  const panel=page.getByRole('region',{name:'Результат допуска',exact:true});
  await expect(panel).toContainText('1 допущено · 3 отказано');
  await expect(panel).toContainText('0,100001 ₽');
  for(const reason of ['eligible','basis_expired','suppressed','basis_scope_mismatch'])await expect(panel).toContainText('('+reason+')');
  await page.screenshot({path:info.outputPath('14-f11-dry-run.png'),fullPage:true});
  await expect(button('Сохранить офлайн-назначения')).toBeDisabled();
  await page.getByRole('checkbox',{name:'Подтверждаю только офлайн-назначение, без звонков.',exact:true}).check();
  const assigned=await call('Сохранить офлайн-назначения',base+'/runs');
  expect(assigned.items.filter((x:{eligible:boolean})=>x.eligible)).toHaveLength(1);
  const assignment=page.getByRole('region',{name:'Офлайн-назначения',exact:true});
  await expect(assignment).toContainText('Неизменяемые записи плана: 1');
  await expect(assignment).toContainText('+12025550101');
  await expect(assignment).toContainText('0,100001 ₽');
  expect(assigned.planned_micro_rub).toBe(100001);
  await expect(assignment).not.toContainText('+12025550103');
  await expect(button('Открыть результат '+dry.id)).toBeVisible();
  await expect(button('Открыть результат '+assigned.id)).toBeVisible();
  await expect(field('Название кампании')).toBeDisabled();
  await button('Открыть результат '+dry.id).click();
  await expect(panel).toContainText('1 допущено · 3 отказано');
  await page.screenshot({path:info.outputPath('15-f11-history-assignments.png'),fullPage:true});
  await manager.getByRole('button',{name:'Кампании',exact:true}).click();
  await manager.getByRole('button',{name:'Открыть F11 Учебная кампания принята',exact:true}).click();
  await expect(manager.getByLabel('Название кампании',{exact:true})).toBeDisabled();
  await expect(manager.getByRole('button',{name:'Создать кампанию',exact:true})).toHaveCount(0);
  await expect(manager.getByRole('button',{name:'Проверить допуск (dry-run)',exact:true})).toHaveCount(0);
  await expect(manager.getByRole('button',{name:'Добавить в стоп-лист',exact:true})).toHaveCount(0);
  await expect(manager.getByRole('region',{name:'Офлайн-назначения',exact:true})).toContainText('+12025550101');
  await post(manager,base+'/runs',{request_key:await manager.evaluate(()=>crypto.randomUUID()),expected_revision:updated.revision,expected_digest:updated.draft_digest,mode:'assign'},403);
  await expect(d.getByRole('button',{name:'Кампании',exact:true})).toHaveCount(0);
  expect((await d.request.get(P+base)).status()).toBe(403);
  expect((await d.request.get(P+'/campaigns?org_id='+org)).status()).toBe(403);
  await info.attach('f11-offline-plan.json',{body:JSON.stringify({created,updated,dry,assigned},null,2),contentType:'application/json'});
 }finally{await dc.close();await mc.close()}
});
