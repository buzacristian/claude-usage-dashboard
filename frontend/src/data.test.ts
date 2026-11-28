import {describe,it,expect} from 'vitest';
import {accountState,readingDelay,selectedDays,periodDays,activityRows,hoursOf,usageByAccount,UNLINKED,total,usage,aggregateModels,modelTimeline,maskEmail,maskText,peakRow,dayLabel,hourLabel,poolHeadroom,historySource,NO_COST,type Account,type Activity} from './data';
const account=(changes:Partial<Account>={}):Account=>({number:1,email:'test@example.com',active:false,usageStatus:'ok',...changes});
describe('account availability',()=>{
 it('never labels an exhausted five-hour account available',()=>expect(accountState(account({usage:{fiveHour:{pct:100},sevenDay:{pct:60}}})).label).toBe('Session limit'));
 it('honors the weekly limit even with an unused five-hour window',()=>expect(accountState(account({usage:{fiveHour:{pct:0},sevenDay:{pct:100}}})).label).toBe('Weekly limit'));
 it('distinguishes missing readings from known zero usage',()=>{expect(accountState(account()).label).toBe('Usage unavailable');expect(accountState(account({usage:{fiveHour:{pct:0}}})).label).toBe('Available');});
 it('reports an active usable login',()=>expect(accountState(account({active:true,usage:{sevenDay:{pct:2}}})).label).toBe('Active'));
 it('reports a paused account',()=>expect(accountState(account({disabled:true})).label).toBe('Rotation paused'));
 it('reports expired logins without losing their last reading',()=>{const row=account({usageStatus:'relogin_required',lastGoodUsage:{sevenDay:{pct:35}}});expect(accountState(row).label).toBe('Sign-in needed');expect(usage(row).sevenDay?.pct).toBe(35);});
 it('warns before the configured switch point is exceeded',()=>expect(accountState(account({usage:{fiveHour:{pct:90}}})).label).toBe('Near limit'));
});
describe('local activity coverage',()=>{
 it('keeps unrecorded days unknown instead of inventing zero usage',()=>{const days=selectedDays([{date:'2026-11-02',totalTokens:45}],3,new Date('2026-11-03T12:00:00'));expect(days).toHaveLength(3);expect(days[0].totalTokens).toBeUndefined();expect(days[1].totalTokens).toBe(45);expect(total(days,'totalTokens')).toBe(45);});
 it('does not include out-of-period activity',()=>{const days=selectedDays([{date:'2026-10-01',totalTokens:1000},{date:'2026-11-03',totalTokens:50}],7,new Date('2026-11-03T12:00:00'));expect(total(days,'totalTokens')).toBe(50);});
});

describe('model reporting',()=>{
 it('combines daily entries, sorts by usage and counts unique active dates',()=>{
  const days=[{date:'2026-11-01',modelBreakdowns:[{modelName:'a',totalTokens:10,cost:1},{modelName:'a',totalTokens:20},{modelName:'b',totalTokens:5,cost:2}]},{date:'2026-11-02',modelBreakdowns:[{modelName:'a',totalTokens:0},{modelName:'b',totalTokens:45,cost:3}]}];
  const rows=aggregateModels(days);expect(rows.map(m=>m.name)).toEqual(['b','a']);expect(rows[0]).toEqual({name:'b',tokens:50,cost:5,activeDays:2,share:62.5});expect(rows[1].activeDays).toBe(1);
 });
 it('preserves missing model readings and combines repeated model entries in the timeline',()=>{
  expect(modelTimeline([{date:'2026-11-01'},{date:'2026-11-02',modelBreakdowns:[{modelName:'a',totalTokens:4},{modelName:'a',totalTokens:6}]}])).toEqual([{date:'2026-11-01',tokens:{}},{date:'2026-11-02',tokens:{a:10}}]);
  expect(aggregateModels([])).toEqual([]);
 });
});

describe('delayed quota readings',()=>{
 const now=new Date('2026-11-03T17:20:00Z').getTime();
 it('flags an old reading and explains a rate-limited check',()=>{const row=account({active:true,usage:{fiveHour:{pct:0}},usageFetchedAt:'2026-11-03T15:29:42Z',usageCheckError:'http-429',usageCheckRetryAt:'2026-11-03T18:09:50Z'});expect(readingDelay(row,now)?.reason).toMatch(/rate-limiting/);expect(accountState(row,now).label).toBe('Reading delayed');});
 it('keeps a fresh reading as is',()=>expect(readingDelay(account({usageFetchedAt:'2026-11-03T17:15:00Z',usageCheckError:'http-429'}),now)).toBeNull());
 it('still reports a known limit before a delayed reading',()=>expect(accountState(account({usage:{sevenDay:{pct:100}},usageFetchedAt:'2026-11-03T10:00:00Z'}),now).label).toBe('Weekly limit'));
});
describe('today and yesterday',()=>{
 const daily=[{date:'2026-11-02',totalTokens:7},{date:'2026-11-03',totalTokens:5}],now=new Date('2026-11-03T12:00:00');
 it('selects only the requested day',()=>{expect(periodDays(daily,'today',now).map(d=>d.totalTokens)).toEqual([5]);expect(periodDays(daily,'yesterday',now).map(d=>d.totalTokens)).toEqual([7]);});
});
describe('per-account activity',()=>{
 const at=(h:number)=>new Date(2026,10,3,h).getTime()/1000;
 const activity:Activity={days:31,buckets:[[at(9),'org-a','claude-opus-5-5',1,9,0,0],[at(9),null,'claude-opus-5-5',3,27,0,0],[at(14),'org-b','claude-sonnet-5-5',0,5,0,5]]};
 const cost=[{date:'2026-11-03',modelBreakdowns:[{modelName:'claude-opus-5-5',totalTokens:40,cost:8},{modelName:'claude-sonnet-5-5',totalTokens:10,cost:1}]}];
 it('filters by account and splits the estimate by token share',()=>{const [day]=activityRows(activity,'org-a',cost);expect(day.totalTokens).toBe(10);expect(day.totalCost).toBeCloseTo(2);});
 it('keeps unlinked sessions separate',()=>expect(activityRows(activity,UNLINKED,cost)[0].totalTokens).toBe(30));
 it('builds 24 local hours for one day',()=>{const hours=hoursOf(activityRows(activity,'all',cost,true),'2026-11-03');expect(hours).toHaveLength(24);expect(hours[9].totalTokens).toBe(40);expect(hours[10].totalTokens).toBeUndefined();});
 it('lists every account with shares that add up',()=>{const rows=usageByAccount(activity,[account({organizationUuid:'org-a',alias:'a'}),account({number:2,organizationUuid:'org-b'}),account({number:3,organizationUuid:'org-c'})],'today',cost,new Date(2026,10,3,18));expect(rows.map(r=>[r.id,r.tokens])).toEqual([['org-a',10],['org-b',10],['org-c',0],[UNLINKED,30]]);expect(rows.reduce((s,r)=>s+r.share,0)).toBeCloseTo(100);expect(rows[0].cost).toBeCloseTo(2);});
});
describe('email privacy',()=>{
 it('keeps the first letter and the domain',()=>expect(maskEmail('claude@fluks.md')).toBe('c•••@fluks.md'));
 it('leaves text without an email alone',()=>{expect(maskEmail('work')).toBe('work');expect(maskEmail('')).toBe('');});
 it('handles one-letter and empty local parts',()=>{expect(maskEmail('a@x.io')).toBe('a•••@x.io');expect(maskEmail('@x.io')).toBe('•••@x.io');});
 it('masks emails inside messages',()=>expect(maskText('Saved claude3@fluks.md and a.b+c@mail.example.com now, not 5 @home')).toBe('Saved c•••@fluks.md and a•••@mail.example.com now, not 5 @home'));
});
describe('peak day and hour',()=>{
 it('picks the row with the most tokens',()=>expect(peakRow([{date:'2026-11-01',totalTokens:5},{date:'2026-11-02',totalTokens:9},{date:'2026-11-03'}])?.date).toBe('2026-11-02'));
 it('keeps the earliest of equal rows',()=>expect(peakRow([{date:'a',totalTokens:9},{date:'b',totalTokens:9}])?.date).toBe('a'));
 it('is null without recorded activity',()=>{expect(peakRow([])).toBeNull();expect(peakRow([{date:'a'},{date:'b',totalTokens:0}])).toBeNull();});
 it('labels days and hours',()=>{expect(dayLabel('2026-11-18')).toBe('Wed 18 Nov');expect(hourLabel('2026-11-18T14')).toBe('14:00–15:00');expect(hourLabel('2026-11-18T23')).toBe('23:00–24:00');});
});
describe('pool headroom',()=>{
 const now=new Date('2026-11-03T17:20:00Z').getTime(),fresh='2026-11-03T17:15:00Z';
 const week=(pct:number|null,resetsAt?:string)=>({usage:{sevenDay:{pct,resetsAt}},usageFetchedAt:fresh});
 it('adds the weekly quota left of each account',()=>{const h=poolHeadroom([account(week(30,'2026-11-05T00:00:00Z')),account({number:2,...week(60,'2026-11-04T00:00:00Z')}),account({number:3,...week(100)})],now);expect(h.accounts).toBeCloseTo(1.1);expect(h.nextReset).toBe('2026-11-04T00:00:00Z');expect(h.delayed).toBe(false);});
 it('skips paused accounts, past resets and accounts without a reading',()=>{const h=poolHeadroom([account({disabled:true,...week(0)}),account({number:2,...week(null)}),account({number:3,...week(50,'2026-11-01T00:00:00Z')}),account({number:4})],now);expect(h.accounts).toBeCloseTo(0.5);expect(h.nextReset).toBeUndefined();});
 it('flags delayed readings instead of presenting them as current',()=>expect(poolHeadroom([account({usage:{sevenDay:{pct:10}},usageFetchedAt:'2026-11-03T10:00:00Z'})],now)).toMatchObject({accounts:0.9,delayed:true}));
 it('has no value without any reading',()=>expect(poolHeadroom([account(),account({number:2,disabled:true,...week(5)})],now)).toEqual({accounts:null,nextReset:undefined,delayed:false}));
 it('clamps readings outside 0-100',()=>expect(poolHeadroom([account(week(120)),account({number:2,...week(-5)})],now).accounts).toBe(1));
});
import {bytes,duration,sortChats,chatBadges,type Chat} from './data';
const chat=(changes:Partial<Chat>={}):Chat=>({pid:1,sessionId:'local_a',cliSessionId:'c',title:'Chat',archived:false,rssBytes:100*1024**2,treeRssBytes:120*1024**2,cpu:0,uptimeSeconds:60,startedAt:'2026-11-10T07:00:00Z',crons:[],keptAlive:false,hasWorkers:false,reasons:[],workers:{count:0,busy:0,names:[]},evictions:{today:0,last:null},stoppable:true,...changes});
describe('chats view',()=>{
 it('lists kept-alive chats first, then by memory',()=>expect(sortChats([chat({pid:1,rssBytes:900}),chat({pid:2,rssBytes:100,keptAlive:true}),chat({pid:3,rssBytes:500})]).map(c=>c.pid)).toEqual([2,1,3]));
 it('formats memory and uptime',()=>{expect(bytes(258*1024**2)).toBe('258 MB');expect(bytes(2.5*1024**3)).toBe('2.5 GB');expect(duration(6*86400+12*3600+5)).toBe('6d 12h');expect(duration(5400)).toBe('1h 30m');});
 it('labels why a chat stays alive',()=>{const labels=chatBadges(chat({keptAlive:true,archived:true,reasons:['Scheduled job c1 (confirmed x)'],crons:[{id:'c1',confirmedAt:'2026-11-10T07:00:00Z',protectsUntil:'2026-11-13T07:00:00Z',protects:true}],workers:{count:2,busy:1,names:['a','b']}})).map(b=>b.label);expect(labels).toEqual(['Keep-alive','Cron job','Has workers 2','Archived']);});
 it('warns that workers alone do not protect a chat',()=>expect(chatBadges(chat({workers:{count:1,busy:0,names:['a']}}))[0].tip).toMatch(/may still stop/));
});
import {stopStep,STOP_IDLE,type StopState,type StopEvent} from './stopFlow';
describe('stop dialog',()=>{
 const run=(events:StopEvent[])=>{let state:StopState=STOP_IDLE;const sent:number[]=[];for(const e of events){const next=stopStep(state,e);state=next.state;if(next.send)sent.push(next.send.pid);}return {state,sent};};
 it('pressing Stop only opens the dialog',()=>{const {state,sent}=run([{type:'ask',chat:chat({pid:7})}]);expect(state.asking?.pid).toBe(7);expect(sent).toEqual([]);});
 it('cancel sends nothing',()=>expect(run([{type:'ask',chat:chat({pid:7})},{type:'cancel'}])).toEqual({state:STOP_IDLE,sent:[]}));
 it('the request goes out on confirm, once, even on a double click',()=>{const {state,sent}=run([{type:'ask',chat:chat({pid:7})},{type:'confirm'},{type:'confirm'},{type:'cancel'},{type:'ask',chat:chat({pid:8})},{type:'confirm'}]);expect(sent).toEqual([7]);expect(state.sending).toBe(true);expect(state.asking?.pid).toBe(7);});
 it('a confirm without an open dialog sends nothing',()=>expect(run([{type:'confirm'}]).sent).toEqual([]));
 it('the dialog closes when the request finishes',()=>expect(run([{type:'ask',chat:chat()},{type:'confirm'},{type:'done'}]).state).toEqual(STOP_IDLE));
});
describe('Windows history source (no CodexBar)',()=>{
 const activity:Activity={days:31,buckets:[[new Date('2026-11-03T10:00:00').getTime()/1000,'org-a','claude-opus-5-5',1,2,3,4],[new Date('2026-11-03T11:00:00').getTime()/1000,null,'claude-opus-5-5',10,0,0,0]]};
 const cost=[{date:'2026-11-03',totalTokens:999,totalCost:5}];
 it('keeps CodexBar totals for All accounts on the Mac',()=>expect(historySource('all',cost,activity)).toBe(cost));
 it('builds All accounts from every local session on Windows, without a cost',()=>{const rows=historySource('all',undefined,activity,true)!;expect(rows).toHaveLength(1);expect(rows[0].totalTokens).toBe(20);expect(rows[0].totalCost).toBeUndefined();});
 it('still filters one account from the scan',()=>expect(historySource('org-a',undefined,activity,true)![0].totalTokens).toBe(10));
 it('labels the missing cost plainly',()=>expect(NO_COST).toBe('Not available on this laptop'));
});
