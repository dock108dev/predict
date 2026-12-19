// Verify exact job identity and cell reads survive the installed database controller.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {Element}=require('./ev07_dom.cjs');
for(const match of fs.readFileSync('app/dashboard/opportunity_static/current/admin-database.html','utf8').matchAll(/id="([^"]+)"/g)){
 const item=new Element(['db-schema','db-object'].includes(match[1])?'select':'div');item.id=match[1];document.body.append(item);
}
Object.defineProperty(Element.prototype,'options',{get(){return this.children;}});
Element.prototype.add=function(item){this.append(item);};
Element.prototype.createTHead=function(){const item=new Element('thead');this.append(item);return item;};
Element.prototype.createTBody=function(){const item=new Element('tbody');this.append(item);return item;};
Element.prototype.insertRow=function(){const item=new Element('tr');this.append(item);return item;};
Element.prototype.insertCell=function(){const item=new Element('td');this.append(item);return item;};
Element.prototype.showModal=function(){this.open=true;};
const $=id=>document.getElementById('db-'+id), calls=[],key=JSON.stringify({source:'college_basketball_data',game_date:'2026-12-19',purpose:'failed_exact'});
let lastURL='';
const context={document,URLSearchParams,URL,Number,String,Object,Array,Error,console,location:{search:'?section=database&schema=public&object=mens_d1_job&key='+encodeURIComponent(key),href:'https://predict.fixture/admin?section=database&schema=public&object=mens_d1_job&key='+encodeURIComponent(key)},history:{replaceState(_s,_t,url){lastURL=String(url);}},Option:function(text,value){const item=new Element('option');item.textContent=text;item.value=value;return item;},fetch:(url)=>new Promise(resolve=>calls.push({url,resolve,settled:false}))};
vm.runInNewContext(fs.readFileSync('app/dashboard/opportunity_static/current/admin-database.js','utf8').replace('export function mountDatabase','function mountDatabase')+'\nmountDatabase();',context,{filename:'admin-database.js'});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function reply(view,value){const call=calls.find(item=>!item.settled&&new URL(item.url,'https://fixture').pathname==='/api/admin/database/'+view);assert(call,'Expected '+view);call.settled=true;call.resolve({ok:true,status:200,json:async()=>value});await tick();return new URL(call.url,'https://fixture');}
(async()=>{
 await reply('catalog',{database:'Fixture',schemas:['public'],relations:[{schema:'public',name:'mens_d1_job',kind:'r',readable:true,partition:false}]});
 const request=await reply('record',{columns:['purpose','input'],rows:[[{text:'failed_exact',more:false},{text:'{"failure": "',more:true}]],primary_key:['source','game_date','purpose'],record_key:JSON.parse(key),offset:0,next_offset:null,previous_offset:null});
 assert.equal(request.searchParams.get('key'),key);assert.equal(request.searchParams.has('offset'),false);
 assert.match($('read-status').textContent,/Exact primary key: source = college_basketball_data/);
 assert.match($('content').textContent,/failed_exact/);assert.equal($('next').disabled,true);
 assert.equal(new URL(lastURL).searchParams.get('key'),key);
 const inspect=$('content').querySelector('button');inspect.onclick();
 const cell=await reply('record-cell',{text:'{"failure": "large exact value"}',start:0,previous_start:null,next_start:null,fingerprint:'fixture'});
 assert.equal(cell.searchParams.get('key'),key);assert.equal(cell.searchParams.has('offset'),false);
 assert.match($('cell-status').textContent,/Exact primary-key record/);
 const browse=document.body.querySelectorAll('button').find(button=>button.textContent==='Browse all rows');browse.onclick();await tick();
 const all=calls.find(item=>new URL(item.url,'https://fixture').pathname==='/api/admin/database/rows');
 assert(all);assert.equal(new URL(all.url,'https://fixture').searchParams.has('key'),false);assert.equal(new URL(lastURL).searchParams.has('key'),false);
 console.log('Database exact record passed: durable composite key, bounded exact value path, no ordinal record substitution, explicit return to all rows.');
})().catch(error=>{console.error(error);process.exitCode=1;});
