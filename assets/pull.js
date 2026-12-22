/* Pull down to refresh, for the site opened from an iPhone or iPad home screen. Every browser, and Android's installed
   app, already has its own pull to refresh; only iOS drops it there, and navigator.standalone is true only there. */
(function(){
if(navigator.standalone!==true)return;
var GO=70,MAX=110;                       /* px the badge travels: far enough to refresh, and the furthest it goes */
var OWN='.mapbox,.msheet,.tilepop,.avpop,.fcpop,.maptip,input,select,textarea';  /* these keep their own touches */
var st=document.createElement('style');
st.textContent='.ptr{position:fixed;z-index:200;left:50%;top:env(safe-area-inset-top,0px);margin-left:-21px;width:42px;height:42px;border-radius:50%;background:#fff;color:#1166b3;box-shadow:0 4px 16px rgba(11,31,58,.35);display:grid;place-items:center;transform:translateY(-70px);visibility:hidden;pointer-events:none}'
 +'.ptr.back{transition:transform .22s ease-out,visibility 0s .22s}.ptr.on{visibility:visible}.ptr.on.back{transition:transform .22s ease-out}'
 +'.ptr svg{width:24px;height:24px;display:block;opacity:.45}.ptr.go svg{opacity:1}.ptr.spin svg{animation:ptrs .8s linear infinite}@keyframes ptrs{to{transform:rotate(360deg)}}'
 +'.ptr-m{position:absolute;top:50px;left:50%;transform:translateX(-50%);white-space:nowrap;background:#0b1f3a;color:#fff;font-size:13px;font-weight:600;padding:5px 12px;border-radius:999px}.ptr-m:empty{display:none}';
document.head.appendChild(st);
var el=document.createElement('div');el.className='ptr';el.setAttribute('role','status');
el.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.6-5.9"/><path d="M20.5 2.8v4.4h-4.4"/></svg><span class="ptr-m"></span>';
document.body.appendChild(el);
var icon=el.firstChild,msg=el.lastChild,x0=0,y0=0,d=0,track=false,pulling=false,busy=false;
function cls(c){el.className='ptr'+(c?' '+c:'');}
function put(y){el.style.transform='translateY('+y+'px)';}
function hide(){busy=pulling=track=false;d=0;msg.textContent='';icon.style.transform='';cls('back');put(-70);}
function atTop(t){                       /* the page, and any scrolling list under the finger, must already be at the top */
 if((window.scrollY||0)>0)return false;
 for(var n=t;n&&n!==document.body&&n.nodeType===1;n=n.parentElement)if(n.scrollTop>0)return false;
 return true;}
function refresh(){
 busy=true;msg.textContent='Refreshing…';icon.style.transform='';cls('on back go spin');put(14);
 /* check the connection first: a failed reload would leave a blank screen with no browser buttons */
 var ctl=window.AbortController?new AbortController():null,tm=setTimeout(function(){if(ctl)ctl.abort();},10000);
 fetch('/version.json?t='+Date.now(),{cache:'no-store',signal:ctl?ctl.signal:undefined}).then(function(r){if(!r.ok)throw 0;clearTimeout(tm);location.reload();})
 .catch(function(){clearTimeout(tm);msg.textContent='No connection. Try again.';cls('on back go');setTimeout(hide,2200);});}
document.addEventListener('touchstart',function(e){
 if(busy)return;
 if(e.touches.length!==1){if(pulling)hide();track=false;return;}
 var t=e.target;track=!(t.closest&&t.closest(OWN))&&atTop(t);
 x0=e.touches[0].clientX;y0=e.touches[0].clientY;d=0;},{passive:true});
document.addEventListener('touchmove',function(e){
 if(!track||busy)return;
 var dx=e.touches[0].clientX-x0,dy=e.touches[0].clientY-y0;
 if(!pulling){
  if(Math.abs(dx)<6&&Math.abs(dy)<6)return;
  if(dy<=Math.abs(dx)||!e.cancelable){track=false;return;}   /* scrolling up the page or swiping sideways */
  pulling=true;}
 if(e.cancelable)e.preventDefault();
 d=Math.min(MAX,Math.max(0,dy)*.5);
 cls('on'+(d>=GO?' go':''));put(d-56);icon.style.transform='rotate('+Math.round(d/GO*270)+'deg)';},{passive:false});
document.addEventListener('touchend',function(){if(!pulling){track=false;return;}pulling=track=false;if(d>=GO)refresh();else hide();},{passive:true});
document.addEventListener('touchcancel',function(){if(!busy)hide();},{passive:true});
addEventListener('pageshow',function(e){if(e.persisted)hide();});
})();
