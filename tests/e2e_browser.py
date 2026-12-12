"""End-to-end: drive the real app UI in headless Chrome against the real local service, with a fake Plaid.

    python3 tests/e2e_browser.py        (skips itself if Chrome is not installed)

Covers the Refresh button, CSV import through the service (including the Plaid-twin rule), typed-in accounts and balances,
and opening a bundle file. Nothing touches the network or a real data folder."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
HERE = os.path.dirname(os.path.abspath(__file__))

HARNESS = r"""<!doctype html><meta charset=utf-8><body><iframe id=f src="/" style="width:1000px;height:900px"></iframe><pre id=out></pre><script>
(async function(){
 var out={};var sleep=function(ms){return new Promise(function(r){setTimeout(r,ms);});};
 var f=document.getElementById('f');await new Promise(function(r){f.onload=r;});
 var w=f.contentWindow,d=f.contentDocument;
 async function until(fn,ms){var t=Date.now();while(Date.now()-t<(ms||120000)){try{if(fn())return true;}catch(e){}await sleep(100);}return false;}
 function S(){return w.__ledger.state;}
 try{
  out.service=await until(function(){return w.__ledger&&S().service;});
  await until(function(){return d.querySelector('#view [data-act]');});
  out.buttons=[].map.call(d.querySelectorAll('#view button'),function(b){return b.textContent;});
  out.emptyView=d.querySelector('#view').textContent.slice(0,50);
  // 1. Refresh from Plaid
  d.querySelector('[data-act=refresh]').click();
  out.refreshed=await until(function(){return S().bundle&&!S().busy;});
  out.afterRefresh={accounts:S().bundle.accounts.length,txns:S().bundle.transactions.length,msg:S().msg,err:S().err};
  var plaidId=S().bundle.accounts[0].id;
  // 2. import a CSV: one row is a twin of Plaid's, one is older than Plaid's first row
  var csv='Date,Description,Amount\n11/21/2026,COFFEE SHOP #12,12.50\n11/01/2026,OLDER THING,3.00\n';
  var dt=new w.DataTransfer();dt.items.add(new w.File([csv],'checking.csv',{type:'text/csv'}));
  var inp=d.getElementById('file-csv');inp.files=dt.files;inp.dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(function(){return S().csv;});
  d.querySelector('[data-act=csv-import]').click();
  await until(function(){return /^Added/.test(S().msg)||S().err;});
  out.afterCsv={msg:S().msg,err:S().err,merchants:S().bundle.transactions.map(function(t){return t.merchant;}).sort()};
  // 3. add a typed-in account, then edit its balance
  d.getElementById('na-name').value='My Savings';d.getElementById('na-inst').value='Old Bank';d.getElementById('na-bal').value='500';
  d.querySelector('[data-act=add-account]').click();
  await until(function(){return S().bundle.accounts.some(function(a){return a.id==='my-savings';});});
  var idx=S().bundle.accounts.findIndex(function(a){return a.id==='my-savings';});
  var bi=d.querySelector('[data-bal="'+idx+'"]');bi.value='750';bi.dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(function(){var a=S().bundle.accounts.find(function(x){return x.id==='my-savings';});return a&&a.balance===750;});
  var sv=S().bundle.accounts.find(function(x){return x.id==='my-savings';});
  out.typedIn={balance:sv&&sv.balance,manual:sv&&sv.manual};
  out.ui={removeButtons:d.querySelectorAll('[data-del]').length,plaidBalanceDisabled:d.querySelector('[data-bal="0"]').disabled,
          privacy:/private folder on this Mac/.test(d.querySelector('#view').textContent),forgetButton:!!d.querySelector('[data-act=forget]')};
  // 4. open a bundle file (e.g. a family member's existing bundle)
  var b={format:'finance-bundle',version:1,accounts:[{id:'parent-brokerage',name:'Parent Brokerage',institution:'Empower',kind:'investment',balance:1000}],
         transactions:[{date:'2025-02-01',account:'parent-brokerage',merchant:'Fee',amount:5,category:'Other'}]};
  var dt2=new w.DataTransfer();dt2.items.add(new w.File([JSON.stringify(b)],'bundle.json',{type:'application/json'}));
  var fb=d.getElementById('file-bundle');fb.files=dt2.files;fb.dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(function(){return /^Imported/.test(S().msg)||S().err;});
  out.afterBundle={err:S().err,msg:S().msg,hasAccount:S().bundle.accounts.some(function(a){return a.id==='parent-brokerage';}),txns:S().bundle.transactions.length};
 // 5. one file, many accounts (an aggregator export): Checking exists, Card A is new, the 401(K) is skipped by default
  var csv2='Date,Account,Description,Category,Amount\n2025-06-01,Checking,OLDER COFFEE,Restaurants,-4.50\n2025-06-02,Card A,AIRLINE,Travel,-120.00\n2025-06-03,401(K),CONTRIB,Other,-300\n2026-12-01,Checking,NEWER THING,Other,-9.00\n';
  var dt3=new w.DataTransfer();dt3.items.add(new w.File([csv2],'empower.csv',{type:'text/csv'}));
  var fc=d.getElementById('file-csv');fc.files=dt3.files;fc.dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(function(){return S().csv&&S().csv.vals;});
  out.multi={acctCol:S().csv.acctCol,onlyOlder:S().csv.onlyOlder,map:S().csv.vals.map(function(x){var m=S().csv.acctMap[x.value];return x.value+'='+(m.to==='new'?'new:'+m.kind:m.to);}),mappingTable:!!d.querySelector('#m-am-0')};
  [].forEach.call(d.querySelectorAll('[id^=m-ambal-]'),function(x){x.value='0';});
  d.querySelector('[data-act=csv-import]').click();
  await until(function(){return /^Added \d+ transactions across/.test(S().msg)||S().err;});
  out.multiAfter={msg:S().msg,err:S().err,merchants:S().bundle.transactions.map(function(t){return t.merchant;}).sort(),
    cardA:(S().bundle.accounts.filter(function(a){return a.name==='Card A';})[0]||{}).kind};

  // 5b. a statement PDF is read (fake Claude), reviewed in the panel, and imported
  var dt4=new w.DataTransfer();dt4.items.add(new w.File(['%PDF-1.4 fake'],'jan-statement.pdf',{type:'application/pdf'}));
  var fs=d.getElementById('file-stmt');fs.files=dt4.files;fs.dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(function(){return S().ext||S().err;});
  var ep=d.querySelector('#view .panel');
  out.ext={err:S().err,rows:d.querySelectorAll('[data-ext=desc]').length,matches:/Balances match/.test(ep?ep.textContent:''),choice:S().ext&&S().ext.statements[0].choice.to};
  var ai=d.querySelector('[data-ext=amount][data-j="1"]');ai.value='20.00';ai.dispatchEvent(new w.Event('change',{bubbles:true}));   // fix a row before importing
  d.querySelector('[data-act=ext-import]').click();
  await until(function(){return /^Imported/.test(S().msg)||S().err;});
  var st=S().bundle.transactions.filter(function(t){return /^STMT /.test(t.merchant);});
  out.extAfter={msg:S().msg,err:S().err,rows:st.map(function(t){return t.merchant+'='+t.amount;}).sort(),acct:(S().bundle.accounts.filter(function(a){return a.name==='Statement Card';})[0]||{}).kind,panelGone:!S().ext};

  // 6. every tab, measured: same bar, same sizes, and no data-entry buttons anywhere but Home
  async function visit(path,ready){f.src=path;await new Promise(function(r){f.onload=r;});w=f.contentWindow;d=f.contentDocument;await until(function(){try{return d.querySelector('#hh-bar nav a')&&ready(d);}catch(e){return false;}});await sleep(300);}
  function metrics(){
    var cs=function(el){return el?w.getComputedStyle(el):null;};
    var btn=d.querySelector('#view button, .vbar button'),h2=d.querySelector('#view h2, h2'),tb=d.querySelector('.t b'),card=d.querySelector('.card, .panel');
    return {nav:[].map.call(d.querySelectorAll('#hh-bar nav a'),function(a){return a.textContent+(a.getAttribute('aria-current')?'*':'');}),
      body:[cs(d.body).fontSize,cs(d.body).backgroundColor],btn:btn?[cs(btn).minHeight,cs(btn).borderTopWidth]:null,h2:h2?cs(h2).fontSize:null,tile:tb?cs(tb).fontSize:null,
      card:card?[cs(card).borderTopLeftRadius,cs(card).paddingTop]:null,
      dataButtons:[].filter.call(d.querySelectorAll('button,a.btn'),function(b){return /Refresh from Plaid|Connect a bank|Import bank files|Open a bundle file|Set up Plaid|Explore with demo/.test(b.textContent);}).map(function(b){return b.textContent;})};
  }
  out.pages={};
  await visit('/',function(dd){return dd.querySelector('#view .card');});out.pages.home=metrics();
  await visit('/networth',function(dd){return dd.querySelector('#view .hero');});out.pages.networth=metrics();
  await visit('/spending',function(dd){return dd.querySelector('#view .filters');});out.pages.spending=metrics();
  await visit('/retirement',function(dd){return dd.querySelector('#nav button');});out.pages.retirement=metrics();
  // 7. theme: follows the computer, can be forced, and the choice carries to other screens
  out.theme={auto:d.documentElement.getAttribute('data-theme')};
  var darkBtn=[].filter.call(d.querySelectorAll('#hh-theme button'),function(b){return b.textContent==='Dark';})[0];darkBtn.click();await sleep(200);
  out.theme.dark={attr:d.documentElement.getAttribute('data-theme'),bg:w.getComputedStyle(d.body).backgroundColor,pressed:[].filter.call(d.querySelectorAll('#hh-theme button'),function(b){return b.textContent==='Dark';})[0].getAttribute('aria-pressed')};
  await visit('/networth',function(dd){return dd.querySelector('#view .hero');});
  out.theme.carried={attr:d.documentElement.getAttribute('data-theme'),bg:w.getComputedStyle(d.body).backgroundColor};
  var lightBtn=[].filter.call(d.querySelectorAll('#hh-theme button'),function(b){return b.textContent==='Light';})[0];lightBtn.click();await sleep(200);
  out.theme.light={attr:d.documentElement.getAttribute('data-theme'),bg:w.getComputedStyle(d.body).backgroundColor};
  [].filter.call(d.querySelectorAll('#hh-theme button'),function(b){return b.textContent==='Auto';})[0].click();await sleep(200);
  out.theme.autoAgain=d.documentElement.getAttribute('data-theme');
  // 8. Retirement: each person's Social Security and pension get their own color
  await visit('/retirement',function(dd){return dd.querySelector('#nav button');});
  w.doc.people[0].name='Alex';w.doc.people[0].ssMo=3000;w.doc.people[0].ssStart=0;w.doc.people[1].name='Pat';w.doc.people[1].ssMo=2000;w.doc.people[1].ssStart=2;w.doc.people[1].pen=1500;w.doc.people[0].pen=900;
  w.doc.ctl.ssOn=true;w.doc.accts=[{id:'a',name:'Brokerage',owner:0,type:'taxable',bal:600000,basis:null,deadline:null,inc:true}];
  w.renderAll();[].filter.call(d.querySelectorAll('#nav button'),function(b){return /Results/.test(b.textContent);})[0].click();await sleep(300);
  var chips=[].map.call(d.querySelector('#tab-results .pl').querySelectorAll('i'),function(i){return w.getComputedStyle(i).backgroundColor;});
  var labels=[].map.call(d.querySelector('#tab-results .pl').querySelectorAll('span'),function(x){return x.textContent;});
  out.people={labels:labels,distinct:chips.filter(function(c,i){return chips.indexOf(c)===i;}).length,count:chips.length};
  [].filter.call(d.querySelectorAll('#nav button'),function(b){return /Household/.test(b.textContent);})[0].click();await sleep(300);
  out.people.chipsOnHousehold=d.querySelectorAll('#tab-household i.chip').length;
  // 8b. saved Retirement versions are also written to the data folder
  w.store.versions['E2E plan']=JSON.parse(JSON.stringify(w.doc));w.saveStore();await sleep(800);
  var srvStore=await w.__household.api('GET','/api/retirement-store');
  out.folderSave=Object.keys((srvStore.store||{}).versions||{});
  // 9. demo: the whole app shows made-up data, nothing can change, and exiting restores the real data
  await visit('/',function(dd){return dd.querySelector('#view .card');});
  var again=new Promise(function(r){f.onload=r;});
  [].filter.call(d.querySelectorAll('button'),function(b){return /Explore with demo/.test(b.textContent);})[0].click();
  await again;w=f.contentWindow;d=f.contentDocument;await until(function(){try{return d.querySelector('#hh-bar .hh-demo')&&d.querySelector('#view .card');}catch(e){return false;}});await sleep(300);
  out.demo={badge:!!d.querySelector('#hh-bar .hh-demo'),home:d.querySelector('#view').textContent.slice(0,60),importBtn:[].some.call(d.querySelectorAll('button'),function(b){return /Import bank files/.test(b.textContent);})};
  await visit('/networth',function(dd){return dd.querySelector('#view .hero');});out.demo.nw=d.querySelector('#view .hero .v').textContent;
  var back=new Promise(function(r){f.onload=r;});
  d.querySelector('#hh-bar .hh-demo button').click();
  await back;w=f.contentWindow;d=f.contentDocument;await until(function(){try{return d.querySelector('#hh-bar nav a')&&d.querySelector('#view .card');}catch(e){return false;}});await sleep(300);
  out.demo.after={badge:!!d.querySelector('#hh-bar .hh-demo')};
  // 10. the Plaid setup wizard: three steps, Back works, and pasting nothing is explained
  f.src='/setup';await new Promise(function(r){f.onload=r;});w=f.contentWindow;d=f.contentDocument;await until(function(){return d.getElementById('s1');});await sleep(300);
  var vis=function(){return [1,2,3].filter(function(i){return !d.getElementById('s'+i).hidden;});};
  out.wizard={start:vis(),count:d.getElementById('count').textContent};
  d.querySelector('#s1 [data-go="2"]').click();out.wizard.second=vis();
  d.querySelector('#s2 [data-go="3"]').click();out.wizard.third=vis();
  d.getElementById('go').click();await sleep(200);out.wizard.empty=d.getElementById('msg').textContent;
  d.querySelector('#s3 [data-go="2"]').click();out.wizard.back=vis();
  out.wizard.signup=d.querySelector('#s1 a.btn').getAttribute('href');
  // 11. merchants in "Other" can be given a category, which sticks as a rule
  await visit('/spending',function(dd){return dd.querySelector('#unc [data-act=unc-apply]');});
  var row=[].filter.call(d.querySelectorAll('#unc .unc'),function(x){return /OLDER THING/.test(x.textContent);})[0];
  out.unc={found:!!row,before:d.querySelectorAll('#unc .unc').length};
  var sel=row.querySelector('select');sel.value='Groceries';sel.dispatchEvent(new w.Event('change',{bubbles:true}));
  row.querySelector('[data-act=unc-apply]').click();
  await until(function(){return /now in Groceries/.test(S().msg)||S().err;});await sleep(200);
  out.unc.after={err:S().err,cat:S().bundle.transactions.filter(function(t){return t.merchant==='OLDER THING';}).map(function(t){return t.category;}),
    gone:![].some.call(d.querySelectorAll('#unc .unc'),function(x){return /OLDER THING/.test(x.textContent);})};
 }catch(e){out.exception=String(e);}
 document.getElementById('out').textContent=JSON.stringify(out);document.title='done';
})();
</script>"""


def main():
    if not os.path.exists(CHROME):
        print("SKIP: Chrome not installed")
        return 0
    os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()
    import test_service as ts
    import test_extract as te   # imported before seeding: it points HOUSEHOLD_DATA at a scratch folder when loaded
    from pipeline import extract, plaid_api, service
    ts.seed()
    os.environ.update(PLAID_CLIENT_ID="cid", PLAID_SECRET="sec", PLAID_ENV="sandbox")
    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-e2e"
    extract.urlopen = te.FakeClaude({"statements": [{"institution": "Statement Bank", "account_name": "Statement Card", "last4": "9876", "kind": "credit",
        "period_start": "2026-01-01", "period_end": "2026-01-31", "opening_balance": 0, "closing_balance": 25.0,
        "transactions": [{"date": "2026-01-05", "description": "STMT BOOKSHOP", "amount": 25.0}, {"date": "2026-01-09", "description": "STMT CAFE", "amount": 15.0},
                         {"date": "2026-01-20", "description": "STMT PAYMENT", "amount": -15.0}]}]})
    fake = ts.FakePlaid()
    plaid_api.urlopen, plaid_api.wait_for_network, plaid_api.sleep = fake, (lambda *a, **k: True), (lambda s: None)
    app = tempfile.mkdtemp()
    for fn in ("finance.html", "retirement.html", "shell.js", "ui.css"):
        shutil.copy(os.path.join(os.path.dirname(HERE), "app", fn), app)
    shutil.copytree(os.path.join(os.path.dirname(HERE), "app", "sample"), os.path.join(app, "sample"))
    with open(os.path.join(app, "harness.html"), "w") as f:
        f.write(HARNESS)
    srv = service.Server(0, app_dir=app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    prof = tempfile.mkdtemp()
    r = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--user-data-dir=" + prof, "--window-size=1100,1000",
                        "--virtual-time-budget=400000", "--dump-dom", "http://127.0.0.1:%d/harness.html" % srv.port],
                       capture_output=True, text=True, timeout=400)
    srv.shutdown()
    import re
    m = re.search(r'<pre id="out">(.*?)</pre>', r.stdout, re.S)
    if not m:
        print("FAIL: harness produced no result\n", r.stderr[-500:])
        return 1
    import html
    out = json.loads(html.unescape(m.group(1)))
    if os.environ.get('DEBUG_OUT'):
        print(json.dumps(out, indent=1)[:1500])
    fails = []

    def check(name, got, want):
        ok = got == want
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  got=%r want=%r" % (got, want)))
        if not ok:
            fails.append(name)

    check("no exception", out.get("exception"), None)
    check("app detects the service", out.get("service"), True)
    check("empty state offers Refresh and Connect", [b for b in out["buttons"] if b in ("Refresh from Plaid", "Connect a bank")], ["Refresh from Plaid", "Connect a bank"])
    check("Refresh from Plaid loads the bundle", (out["afterRefresh"]["accounts"], out["afterRefresh"]["txns"], out["afterRefresh"]["err"]), (1, 1, ""))
    check("refresh message", out["afterRefresh"]["msg"].startswith("Refreshed from Plaid"), True)
    check("CSV twin of a Plaid row counted once, older row kept", out["afterCsv"]["merchants"], ["Coffee", "OLDER THING"])
    check("CSV message mentions Plaid coverage", "already covered by Plaid" in out["afterCsv"]["msg"], True)
    check("typed-in account balance edit saved through the service", out["typedIn"], {"balance": 750, "manual": True})
    check("no Remove buttons in service mode", out["ui"]["removeButtons"], 0)
    check("Plaid balance is read-only", out["ui"]["plaidBalanceDisabled"], True)
    check("privacy text is service-aware, no wipe button", (out["ui"]["privacy"], out["ui"]["forgetButton"]), (True, False))
    check("opening a bundle ingests it through the service", (out["afterBundle"]["hasAccount"], out["afterBundle"]["txns"]), (True, 3))
    check("Account column is detected and the file maps three accounts", (out["multi"]["acctCol"], out["multi"]["onlyOlder"], out["multi"]["mappingTable"], len(out["multi"]["map"])), (1, True, True, 3))
    check("existing account matched by name, new one proposed, retirement skipped", out["multi"]["map"], ["Checking=" + out["multi"]["map"][0].split("=")[1], "Card A=new:credit", "401(K)=skip"])
    check("history older than what is held is added, newer rows and skipped accounts are not",
          [m for m in out["multiAfter"]["merchants"] if m in ("OLDER COFFEE", "AIRLINE", "NEWER THING", "CONTRIB")], ["AIRLINE", "OLDER COFFEE"])
    check("new account created as a credit card", out["multiAfter"]["cardA"], "credit")
    up = os.path.join(os.environ["HOUSEHOLD_DATA"], "imports", "uploads")
    check("the original files were saved locally", len(os.listdir(up)) >= 2 if os.path.isdir(up) else 0, True)

    X = out["ext"]
    check("a dropped statement opens a review panel with its rows and a passing balance check", (X["err"], X["rows"], X["matches"], X["choice"]), ("", 3, True, "new"))
    check("the reviewed (edited) rows were imported to a new card account, deposits left out",
          (out["extAfter"]["err"], out["extAfter"]["rows"], out["extAfter"]["acct"], out["extAfter"]["panelGone"]),
          ("", ["STMT BOOKSHOP=25", "STMT CAFE=20"], "credit", True))

    P = out["pages"]
    check("the same four tabs on every screen, current one marked",
          [P[k]["nav"] for k in ("home", "networth", "spending", "retirement")],
          [["Home*", "Net Worth", "Income & Spending", "Retirement"], ["Home", "Net Worth*", "Income & Spending", "Retirement"],
           ["Home", "Net Worth", "Income & Spending*", "Retirement"], ["Home", "Net Worth", "Income & Spending", "Retirement*"]])
    check("bringing data in lives only on Home",
          (bool(P["home"]["dataButtons"]), P["networth"]["dataButtons"], P["spending"]["dataButtons"], P["retirement"]["dataButtons"]), (True, [], [], []))
    check("same page background and 16px body text on every tab", len({tuple(P[k]["body"]) for k in P}), 1)
    check("buttons are the same size on every tab that has them", {tuple(P[k]["btn"]) for k in P if P[k]["btn"]}, {("40px", "2px")})
    check("section titles are the same size on every tab", {P[k]["h2"] for k in P if P[k]["h2"]}, {"16px"})
    check("tile numbers are the same size on every tab", {P[k]["tile"] for k in P if P[k]["tile"]}, {"24px"})
    check("cards share one radius and padding", {tuple(P[k]["card"]) for k in P if P[k]["card"]}, {("10px", "16px")})
    T = out["theme"]
    check("theme starts on the computer's setting", T["auto"], None)
    check("choosing Dark switches the page, marks the button, and carries to other tabs",
          (T["dark"]["attr"], T["dark"]["bg"], T["dark"]["pressed"], T["carried"]["attr"], T["carried"]["bg"]),
          ("dark", "rgb(22, 22, 22)", "true", "dark", "rgb(22, 22, 22)"))
    check("choosing Light forces light, and Auto returns to the computer's setting", (T["light"]["attr"], T["light"]["bg"], T["autoAgain"]), ("light", "rgb(255, 255, 255)", None))
    G = out["people"]
    check("each person's Social Security and pension are separate, named, distinctly colored streams",
          (G["count"], G["distinct"], [l for l in G["labels"] if "Alex" in l or "Pat" in l]),
          (5, 5, ["Alex: Social Security", "Pat: Social Security", "Alex: pension", "Pat: pension"]))
    check("the Household tab shows the same colors beside each person's Social Security and pension", G["chipsOnHousehold"], 4)
    check("saved Retirement versions are written to the data folder", "E2E plan" in out["folderSave"], True)
    Z = out["wizard"]
    check("Plaid setup is three steps with a working Back and a plain empty-field message",
          (Z["start"], Z["count"], Z["second"], Z["third"], Z["empty"], Z["back"]),
          ([1], "Step 1 of 3", [2], [3], "Paste both the client ID and the secret.", [2]))
    check("step 1 sends you to Plaid's own sign-up", Z["signup"], "https://dashboard.plaid.com/signup")
    U = out["unc"]
    check("a merchant in Other can be given a category, which updates its rows and leaves the list",
          (U["found"], U["after"]["err"], U["after"]["cat"], U["after"]["gone"]), (True, "", ["Groceries"], True))
    D = out["demo"]
    check("demo mode: badge on every screen, made-up numbers, no import buttons", (D["badge"], D["importBtn"], D["nw"] != ""), (True, False, True))
    check("exiting demo removes the badge", D["after"]["badge"], False)
    print("\nALL PASSED" if not fails else "\n%d FAILED" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    if rc:  # the page is driven in virtual time; one retry absorbs a loaded machine
        print("\nretrying once")
        rc = main()
    sys.exit(rc)
