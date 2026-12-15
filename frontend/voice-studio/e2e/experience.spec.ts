import {test,expect,type Page} from '@playwright/test';
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания F13'});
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
async function publish(page:Page,d:Page,org:string,label:string){
 const profile=await post(page,'/voice-profiles',{org_id:org,label:'F13 profile '+label});
 const draft=await post(page,'/scenarios',{org_id:org,name:'F13 scenario '+label});
 const job=await post(page,'/generation/jobs',{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Учебный тест F13',product:'Учебный продукт',tone:'business'}});
 const saved=await post(page,'/generation/jobs/'+job.id+'/apply',{expected_revision:1,expected_digest:job.base_digest,alternative_id:job.proposal.alternatives[0].id},200);
 const version=await post(page,'/scenarios/'+draft.id+'/versions',{expected_revision:2,expected_digest:saved.graph_digest});
 await post(page,'/versions/'+version.id+'/approve',{expected_digest:version.graph_digest},200);
 const people=await get(page,'/recording/people?org_id='+org);
 const dictor=people.items.find((x:{login:string})=>x.login==='studio-experience-dictor');
 expect(dictor).toBeTruthy();
 const consent=await post(page,'/recording/profiles/'+profile.id+'/consent?org_id='+org,{dictor_id:dictor.id,expected_version:1,reference:'Synthetic F13 voice consent',signed_on:'2024-01-01',expires_on:'2099-12-31',confirmed:true},200);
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
test('F13 real offline experience collection, evidence, cohort analytics, sample and roles',async({page,browser},info)=>{
 test.setTimeout(120_000);
 await page.setViewportSize({width:1440,height:1000});
 const dc=await browser.newContext({baseURL:'http://localhost:5173'}),mc=await browser.newContext({baseURL:'http://localhost:5173'});
 try{
  await login(page,'studio-experience-owner');
  const d=await dc.newPage(),manager=await mc.newPage();
  await login(d,'studio-experience-dictor');await login(manager,'studio-experience-manager');
  const org=await page.getByLabel('Организация',{exact:true}).inputValue();
  const a=await publish(page,d,org,'A'),b=await publish(page,d,org,'B');
  const run=await post(page,'/simulations',{version_id:a.version_id,mode:'text',turns:[{text:'Неизвестный учебный вопрос',intent:'unknown',confidence:1}]});
  expect(run.status).toBe('complete');
  expect(run.result.classifications[0].intent).toBe('unknown');
  const positive=await post(page,'/simulations',{version_id:a.version_id,mode:'text',turns:[{text:'Интересует вентиляция',intent:'interested',confidence:1}]});
  expect(positive.status).toBe('complete');
  const experiment=await post(page,'/experiments',{org_id:org,design:{name:'F13 cohort',hypothesis:'Synthetic comparison',seed:'f13-cohort',arms:[a,b].map((p,i)=>({key:i?'B':'A',version_id:p.version_id,graph_digest:p.graph_digest,manifest_digest:p.manifest_digest,weight:1,control:i===0})),strata:['north'],window_seconds:3600,baseline:.1,mde:.05,alpha:.05,power:.8,max_assignments:100,end_at:Math.floor(Date.now()/1000)+86400}});
  const base='/experiments/'+experiment.id;
  const assignment=await post(page,base+'/assign',{identity:'+12025550301',stratum:'north'});
  await post(page,base+'/assign',{identity:'+12025550302',stratum:'north'});
  await post(page,base+'/observe',{identity:assignment.identity,request_key:await page.evaluate(()=>crypto.randomUUID()),observed_at:assignment.assigned_at,answered:true,converted:true,evidence_ref:'F13 synthetic conversion evidence'});
  const apiBase='/experience';
  const qs='?org_id='+org;
  const initial=await get(page,apiBase+'/events'+qs);
  expect(initial.items.some((x:{source_id:string;kind:string})=>x.source_id===run.id&&x.kind==='unknown_question')).toBe(true);
  expect(initial.items.some((x:{kind:string;source:string})=>x.kind==='crm_outcome'&&x.source==='experiment_observation')).toBe(true);
  await page.getByRole('button',{name:'База опыта',exact:true}).click();
  await expect(page.getByRole('heading',{name:'База опыта без звонков',exact:true})).toBeVisible();
  const journal=page.getByRole('region',{name:'Журнал событий',exact:true});
  const analytics=page.getByRole('region',{name:'Аналитика опыта',exact:true});
  await expect(journal).toContainText('Неизвестный вопрос');
  await expect(journal).toContainText('Результат CRM');
  await expect(analytics).toContainText('Эксперименты — все назначенные: 2');
  await expect(analytics).toContainText('Эксперименты — ответившие в окне: 1');
  await page.screenshot({path:info.outputPath('19-f13-experience-list.png'),fullPage:true});
  await page.getByLabel('Тип события',{exact:true}).selectOption('unknown_question');
  await page.getByLabel('Источник события',{exact:true}).selectOption('offline_simulation');
  await page.getByRole('button',{name:'Применить фильтры',exact:true}).click();
  await expect(journal).toContainText('Всего по применённым фильтрам: 1');
  await expect(journal).not.toContainText('Результат CRM');
  const event=(await get(page,apiBase+'/events'+qs+'&kind=unknown_question&source=offline_simulation')).items[0];
  expect(event.source_id).toBe(run.id);
  await page.getByRole('button',{name:'Открыть событие '+event.id,exact:true}).click();
  const card=page.getByRole('region',{name:'Карточка события',exact:true});
  await expect(card).toContainText(run.id);await expect(card).toContainText(a.version_id);
  await expect(card).toContainText(a.graph_digest);await expect(card).toContainText(a.manifest_digest);
  await expect(card).toContainText(event.evidence[0].evidence_id);
  await expect(card).toContainText('Не зафиксирован');
  await page.screenshot({path:info.outputPath('20-f13-experience-evidence.png'),fullPage:true});
  await page.getByRole('button',{name:'Сбросить фильтры',exact:true}).click();
  await expect(journal).toContainText('Результат CRM');
  const report=await get(page,apiBase+'/analytics'+qs);
  expect(report.denominators.experiment_assigned).toBe(2);expect(report.denominators.experiment_answered).toBe(1);
  expect(report.groups.kind.unknown_question).toBe(1);
  expect(report.groups.kind.crm_outcome).toBe(1);
  const crm=report.rates.find((x:{kind:string})=>x.kind==='crm_outcome');
  expect(crm.rate_assigned).toBe(.5);expect(crm.rate_answered).toBe(1);
  const crmRow=analytics.getByRole('row').filter({has:analytics.getByRole('rowheader',{name:'Результат CRM',exact:true})});
  await expect(crmRow).toContainText('50%');await expect(crmRow).toContainText('100%');
  await analytics.screenshot({path:info.outputPath('21-f13-experience-analytics.png')});
  await page.getByLabel('Seed выборки',{exact:true}).fill('f13-browser-seed');
  await page.getByLabel('Лимит выборки',{exact:true}).fill('3');
  async function draw(){
   const pending=page.waitForResponse(r=>r.url().endsWith('/experience/sample')&&r.request().method()==='POST');
   await page.getByRole('button',{name:'Сформировать выборку',exact:true}).click();
   const r=await pending;expect(r.status(),await r.text()).toBe(200);const data=await r.json();
   await expect(page.getByTestId('experience-sample-digest')).toHaveText(data.digest);
   return data;
  }
  const sample=await draw(),again=await draw();
  expect(again).toEqual(sample);expect(sample.size).toBe(3);expect(sample.digest).toMatch(/^[a-f0-9]{64}$/);
  expect(sample.seed).toBe('f13-browser-seed');
  await page.getByRole('region',{name:'Выборка опыта',exact:true}).screenshot({path:info.outputPath('22-f13-experience-sample.png')});
  await manager.getByRole('button',{name:'База опыта',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Журнал событий',exact:true})).toContainText('Неизвестный вопрос');
  await expect(manager.getByRole('button',{name:'Собрать события',exact:true})).toHaveCount(0);
  await expect(manager.getByRole('button',{name:'Сформировать выборку',exact:true})).toHaveCount(0);
  await post(manager,apiBase+'/sample',{org_id:org,seed:'blocked',limit:1},403);
  await expect(d.getByRole('button',{name:'База опыта',exact:true})).toHaveCount(0);
  expect((await d.request.get(P+apiBase+'/events'+qs)).status()).toBe(403);
  expect((await d.request.get(P+apiBase+'/analytics'+qs)).status()).toBe(403);
  await info.attach('f13-offline-evidence.json',{body:JSON.stringify({event,report,sample},null,2),contentType:'application/json'});
 }finally{await dc.close();await mc.close()}
});
