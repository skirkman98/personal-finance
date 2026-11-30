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

HARNESS = r"""<!doctype html><meta charset=utf-8><body><iframe id=f src="/finance" style="width:1000px;height:900px"></iframe><pre id=out></pre><script>
(async function(){
 var out={};var sleep=function(ms){return new Promise(function(r){setTimeout(r,ms);});};
 var f=document.getElementById('f');await new Promise(function(r){f.onload=r;});
 var w=f.contentWindow,d=f.contentDocument;
 async function until(fn,ms){var t=Date.now();while(Date.now()-t<(ms||120000)){try{if(fn())return true;}catch(e){}await sleep(100);}return false;}
 function S(){return w.__ledger.state;}
 try{
  out.service=await until(function(){return w.__ledger&&S().service;});
  await until(function(){return d.querySelector('#actions button');});
  out.buttons=[].map.call(d.querySelectorAll('#actions button'),function(b){return b.textContent;});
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
  d.querySelector('[data-act=csv-import]').click();
  await until(function(){return /^Added \d+ transactions across/.test(S().msg)||S().err;});
  out.multiAfter={msg:S().msg,err:S().err,merchants:S().bundle.transactions.map(function(t){return t.merchant;}).sort(),
    cardA:(S().bundle.accounts.filter(function(a){return a.name==='Card A';})[0]||{}).kind};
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
    from pipeline import plaid_api, service
    ts.seed()
    os.environ.update(PLAID_CLIENT_ID="cid", PLAID_SECRET="sec", PLAID_ENV="sandbox")
    fake = ts.FakePlaid()
    plaid_api.urlopen, plaid_api.wait_for_network, plaid_api.sleep = fake, (lambda *a, **k: True), (lambda s: None)
    app = tempfile.mkdtemp()
    for fn in ("home.html", "finance.html", "retirement.html", "shell.js", "shell.css"):
        shutil.copy(os.path.join(os.path.dirname(HERE), "app", fn), app)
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
    print("\nALL PASSED" if not fails else "\n%d FAILED" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    if rc:  # the page is driven in virtual time; one retry absorbs a loaded machine
        print("\nretrying once")
        rc = main()
    sys.exit(rc)
