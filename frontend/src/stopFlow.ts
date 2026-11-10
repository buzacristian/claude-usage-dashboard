import type {Chat} from './data';
// The Stop dialog as a small state machine: pressing Stop only asks; a request goes out only on confirm,
// and only once while it is in flight (the component keeps this state in a ref, so a double click is ignored).
export type StopState={asking:Chat|null;sending:boolean};
export type StopEvent={type:'ask';chat:Chat}|{type:'cancel'}|{type:'confirm'}|{type:'done'};
export const STOP_IDLE:StopState={asking:null,sending:false};
export function stopStep(state:StopState,event:StopEvent):{state:StopState;send?:Chat}{
 switch(event.type){
  case 'ask':return state.sending?{state}:{state:{asking:event.chat,sending:false}};
  case 'cancel':return state.sending?{state}:{state:STOP_IDLE};
  case 'confirm':return state.sending||!state.asking?{state}:{state:{asking:state.asking,sending:true},send:state.asking};
  case 'done':return {state:STOP_IDLE};
 }
}
