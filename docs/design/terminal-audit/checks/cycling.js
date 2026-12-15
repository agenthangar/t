// Proposed interaction checks. These exercise state transitions, not browser CSS.
const cyclingStart=checks;
const press=(key,ctrlKey=false)=>registry.terminal.onkeydown({target:registry.query||registry.terminal,key,ctrlKey,preventDefault(){}});
const focusedSession=()=>registry.screen.children.find(b=>b.focused)?.textContent;
control('size','80,24');control('platform','linux');control('scenario','normal');flow('open');
registry.query.value='api';registry.query.oninput({target:registry.query});
click('Tab · mark');
press('f',true);
assert(text('‹ Attachment ›')&&text('[Unattached]  Attached  All'),'current choice and alternatives are visible');
assert(registry.query.value==='api','entering filters preserves search');
press('ArrowDown');
assert(text('[Attached]')&&text('api-5')&&!text('api-2'),'next attachment value changes results in place');
assert(!text('✓'),'marks removed when their row is hidden');
press('ArrowDown');
assert(text('[All]')&&text('api-2')&&text('api-5'),'attachment cycles through an explicit All choice');
press('Escape');
assert(text('picker-query')&&!text('‹ Attachment ›')&&registry.query.value==='api','Escape returns to searched results without cancelling');
click('Tab · mark');const focusBeforeSort=focusedSession();
for(const mode of ['Repository','Agent','Host','Session','Snapshot','Last turn']){
 press('s',true);
 assert(text('>'+mode+'</span>'),'Ctrl-S cycles to '+mode);
 assert(registry.query.value==='api'&&text('✓'),'sorting preserves query and marks');
 assert(focusedSession()===focusBeforeSort,'sorting preserves focused identity');
}
press('f',true);press('ArrowLeft');
assert(text('‹ Task ›'),'previous filter wraps to last category');
press('ArrowRight');
assert(text('‹ Attachment ›'),'next filter wraps to first category');
press('Enter');assert(text('picker-query')&&!text('Sample selection accepted'),'Enter finishes editing without opening a session');
press('f',true);press('c',true);assert(text('Cancelled'),'Ctrl-C still cancels from inline filters');

for(const size of ['80,24','44,20','32,12','120,12'])for(const platform of ['mac','linux']){
 control('size',size);control('platform',platform);control('scenario','normal');flow('open');
 press('f',true);
 for(let i=0;i<10;i++){
  assert(registry['mirror-screen'].innerHTML===registry.screen.innerHTML,'white comparison follows inline filter state');
  press('ArrowDown');press('ArrowUp');press('ArrowRight');
 }
 assert(text('‹ Attachment ›'),'all ten categories cycle back at '+size);
 const [cols,height]=size.split(',').map(Number),html=registry.screen.innerHTML;
 const head=html.slice(0,html.indexOf('<div class="rows">')),foot=html.slice(html.indexOf('<div class="footer'));
 const physical=part=>[...part.matchAll(/<div class="line([^"]*)">(.*?)<\/div>/g)].reduce((n,m)=>n+Math.max(1,Math.ceil(Array.from(plain(m[2])).length/(cols-4))),0);
 assert(physical(head)+1+physical(foot)<height,'inline controls leave space for results at '+size);
 press('Escape');assert(text('picker-query'),'return remains available at '+size);
}
control('scenario','empty');flow('open');press('f',true);press('ArrowDown');
assert(text('No matching sessions.')&&text('Attached'),'empty result retains usable filter controls');
click('Reset filters');press('Escape');assert(text('Unattached'),'reset recovers default scope from editor');
verificationResult+='\n'+(checks-cyclingStart)+' filter and sort cycling checks passed.';
