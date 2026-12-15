import {test,expect,type Page} from '@playwright/test';
const P='/studio/api/v1';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания'});
}
async function csrf(page:Page){return await page.evaluate(()=>document.cookie.split(';').map(x=>x.trim()).find(x=>x.startsWith('__Host-studio-csrf='))!.split('=')[1])}
async function makeCard(page:Page,company:boolean,title:string){
 await page.getByRole('button',{name:'Создать знание',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Новая карточка',exact:true})).toBeFocused();
 await page.getByLabel('Корпус карточки',{exact:true}).selectOption(company?'company':'sales');
 await page.getByLabel('Название карточки',{exact:true}).fill(title);
 await page.getByLabel('Содержание (до 2000 символов)',{exact:true}).fill(company?'Учебный факт: стоимость только после проверки.':'Учебное исследование: проверка гипотезы о вступлении.');
 await page.getByLabel('Название источника',{exact:true}).fill('Синтетический источник для теста, не реальное доказательство');
 await page.getByLabel('Год источника',{exact:true}).fill('2024');
 await page.getByLabel('URL источника (необязательно)',{exact:true}).fill('https://example.invalid/fixture');
 await page.getByLabel('Уровень доказательности',{exact:true}).selectOption(company?'internal_document':'observational');
 await page.getByLabel('Дата проверки',{exact:true}).fill('2024-01-01');
 await page.getByLabel('Метод',{exact:true}).fill('Проверка учебного примера');
 await page.getByLabel('Аудитория',{exact:true}).fill('Учебная организация');
 await page.getByLabel('Применимость',{exact:true}).fill('Только тест');
 await page.getByLabel('Ограничения',{exact:true}).fill('Не использовать как реальные данные');
 const created=page.waitForResponse(r=>r.url().endsWith(P+'/knowledge/items')&&r.request().method()==='POST');
 await page.getByRole('button',{name:'Сохранить карточку'}).click();
 const res=await created;expect(res.status()).toBe(201);const item=await res.json();
 await expect(page.getByRole('heading',{name:title,exact:true})).toBeFocused();
 const validating=page.waitForResponse(r=>r.url().endsWith('/knowledge/items/'+item.id+'/validate')&&r.request().method()==='POST');
 await page.getByRole('button',{name:'Проверить карточку'}).click();
 const checked=await validating;
 expect(checked.status(),await checked.text()).toBe(200);
 expect(await checked.json()).toEqual({revision:item.revision,digest:item.digest,valid:true,issues:[]});
 await expect(page.getByText('Карточка прошла проверку',{exact:true})).toBeVisible();
 const submitted=page.waitForResponse(r=>r.url().endsWith('/versions')&&r.request().method()==='POST');
 await page.getByRole('button',{name:'Отправить на проверку'}).click();
 const result=await submitted;expect(result.status()).toBe(201);const version=await result.json();
 await expect(page.getByText('Версия отправлена на проверку.',{exact:true})).toBeVisible();
 await expect(page.getByRole('button',{name:'Утвердить знание'})).toHaveCount(0);
 await page.getByRole('button',{name:'К списку знаний'}).click();
 return {item,version};
}
test('knowledge provenance, manager submission, owner review and pinned generation',async({page,context},info)=>{
 await page.setViewportSize({width:1440,height:1000});
 await login(page,'studio-knowledge-manager');
 await page.getByRole('button',{name:'База знаний',exact:true}).click();
 const research=await makeCard(page,false,'F06 Учебное исследование');
 const fact=await makeCard(page,true,'F06 Учебный факт');
 const pending=await makeCard(page,false,'F06 Неутверждённое знание');
 const headers={'X-CSRF-Token':await csrf(page)};
 const forbidden=await page.request.post(P+'/knowledge/versions/'+research.version.id+'/approve',{headers,data:{expected_digest:research.version.digest}});
 expect(forbidden.status()).toBe(403);
 const reviewer=await context.browser()!.newContext({baseURL:'http://localhost:5173',viewport:{width:1440,height:1000}});
 try{
  const owner=await reviewer.newPage();await login(owner,'studio-knowledge-owner');
  await owner.getByRole('button',{name:'База знаний',exact:true}).click();
  await owner.getByLabel('Фильтр по статусу',{exact:true}).selectOption('submitted');
  await expect(owner.getByRole('button',{name:'Открыть F06 Учебное исследование'})).toBeVisible();
  await owner.screenshot({path:info.outputPath('01-review-list.png'),fullPage:true});
  for(const name of ['F06 Учебное исследование','F06 Учебный факт']){
   await owner.getByRole('button',{name:'Открыть '+name}).click();
   await expect(owner.getByRole('heading',{name,exact:true})).toBeFocused();
   await expect(owner.getByRole('button',{name:'Утвердить знание'})).toBeDisabled();
   await owner.getByRole('checkbox',{name:'Я проверил источник',exact:false}).check();
   await owner.getByRole('button',{name:'Утвердить знание'}).click();
   await expect(owner.getByText('Версия утверждена. Доступна для выбора в генераторе.',{exact:true})).toBeVisible();
   await owner.getByText('Версия 1 · Утверждено · редакция 1',{exact:true}).click();
   await expect(owner.getByText('SHA-256:',{exact:false})).toBeVisible();
   if(name.endsWith('факт'))await owner.screenshot({path:info.outputPath('02-approved-card.png'),fullPage:true});
   await owner.getByRole('button',{name:'К списку знаний'}).click();
  }
 }finally{await reviewer.close()}
 const org=await page.getByLabel('Организация',{exact:true}).inputValue();
 const profileResponse=await page.request.post(P+'/voice-profiles',{headers,data:{org_id:org,label:'F06 Учебный голос'}});
 expect(profileResponse.status()).toBe(201);const profile=await profileResponse.json();
 await page.getByRole('button',{name:'Сценарии',exact:true}).click();
 await page.getByRole('button',{name:'Создать сценарий',exact:true}).click();
 await page.getByLabel('Название сценария').fill('F06 Генерация со знаниями');
 const created=page.waitForResponse(r=>r.url().endsWith(P+'/scenarios')&&r.request().method()==='POST');
 await page.getByRole('button',{name:'Создать черновик'}).click();
 const draft=await (await created).json();
 await page.getByRole('button',{name:'Генератор сценариев',exact:true}).click();
 await page.getByLabel('Цель разговора',{exact:false}).fill('Учебная проверка');
 await page.getByLabel('Продукт или услуга',{exact:false}).fill('Учебный продукт');
 await page.getByLabel('Голосовой профиль',{exact:true}).selectOption(profile.id);
 const selection=page.getByRole('checkbox',{name:'F06 Учебное исследование',exact:false});
 await expect(selection).toBeVisible();
 await expect(page.getByRole('checkbox',{name:'F06 Неутверждённое знание',exact:false})).toHaveCount(0);
 await selection.check();await page.getByRole('checkbox',{name:'F06 Учебный факт',exact:false}).check();
 await expect(page.getByText('Выбрано: 2/8',{exact:true})).toBeVisible();
 const invalid=await page.request.post(P+'/generation/jobs',{headers,data:{scenario_id:draft.id,voice_profile_id:profile.id,
   expected_revision:1,idempotency_key:await page.evaluate(()=>crypto.randomUUID()),brief:{goal:'Test',product:'Test',tone:'business'},
   knowledge:[{version_id:pending.version.id,digest:pending.version.digest}]}});
 expect(invalid.status()).toBe(422);
 expect((await invalid.json()).code).toBe('knowledge_not_approved');
 await page.screenshot({path:info.outputPath('03-approved-selection.png'),fullPage:true});
 const response=page.waitForResponse(r=>r.url().endsWith(P+'/generation/jobs')&&r.request().method()==='POST');
 await page.getByRole('button',{name:'Сформировать предложение',exact:true}).click();
 const res=await response;expect(res.status()).toBe(201);const job=await res.json();
 expect(job.knowledge.map((v:{id:string})=>v.id).sort()).toEqual([research.version.id,fact.version.id].sort());
 await expect(page.getByRole('heading',{name:'Источники задания (2)'})).toBeVisible();
 await expect(page.getByText('Выбрано утверждённых источников: 2. Шаблон не интерпретирует их содержание.',{exact:true})).toBeVisible();
 await page.screenshot({path:info.outputPath('04-pinned-proposal.png'),fullPage:true});
 await page.getByRole('checkbox',{name:'Я проверил различия',exact:false}).check();
 await page.getByRole('button',{name:'Применить к черновику'}).click();
 await expect(page.getByText('Предложение применено: редакция 2. Не утверждено и не опубликовано.',{exact:true})).toBeVisible();
 expect((await (await page.request.get(P+'/scenarios/'+draft.id+'/versions')).json()).items).toHaveLength(0);
});
