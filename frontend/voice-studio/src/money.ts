// UI amounts are rubles; the API still accepts bounded integer monetary units.
const SCALE=1_000_000n;
const wholeFormat=new Intl.NumberFormat('ru-RU',{useGrouping:true,maximumFractionDigits:0});
export const CAMPAIGN_BUDGET_MAX=100_000_000_000_000;
export const CONTACT_COST_MAX=1_000_000_000_000;
export const CRM_AMOUNT_MAX=100_000_000_000_000;

export function parseRubles(text:string,min=0,max=Number.MAX_SAFE_INTEGER):number {
 const value=text.trim();
 // Russian comma (or decimal dot), optional space grouping, no exponent or rounding.
 const match=value.length<=64&&/^([0-9]+|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+)(?:[,.]([0-9]{1,6}))?$/.exec(value);
 if(!match)throw new RangeError('Введите сумму в рублях: не более 6 знаков после запятой.');
 const units=BigInt(match[1].replace(/[ \u00a0\u202f]/g,''))*SCALE+BigInt((match[2]??'').padEnd(6,'0'));
 if(units<BigInt(min)||units>BigInt(max)||units>BigInt(Number.MAX_SAFE_INTEGER))
  throw new RangeError('Допустимая сумма: от '+formatMoney(min)+' до '+formatMoney(max)+'.');
 return Number(units); // Exact conversion of a bounded integer, never a fractional float.
}
export function parseOptionalRubles(text:string,max=CRM_AMOUNT_MAX):number|null{
 return text.trim()===''?null:parseRubles(text,0,max);
}
export function formatRubles(value:number|bigint):string{
 if(typeof value==='number'&&!Number.isSafeInteger(value))throw new RangeError('Сумма вне точного диапазона.');
 const units=BigInt(value),abs=units<0n?-units:units;
 const fraction=(abs%SCALE).toString().padStart(6,'0').replace(/0+$/,'');
 return (units<0n?'-':'')+wholeFormat.format(abs/SCALE)+(fraction?','+fraction:'');
}
export function formatMoney(value:number|bigint|null|undefined):string{
 return value==null?'Нет данных':formatRubles(value)+' ₽';
}
// Aggregate report integers can exceed Number.MAX_SAFE_INTEGER. Use the original
// JSON numeric token (supported by the pinned Chromium/Node) before rounding.
export function parseFinanceJson(raw:string):unknown{
 return JSON.parse(raw,(key:string,value:unknown,context?:{source?:string})=>{
  if(!key.endsWith('_micro_rub')||value===null)return value;
  if(typeof value!=='number')throw new RangeError('Некорректная сумма в отчёте.');
  const source=context?.source;
  if(source!==undefined){
   if(!/^-?\d+$/.test(source))throw new RangeError('Некорректная сумма в отчёте.');
   return BigInt(source);
  }
  if(!Number.isSafeInteger(value))throw new RangeError('Сумма вне точного диапазона.');
  return BigInt(value);
 });
}
// Read-only projection for CRM readback. Never modify the API object or digest.
export function displayMoneyJson(value:unknown):unknown{
 if(Array.isArray(value))return value.map(displayMoneyJson);
 if(value!==null&&typeof value==='object')return Object.fromEntries(Object.entries(value).map(([key,v])=>
  key.endsWith('_micro_rub')&&(typeof v==='number'||typeof v==='bigint'||v===null)
   ?[key.replace(/_micro_rub$/,'_rub'),v===null?null:formatMoney(v)]
   :[key,displayMoneyJson(v)]));
 return value;
}
