const vm=require('vm'),fs=require('fs'),assert=require('assert/strict');
const html=fs.readFileSync('index.html','utf8'),script=html.slice(html.indexOf('// Collectibles use the same inventory'),html.indexOf('// Initialize once, after the collectible UI functions are installed.'));
const base={id:1,slug:'star',name:'Звезда',tier:'common',serial:1,price:1000,background:'Золотой',traits:{colors:['#aa2211','#332211'],accent:'#aa2211',effect_id:'halo',pattern_id:'stars',background:'Золотой',effect:'Ореол',pattern:'Звёзды',shade:'Золото',code:'AABBCC'}};
const state={items:[base],labels:{common:'Обычный'},catalog:{common:[base]},keys:{common:1},profile:{title:'Игрок',style:{theme:'ice',frame:'gold',theme_icon:'❄️'},display_name:'Игрок',balance:1200,coins:3,nft_count:1,nft_value:1000,unique_count:1,catalog_count:10,referrals:0,favorite:base},notifications:[]};
const publicProfile={id:'123',display_name:'<Игрок>',title:'Титул',style:state.profile.style,nft_count:1,unique_count:1,catalog_count:10,nft_value:'1000',favorite:base};
const prefs={},nodes={},calls=[];const cl=()=>({set:new Set(),toggle(k,v){if(v)this.set.add(k);else this.set.delete(k)},contains(k){return this.set.has(k)}});
function we(id){return nodes[id]??={id,innerHTML:'',textContent:'',value:'',hidden:false,style:{},attrs:{},classList:cl(),setAttribute(k,v){this.attrs[k]=v},querySelectorAll(){return []},pause(){this.paused=true}}}
const docs={hidden:false,body:we('body'),querySelectorAll:()=>[],querySelector:()=>({id:'section-profile'})};
let savedRewards={daily_xp:100,premium_xp:200,event_name:'',event_bonus:0,event_until:0,event_active:false};
const hist={rows:[{id:'1',source:'transfer_money',balance_delta:'9223372036854775807',coins_delta:'-1',balance_after:'9223372036854775807',coins_after:'2',at:1760000000}],next:null};
const c=vm.createContext({console,URLSearchParams,location:{search:''},document:docs,window:{Telegram:{WebApp:{initData:'mock',initDataUnsafe:{user:{id:7}}}},matchMedia:()=>({matches:false})},localStorage:{getItem:k=>prefs[k],setItem:(k,v)=>prefs[k]=v},we,wm:x=>x+' ¢',wi:x=>x.name,winterState:state,winterView:'cases',winterBusy:false,winterRender(){},winterCase(){},winterShow(){},winterRequest(){},winterProfile(){},winterMainCases(){},switchNavTab(){},openAdminModal(){},closeAdminModal(){},userMedals:'',userBalance:0,userCoins:0,webIsAdmin:true,boostMusicOn:false,boostMusicSet(){},setTimeout:()=>1,clearTimeout:()=>{},confirm:()=>true,
fetch:async(url,opts)=>{
 calls.push([url,opts]);const [path,q]=url.split('?'),params=new URLSearchParams(q);let data={};
 if(path==='/api/community')data=params.get('mode')==='profile'?{profile:publicProfile}:{players:[{id:'123',name:'<Игрок>',username:'player',unique:3,count:9}]};
 if(path==='/api/balance_history')data=hist;
 if(path==='/api/admin/dashboard'){
  const mode=params.get('mode');
  if(mode==='search')data={players:[{id:'123',name:'Тест',banned:true}]};
  if(mode==='player')data={player:{id:'123',name:'Тест',balance:'1000',coins:'10',banned:true},history:hist,legacy:[{kind:'Кейс',detail:'<script>',at:1760000000}]};
  if(mode==='flags')data={rows:[{id:'1',sender:'123',recipient:'234',amount:'8000000000',flags:['large','rapid'],at:1760000000}],next:null};
  if(mode==='audit')data={rows:[{id:'1',actor:'7',action:'calendar_settings',detail:'Сохранено',at:1760000000}],next:null};
  if(mode==='chart')data={samples:[{at:1760000000,active:2,bot:1,web:1,economy:'9000000000000000000',coins:'12'},{at:1760000900,active:3,bot:2,web:2,economy:'9100000000000000000',coins:'15'}]};
  if(mode==='rewards'){if(opts.method==='POST'){savedRewards={...JSON.parse(opts.body),event_active:true,event_until:Math.floor(Date.now()/1000)+3600};}data={settings:savedRewards}}
 }
 if(path==='/api/winter'){if(opts.method==='POST'){state.items.unshift({...base,id:2,serial:2});data={state,result:'Новый NFT',winner:['common','Звезда',2]}}else data={state}}
 return {ok:true,json:async()=>data};
}});
vm.runInContext(script,c);const run=s=>vm.runInContext(s,c);
(async()=>{
 await run("nftOpen('community')");assert.match(we('community-results').innerHTML,/&lt;Игрок&gt;/);assert.match(we('community-results').innerHTML,/уникальных/);
 await run("communityTab('search')");we('community-query').value='player';await run("communityFetch('search','player')");assert.match(we('community-results').innerHTML,/openPublicPlayer/);
 await run("openToolsPanel('public','123')");assert.match(we('winter-body').innerHTML,/Титул|Любимый NFT/);assert.doesNotMatch(we('winter-body').innerHTML,/Баланс|bank|История/);
 await run("nftOpen('history')");assert.match(we('winter-body').innerHTML,/9.223.372.036.854.775.807/);assert.match(we('winter-body').innerHTML,/Перевод игроку/);
 run("nftOpen('settings');gameSetting('motion');gameSetting('sound')");assert.equal(we('boost-music').muted,true);assert.equal(JSON.parse(prefs.flippy_prefs_7).motion,false);
 await run("winterView='cases';winterOpen('common')");assert.match(we('nft-reveal-card').innerHTML,/#2/);assert.equal(we('nft-reveal').hidden,false);run('closeNftReveal()');assert.equal(we('nft-reveal').hidden,true);
 run("adminTab='players'");await run("loadAdminStats()");we('admin-player-query').value='123';await run("adminFindPlayer()");assert.match(we('admin-search-results').innerHTML,/Заблокирован/);
 await run("adminPlayerOpen('123')");assert.match(we('admin-stats-body').innerHTML,/&lt;script&gt;/);assert.match(we('admin-stats-body').innerHTML,/Изменения баланса/);
 run("adminTab='flags'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/5\+ переводов/);
 run("adminTab='audit'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/Админ 7/);
 run("adminTab='charts'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/metric-bars/);assert.match(we('admin-stats-body').innerHTML,/9.100.000.000.000.000.000/);
 run("adminTab='rewards'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/Обычный XP/);
 for(const [k,v] of Object.entries({'reward-daily':'150','reward-premium':'300','reward-event-name':'Событие','reward-bonus':'100','reward-duration':'1'}))we(k).value=v;
 await run("saveAdminRewards()");assert.equal(savedRewards.daily_xp,150);assert.match(we('reward-status').textContent,/сохранены/);
 console.log('Community, public profile, exact ledger, settings, server item reveal, admin search, flags, audit, charts and reward editor passed.');
})().catch(e=>{console.error(e);process.exitCode=1});
