import { test, expect, type Page } from '@playwright/test';
async function login(page:Page,user:string){
 await page.goto('/');await page.getByLabel('Логин',{exact:true}).fill(user);
 await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
 await page.getByRole('button',{name:'Войти',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
}
async function openList(page:Page){
 await page.getByRole('button',{name:'Сценарии',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Библиотека сценариев'})).toBeVisible();
 await expect(page.getByRole('status',{exact:true})).toHaveCount(0);
}
test('real create and read, keyboard flow, screenshots desktop/mobile',async({page},info)=>{
 await page.setViewportSize({width:1440,height:1000});
 await page.goto('/');await expect(page.getByRole('heading',{name:'Вход в приложение'})).toBeVisible();
 await page.screenshot({path:info.outputPath('01-login.png'),fullPage:true});
 await login(page,'studio-visual');
 await expect(page.getByRole('heading',{name:'Сценарии организации'})).toBeVisible();
 await expect(page.getByRole('status')).toHaveCount(0);
 await page.screenshot({path:info.outputPath('02-dashboard.png'),fullPage:true});
 const nav=page.getByRole('button',{name:'Сценарии',exact:true});
 await nav.focus();await page.keyboard.press('Enter');await expect(page.locator('main')).toBeFocused();
 await expect(page.getByRole('status')).toHaveCount(0);
 const button=page.getByRole('button',{name:'Создать сценарий',exact:true});
 await button.focus();await page.keyboard.press('Enter');
 await expect(page.getByLabel('Название сценария')).toBeFocused();
 await page.keyboard.insertText('Подтверждение замера');
 await page.screenshot({path:info.outputPath('03-create.png'),fullPage:true});
 const created=page.waitForResponse(r=>r.url().endsWith('/studio/api/v1/scenarios')&&r.request().method()==='POST');
 await page.keyboard.press('Enter');expect((await created).status()).toBe(201);
 await expect(page.getByRole('heading',{name:'Подтверждение замера',exact:true})).toBeFocused();
 await expect(page.getByText('Черновик создан.',{exact:true})).toBeVisible();
 await expect(page.getByText('В черновике пока нет реплик.')).toBeVisible();
 await page.screenshot({path:info.outputPath('05-detail.png'),fullPage:true});
 await page.getByRole('button',{name:'К списку сценариев'}).click();
 const row=page.getByRole('button',{name:'Открыть Подтверждение замера'});
 await expect(row).toBeVisible();await page.screenshot({path:info.outputPath('04-list.png'),fullPage:true});
 await row.focus();await page.keyboard.press('Enter');
 await expect(page.getByRole('heading',{name:'Подтверждение замера',exact:true})).toBeVisible();
 await page.setViewportSize({width:390,height:844});
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
 await page.screenshot({path:info.outputPath('06-mobile.png'),fullPage:true});
});
test('organization switch isolates real list and dictor cannot create',async({page})=>{
 await login(page,'studio-owner');
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Учебная компания'});
 await openList(page);
 await page.getByRole('button',{name:'Создать сценарий',exact:true}).click();
 await page.getByLabel('Название сценария').fill('Изолированный сценарий');
 await page.getByRole('button',{name:'Создать черновик'}).click();
 await expect(page.getByRole('heading',{name:'Изолированный сценарий',exact:true})).toBeVisible();
 await page.getByLabel('Организация',{exact:true}).selectOption({label:'Вторая учебная компания'});
 await openList(page);
 await expect(page.getByRole('button',{name:'Открыть Изолированный сценарий'})).toHaveCount(0);
 await page.getByRole('button',{name:'Выйти',exact:true}).click();
 await login(page,'studio-dictor');
 await openList(page);
 await expect(page.getByRole('button',{name:'Создать сценарий',exact:true})).toHaveCount(0);
 await expect(page.getByRole('button',{name:'Открыть Изолированный сценарий'})).toBeVisible();
});
test('error presentation for rejected requests; no success or silent retry',async({page},info)=>{
 await login(page,'studio-errors');await openList(page);
 await page.getByRole('button',{name:'Создать сценарий',exact:true}).click();
 await page.getByLabel('Название сценария').fill('Не должен создаться');
 // Inject transport-level failures only, never successful responses. Actual
 // 403/404/409 server behavior is separately covered by F02 pytest.
 const pattern='**/studio/api/v1/scenarios';
 for(const [status,code,message] of [[403,'forbidden','Недостаточно прав'],[404,'not_found','Объект не найден'],[409,'revision_conflict','Данные изменились']] as const){
   await page.route(pattern,r=>r.fulfill({status,contentType:'application/json',body:JSON.stringify({code,request_id:'test-error'})}));
   await page.getByRole('button',{name:'Создать черновик'}).click();
   await expect(page.getByRole('alert')).toContainText(message);
   await expect(page.getByLabel('Название сценария')).toHaveValue('Не должен создаться');
   await expect(page.getByText('Черновик создан.',{exact:true})).toHaveCount(0);
   await page.unroute(pattern);
 }
 await page.screenshot({path:info.outputPath('07-conflict.png'),fullPage:true});
 await page.route(pattern,r=>r.abort());
 await page.getByRole('button',{name:'Создать черновик'}).click();
 await expect(page.getByRole('alert')).toContainText('Нет связи с сервером');
 await expect(page.getByText('Результат запроса неизвестен.',{exact:false})).toBeVisible();
 await page.unroute(pattern);await page.getByRole('button',{name:'Отмена',exact:true}).click();
 await expect(page.getByRole('button',{name:'Создать сценарий',exact:true})).toBeFocused();
});
