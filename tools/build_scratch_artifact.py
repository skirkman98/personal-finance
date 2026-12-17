"""Build the UI scratch preview: the app's real screens on made-up sample data, as plain files for a claude.ai artifact.

Usage: python3 tools/build_scratch_artifact.py [OUT_DIR]   (default: a folder under the system temp dir; prints the path)
Then publish OUT_DIR's five files to the existing artifact with publish_files.
No personal data goes in: the bundle is app/sample/sample-bundle.json plus a generated history. Re-run after any change to app/.
"""
import json, os, random, re, shutil, sys, tempfile
from datetime import date, timedelta
APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), "pf-scratch-artifact")
os.makedirs(OUT, exist_ok=True)
META = ('<meta name="claude:search" content="Interactive UI preview of a personal finance app: Home, Net Worth, Income &amp; Spending and Retirement '
        'screens, filled with made-up sample accounts. Light, dark and auto themes, charts of net worth by account type, spending by category and '
        'a retirement planner. A scratch copy for leaving design comments, like a budgeting or net worth tracker dashboard.">')

def sub(s, old, new, count=1):
    assert s.count(old) >= 1, "missing: " + old[:70]
    if count == 1:
        assert s.count(old) == 1, "ambiguous (%d): %s" % (s.count(old), old[:70])
    return s.replace(old, new)

# ---------- made-up bundle: sample accounts + one illiquid account + a synthetic history ----------
b = json.load(open(APP + "/sample/sample-bundle.json"))
today = date(2026, 12, 16)
b["generated_at"] = today.isoformat()
b["accounts"].append({"id": "gallery-shares", "name": "Art Shares", "institution": "Gallery Fund", "kind": "illiquid", "balance": 47000.0,
                      "as_of": today.isoformat(), "manual": True})
rnd = random.Random(7)
start, full_from = date(2023, 12, 31), date(2023, 12, 31)   # complete history: previews the chart with no 'all accounts tracked' marker
days = [start + timedelta(days=i) for i in range((today - start).days + 1)]
def lerp(a, c, t): return a + (c - a) * t
rows, partial = [], []
n = len(days) - 1
walk = {"investment": 0.0, "retirement": 0.0}
for i, d in enumerate(days):
    t = i / n
    for k in walk: walk[k] = walk[k] * 0.97 + rnd.uniform(-1, 1) * (900 if k == "retirement" else 500)
    inv = lerp(21000, 42650, t) + walk["investment"]
    ret = lerp(52000, 96210, t) + walk["retirement"]
    art = 35500 if d < date(2024, 2, 5) else lerp(52000, 47000, (d - date(2024, 2, 5)).days / (today - date(2024, 2, 5)).days)
    if d == today: inv, ret, art = 42650.77, 96210.4, 47000.0
    r = {"date": d.isoformat(), "investment": round(inv, 2), "retirement": round(ret, 2), "illiquid": round(art, 2)}
    if d >= full_from:
        tt = (d - full_from).days / (today - full_from).days
        r.update(cash=round(lerp(17800, 23640.18, tt) + rnd.uniform(-600, 600), 2) if d != today else 23640.18,
                 credit=round(lerp(1500, 2342.53, tt), 2) if d != today else 2342.53, loan=0.0)
        if d != today: r["estimated"] = True
        rows.append(r)
    else:
        r.update(cash=0.0, credit=0.0, loan=0.0, estimated=True, known=["illiquid", "investment", "retirement"])
        partial.append(r)
b["history"], b["history_partial"] = rows, partial
if not partial: del b["history_partial"]
b["income"]["sources"][0].update(gross=4800.0, min_amount=2000.0, adds=[{"label": "401(k), 6%", "amount": 288.0}])   # lets the preview show gross to net
json.dump(b, open(OUT + "/sample-bundle.json", "w"), separators=(",", ":"))

# ---------- ui.css as is ----------
shutil.copy(APP + "/ui.css", OUT + "/ui.css")

# ---------- shell.js: no service, fixed demo session, links between the files ----------
s = open(APP + "/shell.js").read()
s = sub(s, "H.ready=fetch('/api/session').then(function(r){return r.ok?r.json():null;}).then(function(s){H.session=s;return s;}).catch(function(){return null;});",
        "H.ready=Promise.resolve({token:'scratch',configured:true,demo:true}).then(function(s){H.session=s;return s;});")
i, j = s.index("  H.api=function"), s.index("  var ITEMS=")
s = s[:i] + """  /* scratch preview: no service. The only data is the made-up sample bundle that sits next to this page. */
  H.api=function(method,url){
    if(method==='GET'&&url==='/api/bundle')return fetch('sample-bundle.json').then(function(r){return r.json();});
    if(url==='/api/retirement-store')return Promise.resolve({store:null});
    return Promise.reject(new Error('Not available in the scratch preview'));
  };
  H.bundle=function(){return H.api('GET','/api/bundle');};
  H.sameMode=function(){return Promise.resolve(true);};

""" + s[j:]
s = sub(s, "var ITEMS=[['/','Home','Home'],['/networth','Net Worth','Net Worth'],['/spending','Income & Spending','Spending'],['/retirement','Retirement','Retirement']];",
        "var ON_RET=window.__PAGE==='retirement',IDX=ON_RET?'index.html':'';\n  var ITEMS=[[IDX+'#home','Home','Home','home'],[IDX+'#networth','Net Worth','Net Worth','networth'],[IDX+'#spending','Income & Spending','Spending','spending'],['retirement.html','Retirement','Retirement','retirement']];")
s = sub(s, "function path(){var p=location.pathname.replace(/\\/+$/,'')||'/';return p==='/finance'?'/networth':p;}",
        "function path(){if(ON_RET)return 'retirement';var t=location.hash.slice(1);return ['home','networth','spending'].indexOf(t)<0?'home':t;}\n  function mark(){var p=path();document.querySelectorAll('#hh-bar nav a,#hh-tabs a').forEach(function(a){if(a.dataset.tab===p)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});}\n  window.addEventListener('hashchange',mark);")
s = sub(s, "var a=document.createElement('a');a.href=it[0];a.textContent=it[1];if(it[0]===path())a.setAttribute('aria-current','page');inn.appendChild(a);",
        "var a=document.createElement('a');a.href=it[0];a.dataset.tab=it[3];a.textContent=it[1];if(it[3]===path())a.setAttribute('aria-current','page');inn.appendChild(a);")
s = sub(s, "var a=document.createElement('a');a.href=it[0];a.textContent=it[2];if(it[0]===path())a.setAttribute('aria-current','page');tabs.appendChild(a);",
        "var a=document.createElement('a');a.href=it[0];a.dataset.tab=it[3];a.textContent=it[2];if(it[3]===path())a.setAttribute('aria-current','page');tabs.appendChild(a);")
s = sub(s, """      var d=document.createElement('span');d.className='hh-demo';d.textContent='Demo data';
      var x=document.createElement('button');x.type='button';x.textContent='Exit demo';
      x.onclick=function(){H.api('POST','/api/demo',{on:false}).then(function(){location.href='/';});};
      d.appendChild(x);inn.appendChild(d);""",
        "      var d=document.createElement('span');d.className='hh-demo';d.textContent='Scratch preview \\u00b7 sample data';inn.appendChild(d);")
s = sub(s, "H.ready.then(function(s){if(s)mount(s);});", "H.ready.then(function(s){if(!s)return;if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',function(){mount(s);});else mount(s);});")
open(OUT + "/shell.js", "w").write(s)

# ---------- index.html (Home, Net Worth, Income & Spending) ----------
h = open(APP + "/finance.html").read()
h = sub(h, '<link rel="manifest" href="/manifest.webmanifest">\n<link rel="apple-touch-icon" href="/icon-180.png">\n', "")
h = sub(h, "<title>Net Worth &amp; Spending</title>", "<title>Personal Finance \u00b7 UI scratch</title>\n" + META)
h = sub(h, '<script src="/shell.js"></script>', '<script src="shell.js"></script>')
h = sub(h, '<link rel="stylesheet" href="/ui.css">', '<link rel="stylesheet" href="ui.css">')
h = h.replace('href="/spending"', 'href="#spending"').replace('href="/networth"', 'href="#networth"').replace('href="/retirement"', 'href="retirement.html"').replace('href="/">Go to Home', 'href="#home">Go to Home')
h = sub(h, "tab:PATHS[location.pathname.replace(/\\/+$/,'')||'/']||'home'", "tab:(['home','networth','spending'].indexOf(location.hash.slice(1))>=0?location.hash.slice(1):'home')")
h = sub(h, '<button class="pri" data-act="demo-off">Exit demo</button>', '')
h = sub(h, "function connectService(){", "function connectService(){return Promise.resolve(true);}\nfunction connectServiceUnused(){")
i = h.index("function api(method,path,body){")
j = h.index("function connectService(){")
h = h[:i] + """function api(method,path,body){
  if(method==='GET'&&path==='/api/bundle')return fetch('sample-bundle.json').then(function(r){return r.json();});
  if(path==='/api/status')return Promise.resolve({status:{},items:[]});
  return Promise.reject(Object.assign(new Error('Not available in the scratch preview'),{code:'DEMO'}));
}
""" + h[j:]
i = h.index("if(/^(127\\.0\\.0\\.1|localhost|[a-z0-9.-]+\\.ts\\.net)$/.test(location.hostname)){\n  /* served by the local service")
j = h.index("window.__ledger=")
h = h[:i] + """state.service={token:'scratch',configured:true,demo:true};
loadFromService().then(function(){render();});
window.addEventListener('hashchange',function(){var t=location.hash.slice(1);state.tab=['home','networth','spending'].indexOf(t)<0?'home':t;render();window.scrollTo(0,0);});
""" + h[j:]
open(OUT + "/index.html", "w").write(h)

# ---------- retirement.html ----------
r = open(APP + "/retirement.html").read()
r = sub(r, '<link rel="stylesheet" href="/ui.css"><link rel="manifest" href="/manifest.webmanifest">\n<link rel="apple-touch-icon" href="/icon-180.png">\n', '<link rel="stylesheet" href="ui.css">\n')
r = sub(r, "<title>Retirement Planning</title>", "<title>Retirement \u00b7 UI scratch</title>\n" + META.replace("Home, Net Worth, Income &amp; Spending and Retirement screens", "Retirement planner screen"))
r = sub(r, '<script src="/shell.js"></script>', '<script>window.__PAGE="retirement"</script><script src="shell.js"></script>')
open(OUT + "/retirement.html", "w").write(r)
print("built", OUT)
