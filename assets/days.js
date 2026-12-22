/* day pages: the attractions in the country picked on the main page's map, each opening in place (Daz, 22 Dec) */
(function(){
  const $=i=>document.getElementById(i),E=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
    nm=c=>CNAME[c]||c,has=c=>PARKS.some(p=>p.c===c),n=(k,w)=>`${k} ${w}${k===1?'':'s'}`,
    LV=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy',css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  let country='All',chart=null;
  const save=c=>{try{localStorage.setItem('qt_country',c);}catch(e){}};
  const setHash=h=>{history.replaceState(null,'','#'+encodeURIComponent(h));links();};
  /* the day before and after open on the same country or attraction */
  const links=()=>document.querySelectorAll('.dnav').forEach(a=>{a.href=a.href.split('#')[0]+location.hash;});
  const q=(v,lv)=>`<span class="dq lv-${lv}">${v}<small>min</small></span>`;
  function card(p){const b=p.r[0];
    return `<details class="card pc" id="p-${p.s}" data-s="${p.s}"><summary>${q(p.avg,p.lv)}<span class="pc-t"><b>${E(p.l)}</b><small>${p.lvn}${p.live?' · open now':''}`+
      `${b&&b[1]?`<br>Busiest: ${E(b[0])}, ${b[1]}&nbsp;min`:''}</small></span><span class="pc-a"></span></summary><div class="pc-b"></div></details>`;}
  function fill(d,p){const el=d.querySelector('.pc-b'),row=(k,v)=>`<dt>${k}</dt><dd>${v}</dd>`;
    if(!el.firstChild)el.innerHTML='<h3>Average queue through the day</h3><div class="chart"><canvas></canvas></div><dl class="pc-dl">'+
      row('Peak',`${p.peak[0]} min at ${p.peak[1]}`)+(p.quiet?row('Quietest',`around ${p.quiet}:00`):'')+
      row('Temporary delays',p.down[0]?`${n(p.down[0],'ride')}, ${p.down[1]} min in total`:'None')+
      (p.wx?row('Weather',`${p.wx[0]===p.wx[1]?'':p.wx[0]+'° to '}${p.wx[1]}°C, ${p.wx[2]?p.wx[2]+' mm rain':'dry'}`):'')+'</dl>'+
      `<details class="sf"><summary>All ${n(p.r.length,'ride')}</summary><table class="drt"><thead><tr><th>Ride</th><th class="n">Average</th><th class="n">Longest</th><th class="n">Delay</th></tr></thead><tbody>`+
      p.r.map(r=>`<tr><td><a href="../ride.html?p=${encodeURIComponent(p.s)}&r=${encodeURIComponent(r[0])}">${E(r[0])}</a></td><td class="n"><span class="chip lv-${LV(r[1])}">${r[1]}</span></td><td class="n">${r[2]}</td><td class="n">${r[3]||'–'}</td></tr>`).join('')+
      '</tbody></table><p class="sub">All times are in minutes. Tap a ride for its own page.</p></details>'+
      `<a class="dopen" href="../parks/${encodeURIComponent(p.s)}.html">${LATEST?'Queue times now and best times to ride':'Open the attraction page'} →</a>`;
    if(chart){chart.destroy();chart=null;}
    const cv=el.querySelector('canvas');if(!window.Chart){cv.parentNode.hidden=true;return;}
    cv.parentNode.hidden=false;const A=css('--accent');Chart.defaults.font.family='Outfit, system-ui, sans-serif';Chart.defaults.color=css('--mute');
    chart=new Chart(cv,{type:'line',data:{labels:p.tl.map(x=>x[0]),datasets:[{data:p.tl.map(x=>x[1]),borderColor:A,borderWidth:3,backgroundColor:A+'22',fill:true,pointRadius:0,pointHoverRadius:5,tension:.35}]},
      options:{maintainAspectRatio:false,animation:false,interaction:{mode:'index',intersect:false},plugins:{legend:{display:false},tooltip:{displayColors:false,callbacks:{label:x=>Math.round(x.raw)+' min'}}},
        scales:{x:{ticks:{maxTicksLimit:7,maxRotation:0},grid:{display:false}},y:{beginAtZero:true,suggestedMax:10,ticks:{maxTicksLimit:5},title:{display:true,text:'minutes'},grid:{color:css('--line')},border:{display:false}}}}});}
  function show(slug){
    const ps=PARKS.filter(p=>p.c===country),L=$('dlist');
    if(ps.length){
      $('dname').textContent=nm(country);$('dlead').textContent=`${nm(country)}: ${n(ps.length,'attraction')} with queue times`;
      L.innerHTML='<p class="dh">Average queue '+(LATEST?'so far today':'that day')+', busiest first. Tap one for its day.</p>'+ps.map(card).join('');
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
