import {test,expect,type Page} from '@playwright/test';
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания F12'});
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
 const profile=await post(page,'/voice-profiles',{org_id:org,label:'F12 profile '+label});
 const draft=await post(page,'/scenarios',{org_id:org,name:'F12 scenario '+label});
 const job=await post(page,'/generation/jobs',{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Учебный тест F12',product:'Учебный продукт',tone:'business'}});
 const saved=await post(page,'/generation/jobs/'+job.id+'/apply',{expected_revision:1,expected_digest:job.base_digest,alternative_id:job.proposal.alternatives[0].id},200);
 const version=await post(page,'/scenarios/'+draft.id+'/versions',{expected_revision:2,expected_digest:saved.graph_digest});
 await post(page,'/versions/'+version.id+'/approve',{expected_digest:version.graph_digest},200);
 const people=await get(page,'/recording/people?org_id='+org);
 const dictor=people.items.find((x:{login:string})=>x.login==='studio-experiment-dictor');
 expect(dictor).toBeTruthy();
 const consent=await post(page,'/recording/profiles/'+profile.id+'/consent?org_id='+org,{dictor_id:dictor.id,expected_version:1,reference:'Synthetic F12 voice consent',signed_on:'2024-01-01',expires_on:'2099-12-31',confirmed:true},200);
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
test('F12 offline experiments: pinned variants, outcomes, report, stop and roles',async({page,browser},info)=>{
 test.setTimeout(120_000);
 await page.setViewportSize({width:1440,height:1000});
 const dc=await browser.newContext({baseURL:'http://localhost:5173'}),mc=await browser.newContext({baseURL:'http://localhost:5173'});
 try{
  await login(page,'studio-experiment-owner');
  const d=await dc.newPage(),manager=await mc.newPage();
  await login(d,'studio-experiment-dictor');await login(manager,'studio-experiment-manager');
  const org=await page.getByLabel('Организация',{exact:true}).inputValue();
  const a=await publish(page,d,org,'A'),b=await publish(page,d,org,'B');
  await page.getByRole('button',{name:'Эксперименты',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Только офлайн-эксперименты, звонки не выполняются',exact:true})).toBeVisible();
  const field=(name:string)=>page.getByLabel(name,{exact:true});
  const button=(name:string)=>page.getByRole('button',{name,exact:true});
  const call=async(name:string,path:string,status=201)=>{
   const pending=page.waitForResponse(r=>r.url().endsWith(path)&&r.request().method()==='POST');
   await button(name).click();const response=await pending;expect(response.status(),await response.text()).toBe(status);return response.json();
  };
  await field('Название эксперимента').fill('F12 Учебный эксперимент');
  await field('Гипотеза').fill('Синтетическое сравнение вариантов');
  await field('Seed').fill('f12-browser-fixed-seed');
  await field('Версия варианта 1').selectOption(a.version_id);
  await field('Версия варианта 2').selectOption(b.version_id);
  await field('Вес варианта 1').fill('1');await field('Вес варианта 2').fill('1');
  await expect(page.getByRole('radio',{name:'Контрольный вариант 1',exact:true})).toBeChecked();
  await expect(page.getByRole('radio',{name:'Контрольный вариант 2',exact:true})).not.toBeChecked();
  await field('Страты через запятую').fill('north, south');
  await field('Окно конверсии, секунд').fill('60');
  await field('Базовая конверсия (доля)').fill('0.1');
  await field('MDE (абсолютная доля)').fill('0.05');
  await field('Alpha').fill('0.05');await field('Мощность (доля)').fill('0.8');
  await field('Максимум назначений').fill('1400');
  await page.getByRole('checkbox',{name:'Подтверждаю неизменяемый дизайн и только офлайн-данные.',exact:true}).check();
  const experiment=await call('Создать эксперимент','/experiments');
  expect(experiment.design.arms.map((x:{version_id:string})=>x.version_id)).toEqual([a.version_id,b.version_id]);
  expect(experiment.design.arms.filter((x:{control:boolean})=>x.control)).toHaveLength(1);
  expect(experiment.design.stopping_rule).toBe('fixed_horizon');
  expect(experiment.design.primary_metric).toBe('conversion_assigned');
  expect(experiment.live_authorized).toBe(false);
  const base='/experiments/'+experiment.id;
  await expect(button('Открыть F12 Учебный эксперимент')).toBeVisible();
  await expect(field('Название эксперимента')).toBeDisabled();
  await page.screenshot({path:info.outputPath('16-f12-experiment-list.png'),fullPage:true});
  const assigned=[];
  for(let i=1;i<=3;i++){
   await field('Контакт E.164').fill('+1202555020'+i);
   await field('Страта').selectOption(i===3?'south':'north');
   assigned.push(await call('Закрепить вариант',base+'/assign'));
  }
  await expect(page.getByText('Назначено: 3',{exact:true})).toBeVisible();
  for(const x of assigned)await expect(page.getByText(x.identity+' · вариант '+x.arm+' · страта '+x.stratum,{exact:true})).toBeVisible();
  await field('Контакт E.164').fill(assigned[0].identity);await field('Страта').selectOption('north');
  expect(await call('Закрепить вариант',base+'/assign')).toEqual(assigned[0]);
  // Use exact assignment timestamp to avoid browser minute truncation.
  const local=(seconds:number)=>{const date=new Date(seconds*1000);return new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,19)};
  await field('Назначенный контакт').selectOption(assigned[0].identity);
  await field('Время наблюдения').fill(local(assigned[0].assigned_at));
  await page.getByRole('checkbox',{name:'Ответил',exact:true}).check();
  await page.getByRole('checkbox',{name:'Конверсия',exact:true}).check();
  await field('Доказательство наблюдения').fill('Synthetic F12 conversion');
  await call('Сохранить наблюдение',base+'/observe');
  await field('Назначенный контакт').selectOption(assigned[1].identity);
  await field('Время наблюдения').fill(local(assigned[1].assigned_at));
  await page.getByRole('checkbox',{name:'Конверсия',exact:true}).uncheck();
  await field('Доказательство наблюдения').fill('Synthetic F12 answer without conversion');
  await call('Сохранить наблюдение',base+'/observe');
  const report=await get(page,base+'/report');
  expect(report.status).toBe('open');expect(report.sample_size_equal_groups).toBeGreaterThanOrEqual(685);expect(report.sample_size_equal_groups).toBeLessThanOrEqual(700);
  expect(report.screening_only).toBe(true);expect(report.winner).toBeNull();
  for(const arm of report.arms){
   const n=assigned.filter(x=>x.arm===arm.arm).length;
   const answered=assigned.slice(0,2).filter(x=>x.arm===arm.arm).length;
   const converted=Number(assigned[0].arm===arm.arm);
   expect(arm.assigned).toBe(n);expect(arm.answered).toBe(answered);expect(arm.converted_in_window).toBe(converted);
   expect(arm.conversion_assigned).toBe(n?converted/n:null);expect(arm.conversion_answered).toBe(answered?converted/answered:null);
  }
  const panel=page.getByRole('region',{name:'Отчёт эксперимента',exact:true});
  await expect(panel).toContainText('От назначенных');await expect(panel).toContainText('От ответивших');
  await expect(panel).toContainText(report.sample_size_equal_groups+' на группу');
  await expect(panel).toContainText('Недостаточная зрелая выборка');
  await page.screenshot({path:info.outputPath('17-f12-experiment-report.png'),fullPage:true});
  await field('Причина и доказательство остановки').fill('Synthetic F12 manual safety stop');
  page.once('dialog',dialog=>dialog.accept());
  const stopped=await call('Остановить эксперимент',base+'/stop',200);
  expect(stopped.reason).toBe('manual');
  await expect(panel).toContainText('Ручная остановка');await expect(panel).toContainText('Synthetic F12 manual safety stop');
  await expect(button('Закрепить вариант')).toBeDisabled();
  await post(page,base+'/assign',{identity:'+12025550209',stratum:'north'},409);
  await page.screenshot({path:info.outputPath('18-f12-experiment-stopped.png'),fullPage:true});
  await manager.getByRole('button',{name:'Эксперименты',exact:true}).click();
  await manager.getByRole('button',{name:'Открыть F12 Учебный эксперимент',exact:true}).click();
  await expect(manager.getByRole('region',{name:'Отчёт эксперимента',exact:true})).toContainText('Ручная остановка');
  for(const name of ['Создать эксперимент','Закрепить вариант','Сохранить наблюдение','Остановить эксперимент'])await expect(manager.getByRole('button',{name,exact:true})).toHaveCount(0);
  await post(manager,base+'/assign',{identity:'+12025550209',stratum:'north'},403);
  await expect(d.getByRole('button',{name:'Эксперименты',exact:true})).toHaveCount(0);
  expect((await d.request.get(P+base+'/report')).status()).toBe(403);
  await info.attach('f12-offline-report.json',{body:JSON.stringify({experiment,assigned,report,stopped},null,2),contentType:'application/json'});
 }finally{await dc.close();await mc.close()}
});
