import {createContext,useContext} from 'react';
import {maskEmail} from './data';
export const PrivacyContext=createContext(false);
// Visible email text. With privacy on only the masked form is in the page, and it is blurred; text without an '@' (an alias) is left alone.
export function Email({value}:{value:string}){
 const hide=useContext(PrivacyContext);
 return hide&&value.includes('@')?<span className="email-blur">{maskEmail(value)}</span>:<>{value}</>;
}
