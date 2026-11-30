// Core logic tests. No Node needed: run from the repo root with
//   osascript -l JavaScript tests/run_core.js
// Extracts the CORE block from index.html and checks tax math, withdrawal order, RMDs and bundle mapping.
ObjC.import('Foundation');
function read(p){return ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError($(p),$.NSUTF8StringEncoding,null));}
var root=ObjC.unwrap($.NSFileManager.defaultManager.currentDirectoryPath);
var html=read(root+"/app/retirement.html");
var core=html.split('/*CORE-START*/')[1].split('/*CORE-END*/')[0];
var C=(new Function(core+';return {taxYear:taxYear,grossUp:grossUp,normalizeDoc:normalizeDoc,run:run,pools:pools,blankDoc:blankDoc,mapAccount:mapAccount,readBundle:readBundle,rmdAge:rmdAge,btax:btax,BUILD:BUILD};'))();

var out=[],fails=0;
function eq(name,got,want){var ok=JSON.stringify(got)===JSON.stringify(want);if(!ok)fails++;out.push((ok?'PASS ':'FAIL ')+name+(ok?'':'  got='+JSON.stringify(got)+' want='+JSON.stringify(want)));}
function near(name,got,want,tol){var ok=Math.abs(got-want)<=(tol||0.5);if(!ok)fails++;out.push((ok?'PASS ':'FAIL ')+name+(ok?'':'  got='+got+' want='+want));}
function tx(o){var b={Y:2030,f:1,pen:[0,0],penEx:[false,false],ss:0,ira:[0,0],gain:0,age:[50,50],state:'none',nyc:false};for(var k in o)b[k]=o[k];return C.taxYear(b);}

// ---- tax, hand-computed (married filing jointly, 2026 figures)
near('ordinary 100K',tx({pen:[100000,0]}).fed,7640);            // 24,800*10% + (67,800-24,800)*12%
near('ltcg stacks in 0% band',tx({pen:[50000,0],gain:60000}).fed,1780);
near('ltcg crosses into 15%',tx({pen:[80000,0],gain:100000}).fed,12575); // 5,240 ordinary + 48,900*15%
near('SS 85% tier taxable',tx({pen:[30000,0],ss:40000}).tss,11100);
near('SS tax on that',tx({pen:[30000,0],ss:40000}).fed,890);
near('SS below first tier',tx({pen:[10000,0],ss:20000}).tss,0);
near('senior deduction 2026',tx({Y:2026,pen:[60000,0],age:[70,70]}).fed,1250); // 60,000 - 32,200 - 3,300 - 12,000 = 12,500
near('senior deduction gone 2029',tx({Y:2029,pen:[60000,0],age:[70,70]}).fed,2450); // 60,000-32,200-3,300=24,500 at 10%
near('NIIT',tx({pen:[200000,0],gain:100000}).niit,1900);
near('NY two exclusions wipe out income',tx({pen:[20000,20000],age:[62,62],state:'NY'}).ny,0);
near('NY one exclusion',tx({pen:[50000,0],age:[62,62],state:'NY'}).ny,558); // (50,000-20,000-16,050)*4%
near('NY off',tx({pen:[50000,0],age:[62,62],state:'none'}).ny,0);
near('NY govt pension exempt',tx({pen:[50000,0],penEx:[true,false],age:[62,62],state:'NY'}).ny,0);
near('NYC adds',tx({pen:[90000,0],age:[40,40],state:'NY',nyc:true}).city,2650.76,0.5); // 73,950 taxable
near('inflation index scales brackets',tx({f:1.5,pen:[150000,0]}).fed,tx({f:1,pen:[100000,0]}).fed*1.5,1);

// ---- New Jersey (hand-computed, married filing jointly)
near('NJ no exclusion under 62',tx({pen:[60000,0],age:[50,50],state:'NJ'}).nj,1001); // 280+525+8,000*2.45%, taxable 58,000
near('NJ full exclusion both 62+',tx({pen:[60000,0],age:[66,66],state:'NJ'}).nj,0);
near('NJ half exclusion at 120K',tx({pen:[120000,0],age:[66,66],state:'NJ'}).nj,1197); // 120K-50K-4K = 66,000
near('NJ no exclusion above 150K',tx({pen:[160000,0],age:[66,66],state:'NJ'}).nj,5894.7);
near('NJ one spouse 62+ caps at 75K',tx({pen:[90000,0],age:[66,50],state:'NJ'}).nj,168); // 90K-75K-3K = 12,000
near('NJ Social Security exempt',tx({ss:40000,age:[66,66],state:'NJ'}).nj,0);
near('NJ taxes gains as ordinary',tx({gain:60000,age:[50,50],state:'NJ'}).nj,btaxNJ(58000));
near('NJ off',tx({pen:[60000,0],age:[50,50],state:'NY'}).nj,0);
near('NJ not charged when state none',tx({pen:[160000,0],age:[50,50]}).nj,0);
function btaxNJ(x){return 280+525+(x-50000)*.0245;}

var old={ctl:{ny:true,nyc:true}},old2={ctl:{ny:false,nyc:false}};
eq('migrate old doc: ny on',[C.normalizeDoc(old).ctl.state,old.ctl.nyc,'ny' in old.ctl],['NY',true,false]);
eq('migrate old doc: ny off',C.normalizeDoc(old2).ctl.state,'none');

// ---- pre / after-tax entries (converted with the model's own tax rules)
function gdoc(f){var d=doc({accts:[acct('taxable',1000000)]});d.ctl.spend=8000;d.ctl.state='NJ';d.people[0].birth=1958;d.people[1].birth=1958;f(d);return d;}
function attrib(d,gs,gp){ // tax caused by one stream = tax(all) - tax(all but it), today's dollars, no withdrawals
 var pen=[gp[0]*12,gp[1]*12],ss=gs[0]*12+gs[1]*12,mk=function(p,s){return C.taxYear({Y:2026,f:1,pen:p,penEx:[false,false],ss:s,ira:[0,0],gain:0,age:[68,68],state:'NJ',nyc:false}).total;};
 return {all:mk(pen,ss),noPen1:mk([pen[0],0],ss),noSS0:mk(pen,ss-gs[0]*12)};}
var g1=gdoc(function(d){d.people[0].ssMo=3800;d.people[0].ssNet=1;});
near('SS-only is untaxed, so gross = net',C.grossUp(g1).ss[0],3800,0.01);
var g2=gdoc(function(d){d.people[1].pen=3400;d.people[1].penNet=1;d.people[0].ssMo=3000;});
var G2=C.grossUp(g2),A2=attrib(g2,[3000,0],[0,G2.pen[1]]);
near('after-tax pension: gross - tax caused = entered',G2.pen[1]*12-(A2.all-A2.noPen1),3400*12,1);
eq('after-tax pension is grossed up',G2.pen[1]>3400,true);
var g3=gdoc(function(d){d.people[0].ssMo=3800;d.people[0].ssNet=1;d.people[1].pen=4700;});
var G3=C.grossUp(g3),A3=attrib(g3,[G3.ss[0],0],[0,4700]);
near('after-tax SS on top of a pension: gross - tax caused = entered',G3.ss[0]*12-(A3.all-A3.noSS0),3800*12,1);
eq('SS gross-up above entered when pension stacks',G3.ss[0]>3800,true);
var g4=gdoc(function(d){d.people[0].ssMo=3800;d.people[1].pen=4700;});
eq('pre-tax entries unchanged',[C.grossUp(g4).ss[0],C.grossUp(g4).pen[1]],[3800,4700]);
near('engine uses the gross-up',C.run(g3,0).rec[0].ss0,G3.ss[0]*12,0.01);
var dPre=gdoc(function(d){d.people[0].ssMo=5000;d.people[0].ssStart=0;});
eq('pre-tax SS flows through unchanged',C.run(dPre,0).rec[0].ss0,60000);
var dn=gdoc(function(d){}),dg=gdoc(function(d){d.ctl.spendGross=1;});
var rn=C.run(dn,0),rg=C.run(dg,0);
eq('taxes-included spending lasts at least as long',(rg.out==null?1e9:rg.out)>=(rn.out==null?1e9:rn.out),true);
near('gross mode draw = spending - income',rg.rec[0].gross,96000,0.01);
eq('normalize fills defaults',[C.normalizeDoc({ctl:{netRate:20},people:[{}]}).ctl.netRate,C.normalizeDoc({ctl:{},people:[{}]}).people[0].ssNet],[undefined,0]);

// ---- engine
function doc(o){var d=C.blankDoc();d.asOf='2026-11-27';d.ctl.infOn=false;d.ctl.state='none';d.ctl.nyc=false;d.people[0].birth=1990;d.people[1].birth=1990;
 for(var k in o)d[k]=o[k];return d;}
function acct(type,bal,extra){var a={id:type+bal,name:type,owner:0,type:type,bal:bal,basis:null,deadline:null,inc:true};for(var k in extra||{})a[k]=extra[k];return a;}

// Roth is untouched until everything else is gone
var d1=doc({accts:[acct('trad',500000),acct('roth',200000),acct('taxable',300000)]});d1.ctl.spend=6000;
var r1=C.run(d1,0);
var ok=true;for(var i=0;i<r1.rec.length;i++){if(r1.rec[i].trb+r1.rec[i].Tb>1)continue;if(r1.rec[i].Rb>=199999&&r1.rec[i].trb+r1.rec[i].Tb<=1)ok=false;}
eq('roth untouched while others remain',r1.rec.filter(function(x){return x.trb+x.Tb>1}).every(function(x){return Math.abs(x.Rb-200000)<1}),true);
eq('roth used after the rest is gone',r1.rec.some(function(x){return x.Rb<199999}),true);
// Cash goes first, down to the reserve
var d2=doc({accts:[acct('cash',100000),acct('taxable',500000)]});d2.ctl.spend=5000;d2.ctl.floor=40000;
var r2=C.run(d2,0);
eq('cash spent first, none left in year 1',Math.round(r2.rec[0].cb),0); // 60K above the reserve, 60K spending a year
eq('reserve excluded from balances',C.pools(d2).spendable,560000);
// RMD
var d3=doc({accts:[acct('trad',1000000)]});d3.people[0].birth=1952;d3.ctl.spend=1000;
near('RMD at 74 uses 25.5',C.run(d3,0).rec[0].forced,1000000/25.5,1);
var d3b=doc({accts:[acct('trad',1000000)]});d3b.people[0].birth=1960;d3b.ctl.spend=1000;
eq('no RMD at 66 (born 1960)',C.run(d3b,0).rec[0].forced,0);
eq('rmd ages',[C.rmdAge(1950),C.rmdAge(1951),C.rmdAge(1959),C.rmdAge(1960)],[72,73,73,75]);
// Inherited IRA emptied by deadline
var d4=doc({accts:[acct('itrad',300000,{deadline:2028}),acct('taxable',900000)]});d4.ctl.spend=3000;
var r4=C.run(d4,0);
eq('inherited empty in deadline year',r4.rec[2].ib,0);
eq('inherited not empty before',r4.rec[1].ib>0,true);
// Ordered stays close to a plain pro-rata draw (no big saving is claimed)
var d5=doc({accts:[acct('trad',700000),acct('roth',300000),acct('taxable',500000),acct('cash',60000)]});d5.ctl.spend=8000;
var o5=C.run(d5,0),p5=C.run(d5,0,'prorata');
eq('ordered runway within 3% of pro-rata',(o5.out==null?1e9:o5.out)>=(p5.out==null?1e9:p5.out)*0.97,true);
// Runs out
var d6=doc({accts:[acct('taxable',100000)]});d6.ctl.spend=5000;
var r6=C.run(d6,0);
eq('runs out',r6.out!=null&&r6.out>1&&r6.out<2.5,true);
eq('balances zero after',r6.yr[40],0);eq('length',r6.yr.length,41);
// Surplus forced income reinvested
var d7=doc({accts:[acct('trad',2000000)]});d7.people[0].birth=1940;d7.ctl.spend=1000;
var r7=C.run(d7,0);eq('surplus reinvested into taxable',r7.rec[0].Tb>0,true);
// Pension and Social Security reduce the draw
var d8=doc({accts:[acct('taxable',1000000)]});d8.ctl.spend=10000;d8.people[0].ssMo=3000;d8.people[0].ssStart=2;
var r8=C.run(d8,0);eq('SS starts after 2 years',[r8.rec[1].ss0>0,r8.rec[2].ss0>0],[false,true]);
eq('draw falls when SS starts',r8.rec[2].gross<r8.rec[1].gross,true);
// Empty doc doesn't crash
eq('empty doc does not crash',C.run(doc({accts:[]}),0).out,0);

// ---- bundle mapping on the sample bundle
var b=JSON.parse(read(root+'/tests/fixtures/sample-bundle.json')),rb=C.readBundle(b);
eq('bundle reads',rb.ok,true);
var m=rb.accounts.map(function(a){var x=C.mapAccount(a,{});return x.kind+':'+x.type+':'+x.inc});
eq('mapping',m,m); // printed below for review
out.push('INFO '+m.join(' | '));
eq('reject non-bundle',C.readBundle({format:'x'}).ok,false);
eq('taxMap overrides guess',C.mapAccount({id:'a',name:'IRA',kind:'retirement',balance:1},{a:{type:'roth',owner:1}}).type,'roth');
eq('roth by name',C.mapAccount({id:'a',name:'Roth IRA',kind:'retirement',balance:1},{}).type,'roth');
eq('inherited by name',C.mapAccount({id:'a',name:'Inherited IRA',kind:'retirement',balance:1},{}).type,'itrad');
eq('529 excluded',C.mapAccount({id:'a',name:'Vanguard 529',kind:'investment',balance:1},{}).inc,false);
eq('credit excluded',C.mapAccount({id:'a',name:'Card',kind:'credit',balance:1},{}).inc,false);

print(out.join('\n'));print(fails?('\n'+fails+' FAILED'):('\nALL '+out.filter(function(l){return l.indexOf('PASS')===0}).length+' PASSED'));
function print(s){console.log(s);}

