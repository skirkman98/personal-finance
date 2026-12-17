// Core logic tests. No Node needed: run from the repo root with
//   osascript -l JavaScript tests/run_core.js [path/to/real-bundle.json]
// Extracts the CORE block from index.html and checks it against the sample bundle and CSV fixtures.
ObjC.import('Foundation');
function read(p){return ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError($(p),$.NSUTF8StringEncoding,null));}
var args=$.NSProcessInfo.processInfo.arguments, argv=[];
for(var i=0;i<args.count;i++)argv.push(ObjC.unwrap(args.objectAtIndex(i)));
var root=ObjC.unwrap($.NSFileManager.defaultManager.currentDirectoryPath); // run from the repo root
var real=argv.filter(function(a){return /\.json$/.test(a);})[0];
var html=read(root+"/app/finance.html");
var core=html.split('/*CORE-START*/')[1].split('/*CORE-END*/')[0];
var Core=(new Function(core+';return Core;'))();

var out=[],fails=0;
function eq(name,got,want){var ok=JSON.stringify(got)===JSON.stringify(want);if(!ok)fails++;out.push((ok?'PASS ':'FAIL ')+name+(ok?'':'  got='+JSON.stringify(got)+' want='+JSON.stringify(want)));}
function near(name,got,want){eq(name,Math.round(got*100)/100,want);}

// helpers
eq('esc',Core.esc('<a href="x">&\'</a>'),'&lt;a href=&quot;x&quot;&gt;&amp;&#39;&lt;/a&gt;');
eq('parseDate us 2-digit',Core.parseDate('10/5/25'),'2025-10-05');
eq('parseDate iso',Core.parseDate('2025-10-05'),'2025-10-05');
eq('parseDate invalid',Core.parseDate('13/40/2025'),null);
eq('parseDate feb 30',Core.parseDate('2/30/2025'),null);
eq('parseAmount parens',Core.parseAmount('($1,234.50)'),-1234.5);
eq('parseAmount trailing minus',Core.parseAmount('15.49-'),-15.49);
eq('parseAmount dollar',Core.parseAmount('$ 3'),3);
eq('parseAmount junk',isNaN(Core.parseAmount('abc')),true);
eq('addMonths back',Core.addMonths('2026-01',-1),'2025-12');
eq('addMonths fwd',Core.addMonths('2026-11',3),'2027-02');
eq('slug',Core.slug('Chase Ink (Visa)!'),'chase-ink-visa');

// history + auto-load
(function(){
  var base={format:'finance-bundle',version:1,generated_at:'2026-11-29',generated_at_ts:'2026-11-29T18:42:02',
    accounts:[{id:'a',name:'A',kind:'cash',balance:10}],transactions:[],
    history:[{date:'2026-11-27',cash:100,investment:200,credit:50},{date:'2026-11-25',cash:90,investment:190,credit:40},{date:'bad',cash:1},{date:'2026-11-28',cash:'x'}]};
  var v=Core.validateBundle(base);
  eq('history validates',v.ok,true);
  eq('history sorted, bad date dropped',v.bundle.history.map(function(r){return r.date;}),['2026-11-25','2026-11-27','2026-11-28']);
  eq('history missing kinds default 0',v.bundle.history[1].retirement,0);
  eq('history non-numeric -> 0',v.bundle.history[2].cash,0);
  eq('historyNet',Core.historyNet(v.bundle.history[1]),250);
  eq('timestamp kept',v.bundle.generated_at_ts,'2026-11-29T18:42:02');
  var noHist=Core.validateBundle({format:'finance-bundle',version:1,accounts:[{id:'a',name:'A',kind:'cash',balance:1}],transactions:[]});
  eq('no history field when absent',noHist.bundle.history===undefined&&noHist.bundle.generated_at_ts===undefined,true);
  eq('isNewer: nothing stored',Core.isNewerBundle({generated_at_ts:'2026-11-29T10:00:00'},null),true);
  eq('isNewer: stored has no ts',Core.isNewerBundle({generated_at_ts:'2026-11-29T10:00:00'},{}),true);
  eq('isNewer: newer',Core.isNewerBundle({generated_at_ts:'2026-11-29T10:00:01'},{generated_at_ts:'2026-11-29T10:00:00'}),true);
  eq('isNewer: same',Core.isNewerBundle({generated_at_ts:'2026-11-29T10:00:00'},{generated_at_ts:'2026-11-29T10:00:00'}),false);
  eq('isNewer: older',Core.isNewerBundle({generated_at_ts:'2026-11-28T10:00:00'},{generated_at_ts:'2026-11-29T10:00:00'}),false);
  eq('isNewer: incoming has no ts',Core.isNewerBundle({},{generated_at_ts:'2026-11-29T10:00:00'}),false);
})();

// many-accounts files (aggregator exports)
eq('account column found',Core.guessAccountColumn(['Date','Account','Description','Category','Tags','Amount']),1);
eq('account column absent',Core.guessAccountColumn(['Date','Description','Amount']),-1);
eq('account column: Card',Core.guessAccountColumn(['Transaction Date','Card No.','Description']),-1);
var dv=Core.distinctValues([['x','Checking'],['y','Ink'],['z','Checking'],['w','']],1);
eq('distinct values keep first-seen order and counts',dv,[{value:'Checking',count:2},{value:'Ink',count:1}]);
var held=[{id:'savor',name:'Savor'},{id:'chk',name:'360 Checking'},{id:'ink',name:'Ultimate Rewards'}];
eq('match: exact name',Core.matchAccountName('Savor',held),'savor');
eq('match: file value inside account name',Core.matchAccountName('Checking',held),'chk');
eq('match: too short to guess',Core.matchAccountName('It',[{id:'q',name:'Quicksilver It Card'}]),null);
eq('match: nothing',Core.matchAccountName('Venmo',held),null);
var ex=[{account:'chk',date:'2024-09-06'},{account:'chk',date:'2025-01-01'}];
eq('olderOnly keeps only rows before the account\'s first row',Core.olderOnly([{account:'chk',date:'2024-09-05'},{account:'chk',date:'2024-09-06'},{account:'chk',date:'2026-01-01'},{account:'new',date:'2026-01-01'}],ex).map(function(t){return t.account+t.date;}),['chk2024-09-05','new2026-01-01']);

// categories
[['UBER EATS','Dining & Entertainment'],['UBER TRIP HELP.UBER.COM','Transit'],['ONLINE PAYMENT THANK YOU','Transfers & Payments'],
 ['NETFLIX.COM','Subscriptions & Memberships'],['WHOLE FOODS MKT 10234','Groceries'],['Skyline Air','Travel'],['Streamly Video','Subscriptions & Memberships'],
 ['Greenway Market','Groceries'],['Corner Cafe','Dining & Entertainment'],['Maple Hardware','Shopping & Merchandise'],['Fork & Table Restaurant','Dining & Entertainment'],
 ['Lakeview Pharmacy','Health & Personal Care'],['Quick Gas','Transit'],['City Power & Light','Housing & Utilities'],['Oakridge Property Mgmt','Housing & Utilities'],
 ['Brightline Internet','Housing & Utilities'],['FitHouse Gym','Subscriptions & Memberships'],['Metro Transit','Transit'],['Payroll Deposit','Other']
].forEach(function(p){eq('categorize '+p[0],Core.categorize(p[0],''),p[1]);});
eq('bank category fallback',Core.categorize('ZZZ LLC','Gas/Automotive'),'Transit');

// sample bundle
var sample=JSON.parse(read(root+"/app/sample/sample-bundle.json"));
var v=Core.validateBundle(sample);
eq('sample valid',v.ok,true);
eq('sample counts',[v.bundle.accounts.length,v.bundle.transactions.length,v.bundle.liabilities.length],[6,612,2]);
var nw=Core.netWorth(v.bundle);
near('sample assets',nw.assets,162501.35);near('sample debts',nw.debts,2342.53);near('sample net',nw.net,160158.82);
eq('reject wrong format',Core.validateBundle({format:'x'}).ok,false);
eq('reject bad kind',Core.validateBundle({format:'finance-bundle',version:1,accounts:[{id:'a',kind:'bogus',balance:1}],transactions:[]}).ok,false);
var months=Core.monthlySpend(v.bundle.transactions);
var spendSum=v.bundle.transactions.filter(Core.isSpend).reduce(function(s,t){return s+t.amount;},0);
near('monthly sum equals spend',months.reduce(function(s,m){return s+m.total;},0),Math.round(spendSum*100)/100);
eq('months contiguous',months.every(function(m,i){return i===0||Core.addMonths(months[i-1].month,1)===m.month;}),true);
eq('transfers excluded',Core.byCategory(v.bundle.transactions).some(function(c){return c.category==='Transfers & Payments';}),false);
eq('filter 3 months',Core.monthlySpend(Core.filterTxns(v.bundle.transactions,{months:3})).length,3);
var rec=Core.detectRecurring(v.bundle.transactions).map(function(r){return r.merchant;}).sort();
eq('recurring found',rec,['BRIGHTLINE INTERNET','FITHOUSE GYM','OAKRIDGE PROPERTY MGMT','STREAMLY VIDEO','TUNEBOX MUSIC']);
eq('due in 5 days',Core.dueStatus({next_due:'2026-12-02',min_payment:41},'2026-11-27'),{key:'soon',label:'Due in 5 days'});
eq('due ok',Core.dueStatus({next_due:'2026-12-20',min_payment:41},'2026-11-27').key,'ok');
eq('nothing due',Core.dueStatus({next_due:'2026-11-20',min_payment:0},'2026-11-27').label,'Nothing due');
eq('overdue',Core.dueStatus({is_overdue:true,next_due:'2026-11-01',min_payment:20},'2026-11-27').key,'late');

// CSV fixtures: three layouts must normalize to the same dates and amounts
function load(n){var rows=Core.parseCSV(read(root+'/tests/fixtures/'+n));var h=rows[0],b=rows.slice(1);var m=Core.guessMapping(h,b);return {h:h,b:b,m:m,r:Core.normalizeCSV(b,m,'acc')};}
var A=load('format-a.csv'),B=load('format-b.csv'),C=load('format-c.csv');
eq('A rows',A.b.length,40);
eq('A mapping',[A.m.date,A.m.desc,A.m.amount,A.m.category,A.m.sign],[0,2,5,3,'negative']);
eq('B mapping',[B.m.date,B.m.desc,B.m.amount,B.m.debit,B.m.credit],[0,3,-1,5,6]);
eq('C mapping',[C.m.date,C.m.desc,C.m.amount,C.m.sign],[0,2,3,'positive']);
eq('C quoted comma kept',C.b[0][2],'Streamly Video, Inc');
function dm(x){return x.r.transactions.map(function(t){return t.date+'|'+t.amount;});}
eq('A and B agree',dm(A),dm(B));
eq('A and C agree',dm(A),dm(C));
eq('A first row',[A.r.transactions[0].date,A.r.transactions[0].amount,A.r.transactions[0].category],['2025-10-05',15.49,'Subscriptions & Memberships']);
eq('A no skips',A.r.skipped,0);
var m1=Core.mergeTransactions([],A.r.transactions),m2=Core.mergeTransactions(m1.transactions,B.r.transactions);
eq('first import',m1.added,40);
eq('re-import different bank layout adds nothing',[m2.added,m2.duplicates],[0,40]);
var dup=Core.mergeTransactions([],[{date:'2026-01-01',account:'a',merchant:'Coffee',amount:4,category:'x'},{date:'2026-01-01',account:'a',merchant:'Coffee',amount:4,category:'x'}]);
eq('two identical purchases in one file both kept',dup.added,2);


// chart data
(function(){
  var b={history_partial:[{date:'2026-01-01',retirement:100,known:['retirement']},{date:'2026-01-02',retirement:110,known:['retirement']}],
         history:[{date:'2026-01-03',cash:50,investment:20,retirement:120,illiquid:0,credit:30,loan:0},{date:'2026-02-03',cash:70,investment:20,retirement:130,illiquid:0,credit:10,loan:0}]};
  var mh=Core.mergedHistory(b);
  eq('merged history order and flags',mh.map(function(r){return r.date+(r.partial?'p':'');}),['2026-01-01p','2026-01-02p','2026-01-03','2026-02-03']);
  eq('range 1 month keeps the last points',Core.rangeRows(mh,1).map(function(r){return r.date;}),['2026-01-03','2026-02-03']);
  eq('range all keeps everything',Core.rangeRows(mh,0).length,4);
  eq('sampleRows keeps the last row',Core.sampleRows(mh,3)[Core.sampleRows(mh,3).length-1].date,'2026-02-03');
  var wf=Core.waterfall(b.history);
  eq('waterfall start and end',[wf.start,wf.end],[160,210]);
  eq('waterfall steps (debt down is positive)',wf.steps.map(function(x){return x.kind+':'+x.delta;}),['cash:20','retirement:10','credit:20']);
  eq('waterfall steps add up',wf.start+wf.steps.reduce(function(a,x){return a+x.delta;},0),wf.end);
  var tx=[{date:'2026-01-05',account:'a',merchant:'A',amount:100,category:'Groceries'},{date:'2026-01-09',account:'a',merchant:'B',amount:40,category:'Travel'},
          {date:'2026-02-02',account:'a',merchant:'C',amount:60,category:'Groceries'},{date:'2026-02-03',account:'a',merchant:'D',amount:10,category:'Dining'},
          {date:'2026-02-04',account:'a',merchant:'E',amount:500,category:'Transfers & Payments'},{date:'2026-02-05',account:'a',merchant:'Pay',amount:-3000,category:'Income'}];
  var mc=Core.monthlyByCategory(tx,2);
  eq('stack categories: top 2 then all other',mc.cats,['Groceries','Travel','All other']);
  eq('stack Feb parts',mc.data[1].parts,{Groceries:60,'All other':10});
  eq('stack totals exclude transfers',mc.data.map(function(d){return d.total;}),[140,70]);
  var cf=Core.monthlyIncomeSpend(tx);
  eq('cash flow Feb',[cf[1].income,cf[1].spend,cf[1].net,cf[1].rate],[3000,70,2930,97.67]);
  eq('cash flow Jan has no rate',cf[0].rate,null);
  eq('utilization',Core.utilization([{kind:'credit',name:'X',balance:300,limit:1000},{kind:'credit',name:'Y',balance:5},{kind:'cash',name:'C',balance:9,limit:5}]),[{name:'X',balance:300,limit:1000,pct:30}]);
})();

// income by source: gross pay, take-home, withholding and savings paid before the deposit
(function(){
  var inc={sources:[{match:'ACME PAY',label:'Acme',gross:3000,min_amount:1000,max_amount:2500,adds:[{label:'Stock plan',amount:100}]},{match:'NEWCO',label:'Newco',gross:4000,min_amount:2000,gross_overrides:{'2026-03-15':3600}}]};
  var tx=[{date:'2026-01-15',account:'a',merchant:'ACME PAY 1',amount:-2000,category:'Income'},{date:'2026-01-20',account:'a',merchant:'Acme pay final',amount:-500,category:'Income'},
          {date:'2026-01-31',account:'a',merchant:'Monthly Interest Paid',amount:-5,category:'Income'},{date:'2026-03-15',account:'a',merchant:'NEWCO LLC',amount:-3000,category:'Income'},
          {date:'2026-03-16',account:'a',merchant:'Brokerage Sale',amount:-900,category:'Transfers & Payments'},{date:'2026-03-02',account:'a',merchant:'Shop',amount:50,category:'Groceries'}];
  var is=Core.incomeBySource(tx,inc);
  eq('income labels by gross size',is.labels,['Newco','Acme','Interest']);
  eq('income months fill the gap',is.data.map(function(d){return d.month+(d.gap?'-gap':'');}),['2026-01','2026-02-gap','2026-03']);
  eq('regular paycheck is grossed up, final partial one is not',[is.data[0].parts.Acme,is.data[0].detail.Acme.take,is.data[0].detail.Acme.withheld,is.data[0].detail.Acme.saved],[3500,2500,900,100]);
  eq('gross override by date',[is.data[2].parts.Newco,is.data[2].detail.Newco.withheld],[3600,600]);
  eq('transfers are not income',is.data[2].total,3600);
  var gn=Core.grossToNet(tx,inc);
  eq('gross to net fills the gap and ignores the employer',gn.map(function(d){return d.month+(d.gap?'-gap':'');}),['2026-01','2026-02-gap','2026-03']);
  eq('gross to net splits gross into withholding, savings and take-home',[gn[0].gross,gn[0].tax,gn[0].saved,gn[0].net],[3505,900,100,2505]);
  eq('gross to net: gross override and plain deposits',[gn[2].gross,gn[2].tax,gn[2].net],[3600,600,3000]);
  var cf=Core.monthlyIncomeSpend(tx,inc);
  eq('cash flow is deposits plus savings paid before deposit',[cf[0].income,cf[0].gross,cf[0].deposits,cf[0].saved,cf[1].income,cf[1].spend],[2605,3505,2505,100,3000,50]);
  eq('no config falls back to interest and other',Core.incomeLabel('Monthly Interest Paid',null).label+'|'+Core.incomeLabel('ZELLE FROM X',null).label,'Interest|Other income');
  var v=Core.validateBundle({format:'finance-bundle',version:1,accounts:[{id:'a',name:'A',kind:'cash',balance:1}],transactions:[],income:{sources:[{match:'X',label:'X',gross:5,gross_overrides:{'2026-01-01':6,'bad':7},adds:[{label:'a',amount:1,from:'2026-02-01'}]}],paychecks:[{label:'P',gross:100,net:70,items:[{label:'T',amount:30,kind:'bogus'}]},{label:'bad'}]}});
  eq('bundle income is cleaned',v.ok&&v.bundle.income.paychecks.length+'|'+v.bundle.income.paychecks[0].items[0].kind+'|'+Object.keys(v.bundle.income.sources[0].gross_overrides).length,'1|other|1');
})();

(function(){
  var tx=[{date:'2026-01-05',account:'a',merchant:'A',amount:500,category:'Housing & Utilities'},{date:'2026-01-06',account:'a',merchant:'B',amount:300,category:'Dining & Entertainment'},{date:'2026-01-07',account:'a',merchant:'C',amount:100,category:'Groceries'},
          {date:'2026-02-03',account:'a',merchant:'D',amount:10,category:'Transit'},{date:'2026-02-04',account:'a',merchant:'E',amount:700,category:'Travel'},{date:'2026-02-05',account:'a',merchant:'F',amount:5,category:'Gifts'}];
  var mc=Core.monthlyByCategory(tx,1,['Groceries','Transit','Health & Personal Care']);
  eq('pinned categories are broken out even when small; absent ones are skipped',mc.cats,['Travel','Groceries','Transit','All other']);
  eq('everything else lands in All other',[mc.data[0].parts['All other'],mc.data[1].parts['All other'],mc.data[1].parts.Transit],[800,5,10]);
})();

// real bundle (optional, read locally; prints totals only)
if(real){
  var rv=Core.validateBundle(JSON.parse(read(real)));
  eq('real bundle valid',rv.ok,true);
  if(rv.ok){var rn=Core.netWorth(rv.bundle);out.push('INFO real: '+rv.bundle.accounts.length+' accounts, '+rv.bundle.transactions.length+' txns, net worth '+rn.net.toFixed(2)+', skipped '+rv.skipped);
    out.push('INFO real recurring: '+Core.detectRecurring(Core.filterTxns(rv.bundle.transactions,{months:12})).length+' found');}
}
out.push(fails?('\n'+fails+' FAILED'):'\nALL PASSED');
out.join('\n');
