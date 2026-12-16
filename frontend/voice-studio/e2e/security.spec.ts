import {test,expect} from '@playwright/test';
import {resolve} from 'node:path';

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
 for(const target of ['requirements.txt','.git/config','.env']){
  const r=await request.get('/@fs/'+root+'/'+target);
  expect([403,404],target).toContain(r.status());
 }
 await info.attach('f16-document-policy.json',{body:JSON.stringify({headers,mic},null,2),contentType:'application/json'});
});
