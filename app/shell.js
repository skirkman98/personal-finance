/* Personal Finance shell: theme, the four tabs, and a tiny client for the local service. Loaded by every screen.
   window.__household.ready resolves with the session ({token, configured, demo}) or null when not served by the service. */
(function(){
  var H=window.__household={session:null};

  /* Theme: follow the computer unless the person chose Light or Dark. Applied first so the page never flashes the wrong colors. */
  var KEY='pf.theme';
  function stored(){try{var v=localStorage.getItem(KEY);return v==='light'||v==='dark'?v:'system';}catch(e){return 'system';}}
  function applyTheme(t){var r=document.documentElement;if(t==='light'||t==='dark')r.setAttribute('data-theme',t);else r.removeAttribute('data-theme');}
  applyTheme(stored());
  H.theme={get:stored,set:function(t){try{if(t==='system')localStorage.removeItem(KEY);else localStorage.setItem(KEY,t);}catch(e){}applyTheme(t);drawToggle();}};

  H.ready=fetch('/api/session').then(function(r){return r.ok?r.json():null;}).then(function(s){H.session=s;return s;}).catch(function(){return null;});
  H.api=function(method,url,body){
    return H.ready.then(function(s){
      if(!s)throw new Error('The Personal Finance service is not running.');
      var o={method:method,headers:{'X-Household-Token':s.token}};
      if(body!==undefined){o.headers['Content-Type']='application/json';o.body=JSON.stringify(body);}
      return fetch(url,o).then(function(r){return r.json().then(function(j){if(!r.ok){var e=new Error(j.error||'Request failed');e.code=j.code;throw e;}return j;});});
    });
  };
  H.bundle=function(){return H.api('GET','/api/bundle');};
  /* Demo can be switched in another window. A page that still thinks otherwise reloads before it can mix the two. */
  H.sameMode=function(){
    return H.ready.then(function(s){
      if(!s)return true;
      return fetch('/api/session').then(function(r){return r.json();}).then(function(now){if(now.demo===s.demo)return true;location.reload();return false;},function(){return true;});
    });
  };
  window.addEventListener('focus',function(){H.sameMode();});

  var ITEMS=[['/','Home','Home'],['/networth','Net Worth','Net Worth'],['/spending','Income & Spending','Spending'],['/retirement','Retirement','Retirement']];
  function path(){var p=location.pathname.replace(/\/+$/,'')||'/';return p==='/finance'?'/networth':p;}
  function drawToggle(){
    var box=document.getElementById('hh-theme');if(!box)return;
    var cur=stored();box.textContent='';
    [['system','Auto'],['light','Light'],['dark','Dark']].forEach(function(o){
      var b=document.createElement('button');b.type='button';b.textContent=o[1];
      b.setAttribute('aria-pressed',String(cur===o[0]));
      b.title=o[0]==='system'?'Match this computer\'s setting':'Always '+o[1].toLowerCase();
      b.onclick=function(){H.theme.set(o[0]);};box.appendChild(b);
    });
  }
  function mount(s){
    if(document.getElementById('hh-bar'))return;
    var bar=document.createElement('header');bar.id='hh-bar';
    var inn=document.createElement('nav');inn.className='hh-in';inn.setAttribute('aria-label','Personal Finance');
    var brand=document.createElement('span');brand.className='hh-brand';brand.textContent='Personal Finance';inn.appendChild(brand);
    ITEMS.forEach(function(it){var a=document.createElement('a');a.href=it[0];a.textContent=it[1];if(it[0]===path())a.setAttribute('aria-current','page');inn.appendChild(a);});
    var sp=document.createElement('span');sp.className='hh-sp';inn.appendChild(sp);
    if(s&&s.demo){
      var d=document.createElement('span');d.className='hh-demo';d.textContent='Demo data';
      var x=document.createElement('button');x.type='button';x.textContent='Exit demo';
      x.onclick=function(){H.api('POST','/api/demo',{on:false}).then(function(){location.href='/';});};
      d.appendChild(x);inn.appendChild(d);
    }
    var t=document.createElement('div');t.id='hh-theme';t.className='hh-theme';t.setAttribute('role','group');t.setAttribute('aria-label','Appearance');inn.appendChild(t);
    bar.appendChild(inn);document.body.insertBefore(bar,document.body.firstChild);drawToggle();
    /* phone layout: the same four tabs as a bar along the bottom (CSS shows it only on narrow screens) */
    var tabs=document.createElement('nav');tabs.id='hh-tabs';tabs.setAttribute('aria-label','Tabs');
    ITEMS.forEach(function(it){var a=document.createElement('a');a.href=it[0];a.textContent=it[2];if(it[0]===path())a.setAttribute('aria-current','page');tabs.appendChild(a);});
    document.body.appendChild(tabs);
  }
  H.ready.then(function(s){if(s)mount(s);});   /* only inside the Personal Finance app: no bar on a plain web copy */
})();
