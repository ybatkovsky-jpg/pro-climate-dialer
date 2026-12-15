export type Corpus='sales'|'company';
export type Kind='research'|'expert'|'hypothesis'|'fact';
export type Category='methodology'|'product'|'price_terms'|'geography'|'warranty'|'lead_time'|'restriction'|'faq'|'responsibility';
export type Evidence='unverified'|'hypothesis'|'expert_opinion'|'observational'|'controlled'|'internal_document';
export type Review='draft'|'submitted'|'approved';
export interface KnowledgeCard {corpus:Corpus;kind:Kind;category:Category;title:string;statement:string;source:{title:string;url:string;year:number|null};method:string;audience:string;evidence:Evidence;applicability:string;limitations:string;checked_on:string;owner_id:string;own_result:string}
export interface KnowledgeVersion {id:string;org_id:string;item_id:string;version:number;draft_revision:number;digest:string;card:KnowledgeCard;status:'submitted'|'approved';approval:{actor_id:string;approved_at:number;digest:string}|null}
export interface KnowledgeItem {id:string;org_id:string;revision:number;digest:string;card:KnowledgeCard;status:Review;current_version:KnowledgeVersion|null}
export const corpora:Record<Corpus,string>={sales:'Технологии продаж',company:'Корпоративные факты'};
export const kinds:Record<Kind,string>={research:'Исследование',expert:'Экспертная оценка',hypothesis:'Гипотеза',fact:'Факт компании'};
export const categories:Record<Category,string>={methodology:'Методика',product:'Продукт',price_terms:'Цены и условия',geography:'География',warranty:'Гарантии',lead_time:'Сроки',restriction:'Ограничения',faq:'FAQ',responsibility:'Ответственные'};
export const evidences:Record<Evidence,string>={unverified:'Не проверено',hypothesis:'Гипотеза',expert_opinion:'Экспертная оценка',observational:'Наблюдательное исследование',controlled:'Контролируемое исследование',internal_document:'Внутренний документ'};
export const reviews:Record<Review,string>={draft:'Черновик',submitted:'На проверке',approved:'Утверждено'};
export const fields:Record<string,string>={statement:'Содержание',method:'Метод',audience:'Аудитория',applicability:'Применимость',limitations:'Ограничения',checked_on:'Дата проверки',source:'Название и год источника',source_year:'Год источника',evidence:'Уровень доказательности'};
export function newCard(owner:string):KnowledgeCard{return {corpus:'sales',kind:'research',category:'methodology',title:'',statement:'',source:{title:'',url:'',year:null},method:'',audience:'',evidence:'unverified',applicability:'',limitations:'',checked_on:'',owner_id:owner,own_result:''}}
