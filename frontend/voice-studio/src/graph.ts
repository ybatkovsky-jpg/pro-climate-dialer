// The server graph v1 is the only persisted format. Layout is editor-local.
export type Outcome='completed'|'declined'|'do_not_contact_requested'|'needs_review'|'technical_failure'|'unsafe';
export type NodeType='say'|'ask'|'end';
export type Route={intent:string;target:string};
export type Capture={field:string;type:'text'|'number'|'boolean'};
export type Node={id:string;type:'say';utterance_id:string;next:string}
 | {id:string;type:'ask';utterance_id:string;routes:Route[];fallback:string;captures:Capture[]}
 | {id:string;type:'end';utterance_id:string|null;outcome:Outcome};
export type GlobalKey='opt_out'|'refusal'|'unsafe';
export interface Graph {schema_version:1;scenario_id:string;revision:number;entry:string|null;voice_profile_id:string|null;
 limits:{max_turns:number;max_duration_s:number;max_node_visits:number};nodes:Node[];
 global_routes:Record<GlobalKey,string|null>;utterances:{id:string;text:string;locale:'ru-RU'}[]}
export interface Draft {id:string;org_id:string;name:string;revision:number;graph_digest:string;graph:Graph}
export interface Version {id:string;org_id:string;scenario_id:string;version:number;draft_revision:number;graph_digest:string;text_digest:string;state:'draft'|'text_approved'}
export interface Profile {id:string;org_id:string;label:string;consent_state:string;version:number}
export interface Issue {code:string;node_id?:string}
export const UNSET='__unset__';
export const kinds:Record<NodeType,string>={say:'Реплика',ask:'Вопрос',end:'Завершение'};
export const outcomes:Record<Outcome,string>={completed:'Завершено',declined:'Отказ',do_not_contact_requested:'Запрет контакта',needs_review:'Нужен специалист',technical_failure:'Технический сбой',unsafe:'Небезопасная ситуация'};
export const globals:Record<GlobalKey,string>={opt_out:'Запрет контакта',refusal:'Отказ клиента',unsafe:'Небезопасная ситуация'};
export const issues:Record<string,string>={duplicate_utterance:'Повтор ID текстовки',duplicate_node:'Повтор ID блока',invalid_entry:'Выберите начальный блок',missing_voice_profile:'Назначьте голосовой профиль',invalid_global_opt_out:'Назначьте завершение для запрета контакта',invalid_global_refusal:'Назначьте завершение для отказа',invalid_global_unsafe:'Назначьте завершение для небезопасной ситуации',missing_utterance:'Добавьте текст реплики',invalid_intent_routes:'Добавьте уникальные намерения',overrides_global_event:'Нельзя переопределять глобальное событие',duplicate_capture:'Повтор поля сбора данных',unknown_target:'Укажите существующий адресат',too_many_edges:'Превышен лимит переходов',unreachable_node:'Блок недостижим',nonterminating_default:'Основной путь не завершается'};
export function signature(g:Graph){return JSON.stringify({...g,revision:0})}
export function textFor(g:Graph,n:Node){return g.utterances.find(u=>u.id===n.utterance_id)?.text??''}
export function edges(g:Graph){return g.nodes.flatMap(n=>n.type==='say'?[{from:n.id,to:n.next,label:'Далее'}]:n.type==='ask'?[...n.routes.map(r=>({from:n.id,to:r.target,label:r.intent})),{from:n.id,to:n.fallback,label:'Иначе'}]:[])}
