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
  const q=(v,lv)=>`<span class="dq lv-${lv}">${v}<small>min</small></span>`;
  function card(p){const b=p.r[0];
    return `<details class="card pc" id="p-${p.s}" data-s="${p.s}"><summary>${q(p.avg,p.lv)}<span class="pc-t"><b>${E(p.l)}</b><small>${p.lvn}${p.av==null?'':` · availability <b class="av tx-${p.avl}">${p.av}%</b>`}${p.live?' · open now':''}${p.y===1?' · yesterday':p.y?' · '+p.y+' there':''}`+
      `${b&&b[1]?`<br>Busiest: ${E(b[0])}, ${b[1]}&nbsp;min`:''}</small></span><span class="pc-a"></span></summary><div class="pc-b"></div></details>`;}
  /* one heat map: hours across, what happened in solid colour, our forecast in pale boxes underneath (as on the ride heat maps) */
  const AV=v=>v>=95?'quiet':v>=85?'moderate':v>=70?'busy':'vbusy'; /* same bands as avail_level in build.py */
  function heat(H,ia,ic,lv,unit,what){
    const cell=(x,i,pale)=>{const v=x[i],t=`${x[0]}:00 · ${what} ${pale?'forecast':'actual'} `;
      return v==null?`<i class="no" title="${t}not known"></i>`:`<i class="${pale?'fc-p bd':'bg'}-${lv(v)}${v>99?' n3':''}" title="${t}${v}${unit}">${v}</i>`;};
    const row=(l,c,f)=>`<div class="dpl-g ${c}"><u>${l}</u>${H.map(f).join('')}</div>`;
    return `<div class="dhw"><div class="dpl-s dht" style="--n:${H.length}">`+row('','ax',x=>`<i>${x[0]}</i>`)+row('Actual','q',x=>cell(x,ia))+row('Forecast','q fr',x=>cell(x,ic,1))+'</div></div>';}
  function maps(p){const T=p.ht;if(!T)return '<p class="sub">No readings during opening hours yet, so there are no heat maps to show.</p>';
    const H=T.h,gap=H.some(x=>x[2]==null||x[4]==null);
    return `<h3>⏳ Average queue, in minutes</h3>${heat(H,1,2,LV,' min','average queue')}`+
      `<h3>🛠️ Ride availability, %</h3>${heat(H,3,4,AV,'%','ride availability')}`+
      `<p class="sub">Averages across the attraction's rides, by hour. The day's total also counts rides that closed early.${gap?' A blank box means no readings, or not enough history for a forecast.':''}</p>`;}
  function fill(d,p){const el=d.querySelector('.pc-b'),row=(k,v)=>`<dt>${k}</dt><dd>${v}</dd>`;if(el.firstChild)return;
    el.innerHTML=maps(p)+'<dl class="pc-dl">'+
      (p.av==null?'':row(p.y===1?'Availability yesterday':LATEST?'Availability today':'Availability that day',`<span class="tx-${p.avl}">${p.av}%</span>${p.ht&&p.ht.f!=null?`, forecast ${p.ht.f}%`:''}`))+
      row('Peak average queue',`${p.peak[0]} min at ${p.peak[1]}`)+
      row('Temporary delays',p.down[0]?`${n(p.down[0],'ride')}, ${p.down[1]} min in total`:'None')+
      (p.wx?row('Weather',`${p.wx[0]===p.wx[1]?'':p.wx[0]+'° to '}${p.wx[1]}°C, ${p.wx[2]?p.wx[2]+' mm rain':'dry'}`):'')+'</dl>'+
      `<details class="sf"><summary>All ${n(p.r.length,'ride')}</summary><table class="drt"><thead><tr><th>Ride</th><th class="n">Average</th><th class="n">Longest</th><th class="n">Delay</th></tr></thead><tbody>`+
      p.r.map(r=>`<tr><td><a href="../ride.html?p=${encodeURIComponent(p.s)}&r=${encodeURIComponent(r[0])}">${E(r[0])}</a></td><td class="n"><span class="chip lv-${LV(r[1])}">${r[1]}</span></td><td class="n">${r[2]}</td><td class="n">${r[3]||'–'}</td></tr>`).join('')+
      '</tbody></table><p class="sub">All times are in minutes. Tap a ride for its own page.</p></details>'+
      `<a class="dopen" href="../parks/${encodeURIComponent(p.s)}.html">${LATEST?'Queue times now and best times to ride':'Open the attraction page'} →</a>`;}
  function show(slug){
    const ps=PARKS.filter(p=>p.c===country),L=$('dlist');
    if(ps.length){
      $('dname').textContent=nm(country);$('dlead').textContent=`${nm(country)}: ${n(ps.length,'attraction')} with queue times`;
      /* attractions still to open today come last, with yesterday's figures (Daz, 22 Dec) */
      const on=ps.filter(p=>p.y!==1),yd=ps.filter(p=>p.y===1),tap=', busiest first. Tap one for its day.</p>';
      L.innerHTML=(on.length?'<p class="dh">Average queue '+(LATEST?'so far today':'that day')+tap+on.map(card).join(''):'')+
        (yd.length?'<p class="dh"><b>Not open yet today.</b> Yesterday\'s average queue'+tap+yd.map(card).join(''):'');
    }else{ /* nothing picked, or nothing recorded there that day: countries, not a wall of attractions */
      const by={};PARKS.forEach(p=>(by[p.c]=by[p.c]||[]).push(p));
      const cs=Object.keys(by).sort((a,b)=>FAR.includes(a)-FAR.includes(b)||by[b].length-by[a].length||a.localeCompare(b));
      $('dname').textContent=nm(country==='All'?'All countries':country);$('dlead').textContent=`${n(PARKS.length,'attraction')} with queue times`;
      L.innerHTML=`<p class="dh">${country==='All'?'':`No queue times in ${E(nm(country))} for this day. `}Choose a country:</p>`+cs.map(c=>`<button type="button" class="card dgo" data-c="${E(c)}"><span class="dq n">${by[c].length}</span>`+
        `<span class="pc-t"><b>${E(nm(c))}</b><small>${by[c].length===1?E(by[c][0].l):'attractions'}</small></span><span class="pc-a"></span></button>`).join('');
    }
    const d=slug&&$('p-'+slug);if(d){d.open=true;d.scrollIntoView({block:'start'});}links();}
  function route(){let h='';try{h=decodeURIComponent(location.hash.slice(1));}catch(e){}
    const p=PARKS.find(x=>x.s===h);let s='';try{s=localStorage.getItem('qt_country')||'';}catch(e){}
    country=p?p.c:h==='All'||has(h)?h:h&&/^[A-Z]/.test(h)?h:s||'All';show(p&&p.s);}
  $('dlist').addEventListener('click',e=>{const b=e.target.closest('.dgo');if(!b)return;country=b.dataset.c;save(country);history.pushState(null,'','#'+encodeURIComponent(country));show();scrollTo(0,0);});
  /* one attraction open at a time */
  $('dlist').addEventListener('toggle',e=>{const d=e.target;if(!d.matches('details.pc'))return;
    if(d.open){document.querySelectorAll('#dlist details.pc[open]').forEach(x=>{if(x!==d)x.open=false;});fill(d,PARKS.find(p=>p.s===d.dataset.s));setHash(d.dataset.s);
      const y=d.getBoundingClientRect().top;if(y<0)d.scrollIntoView({block:'start'});}
    else if(!document.querySelector('#dlist details.pc[open]'))setHash(country);},true);
  addEventListener('hashchange',route);addEventListener('popstate',route);
  if(document.readyState==='loading')addEventListener('DOMContentLoaded',route);else route();
})();
