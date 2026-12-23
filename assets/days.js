/* day pages: the attractions in the country picked on the main page's map, each opening in place (Daz, 22 Dec) */
(function(){
  const $=i=>document.getElementById(i),E=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
    nm=c=>CNAME[c]||c,has=c=>PARKS.some(p=>p.c===c),n=(k,w)=>`${k} ${w}${k===1?'':'s'}`,
    LV=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy';
  let country='All';
  const save=c=>{try{localStorage.setItem('qt_country',c);}catch(e){}};
  const setHash=h=>{history.replaceState(null,'','#'+encodeURIComponent(h));links();};
  /* the day before and after open on the same country or attraction */
  const links=()=>document.querySelectorAll('.dnav').forEach(a=>{a.href=a.href.split('#')[0]+location.hash;});
  /* folded card: average queue, average availability and how many rides opened, each labelled (Daz, 22 Dec). The count shows when the
     averages rest on very little, as at Flamingo Land in winter */
  const fig=(l,v,u,lv)=>`<span class="fg"><small>${l}</small><b class="${v==null?'':'lv-'+lv}">${v==null?'Not known':v+u}</b></span>`;
  /* a day to come: the same card with our forecast in it, or why there isn't one (Daz, 22 Dec) */
  function fcCard(p){const b=p.r[0];
    if(p.no)return `<div class="card pc-no" id="p-${p.s}"><b>${E(p.l)}</b><small>${p.no}</small></div>`;
    return `<details class="card pc" id="p-${p.s}" data-s="${p.s}"><summary><span class="pc-t"><b>${E(p.l)}</b></span><span class="rnk">${p.rk?`<small>Forecast rank</small><b>${p.rk}</b>`:''}</span><span class="pc-a"></span>`+
      `<span class="pc-t pc-s"><small><span class="nw">${p.o}</span> · <span class="nw">${p.lvn} expected</span>${b&&b[1]?`<br>Busiest: ${E(b[0])}, about ${b[1]}&nbsp;min`:''}</small></span>`+
      `<span class="fgs">${fig('⏳ Forecast<br>queue',p.avg,' min',p.lv)}${fig('🛠️ Forecast<br>availability',p.av,'%',p.avl)}${fig('🎢 Rides<br>expected',p.r.length,'','n')}</span>`+
      '</summary><div class="pc-b"></div></details>';}
  function card(p){if(FCAST)return fcCard(p);const b=p.r[0],
      /* status right now (today's page only; the same badge as the attraction page, turning to "Open now" at the advertised opening),
         the hours and how busy it was (Daz, 22 Dec) */
      N=p.now,t=Date.now(),on=N&&N[2]&&t>=N[2]&&t<N[3],
      sub=[(N?`<span class="badge ${on?'lv-quiet':N[0]}">${on?'Open now':N[1]}</span> `:'')+[p.o,p.lvn+(p.y===1?' yesterday':'')].map(x=>`<span class="nw">${x}</span>`).join(' · ')+(p.y&&p.y!==1?` · <span class="nw">${p.y} there</span>`:''),b&&b[1]?`Busiest: ${E(b[0])}, ${b[1]}&nbsp;min`:''].filter(Boolean).join('<br>');
    return `<details class="card pc" id="p-${p.s}" data-s="${p.s}"><summary><span class="pc-t"><b>${E(p.l)}</b></span><span class="rnk">${p.rk&&p.y!==1?`Rank <b>${p.rk}</b>`:''}</span><span class="pc-a"></span><span class="pc-t pc-s"><small>${sub}</small></span>`+
      `<span class="fgs">${fig('⏳ Average<br>queue',p.avg,' min',p.lv)}${fig('🛠️ Average<br>availability',p.av,'%',p.avl)}${fig('🎢 Rides<br>opened',p.r.length,'','n')}</span>`+
      '</summary><div class="pc-b"></div></details>';}
  /* one heat map: hours across, what happened in solid colour, our forecast in pale boxes underneath (as on the ride heat maps) */
  const AV=v=>v>=95?'quiet':v>=85?'moderate':v>=70?'busy':'vbusy'; /* same bands as avail_level in build.py */
  function heat(H,ia,ic,lv,unit,what){
    const cell=(x,i,pale)=>{const v=x[i],t=`${x[0]}:00 · ${what} ${pale?'forecast':'actual'} `;
      return v==null?`<i class="no" title="${t}not known"></i>`:`<i class="${pale?'fc-p bd':'bg'}-${lv(v)}${v>99?' n3':''}" title="${t}${v}${unit}">${v}</i>`;};
    const row=(l,c,f)=>`<div class="dpl-g ${c}"><u>${l}</u>${H.map(f).join('')}</div>`;
    return `<div class="dhw"><div class="dpl-s dht" style="--n:${H.length}">`+row('','ax',x=>`<i>${x[0]}</i>`)+(FCAST?'':row('Actual','q',x=>cell(x,ia)))+row('Forecast','q fr',x=>cell(x,ic,1))+'</div></div>';}
  function maps(p){const T=p.ht;if(!T)return FCAST?'<p class="sub">There is no hour-by-hour forecast, because the attraction doesn\'t publish its opening hours.</p>':'<p class="sub">No readings during opening hours yet, so there are no heat maps to show.</p>';
    const H=T.h,gap=H.some(x=>x[2]==null||x[4]==null);
    if(FCAST)return `<h3>⏳ Forecast queue, in minutes</h3>${heat(H,1,2,LV,' min','average queue')}<h3>🛠️ Forecast ride availability, %</h3>${heat(H,3,4,AV,'%','ride availability')}`+
      `<p class="sub">Averages across the rides we expect to open, by hour. Availability is learned from recent days, so it looks much the same from one day to the next until we have more history.${gap?' A blank box means not enough history for a forecast.':''}</p>`;
    return `<h3>⏳ Average queue, in minutes</h3>${heat(H,1,2,LV,' min','average queue')}`+
      `<h3>🛠️ Ride availability, %</h3>${heat(H,3,4,AV,'%','ride availability')}`+
      `<p class="sub">Averages across the attraction's rides, by hour. The day's average availability also counts rides that closed early.${gap?' A blank box means no readings, or not enough history for a forecast.':''}</p>`;}
  const WX={sun:'☀️ Sunny',fair:'🌤️ Mostly sunny',partly:'⛅ Sunny spells',cloudy:'☁️ Cloudy',rain:'🌧️ Rain',sleet:'🌨️ Sleet',snow:'❄️ Snow',storm:'⛈️ Thunderstorms',fog:'🌫️ Fog'}; /* as in FORECAST_JS */
  function fill(d,p){const el=d.querySelector('.pc-b'),row=(k,v)=>`<dt>${k}</dt><dd>${v}</dd>`;if(el.firstChild)return;
    el.innerHTML=maps(p)+'<dl class="pc-dl">'+(FCAST?
      (p.peak?row('Busiest hour',`${p.peak[1]}, about ${p.peak[0]} min`):'')+(p.why.length?row('What affects it',p.why.join(', ')):'')+(p.wx?row('Weather',WX[p.wx[0]]||''):''):
      (p.ht&&p.ht.f!=null?row('Forecast availability',p.ht.f+'%'):'')+
      row('Peak average queue',`${p.peak[0]} min at ${p.peak[1]}`)+
      row('Temporary delays',p.down[0]?`${n(p.down[0],'ride')}, ${p.down[1]} min in total`:'None')+
      (p.wx?row('Weather',`${p.wx[0]===p.wx[1]?'':p.wx[0]+'° to '}${p.wx[1]}°C, ${p.wx[2]?p.wx[2]+' mm rain':'dry'}`):''))+'</dl>'+
      `<details class="sf rl"><summary>${p.r.length===1?'Heat maps for its 1 ride':`All ${p.r.length} rides: heat maps for each`}</summary><div class="rls"><p class="sub">Loading…</p></div></details>`+
      (p.pl?`<a class="dopen" href="../day.html?p=${encodeURIComponent(p.s)}&d=${p.d.slice(9,19)}">🗓️ Plan this day →</a>`:'')+
      `<a class="dopen" href="../parks/${encodeURIComponent(p.s)}.html">${LATEST?'Queue times now and best times to ride':'Open the attraction page'} →</a>`;}
  /* every ride's heat maps, fetched when the list is first opened. Colours, bands and 5-minute queues match the ride heat maps elsewhere */
  const R5=v=>Math.round(v/5+1e-7)*5,QL=ra=>w=>!w?'quiet':!ra||ra<10?LV(w):w/ra<=.25?'quiet':w/ra<=.5?'moderate':w/ra<=.75?'busy':'vbusy',
    RA=v=>v>=97?'quiet':v>=92?'moderate':v>=85?'busy':'vbusy';
  function rideMap(hs,x,name){const [q0,fq,aa,fa,,,,ra]=x,ql=QL(ra),r5=l=>l.map(v=>v==null?null:R5(v)),aq=r5(q0);
    const row=(l,vs,lv,u,what,pale,c)=>`<div class="dpl-g q${c||''}"><u>${l}</u>${hs.map((h,i)=>{const v=vs[i],t=`${E(name)} · ${h}:00 · ${what} `;
      return v==null?(vs===aq&&aa[i]===0?`<i class="hm-down" title="${t}not running"></i>`:`<i class="no" title="${t}not known"></i>`):`<i class="${pale?'fc-p bd':'bg'}-${lv(v)}${v>99?' n3':''}" title="${t}${v}${u}">${v}</i>`;}).join('')}</div>`;
    return `<div class="dhw"><div class="dpl-s dht rm" style="--n:${hs.length}"><div class="dpl-g ax"><u></u>${hs.map(h=>`<i>${h}</i>`).join('')}</div>`+
      (FCAST?'':row('⏳ Actual',aq,ql,' min','actual queue'))+row('⏳ Forecast',r5(fq),ql,' min','forecast queue',1,' fr')+
      (FCAST?'':row('🛠️ Actual',aa,RA,'%','actual availability',0,' gp'))+row('🛠️ Forecast',fa,RA,'%','forecast availability',1,FCAST?' gp':' fr')+'</div></div>';}
  const files={},get=u=>files[u]=files[u]||fetch(u+'?v='+BUILT).then(r=>{if(!r.ok)throw 0;return r.json();}).catch(e=>{delete files[u];throw e;});
  /* the ride list's order: the visitor's choice, kept for every attraction and day (Daz, 23 Dec) */
  const ORD={pop:'Popularity',az:'A to Z',area:'By area'};let ord='pop';try{const o=localStorage.getItem('qt_rideorder');if(ORD[o])ord=o;}catch(e){}
  function rideRow(p,r,D){const x=D.r[r[0]]||[[],[],[],[],null,null,null,0],f=(v,u)=>v==null?'':`<small>forecast ${v}${u}</small>`;
    return `<div class="rb"><a href="../ride.html?p=${encodeURIComponent(p.s)}&r=${encodeURIComponent(r[0])}">${E(r[0])}</a>`+
      (FCAST?`<div class="ra"><span>⏳ Forecast queue<br>${x[4]==null?'Not known':`<b class="chip lv-${QL(x[7])(x[4])}">${x[4]} min</b>`}</span>${x[6]==null?'':`<span>🛠️ Forecast availability<br><b class="chip lv-${RA(x[6])}">${x[6]}%</b></span>`}</div>`:`<div class="ra"><span>⏳ Average queue<br><b class="chip lv-${QL(x[7])(r[1])}">${r[1]} min</b>${f(x[4],' min')}</span>`+
      (x[5]==null?'':`<span>🛠️ Average availability<br><b class="chip lv-${RA(x[5])}">${x[5]}%</b>${f(x[6],'%')}</span>`)+'</div>')+`${x[1].length?rideMap(D.h,x,r[0]):''}</div>`;}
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
        '<p class="sub">⏳ is the queue in minutes, 🛠️ is the share of the hour the ride was running, in %. '+(FCAST?'':'Striped means not running. ')+'A blank box means '+(FCAST?'':'nothing recorded, or ')+'not enough history for a forecast.</p><div class="rlist"></div>';drawRides(el);})
      .catch(()=>{el.innerHTML='<p class="sub">The rides could not be loaded. Close this list and open it again to retry.</p>';});}
  $('dlist').addEventListener('click',e=>{const b=e.target.closest('.rso button');if(!b)return;ord=b.dataset.o;try{localStorage.setItem('qt_rideorder',ord);}catch(x){}
    document.querySelectorAll('.rls').forEach(el=>{if(el._r)drawRides(el);});});
  /* best first: each attraction's place for availability plus its place for average queue, counted equally; ties go to the shorter
     queue. With only one ride open there is too little to rank, so those go after the rest, then those with no availability figure (Daz, 22 Dec) */
  /* p.rk = "1 of 4", its place among the ranked ones, shown on its card */
  function best(ps){const g=p=>p.av==null?2:p.r.length<2?1:0,
      place=(p,f)=>ps.filter(x=>g(x)===g(p)&&f(x)<f(p)).length,sum=p=>place(p,x=>-x.av)+place(p,x=>x.avg);
    return ps.map(p=>[g(p),sum(p),p]).sort((a,b)=>a[0]-b[0]||a[1]-b[1]||a[2].avg-b[2].avg||a[2].l.localeCompare(b[2].l)).map((x,i)=>{x[2].rk=x[0]?'':`${i+1} of ${ps.filter(p=>!g(p)).length}`;return x[2];});}
  function show(slug){
    const ps=PARKS.filter(p=>p.c===country),L=$('dlist');
    if(ps.length&&FCAST){
      const on=best(ps.filter(p=>!p.no)),no=ps.filter(p=>p.no).sort((a,b)=>a.l.localeCompare(b.l));
      $('dname').textContent=nm(country);$('dlead').textContent=`Forecast · ${nm(country)}: ${n(on.length,'attraction')} with a forecast`;
      L.innerHTML=(on.length?`<p class="dh"><b>This is our forecast, not live times.</b> Best mix of high availability and short queues first. Tap one for its rides.</p>`+on.map(card).join(''):'')+
        (no.length?`<p class="dh"><b>No forecast for this day</b></p>`+no.map(card).join(''):'');
    }else if(ps.length){
      $('dname').textContent=nm(country);$('dlead').textContent=`${nm(country)}: ${n(ps.length,'attraction')} with queue times`;
      /* attractions still to open today come last, with yesterday's figures (Daz, 22 Dec) */
      const on=best(ps.filter(p=>p.y!==1)),yd=best(ps.filter(p=>p.y===1)),how='Best mix of high availability and short queues first';
      L.innerHTML=(on.length?`<p class="dh">${how}. Tap one for its day.</p>`+on.map(card).join(''):'')+
        (yd.length?`<p class="dh"><b>Not open yet today.</b> Yesterday's figures. ${how}.</p>`+yd.map(card).join(''):'');
    }else{ /* nothing picked, or nothing recorded there that day: countries, not a wall of attractions */
      const by={};PARKS.forEach(p=>(by[p.c]=by[p.c]||[]).push(p));
      const cs=Object.keys(by).sort((a,b)=>FAR.includes(a)-FAR.includes(b)||by[b].length-by[a].length||a.localeCompare(b));
      $('dname').textContent=nm(country==='All'?'All countries':country);$('dlead').textContent=FCAST?`Forecast · ${n(PARKS.filter(p=>!p.no).length,'attraction')} with a forecast`:`${n(PARKS.length,'attraction')} with queue times`;
      L.innerHTML=`<p class="dh">${country==='All'?'':`No queue times in ${E(nm(country))} for this day. `}Choose a country:</p>`+cs.map(c=>`<button type="button" class="card dgo" data-c="${E(c)}"><span class="dq n">${by[c].length}</span>`+
        `<span class="pc-t"><b>${E(nm(c))}</b><small>${by[c].length===1?E(by[c][0].l):'attractions'}</small></span><span class="pc-a"></span></button>`).join('');
    }
    const d=slug&&$('p-'+slug);if(d){d.open=true;d.scrollIntoView({block:'start'});}links();}
  function route(){let h='';try{h=decodeURIComponent(location.hash.slice(1));}catch(e){}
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
