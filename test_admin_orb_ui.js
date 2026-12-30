const assert=require('assert/strict'),vm=require('vm'),fs=require('fs');
const html=fs.readFileSync('index.html','utf8');
assert.doesNotMatch(html,/id="admin-modal"/);
assert.match(html,/id="admin-orb" aria-label="Открыть админ-панель"/);
assert.match(html,/onclick="closeAdminStats\(\)">Закрыть/);
const start=html.indexOf('(function initAdminOrb() {');
assert.ok(start>=0);
const end=html.indexOf('})();',start)+5;
let opens=0;
const listeners={},orb={offsetLeft:10,offsetTop:66,style:{},addEventListener(n,f){listeners[n]=f},setPointerCapture(){}};
const context={document:{getElementById:id=>id==='admin-orb'?orb:null},window:{innerWidth:360,innerHeight:780},openAdminStats:()=>opens++};
vm.runInNewContext(html.slice(start,end),context);
listeners.pointerdown({clientX:30,clientY:80,pointerId:1});listeners.pointerup();
assert.equal(opens,1,'tap opens new panel directly');
listeners.pointerdown({clientX:30,clientY:80,pointerId:2});listeners.pointermove({clientX:70,clientY:100});listeners.pointerup();
assert.equal(opens,1,'drag must not open panel');
assert.equal(orb.style.left,'50px');
listeners.pointerdown({clientX:30,clientY:80,pointerId:3});listeners.pointercancel();listeners.pointerup();
assert.equal(opens,1,'cancel must not open panel');
listeners.click({detail:0});
assert.equal(opens,2,'keyboard opens new panel');
assert.equal((html.match(/winter-image\/[^\n]*\?v=20261219c/g)||[]).length,3,'all image consumers use a fresh cache version');
console.log('Admin orb tap, drag, keyboard and cache-version checks passed.');

const wallet=html.slice(html.indexOf("const amount=we('ice-amount')"),html.indexOf(' amount.onclick='));
const source={textContent:''}, display={getAttribute:()=> 'false',setAttribute(){}};
const paintWallet=vm.runInNewContext(wallet+'\npaint',{we:id=>id==='ice-amount'?display:source});
for(const [value,label] of [['1000000000000000','1 квд ¢'],['1250000000000000000','1,25 квин ¢'],['3250000000000000000000','3,25 секст ¢']]){
 source.textContent=value;
 paintWallet();
 assert.equal(display.textContent,label);
}
source.textContent='1000000000000000123';
display.getAttribute=()=> 'true';
paintWallet();
assert.equal(display.textContent.replace(/\s/g,''),'1000000000000000123¢');
