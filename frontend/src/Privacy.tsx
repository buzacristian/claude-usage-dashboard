import {createContext,useContext} from 'react';
import {maskEmail} from './data';
export const PrivacyContext=createContext(false);
// Visible email text. With privacy on it is blurred and screen readers get the masked form; text without an '@' (an alias) is left alone.
export function Email({value}:{value:string}){
 const hide=useContext(PrivacyContext);
 return hide&&value.includes('@')?<span className="email-blur"><span aria-hidden="true">{value}</span><span className="sr-only">{maskEmail(value)}</span></span>:<>{value}</>;
}
