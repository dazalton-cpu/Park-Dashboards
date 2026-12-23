/* day pages: the attractions in the country picked on the main page's map, each opening in place (Daz, 22 Dec).
   With AVAIL set these are the ride availability pages, the same cards about availability only (Daz, 23 Dec) */
(function(){
  const $=i=>document.getElementById(i),E=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
    nm=c=>CNAME[c]||c,has=c=>PARKS.some(p=>p.c===c),n=(k,w)=>`${k} ${w}${k===1?'':'s'}`,
    LV=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy';
  let country='All';
  const FC=p=>FCAST||p.fc; /* forecast only: a day to come, or an attraction that hasn't opened yet today (Daz, 23 Dec) */
  const save=c=>{try{localStorage.setItem('qt_country',c);}catch(e){}};
  const setHash=h=>{history.replaceState(null,'','#'+encodeURIComponent(h));links();};
  /* the day before and after open on the same country or attraction */
  const links=()=>document.querySelectorAll('.dnav').forEach(a=>{a.href=a.href.split('#')[0]+location.hash;});
  /* folded card: average queue, average availability and how many rides opened, each labelled (Daz, 22 Dec). The count shows when the
     averages rest on very little, as at Flamingo Land in winter */
  const fig=(l,v,u,lv)=>`<span class="fg"><small>${l}</small><b class="${v==null?'':'lv-'+lv}">${v==null?'Not known':v+u}</b></span>`;
  /* a day to come: the same card with our forecast in it, or why there isn't one (Daz, 22 Dec) */
  const badge=p=>{const N=p.now,t=Date.now(),on=N&&N[2]&&t>=N[2]&&t<N[3];return N?`<span class="badge ${on?'lv-quiet':N[0]}">${on?'Open now':N[1]}</span> `:'';};
  /* availability pages: actual, our forecast and the last 7 days, then what went wrong */
  const avFigs=p=>FC(p)?fig('🛠️ Forecast<br>availability',p.av,'%',p.avl)+fig('📅 Last<br>7 days',p.w,'%',p.wl)+fig('🎢 Rides<br>expected',p.r.length,'','n'):
    fig('🛠️ Actual<br>availability',p.av,'%',p.avl)+fig('🔮 Our<br>forecast',p.f,'%',p.fl)+fig('📅 Last<br>7 days',p.w,'%',p.wl);
  const avSub=p=>FC(p)?(p.risk&&p.risk.length?`Most likely to have delays: ${E(p.risk[0])}`:''):[n(p.n,'ride')+' opened',p.down[0]?p.down[0]+' with delays':'no delays',p.shut.length?p.shut.length+(LATEST?' not opened':' closed all day'):''].filter(Boolean).map(x=>`<span class="nw">${x}</span>`).join(' · ');
  function fcCard(p){const b=p.r[0];
    if(p.no)return `<div class="card pc-no" id="p-${p.s}"><b>${E(p.l)}</b><small>${p.no}</small></div>`;
    return `<details class="card pc" id="p-${p.s}" data-s="${p.s}"><summary><span class="pc-t"><b>${E(p.l)}</b></span><span class="rnk">${p.rk?`<small>Forecast rank</small><b>${p.rk}</b>`:''}</span><span class="pc-a"></span>`+
      `<span class="pc-t pc-s"><small>${badge(p)}<span class="nw">${p.o}</span>${AVAIL?'':` · <span class="nw">${p.lvn} expected</span>`}${p.y?` · <span class="nw">${p.y} there</span>`:''}${AVAIL?(avSub(p)&&'<br>'+avSub(p)):b&&b[1]?`<br>Busiest: ${E(b[0])}, about ${b[1]}&nbsp;min`:''}</small></span>`+
      `<span class="fgs">${AVAIL?avFigs(p):fig('⏳ Forecast<br>queue',p.avg,' min',p.lv)+fig('🛠️ Forecast<br>availability',p.av,'%',p.avl)+fig('🎢 Rides<br>expected',p.r.length,'','n')}</span>`+
      '</summary><div class="pc-b"></div></details>';}
  function card(p){if(FC(p)||p.no)return fcCard(p);const b=p.r[0],
      /* status right now (today's page only; the same badge as the attraction page, turning to "Open now" at the advertised opening),
         the hours and how busy it was (Daz, 22 Dec) */
      sub=[badge(p)+[p.o,...(AVAIL?[]:[p.lvn])].map(x=>`<span class="nw">${x}</span>`).join(' · ')+(p.y?` · <span class="nw">${p.y} there</span>`:''),AVAIL?avSub(p):b&&b[1]?`Busiest: ${E(b[0])}, ${b[1]}&nbsp;min`:''].filter(Boolean).join('<br>');
    return `<details class="card pc" id="p-${p.s}" data-s="${p.s}"><summary><span class="pc-t"><b>${E(p.l)}</b></span><span class="rnk">${p.rk?`Rank <b>${p.rk}</b>`:''}</span><span class="pc-a"></span><span class="pc-t pc-s"><small>${sub}</small></span>`+
      `<span class="fgs">${AVAIL?avFigs(p):fig('⏳ Average<br>queue',p.avg,' min',p.lv)+fig('🛠️ Average<br>availability',p.av,'%',p.avl)+fig('🎢 Rides<br>opened',p.r.length,'','n')}</span>`+
      '</summary><div class="pc-b"></div></details>';}
  /* the attraction's averages, in the standard heat map (heat.js), coloured as on its card */
  const AV=v=>v>=95?'quiet':v>=85?'moderate':v>=70?'busy':'vbusy'; /* same bands as avail_level in build.py */
  function maps(p){const T=p.ht;if(!T)return FC(p)?'<p class="sub">There is no hour-by-hour forecast, because the attraction doesn\'t publish its opening hours.</p>':'<p class="sub">No readings during opening hours yet, so there are no heat maps to show.</p>';
    const H=T.h,gap=H.some(x=>(!AVAIL&&x[2]==null)||x[4]==null);
    const c=i=>H.map(x=>x[i]),M=HeatMap.map({h:c(0),fa:c(4),lq:LV,la:AV,exact:1,name:p.l,...(AVAIL?{}:{fq:c(2)}),...(FC(p)?{}:{a:c(3),...(AVAIL?{}:{q:c(1)})})});
    return M+`<p class="sub">${AVAIL?'':'⏳ is the average queue in minutes and '}🛠️ is ride availability in %, across ${FC(p)?'the rides we expect to open':"the attraction's rides"}, by hour. `+
      (FC(p)?'Availability is learned from recent days, so it looks much the same from one day to the next until we have more history.':"Solid is actual and pale is our forecast. The day's average availability also counts rides that closed early.")+
      `${gap?` Blank means no data yet.`:''}</p>`;}
  const WX={sun:'☀️ Sunny',fair:'🌤️ Mostly sunny',partly:'⛅ Sunny spells',cloudy:'☁️ Cloudy',rain:'🌧️ Rain',sleet:'🌨️ Sleet',snow:'❄️ Snow',storm:'⛈️ Thunderstorms',fog:'🌫️ Fog'}; /* as in FORECAST_JS */
  /* availability day by day: the last 7 days solid, then our forecast for the week ahead, pale. A box opens that day */
  function strip(p){const row=(l,v,fc)=>v&&v.length?`<h4 class="wk-h">${l}</h4><div class="wk">${v.map(([d,x,u])=>{const D=new Date(d+'T12:00'),t=`${D.toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'})} · `+(x==null?(fc?'closed':'closed or no data'):x==='TBC'?'hours not announced yet':`${fc?'forecast ':''}${x}% available`),
      b=`<small>${D.toLocaleDateString('en-GB',{weekday:'short'})}<br>${D.getDate()}</small><i class="${x==null||x==='TBC'?'no':(fc?'fc-p bd-':'bg-')+AV(x)}">${x==null?'–':x==='TBC'?x:x+'%'}</i>`;
      return u?`<a href="${u}.html#${encodeURIComponent(p.s)}" title="${t}">${b}</a>`:`<span title="${t}">${b}</span>`;}).join('')}</div>`:'';
    return row('Last 7 days',p.wk)+row('Our forecast for the next 7 days',p.nx,1);}
  function fillAvail(p,row){const L=p.lost||[];return strip(p)+'<dl class="pc-dl">'+(FC(p)?
      (p.risk.length?row('Most likely to have delays',p.risk.map(E).join(', ')):'')+(p.wx?row('Weather',WX[p.wx[0]]||''):''):
      row('Temporary delays',p.down[0]?`${n(p.down[0],'ride')}, ${L[0]} in total`:'None')+
      row(LATEST?'Usually runs, not opened today':'Usually runs, closed all day',p.shut.length?p.shut.map(E).join(', '):'None')+
      (L[2]?row('Opened late or closed early',L[2]+' in total'):''))+'</dl>'+
      (p.off&&p.off.length?`<details class="sf"><summary>${n(p.off.length,'planned closure')}, not counted</summary><p class="sub">${p.off.map(E).join(', ')}</p></details>`:'')+
      (p.learn?'<p class="sub">We are still learning this attraction, so rides that have not opened yet count as planned closures.</p>':'');}
  function fill(d,p){const el=d.querySelector('.pc-b'),row=(k,v)=>`<dt>${k}</dt><dd>${v}</dd>`;if(el.firstChild)return;
    el.innerHTML=maps(p)+(AVAIL?fillAvail(p,row):'<dl class="pc-dl">'+(FC(p)?
      (p.peak?row('Busiest hour',`${p.peak[1]}, about ${p.peak[0]} min`):'')+(p.why.length?row('What affects it',p.why.join(', ')):'')+(p.wx?row('Weather',WX[p.wx[0]]||''):''):
      (p.ht&&p.ht.f!=null?row('Forecast availability',p.ht.f+'%'):'')+
      row('Peak average queue',`${p.peak[0]} min at ${p.peak[1]}`)+
      row('Temporary delays',p.down[0]?`${n(p.down[0],'ride')}, ${p.down[1]} min in total`:'None')+
      (p.wx?row('Weather',`${p.wx[0]===p.wx[1]?'':p.wx[0]+'° to '}${p.wx[1]}°C, ${p.wx[2]?p.wx[2]+' mm rain':'dry'}`):''))+'</dl>')+
      `<details class="sf rl"><summary>${p.r.length===1?'Heat maps for its 1 ride':`All ${p.r.length} rides: heat maps for each`}</summary><div class="rls"><p class="sub">Loading…</p></div></details>`+
      (p.pl?`<a class="dopen" href="../day.html?p=${encodeURIComponent(p.s)}&d=${p.d.slice(9,19)}">🗓️ Plan this day →</a>`:'')+
      `<a class="dopen" href="../parks/${encodeURIComponent(p.s)}.html">${LATEST?'Queue times now and best times to ride':'Open the attraction page'} →</a>`;}
  /* every ride's heat maps, fetched when the list is first opened */
  const get=u=>HeatMap.get((AVAIL?'../days/':'')+u+'?v='+BUILT);
  /* the ride list's order: the visitor's choice, kept for every attraction and day (Daz, 23 Dec) */
  const ORD={pop:'Popularity',az:'A to Z',area:'By area'};let ord='pop';try{const o=localStorage.getItem('qt_rideorder');if(ORD[o])ord=o;}catch(e){}
  function rideRow(p,r,D){const x=D.r[r[0]]||[[],[],[],[],null,null,null,0];
    /* r on the availability pages: name, minutes running, minutes of delays, % over 7 days, 1 = never opened, 2 = delayed now */
    if(AVAIL)return HeatMap.ride({n:r[0],u:`../ride.html?p=${encodeURIComponent(p.s)}&r=${encodeURIComponent(r[0])}`,av1:1,av:r[4]===1?0:x[5],fa:x[6],m:HeatMap.saved(D.h,x,r[0],FC(p),1),
      x:FC(p)?'':(r[4]===1?(LATEST?'Not opened today':'Closed all day'):`Ran for ${(r[1]/60).toFixed(1)} hours, ${r[4]===2?'delayed now':r[2]?r[2]+' min of delays':'no delays'}`)+(r[3]==null?'':` · ${r[3]}% over 7 days`)},FC(p));
    return HeatMap.ride({n:r[0],u:`../ride.html?p=${encodeURIComponent(p.s)}&r=${encodeURIComponent(r[0])}`,q:r[1],fq:x[4],av:x[5],fa:x[6],ra:x[7],m:HeatMap.saved(D.h,x,r[0],FC(p))},FC(p));}
  function drawRides(el){const {p,D,O}=el._r,o=n=>O[n]||[0,''],nm0=r=>r[0].replace(/^[^\p{L}\p{N}]+/u,''),az=(a,b)=>nm0(a).localeCompare(nm0(b),'en',{numeric:true}),pop=(a,b)=>(o(a[0])[0]||1e4)-(o(b[0])[0]||1e4)||(b[1]||0)-(a[1]||0)||az(a,b),
      rs=[...p.r].sort(ord==='az'?az:pop),areas=[...new Set(rs.map(r=>o(r[0])[1]))].filter(Boolean).sort((a,b)=>a.localeCompare(b));
    el.querySelectorAll('.rso button').forEach(b=>{b.setAttribute('aria-pressed',b.dataset.o===ord);if(b.dataset.o==='area')b.hidden=areas.length<2;});
    const row=r=>rideRow(p,r,D),of=a=>rs.filter(r=>o(r[0])[1]===a);
    if(ord==='area'&&areas.length>1)el.querySelector('.rlist').innerHTML=[...areas,''].map(a=>{const v=of(a);return v.length?`<h4 class="rar">${E(a||'Other rides')}<small>${n(v.length,'ride')}</small></h4>${v.map(row).join('')}`:'';}).join('');
    else el.querySelector('.rlist').innerHTML=rs.map(row).join('');
  }
  function rides(d,p){const el=d.querySelector('.rls');if(d._ok)return;
    Promise.all([get(p.d),get('order/'+p.d.split('/')[1]).catch(()=>null)]).then(([j,O])=>{d._ok=1;el._r={p,D:j[p.s]||{h:[],r:{}},O:O&&O[p.s]||{}};
      el.innerHTML=(p.r.length>1&&O?`<div class="rso" role="group" aria-label="Order of the rides">${Object.entries(ORD).map(([k,v])=>`<button type="button" data-o="${k}">${v}</button>`).join('')}</div>`:'')+
        `<p class="sub">${HeatMap.key({fc:FC(p),av:AVAIL})}</p>`+'<div class="rlist"></div>';drawRides(el);})
      .catch(()=>{el.innerHTML='<p class="sub">The rides could not be loaded. Close this list and open it again to retry.</p>';});}
  $('dlist').addEventListener('click',e=>{const b=e.target.closest('.rso button');if(!b)return;ord=b.dataset.o;try{localStorage.setItem('qt_rideorder',ord);}catch(x){}
    document.querySelectorAll('.rls').forEach(el=>{if(el._r)drawRides(el);});});
  /* best first: each attraction's place for availability plus its place for average queue, counted equally; ties go to the shorter
     queue. With only one ride open there is too little to rank, so those go after the rest, then those with no availability figure (Daz, 22 Dec) */
  /* p.rk = "1 of 4", its place among the ranked ones, shown on its card */
  function best(ps){const g=p=>p.av==null?2:p.r.length<2?1:0;
    if(AVAIL){ /* highest availability first, then the better week */
      const top=ps.filter(p=>!g(p)).length;return ps.map(p=>p).sort((a,b)=>g(a)-g(b)||b.av-a.av||(b.w||0)-(a.w||0)||a.l.localeCompare(b.l)).map((p,i)=>{p.rk=g(p)?'':`${i+1} of ${top}`;return p;});}
    const
      place=(p,f)=>ps.filter(x=>g(x)===g(p)&&f(x)<f(p)).length,sum=p=>place(p,x=>-x.av)+place(p,x=>x.avg);
    return ps.map(p=>[g(p),sum(p),p]).sort((a,b)=>a[0]-b[0]||a[1]-b[1]||a[2].avg-b[2].avg||a[2].l.localeCompare(b[2].l)).map((x,i)=>{x[2].rk=x[0]?'':`${i+1} of ${ps.filter(p=>!g(p)).length}`;return x[2];});}
  /* the country's own figure: ride time available out of the ride time due, over every attraction open that day */
  const total=ps=>{const v=ps.filter(p=>p.hh&&!p.fc),b=v.reduce((s,p)=>s+p.hh[1],0);return b?Math.round(Math.min(100,100*v.reduce((s,p)=>s+p.hh[0],0)/b)):null;};
  function show(slug){
    const HOW=AVAIL?'Highest ride availability first':'Best mix of high availability and short queues first';
    const ps=PARKS.filter(p=>p.c===country),L=$('dlist');
    if(ps.length&&FCAST){
      const on=best(ps.filter(p=>!p.no)),no=ps.filter(p=>p.no).sort((a,b)=>a.l.localeCompare(b.l));
      $('dname').textContent=nm(country);$('dlead').textContent=`Forecast · ${nm(country)}: ${n(on.length,'attraction')} with a forecast`;
      L.innerHTML=(on.length?`<p class="dh"><b>This is our forecast, not live times.</b> ${HOW}. Tap one for its rides.</p>`+on.map(card).join(''):'')+
        (no.length?`<p class="dh"><b>No forecast for this day</b></p>`+no.map(card).join(''):'');
    }else if(ps.length){
      const no=ps.filter(p=>p.no),tt=AVAIL?total(ps):null;
      $('dname').textContent=nm(country);$('dlead').textContent=AVAIL?`${nm(country)}: ${tt==null?n(ps.length,'attraction'):`${tt}% of ride time ${LATEST?'available so far today':'was available'}`}`:`${nm(country)}: ${n(ps.length,'attraction')} with queue times`;
      /* attractions still to open today come last, with today's forecast (Daz, 23 Dec) */
      const on=best(ps.filter(p=>!p.fc&&!p.no)),yd=best(ps.filter(p=>p.fc)),how=HOW;
      L.innerHTML=(on.length?`<p class="dh">${how}. Tap one for its day.</p>`+on.map(card).join(''):'')+
        (yd.length?`<p class="dh"><b>Not open yet today, so this is our forecast.</b> ${how}.</p>`+yd.map(card).join(''):'')+
        (no.length?`<p class="dh"><b>No availability figure</b></p>`+no.map(card).join(''):'');
    }else{ /* nothing picked, or nothing recorded there that day: countries, not a wall of attractions */
      const by={};PARKS.forEach(p=>(by[p.c]=by[p.c]||[]).push(p));
      const cs=Object.keys(by).sort((a,b)=>FAR.includes(a)-FAR.includes(b)||by[b].length-by[a].length||a.localeCompare(b));
      $('dname').textContent=nm(country==='All'?'All countries':country);$('dlead').textContent=FCAST?`Forecast · ${n(PARKS.filter(p=>!p.no).length,'attraction')} with a forecast`:`${n(PARKS.length,'attraction')} with ${AVAIL?'readings':'queue times'}`;
      L.innerHTML=`<p class="dh">${country==='All'?'':`No readings in ${E(nm(country))} for this day. `}Choose a country:</p>`+cs.map(c=>`<button type="button" class="card dgo" data-c="${E(c)}"><span class="dq n">${by[c].length}</span>`+
        `<span class="pc-t"><b>${E(nm(c))}</b><small>${by[c].length===1?E(by[c][0].l):'attractions'}</small></span><span class="pc-a"></span></button>`).join('');
    }
    const d=slug&&$('p-'+slug);if(d){d.open=true;d.scrollIntoView({block:'start'});}links();}
  function route(){let h='';try{h=decodeURIComponent(location.hash.slice(1)).replace(/^av-/,'');}catch(e){}
    const p=PARKS.find(x=>x.s===h);let s='';try{s=localStorage.getItem('qt_country')||'';}catch(e){}
    country=p?p.c:h==='All'||has(h)?h:h&&/^[A-Z]/.test(h)?h:s||'All';show(p&&p.s);}
  $('dlist').addEventListener('click',e=>{const b=e.target.closest('.dgo');if(!b)return;country=b.dataset.c;save(country);history.pushState(null,'','#'+encodeURIComponent(country));show();scrollTo(0,0);});
  /* one attraction open at a time */
  $('dlist').addEventListener('toggle',e=>{const d=e.target;if(d.matches('.rl')){if(d.open)rides(d,PARKS.find(p=>p.s===d.closest('.pc').dataset.s));return;}if(!d.matches('details.pc'))return;
    if(d.open){document.querySelectorAll('#dlist details.pc[open]').forEach(x=>{if(x!==d)x.open=false;});fill(d,PARKS.find(p=>p.s===d.dataset.s));setHash(d.dataset.s);
      const y=d.getBoundingClientRect().top;if(y<0)d.scrollIntoView({block:'start'});}
    else if(!document.querySelector('#dlist details.pc[open]'))setHash(country);},true);
  addEventListener('hashchange',route);addEventListener('popstate',route);
  if(document.readyState==='loading')addEventListener('DOMContentLoaded',route);else route();
})();
