// Cell-coordinate checks complement behavior tests; these are not CSS/browser tests.
const layoutStart=checks;
function plain(html){return html.replace(/<[^>]+>/g,'').replace(/&gt;/g,'>').replace(/&lt;/g,'<').replace(/&amp;/g,'&').replace(/&#39;/g,"'").replace(/&quot;/g,'"');}
control('scenario','normal');control('density','spacious');control('platform','linux');control('size','80,24');flow('open');
const beforeQuery=registry.screen.innerHTML.indexOf('picker-query');
const beforeRows=registry.screen.innerHTML.indexOf('class="rows"');
const beforeFooter=registry.screen.innerHTML.indexOf('class="footer');
assert(beforeQuery<beforeRows&&beforeRows<beforeFooter,'search then results then actions');
let hints=[...registry.screen.innerHTML.matchAll(/<div class="line picker-hints">(.*?)<\/div>/g)].map(m=>plain(m[1]));
assert(hints.length===2,'wide picker has two shortcut rows');
for(const [i,word] of ['Enter Open','Tab Mark','Esc Cancel','^K Close'].entries())assert(hints[0].indexOf(word)===i*19,'primary key column '+word);
for(const [i,word] of ['^F Filters','^S Next sort','^X Reset filters','^/ All keys'].entries())assert(hints[1].indexOf(word)===i*19,'secondary key column '+word);
assert(registry.screen.innerHTML.includes('    STATUS'),'table header reserves four-cell gutter');
assert(registry.screen.children.filter(b=>b.dataset.action==='session').every(b=>plain(b.textContent).slice(4).length>0),'result text follows four-cell gutter');
click('Tab · mark');const markedState=registry.screen.innerHTML;
click('All keyboard shortcuts');assert(text('Keyboard shortcuts')&&text('Match focused session'),'full key reference opens');
click('Back to sessions');assert(registry.screen.innerHTML===markedState,'key reference preserves marks, focus and query');
// Actual key events must work from the search input, not only from external buttons.
let prevented=false;
registry.terminal.onkeydown({target:registry.query,key:'/',ctrlKey:true,preventDefault(){prevented=true;}});
assert(prevented&&text('Keyboard shortcuts'),'Ctrl-/ opens keys while search has focus');
registry.terminal.onkeydown({target:registry.terminal,key:'Escape',ctrlKey:false,preventDefault(){}});
assert(registry.screen.innerHTML===markedState,'Escape from help restores exact picker');
registry.terminal.onkeydown({target:registry.query,key:'f',ctrlKey:true,preventDefault(){}});
assert(text('‹ Attachment ›'),'filter editor opens while search has focus');
click('Enter / Esc · done');
for(const size of ['80,24','44,20','32,12','120,12'])for(const platform of ['mac','linux']){
 control('size',size);control('platform',platform);flow('open');
 const cols=Number(size.split(',')[0]);
 const rows=[...registry.screen.innerHTML.matchAll(/<div class="line picker-hints">(.*?)<\/div>/g)].map(m=>plain(m[1]));
 assert(rows.every(row=>Array.from(row).length<=cols-4),'key rows fit content width '+size+' '+platform);
 assert(rows.join(' ').includes('All keys'),'complete key reference remains discoverable');
 assert(registry['mirror-screen'].innerHTML===registry.screen.innerHTML,'white view uses identical cell layout');
}
// Account for header/footer physical cell rows separately from the scrolling results.
for(const size of ['80,24','44,20','32,12','120,12'])for(const platform of ['mac','linux'])for(const scenario of ['normal','empty','error','long']){
 control('size',size);control('platform',platform);control('scenario',scenario);flow('open');
 const [cols,height]=size.split(',').map(Number),html=registry.screen.innerHTML;
 const head=html.slice(0,html.indexOf('<div class="rows">'));
 const foot=html.slice(html.indexOf('<div class="footer'));
 const physicalRows=part=>[...part.matchAll(/<div class="line([^"]*)">(.*?)<\/div>/g)].reduce((total,m)=>total+Math.max(1,Math.ceil(Array.from(plain(m[2])).length/(m[1].includes('picker-')?cols-4:cols))),0);
 assert(physicalRows(head)+1+physicalRows(foot)<height,'space remains for focused result at '+size+' '+platform+' '+scenario);
}
verificationResult += '\n'+(checks-layoutStart)+' picker layout and keyboard checks passed.';
