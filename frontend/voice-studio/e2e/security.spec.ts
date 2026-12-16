import {test,expect} from '@playwright/test';
import {resolve} from 'node:path';
import {existsSync} from 'node:fs';

test('F16 local document security headers and filesystem boundary',async({page,request},info)=>{
 const response=await page.goto('/');
 expect(response).not.toBeNull();
 const headers=response!.headers();
 expect(headers['x-content-type-options']).toBe('nosniff');
 expect(headers['referrer-policy']).toBe('no-referrer');
 expect(headers['x-frame-options']).toBe('DENY');
 expect(headers['content-security-policy']).toContain("frame-ancestors 'none'");
 expect(headers['content-security-policy']).toContain("script-src 'self'");
 expect(headers['content-security-policy']).toContain("media-src 'self' blob:");
 expect(headers['permissions-policy']).toContain('microphone=(self)');
 await expect(page.getByRole('heading',{name:'Вход в приложение',exact:true})).toBeVisible();
 const mic=await page.evaluate(()=>{
  const doc=document as Document & {permissionsPolicy?:{allowsFeature:(name:string)=>boolean};featurePolicy?:{allowsFeature:(name:string)=>boolean}};
  const policy=doc.permissionsPolicy??doc.featurePolicy;
  return {allowed:policy?.allowsFeature('microphone')??null,available:!!navigator.mediaDevices?.getUserMedia};
 });
 expect(mic.available).toBe(true);
 // Chromium exposes the effective document permission policy.
 expect(mic.allowed).toBe(true);
 const api=await request.get('/studio/api/v1/health');
 expect(api.status()).toBe(200);
 expect(api.headers()['content-security-policy']).toContain("default-src 'none'");
 expect(api.headers()['permissions-policy']).toContain('microphone=()');
 const root=resolve(import.meta.dirname,'../../..').replace(/\\/g,'/');
 // Existing files must be denied, not returned via an HTML fallback.
 for(const target of ['requirements.txt','.git/config','.env.example']){
  expect(existsSync(resolve(root,target)),target+' fixture exists').toBe(true);
  const r=await request.get('/@fs/'+root+'/'+target);
  expect(r.status(),target).toBe(403);
 }
 // An absent .env may resolve to Vite's SPA fallback. Accept that only
 // when the response is exactly the same HTML shell as the root document.
 const envResponse=await request.get('/@fs/'+root+'/.env');
 if(existsSync(resolve(root,'.env'))){
  expect(envResponse.status(),'.env exists and must be denied').toBe(403);
 }else if(envResponse.status()===200){
  expect(envResponse.headers()['content-type']).toContain('text/html');
  const shell=await request.get('/');
  expect(shell.status()).toBe(200);
  expect(await envResponse.text()).toBe(await shell.text());
 }else{
  expect([403,404],'.env absent').toContain(envResponse.status());
 }
 // The recording regression also fetches its blob URL; assert the
 // document policy independently and exercise a real local blob fetch.
 expect(headers['content-security-policy']).toContain("connect-src 'self' ws://localhost:5173 ws://127.0.0.1:5173 blob:");
 const blobText=await page.evaluate(async()=>{
  const url=URL.createObjectURL(new Blob(['synthetic F16'],{type:'text/plain'}));
  try{return await (await fetch(url)).text()}finally{URL.revokeObjectURL(url)}
 });
 expect(blobText).toBe('synthetic F16');
 await info.attach('f16-document-policy.json',{body:JSON.stringify({headers,mic},null,2),contentType:'application/json'});
});
