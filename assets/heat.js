/* The site's one heat map (Daz, 23 Dec: the ride list on "Today in full" is the standard everywhere). Every page that shows queues or
   ride availability by the hour draws it here, so change the look here and in heat.css only. */
(function(root){
'use strict';
const E=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
  R5=v=>Math.round(v/5+1e-7)*5, /* queues in 5-minute steps, the same rounding as r5 in build.py */
  LV=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy',
  LQ=(w,ra)=>!w?'quiet':!ra||ra<10?LV(w):w/ra<=.25?'quiet':w/ra<=.5?'moderate':w/ra<=.75?'busy':'vbusy', /* against the ride's own worst queue */
  LA=v=>v>=97?'quiet':v>=92?'moderate':v>=85?'busy':'vbusy';
/* m.h = the hours, and one list per row in the same order: q actual queue, fq forecast queue, a actual availability, fa forecast.
   A row that isn't given isn't drawn; a missing value is a blank box, or striped when the ride wasn't running (a = 0).
   m.ra = the ride's worst queue, for the colours. An attraction's averages pass their own colours (m.lq, m.la) and m.exact,
   where a forecast queue of 1 stands for under 5 (avg_step in build.py).
   With no actual rows, "Forecast" is the heading and the rows are Queue and Ride availability (Daz, 23 Dec).
   m.best = the hour to mark, m.name and m.day go in the pop-up text. */
function map(m){
  const lq=m.lq||(w=>LQ(w,m.ra)),la=m.la||LA,q=l=>l&&l.map(v=>v==null?null:m.exact?v:R5(v)),pre=[m.name,m.day].filter(Boolean).map(x=>E(x)+' · ').join('');
  const row=(l,vs,lv,u,what,c)=>!vs?'':`<div class="${c}"><u>${l}</u>${m.h.map((h,i)=>{const v=vs[i],w=m.exact&&v===1&&what==='forecast queue'?'&lt;5':v,t=`${pre}${h}:00 · ${what} `;
    return v==null?(what==='actual queue'&&m.a&&m.a[i]===0?`<i class="hm-down" title="${t}not running"></i>`:`<i class="no" title="${t}not known"></i>`)
      :`<i class="${/fr/.test(c)?'fc-p bd':'bg'}-${lv(v)}${v>99?' n3':''}" title="${t}${w}${u}">${w}</i>`;}).join('')}</div>`;
  const Q=m.q||m.fq,fc=!m.q&&!m.a;
  return `<div class="hx-w"><div class="hx${fc?' fo':''}" style="--n:${m.h.length}"><div class="ax"><u>${fc?'Forecast':''}</u>${m.h.map(h=>`<i${m.best!=null&&h===m.best?' class="b" title="Best hour to join the queue"':''}>${h}</i>`).join('')}</div>`+
    row('⏳ Actual',q(m.q),lq,' min','actual queue','q')+row(fc?'⏳ Queue':'⏳ Forecast',q(m.fq),lq,' min','forecast queue','fr')+
    row('🛠️ Actual',m.a,la,'%','actual availability',Q?'gp':'q')+row(fc?'🛠️ <span>Ride<br>availability</span>':'🛠️ Forecast',m.fa,la,'%','forecast availability',m.a?'fr':Q?'fr gp':'fr')+'</div></div>';}
/* the line that explains it, the same words everywhere (o.av: a page about availability only, with no queue rows) */
const key=o=>{o=o||{};return `${o.av?'':'⏳ is the queue in minutes, '}🛠️ is the share of the hour the ride ${o.fc?'should run':'ran'}, in %. ${o.fc?'':'Solid is actual, pale is forecast'+(o.av?'. ':', striped is not running. ')}Blank means no data yet.${o.best?' <b class="hx-b">12</b> is the best hour to join.':''}`;};
/* has a day plan's attraction (dayplan.js) sent any readings yet today? Until then its maps are forecast only */
const begun=D=>!!(D&&D.rides&&D.rides.some(r=>Object.keys(r.ar||{}).length));
/* one ride in a list. r: n name, u its page, q and fq average queue, av and fa availability, x extra line, ra worst queue, m its map,
   av1 on a page about availability only */
function ride(r,fc){const f=(v,u)=>v==null?'':`<small>forecast ${v}${u}</small>`,chip=(c,v,u)=>`<b class="chip lv-${c}">${v}${u}</b>`,a=r.ac||LA;
  return `<div class="rb">${r.u?`<a href="${E(r.u)}">${E(r.n)}</a>`:`<b>${E(r.n)}</b>`}`+(fc?
    `<div class="ra">${r.av1?'':`<span>⏳ Forecast queue<br>${r.fq==null?'Not known':chip(LQ(r.fq,r.ra),r.fq,' min')}</span>`}${r.fa==null?'':`<span>🛠️ Forecast availability<br>${chip(a(r.fa),r.fa,'%')}</span>`}</div>`:
    `<div class="ra">${r.q==null?'':`<span>⏳ Average queue<br>${chip(LQ(r.q,r.ra),r.q,' min')}${f(r.fq,' min')}</span>`}${r.av==null?'':`<span>🛠️ Average availability<br>${chip(a(r.av),r.av,'%')}${f(r.fa,'%')}</span>`}</div>`)+
    (r.x?`<p class="rb-x">${r.x}</p>`:'')+(r.m||'')+'</div>';}
/* a ride's rows as day_heat and forecast_day in build.py save them: [queue, forecast queue, availability, forecast, then the day's averages];
   av leaves the queue rows out */
const saved=(h,x,name,fc,av)=>x&&x[1].length?map({h,name,fa:x[3],...(av?{}:{fq:x[1],ra:x[7]}),...(fc?{}:{a:x[2],...(av?{}:{q:x[0]})})}):'';
const files={},get=u=>files[u]=files[u]||fetch(u).then(r=>{if(!r.ok)throw 0;return r.json();}).catch(e=>{delete files[u];throw e;});
/* lists written into a page by heat_list() in build.py, filled in when the fold around them is opened */
function fill(el){if(el._on)return;el._on=1;const L=JSON.parse(el.querySelector('script').textContent),box=el.querySelector('.hx-b0');
  get(el.dataset.u).then(j=>j[el.dataset.p]||{h:[],r:{}},()=>{el._on=0;return null;}).then(D=>{
    if(!D){box.innerHTML='<p class="sub">The heat maps could not be loaded. Close this and open it again to retry.</p>';return;}
    let last=null;box.innerHTML=`<p class="sub">${key()}</p>`+L.map(r=>{const x=D.r[r.n],h=r.g!=null&&r.g!==last?`<h4 class="rar">${E(r.g||'Other rides')}<small>${(n=>n+' ride'+(n===1?'':'s'))(L.filter(y=>y.g===r.g).length)}</small></h4>`:'';last=r.g;
      return h+ride({...r,ra:x?x[7]:r.ra,fq:r.fq==null&&x?x[4]:r.fq,av:r.av==null&&x?x[5]:r.av,fa:r.fa==null&&x?x[6]:r.fa,m:saved(D.h,x,r.n)});}).join('');});}
if(root.document){const go=()=>document.querySelectorAll('.hx-l').forEach(el=>{const d=el.closest('details');if(!d){fill(el);return;}
    const t=()=>{if(d.open)fill(el);};d.addEventListener('toggle',t);t();});
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',go);else go();}
root.HeatMap={map,key,begun,ride,saved,get,R5,LQ,LA,LV};
})(typeof window!=='undefined'?window:globalThis);
