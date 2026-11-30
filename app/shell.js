/* Personal Finance shell: shared navigation and a tiny client for the local service. Loaded by every page the service serves.
   window.__household.ready resolves with the session ({token, configured}) or null when the page is not served by the service. */
(function(){
  var H=window.__household={session:null};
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
  var ITEMS=[['/','Home'],['/finance','Net Worth & Spending'],['/retirement','Retirement Planning']];
  function mount(){
    if(document.getElementById('hh-bar'))return;
    var bar=document.createElement('nav');bar.id='hh-bar';bar.setAttribute('aria-label','Personal Finance');
    var brand=document.createElement('span');brand.className='hh-brand';brand.textContent='Personal Finance';bar.appendChild(brand);
    var here=location.pathname.replace(/\/+$/,'')||'/';
    ITEMS.forEach(function(it){var a=document.createElement('a');a.href=it[0];a.textContent=it[1];if(it[0]===here)a.setAttribute('aria-current','page');bar.appendChild(a);});
    document.body.insertBefore(bar,document.body.firstChild);
  }
  H.ready.then(function(s){if(s)mount();});   /* only inside the Personal Finance app: no bar on a plain web copy */
  var l=document.createElement('link');l.rel='stylesheet';l.href='/shell.css';document.head.appendChild(l);
})();
