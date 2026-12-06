'use strict';
// UI/trace contract smoke test; CI also loads the rendered page in Chrome.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const path=require('node:path');
const raw=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const context=new Proxy({},{get:()=>()=>{}});
const node=()=>({children:[],dataset:{},value:'1',replaceChildren(){this.children=[]},append(...x){this.children.push(...x)},getContext:()=>context});
const ids=new Map(), doc={getElementById(id){if(!ids.has(id))ids.set(id,node());return ids.get(id)},createElement:node};
const global={window:{OPEN_FOOTBALL_SAMPLE:raw},document:doc,requestAnimationFrame(){}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'match.js'),'utf8'),global);
const $=doc.getElementById;
assert.equal($('replay').dataset.loaded,'native',$('status').textContent);
assert.equal($('replay').hidden,false);
assert.equal($('sample').disabled,false);
assert.equal($('seek').max,raw.ball.length-1);
assert.equal($('prev').disabled,true);
if(raw.ball.length>1){
 $('next').onclick(); assert.equal($('seek').value,1);
 $('prev').onclick(); assert.equal($('seek').value,0);
}
$('seek').value=raw.ball.length-1; $('seek').oninput(); assert.equal($('next').disabled,true);
assert.ok($('rosters').children.length===2);
assert.ok($('stats').children.length>=2);
assert.ok($('source').children.length>=2);
console.log('Native replay schema, loaded sample, steppers, final scrub, roster and stats passed');
