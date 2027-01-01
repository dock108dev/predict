// Exercise the installed controller without sockets or any control mutations.
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const {Element}=require('./ev07_dom.cjs');
for(const match of fs.readFileSync('app/dashboard/opportunity_static/current/settings.html','utf8').matchAll(/id="([^"]+)"/g)){
 const element=new Element(match[1]==='preferences'||match[1]==='diagnostics'||match[1]==='storage'?'details':'div');
 element.id=match[1];document.body.append(element);
}
const $=id=>document.getElementById(id), calls=[], controls={};
$('diagnostics').append($('storage'));$('settings-operations').append($('diagnostics'));
for(const action of ['stop','recover']){const button=new Element('button');button.dataset.control=action;document.body.append(button);controls[action]=button;}
document.querySelector=selector=>selector.includes('"stop"')?controls.stop:selector.includes('"recover"')?controls.recover:null;
document.querySelectorAll=selector=>selector==='[data-control]'?Object.values(controls):document.body.querySelectorAll(selector);
document.addEventListener=()=>{};Element.prototype.scrollIntoView=function(){};
const context={document,window:{addEventListener(){}},location:{pathname:'/admin',hash:'',search:'?section=preferences'},URLSearchParams,AbortSignal,AbortController,Date,JSON,Number,String,Error,Set,console,setInterval(){},setTimeout(){},clearTimeout(){},requestAnimationFrame:fn=>fn(),Intl:{DateTimeFormat:Intl.DateTimeFormat,supportedValuesOf:()=>['UTC']},Option:function(text,value){const element=new Element('option');element.textContent=text;element.value=value;return element;},
 paperControls(panel,reload){assert.equal(panel,$('paper-control'));assert.equal(reload,$('settings-refresh'));panel.hidden=false;},
 accountingFacts:()=>[],accountingEvidence:()=>({sportsgameodds:{object_holds:[],interrupted_scans:[]},the_odds_api:{}}),applyTheme(){},readPreference:()=>'',savePreference(){},timezone:()=> 'UTC',
 fetch:(url,options={})=>new Promise(resolve=>calls.push({url,options,resolve,settled:false}))};
$('paper-control').hidden=true;
vm.runInNewContext(fs.readFileSync('app/dashboard/opportunity_static/current/operating-issues.js','utf8').replace(/^export /gm,''),context,{filename:'operating-issues.js'});
vm.runInNewContext(fs.readFileSync('app/dashboard/opportunity_static/current/settings.js','utf8').replace(/^import .*;\n/gm,''),context,{filename:'settings.js'});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function reply(path,value,status=200){const call=calls.find(call=>!call.settled&&call.url===path);assert(call,'Expected request '+path);call.settled=true;call.resolve({ok:status>=200&&status<300,json:async()=>value});await tick();}
(async()=>{
 assert.equal($('settings-operations').hidden,true);
 assert.equal($('paper-control').hidden,false,'Preferences mounts the Paper Trading controls');
 assert.equal(calls.some(call=>call.url==='/api/admin/status'),false,'Preferences does not start operations reads');
 assert.equal($('preferences').open,true,'Preferences query opens the compact section');
 context.location.search='?section=sources';
 vm.runInNewContext('revealDiagnostic()',context);
 assert.equal($('settings-operations').hidden,false);
 await reply('/api/admin/status',{dispatch_enabled:true,data_runtime:{healthy:true},config:{},sources:[],
  issues:[{last_at:new Date().toISOString(),provider:'novig',code:'source_commit_failed',impact:'Saved publication failed',attempt_id:'attempt-1'}],
  exclusions:[{source:'sportsgameodds',event_id:'event-1',reason:'participant_roles_unverified'}],
  worker_health:{paper:{decisions:{state:'running',committed:1,due:1},grading:{state:'waiting',pending_finals:1}}}});
 assert.equal(controls.stop.disabled,false);
 assert.match($('failure-list').textContent,/Saved publication failed/);
 assert.equal($('failure-list').querySelector('a').href,'/admin?section=data-flow&identity=attempt-1');
 assert.match($('mapping-exclusions').textContent,/participant roles unverified/);
 assert.equal($('mapping-exclusions').querySelector('a').href,'/admin?section=data-flow&game=event-1');
 assert.match($('paper-state').textContent,/Retained finals awaiting grading1/);
 await reply('/api/workspace/status',{storage:{},reference_scope:{books:[]},fee_mode:{enabled:true}});
 assert.equal($('include-fees').checked,true);
 context.location.hash='#storage';vm.runInNewContext('revealDiagnostic()',context);
 assert.equal($('storage').open,true);assert.equal($('diagnostics').open,true);
 assert.equal(calls.filter(call=>call.options.method).length,0,'inspection never mutates campaign or collection controls');
 console.log('Admin controller passed: compact preferences, distinct collection state, worker health, failures and receipt/mapping links, legacy storage target, saved fees, zero mutations.');
})().catch(error=>{console.error(error);process.exitCode=1;});
