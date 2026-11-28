export type WindowUsage = {pct:number|null;resetsAt?:string;name?:string};
export type Account = {number:number;email:string;alias?:string;organizationUuid?:string;active:boolean;disabled?:boolean;planRole?:'max'|'ultra';usageStatus?:string;usageFetchedAt?:string;lastGoodFetchedAt?:string;usage?:{fiveHour?:WindowUsage;sevenDay?:WindowUsage;scoped?:WindowUsage[]};lastGoodUsage?:Account['usage'];usageCheckError?:string;usageCheckRetryAt?:string};
export type Daily = {date:string;totalTokens?:number;inputTokens?:number;outputTokens?:number;cacheReadTokens?:number;cacheCreationTokens?:number;totalCost?:number;modelBreakdowns?:{modelName:string;totalTokens:number;cost?:number}[]};
export type SwitchEvent = {event:string;ts?:string;stamp?:string;from?:{email?:string;number?:number};to?:{email?:string;number?:number};reason?:string};
export type ActivityBucket = [hour:number,organization:string|null,model:string,input:number,output:number,cacheWrite:number,cacheRead:number];
export type Activity = {scannedAt?:string;days:number;buckets:ActivityBucket[]};
export type Period = 'today'|'yesterday'|'7'|'14'|'30';
export type Dashboard = {platform?:string;management:{accounts:Account[];error?:string};cost?:{daily:Daily[]};activity?:Activity|null;errors:Record<string,string>;updatedAt?:string;refreshing:boolean;csrf:string;uiVersion:string;actionBusy:boolean;login:{status:string;message:string;url?:string};events:SwitchEvent[];samples:{timestamp:number;account:string;label:string;weekly?:number}[]};
export const COLORS=['#c3bed5','#8c87a3','#73958a','#aa817b','#6c7583'];
export const MIX=[['cacheReadTokens','Cache reads'],['cacheCreationTokens','Cache writes'],['outputTokens','Output'],['inputTokens','New input']] as const;
export const fmt=(value?:number|null)=>value==null?'—':new Intl.NumberFormat('en',{notation:'compact',maximumFractionDigits:2}).format(value);
export const money=(value?:number|null)=>value==null?'—':new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:2}).format(value);
export const percent=(value?:number|null)=>value==null?'—':`${Number(value.toFixed(1))}%`;
export const exact=(value?:number)=>value==null?'—':new Intl.NumberFormat('en').format(Math.round(value));
export const age=(stamp?:string)=>{if(!stamp)return 'unavailable';const m=Math.max(0,Math.floor((Date.now()-new Date(stamp).getTime())/60000));return m<1?'just now':m<60?`${m}m ago`:`${Math.floor(m/60)}h ${m%60}m ago`;};
export const reset=(stamp?:string)=>{if(!stamp)return 'Reset time unavailable';const diff=new Date(stamp).getTime()-Date.now();if(diff<=0)return 'Waiting for a fresh reading';const h=Math.floor(diff/3600000),m=Math.floor(diff/60000)%60;return `Resets in ${h>=24?`${Math.floor(h/24)}d ${h%24}h`:`${h}h ${m}m`}`;};
export const dateTime=(stamp?:string)=>stamp?new Date(stamp).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'Time unavailable';
export const usage=(account:Account)=>account.usage||account.lastGoodUsage||{};
export const STALE_MINUTES=20;
// A reading older than this may hide recent use; say so instead of presenting it as current.
export function readingDelay(account:Account,now=Date.now()):{reason:string;retryAt?:string}|null{
 const fetched=account.usageFetchedAt||account.lastGoodFetchedAt;
 if(!fetched||now-new Date(fetched).getTime()<STALE_MINUTES*60000)return null;
 const reason=account.usageCheckError==='http-429'?'Claude is rate-limiting usage checks for this account':account.usageCheckError?`Usage check failed (${account.usageCheckError})`:'No fresh usage reading yet';
 return {reason,retryAt:account.usageCheckRetryAt||undefined};
}
export function accountState(account:Account,now=Date.now()):{label:string;color:'default'|'success'|'warning'|'danger'}{
 const u=usage(account);
 if(account.disabled)return {label:'Rotation paused',color:'default'};
 if((u.sevenDay?.pct??0)>=100)return {label:'Weekly limit',color:'warning'};
 if((u.fiveHour?.pct??0)>=100)return {label:'Session limit',color:'warning'};
 if(account.usageStatus&&account.usageStatus!=='ok')return {label:account.usageStatus==='relogin_required'?'Sign-in needed':'Usage unavailable',color:'danger'};
 if(!u.fiveHour&& !u.sevenDay)return {label:'Usage unavailable',color:'default'};
 if(readingDelay(account,now))return {label:'Reading delayed',color:'warning'};
 if((u.sevenDay?.pct??0)>=90||(u.fiveHour?.pct??0)>=90)return {label:'Near limit',color:'warning'};
 return {label:account.active?'Active':'Available',color:account.active?'success':'default'};
}
export const dayKey=(d:Date)=>`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
export function selectedDays(daily:Daily[]|undefined,range:number,now=new Date()):Daily[]{
 const map=new Map((daily||[]).map(d=>[d.date,d]));return Array.from({length:range},(_,i)=>{const d=new Date(now);d.setDate(d.getDate()-(range-i-1));const key=dayKey(d);return map.get(key)||{date:key};});
}
export function periodDays(daily:Daily[]|undefined,period:Period,now=new Date()):Daily[]{
 if(period!=='yesterday')return selectedDays(daily,period==='today'?1:Number(period),now);
 const d=new Date(now);d.setDate(d.getDate()-1);return selectedDays(daily,1,d);
}
export const total=(days:Daily[],key:keyof Daily)=>days.reduce((sum,d)=>sum+(typeof d[key]==='number'?d[key] as number:0),0);
export const modelName=(name:string)=>name.replace(/^claude-/,'').replace(/-(\d+)-(\d+)$/,' $1.$2').replace(/-/g,' ').replace(/^./,c=>c.toUpperCase());

export function aggregateModels(days:Daily[]) {
 const models=new Map<string,{name:string;tokens:number;cost:number;dates:Set<string>}>();
 for(const day of days)for(const m of day.modelBreakdowns||[]){
  const row=models.get(m.modelName)||{name:m.modelName,tokens:0,cost:0,dates:new Set<string>()};
  row.tokens+=m.totalTokens;row.cost+=m.cost||0;if(m.totalTokens>0)row.dates.add(day.date);models.set(m.modelName,row);
 }
 const all=[...models.values()].reduce((sum,m)=>sum+m.tokens,0);
 return [...models.values()].sort((a,b)=>b.tokens-a.tokens).map(m=>({name:m.name,tokens:m.tokens,cost:m.cost,activeDays:m.dates.size,share:all?100*m.tokens/all:0}));
}
export function modelTimeline(days:Daily[]) {
 return days.map(day=>{
  const tokens:Record<string,number>={};
  for(const model of day.modelBreakdowns||[])tokens[model.modelName]=(tokens[model.modelName]||0)+model.totalTokens;
  return {date:day.date,tokens};
 });
}

// Account filter values: 'all', an organization UUID, or 'unlinked' (sessions without a pool account).
export const UNLINKED='unlinked';
const owned=(organization:string|null,filter:string)=>filter==='all'||(filter===UNLINKED?!organization:organization===filter);
// Groups transcript buckets per local day (or hour) for one account filter. API equivalent splits
// CodexBar's per-day model estimate by token share, so account figures add up to the combined total.
export function activityRows(activity:Activity|null|undefined,filter:string,cost?:Daily[],hourly=false):Daily[]{
 const rows=new Map<string,Daily>(),whole=new Map<string,number>(),prices=new Map((cost||[]).map(d=>[d.date,d]));
 const buckets=activity?.buckets||[];
 for(const [hour,organization,model,input,output,write,read] of buckets){
  const date=dayKey(new Date(hour*1000)),tokens=input+output+write+read;
  whole.set(`${date}|${model}`,(whole.get(`${date}|${model}`)||0)+tokens);
  if(!owned(organization,filter))continue;
  const key=hourly?`${date}T${String(new Date(hour*1000).getHours()).padStart(2,'0')}`:date;
  const row=rows.get(key)||{date:key,inputTokens:0,outputTokens:0,cacheCreationTokens:0,cacheReadTokens:0,totalTokens:0,modelBreakdowns:[]};
  row.inputTokens!+=input;row.outputTokens!+=output;row.cacheCreationTokens!+=write;row.cacheReadTokens!+=read;row.totalTokens!+=tokens;
  const entry=row.modelBreakdowns!.find(m=>m.modelName===model);
  if(entry)entry.totalTokens+=tokens;else row.modelBreakdowns!.push({modelName:model,totalTokens:tokens});
  rows.set(key,row);
 }
 for(const row of rows.values()){
  const date=row.date.slice(0,10),source=prices.get(date);
  if(!source)continue;
  let sum=0,known=false;
  for(const m of row.modelBreakdowns!){
   const estimate=(source.modelBreakdowns||[]).filter(x=>x.modelName===m.modelName&&x.cost!=null).reduce((s,x)=>s+(x.cost||0),0),all=whole.get(`${date}|${m.modelName}`);
   if(estimate&&all){m.cost=estimate*m.totalTokens/all;sum+=m.cost;known=true;}
  }
  if(known)row.totalCost=sum;
 }
 return [...rows.values()];
}
// Windows has no CodexBar: there 'All accounts' also comes from the transcript scan, and no API equivalent is known.
export const NO_COST='Not available on this laptop';
export function historySource(owner:string,cost:Daily[]|undefined,activity:Activity|null|undefined,localOnly=false):Daily[]|undefined{
 return owner==='all'&&!localOnly?cost:activityRows(activity,owner,cost);
}
export function hoursOf(rows:Daily[],date:string):Daily[]{
 const map=new Map(rows.map(r=>[r.date,r]));
 return Array.from({length:24},(_,h)=>{const key=`${date}T${String(h).padStart(2,'0')}`;return map.get(key)||{date:key};});
}
export type AccountUsage={id:string;label:string;detail:string;tokens:number;output:number;cost?:number;share:number;models:{name:string;share:number}[]};
export function usageByAccount(activity:Activity|null|undefined,accounts:Account[],period:Period,cost?:Daily[],now=new Date()):AccountUsage[]{
 const ids=[...accounts.filter(a=>a.organizationUuid).map(a=>a.organizationUuid!),...new Set((activity?.buckets||[]).map(b=>b[1]).filter((o):o is string=>!!o&&!accounts.some(a=>a.organizationUuid===o))),UNLINKED];
 const rows=ids.map(id=>{
  const days=periodDays(activityRows(activity,id,cost),period,now),account=accounts.find(a=>a.organizationUuid===id);
  const models=aggregateModels(days),costed=days.some(d=>d.totalCost!=null);
  return {id,label:id===UNLINKED?'Not linked to a pool account':account?.alias||account?.email||'Removed account',detail:id===UNLINKED?'Claude Desktop and CLI use before the pool':account?account.email:id.slice(0,8),tokens:total(days,'totalTokens'),output:total(days,'outputTokens'),cost:costed?total(days,'totalCost'):undefined,share:0,models:models.map(m=>({name:m.name,share:m.share}))};
 });
 const all=rows.reduce((s,r)=>s+r.tokens,0);
 return rows.map(r=>({...r,share:all?100*r.tokens/all:0}));
}
export type ChatCron={id:string;confirmedAt:string;protectsUntil:string;protects:boolean};
export type Chat={pid:number;sessionId:string|null;cliSessionId:string|null;title:string;cwd?:string|null;model?:string|null;archived:boolean;status?:string|null;rssBytes:number;treeRssBytes:number;cpu:number;uptimeSeconds:number;startedAt:string;lastActivityAt?:string|null;crons:ChatCron[];keptAlive:boolean;hasWorkers:boolean;reasons:string[];workers:{count:number;busy:number;names:string[]};evictions:{today:number;last:string|null};stoppable:boolean};
export type ChatList={scannedAt:string;cap:number;errors:string[];chats:Chat[];totals:{chats:number;cap:number;rssBytes:number;treeRssBytes:number;keptAlive:number;evictionsToday:number}};
export const bytes=(value?:number|null)=>value==null?'—':value>=1024**3?`${(value/1024**3).toFixed(1)} GB`:`${Math.round(value/1024**2)} MB`;
export const duration=(seconds?:number|null)=>{if(seconds==null)return '—';const d=Math.floor(seconds/86400),h=Math.floor(seconds%86400/3600),m=Math.floor(seconds%3600/60);return d?`${d}d ${h}h`:h?`${h}h ${m}m`:`${m}m`;};
export function sortChats(chats:Chat[]):Chat[]{return [...chats].sort((a,b)=>Number(b.keptAlive)-Number(a.keptAlive)||b.rssBytes-a.rssBytes);}
export function chatBadges(chat:Chat):{label:string;color:'default'|'success'|'warning'|'danger'|'accent';tip:string}[]{
 const badges:{label:string;color:'default'|'success'|'warning'|'danger'|'accent';tip:string}[]=[];
 if(chat.keptAlive)badges.push({label:'Keep-alive',color:'success',tip:`Claude Desktop will not stop this chat to free memory or room while it holds a scheduled job (${chat.crons.filter(c=>c.protects).map(c=>c.id).join(', ')}).`});
 if(chat.crons.length)badges.push({label:chat.crons.length>1?`Cron jobs ${chat.crons.length}`:'Cron job',color:'default',tip:chat.crons.map(c=>`${c.id}: ${c.protects?`protects until ${dateTime(c.protectsUntil)}`:'older than 72 h, no longer protects'}`).join(' · ')});
 if(chat.workers.count)badges.push({label:`Has workers ${chat.workers.count}`,color:'accent',tip:`${chat.workers.busy} working now: ${chat.workers.names.join(', ')}${chat.keptAlive?'':'. No scheduled job yet, so the app may still stop this chat.'}`});
 if(chat.archived)badges.push({label:'Archived',color:'warning',tip:'Archived in Claude Desktop but its process still runs.'});
 return badges;
}
// Privacy: 'claude@fluks.md' -> 'c•••@fluks.md'. Text without an '@' is returned unchanged (aliases, slot numbers).
export const maskEmail=(value:string)=>{const at=value.lastIndexOf('@');return at<0?value:`${value.slice(0,Math.min(1,at))}•••${value.slice(at)}`;};
// Masks every email inside free text (server messages, errors).
export const maskText=(text:string)=>text.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g,maskEmail);
// Busiest row (daily or hourly) by total tokens; rows without recorded tokens never win, ties keep the earliest.
export function peakRow(rows:Daily[]):Daily|null{
 let best:Daily|null=null;
 for(const row of rows)if((row.totalTokens||0)>(best?.totalTokens||0))best=row;
 return best;
}
const WEEKDAYS=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'],MONTHS=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
// '2026-11-18' -> 'Tue 18 Nov'
export const dayLabel=(date:string)=>{const d=new Date(`${date.slice(0,10)}T12:00:00`);return `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;};
// '2026-11-18T14' -> '14:00–15:00'
export const hourLabel=(key:string)=>{const h=Number(key.slice(11,13)),pad=(n:number)=>`${String(n).padStart(2,'0')}:00`;return `${pad(h)}–${pad(h+1)}`;};
export type Headroom={accounts:number|null;nextReset?:string;delayed:boolean};
// Weekly quota left across accounts that are not paused, in whole accounts (2.3 = two and a bit accounts of weekly quota).
// Accounts with no weekly reading are skipped; delayed readings are flagged, not hidden.
export function poolHeadroom(accounts:Account[],now=Date.now()):Headroom{
 let left=0,counted=0,delayed=false,nextReset:string|undefined;
 for(const account of accounts){
  if(account.disabled)continue;
  const week=usage(account).sevenDay;
  if(week?.resetsAt&&new Date(week.resetsAt).getTime()>now&&(!nextReset||new Date(week.resetsAt)<new Date(nextReset)))nextReset=week.resetsAt;
  if(week?.pct==null)continue;
  left+=Math.max(0,Math.min(100,100-week.pct))/100;counted++;
  if(readingDelay(account,now))delayed=true;
 }
 return {accounts:counted?left:null,nextReset:counted?nextReset:undefined,delayed};
}
