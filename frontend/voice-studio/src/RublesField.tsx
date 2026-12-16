import {useEffect,useRef} from 'react';
import {formatRubles,parseRubles} from './money';

type Props={label:string;value:string;onChange:(value:string)=>void;min?:number;max:number;required?:boolean};
export function RublesField({label,value,onChange,min=0,max,required=false}:Props){
 const input=useRef<HTMLInputElement>(null);
 function validation(text:string):string{
  if(!required&&text.trim()==='')return '';
  try{parseRubles(text,min,max);return ''}catch(e){return e instanceof Error?e.message:'Проверьте сумму.'}
 }
 useEffect(()=>{input.current?.setCustomValidity(validation(value))},[value,min,max,required]);
 return <label className="field">{label}<input ref={input} aria-label={label} type="text" inputMode="decimal" required={required}
  value={value} onChange={e=>{e.currentTarget.setCustomValidity(validation(e.currentTarget.value));onChange(e.currentTarget.value)}}
  onBlur={()=>{if(!validation(value)){const normalized=value.trim()===''?'':formatRubles(parseRubles(value,min,max));if(normalized!==value)onChange(normalized)}}}/></label>
}
