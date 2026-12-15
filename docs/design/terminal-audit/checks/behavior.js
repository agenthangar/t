var checks=0;
function assert(ok,m){checks++;if(!ok)throw Error(m);}
function flow(f){const root=roots.find(r=>r.dataset.preview===f);registry=root.scope;root.reset.click();}
function control(id,value){registry[id].value=value;registry[id].onchange({target:registry[id]});}
function click(label){const b=registry.actions.children.find(b=>b.textContent===label);assert(!!b,'Missing action: '+label);b.click();}
function text(s){return registry.screen.innerHTML.includes(s);}
function setting(k){const b=registry.screen.children.find(b=>b.dataset.action==='setting:'+k);assert(!!b,'Missing setting '+k);b.click();}
assert(text('SESSIONS'),'initial render');
assert(roots.length===5,'five command previews mounted');
for(const r of roots){
 assert(r.scope.screen.innerHTML.length>20,'visible initial screen '+r.dataset.preview);
 assert(r.scope['mirror-screen'].innerHTML===r.scope.screen.innerHTML,'white comparison matches '+r.dataset.preview);
 assert(r.scope.mirror.style.values['--bg']==='#ffffff','pure white comparison '+r.dataset.preview);
 assert(r.scope['white-view'].hidden===false,'paired comparison visible '+r.dataset.preview);
}

flow('config');setting('lock');const pending=registry.screen.innerHTML;
flow('open');click('Tab · mark');
assert(roots.find(r=>r.dataset.preview==='config').scope.screen.innerHTML===pending,'picker interaction preserves settings draft');
const marked=registry.screen.innerHTML;control('background','light');
assert(registry.screen.innerHTML===marked,'shared appearance update preserves picker marks');assert(registry['mirror-screen'].innerHTML===registry.screen.innerHTML,'white mirrors marked selection');
assert(roots.find(r=>r.dataset.preview==='config').scope.screen.innerHTML===pending,'shared appearance update preserves settings draft');
for(const r of roots)assert(r.scope.terminal.style.values['--bg']==='#ffffff','theme reaches '+r.dataset.preview);
flow('list');click('Go to t open preview');assert(text('SESSIONS'),'jump does not replace list');assert(globals['preview-open'].scrolled,'jump targets open panel');

for(const density of ['spacious','compact'])for(const platform of ['mac','linux'])for(const d of ['air','ocean','pine','iris'])for(const bg of ['dark','light','mono'])for(const size of ['80,24','44,20','32,12','120,12'])for(const scenario of ['normal','empty','error','long']){
 control('density',density);control('platform',platform);buttons.find(b=>b.dataset.design===d).click();control('background',bg);control('size',size);control('scenario',scenario);
 for(const f of ['list','open','config','help','progress']){flow(f);assert(registry.screen.innerHTML.length>20,'empty screen');assert(registry['mirror-screen'].innerHTML===registry.screen.innerHTML,'paired screen stays synchronized');
 for(const m of registry.contrast.textContent.matchAll(/([\d.]+):1/g))assert(Number(m[1])>=4.5,'low contrast '+d+' '+bg+' '+m[1]);
}
}
control('scenario','normal');control('size','80,24');flow('open');click('Tab · mark');click('Return · open');assert(registry.result.textContent.includes('api-2'),'marks accepted');
flow('open');registry.query.value='nothing-matches';registry.query.oninput({target:registry.query});assert(text('No matching sessions'),'search empty');
flow('open');click('Ctrl-K · close focused');assert(text('Close focused session?'),'close review');click('Back');assert(text('Search sessions…'),'close back');
flow('config');assert(registry.screen.children.filter(b=>b.dataset.action).length===21,'complete settings menu');setting('lock');click('s · review changes');assert(text('true → false'),'review diff');click('Back to settings');assert(text('1 pending'),'back retains changes');click('Esc · cancel');assert(text('Unsaved changes'),'pending cancellation');click('Keep editing');click('s · review changes');click('Save sample changes');assert(text('Sample settings saved'),'save');
flow('config');setting('grace');registry.number.value='-1';click('Apply value');assert(text('Use an integer'),'invalid number');registry.number.value='120';click('Apply value');assert(text('120s'),'number staged');
flow('config');setting('hotspot_ssid');registry.screen.children.find(b=>b.dataset.action==='network:demo').click();assert(text('Demo hotspot'),'network selection');click('s · review changes');assert(text('Keychain'),'password staged');
flow('config');setting('lock');control('scenario','error');click('s · review changes');click('Save sample changes');assert(text('1 pending'),'save failure keeps edit');
for(const ds of ['surfaces','rendering_sites','styling_candidates']){control('dataset',ds);assert(registry.auditrows.innerHTML.includes('<tr>'),'inventory '+ds);}
flow('config');setting('lock');click('Esc · cancel');click('Discard changes');click('Return to command');assert(text('0 pending'),'discard clears edits');
control('background','paired');
for(const r of roots){assert(!r.scope['white-view'].hidden,'comparison restored');assert(r.scope.mirror.style.values['--bg']==='#ffffff','white remains pure');}
flow('open');control('size','80,24');control('density','spacious');const spaced=registry.screen.innerHTML;control('density','compact');assert(spaced.length>registry.screen.innerHTML.length,'spacious adds blank rows');control('density','spacious');control('size','32,12');assert(!registry.screen.innerHTML.includes('<div class="line "> </div>'),'short screen removes extra blank rows');
control('size','80,24');control('density','spacious');control('scenario','normal');flow('open');
assert(!text('HOTKEYS')&&!text('FILTERS')&&!text('class="line active"'),'redundant headings and full-line underline removed');
assert(text('Sessions')&&text('picker-query')&&text('picker-inset'),'shared content hierarchy');
assert(text('Close'),'close remains discoverable');
click('Ctrl-F · edit filters');assert(text('‹ Attachment ›')&&text('[Unattached]'),'inline filter editor exposes category and value');
click('Enter / Esc · done');assert(text('Unattached'),'filter state retained on return');
var verificationResult=checks+' assertions passed; 3840 render combinations checked in JavaScriptCore with a minimal DOM harness. No browser geometry verification.';
