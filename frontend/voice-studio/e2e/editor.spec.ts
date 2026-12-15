import {test,expect,type Page} from '@playwright/test';

const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания'});
}
async function openList(page:Page){
 await page.getByRole('button',{name:'Сценарии',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Библиотека сценариев'})).toBeVisible();
}
async function selectNode(page:Page,id:string,kind:string){
 await page.getByRole('button',{name:'Блок '+id+' '+kind,exact:true}).click();
 await expect(page.getByRole('heading',{name:'Блок '+id+' · '+kind,exact:true})).toBeFocused();
}
async function add(page:Page,kind:string,text?:string,outcome?:string){
 await page.getByRole('button',{name:'+ '+kind,exact:true}).click();
 if(outcome)await page.getByLabel('Исход завершения',{exact:true}).selectOption(outcome);
 if(text)await page.getByLabel('Текст реплики',{exact:true}).fill(text);
}
async function save(page:Page){
 const response=page.waitForResponse(r=>r.url().endsWith('/draft')&&r.request().method()==='PATCH');
 await page.getByRole('button',{name:'Сохранить граф',exact:true}).click();
 return await response;
}
async function validate(page:Page,valid:boolean){
 await page.getByRole('button',{name:'Проверить граф',exact:true}).click();
 await expect(page.getByText(valid?'Граф прошёл проверку':'Граф содержит ошибки',{exact:true})).toBeVisible();
}
async function csrf(page:Page){
 return await page.evaluate(()=>document.cookie.split(';').map(x=>x.trim()).find(x=>x.startsWith('__Host-studio-csrf='))!.split('=')[1]);
}

test('real graph editor lifecycle: validation, drag, keyboard, CAS conflict and approval',async({page,context},info)=>{
 await page.setViewportSize({width:1600,height:1000});
 await login(page,'studio-editor');await openList(page);
 await page.getByRole('button',{name:'Создать сценарий',exact:true}).click();
 await page.getByLabel('Название сценария').fill('F04 Проверка ветвления');
 const created=page.waitForResponse(r=>r.url().endsWith(P+'/scenarios')&&r.request().method()==='POST');
 await page.getByRole('button',{name:'Создать черновик'}).click();
 const initial=await (await created).json();
 const sid=initial.id as string;
 await expect(page.getByRole('heading',{name:'Редактор графа',exact:true})).toBeVisible();
 await validate(page,false);
 await expect(page.getByText('Выберите начальный блок',{exact:true})).toBeVisible();

 // Build six nodes through the palette, including three mandatory terminal routes.
 await add(page,'Реплика','Добрый день! Голосовой помощник.');
 await add(page,'Вопрос','Удобно говорить?');
 await add(page,'Завершение','Спасибо!','completed');
 await add(page,'Завершение','Всего доброго.','declined');
 await add(page,'Завершение',undefined,'do_not_contact_requested');
 await add(page,'Завершение',undefined,'unsafe');
 await add(page,'Завершение',undefined,'needs_review');
 await page.getByRole('button',{name:'Удалить блок',exact:true}).click();
 await expect(page.getByRole('button',{name:'Блок n7 Завершение',exact:true})).toHaveCount(0);
 await page.getByRole('button',{name:'Отменить',exact:true}).click();
 await expect(page.getByRole('button',{name:'Блок n7 Завершение',exact:true})).toHaveCount(1);
 await page.getByRole('button',{name:'Повторить',exact:true}).click();
 await expect(page.getByRole('button',{name:'Блок n7 Завершение',exact:true})).toHaveCount(0);
 await selectNode(page,'n1','Реплика');await page.getByLabel('Следующий блок',{exact:true}).selectOption('n2');
 await selectNode(page,'n2','Вопрос');
 await page.getByRole('button',{name:'Добавить переход',exact:true}).click();
 await page.getByLabel('Намерение 1',{exact:true}).fill('yes');
 await page.getByLabel('Адресат 1',{exact:true}).selectOption('n3');
 await page.getByLabel('Иначе (fallback)',{exact:true}).selectOption('n3');
 await page.getByRole('button',{name:'Добавить поле',exact:true}).click();
 await page.getByLabel('Поле 1',{exact:true}).fill('permission');
 await page.getByLabel('Тип поля 1',{exact:true}).selectOption('boolean');
 await page.getByLabel('Запрет контакта',{exact:true}).selectOption('n5');
 await page.getByLabel('Отказ клиента',{exact:true}).selectOption('n4');
 await page.getByLabel('Небезопасная ситуация',{exact:true}).selectOption('n6');
 await page.getByLabel('Название нового профиля',{exact:true}).fill('F04 Тестовый диктор');
 await page.getByRole('button',{name:'Создать профиль',exact:true}).click();
 await expect(page.getByText('Профиль создан. Разрешение на использование голоса не подтверждено.',{exact:true})).toBeVisible();

 // Native pointer drag and keyboard alternative; coordinates are editor-local.
 const handle=page.getByRole('button',{name:'Переместить n1',exact:true});
 await handle.scrollIntoViewIfNeeded();
 const before=await handle.boundingBox();expect(before).not.toBeNull();
 await page.mouse.move(before!.x+5,before!.y+10);await page.mouse.down();
 await page.mouse.move(before!.x+45,before!.y+30,{steps:5});await page.mouse.up();
 const moved=await handle.boundingBox();expect(moved!.x).toBeGreaterThan(before!.x+20);
 await handle.focus();await page.keyboard.press('ArrowRight');
 const keyboard=await handle.boundingBox();expect(keyboard!.x).toBeGreaterThan(moved!.x);
 await page.getByRole('button',{name:'Увеличить масштаб'}).click();
 await expect(page.getByText('110%',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'Разместить заново'}).click();

 expect((await save(page)).status()).toBe(200);
 await expect(page.getByText('Редакция 2 сохранена.',{exact:true})).toBeVisible();
 await expect(page.locator('.detail-grid dd')).toHaveText(['2','6','4','Назначен']);
 await expect(page.locator('.detail-panel .plain-list')).toContainText('Добрый день! Голосовой помощник.');
 await validate(page,true);
 await page.getByRole('heading',{name:'Редактор графа',exact:true}).scrollIntoViewIfNeeded();
 await page.screenshot({path:info.outputPath('01-graph.png'),fullPage:true});

 // A second authenticated user saves a competing edit; no mocked 409.
 const other=await context.browser()!.newContext({baseURL:'http://localhost:5173'});
 try{
  const b=await other.newPage();await login(b,'studio-manager');
  const current=await (await b.request.get(P+'/scenarios/'+sid)).json();
  current.graph.revision=3;
  current.graph.utterances.find((u:{id:string})=>u.id==='u1').text='Серверная реплика';
  const remote=await b.request.patch(P+'/scenarios/'+sid+'/draft',{headers:{'X-CSRF-Token':await csrf(b)},data:{expected_revision:2,graph:current.graph}});
  expect(remote.status()).toBe(200);
  await selectNode(page,'n1','Реплика');await page.getByLabel('Текст реплики',{exact:true}).fill('Моя новая реплика');
  page.once('dialog',dialog=>dialog.dismiss());
  await page.getByRole('button',{name:'К списку сценариев'}).click();
  await expect(page.getByLabel('Текст реплики',{exact:true})).toHaveValue('Моя новая реплика');
  expect((await save(page)).status()).toBe(409);
  await expect(page.getByRole('heading',{name:'Конфликт редакций'})).toBeFocused();
  await expect(page.locator('.compare')).toContainText('Моя новая реплика');
  await expect(page.locator('.compare')).toContainText('Серверная реплика');
  await expect(page.getByRole('button',{name:'Оставить мой граф'})).toBeDisabled();
  await page.screenshot({path:info.outputPath('02-conflict.png'),fullPage:true});
  await page.getByRole('checkbox',{name:'Я проверил различия',exact:false}).check();
  await page.getByRole('button',{name:'Оставить мой граф'}).click();
  await expect(page.getByLabel('Текст реплики',{exact:true})).toHaveValue('Моя новая реплика');
  expect((await save(page)).status()).toBe(200);
  await expect(page.getByText('Редакция 4 сохранена.',{exact:true})).toBeVisible();
  await expect(page.locator('.detail-grid dd')).toHaveText(['4','6','4','Назначен']);
  await expect(page.locator('.detail-panel .plain-list')).toContainText('Моя новая реплика');
  await validate(page,true);
  const snapshot=page.waitForResponse(r=>r.url().endsWith('/versions')&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Создать версию',exact:true}).click();
  const versionResponse=await snapshot;expect(versionResponse.status()).toBe(201);
  const v=await versionResponse.json();
  await expect(page.getByText('Версия 1 · редакция 4',{exact:true})).toBeVisible();
  const deny=await b.request.post(P+'/versions/'+v.id+'/approve',{headers:{'X-CSRF-Token':await csrf(b)},data:{expected_digest:v.graph_digest}});
  expect(deny.status()).toBe(403);
  await openList(b);await b.getByRole('button',{name:'Открыть F04 Проверка ветвления'}).click();
  await expect(b.getByRole('heading',{name:'Редактор графа',exact:true})).toBeVisible();
  await expect(b.getByRole('button',{name:'Утвердить текст',exact:true})).toHaveCount(0);
  await expect(b.getByRole('button',{name:'Создать версию',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'Утвердить текст',exact:true}).click();
  await expect(page.getByText('Текст версии 1 утверждён. Это не допуск к звонкам.',{exact:true})).toBeVisible();
  await expect(page.getByText('Текст утверждён',{exact:true})).toBeVisible();
  await page.screenshot({path:info.outputPath('03-approved.png'),fullPage:true});
  await page.getByRole('button',{name:'К списку сценариев'}).click();
  await page.getByRole('button',{name:'Открыть F04 Проверка ветвления'}).click();
  await expect(page.getByText('Текст утверждён',{exact:true})).toBeVisible();
 }finally{await other.close()}
 const dictor=await context.browser()!.newContext({baseURL:'http://localhost:5173'});
 try{
  const d=await dictor.newPage();await login(d,'studio-dictor');await openList(d);
  await d.getByRole('button',{name:'Открыть F04 Проверка ветвления'}).click();
  await expect(d.getByRole('heading',{name:'F04 Проверка ветвления',exact:true})).toBeVisible();
  await expect(d.getByRole('heading',{name:'Редактор графа',exact:true})).toHaveCount(0);
  await expect(d.getByRole('button',{name:'Утвердить текст'})).toHaveCount(0);
  const versions=await (await d.request.get(P+'/scenarios/'+sid+'/versions')).json();
  expect(versions.items[0].state).toBe('text_approved');
  const denied=await d.request.post(P+'/versions/'+versions.items[0].id+'/approve',{headers:{'X-CSRF-Token':await csrf(d)},data:{expected_digest:versions.items[0].graph_digest}});
  expect(denied.status()).toBe(403);
 }finally{await dictor.close()}
});


test('admin resolves stale snapshot by explicitly loading server graph',async({page,context})=>{
 await login(page,'studio-admin');
 const org=await page.getByLabel('Организация',{exact:true}).inputValue();
 const headers={'X-CSRF-Token':await csrf(page)};
 const profileResponse=await page.request.post(P+'/voice-profiles',{headers,data:{org_id:org,label:'F04 Проверка обновления'}});
 expect(profileResponse.status()).toBe(201);
 const profile=await profileResponse.json();
 const created=await page.request.post(P+'/scenarios',{headers,data:{org_id:org,name:'F04 Обновление версии'}});
 expect(created.status()).toBe(201);
 const {id:sid}=await created.json();
 const graph={schema_version:1,scenario_id:sid,revision:2,entry:'hello',voice_profile_id:profile.id,
   limits:{max_turns:12,max_duration_s:180,max_node_visits:3},
   nodes:[{id:'hello',type:'say',utterance_id:'hello',next:'finish'},
          {id:'finish',type:'end',outcome:'completed',utterance_id:'bye'},
          {id:'no',type:'end',outcome:'declined',utterance_id:'bye'},
          {id:'stop',type:'end',outcome:'do_not_contact_requested',utterance_id:null},
          {id:'safe',type:'end',outcome:'unsafe',utterance_id:null}],
   global_routes:{opt_out:'stop',refusal:'no',unsafe:'safe'},
   utterances:[{id:'hello',text:'Исходная реплика',locale:'ru-RU'},{id:'bye',text:'Спасибо!',locale:'ru-RU'}]};
 expect((await page.request.patch(P+'/scenarios/'+sid+'/draft',{headers,data:{expected_revision:1,graph}})).status()).toBe(200);
 await openList(page);await page.getByRole('button',{name:'Открыть F04 Обновление версии'}).click();
 await validate(page,true);
 const other=await context.browser()!.newContext({baseURL:'http://localhost:5173'});
 try {
  const b=await other.newPage();await login(b,'studio-network');
  graph.revision=3;graph.utterances[0].text='Актуальная серверная реплика';
  const remote=await b.request.patch(P+'/scenarios/'+sid+'/draft',{headers:{'X-CSRF-Token':await csrf(b)},data:{expected_revision:2,graph}});
  expect(remote.status()).toBe(200);
  const conflict=page.waitForResponse(r=>r.url().endsWith('/versions')&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Создать версию',exact:true}).click();
  expect((await conflict).status()).toBe(409);
  await expect(page.getByRole('heading',{name:'Конфликт редакций'})).toBeFocused();
  await expect(page.locator('.compare')).toContainText('Актуальная серверная реплика');
  page.once('dialog',d=>d.dismiss());
  await page.getByRole('button',{name:'Загрузить серверный граф'}).click();
  await expect(page.getByRole('heading',{name:'Конфликт редакций'})).toBeVisible();
  page.once('dialog',d=>d.accept());
  await page.getByRole('button',{name:'Загрузить серверный граф'}).click();
  await expect(page.getByText('Загружена серверная редакция.',{exact:true})).toBeVisible();
  await expect(page.locator('.detail-grid dd')).toHaveText(['3','5','2','Назначен']);
  await expect(page.locator('.detail-panel .plain-list')).toContainText('Актуальная серверная реплика');
  await expect(page.getByRole('button',{name:'Сохранить граф'})).toBeDisabled();
  await expect(page.getByRole('button',{name:'Создать версию'})).toBeDisabled();
  await validate(page,true);
  await page.getByRole('button',{name:'Создать версию',exact:true}).click();
  await expect(page.getByText('Версия 1 · редакция 3',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Утвердить текст',exact:true}).click();
  await expect(page.getByText('Текст утверждён',{exact:true})).toBeVisible();
 } finally {await other.close()}
});
