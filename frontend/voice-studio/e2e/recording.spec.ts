import {test,expect,type Page} from '@playwright/test';
import {createHash} from 'node:crypto';
// Use the full bundled Chromium for actual MediaRecorder/WebRTC capture.
test.use({channel:'chromium'});
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания'});
}
async function csrf(page:Page){return await page.evaluate(()=>document.cookie.split(';').map(x=>x.trim()).find(x=>x.startsWith('__Host-studio-csrf='))!.split('=')[1])}
function wave():Buffer{
 const data=Buffer.alloc(44+8000);data.write('RIFF',0);data.writeUInt32LE(data.length-8,4);data.write('WAVEfmt ',8);
 data.writeUInt32LE(16,16);data.writeUInt16LE(1,20);data.writeUInt16LE(1,22);data.writeUInt32LE(8000,24);
 data.writeUInt32LE(16000,28);data.writeUInt16LE(2,32);data.writeUInt16LE(16,34);data.write('data',36);data.writeUInt32LE(8000,40);
 for(let i=0;i<4000;i++)data.writeInt16LE(Math.round(1000*Math.sin(i*Math.PI/10)),44+i*2);return data;
}
async function post(page:Page,path:string,body:unknown,status=201){
 const response=await page.request.post(P+path,{headers:{'X-CSRF-Token':await csrf(page)},data:body});expect(response.status(),await response.text()).toBe(status);return await response.json();
}
test('real browser capture, preview, re-record, private upload, WAV import and denied permission',async({page,context},info)=>{
 test.setTimeout(60_000);
 await page.setViewportSize({width:1440,height:1000});
 await login(page,'studio-recording-owner');
 const org=await page.getByLabel('Организация',{exact:true}).inputValue();
 const profile=await post(page,'/voice-profiles',{org_id:org,label:'F07 Учебный профиль'});
 const draft=await post(page,'/scenarios',{org_id:org,name:'F07 Учебная запись'});
 const job=await post(page,'/generation/jobs',{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Учебный тест',product:'Учебный продукт',tone:'business'}});
 const saved=await post(page,'/generation/jobs/'+job.id+'/apply',{expected_revision:1,expected_digest:job.base_digest,alternative_id:job.proposal.alternatives[0].id},200);
 const version=await post(page,'/scenarios/'+draft.id+'/versions',{expected_revision:2,expected_digest:saved.graph_digest});
 await post(page,'/versions/'+version.id+'/approve',{expected_digest:version.graph_digest},200);
 await page.getByRole('button',{name:'Студия записи',exact:true}).click();
 await page.getByLabel('Утверждённая версия',{exact:true}).selectOption(version.id);
 await page.getByLabel('Диктор',{exact:true}).selectOption({label:'studio-recording-dictor'});
 await page.getByLabel('Назначаемая реплика',{exact:true}).selectOption('hello');
 await page.getByRole('button',{name:'Назначить реплику',exact:true}).click();
 await expect(page.getByText('Реплика назначена.',{exact:true})).toBeVisible();
 const queue=await (await page.request.get(P+'/recording/assignments?org_id='+org)).json();
 const assignment=queue.items.find((a:{version_id:string})=>a.version_id===version.id);
 expect(assignment.consent.status).toBe('pending');
 const dictor=await context.browser()!.newContext({baseURL:'http://localhost:5173',viewport:{width:1440,height:1000},permissions:['microphone']});
 try{
  const d=await dictor.newPage();await login(d,'studio-recording-dictor');
  await d.getByRole('button',{name:'Студия записи',exact:true}).click();
  await d.locator('.scenario-list > li').filter({has:d.getByText('F07 Учебная запись · v'+version.version+' / hello',{exact:true})}).getByRole('button',{name:'Открыть реплику hello',exact:true}).click();
  await expect(d.getByText('Запись заблокирована: нет действующего согласия для этого диктора.')).toBeVisible();
  await expect(d.getByRole('button',{name:'Начать запись'})).toHaveCount(0);
  await d.screenshot({path:info.outputPath('01-consent-required.png'),fullPage:true});
  await page.getByLabel('Реквизиты документа согласия',{exact:true}).fill('Синтетический документ F07, не реальное согласие');
  await page.getByLabel('Дата согласия',{exact:true}).fill('2024-01-01');
  await page.getByLabel('Действует до',{exact:true}).fill('2099-12-31');
  await page.getByRole('checkbox',{name:'Я проверил документ',exact:false}).check();
  await page.getByRole('button',{name:'Подтвердить согласие',exact:true}).click();
  await expect(page.getByText('Согласие подтверждено.',{exact:true})).toBeVisible();
  await page.screenshot({path:info.outputPath('02-assignment-consent.png'),fullPage:true});
  await d.getByRole('button',{name:'Обновить очередь',exact:true}).click();
  await expect(d.getByRole('button',{name:'Начать запись',exact:true})).toBeEnabled();
  // Probe real device availability in the same browser context, without mocks.
  const device=await d.evaluate(async()=>{try{const s=await navigator.mediaDevices.getUserMedia({audio:true,video:false});const tracks=s.getAudioTracks().length;s.getTracks().forEach(t=>t.stop());return {tracks,supported:MediaRecorder.isTypeSupported('audio/webm;codecs=opus')}}catch(e){return {error:e instanceof Error?e.name:String(e)}}});
  expect(device).toEqual({tracks:1,supported:true});
  await d.getByRole('button',{name:'Начать запись',exact:true}).click();
  try{await expect(d.getByText(/^Запись · [1-9]\d* с$/)).toBeVisible()}catch(e){console.error('Capture UI:',await d.locator('.recording-detail').innerText());throw e}
  await d.getByRole('button',{name:'Остановить запись',exact:true}).click();
  const audio=d.getByLabel('Предпрослушивание записи',{exact:true});
  await expect(audio).toBeVisible();
  await expect.poll(()=>audio.evaluate((a:HTMLAudioElement)=>a.readyState)).toBeGreaterThanOrEqual(1);
  await audio.evaluate(async(a:HTMLAudioElement)=>{await a.play()});
  await expect.poll(()=>audio.evaluate((a:HTMLAudioElement)=>a.currentTime)).toBeGreaterThan(0);
  await audio.evaluate((a:HTMLAudioElement)=>a.pause());
  const first=await audio.getAttribute('src');
  expect((await (await d.request.get(P+'/audio/assets?assignment_id='+assignment.id)).json()).items).toHaveLength(0);
  await d.screenshot({path:info.outputPath('03-local-preview.png'),fullPage:true});
  await d.getByRole('button',{name:'Перезаписать',exact:true}).click();
  await expect(d.getByText(/^Запись · [1-9]\d* с$/)).toBeVisible();
  await d.getByRole('button',{name:'Остановить запись',exact:true}).click();
  await expect(audio).toBeVisible();await expect(audio).not.toHaveAttribute('src',first!);
  // Preserve the actual second MediaRecorder result independently of trace
  // request-body capture. Synthetic mic only; never export production audio.
  const captured=await audio.evaluate(async(a:HTMLAudioElement)=>Array.from(new Uint8Array(await (await fetch(a.src)).arrayBuffer())));
  const originalBytes=Buffer.from(captured);
  await info.attach('chromium-original.webm',{body:originalBytes,contentType:'audio/webm'});
  const saving=d.waitForResponse(r=>r.url().includes('/audio/assets?')&&r.request().method()==='POST');
  await d.getByRole('button',{name:'Сохранить оригинал',exact:true}).click();
  const response=await saving;expect(response.status(),await response.text()).toBe(201);
  const original=await response.json();expect(original.media_type).toBe('audio/webm');expect(original.qc_state).toBe('pending');
  expect(original.original_size).toBe(originalBytes.length);
  expect(original.original_sha256).toBe(createHash('sha256').update(originalBytes).digest('hex'));
  const stored=await d.request.get(P+'/audio/assets/'+original.id+'/original');
  expect(stored.status()).toBe(200);expect(await stored.body()).toEqual(originalBytes);
  await expect(d.getByText('Оригинал сохранён:',{exact:false})).toBeVisible();
  await expect(d.getByRole('button',{name:'Прослушать оригинал',exact:true})).toHaveCount(1);
  await d.getByRole('button',{name:'Прослушать оригинал',exact:true}).click();
  await expect(d.getByLabel('Сохранённый оригинал',{exact:true})).toBeVisible();
  const file=wave();await d.getByLabel('Импорт WAV / WebM',{exact:true}).setInputFiles({name:'synthetic.wav',mimeType:'audio/wav',buffer:file});
  await expect(audio).toBeVisible();
  const imported=d.waitForResponse(r=>r.url().includes('/audio/assets?')&&r.request().method()==='POST');
  await d.getByRole('button',{name:'Сохранить оригинал',exact:true}).click();
  const ir=await imported;expect(ir.status(),await ir.text()).toBe(201);
  const asset=await ir.json();expect(asset.media_type).toBe('audio/wav');expect(asset.duration_ms).toBe(500);
  await expect(d.getByRole('button',{name:'Прослушать оригинал',exact:true})).toHaveCount(2);
  expect((await d.request.get(P+'/audio/assets/'+asset.id+'/original')).status()).toBe(200);
  await d.screenshot({path:info.outputPath('04-originals.png'),fullPage:true});

  // Real Chromium permission denial via CDP, not a mocked getUserMedia result.
  await dictor.clearPermissions();
  const cdp=await dictor.newCDPSession(d);
  const target=await cdp.send('Target.getTargetInfo');
  await cdp.send('Browser.setPermission',{permission:{name:'microphone'},setting:'denied',origin:'http://localhost:5173',browserContextId:target.targetInfo.browserContextId});
  await d.getByRole('button',{name:'Начать запись',exact:true}).click();
  await expect(d.getByRole('alert')).toContainText('Доступ к микрофону запрещён');
  await expect(d.getByRole('button',{name:'Сохранить оригинал',exact:true})).toHaveCount(0);
  expect((await (await d.request.get(P+'/audio/assets?assignment_id='+assignment.id)).json()).items).toHaveLength(2);
  await d.screenshot({path:info.outputPath('05-permission-denied.png'),fullPage:true});
  // F08 uses the actual browser-captured WebM and imported WAV via real APIs.
  await expect(d.getByRole('button',{name:'Обработать PCM',exact:true})).toHaveCount(0);
  await expect(d.getByRole('button',{name:'Подготовить к публикации',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'Обновить очередь',exact:true}).click();
  await page.locator('.scenario-list > li').filter({has:page.getByText('F07 Учебная запись · v'+version.version+' / hello',{exact:true})}).getByRole('button',{name:'Открыть реплику hello',exact:true}).click();
  const webm=page.locator('.plain-list > li').filter({hasText:original.original_sha256});
  const wav=page.locator('.plain-list > li').filter({hasText:asset.original_sha256});
  await webm.getByRole('button',{name:'Обработать PCM',exact:true}).click();
  await expect(webm.getByRole('button',{name:'Прослушать PCM',exact:true})).toBeVisible();
  const decoded=await (await page.request.get(P+'/audio/assets/'+original.id+'/processing')).json();
  expect(['passed','failed']).toContain(decoded.qc_state);
  expect(decoded.pcm.size).toBeGreaterThan(0);
  await wav.getByRole('button',{name:'Обработать PCM',exact:true}).click();
  await expect(wav.getByText('Пройден',{exact:true})).toBeVisible();
  await wav.getByRole('button',{name:'Прослушать PCM',exact:true}).click();
  const pcmAudio=wav.getByLabel('Телефонный PCM',{exact:true});
  await expect(pcmAudio).toBeVisible();
  await expect.poll(()=>pcmAudio.evaluate((a:HTMLAudioElement)=>a.readyState)).toBeGreaterThanOrEqual(1);
  await pcmAudio.evaluate(async(a:HTMLAudioElement)=>{await a.play()});
  await expect.poll(()=>pcmAudio.evaluate((a:HTMLAudioElement)=>a.currentTime)).toBeGreaterThan(0);
  const bytes=await page.request.get(P+'/audio/assets/'+asset.id+'/pcm');
  expect(bytes.status()).toBe(200);
  const processed=await (await page.request.get(P+'/audio/assets/'+asset.id+'/processing')).json();
  expect(createHash('sha256').update(await bytes.body()).digest('hex')).toBe(processed.pcm.sha256);
  await page.screenshot({path:info.outputPath('06-f08-qc-pcm.png'),fullPage:true});
  const prepare=page.waitForResponse(r=>r.url().endsWith('/prepare')&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Подготовить к публикации',exact:true}).click();
  const pr=await prepare;expect(pr.status()).toBe(200);
  const manifest=await pr.json();
  expect(manifest.published).toBe(false);
  expect(manifest.entries.find((e:{utterance_id:string})=>e.utterance_id==='hello').pcm_sha256).toBeTruthy();
  await expect(page.getByTestId('audio-manifest').getByText(/Не опубликовано/)).toBeVisible();
  await expect(page.getByTestId('audio-manifest').getByText(manifest.digest,{exact:false})).toBeVisible();
  await page.screenshot({path:info.outputPath('07-f08-manifest.png'),fullPage:true});
  expect(manifest.ready).toBe(false);
  await expect(page.getByRole('button',{name:'Опубликовать офлайн',exact:true})).toBeDisabled();
  await expect(d.getByRole('button',{name:'Опубликовать офлайн',exact:true})).toHaveCount(0);
  await expect(d.getByRole('button',{name:'Симулятор',exact:true})).toHaveCount(0);
  await post(page,'/versions/'+version.id+'/publish-offline',{expected_digest:manifest.graph_digest,expected_manifest_digest:manifest.digest},409);
  expect((await page.request.get(P+'/versions/'+version.id+'/publication')).status()).toBe(404);
  expect(manifest.errors.some((e:{code:string})=>e.code==='missing_clip')).toBe(true);
  // Fill every remaining utterance using real authenticated upload and process
  // endpoints. The hello clip above exercises actual MediaRecorder and UI.
  const ur=await page.request.get(P+'/recording/versions/'+version.id+'/utterances');
  expect(ur.status()).toBe(200);
  const required=(await ur.json()).items as {id:string;text_digest:string}[];
  expect(required.length).toBe(8);
  const evidence=[{utterance_id:'hello',webm:decoded.pcm,wav:processed.pcm}];
  for(const u of required.filter(x=>x.id!=='hello')){
   const a=await post(page,'/recording/assignments',{version_id:version.id,utterance_id:u.id,dictor_id:assignment.dictor_id});
   const fixture=wave();
   const query=new URLSearchParams({assignment_id:a.id,idempotency_key:await d.evaluate(()=>crypto.randomUUID())});
   const upload=await d.request.post(P+'/audio/assets?'+query,{headers:{'X-CSRF-Token':await csrf(d),'Content-Type':'application/octet-stream'},data:fixture});
   expect(upload.status(),await upload.text()).toBe(201);
   const o=await upload.json();
   expect(o.original_sha256).toBe(createHash('sha256').update(fixture).digest('hex'));
   const p=await post(page,'/audio/assets/'+o.id+'/process',{},200);
   expect(p.qc_state).toBe('passed');
   expect(p.duration_ms).toBe(500);
   expect(p.size).toBe(8000);
   const read=await page.request.get(P+'/audio/assets/'+o.id+'/pcm');
   expect(read.status()).toBe(200);
   expect(createHash('sha256').update(await read.body()).digest('hex')).toBe(p.sha256);
   evidence.push({utterance_id:u.id,webm:null,wav:p});
  }
  const fullResponse=page.waitForResponse(r=>r.url().endsWith('/prepare')&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Подготовить к публикации',exact:true}).click();
  const full=await fullResponse;expect(full.status(),await full.text()).toBe(200);
  const ready=await full.json();
  expect(ready.ready).toBe(true);
  expect(ready.published).toBe(false);
  expect(ready.errors).toEqual([]);
  expect(ready.voice_profile_id).toBe(profile.id);
  expect(ready.entries.map((e:{utterance_id:string})=>e.utterance_id).sort()).toEqual(required.map(x=>x.id).sort());
  for(const e of ready.entries){
   expect(e.original_sha256).toMatch(/^[a-f0-9]{64}$/);
   expect(e.pcm_sha256).toMatch(/^[a-f0-9]{64}$/);
   expect(e.original_id).toBeTruthy();expect(e.pcm_id).toBeTruthy();
  }
  const current=await page.request.get(P+'/recording/versions/'+version.id+'/manifest');
  expect(await current.json()).toEqual(ready);
  await expect(page.getByTestId('audio-manifest').getByText(/8\/8 реплик · Не опубликовано/)).toBeVisible();
  await page.screenshot({path:info.outputPath('08-f08-manifest-ready.png'),fullPage:true});
  await info.attach('f08-qc-manifest.json',{body:JSON.stringify({evidence,manifest:ready},null,2),contentType:'application/json'});
  // F10: use the actual published snapshot, real API, no route interception.
  const cas={expected_digest:ready.graph_digest,expected_manifest_digest:ready.digest};
  await post(d,'/versions/'+version.id+'/publish-offline',cas,403);
  const publish=page.getByRole('button',{name:'Опубликовать офлайн',exact:true});
  await expect(publish).toBeDisabled();
  await page.getByRole('checkbox',{name:'Подтверждаю неизменяемую офлайн-публикацию текущего манифеста.'}).check();
  await expect(publish).toBeEnabled();
  const pubResponse=page.waitForResponse(r=>r.url().endsWith('/publish-offline')&&r.request().method()==='POST');
  await publish.click();
  const pub=await pubResponse;expect(pub.status(),await pub.text()).toBe(200);
  expect(pub.request().postDataJSON()).toEqual(cas);
  const publication=await pub.json();
  expect(publication.published).toBe(true);expect(publication.offline_only).toBe(true);
  expect(publication.manifest).toEqual(ready);
  await expect(page.getByText('published / offline_only',{exact:false})).toBeVisible();
  expect(await post(page,'/versions/'+version.id+'/publish-offline',cas,200)).toEqual(publication);
  await expect(publish).toHaveCount(0);
  await page.screenshot({path:info.outputPath('09-f10-published.png'),fullPage:true});
  await page.getByRole('button',{name:'Перейти в симулятор',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Симулятор',exact:true})).toBeVisible();
  await page.getByLabel('Опубликованная версия',{exact:true}).selectOption(version.id);
  await page.getByLabel('Текст реплики 1',{exact:true}).fill('Интересует вентиляция');
  await page.getByLabel('Намерение 1',{exact:true}).selectOption('interested');
  await page.getByRole('button',{name:'Добавить реплику',exact:true}).click();
  await page.getByLabel('Текст реплики 2',{exact:true}).fill('Расскажите подробнее');
  await page.getByLabel('Намерение 2',{exact:true}).selectOption('details');
  const start=page.getByRole('button',{name:'Запустить симуляцию',exact:true});
  const stop=page.getByRole('button',{name:'Остановить ожидание',exact:true});
  await expect(stop).toBeDisabled();
  async function simulateUI(){
   const pending=page.waitForResponse(r=>r.url().endsWith('/simulations')&&r.request().method()==='POST');
   await start.click();
   const response=await pending;expect(response.status(),await response.text()).toBe(201);
   const run=await response.json();expect(run.status).toBe('complete');
   await expect(page.getByRole('region',{name:'Результат симуляции',exact:true})).toBeVisible();
   return run;
  }
  const textRun=await simulateUI();
  const result=textRun.result;
  expect(result.mode).toBe('text');expect(result.terminal).toBe(true);expect(result.outcome).toBe('needs_review');
  expect(result.events.map((e:{node:string})=>e.node)).toEqual(['hello','question','need','review']);
  expect(result.classifications.map((e:{intent:string})=>e.intent)).toEqual(['interested','details']);
  const panel=page.getByRole('region',{name:'Результат симуляции',exact:true});
  await expect(panel).toContainText('Требуется проверка');
  for(const e of result.events){
   const pinned=ready.entries.find((x:{utterance_id:string})=>x.utterance_id===e.utterance);
   expect(e.asset).toBe(pinned.pcm_id);expect(e.sha256).toBe(pinned.pcm_sha256);
   await expect(panel).toContainText(e.asset);await expect(panel).toContainText(e.sha256);
   await expect(panel).toContainText(e.node+' · Проиграно');
  }
  await page.screenshot({path:info.outputPath('10-f10-text-dialogue.png'),fullPage:true});
  await page.getByLabel('Режим',{exact:true}).selectOption('audio');
  await page.getByRole('checkbox',{name:'Перебить предыдущую реплику (barge-in)',exact:true}).nth(1).check();
  const audioRun=await simulateUI();
  expect(audioRun.result.barge_in).toBe(1);expect(audioRun.result.flushes).toBe(1);
  expect(audioRun.result.outcome).toBe('needs_review');
  await expect(panel).toContainText('need · Прервано');
  await expect(panel).toContainText('Barge-in: 1 · Flush: 1');
  await page.screenshot({path:info.outputPath('11-f10-audio-barge-in.png'),fullPage:true});
  await expect(page.getByText(textRun.id,{exact:true})).toBeVisible();
  await expect(page.getByText(audioRun.id,{exact:true})).toBeVisible();
  await page.locator('.scenario-list > li').filter({hasText:textRun.id}).getByRole('button',{name:'Открыть результат',exact:true}).click();
  await expect(panel).toContainText('need · Проиграно');
  await expect(stop).toBeDisabled();
  await post(d,'/simulations',{version_id:version.id,mode:'text',turns:[]},403);
  await page.screenshot({path:info.outputPath('12-f10-history.png'),fullPage:true});
  await info.attach('f10-publication-simulation.json',{body:JSON.stringify({publication,textRun,audioRun},null,2),contentType:'application/json'});



 }finally{await dictor.close()}
});
