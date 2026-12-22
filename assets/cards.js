/* attraction pages: folded cards, sort buttons for the queue list, and the month behind the crowd forecast */
(function(){
  const $=s=>document.querySelector(s),all=s=>[...document.querySelectorAll(s)],E=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  /* the page may be a few minutes old, so put the clock right straight away */
  all('[data-tz]').forEach(e=>{try{e.textContent=new Date().toLocaleTimeString('en-GB',{timeZone:e.dataset.tz,hour:'2-digit',minute:'2-digit'});}catch(x){}});
  /* the page reloads itself when new readings arrive, so remember which cards were open during this visit */
  const K='qt_cards_'+SLUG,cards=all('details.pc');let open=null;try{open=JSON.parse(sessionStorage.getItem(K));}catch(e){}
  cards.forEach(d=>{if(open)d.open=open.includes(d.id);
    d.addEventListener('toggle',()=>{try{sessionStorage.setItem(K,JSON.stringify(cards.filter(x=>x.open).map(x=>x.id)));}catch(e){}});});
  /* one line on each closed card, taken from what is inside it so the two always agree */
  const line=(id,fn)=>{const c=$('#'+id);if(!c)return;const s=c.querySelector('summary small'),base=s.innerHTML,box=c.querySelector('.pc-b');
    const go=()=>{const t=fn(box);const v=t?E(t).replace(/\n/g,'<br>'):base;if(s.innerHTML!==v)s.innerHTML=v;};go();new MutationObserver(go).observe(box,{childList:true,subtree:true});};
  const nm=a=>a?a.textContent.replace(/\s*›\s*$/,'').trim():'';
  line('plan',b=>{const l=[...b.querySelectorAll('.dpl-r')].slice(0,2).map(e=>[e.querySelector('.dpl-nx')&&(e.querySelector('.dpl-go.on')?'🔒 Locked in':'Next'),nm(e.querySelector('.dpl-n a')),e.querySelector('.dpl-t').textContent]);
    return l.map(([nx,n,t],i)=>nx?`${nx}: ${n}`:`${i?'Then':'First'}: ${n} at ${t}`).join('\n');});
  /* the Queue times card names the ride at the top of "Best time to ride", folded or open, while the attraction is open today (Daz, 22 Dec) */
  const qt=$('#queues summary .pc-t'),pb=$('#plan .pc-b');
  if(qt&&pb){const el=document.createElement('small');el.className='pc-nx';el.hidden=true;qt.appendChild(el);
    const go=()=>{const r=pb.querySelector('.dpl-r'),n=r&&pb.querySelector('[data-s=from]')?nm(r.querySelector('.dpl-n a')):'';el.hidden=!n;if(!n)return;
      const w=r.dataset.w,go1=r.querySelector('.dpl-nx'),q=w==null?'':+w?`, ${w} min${go1?'':' now'}`:go1?', walk on':', walk on now'; /* its queue right now, as in the list below */
      const v=(r.querySelector('.dpl-go.on')?'🔒 Next ride, locked in: ':'We recommend: ')+`<b>${E(n)}</b>${go1?'':' at '+E(r.querySelector('.dpl-t').textContent)}${q}`;
      if(el.innerHTML!==v)el.innerHTML=v;};go();new MutationObserver(go).observe(pb,{childList:true,subtree:true});}
  /* queue times: the 8 most popular, the shortest queues, or by area */
  const rides=$('#queues .rides'),bar=$('.nowsort'),btn=$('#queues .now .showall'),N=8;
  if(rides&&bar&&btn){const orig=[...rides.children],cells=orig.filter(e=>e.classList.contains('ride'));let mode='pop',full=false;
    const num=(a,k)=>+a.dataset[k];
    const draw=()=>{let list=orig;rides.classList.toggle('flat',mode!=='area');
      if(mode!=='area')list=cells.slice().sort((a,b)=>num(a,'off')-num(b,'off')||(mode==='pop'?num(a,'rk')-num(b,'rk')||num(a,'w')-num(b,'w'):num(a,'w')-num(b,'w')||num(a,'rk')-num(b,'rk')));
      if(mode!=='area')orig.filter(e=>!cells.includes(e)).forEach(e=>rides.appendChild(e));
      list.forEach(e=>rides.appendChild(e));
      cells.forEach(e=>e.classList.remove('cut'));if(mode!=='area'&&!full)list.slice(N).forEach(e=>e.classList.add('cut'));
      btn.hidden=mode==='area'||cells.length<=N;btn.textContent=full?'Show fewer':`Show all ${cells.length} rides`;};
    if(!cells.some(a=>num(a,'rk')<999))bar.querySelector('[data-s=pop]').remove(),mode='short',bar.querySelector('[data-s=short]').classList.add('on');
    /* keep the visitor's choice for next time, at every attraction that has areas */
    try{const sv=localStorage.getItem('qt_sort'),b=sv&&bar.querySelector(`[data-s="${sv}"]`);if(b){mode=sv;bar.querySelectorAll('.chipbtn').forEach(x=>x.classList.toggle('on',x===b));}}catch(e){}
    bar.hidden=false;bar.addEventListener('click',e=>{const b=e.target.closest('[data-s]');if(!b)return;mode=b.dataset.s;try{localStorage.setItem('qt_sort',mode);}catch(x){}bar.querySelectorAll('.chipbtn').forEach(x=>x.classList.toggle('on',x===b));draw();});
    btn.addEventListener('click',()=>{full=!full;draw();if(!full)$('#queues').scrollIntoView({block:'start'});});
    const inp=$('#queues input[data-filter]');if(inp)inp.addEventListener('input',()=>rides.classList.toggle('srch',!!inp.value.trim()));
    draw();const my=$('#queues .mybar'),nw=$('#queues .now');if(my&&nw)nw.after(my);}
  /* crowd forecast: a tap opens the month */
  const fc=$('#forecast');
  function month(){const days=FC1.days.slice(0,35),D=d=>new Date(d+'T12:00:00'),pad=(D(days[0].d).getDay()+6)%7;
    const info=x=>`<b>${D(x.d).toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long'})}</b>${x.hours?` · open ${x.hours}`:''}<br>`+
      (x.open===false?(x.tbc?'Opening hours not announced yet.':'Closed.'):`${LVN[x.lv]}: ${[x.fam!=null?`👨‍👩‍👧 family rides ~${x.fam} min`:'',x.thr!=null?`⚡ thrill rides ~${x.thr} min`:''].filter(Boolean).join(', ')||`average queue ~${Math.round(x.wait)} min`}${x.why.length?' · '+E(x.why.join(', ')):''}${x.wx?`<br>${WXN[x.wx[0]][0]} ${WXN[x.wx[0]][1]} expected${x.wx[1]!=null?`, up to ${x.wx[1]}°C`:''}`:''}${x.av!=null?`<br>🛠️ Rides expected to run about ${x.av}% of the time`:''}`);
    openSheet(`<div class="mo"><h3>📅 Crowd forecast: the month ahead</h3><div class="sub">Expected average queue each day. Tap a day for more.</div><div class="mo-g">`+
      ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(x=>`<div class="mo-h">${x}</div>`).join('')+'<div></div>'.repeat(pad)+
      days.map((x,i)=>{const n=D(x.d).getDate();return `<button type="button" class="mo-d lv-bg-${x.open===false?'none':x.lv}" data-i="${i}"><b>${n===1?'1 '+D(x.d).toLocaleDateString('en-GB',{month:'short'}):n}</b><span>${x.open===false?(x.tbc?'–':'Closed'):'~'+Math.round(x.wait)+' min'}</span></button>`;}).join('')+
      `</div><p class="mo-i"></p><div class="legend"><span><i class="bg-quiet"></i>Quiet</span><span><i class="bg-moderate"></i>Moderate</span><span><i class="bg-busy"></i>Busy</span><span><i class="bg-vbusy"></i>Very busy</span>${days.some(x=>x.tbc)?'<span>– Hours not announced</span>':''}</div></div>`,'wide');
    const box=$('.msheet .mo'),pick=i=>{box.querySelectorAll('.mo-d').forEach(b=>b.classList.toggle('sel',+b.dataset.i===i));box.querySelector('.mo-i').innerHTML=info(days[i]);};
    box.querySelector('.mo-g').addEventListener('click',e=>{const b=e.target.closest('.mo-d');if(b)pick(+b.dataset.i);});pick(0);}
  /* a percentage opens ride by ride availability, which has no section of its own (Daz, 22 Dec) */
  const avc=$('#avail-fc');
  function avail(){openSheet('<div class="av-sh"></div>','wide');const box=$('.msheet .av-sh');box.appendChild(avc);$('.msheet').scrollTop=0;}
  /* on phones a day's hour by hour view takes over the pop-up, so offer the way back */
  if(avc)avc.addEventListener('click',()=>setTimeout(()=>{const s=$('.msheet');if(avc.isConnected||!s)return;
    s.insertAdjacentHTML('afterbegin','<button type="button" class="chipbtn av-bk">‹ All days</button>');s.querySelector('.av-bk').onclick=avail;},0));
  if(fc)fc.addEventListener('click',e=>{const a=avc&&e.target.closest('[data-av]');setTimeout(()=>a?avail():FC1&&month(),0);});
  const chip=$('#homechip');if(chip&&window.QTHome&&(QTHome.get()||{}).slug===SLUG)chip.remove();  /* the 🏠 button already goes there */
  /* links such as #dayplan open the card they point into */
  const jump=()=>{const id=decodeURIComponent(location.hash.slice(1));if(!id)return;if(id==='forecast'){addEventListener('load',()=>fc&&FC1&&month());return;}
    if(/^avail(-fc)?$/.test(id)&&avc){document.readyState==='complete'?avail():addEventListener('load',avail);return;}
    const el=document.getElementById(id);if(!el)return;for(let d=el.closest('details');d;d=d.parentElement.closest('details'))d.open=true;(el.closest('details.pc')||el).scrollIntoView({block:'start'});};
  jump();addEventListener('hashchange',jump);
})();
