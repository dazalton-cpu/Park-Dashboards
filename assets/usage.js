/* Anonymous counts of how the site is used, for Daz's private dashboard (/usage, see usage/README.md). Each page sends plain
   tallies such as "Alton Towers page opened". No cookies, no visitor or device ID, nothing that links one tally to another; so
   there is deliberately no way to count returning visitors. "Don't count me" is on the privacy page. Keep that page true if
   anything here changes. FEATURES comes from usage_features.json. */
(function(){
'use strict';
var OFF='qt_nocount',off=false;try{off=localStorage.getItem(OFF)==='1';}catch(e){}
document.querySelectorAll('[data-nocount]').forEach(function(b){var p=function(){b.textContent=off?'Count my visits again':"Don't count my visits";b.previousElementSibling.textContent=off?'Visits from this device are not counted.':'';};p();
  b.addEventListener('click',function(){off=!off;try{off?localStorage.setItem(OFF,'1'):localStorage.removeItem(OFF);}catch(e){}p();});});
if(window._going)return;                                   /* the home page is handing over to Your day, which does the counting */
var ua=navigator.userAgent;
if(navigator.webdriver||/bot|crawl|spider|slurp|headless|lighthouse|preview/i.test(ua))return;
var P=location.pathname,m,type=document.documentElement.hasAttribute('data-404')?'notfound':/^\/(index\.html)?$/.test(P)?'home':/^\/parks\//.test(P)?'park':P==='/ride.html'?'ride':P==='/day.html'?'day':
  P==='/days/today.html'?'today':/^\/days\/forecast-/.test(P)?'ahead':/^\/days\//.test(P)?'past':/^\/availability\//.test(P)?'avail':/^\/forecast\//.test(P)?'forecast':'other';
var group=/^(today|past|ahead)$/.test(type)?'days':type;
var q=[],seen={},timer=0,miss=null,lastTap=0;
function send(){clearTimeout(timer);timer=0;if(!q.length)return;var b=q.splice(0,40);if(!off)try{navigator.sendBeacon('/usage/count',JSON.stringify(b));}catch(e){}if(q.length)send();}
/* each thing counts once per page opened, however many times it is tapped */
function tally(k,n){var id=k+' '+n;if(seen[id])return;seen[id]=1;q.push([k,n]);if(!timer)timer=setTimeout(send,4000);}
var nav=(performance.getEntriesByType&&performance.getEntriesByType('navigation')[0]||{}).type||'navigate',fresh=nav==='navigate'||nav==='prerender'; /* a refresh or the back button isn't a new page */
var ref=document.referrer,entry=false;
try{var h=sessionStorage.getItem('qt_in');if(h!==null){sessionStorage.removeItem('qt_in');ref=h;}}catch(e){}
function host(u){try{return new URL(u).hostname.replace(/^(www|m|l|lm|out|old)\./,'').toLowerCase();}catch(e){return '';}}
var mine=location.hostname.replace(/^www\./,''),app=navigator.standalone===true||matchMedia('(display-mode: standalone)').matches;
function source(){var r=host(ref);if(!r)return app?'app':'direct';
  return /(^|\.)youtube\.com$|^youtu\.be$|youtube/.test(r)?'youtube':/(^|\.)google\./.test(r)||r==='com.google.android.googlequicksearchbox'?'google':/(^|\.)bing\.com$/.test(r)?'bing':/duckduckgo/.test(r)?'duckduckgo':/(^|\.)yahoo\./.test(r)?'yahoo':
    /(^|\.)(facebook\.com|fb\.me)$/.test(r)?'facebook':/(^|\.)instagram\.com$/.test(r)?'instagram':/(^|\.)tiktok\.com$/.test(r)?'tiktok':/(^|\.)reddit\.com$/.test(r)?'reddit':/^(t\.co|x\.com|twitter\.com)$/.test(r)?'x':r.slice(0,60);}
function device(){var pad=/iPad|Tablet/.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1)||(/Android/.test(ua)&&!/Mobile/.test(ua));return pad?'tablet':/iPhone|iPod|Android|Mobile/.test(ua)?'phone':'computer';}
function start(){
  if(fresh){
    entry=host(ref)!==mine;
    if(entry){tally('visit','all');tally('src',source());tally('dev',device());}
    tally('page',type);
    if((m=P.match(/^\/parks\/([a-z0-9-]+)\.html$/))){tally('park',m[1]+'|park');
      var i=document.querySelector('#info > summary');if(i&&/No live data/.test(i.textContent))tally('nodata',m[1]);}
    if(type==='ride'&&(m=new URLSearchParams(location.search).get('p')))tally('park',m+'|ride');
    if(type==='notfound')tally('lost',P.replace(/[^\w.\/-]/g,'').slice(0,60)||'/');
  }
  (window._tq||[]).forEach(function(x){tally(x[0],x[1]);});window._tq={push:function(x){tally(x[0],x[1]);}};
  send();}
/* features: taps, and choices made in menus and search boxes */
var F=FEATURES;
function hit(t){if(!t||!t.closest)return;F.forEach(function(f){if(f[1]!==group&&f[1]!=='any'&&f[1]!=='rides')return;var el=t.closest(f[2]);if(!el)return;
    if(el.tagName==='SUMMARY'&&el.parentNode.open)return;    /* closing it again */
    tally('feat',f[0]);
    if(f[0]==='dayopen')tally('park',el.parentNode.dataset.s+'|days');
    if(f[0]==='availpark')tally('park',el.parentNode.id.replace(/^av-/,'')+'|avail');});}
document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a[href]');lastTap=a&&a.origin!==location.origin?0:Date.now();
  if(!/^(SELECT|INPUT|OPTION)$/.test(e.target.tagName))hit(e.target);},true);
document.addEventListener('change',function(e){lastTap=Date.now();if(e.target.tagName==='SELECT'){hit(e.target);if(e.target.id==='fcpark')tally('park',e.target.value+'|forecast');}},true);
/* a search that finds nothing shows what people hoped to find. Only letters, spaces, & ' and - are kept, only the
   final wording, and nothing that looks like an email address or a long number */
document.addEventListener('input',function(e){var t=e.target,rides=t.dataset&&t.dataset.filter;if(t.id!=='dp-q'&&!rides)return;hit(t);
  setTimeout(function(){var v=t.value.trim().toLowerCase(),none=v.length>2&&![].some.call(document.querySelectorAll(rides?'#now-'+rides+' .ride':'.dp-o'),function(x){return (rides?x.dataset.n:x.textContent.toLowerCase()).indexOf(v)>=0;});
    var c=v.replace(/[^\p{L} &'’-]/gu,'').replace(/\s+/g,' ').trim().slice(0,30);miss=none&&c.length>2&&!/@|\d{4}/.test(v)?(rides?['missride',rides+'|'+c]:['miss',c]):null;},0);});
function settle(){if(miss){tally(miss[0],miss[1]);miss=null;}}
document.addEventListener('focusout',settle);
/* mistakes in our own pages */
addEventListener('error',function(e){if(!e.message||!e.filename||e.filename.indexOf(location.origin)!==0)return;tally('err',type+'|'+e.message.replace(/[^\w .,:'()\/-]/g,'').slice(0,80));});
/* leaving: straight after a tap on this page means they went on to another of our pages */
addEventListener('pagehide',function(){settle();if(fresh&&Date.now()-lastTap<5000){tally('on',type);if(entry)tally('von','all');}send();});
document.addEventListener('visibilitychange',function(){if(document.visibilityState==='hidden'){settle();send();}});
/* a page the browser only loaded in advance isn't counted until it is looked at */
function ready(){if(document.visibilityState==='visible')setTimeout(start,600);else document.addEventListener('visibilitychange',function w(){if(document.visibilityState!=='visible')return;document.removeEventListener('visibilitychange',w);start();});}
if(document.prerendering)document.addEventListener('prerenderingchange',ready,{once:true});else ready();
})();
