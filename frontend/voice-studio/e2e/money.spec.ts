import {test,expect} from '@playwright/test';
import {CAMPAIGN_BUDGET_MAX,CONTACT_COST_MAX,CRM_AMOUNT_MAX,parseRubles,parseOptionalRubles,formatRubles,formatMoney,parseFinanceJson,displayMoneyJson} from '../src/money';

test('rubles: exact integer round trip, Russian presentation and signed report values',()=>{
 for(const amount of [0,1,10,100001,999999,1000000,1234567,12345678901234,CAMPAIGN_BUDGET_MAX,Number.MAX_SAFE_INTEGER]){
  expect(parseRubles(formatRubles(amount))).toBe(amount);
 }
 expect(formatMoney(1)).toBe('0,000001 ₽');
 expect(formatMoney(1000000)).toBe('1 ₽');
 expect(formatMoney(1234567890).replace(/\s/g,' ')).toBe('1 234,56789 ₽');
 expect(formatMoney(-100001)).toBe('-0,100001 ₽');
 expect(formatMoney(0)).toBe('0 ₽');
 expect(formatMoney(null)).toBe('Нет данных');
 expect(parseRubles('1 234,567891')).toBe(1234567891);
 expect(parseRubles('1.234567')).toBe(1234567);
 expect(parseRubles('100000000',1,CAMPAIGN_BUDGET_MAX)).toBe(CAMPAIGN_BUDGET_MAX);
 expect(parseRubles('1000000',1,CONTACT_COST_MAX)).toBe(CONTACT_COST_MAX);
});
test('rubles: reject invalid or out-of-range values and preserve unknown versus zero',()=>{
 for(const text of ['','-1','1e2','1,0000001','1.2.3','1,','1 2','1,2.3','NaN','Infinity','9007199254,740992'])
  expect(()=>parseRubles(text)).toThrow();
 expect(()=>parseRubles('0',1,CAMPAIGN_BUDGET_MAX)).toThrow();
 expect(()=>parseRubles('100000000,000001',1,CAMPAIGN_BUDGET_MAX)).toThrow();
 expect(()=>parseRubles('1000000,000001',1,CONTACT_COST_MAX)).toThrow();
 expect(()=>parseOptionalRubles('100000000,000001',CRM_AMOUNT_MAX)).toThrow();
 expect(parseOptionalRubles('')).toBeNull();
 expect(parseOptionalRubles('0')).toBe(0);
});
test('rubles: exact large aggregates and readback projection do not mutate API data',()=>{
 const report=parseFinanceJson('{"total":{"revenue_micro_rub":9007199254740993,"margin_micro_rub":-9007199254740993,"actual_cash_received_micro_rub":null,"confirmed_outcomes":12}}') as {total:{revenue_micro_rub:bigint;margin_micro_rub:bigint;actual_cash_received_micro_rub:null;confirmed_outcomes:number}};
 expect(report.total.revenue_micro_rub).toBe(9007199254740993n);
 expect(formatMoney(report.total.revenue_micro_rub).replace(/\s/g,' ')).toBe('9 007 199 254,740993 ₽');
 expect(formatMoney(report.total.margin_micro_rub).replace(/\s/g,' ')).toBe('-9 007 199 254,740993 ₽');
 expect(report.total.actual_cash_received_micro_rub).toBeNull();
 expect(report.total.confirmed_outcomes).toBe(12);
 const raw={fields:{amount_micro_rub:12345678},items:[{amount_micro_rub:null}],found:true};
 expect(displayMoneyJson(raw)).toEqual({fields:{amount_rub:'12,345678 ₽'},items:[{amount_rub:null}],found:true});
 expect(raw.fields.amount_micro_rub).toBe(12345678);
});
