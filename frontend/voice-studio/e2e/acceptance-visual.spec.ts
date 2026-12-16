import {test,expect,type Page,type TestInfo} from '@playwright/test';

const groups=[
 {name:'editor',screens:[
  ['Рабочий стол','home','Сценарии организации','/scenarios'],
  ['Сценарии','scenarios','Библиотека сценариев','/scenarios'],
  ['Студия записи','recording','Назначенные реплики','/recording/assignments'],
  ['Симулятор','simulator','История запусков','/simulations'],
 ]},
 {name:'analysis',screens:[
  ['Кампании','campaigns','Список кампаний','/campaigns'],
  ['База опыта','experience','Аналитика опыта','/experience/analytics'],
  ['Эксперименты','experiments','Список экспериментов','/experiments'],
  ['Предложения','proposals','Список предложений','/proposals'],
 ]},
 {name:'business',screens:[
  ['База знаний','knowledge','Карточки знаний','/knowledge/items'],
  ['Финансы','finance','Итоговый финансовый отчёт','/crm/finance/report'],
  ['Интеграции с системой учёта','crm','Привязки CRM','/crm/bindings'],
 ]},
] as const;
const namedRoles=new Set(['button','textbox','combobox','checkbox','radio','slider','spinbutton','table','link']);

async function capture(page:Page,info:TestInfo,screen:string){
 // Inspect Chromium's actual computed accessibility tree, not placeholder text
 // or only the presence of a label attribute. No mock API responses.
 const session=await page.context().newCDPSession(page);
 const {nodes}=await session.send('Accessibility.getFullAXTree');
 await session.detach();
 const controls=nodes.filter(n=>!n.ignored&&namedRoles.has(String(n.role?.value)))
  .map(n=>({role:String(n.role?.value),name:String(n.name?.value??'')}));
 expect(controls.length,screen+' accessible controls').toBeGreaterThan(0);
 expect(controls.filter(n=>!n.name.trim()),screen+' unnamed accessible controls').toEqual([]);
 const layout=await page.evaluate(()=>({
  viewport:document.documentElement.clientWidth,document:document.documentElement.scrollWidth,
  language:document.documentElement.lang,
 }));
 expect(layout.language).toBe('ru');
 expect(layout.document,screen+' horizontal page overflow').toBeLessThanOrEqual(layout.viewport+1);
 const screenshot=await page.screenshot({path:info.outputPath(screen+'.png'),fullPage:true,animations:'disabled'});
 await info.attach(screen+'.png',{body:screenshot,contentType:'image/png'});
 await info.attach(screen+'.json',{body:JSON.stringify({layout,controls},null,2),contentType:'application/json'});
}

for(const device of [{name:'desktop',width:1440,height:900},{name:'mobile',width:390,height:844}] as const){
 for(const group of groups){
  test('F16 '+device.name+' '+group.name+' screen accessibility and layout',async({page},info)=>{
   await page.setViewportSize({width:device.width,height:device.height});
   await page.goto('/');
   await expect(page.getByRole('heading',{name:'Вход в приложение',exact:true})).toBeVisible();
   if(group.name==='editor')await capture(page,info,device.name+'-00-login');
   await page.keyboard.press('Tab');
   await expect(page.getByLabel('Логин',{exact:true})).toBeFocused();
   await page.keyboard.type('studio-audit-'+device.name);
   await page.keyboard.press('Tab');
   await expect(page.getByLabel('Пароль',{exact:true})).toBeFocused();
   await page.keyboard.type('synthetic-f03-password');
   await page.keyboard.press('Enter');
   await expect(page.getByRole('heading',{name:'Рабочий стол',exact:true})).toBeVisible();
   await expect(page.getByText('Сценарии ещё не созданы.',{exact:true})).toBeVisible();
   const main=page.getByRole('main');
   const menu=page.getByRole('navigation',{name:'Основное меню'});
   for(const [label,slug,heading,endpoint] of group.screens){
    if(slug!=='home'){
     const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/studio/api/v1'+endpoint&&r.request().method()==='GET');
     await menu.getByRole('button',{name:label,exact:true}).focus();
     await page.keyboard.press('Enter');
     expect((await response).status(),label+' API').toBe(200);
     await expect(main).toBeFocused();
    }
    await expect(main.getByRole('heading',{name:label,exact:true})).toBeVisible();
    await expect(main.getByRole('heading',{name:heading,exact:true})).toBeVisible();
    await expect(menu.getByRole('button',{name:label,exact:true})).toHaveAttribute('aria-current','page');
    await expect(main.getByRole('alert')).toHaveCount(0);
    if(slug==='experience'){
     const table=main.getByRole('table',{name:'Показатели базы опыта',exact:true});
     await expect(table).toBeVisible();
     expect((await table.boundingBox())!.width,'readable table width').toBeGreaterThanOrEqual(720);
     const region=main.getByRole('region',{name:'Показатели базы опыта — прокрутка',exact:true});
     await expect(region).toHaveAttribute('tabindex','0');
     if(device.name==='mobile'){
      const sizes=await region.evaluate(el=>({visible:el.clientWidth,content:el.scrollWidth}));
      expect(sizes.content).toBeGreaterThan(sizes.visible);
      await region.focus();await expect(region).toBeFocused();
      await page.keyboard.press('ArrowRight');
      await expect.poll(()=>region.evaluate(el=>el.scrollLeft)).toBeGreaterThan(0);
      await region.evaluate(el=>{el.scrollLeft=0});
      await main.focus();
     }
    }
    await capture(page,info,device.name+'-'+slug);
   }
  });
 }
}
