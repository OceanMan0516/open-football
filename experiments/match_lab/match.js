'use strict';
const $=id=>document.getElementById(id);
function element(tag,value,cl){const e=document.createElement(tag);if(value!=null)e.textContent=value;if(cl)e.className=cl;return e}
const numeric=x=>typeof x==='number'&&Number.isFinite(x);
function format(s){
 const ds=Math.floor(Math.max(0,s)*10+1e-6);
 return Math.floor(ds/600).toString().padStart(2,'0')+':'+((ds%600)/10).toFixed(1).padStart(4,'0');
}
const truth=(value,fallback='未提供')=>value==null||value===''?fallback:value;
let match,index=0,time=0,playing=false,previous=0,epoch=0;
const SCHEMA='open-football-native-replay/v1';
function normalize(raw,filename){
 if(raw?.schema!==SCHEMA)throw Error('需要 Open Football 原生回放 v1；只有比分的收據無法播放');
 const receipt=raw.receipt,pitch=raw.pitch;
 if(!receipt||!pitch||![pitch.width,pitch.height,pitch.xy_meters_per_unit].every(v=>numeric(v)&&v>0))throw Error('缺少引擎收據或場地規格');
 const check=(a,label)=>{
  if(!Array.isArray(a)||!a.length)throw Error('沒有'+label+'軌跡');
  let last=-1;
  for(const row of a){
   if(!Array.isArray(row)||!row.slice(0,3).every(numeric)||row.length<3||row[0]<last||row[0]<0)throw Error(label+'軌跡格式或時間無效');
   last=row[0];
  }
  return a;
 };
 const ball=check(raw.ball,'足球'),names=new Map();
 const team=(d,side)=>{
  if(!d||!Array.isArray(d.starters)||!Array.isArray(d.bench))throw Error('缺少 '+side+' 原生名單');
  const players=[...d.starters,...d.bench].map((p,i)=>{
   const role=i<d.starters.length?'先發':'替補';
   const name=String(p.name??p.id);
   if(p.id==null||names.has(String(p.id)))throw Error('球員識別碼缺失或重複');
   const row={id:String(p.id),name,side,display:[name,p.tactical_position,role].filter(Boolean).join(' · '),label:i+1};
   names.set(row.id,row);
   return row;
  });
  return {name:d.club_name||d.name||side,players,starters:players.slice(0,d.starters.length),formation:d.formation};
 };
 const home=team(receipt.home,'home'),away=team(receipt.away,'away'),streams=new Map();
 for(const [id,rows] of Object.entries(raw.players||{}))if(rows?.length)streams.set(id,check(rows,'球員 '+id));
 if(!streams.size||![...names.keys()].some(id=>streams.has(id)))throw Error('找不到可對應名單的原生球員軌跡');
 const changes=(receipt.substitutions||[]).filter(s=>numeric(s.match_time_ms)).map(s=>({ms:s.match_time_ms,off:String(s.player_out_id),on:String(s.player_in_id)}));
 for(const c of raw.cards||[])if(c.kind==='red'&&numeric(c.time_ms))changes.push({ms:c.time_ms,off:String(c.player_id),on:null});
 changes.sort((a,b)=>a.ms-b.ms);
 const states=new Map(Object.entries(raw.states||{}).filter(([,rows])=>Array.isArray(rows)&&rows.length));
 const passes=(raw.passes||[]).filter(e=>numeric(e.timestamp)).sort((a,b)=>a.timestamp-b.timestamp);
 const dims=[pitch.width,pitch.height].map(x=>Math.round(x*pitch.xy_meters_per_unit*10)/10).join(' × ')+' m';
 const goals=(receipt.goals||[]).map(e=>({time:numeric(e.time_ms)?e.time_ms/1000:null,side:e.side,name:(names.get(String(e.player_id))?.name||'#'+e.player_id)+(e.own_goal?'（烏龍球）':'')}));
 const validGoals=goals.every(e=>e.time!=null&&['home','away'].includes(e.side));
 const tally=['home','away'].map(s=>goals.filter(g=>g.side===s).length);
 const liveScore=Array.isArray(receipt.goals)&&validGoals&&receipt.score?.length===2&&tally.every((v,i)=>receipt.score[i]===v);
 const attrs={shots:'射門',shots_on_target:'射正',passes_attempted:'傳球',passes_completed:'成功傳球',pass_completion_pct:'傳球成功率',possession_pct:'控球率',tackles:'搶斷',interceptions:'攔截',miscontrols:'控球失誤',keeper_saves:'門將撲救',fouls:'犯規',blocks:'封堵',clearances:'解圍'};
 const stat=(v,k)=>numeric(v)?k.endsWith('_pct')?v.toFixed(1)+'%':v:'—';
 const stats=Object.entries(attrs).filter(([k])=>[receipt.home_stats?.[k],receipt.away_stats?.[k]].some(numeric)).map(([k,label])=>[label,[receipt.home_stats?.[k],receipt.away_stats?.[k]].map(v=>stat(v,k)).join(' · ')]);
 if(receipt.score?.length===2)stats.unshift(['最終比分',receipt.score.join(' : ')]);
 const p={...receipt,...receipt.provenance,...raw.provenance};
 const source=[['檔案',filename],['產生方式','Open Football 原生引擎'],
  ['模擬日期',receipt.date],['種子',receipt.seed],['場地（引擎換算）',dims],
  ['比賽用時',numeric(raw.duration_ms)?format(raw.duration_ms/1000):null],
  ['最後球軌影格',format(ball.at(-1)[0]/1000)],
  ['球／球員名義留樣間隔',numeric(p.ball_export_interval_ms)&&numeric(p.player_export_interval_ms)?p.ball_export_interval_ms+' / '+p.player_export_interval_ms+' ms':null],
  ['先發陣型',truth(home.formation,'—')+' · '+truth(away.formation,'—')],
  ['程式版本',p.engine_commit],['資料庫 SHA-256',p.database_sha256],['Actions Run',p.actions_run_id]];
 return {home,away,width:pitch.width,height:pitch.height,frames:ball.map(row=>({time:row[0]/1000,raw:row})),ball,streams,names,changes,states,passes,events:goals,stats,source,liveScore,
  starting:[...home.starters,...away.starters].map(p=>p.id)};
}
function currentRow(rows,ms,stamp=r=>r[0]){
 let l=0,h=rows.length-1;
 if(stamp(rows[0])>ms)return null;
 while(l<h){const m=(l+h+1)>>1;if(stamp(rows[m])<=ms)l=m;else h=m-1}
 return rows[l];
}
function frameAt(key){
 const frame=match.frames[key],ms=frame.raw[0],active=new Set(match.starting);
 for(const ev of match.changes)if(ev.ms<=ms){active.delete(ev.off);if(ev.on)active.add(ev.on);}
 const players=[];
 for(const id of active){const rows=match.streams.get(id);if(!rows)continue;const row=currentRow(rows,ms),p=match.names.get(id);
   if(row&&p)players.push({id,x:row[1],y:row[2],side:p.side,label:p.label});
 }
 return {time:frame.time,ball:{x:frame.raw[1],y:frame.raw[2],z:frame.raw[3]},players};
}
function draw(frame){
 const ctx=$('field').getContext('2d'),W=960,H=590;
 const s=Math.min((W-50)/match.width,(H-56)/match.height);
 const w=s*match.width,h=s*match.height,l=(W-w)/2,t=(H-h)/2;
 const x=u=>l+u*s,y=v=>t+v*s;
 ctx.fillStyle='#102629';ctx.fillRect(0,0,W,H);
 for(let i=0;i<10;i++){ctx.fillStyle=i%2?'#205346':'#255b4a';ctx.fillRect(l+i*w/10,t,w/10,h)}
 ctx.lineWidth=2;ctx.strokeStyle='#c5ddd0';ctx.strokeRect(l,t,w,h);
 ctx.beginPath();ctx.moveTo(l+w/2,t);ctx.lineTo(l+w/2,t+h);ctx.stroke();
 ctx.beginPath();ctx.arc(l+w/2,t+h/2,Math.min(w,h)*.14,0,2*Math.PI);ctx.stroke();
 function dot(px,py,colour,r){ctx.fillStyle=colour;ctx.beginPath();ctx.arc(x(px),y(py),r,0,Math.PI*2);ctx.fill()}
 const home=new Set(match.home.players.map(p=>String(p.id)));
 const away=new Set(match.away.players.map(p=>String(p.id)));
 for(const p of frame.players){
   if(!numeric(p.x)||!numeric(p.y))continue;
   const id=String(p.id),side=p.side??(home.has(id)?'home':away.has(id)?'away':null);
   if(id===$('player').value)dot(p.x,p.y,'#fff2a3',14);
   const c=side==='home'?'#7dd7ff':side==='away'?'#ffb78b':'#d4dedb';
   dot(p.x,p.y,c,10);
   if(p.label!=null){ctx.fillStyle='#152322';ctx.font='bold 12px system-ui';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(p.label,x(p.x),y(p.y))}
 }
 if(frame.ball&&numeric(frame.ball.x)&&numeric(frame.ball.y)){
   dot(frame.ball.x,frame.ball.y,'#071818',7.5);dot(frame.ball.x,frame.ball.y,'#fff2a3',5.5)
 }
}
function at(s){
 let lo=0,hi=match.frames.length-1;
 while(lo<hi){const md=(lo+hi+1)>>1;if(match.frames[md].time<=s)lo=md;else hi=md-1}return lo;
}
function render(){
 const f=frameAt(index);draw(f);
 $('seek').value=index;$('clock').textContent=format(f.time);
 $('progress').textContent=`影格 ${index+1} / ${match.frames.length}`;
 $('prev').disabled=index===0;$('next').disabled=index>=match.frames.length-1;
 $('ballInfo').textContent='球高：'+(numeric(f.ball.z)?f.ball.z.toFixed(2)+' m':'引擎省略，近地面');
 const id=$('player').value, ms=match.frames[index].raw[0], track=match.states.get(id);
 const state=track?currentRow(track,ms):null;
 $('playerInfo').textContent=id&&f.players.some(p=>p.id===id)?(state?'引擎狀態：'+state[1]:'此影格無引擎狀態紀錄'):id?'所選球員此格沒有場上座標':'選擇球員以檢視原生狀態';
 const recent=match.passes.length?currentRow(match.passes,ms,p=>p.timestamp):null;
 const playerName=v=>match.names.get(String(v))?.name||'#'+v;
 $('passInfo').textContent=recent&&ms-recent.timestamp<=8000?'最近傳球意圖：'+playerName(recent.from_player_id)+' → '+playerName(recent.to_player_id)+'（非成功判定）':'近 8 秒無傳球意圖紀錄';
 const current=match.events.filter(e=>numeric(e.time)&&e.time<=f.time);
 const hs=current.filter(e=>e.side==='home').length,as=current.filter(e=>e.side==='away').length;
 $('score').textContent=f.score?f.score.join(' : '):match.liveScore?`${hs} : ${as}`:'—';
}
function stop(){playing=false;epoch++;previous=0;$('play').textContent='播放'}
function move(i){index=Math.min(match.frames.length-1,Math.max(i,0));time=match.frames[index].time;render()}
function animate(now,k){
 if(!playing||k!==epoch)return;
 if(previous)time+=Math.min(.12,(now-previous)/1000)*Number($('rate').value);
 previous=now;const next=at(time);if(index!==next){index=next;render()}
 if(index>=match.frames.length-1)stop();else requestAnimationFrame(t=>animate(t,k));
}
function dl(target, rows){
 target.replaceChildren();
 for(const [label,value] of rows){target.append(element('dt',label),element('dd',truth(value)))}
}
function fill(){
 stop();
 $('home').textContent=match.home.name;$('away').textContent=match.away.name;
 $('seek').max=match.frames.length-1;
 $('events').replaceChildren();
 if(!match.events.length)$('events').append(element('li','回放沒有進球事件'));
 for(const e of match.events){
  const li=element('li'),name=e.side==='home'?match.home.name:e.side==='away'?match.away.name:'';
  const text=[numeric(e.time)?format(e.time):e.minute==null?'':e.minute+'′',name,e.name||'進球'].filter(Boolean).join(' · ');
  if(numeric(e.time)){const b=element('button',text,'event');b.type='button';b.onclick=()=>{stop();const i=at(e.time);move(match.frames[i].time<e.time?i+1:i)};li.append(b)}else li.textContent=text;
  $('events').append(li)
 }
 dl($('stats'),match.stats.length?match.stats:[['統計','未提供']]);
 dl($('source'),match.source);
 $('rosters').replaceChildren();
 $('player').replaceChildren();
 $('player').append(element('option','選擇球員')); $('player').children[0].value='';
 for(const t of [match.home,match.away])for(const p of t.players){
   const o=element('option',t.name+' · '+p.name);o.value=p.id;$('player').append(o);
 }
 for(const side of [match.home,match.away]){
  const box=element('div'),ul=element('ul');
  box.append(element('p',side.name),ul);
  for(const p of side.players)ul.append(element('li',p.display));
  if(!side.players.length)ul.append(element('li','未提供'));
  $('rosters').append(box)
 }
 $('replay').hidden=false;move(0);
}
function load(raw,source){
 try{
  const parsed=normalize(raw,source);
  match=parsed;fill();$('replay').dataset.loaded='native';$('status').textContent='已載入：'+source;return true;
 }catch(e){$('status').textContent='無法讀取：'+e.message;return false}
}
$('play').onclick=()=>{if(!match)return;if(playing){stop();return}
 if(index>=match.frames.length-1)move(0);playing=true;previous=0;$('play').textContent='暫停';
 const k=++epoch;requestAnimationFrame(t=>animate(t,k))};
$('prev').onclick=()=>{stop();move(index-1)};$('next').onclick=()=>{stop();move(index+1)};
$('player').onchange=()=>{if(match)render()};
$('seek').oninput=()=>{stop();move(Number($('seek').value))};
$('file').onchange=async()=>{const file=$('file').files[0];if(!file)return;
 try{if(file.size>50*1024*1024)throw Error('檔案大於 50 MiB');load(JSON.parse(await file.text()),file.name)}
 catch(e){$('status').textContent='無法讀取：'+e.message}finally{$('file').value=''}};
$('sample').disabled=!window.OPEN_FOOTBALL_SAMPLE;
$('sample').onclick=()=>load(window.OPEN_FOOTBALL_SAMPLE,'內附原生範例');
if(window.OPEN_FOOTBALL_SAMPLE)$('sample').onclick();
