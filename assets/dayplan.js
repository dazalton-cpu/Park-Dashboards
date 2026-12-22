/* Day plan (Daz, 22 Dec): the best time to ride each of an attraction's 5 most popular rides between opening and closing.
   Every slot covers the walk, the forecast queue, the ride itself and some spare time, so slots can never overlap.
   Used by the park pages and "Your day"; the data comes from day_plan() in build.py. Times are minutes from midnight. */
(function(root){
'use strict';
const STEP=5,ONOFF=5,TOP=5,MAX=7,lastJoin=(c,now)=>now==null?c-30:c,up5=x=>Math.ceil(x/STEP-1e-9)*STEP,
  r5=x=>Math.round(x/5+1e-7)*5; // queues as visitors see them, in 5-minute steps like posted queues; same rounding as r5 in build.py
/* lastJoin: a plan for the whole day stops joining queues 30 min before closing, as some shut early. On the day itself any ride counts
   that they'd be off before the attraction closes (Daz, 22 Dec). stepFor: in the last 2 hours the plan works to the minute, since
   rounding every walk up to 5 minutes was enough to lose a ride. */
const stepFor=(c,now)=>now!=null&&c-now<=120?1:STEP;
const metres=(a,b)=>{if(!a||!b||a[0]==null||b[0]==null)return null;const r=x=>x*Math.PI/180,dl=r(b[0]-a[0]),dn=r(b[1]-a[1]);
  const h=Math.sin(dl/2)**2+Math.cos(r(a[0]))*Math.cos(r(b[0]))*Math.sin(dn/2)**2;return 2*6371000*Math.asin(Math.sqrt(h))*1.3;}; // paths aren't straight
const walkMin=(a,b)=>{const m=metres(a,b);return m==null?6:Math.max(1,Math.round(m/70));};
/* forecast queue on joining at minute t: hourly averages sit at half past and are joined by straight lines; null = not expected to be running */
function queueAt(r,t,now){
  const H=r._h||(r._h=Object.keys(r.h).map(Number).sort((a,b)=>a-b)),h=Math.floor(t/60);
  if(!H.length||h<H[0]||h>H[H.length-1]||r.x.includes(h))return null;
  let v,i=H.findIndex(k=>k*60+30>=t);
  if(i===0)v=r.h[H[0]];else if(i<0)v=r.h[H[H.length-1]];
  else{const a=H[i-1],b=H[i],f=(t-a*60-30)/((b-a)*60);v=r.h[a]+(r.h[b]-r.h[a])*f;}
  if(now!=null&&r.w!=null&&r.s==='open'&&t>=now){ // today's live queue counts fully now and fades out over two hours
    if(r._d==null){const f=queueAt({h:r.h,x:[]},now);r._d=f==null?0:r.w-f;}
    v+=r._d*Math.max(0,1-(t-now)/120);}
  return Math.max(0,v);}
/* Every order of the rides and every 5-minute start time is considered: most starred rides first, then most rides, then least time queuing. */
function solve(rides,o,c,start,now,from){ // from: not free before this minute (heading for another ride first)
  const N=rides.length;if(!N||c<=o)return [];
  const S=stepFor(c,now),up=x=>Math.ceil(x/S-1e-9)*S,t0=up(Math.max(o,now==null?o:now,from||0)),T=Math.floor((c-t0)/S)+1;if(T<2)return [];
  const slot=rides.map(r=>Array.from({length:T},(_,i)=>{const t=t0+i*S;if(t>lastJoin(c,now)||now!=null&&r.s==='down'&&t<now+60)return null; // queues often shut before the gates do
    const q=queueAt(r,t,now);if(q==null)return null;const wait=r5(q),end=t+wait+r.m+ONOFF,ready=end+Math.max(5,up5(wait*0.2));
    return (now==null?ready:end)>c?null:{q,wait,end,ready};}));
  const walk=(i,j)=>walkMin(i<0?start:rides[i].pos,rides[j].pos);
  const best=new Map();/* "mask,last" -> cheapest way to have finished by each time */
  const go=(mask,last,j,F)=>{const k=(mask|1<<j)+','+j;let G=best.get(k);if(!G)best.set(k,G=Array(T).fill(null));const wk=walk(last,j),ws=up(wk)/S;
    for(let i=ws;i<T;i++){const s=slot[j][i];if(!s)continue;const p=F?F[i-ws]:{cost:0};if(!p)continue;
      const cost=p.cost+s.q+0.3*wk+0.005*i*S;let e=Math.ceil((s.ready-t0)/S);if(e>=T){if(now==null)continue;e=T-1;} // on the day itself the last ride needs no spare time after it
      if(!G[e]||cost<G[e].cost)G[e]={cost,j,at:t0+i*S,walk:wk,from:last,prev:F?p:null,...{wait:s.wait,end:s.end,ready:s.ready}};}};
  for(let j=0;j<N;j++)go(0,-1,j,null);
  let win=null;
  for(let mask=1;mask<1<<N;mask++)for(let l=0;l<N;l++){const G=best.get(mask+','+l);if(!G)continue;
    for(let i=1;i<T;i++)if(G[i-1]&&(!G[i]||G[i-1].cost<=G[i].cost))G[i]=G[i-1];
    const f=G[T-1];if(f){let n=0;for(let j=0;j<N;j++)if(mask&1<<j)n+=rides[j].fav?100:1;if(!win||n>win.n||n===win.n&&f.cost<win.f.cost)win={n,f};}
    for(let j=0;j<N;j++)if(!(mask&1<<j))go(mask,l,j,G);}
  const out=[];for(let x=win&&win.f;x;x=x.prev)out.unshift({r:rides[x.j],at:x.at,walk:x.walk,from:x.from<0?null:rides[x.from].n,wait:x.wait,rideEnd:x.end,ready:x.ready});
  return out;}
/* the 5 most popular rides, plus any the visitor has starred; ridden rides are left out */
function pick(D,now,skip,fav){const ok=D.rides.filter(r=>!(skip&&skip(r.n))&&!(now!=null&&['allday','scheduled','done'].includes(r.s))),F=ok.filter(r=>fav&&fav(r.n)).slice(0,MAX);
  F.forEach(r=>r.fav=1);return F.concat(ok.filter(r=>!r.u).slice(0,TOP).filter(r=>!r.fav)).slice(0,MAX);}

/* One route for the whole attraction (Daz, 22 Dec: no two rides share a time, with time to move between them). The day plan's
   rides keep their slots; the others are added most popular first, each at the shortest queue that still leaves room for the walk,
   queue, ride and spare time on both sides. Rides that don't fit are left out. */
function fill(slots,rides,o,c,start,now){
  const out=slots.slice(),S=stepFor(c,now),t0=Math.ceil(Math.max(o,now==null?o:now)/S-1e-9)*S;
  for(const r of rides){let best=null;
    const T=[];for(let t=t0;t<=lastJoin(c,now);t+=S){if(now!=null&&r.s==='down'&&t<now+60)continue;const q=queueAt(r,t,now);if(q==null)continue;
      const wait=r5(q),end=t+wait+r.m+ONOFF,ready=end+Math.max(5,up5(wait*0.2));if((now==null?ready:end)<=c)T.push({t,q,wait,end,ready});}
    for(let i=0;i<=out.length;i++){const a=out[i-1],b=out[i],w1=walkMin(a?a.r.pos:start,r.pos),w2=b?walkMin(r.pos,b.r.pos):0,lo=(a?a.ready:t0)+w1,hi=b?b.at-w2:c;
      if(hi-lo<r.m+ONOFF+(b||now==null?5:0))continue;
      for(const x of T){if(x.t<lo||(b||now==null?x.ready:x.end)>hi)continue;
        const cost=x.q+0.3*(w1+w2)+0.1*(Math.min(30,x.t-lo)+Math.min(30,hi-x.ready))+0.005*(x.t-t0); // the 0.1 part avoids leaving gaps too short to use
        if(!best||cost<best.cost)best={cost,i,x};}}
    if(best)out.splice(best.i,0,{r,at:best.x.t,wait:best.x.wait,rideEnd:best.x.end,ready:best.x.ready});}
  out.forEach((x,i)=>{const p=out[i-1];x.walk=walkMin(p?p.r.pos:start,x.r.pos);x.from=p?p.r.n:null;});
  return out;}
/* The ride to go to now (Daz, 22 Dec: one list for "what next?" and "when?"): the shortest walk and queue that still leaves time
   to reach the first planned ride, with a head start for popular rides and for queues that are about to grow. Null when the first
   planned ride is itself due now, or when we don't know what is running. */
function nextUp(X,D){
  if(X.now==null||D.live==null||X.t-D.live>45||X.pin&&!X.pin.bad)return null;
  const a=X.out[0],hi=a?a.at:D.c,t0=up5(X.t);let best=null;
  X.rides.forEach((r,i)=>{if(r.s!=='open'||X.skip(r.n)||X.pin&&X.pin.r===r||X.out.some(x=>x.r===r))return;
    const wk=walkMin(X.start,r.pos),at=X.t+wk,q=queueAt(r,at,X.t);if(q==null)return;const wait=r5(q),end=at+wait+r.m+ONOFF,ready=end+Math.max(5,up5(wait*0.2));
    if((a?ready+walkMin(r.pos,a.r.pos):end)>hi||at>lastJoin(D.c,X.now))return;
    const later=queueAt(r,Math.min(at+60,D.c-1),X.t),cost=wk+q-0.25*Math.max(0,(later==null?q:later)-q)-(r.u?0:20*(1-i/X.rides.length));
    if(!best||cost<best.cost)best={cost,r,at,wait,rideEnd:end,ready,walk:wk,from:null,next:1};});
  return best;}
/* the day, the time and the rides as they stand now; mode 'now' plans the rest of today, 'day' the whole day */
function context(D,opt,mode){
  /* a later day has choices of its own (Daz, 22 Dec: "plan your trip tomorrow"): K names them, and once the day before it closes
     (D.e1) they become the attraction's own. They reset when the planned day closes */
  const K=D.e1>Date.now()?D.slug+'@'+D.day:D.slug;if(root.dpEnds&&D.end){root.dpEnds[K]=D.end;if(K!==D.slug)root.dpFrom[K]=D.e1;}
  const L=localNow(D.tz);let t=L.t;
  if(L.day!==D.day)t=(new Date(L.day)-new Date(D.day))/6e4+L.t; // minutes since the plan day's midnight, also after midnight or before the day
  const live=t>=D.o&&t<D.c;if(!live)mode='day';else if(!mode)mode='now';
  const now=mode==='now'?t:null,skip=n=>now!=null&&n===opt.from||!!(opt.past&&opt.past.has(n))||!!(root.dpSkip&&root.dpSkip(K,n)),fav=n=>!!(root.dpFav&&root.dpFav(K,n));
  const hd=now!=null&&root.dpHead?root.dpHead(D.slug):null,last=now!=null&&!opt.from&&root.dpAt?root.dpAt(D.slug):null; // the ride they're heading for, and the one they last got off
  const rides=D.rides.map(r=>D.live!=null&&t-D.live>45?{...r,w:null,s:''}:{...r}).filter(r=>!opt.kind||r.k===opt.kind||fav(r.n)||hd&&r.n===hd.n); // an old reading says nothing about now
  let start=D.start,me=false;if(now!=null&&opt.here){const m=metres(opt.here,D.start);if(m!=null&&m<1500){start=opt.here;me=true;}}
  const near=me,fn=opt.from||(!me&&last),at=now!=null&&fn&&fn!=='entrance'&&D.rides.find(r=>r.n===fn&&r.pos[0]!=null);if(at){start=at.pos;me=false;}else if(opt.from==='entrance'){start=D.start;me=false;} // the visitor's own choice of where to start
  let pin=null;const pr=hd&&rides.find(r=>r.n===hd.n);
  if(pr&&!skip(pr.n)){const bad=!!pr.s&&pr.s!=='open',at0=hd.a!=null?Math.min(hd.a,t+walkMin(start,pr.pos)):t+walkMin(start,pr.pos),q=queueAt(pr,Math.max(at0,t),t),wait=r5(q==null?pr.w||0:q),end=Math.max(at0+wait+pr.m+ONOFF,t+pr.m);
    pin={r:pr,at:at0,walk:walkMin(start,pr.pos),wait,rideEnd:end,ready:end+5,from:null,pin:1,bad};}
  const all=pick({rides},now,skip,fav),chosen=pin?(all.includes(pr)?all.filter(r=>r!==pr):all):all;
  return {K,L,t,live,mode,now,skip,rides,start,me,near,at,pin,chosen,out:pin&&!pin.bad?solve(chosen,D.o,D.c,pr.pos,now,pin.ready):solve(chosen,D.o,D.c,start,now)};}
function route(D,opt,mode){const X=context(D,opt||{},mode),shut=r=>X.now!=null&&['allday','scheduled','done'].includes(r.s);
  X.top=X.out;X.next=nextUp(X,D);const P=X.pin&&!X.pin.bad?X.pin:X.next,slots=(P?[P]:[]).concat(X.out).map(x=>({...x}));
  X.all=fill(slots,X.rides.filter(r=>!slots.some(x=>x.r===r)&&!(X.pin&&X.pin.r===r)&&!X.skip(r.n)&&!shut(r)),D.o,D.c,X.start,X.now);return X;}

const E=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const hm=t=>`${String(Math.floor(t/60)%24).padStart(2,'0')}:${String(Math.round(t%60)).padStart(2,'0')}`;
const dur=m=>{m=Math.round(m);const h=Math.floor(m/60),r=m%60;return h?`${h} h${r?` ${r} min`:''}`:`${r} min`;};
const LV=(w,ra)=>!w?'quiet':!ra||ra<10?(w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy'):w/ra<=0.25?'quiet':w/ra<=0.5?'moderate':w/ra<=0.75?'busy':'vbusy';
function localNow(tz){const p={};new Intl.DateTimeFormat('en-GB',{timeZone:tz||undefined,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date()).forEach(x=>p[x.type]=x.value);
  return {day:`${p.year}-${p.month}-${p.day}`,t:+p.hour*60+ +p.minute};}
/* How close this morning's forecast has been so far today, for one ride (Daz, 22 Dec). Only hours that have finished count, and a
   score needs two of them. Queue: 100% minus the average miss as a share of the actual queue, where a queue under 15 min counts as 15
   so a miss of a minute or two isn't a big one. Availability: 100% minus the average gap in percentage points. */
function score(r,t){
  const a=r.a||{},mf=r.mf||{},ar=r.ar||{},af=r.af||{},ends=h=>(+h+1)*60<=t,sum=(l,f)=>l.reduce((s,h)=>s+f(h),0);
  const both=(x,y)=>Object.keys(x).filter(h=>ends(h)&&x[h]!=null&&y[h]!=null),q=both(a,mf),v=both(ar,af),pc=x=>Math.max(0,Math.round(x));
  return {q:q.length<2?null:pc(100*(1-sum(q,h=>Math.abs(a[h]-mf[h]))/sum(q,h=>Math.max(a[h],15)))),dq:q.length?sum(q,h=>a[h]-mf[h])/q.length:0,
    v:v.length<2?null:pc(100-sum(v,h=>Math.abs(ar[h]-af[h]))/v.length),dv:v.length?sum(v,h=>ar[h]-af[h])/v.length:0};}
function scores(r,t){
  if(!Object.keys(r.ar||{}).length)return ''; // nothing recorded yet today
  const s=score(r,t),dq=r5(Math.abs(s.dq)),dv=Math.round(Math.abs(s.dv)),LQ=v=>v>=80?'quiet':v>=65?'moderate':v>=50?'busy':'vbusy',LA=v=>v>=90?'quiet':v>=80?'moderate':v>=70?'busy':'vbusy';
  if(s.q==null&&s.v==null)return '<div class="acw"><div class="act">🎯 <b>Forecast accuracy</b> appears after 2 full hours</div></div>';
  const box=(l,v,c,n)=>`<div class="acu"><span>${l}</span><b class="${v==null?'ac-none':'bg-'+c(v)}">${v==null?'–':v+'%'}</b><small>${v==null?'needs 2 full hours':n}</small></div>`;
  return `<div class="acw"><div class="act">🎯 <b>Forecast accuracy so far today</b></div>${box('⏳ Queue',s.q,LQ,dq?`${dq} min ${s.dq>0?'longer':'shorter'} than forecast`:'as forecast')}${box('🛠️ Availability',s.v,LA,dv?`${dv}% ${s.dv>0?'more':'less'} than forecast`:'as forecast')}</div>`;}
/* Under each ride, hour by hour (Daz, 22 Dec): one strip for the queue and one for how much of the hour the ride runs. Left of the
   "now" line is what actually happened, in solid colour; right of it is our forecast, in pale boxes. The best time is marked below. */
function strips(x,D,hrs,X){ // X.wide: the ride's own page, with words for labels and an earlier day's queues (X.prev) underneath
  const r=x.r,a=r.a||{},ar=r.ar||{},mf=r.mf||{},af=r.af||{},fq=h=>r.x.includes(h)?null:ar[h]!=null&&mf[h]!=null?mf[h]:r.h[h]; // hours gone by keep the morning's forecast, so the comparison is fair
  const done=hrs.filter(h=>ar[h]!=null),avg=(l,f)=>l.reduce((s,h)=>s+f(h),0)/l.length;
  const bh=Math.floor(x.at/60),AV=v=>v>=97?'quiet':v>=92?'moderate':v>=85?'busy':'vbusy',T=h=>`${E(r.n)} · ${hm(h*60)} · `;
  const n=v=>v>99?' n3':'',N=hrs.length,bi=hrs.indexOf(bh),last=done.length?hrs.indexOf(done[done.length-1])+1:0;
  const row=(l,c,f)=>`<div class="dpl-g ${c}"><u aria-hidden="true">${l}</u>${hrs.map(f).join('')}</div>`;
  const cell=(h,c,v,t)=>`<i class="${c}${n(v)}" title="${T(h)}${t}">${v}</i>`;
  return `<div class="dpl-s${X.wide?' wide':''}" style="--n:${N};--b:${bi};--w:${last}">`+
    `<div class="dpl-w2${last&&last<N&&(N-last)/N<0.2?' end':''}">${X.wide?`<b class="sh">${E(X.day||'Today')}</b>`:''}${last?'<b class="wa">Actual</b>':''}${last<N?'<b class="wf">Forecast</b>':''}</div>`+
    row('','ax',h=>`<i${h===bh?' class="b"':''}>${String(h%24).padStart(2,'0')}</i>`)+
    row(X.wide?'Queue':'⏳','q',(h,i)=>{const p=i<last,v=p?a[h]:r.x.includes(h)?null:r.h[h];return v==null?(p?`<i class="hm-down" title="${T(h)}not running"></i>`:`<i class="no" title="${T(h)}not expected to be running"></i>`):
      cell(h,`${p?'bg':'fc-p bd'}-${LV(r5(v),r.ra)}${h===bh?' b':''}`,r5(v),`${p?'actual':'forecast'} queue ${r5(v)} min`);})+
    row(X.wide?'Availability':'🛠️','v',(h,i)=>{const p=i<last,v=p?ar[h]:af[h];return v==null?'<i class="no"></i>':cell(h,`${p?'bg':'fc-p bd'}-${AV(v)}`,v,`${p?'ran':'forecast to run'} ${v}% of the hour`);})+
    (last&&last<N?'<em class="nl"></em>':'')+(bi<0?'':`<div class="dpl-bt"><s>▲ ${x.pin||x.next?'go now':'best'}</s></div>`)+'</div>'+
    (X.prev||[]).map(P=>`<div class="dpl-s wide pv" style="--n:${N}"><b class="sh">${E(P.l)}</b>`+ // earlier days' queue and availability (Daz, 22 Dec)
      row('Queue','q',h=>{const v=P.q[h],s=P.v[h];return v==null?(s==null?'<i class="no"></i>':`<i class="hm-down" title="${T(h)}not running"></i>`):cell(h,'bg-'+LV(r5(v),r.ra),r5(v),`${E(P.l)}, queue ${r5(v)} min`);})+
      row('Availability','v',h=>{const v=P.v[h];return v==null?'<i class="no"></i>':cell(h,'bg-'+AV(v),v,`${E(P.l)}, ran ${v}% of the hour`);})+'</div>').join('')+(X.wide?scores(r,X.t):'');}
const hours=D=>{const l=[];for(let h=Math.floor(D.o/60);h*60<D.c;h++)if(Math.min(D.c,h*60+60)-Math.max(D.o,h*60)>=15)l.push(h);return l;};
/* The same strips for one ride, on its own page (Daz, 22 Dec): t = minutes now, at = its best time, prev = [{l: label, q: {hour: min}, v: {hour: % running}}], day = the heading of the first block */
const rideStrips=(r,D,t,at,prev,day)=>strips({r,at:at==null?-60:at},D,hours(D),{t,prev,day,wide:1});
/* The same strips under each ride in the Queue times list (Daz, 22 Dec): at = its best time, or null for no marker */
const strip=(r,D,at,now)=>strips({r,at:at==null?-60:at,next:now},D,hours(D),{});
/* Each ride's best time left today, for the Queue times card (Daz, 22 Dec): its slot in the route above (p: 1), or for a ride that
   isn't in the route its quietest hour still to come, as on its own page. any = little or no queue all day. */
function times(X,D){const T={};if(X.L.day!==D.day||X.t>=D.c)return T;
  D.rides.forEach(r=>{const x=X.all.find(y=>y.r.n===r.n);if(x){T[r.n]={at:x.at,w:x.wait,p:1};return;}
    if(X.skip(r.n)||X.pin&&X.pin.r.n===r.n||['allday','scheduled','done'].includes(r.s))return;
    const L=hours(D).filter(h=>!(r.x||[]).includes(h)&&r.h[h]!=null&&h*60<D.c-30&&(X.now==null||h*60+30>X.t)).map(h=>({at:Math.max(D.o,h*60,X.now==null?0:X.t),w:r5(r.h[h]),v:r.h[h]}));
    if(!L.length)return;const b=L.reduce((m,y)=>y.w<m.w||y.w===m.w&&y.v<m.v?y:m);T[r.n]={at:b.at,w:b.w,go:X.now!=null&&b.at<=X.t?1:0,any:Math.max(...L.map(y=>y.v))<5?1:0};});
  return T;}
/* The visitor's saved plan (Daz, 22 Dec: "ensure when someone plans tomorrow they don't lose what they have planned overnight ... provide
   an alert to let them know there is a better plan"). A plan looked at before the attraction opens is kept as it was, ride by ride,
   until that day closes. It only changes when the visitor changes something or takes the new plan. Meanwhile the plan is still worked
   out from the latest data, and X.al says what would be better: a planned ride that has closed, new opening hours, a popular ride that
   now fits, or at least GAIN minutes (and 10%) less queuing. A plan first opened during the day isn't saved: it follows the live queues. */
const GAIN=15;
function keep(X,D,opt){
  const P=root.dpPlans;if(!P||!opt.save)return X;
  const K=X.K,before=X.now==null&&X.t<D.o,li=k=>root.dpList?root.dpList(K,k).slice().sort():[],ridden=li('ridden'),go=X.pin?X.pin.r.n:'';
  let S=P.get(D.slug,D.day),force=opt.again,put=opt.back;opt.again=0;opt.back=null;
  if(!S&&!(before&&X.all.length))return X;
  const rideOf=n=>X.rides.find(r=>r.n===n),old=new Set(S?S.old:[]),ch=JSON.stringify([li('fav'),li('no'),opt.kind||'']);
  const waitAt=(r,at,w)=>{const q=r?queueAt(r,at,X.now==null?null:X.t):null;return q==null?w:r5(q);};
  if(S){
    /* a ride whose time has gone by counts as done unless the visitor puts it back */
    if(X.now!=null)S.r.forEach(([n,at,w])=>{const r=rideOf(n);if(!ridden.includes(n)&&n!==go&&at+waitAt(r,at,w)+(r?r.m:5)+ONOFF<X.t)old.add(n);});
    S.rd.filter(n=>!ridden.includes(n)).forEach(n=>{old.delete(n);force=1;}); // ticked off by mistake, or to ride it again
    ridden.concat(go||[]).forEach(n=>old.delete(n));if(put){old.delete(put);force=1;}
    if(ch!==S.ch||go!==S.go&&!(!go&&ridden.includes(S.go)))force=1;
  }
  if(old.size)X=route(D,{...opt,past:old});
  const save=()=>P.put({s:D.slug,d:D.day,l:D.label,L:D.L,x:D.end,o:D.o,c:D.c,r:X.all.map(x=>[x.r.n,x.at,x.wait,X.top.some(y=>y.r===x.r)||x.pin?1:0]),old:[...old],rd:ridden,ch,go,made:Date.now(),no:null});
  if(!S||force)S=save();
  else if(ridden.length!==S.rd.length||old.size!==S.old.length||go!==S.go||S.x!==D.end)S=P.put({...S,rd:ridden,old:[...old],go,x:D.end});
  /* the saved rides still to come, with today's idea of their queues, and how they'd really go one after another */
  const shut={down:'has a temporary delay',done:'has closed for the day',allday:"hasn't opened today",scheduled:'is closed for planned work'},closed=[],got={};
  const mine=S.r.filter(([n])=>!ridden.includes(n)&&!old.has(n)).map(([n,at,w,top])=>{const r=rideOf(n)||{n,pos:[null,null],m:5,h:{},x:[],s:'gone'},wait=waitAt(r,at,w);
    const bad=r.s==='gone'?"isn't expected to open":X.now!=null&&shut[r.s]&&(r.s!=='down'||at<X.t+60)?shut[r.s]:'';if(bad&&n!==go)closed.push([n,bad]);
    return {r,at,wait,top,bad,rideEnd:at+wait+r.m+ONOFF,ready:at+wait+r.m+ONOFF+5,...(n===go?{pin:1}:{})};});
  mine.forEach((x,i)=>{const p=mine[i-1];x.walk=walkMin(p?p.r.pos:X.start,x.r.pos);x.from=p?p.r.n:null;});
  let at=X.now==null?D.o:Math.max(D.o,X.t),pos=X.start;
  mine.forEach(x=>{if(x.bad)return;const a=Math.max(x.at,at+walkMin(pos,x.r.pos)),w=waitAt(x.r,a,x.wait),e=a+w+x.r.m+ONOFF;if(a<D.o||e>D.c)return;got[x.r.n]=w;at=e;pos=x.r.pos;});
  const both=X.all.filter(x=>got[x.r.n]!=null),sum=(l,f)=>l.reduce((s,x)=>s+f(x),0),was=sum(both,x=>got[x.r.n]);
  const keeps=X.all.length>=Object.keys(got).length&&mine.every(x=>!x.top||got[x.r.n]==null||both.some(y=>y.r===x.r));
  const gain=keeps?was-sum(both,x=>x.wait):0,fits=keeps?X.top.map(x=>x.r.n).filter(n=>got[n]==null&&!closed.some(c=>c[0]===n)):[],hrs=D.o!==S.o||D.c!==S.c?D.o+'-'+D.c:'';
  /* "Keep mine" is remembered: the same news isn't told twice, only something new */
  const N=S.no;if(N){const l=N.n.filter(n=>closed.some(c=>c[0]===n));if(l.length!==N.n.length){N.n=l;S=P.put(S);}}
  const big=gain>=GAIN&&gain>=0.1*was,tell=closed.some(c=>!N||!N.n.includes(c[0]))||hrs&&(!N||N.h!==hrs)||fits.some(n=>!N||!N.f.includes(n))||big&&(!N||gain>=N.g+GAIN);
  const no=()=>{P.put({...S,no:{n:closed.map(c=>c[0]),h:hrs,f:[...new Set(fits.concat(N?N.f:[]))],g:Math.max(gain,N?N.g:0)}});};
  return {...X,all:mine,out:mine.filter(x=>x.top),next:null,saved:S,old:[...old],al:tell?{closed,hrs,fits,gain:big?gain:0,no,diff:X.all.length>0}:null};}
/* One list (Daz, 22 Dec): the ride to go to now, then the most popular rides at their best times, with other rides for the gaps. */
function render(el,D,opt){
  if(!el||!D)return;opt=opt||{};
  if(D.msg){el.innerHTML=`<h2>🗓️ Your daily plan</h2><p class="sub">${E(D.msg)}</p>`;return;}
  const X=keep(route(D,opt),D,opt),K=X.K,ahead=X.L.day<D.day,{L,t,live,now,me,near,at,pin,chosen,out}=X,left=chosen.filter(r=>!(X.saved?X.all:out).some(x=>x.r.n===r.n)),fresh=now!=null&&D.live!=null&&t-D.live<=45;
  const M=root.dpMarks,hrs=hours(D);
  const url=n=>`${opt.base||''}ride.html?p=${encodeURIComponent(D.slug)}&r=${encodeURIComponent(n)}`,walkOn=w=>w?`~${w} min`:'walk on';
  const arr=r=>Math.round(t+walkMin(X.start,r.pos)),go=(r,l,c)=>now==null?'':`<button type="button" class="${c}" data-go="${E(r.n)}" data-p="${E(D.slug)}" data-a="${arr(r)}" aria-pressed="false" title="Lock this in as your next ride" aria-label="${E(r.n)}: lock in as your next ride">${l}</button>`;
  /* a simple timeline (Daz, 22 Dec): the time and the ride, the first 5 and then the whole day. ★ ✓ ✕ sit on every ride, its name goes to its page, and tapping the rest opens its walk and forecast */
  const ST=opt.st=opt.st||{op:{}},SHOW=5;
  const item=(x,first)=>{const r=x.r,on=first||x.pin,q=x.wait?`⏳ ~${x.wait} min`:'⏳ walk on';
    return `<li class="dpl-r tl-r${on?' nx':''}" data-n="${E(r.n)}"${fresh&&r.s==='open'&&r.w!=null?` data-w="${r.w}"`:''}><details data-op="${E(r.n)}"${ST.op[r.n]?' open':''}><summary><span class="dpl-t">${hm(x.at)}</span><span class="dpl-n">${x.pin?'<em class="dpl-nx">🔒 Locked in next</em>':first?'<em class="dpl-nx">▶ Ride this next</em>':''}<a class="tl-n" href="${url(r.n)}"><b>${E(r.n)}</b></a>`+
      `<span class="tl-l"><small>🚶 ${x.walk} min walk<br>${q} <u>more</u>${x.bad?`<br><b class="tl-bad">⚠️ This ride ${x.bad}</b>`:r.s==='down'&&now!=null?'<br>Temporary delay right now':''}</small>${M?M.row(K,r.n,ahead):''}</span></span>${r.s==='gone'?'':strips(x,D,hrs,X)}</summary><div class="tl-x"><small class="dpl-m1">🚶 ${x.walk} min${x.from?` from ${E(x.from)}`:me?' from where you are':at?` from ${E(at.n)}`:' from the entrance'} · off by <b>${hm(x.rideEnd)}</b>${r.rk?` · 👥 ${r.rk==='1st'?'most':r.rk+' most'} popular`:''}</small>`+
      scores(r,t)+`<div class="tl-bs">${x.pin?unlock(r,'🔒 Unlock'):go(r,'🔓 Ride next','tl-b')}</div></div></details></li>`;};
  const unlock=(r,l)=>`<button type="button" class="dpl-go on" data-go="" data-p="${E(D.slug)}" aria-pressed="true" title="Locked in, tap to unlock" aria-label="${E(r.n)}: locked in, tap to unlock">${l||'🔒'}</button>`;
  const why={down:'has a temporary delay',done:'has closed for the day',allday:"hasn't opened today",scheduled:'is closed for planned work'};
  const alt=X.next||(out[0]&&out[0].r.s==='open'&&out[0].at-out[0].walk-t<20?out[0]:null);
  const stopped=pin&&pin.bad?`<div class="dpl-stop"><b>🔒 ${E(pin.r.n)} ${why[pin.r.s]||"isn't running right now"}.</b> ${alt?`The best ride to go to instead is ${E(alt.r.n)} (🚶 ${alt.walk} min, ⏳ ${walkOn(alt.wait)}).`:'The rest of your plan is below.'} We'll put it back at the top if it reopens.<div class="dpl-pb">${alt?go(alt.r,`🔓 Lock in ${E(alt.r.n)}`,'dpl-done'):''}${unlock(pin.r,'🔒 Locked')}</div></div>`:'';
  const tl=X.all,shown=ST.all?tl:tl.slice(0,SHOW);let rows='',prev=now==null?D.o:Math.max(D.o,t);
  const free=(a,b,z)=>{const g=Math.floor((b-a)/STEP)*STEP;return g>=30?`<li class="tl-f">☕ ${dur(g)} ${z?'left before closing':'free'}</li>`:'';};
  shown.forEach((x,k)=>{if(!x.pin)rows+=free(prev,x.at-x.walk);rows+=item(x,k===0&&!x.pin&&fresh&&x.at-x.walk-t<20);prev=x.ready;});
  if(shown.length&&shown.length===tl.length)rows+=free(prev,D.c,1)+`<li class="tl-e"><span class="dpl-t">${hm(D.c)}</span> Closing time</li>`;
  const more=tl.length>SHOW?`<button type="button" class="tl-m" data-tl>${ST.all?'Show fewer':`Show the whole day (${tl.length} rides)`}</button>`:'';
  const gone=(k,t,b)=>{const l=root.dpList?root.dpList(K,k):[];return l.length&&M?`<details class="tl-g" data-op="/${k}"${ST.op['/'+k]?' open':''}><summary>${t} (${l.length})</summary>${l.map(n=>`<div><a href="${url(n)}">${E(n)}</a>${M.btn(k,K,n,true,b[1],b[0],'tl-b')}</div>`).join('')}${l.length>1?`<div><span></span>${M.btn('clear-'+k,K,'All rides',true,b[1],'Put all back','tl-b')}</div>`:''}</details>`:'';};
  const total=out.reduce((a,x)=>a+x.wait,0),n=out.length,nf=out.filter(x=>x.r.fav).length,np=n-nf,undo=(X.old&&X.old.length?`<details class="tl-g" data-op="/old"${ST.op['/old']?' open':''}><summary>🕒 Earlier in your plan (${X.old.length})</summary>${X.old.map(n=>`<div><a href="${url(n)}">${E(n)}</a><button type="button" class="tl-b" data-back="${E(n)}" title="Still to ride, so give it a new time">↻ Still to ride</button></div>`).join('')}</details>`:'')+gone('ridden','✓ Rides you\'ve ridden',['↻ Ride again','put it back in your plan to ride it again'])+gone('no','✕ Rides you\'ve removed',['↩ Put back','put it back in your plan']),kd=opt.kind?opt.kind+' ':'';
  const pop=pin&&!pin.bad?`the next ${np===1?'popular ride':np+' popular rides'}`:np===1?`the most popular ${kd}ride`:`the ${np} most popular ${kd}rides`,who=!nf?pop:`${nf===1?'your starred ride':`your ${nf} starred rides`}${np?` and ${np===1?'1 popular ride':`${np} popular rides`}`:''}`;
  /* one short line under the title (Daz, 22 Dec): the day, the hours and the queuing; a sentence only when there is nothing to plan */
  const note=n?'':!chosen.length&&undo?'You\'ve ticked off or removed every ride we can plan.':!chosen.length&&kd?`No ${kd}rides to plan here.`:now!=null?'None of the most popular rides fits into the time left today.':'None of the most popular rides fits between opening and closing.';
  const top=n===1?`your top ${kd}ride`:`your top ${n} ${kd}rides`;
  const head=[opt.inhead?'':`<b>${L.day===D.day?'Today':E(D.L.replace(/ \d{4}$/,''))}</b>`,opt.inhead||opt.nohours?'':`${D.est?'about ':''}${hm(D.o)}–${hm(D.c)}`,n?`⏳ ${total?dur(total):'Little or no'} queuing for ${top}`:''].filter(Boolean).join(' · ');
  /* saved plan: when it was made, a way to start afresh, and the alert when something better turns up (Daz, 22 Dec) */
  const S=X.saved,al=X.al,li=l=>l.map(E).join(l.length===2?' and ':', '),made=S&&new Date(S.made).toLocaleString('en-GB',{...(new Date(S.made).toDateString()===new Date().toDateString()?{}:{weekday:'long'}),hour:'2-digit',minute:'2-digit'});
  const kept=S?`<p class="dpl-sv"><span>📌 Plan saved ${made}</span>${al?'':'<button type="button" class="tl-b" data-use title="Work the plan out again from the latest data">↻ New plan</button>'}</p>`:'';
  const news=al?[...al.closed.map(c=>`<b>${E(c[0])}</b> ${c[1]}.`),al.hrs?`The opening hours are now <b>${hm(D.o)}–${hm(D.c)}</b>.`:'',al.fits.length?`There's now time for <b>${li(al.fits)}</b>.`:'',al.gain?`You'd queue for about <b>${dur(al.gain)} less</b>.`:''].filter(Boolean):[];
  const alert=al?`<div class="dpl-al" role="status"><b>🔔 ${al.closed.length||al.hrs?'Your plan needs a change':"There's a better plan"}</b><p>${news.join('<br>')}</p><div class="dpl-pb">${al.diff?'<button type="button" class="dpl-done" data-use>Use the new plan</button>':''}<button type="button" class="dpl-g1" data-keep>Keep mine</button></div></div>`:'';
  const open=el.querySelector('.dpl-how[open]'),sel=(k,l,o,v)=>`<select data-s="${k}" aria-label="${l}">${o.map(z=>`<option value="${E(z[0])}"${z[0]===v?' selected':''}>${E(z[1])}</option>`).join('')}</select>`;
  const from=at?at.n:me?'me':'entrance',names=D.rides.filter(r=>r.pos[0]!=null).map(r=>r.n).sort((a,b)=>a.localeCompare(b));
  const opts=`${now!=null?sel('from','Start from',(near?[['me','📍 Where you are']]:[]).concat([['entrance','📍 Entrance']],names.map(z=>[z,'📍 '+z])),from):''}${D.rides.some(r=>r.k==='thrill')&&D.rides.some(r=>r.k==='family')?sel('kind','Kind of ride',[['','All rides'],['family','👨‍👩‍👧 Family rides'],['thrill','⚡ Thrill rides']],opt.kind||''):''}`;
  el.innerHTML=`<h2>🗓️ Your daily plan</h2>
<div class="sub">${[head,note,now!=null&&!fresh?'No live queues right now, so this uses the forecast.':''].filter(Boolean).join('<br>')}</div>
${alert}${stopped}${kept}${rows?`<div class="dpl-k"><span>⏳ queue in minutes</span><span>🛠️ availability %</span></div><div class="dpl"><ol class="tl">${rows}</ol></div>${more}`:''}
${undo}${opts?`<details class="tl-g" data-op="/opt"${ST.op['/opt']?' open':''}><summary>⚙️ Starting point and kind of ride</summary><div class="dpl-c">${opts}</div></details>`:''}
${left.length?`<p class="sub">No room for ${left.map(r=>E(r.n)).join(', ')} ${now!=null?'in the time left today':'within opening hours'}.</p>`:''}
<details class="dpl-how"${open?' open':''}><summary>How this is worked out</summary><p class="sub dpl-f"><b>Worked out for you at ${hm(L.t)} local time</b> from ${fresh?`the live queues at ${hm(D.live)} and `:''}the queue forecast. ${S?`Your plan is saved on this device until ${ahead?'that day\'s closing time':'closing time'}. It stays as it is unless you change it, and we tell you here if a ride closes or there is a clearly better plan.`:'It updates by itself while this page is open.'} The queuing time at the top is for ${who}. "Best" is the time that fits every ride in with the least queuing, so it isn't always that ride's quietest hour. Each time allows for the walk, the queue, the ride and at least 5 minutes spare, so rides don't overlap. <b>Forecast accuracy</b> compares the forecast made that morning with what has happened in each full hour since. The queue score is how close we were as a share of the actual queue, and the availability score is how close we were on the share of time the ride ran. ${D.est?'This attraction publishes no opening hours, so they are taken from when its rides ran on recent days. ':''}Ride lengths are typical times for the type of ride, and walks are estimated from the map.${D.n<3?' Still learning: only a few days recorded so far.':''} Some rides close their queue a little before the attraction does, so check with the staff late in the day. Check height limits and opening times with the attraction.</p></details>`;
  el.querySelectorAll('[data-op]').forEach(d=>d.addEventListener('toggle',()=>{ST.op[d.dataset.op]=d.open;}));
  el.querySelectorAll('[data-use],[data-keep],[data-back]').forEach(b=>b.addEventListener('click',()=>{if(b.dataset.back)opt.back=b.dataset.back;else if(b.dataset.keep!=null)al.no();else opt.again=1;render(el,D,opt);}));
  const mb=el.querySelector('[data-tl]');if(mb)mb.addEventListener('click',()=>{ST.all=!ST.all;render(el,D,opt);if(!ST.all)el.scrollIntoView({block:'start'});});
  el._D=D;el._times=times(X,D);el.dispatchEvent(new Event('dpl'));
  el.querySelectorAll('[data-s]').forEach(b=>b.addEventListener('change',()=>{opt[b.dataset.s]=b.value;opt.again=1;if(opt.onset)opt.onset(b.dataset.s,b.value);render(el,D,opt);}));
}
root.DayPlan={solve,fill,pick,route,keep,nextUp,queueAt,metres,walkMin,score,scores,rideStrips,strip,render};
if(typeof module!=='undefined')module.exports=root.DayPlan;
})(typeof window!=='undefined'?window:globalThis);
