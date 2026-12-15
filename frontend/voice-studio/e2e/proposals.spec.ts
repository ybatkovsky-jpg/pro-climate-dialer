import {test,expect,type Page} from '@playwright/test';
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания F14'});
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
 const profile=await post(page,'/voice-profiles',{org_id:org,label:'F14 profile '+label});
 const draft=await post(page,'/scenarios',{org_id:org,name:'F14 scenario '+label});
 const job=await post(page,'/generation/jobs',{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Учебный тест F14',product:'Учебный продукт',tone:'business'}});
 const saved=await post(page,'/generation/jobs/'+job.id+'/apply',{expected_revision:1,expected_digest:job.base_digest,alternative_id:job.proposal.alternatives[0].id},200);
 const version=await post(page,'/scenarios/'+draft.id+'/versions',{expected_revision:2,expected_digest:saved.graph_digest});
 await post(page,'/versions/'+version.id+'/approve',{expected_digest:version.graph_digest},200);
 const people=await get(page,'/recording/people?org_id='+org);
 const dictor=people.items.find((x:{login:string})=>x.login==='studio-proposal-dictor');
 expect(dictor).toBeTruthy();
 const consent=await post(page,'/recording/profiles/'+profile.id+'/consent?org_id='+org,{dictor_id:dictor.id,expected_version:1,reference:'Synthetic F14 voice consent',signed_on:'2024-01-01',expires_on:'2099-12-31',confirmed:true},200);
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

test('F14 manual proposal review preserves publication and creates unapproved version',async({page,browser},info)=>{
 test.setTimeout(120_000);
 await page.setViewportSize({width:1440,height:1000});
 const dc=await browser.newContext({baseURL:'http://localhost:5173'}),mc=await browser.newContext({baseURL:'http://localhost:5173'});
 try{
  await login(page,'studio-proposal-owner');
  const d=await dc.newPage(),manager=await mc.newPage();
  await login(d,'studio-proposal-dictor');await login(manager,'studio-proposal-manager');
  const org=await page.getByLabel('Организация',{exact:true}).inputValue();
  const pub=await publish(page,d,org,'review');
  const bases=(await get(page,'/proposals/bases?org_id='+org)).items;
  const base=bases.find((x:{id:string})=>x.id===pub.version_id);
  expect(base).toBeTruthy();
  const original=await get(page,'/scenarios/'+base.scenario_id);
  const publications=await get(page,'/publications?org_id='+org);
  const run=await post(page,'/simulations',{version_id:pub.version_id,mode:'text',turns:[{text:'Учебный неизвестный вопрос',intent:'unknown',confidence:1}]});
  expect(run.status).toBe('complete');
  const evidence=(await get(page,'/experience/events?org_id='+org+'&kind=unknown_question')).items.find((x:{source_id:string})=>x.source_id===run.id);
  expect(evidence).toBeTruthy();
  const u=original.graph.utterances[0];
  const diff=[{action:'change',entity:'text',key:u.id,value:{...u,text:u.text+' Уточним ваш вопрос.'}}];
  await manager.getByRole('button',{name:'Предложения',exact:true}).click();
  await manager.getByRole('button',{name:'Создать предложение',exact:true}).click();
  await manager.getByLabel('Базовая версия',{exact:true}).selectOption(pub.version_id);
  await manager.getByLabel('Название предложения',{exact:true}).fill('Уточнение вопроса F14');
  await manager.getByLabel('Проблема',{exact:true}).fill('Неизвестный вопрос в офлайн-симуляции');
  await manager.getByLabel('Гипотеза',{exact:true}).fill('Уточнение уменьшит число неизвестных вопросов');
  await manager.getByLabel('Сегмент',{exact:true}).fill(evidence.segment);
  await manager.getByLabel(new RegExp(evidence.id)).check();
  await manager.getByLabel('Альтернативы (по одной на строку)',{exact:true}).fill('Уточнить вопрос\nОставить текущую реплику');
  await manager.getByLabel('Операции diff (JSON)',{exact:true}).fill(JSON.stringify(diff));
  await manager.getByLabel('Симуляции (по одной на строку)',{exact:true}).fill('Неизвестный вопрос\nОтказ от контакта');
  await manager.getByLabel('План эксперимента',{exact:true}).fill('Офлайн-сравнение вариантов');
  await manager.getByLabel('Метрика успеха',{exact:true}).fill('Доля неизвестных вопросов');
  await manager.getByLabel('Стоп-правило',{exact:true}).fill('Остановка при нарушении безопасности');
  // Evidence may have been collected in the same second as form creation.
  await manager.getByLabel('Конец периода (Unix, секунды)',{exact:true}).fill(String(Math.floor(Date.now()/1000)));
  await manager.getByRole('button',{name:'Сохранить черновик предложения',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Карточка предложения'})).toContainText('Уточнение вопроса F14');
  const proposals=(await get(manager,'/proposals?org_id='+org)).items;
  const first=proposals.find((x:{input:{title:string}})=>x.input.title==='Уточнение вопроса F14');
  expect(first.status).toBe('draft');
  expect(first.evidence[0].id).toBe(evidence.id);
  expect(first.new_clips[0].utterance_id).toBe(u.id);
  await manager.getByRole('button',{name:'Редактировать черновик',exact:true}).click();
  await manager.getByLabel('Гипотеза',{exact:true}).fill('Проверяем уточнение на офлайн-трейсах');
  await manager.getByRole('button',{name:'Сохранить черновик предложения',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Карточка предложения'})).toContainText('Редакция 2');
  await manager.getByRole('button',{name:'Отправить на согласование',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Решение по предложению'})).toContainText('Только чтение');
  const submitted=await get(manager,'/proposals/'+first.id);
  expect(submitted.status).toBe('submitted');
  await expect(manager.getByRole('button',{name:'Утвердить предложение',exact:true})).toHaveCount(0);
  await expect(manager.getByRole('button',{name:'Отклонить предложение',exact:true})).toHaveCount(0);
  await post(manager,'/proposals/'+first.id+'/approve',{expected_digest:submitted.digest},403);
  await post(manager,'/proposals/'+first.id+'/reject',{expected_digest:submitted.digest,reason:'Forbidden'},403);
  // A second proposal is submitted BEFORE approval changes the base revision.
  const second=await post(manager,'/proposals',{org_id:org,proposal:{...submitted.input,title:'Альтернатива F14'}});
  await post(manager,'/proposals/'+second.id+'/submit',{expected_revision:second.revision,expected_digest:second.digest},200);
  await page.getByRole('button',{name:'Предложения',exact:true}).click();
  await expect(page.getByRole('region',{name:'Список предложений'})).toContainText('Альтернатива F14');
  await page.getByLabel('Статус предложения',{exact:true}).selectOption('submitted');
  await expect(page.getByRole('region',{name:'Список предложений'})).toContainText('На согласовании');
  await page.screenshot({path:info.outputPath('23-f14-proposals-list.png'),fullPage:true});
  await page.getByRole('button',{name:'Открыть предложение Уточнение вопроса F14',exact:true}).click();
  const card=page.getByRole('region',{name:'Карточка предложения'});
  await expect(card).toContainText(evidence.id);await expect(card).toContainText(pub.graph_digest);
  await expect(card).toContainText(pub.manifest_digest);await expect(card).toContainText('Изменить: Реплика '+u.id);
  await expect(card).toContainText('Реплики, требующие новых клипов');
  await card.screenshot({path:info.outputPath('24-f14-proposal-evidence-diff.png')});
  await page.getByLabel('Проверены доказательства, diff и тест-план',{exact:true}).check();
  await page.getByRole('button',{name:'Утвердить предложение',exact:true}).click();
  const decision=page.getByRole('region',{name:'Решение по предложению'});
  await expect(decision).toContainText('Создана новая неутверждённая версия');
  const approved=await get(page,'/proposals/'+first.id);
  expect(approved.result_version_id).not.toBe(pub.version_id);
  const versions=(await get(page,'/scenarios/'+base.scenario_id+'/versions')).items;
  const candidate=versions.find((v:{id:string})=>v.id===approved.result_version_id);
  expect(candidate.state).toBe('draft');expect(candidate.graph_digest).toBe(approved.candidate_graph_digest);
  expect(await get(page,'/publications?org_id='+org)).toEqual(publications);
  await decision.screenshot({path:info.outputPath('25-f14-proposal-approved.png')});
  await page.getByRole('button',{name:'Открыть новый черновик сценария',exact:true}).click();
  await expect(page.getByRole('heading',{name:original.name,exact:true})).toBeVisible();
  expect((await get(page,'/scenarios/'+base.scenario_id)).graph_digest).toBe(approved.candidate_graph_digest);
  await page.getByRole('button',{name:'Предложения',exact:true}).click();
  await page.getByRole('button',{name:'Открыть предложение Альтернатива F14',exact:true}).click();
  await page.getByLabel('Проверены доказательства, diff и тест-план',{exact:true}).check();
  await page.getByLabel('Причина отклонения',{exact:true}).fill('Недостаточно доказательств');
  await page.getByRole('button',{name:'Отклонить предложение',exact:true}).click();
  await expect(page.getByRole('region',{name:'Решение по предложению'})).toContainText('Отклонено: Недостаточно доказательств');
  const rejected=await get(page,'/proposals/'+second.id);
  expect(rejected.status).toBe('rejected');expect(rejected.result_version_id).toBeNull();
  await post(page,'/proposals/'+second.id+'/approve',{expected_digest:rejected.digest},409);
  await page.screenshot({path:info.outputPath('26-f14-proposal-rejected.png'),fullPage:true});
  await expect(d.getByRole('button',{name:'Предложения',exact:true})).toHaveCount(0);
  expect((await d.request.get(P+'/proposals?org_id='+org)).status()).toBe(403);
  await info.attach('f14-review-evidence.json',{body:JSON.stringify({evidence,submitted,approved,rejected,candidate,publications},null,2),contentType:'application/json'});
 }finally{await dc.close();await mc.close()}
});
