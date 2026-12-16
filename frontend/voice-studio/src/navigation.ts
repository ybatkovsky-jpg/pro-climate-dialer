import type { Role } from './api';
export type Section = 'home'|'scenarios'|'campaigns'|'recording'|'simulation'|'history'|'experience'|'proposals'|'lab'|'knowledge'|'finance'|'crm'|'settings';
export const roleNames: Record<Role,string> = {owner:'Владелец',admin:'Администратор',manager:'Менеджер',dictor:'Диктор'};
const all: Role[] = ['owner','admin','manager','dictor'];
const operations: Role[] = ['owner','admin','manager'];
const leaders: Role[] = ['owner','admin'];
export const nav: {id:Section;label:string;mark:string;roles:Role[];stage?:string}[] = [
 {id:'home',label:'Рабочий стол',mark:'⌂',roles:all},
 {id:'scenarios',label:'Сценарии',mark:'▤',roles:all},
 {id:'recording',label:'Студия записи',mark:'◉',roles:['owner','admin','dictor'],stage:'F07–F08'},
 {id:'simulation',label:'Симулятор',mark:'▷',roles:leaders,stage:'F10'},
 {id:'campaigns',label:'Кампании',mark:'▣',roles:operations,stage:'F11'},
 {id:'history',label:'История звонков',mark:'◷',roles:operations,stage:'F13'},
 {id:'experience',label:'База опыта',mark:'▧',roles:operations,stage:'F13'},
 {id:'lab',label:'Эксперименты',mark:'◇',roles:operations,stage:'F12'},
 {id:'proposals',label:'Предложения',mark:'↗',roles:operations,stage:'F14'},
 {id:'knowledge',label:'База знаний',mark:'▥',roles:operations,stage:'F06'},
 {id:'finance',label:'Финансы',mark:'₽',roles:operations,stage:'F15'},
 {id:'crm',label:'Интеграции с системой учёта',mark:'↔',roles:operations,stage:'F15'},
 {id:'settings',label:'Настройки',mark:'⚙',roles:leaders,stage:'Последующие этапы'},
];
export function canEdit(role:Role) { return operations.includes(role); }
