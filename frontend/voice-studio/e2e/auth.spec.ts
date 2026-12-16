import { test, expect, type Page } from '@playwright/test';
export async function login(page:Page, user='studio-owner') {
  await page.goto('/');
  await page.getByLabel('Логин',{exact:true}).fill(user);
  await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
}
test('keyboard login, session rotation and logout against real API',async({page,context})=>{
  await page.goto('/');
  // Wait for the real /me check and login form before sending keyboard input.
  await expect(page.getByRole('heading',{name:'Вход в приложение'})).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Логин',{exact:true})).toBeFocused();
  await page.keyboard.type('studio-owner');
  await page.keyboard.press('Tab');await expect(page.getByLabel('Пароль',{exact:true})).toBeFocused();
  await page.keyboard.type('synthetic-f03-password');await page.keyboard.press('Enter');
  await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
  const old=(await context.cookies()).find(c=>c.name==='__Host-studio-session');
  expect(old?.httpOnly).toBe(true);expect(old?.secure).toBe(true);
  expect(await page.evaluate(()=>document.cookie.includes('__Host-studio-session'))).toBe(false);
  await page.getByRole('button',{name:'Обновить сеанс'}).click();
  await expect(page.getByRole('status')).toHaveText('Сеанс обновлён.');
  expect((await context.cookies()).find(c=>c.name==='__Host-studio-session')?.value).not.toBe(old?.value);
  await page.reload();await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Вход в приложение'})).toBeVisible();
  expect((await page.request.get('/studio/api/v1/me')).status()).toBe(401);
});
test('roles and organization selector',async({page})=>{
  await login(page,'studio-dictor');
  await expect(page.getByRole('button',{name:'Интеграции с системой учёта',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Студия записи',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Финансы',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Кампании',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'Студия записи',exact:true}).focus();await page.keyboard.press('Enter');
  await expect(page.getByRole('heading',{name:'Студия записи',exact:true})).toBeVisible();
  await expect(page.locator('main')).toBeFocused();
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  await login(page,'studio-manager');
  await expect(page.getByRole('button',{name:'Кампании',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Финансы',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Интеграции с системой учёта',exact:true})).toBeVisible();
  const org=await page.getByLabel('Организация',{exact:true}).inputValue();
  await page.getByRole('button',{name:'Интеграции с системой учёта',exact:true}).click();
  await expect(page.getByText('Только чтение. Управление и подтверждение доступны владельцу и администратору.',{exact:true})).toBeVisible();
  for(const name of ['Создать привязку','Выполнить чтение','Выполнить fake-операцию','Импортировать результат'])
    await expect(page.getByRole('button',{name,exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:/^Подтвердить результат/})).toHaveCount(0);
  const csrf=await page.evaluate(()=>document.cookie.split(';').map(x=>x.trim()).find(x=>x.startsWith('__Host-studio-csrf='))!.split('=')[1]);
  const binding={id:await page.evaluate(()=>crypto.randomUUID()),portal:'synthetic-auth',external_org:'fixture'};
  const denied=await page.request.post('/studio/api/v1/crm/bindings',{headers:{'X-CSRF-Token':csrf},data:{org_id:org,binding}});
  expect(denied.status(),await denied.text()).toBe(403);
  await page.getByRole('button',{name:'Финансы',exact:true}).click();
  await expect(page.getByRole('region',{name:'Итоговый финансовый отчёт',exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  await login(page,'studio-admin');
  await expect(page.getByRole('button',{name:'Интеграции с системой учёта',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Финансы',exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  await login(page,'studio-owner');
  await expect(page.getByRole('button',{name:'Финансы',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Интеграции с системой учёта',exact:true})).toBeVisible();
  await page.getByLabel('Организация',{exact:true}).selectOption({label:'Вторая учебная компания'});
  await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
  await expect(page.locator('.topbar')).toContainText('Вторая учебная компания');
});
test('invalid credentials and lost network are not success',async({page})=>{
  await page.goto('/');
  await page.getByLabel('Логин',{exact:true}).fill('unknown-user');
  await page.getByLabel('Пароль',{exact:true}).fill('synthetic-f03-password');
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByRole('alert')).toContainText('Неверный логин или пароль');
  await page.route('**/studio/api/v1/auth/login',r=>r.abort());
  await page.getByRole('button',{name:'Войти',exact:true}).click();
  await expect(page.getByRole('alert')).toContainText('Нет связи с сервером');
  await expect(page.getByRole('heading',{name:'Вход в приложение'})).toBeVisible();
});

test('revoked session is cleared without a false rotation success',async({page,context})=>{
  await login(page,'studio-expiry');
  const second=await context.browser()!.newContext({baseURL:'http://localhost:5173'});
  try {
    const other=await second.newPage();await login(other,'studio-expiry');
    await page.getByRole('button',{name:'Обновить сеанс'}).click();
    await expect(page.getByRole('heading',{name:'Вход в приложение'})).toBeVisible();
    await expect(page.getByRole('status')).toContainText('Сеанс завершён');
  } finally {await second.close();}
});
test('failed logout does not claim that session ended',async({page})=>{
  await login(page,'studio-network');
  await page.route('**/studio/api/v1/auth/logout',r=>r.abort());
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  await expect(page.getByRole('alert')).toContainText('Нет связи с сервером');
  await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
  expect((await page.request.get('/studio/api/v1/me')).status()).toBe(200);
  await page.unroute('**/studio/api/v1/auth/logout');
  await page.getByRole('button',{name:'Выйти',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Вход в приложение'})).toBeVisible();
});
