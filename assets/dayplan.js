/* Day plan (Daz, 22 Dec): the best time to ride each of an attraction's 5 most popular rides between opening and closing.
   Every slot covers the walk, the forecast queue, the ride itself and some spare time, so slots can never overlap.
   Used by the park pages and "Your day"; the data comes from day_plan() in build.py. Times are minutes from midnight. */
(function(root){
'use strict';
const STEP=5,ONOFF=5,TOP=5,MAX=7,LASTJOIN=30,up5=x=>Math.ceil(x/STEP-1e-9)*STEP,
  r5=x=>Math.round(x/5+1e-7)*5; // queues as visitors see them, in 5-minute steps like posted queues; same rounding as r5 in build.py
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
function solve(rides,o,c,start,now){
  const N=rides.length;if(!N||c<=o)return [];
  const t0=up5(Math.max(o,now==null?o:now)),T=Math.floor((c-t0)/STEP)+1;if(T<2)return [];
  const slot=rides.map(r=>Array.from({length:T},(_,i)=>{const t=t0+i*STEP;if(t>c-LASTJOIN||now!=null&&r.s==='down'&&t<now+60)return null; // queues often shut before the gates do
    const q=queueAt(r,t,now);if(q==null)return null;const wait=r5(q),end=t+wait+r.m+ONOFF,ready=end+Math.max(5,up5(wait*0.2));
    return ready>c?null:{q,wait,end,ready};}));
  const walk=(i,j)=>walkMin(i<0?start:rides[i].pos,rides[j].pos);
  const best=new Map();/* "mask,last" -> cheapest way to have finished by each time */
  const go=(mask,last,j,F)=>{const k=(mask|1<<j)+','+j;let G=best.get(k);if(!G)best.set(k,G=Array(T).fill(null));const wk=walk(last,j),ws=up5(wk)/STEP;
    for(let i=ws;i<T;i++){const s=slot[j][i];if(!s)continue;const p=F?F[i-ws]:{cost:0};if(!p)continue;
      const cost=p.cost+s.q+0.3*wk+0.005*i*STEP;const e=Math.ceil((s.ready-t0)/STEP);if(e>=T)continue;
      if(!G[e]||cost<G[e].cost)G[e]={cost,j,at:t0+i*STEP,walk:wk,from:last,prev:F?p:null,...{wait:s.wait,end:s.end,ready:s.ready}};}};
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
  const out=slots.slice(),t0=up5(Math.max(o,now==null?o:now));
  for(const r of rides){let best=null;
    const T=[];for(let t=t0;t<=c-LASTJOIN;t+=STEP){if(now!=null&&r.s==='down'&&t<now+60)continue;const q=queueAt(r,t,now);if(q==null)continue;
      const wait=r5(q),end=t+wait+r.m+ONOFF,ready=end+Math.max(5,up5(wait*0.2));if(ready<=c)T.push({t,q,wait,end,ready});}
    for(let i=0;i<=out.length;i++){const a=out[i-1],b=out[i],w1=walkMin(a?a.r.pos:start,r.pos),w2=b?walkMin(r.pos,b.r.pos):0,lo=(a?a.ready:t0)+w1,hi=b?b.at-w2:c;
      if(hi-lo<r.m+ONOFF+5)continue;
      for(const x of T){if(x.t<lo||x.ready>hi)continue;
        const cost=x.q+0.3*(w1+w2)+0.1*(Math.min(30,x.t-lo)+Math.min(30,hi-x.ready))+0.005*(x.t-t0); // the 0.1 part avoids leaving gaps too short to use
        if(!best||cost<best.cost)best={cost,i,x};}}
    if(best)out.splice(best.i,0,{r,at:best.x.t,wait:best.x.wait,rideEnd:best.x.end,ready:best.x.ready});}
  out.forEach((x,i)=>{const p=out[i-1];x.walk=walkMin(p?p.r.pos:start,x.r.pos);x.from=p?p.r.n:null;});
  return out;}
/* the day, the time and the rides as they stand now; mode 'now' plans the rest of today, 'day' the whole day */
function context(D,opt,mode){
  const L=localNow(D.tz);let t=L.t;
  if(L.day!==D.day)t=(new Date(L.day)-new Date(D.day))/6e4+L.t; // minutes since the plan day's midnight, also after midnight or before the day
  const live=t>=D.o&&t<D.c;if(!live)mode='day';else if(!mode)mode='now';
  const now=mode==='now'?t:null,skip=n=>!!(root.dpRidden&&root.dpRidden(D.slug,n)),fav=n=>!!(root.dpFav&&root.dpFav(D.slug,n));
  const rides=D.rides.map(r=>D.live!=null&&t-D.live>45?{...r,w:null,s:''}:{...r}); // an old reading says nothing about now
  let start=D.start,me=false;if(now!=null&&opt.here){const m=metres(opt.here,D.start);if(m!=null&&m<1500){start=opt.here;me=true;}}
  const chosen=pick({rides},now,skip,fav);
  return {L,t,live,mode,now,skip,rides,start,me,chosen,out:solve(chosen,D.o,D.c,start,now)};}
function route(D,opt,mode){const X=context(D,opt||{},mode),shut=r=>X.now!=null&&['allday','scheduled','done'].includes(r.s);
  X.top=X.out;X.all=fill(X.out.map(x=>({...x})),X.rides.filter(r=>!X.out.some(x=>x.r===r)&&!X.skip(r.n)&&!shut(r)),D.o,D.c,X.start,X.now);return X;}

const E=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const hm=t=>`${String(Math.floor(t/60)%24).padStart(2,'0')}:${String(Math.round(t%60)).padStart(2,'0')}`;
const dur=m=>{m=Math.round(m);const h=Math.floor(m/60),r=m%60;return h?`${h} h${r?` ${r} min`:''}`:`${r} min`;};
const LV=(w,ra)=>!w?'quiet':!ra||ra<10?(w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy'):w/ra<=0.25?'quiet':w/ra<=0.5?'moderate':w/ra<=0.75?'busy':'vbusy';
function localNow(tz){const p={};new Intl.DateTimeFormat('en-GB',{timeZone:tz||undefined,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date()).forEach(x=>p[x.type]=x.value);
  return {day:`${p.year}-${p.month}-${p.day}`,t:+p.hour*60+ +p.minute};}
function render(el,D,opt){
  if(!el||!D)return;opt=opt||{};
  if(D.msg){el.innerHTML=`<h2>🗓️ Best time to ride</h2><p class="sub">${E(D.msg)}</p>`;return;}
  const {L,t,live,mode,now,me,chosen,out}=context(D,opt,el.dataset.mode),left=chosen.filter(r=>!out.some(x=>x.r.n===r.n));
  const M=root.dpMarks,span=D.c-D.o,pc=x=>(100*(x-D.o)/span).toFixed(2)+'%',hrs=[];
  for(let h=Math.floor(D.o/60);h*60<D.c;h++)hrs.push(h);
  const cw=h=>{const a=Math.max(D.o,h*60),b=Math.min(D.c,h*60+60);return `left:${pc(a)};width:${(100*(b-a)/span).toFixed(2)}%`;};
  const axis='<div class="dpl-ax" aria-hidden="true">'+hrs.map(h=>`<span style="${cw(h)}">${Math.min(D.c,h*60+60)-Math.max(D.o,h*60)<25?'':String(h%24).padStart(2,'0')+`<em>${hm(Math.max(D.o,h*60)).slice(2)}</em>`}</span>`).join('')+'</div>'; // on every ride's strip (Daz, 22 Dec)
  const nowl=live?`<i class="dpl-now" style="left:${pc(t)}"></i>`:'';
  const strip=x=>{const r=x.r;return '<div class="dpl-tr">'+axis+'<div class="dpl-q">'+hrs.map(h=>{const v=r.x.includes(h)?null:r.h[h];
      return `<span class="${v==null?'bg-none':'bg-'+LV(r5(v),r.ra)}" style="${cw(h)}" title="${E(r.n)} · ${hm(h*60)} · ${v==null?'not expected to be running':'about '+r5(v)+' min'}">${v==null?'':r5(v)}</span>`;}).join('')+'</div>'+
    `<div class="dpl-l" title="${E(`${r.n}: join ${hm(x.at)}, off by ${hm(x.rideEnd)}`)}"><i class="wk" style="left:${pc(x.at-x.walk)};width:${(100*x.walk/span).toFixed(2)}%"></i>`+
    `<i class="qu" style="left:${pc(x.at)};width:${(100*x.wait/span).toFixed(2)}%"></i><i class="ri" style="left:${pc(x.at+x.wait)};width:${(100*(x.rideEnd-x.at-x.wait)/span).toFixed(2)}%"></i>${nowl}</div></div>`;};
  const peak=r=>{let b=null;for(const h of hrs){const v=r.x.includes(h)?null:r.h[h];if(v!=null&&(!b||v>b[1]))b=[h,v];}return b;};
  let rows='',prev=now==null?D.o:Math.max(D.o,t);
  out.forEach((x,i)=>{const gap=x.at-x.walk-prev,p=peak(x.r);
    if(gap>=30)rows+=`<li class="dpl-gap">☕ ${dur(Math.floor(gap/STEP)*STEP)} free for other rides, food and shows</li>`;
    rows+=`<li><div class="dpl-h"><span class="dpl-t">${hm(x.at)}</span><div class="dpl-n"><a href="${opt.base||''}ride.html?p=${encodeURIComponent(D.slug)}&r=${encodeURIComponent(x.r.n)}">${E(x.r.n)} ›</a></div>`+
      (M?M.row(D.slug,x.r.n):'')+
      `<small>${[x.r.rk?`<span class="dpl-p" title="Popularity rank here, from how long its queues usually are">👥 ${x.r.rk==='1st'?'':x.r.rk+' '}most popular</span>`:'',`<span class="dpl-w">🚶 ${x.walk} min from ${x.from?E(x.from):me?'where you are':'the entrance'}</span>`,(x.wait?`⏳ queue ~${x.wait} min`:'⏳ walk on')+(opt.now&&opt.now[x.r.n]!=null?` (now ${opt.now[x.r.n]?opt.now[x.r.n]+' min':'walk on'})`:''),`🎢 ride ~${x.r.m} min`,`off by <b>${hm(x.rideEnd)}</b>`,
        p&&p[1]>=x.wait+10?`busiest around ${hm(p[0]*60)} (~${r5(p[1])} min)`:'',x.r.s==='down'&&now!=null?'temporary delay right now':''].filter(Boolean).map(z=>z.startsWith('<span')?z:`<span>${z}</span>`).join(' · ')}</small></div>${strip(x)}</li>`;prev=x.ready;});
  if(out.length&&D.c-prev>=30)rows+=`<li class="dpl-gap">☕ ${dur(Math.floor((D.c-prev)/STEP)*STEP)} left until closing at ${hm(D.c)}</li>`;
  const total=out.reduce((a,x)=>a+x.wait,0),n=out.length,nf=out.filter(x=>x.r.fav).length,np=n-nf,undo=M?M.undo(D.slug):'';
  const pop=np===1?'the most popular ride':`the ${np} most popular rides`,who=!nf?pop:`${nf===1?'your starred ride':`your ${nf} starred rides`}${np?` and ${np===1?'1 popular ride':`${np} popular rides`}`:''}`;
  const head=n?`${who[0].toUpperCase()+who.slice(1)}${n<TOP&&!nf&&!undo&&now==null&&!left.length?' with recorded queues':''}${undo&&np?' you haven\'t ridden yet':''}, about <b>${total?dur(total):'no time'}</b> queuing in total.`:
    !chosen.length&&undo?'You\'ve ticked off every ride we can plan.':now!=null?'None of the most popular rides fits into the time left today.':'None of the most popular rides fits between opening and closing.';
  el.innerHTML=`<h2>🗓️ Best time to ride${n>1?`: ${nf||undo?'your next':'top'} ${n} rides`:''}</h2>
<div class="sub"><b>${E(D.L)}</b> · ${D.est?'expected to be open about':'open'} <b>${hm(D.o)}–${hm(D.c)}</b> (${dur(span)}). ${head}</div>
${live?`<div class="chips dpl-m"><button type="button" class="chipbtn${mode==='now'?' on':''}" data-m="now">⏱️ Rest of today</button><button type="button" class="chipbtn${mode==='day'?' on':''}" data-m="day">🗓️ Whole day</button></div>`:''}
${n?`<div class="dpl"><ol>${rows}</ol></div>
<div class="legend dpl-k"><span><i class="wk"></i>Walk</span><span><i class="qu"></i>Queue</span><span><i class="ri"></i>Ride, with getting on and off</span><span>Top row: hour of the day. Coloured boxes: forecast queue (min) in that hour</span></div>`:''}
${undo}${M&&n?'<p class="sub mk-t">★ gives a ride priority, ✓ takes it off once you\'ve ridden it. The other times are then worked out again.</p>':''}
${left.length?`<p class="sub">No room for ${left.map(r=>E(r.n)).join(', ')} ${now!=null?'in the time left today':'within opening hours'}.</p>`:''}
<p class="sub dpl-f"><b>Worked out for you at ${hm(L.t)} local time</b> from ${mode==="now"&&D.live!=null&&t-D.live<=45?`the live queues at ${hm(D.live)} and `:''}the queue forecast. Each slot allows for the walk, the forecast queue, the ride and at least 5 minutes spare, so rides don't overlap. ${D.est?'This attraction publishes no opening hours, so they are taken from when its rides ran on recent days. ':''}Ride lengths are typical times for the type of ride, and walks are estimated from the map.${D.n<3?' Still learning: only a few days recorded so far.':''} Check height limits and opening times with the attraction.</p>`;
  el.querySelectorAll('[data-m]').forEach(b=>b.addEventListener('click',()=>{el.dataset.mode=b.dataset.m;render(el,D,opt);}));
}
root.DayPlan={solve,fill,pick,route,queueAt,walkMin,render};
if(typeof module!=='undefined')module.exports=root.DayPlan;
})(typeof window!=='undefined'?window:globalThis);
