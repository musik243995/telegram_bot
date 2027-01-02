const vm=require('vm'),fs=require('fs'),assert=require('assert/strict');
const html=fs.readFileSync('index.html','utf8'),script=html.slice(html.indexOf('// Collectibles use the same inventory'),html.indexOf('// Initialize once, after the collectible UI functions are installed.'));
{
 const sandbox={};
 vm.runInNewContext(html.slice(html.indexOf('function seasonView('),html.indexOf('function seasonPrize(')),sandbox);
 const pass={xp:9900,season_end:0,claims:[],premium:true,ticket_names:{cats:"Кошара"},keys:{cats:2},
             rewards:Array.from({length:100},()=>['1 000 000 ¢','2 000 000 ¢']),final_odds:'Spectrum'};
 pass.rewards[99]=['Bronze','Автокейс'];
 const render=(data)=>sandbox.passContent({...pass,...data},String,String);
 for(const [xp,claimed] of [[9900,false],[10000,false],[10000,true]]){
  const content=render({xp,claims:claimed?[[100,true]]:[]});
  assert.equal((content.match(/class="fp-step/g)||[]).length,100);
  assert.doesNotMatch(content,/Автокейс|автоматическое открытие|Spectrum|winterpepe/);
  assert.match(content,/Сюрприз/);
  assert.match(content,/1 млн ¢/);
  assert.match(content,/data-fp="redeem" data-tier="cats"/);
  assert.equal(content.includes('data-level="100" data-premium="1"'),xp===10000&&!claimed);
  assert.equal(content.includes('Сюрприз, получено'),claimed);
 }
 const free=render({xp:2465,premium:false,claims:[[1,false]]});
 assert.equal((free.match(/data-fp="claim"/g)||[]).length,23);
 assert.doesNotMatch(free,/data-premium="1"/);
 assert.match(free,/Забрать всё · 23/);
 assert.match(free,/35 XP до уровня 25/);
 assert.match(render({xp:0}),/data-fp="takeall" disabled/);
 for(const path of ['index.html','web/index.html']){
  assert.doesNotMatch(fs.readFileSync(path,'utf8'),/api\/(?:roll_sim|get_sims|sim_market)|сим-карт|мои симки/i);
 }
}
const base={id:1,slug:'star',name:'Звезда',tier:'common',serial:1,price:1000,background:'Золотой',traits:{colors:['#aa2211','#332211'],accent:'#aa2211',effect_id:'halo',pattern_id:'stars',background:'Золотой',effect:'Ореол',pattern:'Звёзды',shade:'Золото',code:'AABBCC'}};
const state={items:[base],labels:{common:'Обычный'},catalog:{common:[base]},keys:{common:1},profile:{title:'Игрок',style:{theme:'ice',frame:'gold',theme_icon:'❄️'},display_name:'Игрок',balance:1200,coins:3,nft_count:1,nft_value:1000,unique_count:1,catalog_count:10,referrals:0,favorite:base},notifications:[]};
const publicProfile={id:'123',display_name:'<Игрок>',title:'Титул',style:state.profile.style,nft_count:1,unique_count:1,catalog_count:10,nft_value:'1000',favorite:base};
const prefs={},nodes={},calls=[];const cl=()=>({set:new Set(),toggle(k,v){if(v)this.set.add(k);else this.set.delete(k)},contains(k){return this.set.has(k)}});
function we(id){return nodes[id]??={id,innerHTML:'',textContent:'',value:'',hidden:false,style:{},attrs:{},classList:cl(),setAttribute(k,v){this.attrs[k]=v},querySelectorAll(){return []},pause(){this.paused=true}}}
const docs={addEventListener(){},hidden:false,body:we('body'),querySelectorAll:()=>[],querySelector:()=>({id:'section-profile'})};
let savedRewards={daily_xp:100,premium_xp:200,event_name:'',event_bonus:0,event_until:0,event_active:false};
let subscriptions={news:false,digest:false};
let poll={id:'9',question:'Что добавить?',options:[{label:'Коллекции',votes:2,percent:100},{label:'Питомцы',votes:0,percent:0}],total:2,closed:false,at:1760000000,own:null};
base.traits.rarity={score:82,total:100,at:1760000000,components:{background:{percent:5},effect:{percent:10},pattern:{percent:19}},serial_points:100};

let opsState={maintenance:false,features:{cases:true,market:true},testing:{cases:false,market:false},alerts:false};
let transferBlocks=[];
let home=['pass','cases','calendar','market','collections','search','history','records'];
let jobs=[],seen=[];
let caseDefinitions={revision:0,now:Math.floor(Date.now()/1000),cases:[{tier:'common',label:'Обычный',start:null,end:null,xp:300,items:[{slug:'star',name:'Звезда',price:1000,weight:3},{slug:'moon',name:'Луна',price:2000,weight:1}]}]};
const feeds=[{id:'transfer:44',kind:'transfer',title:'Получен перевод',body:'1000 ¢',at:1760000000},{id:'news:2',kind:'news',title:'Новости',body:'<Обновление>',at:1760000001}];
const hist={rows:[{id:'1',source:'transfer_money',balance_delta:'9223372036854775807',coins_delta:'-1',balance_after:'9223372036854775807',coins_after:'2',at:1760000000}],next:null};
const c=vm.createContext({crypto:require('crypto').webcrypto,FREE_CASE_TIER:"dailyfree",selectedWinterCase:null,winterCaseOrder:o=>Object.keys(o),winterCaseKeys:(s,t)=>"🔑 "+(s.keys[t]||0),console,URLSearchParams,location:{search:''},document:docs,window:{Telegram:{WebApp:{initData:'mock',initDataUnsafe:{user:{id:7}}}},matchMedia:()=>({matches:false})},localStorage:{getItem:k=>prefs[k],setItem:(k,v)=>prefs[k]=v},we,wm:x=>x+' ¢',wi:x=>x.name,winterState:state,winterView:'cases',winterBusy:false,winterRender(){},winterCase(){},winterShow(){},winterRequest(){},winterProfile(){},winterMainCases(){},switchNavTab(){},openAdminModal(){},closeAdminModal(){},userMedals:'',userBalance:0,userCoins:0,webIsAdmin:true,boostMusicOn:false,boostMusicSet(){},setTimeout:()=>1,setInterval:()=>1,clearTimeout:()=>{},confirm:()=>true,
fetch:async(url,opts)=>{
 calls.push([url,opts]);const [path,q]=url.split('?'),params=new URLSearchParams(q);let data={};
 if(path==='/api/community')data=params.get('mode')==='profile'?{profile:publicProfile}:{players:[{id:'123',name:'<Игрок>',username:'player',unique:3,count:9}]};
 if(path==='/api/balance_history')data=hist;
 if(path==='/api/hub'){
   const mode=params.get('mode');
   if(mode==='news')data={articles:[{id:'1',title:'<Новость>',body:'Текст обновления',at:1760000000}],subscriptions};
   if(mode==='polls')data={polls:[poll]};
   if(mode==='vote'){const body=JSON.parse(opts.body);assert.equal(body.id,'9');poll={...poll,own:body.choice,options:[{label:'Коллекции',votes:2,percent:67},{label:'Питомцы',votes:1,percent:33}],total:3};data={poll}}
   if(mode==='subscription'){const body=JSON.parse(opts.body);subscriptions={...subscriptions,[body.key]:body.enabled};data={subscriptions}}
   if(mode==='daily')data={daily:{day:params.get('day')==='yesterday'?'2026-12-15':'2026-12-16',opened:3,rare:1,sales:2,daily:true,tracked:true,operations:5,net:'2000000',coins:'-1'},subscriptions};
   if(mode==='records')data={records:{cases:30,opened:15,nft:10,unique:8,best_nft:'1000000',sold:3,best_sale:'20000000',peak:'8000000000',largest_transfer:'1200000'}};
 }

 if(path==='/api/player-tools'){
  const mode=params.get('mode'),body=opts?.body?JSON.parse(opts.body):null;
  if(mode==='home'){if(body)home=body.layout;data={layout:home,features:opsState.features}}
  if(mode==='search')data={players:[{id:'123',name:'<Игрок>',username:'player'}],nfts:[{id:'9',slug:'star',name:'<Звезда>',serial:'12',tier:'common',price:'9223372036854775807',mine:false}],catalog:[]};
  if(mode==='chart')data={points:[{day:'2026-12-15',balance:'1000'},{day:'2026-12-16',balance:'9223372036854775807'}],current:'9223372036854775807'};
  if(mode==='notifications')data={notifications:feeds,read:seen};
  if(mode==='read'){seen=[...new Set([...seen,...body.ids])];data={read:seen}}
 }
 if(path==='/api/admin/operations'){
  const mode=params.get('mode'),body=opts?.body?JSON.parse(opts.body):null;
  const features={cases:'Кейсы',market:'NFT-маркет'};
  if(mode==='settings'){if(body){if(body.kind==='feature'||body.kind==='test'){opsState.testing[body.payload.key]=body.kind==='test'&&body.payload.enabled;opsState.features[body.payload.key]=body.kind==='test'?!body.payload.enabled:body.payload.enabled;}else opsState[body.kind]=body.payload.enabled}data={settings:opsState,features}}
  if(mode==='transfer_blocks'){if(body){if(body.minutes){assert.equal(body.target,'@player');assert.equal(body.minutes,60);transferBlocks=[{uid:'9007199254740993',username:'player',name:'<Игрок>',until:Math.floor(Date.now()/1000)+3600,actor:'7'}]}else{assert.equal(body.target,'9007199254740993');transferBlocks=[]}}data={blocks:transferBlocks}}
  if(mode==='schedule'){if(body)jobs.push({id:'1',kind:body.kind,payload:body.payload,status:'pending',at:body.at,actor:'7'});data={jobs,features}}
  if(mode==='cancel'){jobs[0].status='cancelled';data={jobs}}
  if(mode==='cases'){
   if(body){assert.equal(body.revision,caseDefinitions.revision);const current=caseDefinitions.cases.find(x=>x.tier===body.tier);if(current){current.items=body.items.map(i=>({...i,price:Number(i.price),weight:Number(i.weight)}))}else{assert.equal(body.tier,'new');caseDefinitions.cases.push({...body,tier:'e1234567890',label:'🎟 '+body.label,items:body.items.map(i=>({...i,slug:'n'+'a'.repeat(20),price:Number(i.price),weight:Number(i.weight)}))})}caseDefinitions.revision++}
   data=caseDefinitions;
  }
  if(mode==='performance')data={database:{status:'ok',ms:12.5,at:Math.floor(Date.now()/1000)},latency:{bot:{count:4,avg:100,p95:200,max:200,errors:0},web:{count:5,avg:20,p95:45,max:45,errors:0}},uptime:120};
  if(mode==='duplicates')data={duplicates:[{slug:'<star>',serial:'12',ids:['1','2'],count:2}],counters:[]};
 }
 if(path==='/api/admin/dashboard'){
  const mode=params.get('mode');
  if(mode==='search')data={players:[{id:'123',name:'Тест',banned:true}]};
  if(mode==='player')data={player:{id:'123',name:'Тест',balance:'1000',coins:'10',banned:true},history:hist,legacy:[{kind:'Кейс',detail:'<script>',at:1760000000}]};
  if(mode==='flags')data={rows:[{id:'1',sender:'123',recipient:'234',amount:'8000000000',flags:['large','rapid'],at:1760000000}],next:null};
  if(mode==='audit')data={rows:[{id:'1',actor:'7',action:'calendar_settings',detail:'Сохранено',at:1760000000}],next:null};
  if(mode==='chart')data={samples:[{at:1760000000,active:2,bot:1,web:1,economy:'9000000000000000000',coins:'12'},{at:1760000900,active:3,bot:2,web:2,economy:'9100000000000000000',coins:'15'}]};
  if(mode==='rewards'){if(opts.method==='POST'){savedRewards={...JSON.parse(opts.body),event_active:true,event_until:Math.floor(Date.now()/1000)+3600};}data={settings:savedRewards}}
 }
 if(path==='/api/winter'){
  if(opts.method==='POST'){
    const body=JSON.parse(opts.body);
    if(body.op==='sell_all'){
      assert.equal(body.token,'a'.repeat(32));
      state.items=state.items.filter(i=>i.market_price);
      state.bulk_sale={count:0,total:'0',listed:state.items.length,token:'b'.repeat(32)};
      state.profile.balance+=1000;state.profile.favorite=null;state.profile.nft_count=state.items.length;
      data={receipt:body.receipt,result:'Продано NFT: 1. На баланс зачислено 1000 ¢.'}
    }else{state.items.unshift({...base,id:2,serial:2});data={state,result:'Новый NFT',winner:[state.items[0]]}}
  }else data={state}
 }
 return {ok:true,json:async()=>data};
}});
vm.runInContext(script,c);const run=s=>vm.runInContext(s,c);
(async()=>{
 await run("nftOpen('community')");assert.match(we('community-results').innerHTML,/&lt;Игрок&gt;/);assert.match(we('community-results').innerHTML,/уникальных/);
 await run("communityTab('search')");we('community-query').value='player';await run("communityFetch('search','player')");assert.match(we('community-results').innerHTML,/openPublicPlayer/);
 await run("openToolsPanel('public','123')");assert.match(we('winter-body').innerHTML,/Титул|Любимый NFT/);assert.doesNotMatch(we('winter-body').innerHTML,/Баланс|bank|История/);
 await run("nftOpen('history')");assert.match(we('winter-body').innerHTML,/9.223.372.036.854.775.807/);assert.match(we('winter-body').innerHTML,/Перевод игроку/);
 run("nftOpen('settings');gameSetting('motion');gameSetting('sound')");assert.equal(we('boost-music').muted,true);assert.equal(JSON.parse(prefs.flippy_prefs_7).motion,false);
 await run("winterView='cases';winterRequest(undefined,true)");await run("winterOpen('common')");assert.match(we('nft-reveal-card').innerHTML,/#2/);assert.equal(we('nft-reveal').hidden,false);run('closeNftReveal()');assert.equal(we('nft-reveal').hidden,true);
 run("adminTab='players'");await run("loadAdminStats()");we('admin-player-query').value='123';await run("adminFindPlayer()");assert.match(we('admin-search-results').innerHTML,/Заблокирован/);
 await run("adminPlayerOpen('123')");assert.match(we('admin-stats-body').innerHTML,/&lt;script&gt;/);assert.match(we('admin-stats-body').innerHTML,/Изменения баланса/);
 run("adminTab='flags'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/5\+ переводов/);
 run("adminTab='audit'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/Админ 7/);
 run("adminTab='charts'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/metric-bars/);assert.match(we('admin-stats-body').innerHTML,/9.100.000.000.000.000.000/);
 run("adminTab='rewards'");await run("loadAdminStats()");assert.match(we('admin-stats-body').innerHTML,/Обычный XP/);
 for(const [k,v] of Object.entries({'reward-daily':'150','reward-premium':'300','reward-event-name':'Событие','reward-bonus':'100','reward-duration':'1'}))we(k).value=v;
 await run("saveAdminRewards()");assert.equal(savedRewards.daily_xp,150);assert.match(we('reward-status').textContent,/сохранены/);

 await run("nftOpen('settings')");assert.match(we('winter-body').innerHTML,/Тема Web App/);
 assert.equal(run('gamePrefs.theme'),'neon');assert.match(we('winter-body').innerHTML,/Неон/);
 run("setAppTheme('ice')");assert.equal(JSON.parse(prefs.flippy_prefs_7).themeChosen,true);
 run("setAppTheme('midnight')");assert.equal(we('body').attrs['data-app-theme'],'midnight');assert.equal(JSON.parse(prefs.flippy_prefs_7).theme,'midnight');
 await run("nftOpen('community')");await run("communityTab('news')");assert.match(we('community-results').innerHTML,/&lt;Новость&gt;/);
 await run("hubSubscription('news',true)");assert.equal(subscriptions.news,true);
 await run("communityTab('polls')");assert.match(we('community-results').innerHTML,/Что добавить/);
 await run("hubVote('9',1)");assert.equal(poll.own,1);assert.match(we('community-results').innerHTML,/✓ Питомцы/);
 await run("nftOpen('summary')");assert.match(we('winter-body').innerHTML,/2026-12-16/);
 await run("openDailySummary('yesterday')");assert.match(we('winter-body').innerHTML,/2026-12-15/);
 await run("hubSubscription('digest',true)");assert.equal(subscriptions.digest,true);
 await run("nftOpen('records')");assert.match(we('winter-body').innerHTML,/8.000.000.000/);
 // All catalog previews remain visible in the album, even for unowned collectibles.
 run("winterState.album=[{tier:'common',owned:1,total:2,claimed:false,xp:300,items:[{slug:'star',name:'Звезда',owned:true},{slug:'moon',name:'Луна',owned:false}]}];nftAlbumRender()");
 const albumMarkup=we('winter-body').innerHTML;
 assert.match(albumMarkup,/nft-stamp owned/);
 assert.match(albumMarkup,/nft-stamp missing/);
 assert.match(albumMarkup,/winter-image\/moon\?v=20261219c/);
 assert.match(albumMarkup,/Не собран/);
 assert.match(html,/\.nft-stamp\.missing img\{opacity:1;/);
 run("nftSelectedId=1;winterView='item';nftItemRender()");assert.match(we('winter-body').innerHTML,/Индекс редкости/);assert.match(we('winter-body').innerHTML,/5%/);
 run("showNftReveal(winterState.items.find(x=>x.id===1))");assert.equal(we('nft-reveal-card').attrs['data-reveal-effect'],'halo');assert.match(we('nft-reveal-card').innerHTML,/Индекс 82\/100/);
 await run("nftOpen('search')");we('global-query').value='star';await run('globalSearch()');assert.match(we('global-results').innerHTML,/&lt;Звезда&gt;/);assert.match(we('global-results').innerHTML,/9223372036854775807/);
 await run("nftOpen('balance')");assert.match(we('winter-body').innerHTML,/polyline/);assert.match(we('winter-body').innerHTML,/9.223.372.036.854.775.807/);
 await run("refreshHome()");run("nftOpen('home');homeToggle('market');homeMove('calendar',-1)");await run("saveHomeLayout()");assert.equal(home.includes('market'),false);assert.equal(we('home-market').hidden,true);assert.ok(home.indexOf('calendar')<home.indexOf('cases'));
 run("winterView='notifications';we('winter-panel').hidden=false");await run('activityTick()');assert.match(we('winter-body').innerHTML,/Получен перевод/);assert.match(we('winter-body').innerHTML,/2 непрочитанных/);await run('markAllNotices()');assert.equal(seen.length,2);assert.match(we('winter-body').innerHTML,/0 непрочитанных/);run("setNoticeFilter('unread')");assert.match(we('winter-body').innerHTML,/Нет уведомлений/);
 run("adminTab='controls'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/Режим технических работ/);await run("opsToggle('maintenance',null,true)");assert.equal(opsState.maintenance,true);
 await run("opsToggle('feature','market',false)");assert.equal(opsState.features.market,false);
 assert.match(we('admin-stats-body').innerHTML,/Функции и тестирование/);
 await run("opsToggle('test','cases',true)");assert.equal(opsState.features.cases,false);assert.equal(opsState.testing.cases,true);assert.match(we('admin-stats-body').innerHTML,/current test/);
 await run("opsToggle('feature','cases',true)");assert.equal(opsState.features.cases,true);assert.equal(opsState.testing.cases,false);
 run("adminTab='transfer_blocks'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/Нет активных блокировок/);
 we('block-target').value='@player';we('block-duration').value='60';await run('submitTransferBlock()');
 assert.equal(transferBlocks.length,1);assert.match(we('admin-stats-body').innerHTML,/&lt;Игрок&gt;/);assert.match(we('admin-stats-body').innerHTML,/9007199254740993/);
 await run("removeTransferBlock('9007199254740993')");assert.equal(transferBlocks.length,0);assert.match(we('admin-stats-body').innerHTML,/Нет активных блокировок/);

 run("adminTab='schedule'");await run('loadAdminStats()');we('ops-kind').value='news';run('scheduleFields()');we('ops-title').value='Праздник';we('ops-text').value='Тест';we('ops-at').value=new Date(Date.now()+120000-60000*new Date().getTimezoneOffset()).toISOString().slice(0,16);await run('saveOpsSchedule()');assert.equal(jobs.length,1);assert.equal(jobs[0].status,'pending');await run("cancelOpsSchedule('1')");assert.equal(jobs[0].status,'cancelled');
 run("adminTab='duplicates'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/&lt;star&gt;/);
 run("adminTab='backup'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/Создать и скачать/);
 run("adminTab='cases'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/Редактор NFT-кейсов/);
 run("editCase('common')");assert.match(we('case-admin-editor').innerHTML,/Сохранить/);assert.match(we('case-chance-0').textContent,/75%/);
 run("caseDraft.items[0].price='1234';caseDraft.items[0].weight='1';updateCaseChances()");assert.match(we('case-chance-0').textContent,/50%/);
 await run('saveCaseDraft()');assert.equal(caseDefinitions.cases[0].items[0].price,1234);assert.equal(caseDefinitions.revision,1);
 run("adminTab='collections'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/Создать коллекцию/);
 run("editCase('new');caseDraft.label='Новый выпуск';caseDraft.items[0].name='Новый NFT';caseDraft.items[0].image='dGVzdA=='");await run('saveCaseDraft()');
 assert.match(we('admin-stats-body').innerHTML,/e1234567890/);assert.equal(caseDefinitions.revision,2);
 run("adminTab='performance'");await run('loadAdminStats()');assert.match(we('admin-stats-body').innerHTML,/PostgreSQL/);assert.match(we('admin-stats-body').innerHTML,/Работает/);assert.match(we('admin-stats-body').innerHTML,/95% быстрее/);

 // Exercise the actual case view from its original script, not just mocked UI functions.
 const early=html.slice(html.indexOf("const FREE_CASE_TIER="),html.indexOf("async function winterAct(d)"));
 vm.runInContext(early,c);
 run("winterState={...winterState,catalog:{...winterState.catalog,dailyfree:[{name:'Nightbreaker',slug:'dailyblackhorse',price:5000000,weight:0.2},{name:'Prize',slug:'dailyhorsegzhel',price:30000,weight:99.8}]},free_case:{remaining:10,limit:10,reset_at:Date.now()/1000+3600}};winterCase('dailyfree')");
 assert.match(we('winter-body').innerHTML,/Открыть бесплатно/);
 assert.match(we('winter-body').innerHTML,/10 \/ 10/);
 assert.match(we('winter-body').innerHTML,/0,2%/);
 assert.match(we('winter-body').innerHTML,/free-jackpot/);
 const actualCases=JSON.parse(fs.readFileSync('season_cases.json','utf8'));
 actualCases.dailyfree=JSON.parse(fs.readFileSync('flippy_catalog.json','utf8')).dailyfree;
 c.actualCases=actualCases;
 for(const [tier,items] of Object.entries(actualCases)){
   const cover=run("liveTile({...winterState,catalog:actualCases},'"+tier+"')");
   assert.ok(cover.includes('/winter-image/chest-'+tier+'"'));
   const images=Array.from(cover.matchAll(/src="\/winter-image\/([^"?]+)/g),m=>m[1]);
   assert.equal(images.length,3);
   assert.notEqual(images[1],images[2]);
   for(const slug of images.slice(1))assert.ok(items.some(i=>i.slug===slug));
   assert.doesNotMatch(cover,/vault-loot|vault-slot|shell-front|shell-back/);
 }
 assert.equal(run("previewPair('custom',[{slug:'a'},{slug:'a'}]).length"),1);
 run("renderWinterMainCases()");
 assert.equal(we('ice-left').textContent,'Осталось 10 из 10');
 run("winterState.catalog.dailyfree=actualCases.dailyfree;winterCase('dailyfree')");
 assert.match(we('winter-body').innerHTML,/1–1,03 млн ¢/);
 assert.match(we('winter-body').innerHTML,/1,78–1,92 млн ¢/);
 assert.match(we('winter-body').innerHTML,/Чёрный конь.*5 млн ¢/);
 assert.doesNotMatch(we('winter-body').innerHTML,/дешевле открытия|200 000 ¢/);
 run("winterState.free_case.remaining=0;winterCase('dailyfree')");
 assert.match(we('winter-body').innerHTML,/disabled.*Лимит исчерпан/);
 assert.match(we('winter-body').innerHTML,/0 \/ 10/);
 run("winterState={...winterState,cash_costs:{cats:500000},profile:{balance:600000},keys:{cats:0},catalog:{...winterState.catalog,cats:[{name:'Misty Ash',slug:'catsmistyash',price:350000,weight:1}]},labels:{cats:'Кошара кейс'}};winterCase('cats')");
 assert.match(we('winter-body').innerHTML,/Открыть за 500\s?000/);
 run("winterState.cash_costs.cats=1600000;winterState.catalog.cats=actualCases.cats.map((i,k)=>({...i,weight:[45,26,15,7,3.4,1.9,1,.45,.20,.05][k]}));winterCase('cats')");
 assert.match(we('winter-body').innerHTML,/дешевле открытия — 86%/);
 run("winterState.keys.cats=2;winterCase('cats')");
 assert.doesNotMatch(we('winter-body').innerHTML,/дешевле открытия/);
 assert.match(we('winter-body').innerHTML,/Открыть бесплатно · осталось 2/);
 run("adminBusy=true;closeAdminStats()");
 assert.equal(we('admin-stats-modal').style.display,'none');
 run("adminBusy=false");
 // Confirm/cancel flow for bulk collectible sales, not the old item inventory.
 state.items=[base,{...base,id:15,market_price:3000}];
 state.bulk_sale={count:1,total:'1000',listed:1,token:'a'.repeat(32)};
 await run("winterView='items';winterRequest(undefined,true)");
 run("nftInventoryRender()");
 assert.match(we('winter-body').innerHTML,/Продать всё/);
 let postCount=calls.filter(([url,opts])=>url==='/api/winter'&&opts.method==='POST').length;
 run("nftBulkSaleOpen()");
 assert.match(we('nft-bulk-sale-panel').innerHTML,/Вы точно хотите продать все NFT/);
 assert.match(we('nft-bulk-sale-panel').innerHTML,/На маркете останется NFT: 1/);
 assert.match(we('nft-bulk-sale-panel').innerHTML,/1.000/);
 run("nftBulkSaleCancel()");
 assert.equal(we('nft-bulk-sale-panel').innerHTML,'');
 assert.equal(calls.filter(([url,opts])=>url==='/api/winter'&&opts.method==='POST').length,postCount);
 run("nftBulkSaleOpen()");await run("nftBulkSaleConfirm()");
 await run("nftBulkSaleConfirm()");
 assert.equal(calls.filter(([url,opts])=>url==='/api/winter'&&opts.method==='POST').length,postCount+1);
 assert.doesNotMatch(we('winter-body').innerHTML,/Продать всё/);
 assert.match(we('nft-notice').textContent,/Продано NFT: 1/);
 assert.equal(run("odds31(100,200)"),4500);
 assert.equal(run("odds31(100,100)"),0);
 assert.equal(run("odds31(10,1000)"),90);
 assert.equal(run("batchQuote31({keys:{cats:2},cash_costs:{cats:5e5},profile:{balance:5e5}},'cats',3).cost"),5e5);
 assert.equal(run("batchQuote31({free_case:{remaining:2},keys:{}},'dailyfree',3).available"),false);
 run("winterState={...winterState,profile:{...winterState.profile,game_id:12345678,telegram_id:777},items:[{id:33,name:'Test',slug:'star',price:100},{id:34,name:'Locked',locked:true,price:120}],catalog:{x:[{slug:'cat',name:'Misty',price:200,weight:100}]}};renderID31()");
 assert.match(we('winter-body').innerHTML,/Легендарный/);
 run("draw31();pick31(0)");
 assert.match(we('winter-body').innerHTML,/45.00%/);
 assert.doesNotMatch(we('winter-body').innerHTML,/Locked/);
 run("lab31={pool:winterState.catalog,costs:{},supply:[],logs:[],codes:[],duplicates:0};renderLab31();simulate31()");
 assert.match(we('report31').innerHTML,/100000/);
 assert.match(we('admin-stats-body').innerHTML,/Промокоды на NFT/);
 console.log("Workshop views, target selection, odds, 100000 simulated drops passed.");
 console.log('New operations UI workflows passed.');
 console.log('Previous dashboard flows + settings/theme persistence, news, voting, subscriptions, daily summary, records, rarity and unique reveal passed.');

})().catch(e=>{console.error(e);process.exitCode=1});

// A stalled GET or response body must not hold the shared action lock indefinitely.
(async()=>{
 let calls=0,expire,signal;
 const win={fetch:async(url,opts)=>{
   calls++;signal=opts.signal;
   if(calls===1)return new Promise(()=>{});
   if(calls===2)return {status:200,arrayBuffer:()=>new Promise(()=>{})};
   return new Response('{"ok":true}',{status:200});
 }};
 const ctx={window:win,tg:{initData:'test'},location:new URL("https://example.org/"),URL,Headers,Response,AbortController,
   setTimeout(fn){expire=fn;return 1},clearTimeout(){}};
 vm.runInNewContext(html.slice(html.indexOf('const rawFetch ='),html.indexOf('const tgUser =')),ctx);
 const read=win.fetch('/api/winter');
 expire();await assert.rejects(read,/Обновите раздел/);assert.ok(signal.aborted);
 const write=win.fetch('/api/winter',{method:'POST'});
 await Promise.resolve();expire();await assert.rejects(write,/перед повтором/);
 assert.ok(signal.aborted);assert.equal(calls,2);
 assert.equal((await (await win.fetch('/api/winter')).json()).ok,true);
 console.log('Read and write timeout recovery without duplicate requests passed.');
})().catch(e=>{console.error(e);process.exitCode=1});

// A proxy may send a plain status line even with a misleading content type.
(async()=>{
 let calls=0;
 const win={fetch:async()=>{
   calls++;
   return new Response(calls===2?'{"ok":true}':'500 Internal Server Error',{status:calls===2?200:500,headers:{'content-type':'application/json'}});
 }};
 const ctx={window:win,tg:{initData:'test'},location:new URL("https://example.org/"),URL,Headers,Response,AbortController,setTimeout,clearTimeout};
 vm.runInNewContext(html.slice(html.indexOf('const rawFetch ='),html.indexOf('const tgUser =')),ctx);
 assert.equal((await (await win.fetch('/api/winter')).json()).ok,true);
 assert.equal(calls,2);
 await assert.rejects(win.fetch('/api/winter',{method:'POST'}),/перед повтором/);
 assert.equal(calls,3);
 console.log('Malformed response recovery and single write passed.');
})().catch(e=>{console.error(e);process.exitCode=1});

// The last frame must align the exact issued NFT even if the catalog has changed.
(async()=>{
 const media={matches:false}, listeners=new Map();
 const doc={hidden:false,addEventListener:(k,f)=>listeners.set(k,f),removeEventListener:k=>listeners.delete(k)};
 const source=html.slice(html.indexOf('const CaseReel ='),html.indexOf('function reelArtwork('));
 const reel=vm.runInNewContext(source+'\nCaseReel',{document:doc,window:{matchMedia:()=>media},setTimeout,clearTimeout});
 const pools=Object.values(JSON.parse(fs.readFileSync('season_cases.json','utf8')));
 pools.push(JSON.parse(fs.readFileSync('flippy_catalog.json','utf8')).dailyfree,
  ['winterwatch','winterskull','winterpepe'].map(slug=>({slug})),[base]);
 const pos=f=>-parseFloat(f.transform.split('(')[1])/100-.5;
 const frames=reel.frames(),stop=pos(frames.at(-1));
 assert.equal(frames.at(-1).offset,1);
 for(let i=1;i<frames.length;i++){
  assert.ok(pos(frames[i])>pos(frames[i-1]));
  assert.ok(frames[i].offset>frames[i-1].offset);
 }
 assert.ok(frames.at(-2).offset<.25);
 assert.match(frames.at(-2).easing,/,1\)$/);
 for(const pool of pools){
  const render=i=>'<img src="'+i.slug+'">';
  const preview=reel.view(pool,render);
  for(const entry of [...pool,{slug:'archived'}]){
   const prize={...entry,id:995};
   const line=reel.lineup(pool,prize);
   assert.equal(line[stop],prize);
   assert.ok(line.every(i=>i===prize||pool.includes(i)));
   assert.ok(line.length>stop+2);
   assert.deepEqual(Array.from(preview.matchAll(/src="([^"]+)"/g),m=>m[1]),Array.from(line.slice(0,9),i=>i.slug));
  }
 }
 // Skipping cancels the animation and removes all callbacks without waiting for the watchdog.
 let skipFn,started,cancelled=false;
 const ready=new Promise(r=>{started=r});
 const skip={addEventListener(k,f){skipFn=f},removeEventListener(){skipFn=null}};
 const track={children:Array(9),insertAdjacentHTML(){},querySelectorAll(){return []},
  animate(){started();return {finished:new Promise(()=>{}),cancel(){cancelled=true}}}};
 const stage={isConnected:true,querySelector:()=>track};
 const spin=reel.play(stage,[base],base,i=>i.slug,skip);
 await ready;
 skipFn();
 await spin;
 assert.ok(cancelled&&skip.disabled);
 assert.equal(listeners.size,0);
 assert.equal(skipFn,null);
 media.matches=true;
 track.animate=()=>assert.fail('Animation started in reduced-motion mode');
 await reel.play(stage,[base],base,i=>i.slug,skip);
 console.log('Case reels passed for all 12 cases, the pass finale, single-item pools, skip and reduced motion.');
})().catch(e=>{console.error(e);process.exitCode=1});
