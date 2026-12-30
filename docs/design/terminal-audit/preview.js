'use strict';
window.createTerminalPreview = function(root, initialFlow) {
const $ = id => root.querySelector(`[data-ui="${id}"]`) || document.getElementById(id);
const palettes = {
 air: {dark:['#101819','#e9f0ef','#a5b4b4','#65d9df','#8cda9e','#f5c974','#ff9d9d','#005f5f','#ffffff','#607d7a'],light:['#ffffff','#172d2e','#526868','#006b73','#246b3a','#805000','#a92330','#dff3f3','#16474b','#9aafad']},
 ocean: {dark:['#111923','#e9eff8','#a7b6ca','#99c4ff','#9bd7b5','#f1cb84','#ffa8b5','#254d79','#ffffff','#617c9b'],light:['#ffffff','#1c2c40','#52657c','#225eaa','#286b45','#805315','#ac2945','#e5efff','#173e70','#9cafc6']},
 pine: {dark:['#111b18','#e7f1eb','#a8bbb1','#91dab4','#b7df92','#f2cd87','#ffacac','#24563f','#ffffff','#658575'],light:['#ffffff','#21382c','#536b5e','#236c48','#446d23','#815516','#a22f36','#e5f3e9','#235139','#9db6a6']},
 iris: {dark:['#191522','#f0eafa','#bcb0cb','#cbb0ff','#9fe1c3','#f2cc85','#ffacba','#553e79','#ffffff','#796590'],light:['#ffffff','#30223e','#6f587d','#7242a7','#28694e','#805010','#ad2a46','#f0e8fa','#553275','#b4a2bf']}
};
const variables=['bg','fg','muted','accent','ok','warn','error','focus','focusfg','border'];
const state={direction:'air',background:'dark',cols:80,rows:24,platform:'mac',density:'spacious',scenario:'normal',flow:initialFlow,page:'root',focus:0,marks:new Set(),query:'',filters:true,attached:false,sort:0,sortOn:true,facets:{},editingFilters:false,filterIndex:0,flash:'',removed:new Set(),progress:0,configFocus:0};
const sessions=[
 {id:'api-2',status:'● active',task:'Fix login redirect',tool:'Codex',model:'Sol ★',host:'local',turn:'2m',attached:false},
 {id:'web-4',status:'○ idle',task:'Polish dashboard navigation',tool:'Claude',model:'Opus ★',host:'mini',turn:'18m',attached:false},
 {id:'tools-3',status:'! review',task:'Review CLI changes',tool:'Codex',model:'Astra ★',host:'local',turn:'1h',attached:false},
 {id:'api-5',status:'● active',task:'Investigate retry timing',tool:'Claude',model:'Sonnet ★',host:'local',turn:'3m',attached:true}
];
const defaults={dim:'Off',lock:true,forever:false,agent:true,internet:true,requirement:'all',grace:900,every:30,retries:3,backoff:30,battery_protection:false,battery_below:20,hotspot:false,hotspot_ssid:'',hotspot_after:300,hotspot_timeout:30};
const settings=[['dim','Display when lid closes'],['lock','Lock when lid closes'],['forever','Automatic checks'],['agent','Agent activity checks'],['internet','Internet checks'],['requirement','Passing checks required'],['grace','Grace period'],['every','Check interval'],['retries','Retries'],['backoff','Retry delay'],['battery_protection','Battery protection'],['battery_below','Exit below'],['hotspot','Hotspot fallback'],['hotspot_ssid','Hotspot Wi-Fi name'],['hotspot_after','Hotspot outage delay'],['hotspot_timeout','Hotspot attempt limit'],['password','Set/change hotspot password'],['discovery','Enable network discovery'],['defaults','Restore defaults'],['save','Save changes'],['cancel','Cancel']];
let saved={...defaults},draft={...defaults},passwordPending=false,editKey='';
const sections={dim:'ON CLOSE',forever:'CHECKS',grace:'CHECK SETTINGS',battery_protection:'BATTERY PROTECTION',hotspot:'HOTSPOT FALLBACK',defaults:'FINISH'};
const descriptions={air:'Air · teal headings and a calm cyan focus. The familiar t palette, with more separation between controls, data and actions.',ocean:'Ocean · clear blue headings and focus, with cool neutral text. A crisp alternative that stays legible on pure white.',pine:'Pine · green headings and a forest focus. Quieter, warmer neutrals; success remains explicit through labels and marks.',iris:'Iris · violet headings and a soft lavender focus on white. More personality with exactly the same Air spacing and hierarchy.'};
sessions.forEach(s=>{s.repo=s.id.split('-')[0];s.interface='CLI';s.session=s.id;s.context=s.status.includes('active')?'Active':'Idle';s.progress=s.status.includes('review')?'Marked':'Not marked';});
const filterFields=[['attached','Attachment'],['tool','Agent'],['interface','UI'],['host','Host'],['repo','Repository'],['progress','Progress'],['model','Model'],['session','Session'],['context','Context'],['task','Task']];
const sortFields=[['turn','Last turn'],['repo','Repository'],['tool','Agent'],['host','Host'],['id','Session']];
function filterValues(name){return name==='attached'?[false,true,null]:[null,...new Set(sessions.filter(s=>!state.removed.has(s.id)).map(s=>s[name]))].sort((a,b)=>a===null?-1:b===null?1:String(a).localeCompare(String(b)));}
function filterValue(name){return name==='attached'?state.attached:(state.facets[name]??null);}
function filterLabel(name,value){return name==='attached'?(value===null?'All':value?'Attached':'Unattached'):value??'All';}
function toggleFilterEditor(){state.editingFilters=!state.editingFilters;render();$('query').focus({preventScroll:true});}
function changeFilter(delta){state.filterIndex=(state.filterIndex+delta+filterFields.length)%filterFields.length;render();}
function changeFilterValue(delta){const [name]=filterFields[state.filterIndex],values=filterValues(name);const index=Math.max(0,values.indexOf(filterValue(name)));const value=values[(index+delta+values.length)%values.length];const focused=visible()[state.focus]?.id;state.filters=true;if(name==='attached')state.attached=value;else if(value===null)delete state.facets[name];else state.facets[name]=value;prune(focused);render();}
function nextSort(){const focused=visible()[state.focus]?.id;if(!state.sortOn){state.sortOn=true;state.sort=0;}else if(state.sort===sortFields.length-1)state.sortOn=false;else state.sort++;state.focus=Math.max(0,visible().findIndex(s=>s.id===focused));render();}
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const width=s=>Array.from(String(s)).reduce((n,c)=>n+(/[\u2e80-\u9fff\uff00-\uffef]/u.test(c)?2:/[\u0300-\u036f]/u.test(c)?0:1),0);
function clip(s,n){if(width(s)<=n)return s;let out='';for(const c of String(s)){if(width(out+c)>n-1)break;out+=c;}return out+'…';}
const pad=(s,n)=>clip(s,n)+' '.repeat(Math.max(0,n-width(clip(s,n))));
const key=s=>{let t=state.platform==='mac'?s.replace(/Ctrl-/g,'⌃').replace(/Enter/g,'↩ Return').replace(/Esc/g,'⎋ Esc').replace(/Tab/g,'⇥ Tab'):s;return compact()?t.replace(/Ctrl-/g,'^').replace(/↩ Return/g,'↩').replace(/⎋ Esc/g,'⎋').replace(/⇥ Tab/g,'⇥'):t;};
const line=(text='',role='')=>`<div class="line ${role}">${esc(text||' ')}</div>`;
const heading=s=>line(s,'heading');
const compact=()=>state.rows<=12||state.cols<=44||state.density==='compact';
const gap=()=>compact()?'':line();
const footer=s=>`<div class="footer">${gap()}${line(key(s),'muted')}</div>`;
const row=(text,index,action,marked=false)=>`<button class="termrow ${state.focus===index?'focus':''}" data-index="${index}" data-action="${action}">${esc((state.focus===index?'▸':' ')+' '+(marked?'✓':' ')+' '+clip(text,state.cols-4))}</button>`;
function colorize(){
 const mono=['#151719','#eeeeee','#cccccc','#eeeeee','#eeeeee','#eeeeee','#eeeeee','#e8e8e8','#151719','#777777'];
 const p=state.background==='mono'?mono:palettes[state.direction][state.background];
 const white=palettes[state.direction].light;
 for(const [element,colors] of [[$('terminal'),p],[$('mirror'),white]]){
  if(!element)continue;
  variables.forEach((v,i)=>element.style.setProperty('--'+v,colors[i]));
  element.dataset.direction=state.direction;
 }
 const lum=h=>{const c=h.slice(1).match(/../g).map(x=>parseInt(x,16)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);return c[0]*.2126+c[1]*.7152+c[2]*.0722;};
 const ratio=(a,b)=>{const x=lum(a),y=lum(b);return ((Math.max(x,y)+.05)/(Math.min(x,y)+.05)).toFixed(1);};
 const summary=colors=>`body ${ratio(colors[1],colors[0])}:1 · hints ${ratio(colors[2],colors[0])}:1 · focus ${ratio(colors[8],colors[7])}:1 · accent ${ratio(colors[3],colors[0])}:1`;
 $('contrast').textContent=`Dark / active: ${summary(p)}. White: ${summary(white)}.`;
 $('description').textContent=descriptions[state.direction];
}
function mirror(){
 const terminal=$('mirror');if(!terminal)return;
 terminal.style.setProperty('--cols',state.cols);terminal.style.setProperty('--rows',state.rows);
 $('mirror-command').textContent=$('command').textContent;
 $('mirror-geometry').textContent=$('geometry').textContent;
 $('mirror-screen').innerHTML=$('screen').innerHTML;
 const focus=$('mirror-screen').querySelector('.focus');
 if(focus){const container=focus.parentElement;container.scrollTop=Math.max(0,focus.offsetTop-container.offsetTop-container.clientHeight/2);}
}

function action(label,fn){const b=document.createElement('button');b.textContent=label;b.onclick=fn;$('actions').append(b);}
function message(text){$('result').textContent=text;}
function begin(flow){state.flow=flow;state.page='root';state.focus=0;state.query='';state.marks.clear();state.flash='';state.facets={};state.removed.clear();state.progress=0;state.editingFilters=false;state.filterIndex=0;state.filters=true;state.attached=false;state.sort=0;state.sortOn=true;if(flow==='config'){saved={...defaults};draft={...saved};passwordPending=false;}message('');render();}
function title(command,name,hint,path){$('command').textContent='$ '+command;$('tasktitle').textContent=name;$('taskhint').textContent=hint;$('path').textContent='Entry: '+path;}
function visible(){let data=state.scenario==='empty'?[]:sessions.filter(s=>!state.removed.has(s.id));if(state.flow==='open'&&state.filters)data=data.filter(s=>(state.attached===null||s.attached===state.attached)&&Object.entries(state.facets).every(([k,v])=>s[k]===v));data=data.filter(s=>Object.values(s).join(' ').toLowerCase().includes(state.query.toLowerCase()));if(state.sortOn&&!state.sort)data.sort((a,b)=>({ '2m':2,'3m':3,'18m':18,'1h':60 }[a.turn])-({ '2m':2,'3m':3,'18m':18,'1h':60 }[b.turn]));if(state.sortOn&&state.sort)data.sort((a,b)=>a[sortFields[state.sort][0]].localeCompare(b[sortFields[state.sort][0]]));return data;}
function sessionText(s){const task=state.scenario==='long'?s.task+' — 界面 café keyboard navigation and recovery':s.task;const status=state.cols<44?s.status.slice(0,1):pad(s.status,8);let text=status+' '+pad(s.id,8)+' '+clip(task,Math.max(6,state.cols-(state.cols<44?16:23)));if(state.cols>=80)text=pad(s.status,8)+' '+pad(s.id,9)+' '+pad(task,state.cols>=120?42:25)+' '+pad(s.tool,6)+' '+pad(s.model,8)+' '+s.turn;return text;}
function sessionHeading(){return state.cols>=80?pad('STATUS',8)+' '+pad('SESSION',9)+' '+pad('WORKING ON',state.cols>=120?42:25)+' '+pad('TOOL',6)+' '+pad('MODELS',8)+' LAST':state.cols<44?'S SESSION  WORKING ON':pad('STATUS',8)+' '+pad('SESSION',8)+' WORKING ON';}
function renderList(){title('t ls','Find the session that needs attention','Scan status, session identity, and task before secondary metadata. This list never becomes a picker.','t ls → printed overview');let html=heading('SESSIONS · all repositories')+gap();if(state.scenario==='error')html+=line('! mini unavailable · cached rows retained','warning');html+=line(sessionHeading(),'muted')+gap();const data=visible();html+=`<div class="rows">${data.length?data.map(s=>line(clip(sessionText(s),state.cols))).join(gap()):line('No sessions found.')+line('Start work with t issue start.','muted')}</div>`;html+=gap()+line('● active · ○ idle · ! review','muted');$('screen').innerHTML=html;action('Go to t open preview',()=>{const target=document.getElementById('preview-open');target.scrollIntoView({block:'start',behavior:'smooth'});target.querySelector('[data-ui="query"]')?.focus({preventScroll:true});});}
// Keep shortcuts subordinate to the state they change; wrap whole key/action pairs.
function pickerKey(name){
 if(name==='Enter')return state.platform==='mac'?'↩':'Enter';
 if(name==='Tab')return state.platform==='mac'?'⇥':'Tab';
 if(name==='Esc')return 'Esc';
 return name.replace('Ctrl-',state.platform==='mac'?'⌃':'^');
}
function hint(name,label){
 const shown=pickerKey(name);
 return {text:shown+' '+label,html:`<span class="control-key">${esc(shown)}</span> ${esc(label)}`};
}
const pickerWidth=()=>Math.max(20,state.cols-4);
function pickerGrid(items){
 const available=pickerWidth();
 const columns=available>=72?4:available>=38?3:2;
 const cellWidth=Math.floor(available/columns);
 const lines=[];
 for(let i=0;i<items.length;i+=columns){
  const group=items.slice(i,i+columns);
  if(group.some(item=>width(item.text)>cellWidth-2)){
   for(const item of group)lines.push(`<div class="line picker-hints">${item.html}</div>`);
  }else{
   lines.push(`<div class="line picker-hints">${group.map((item,j)=>item.html+(j===group.length-1?'':' '.repeat(cellWidth-width(item.text)))).join('')}</div>`);
  }
 }
 return lines.join('');
}
function pickerChrome(data){
 const available=pickerWidth();
 const hidden=Math.max(0,sessions.filter(s=>!state.removed.has(s.id)).length-data.length);
 const view=state.filters?filterLabel('attached',state.attached):'Paused';
 const sort=state.sortOn?sortFields[state.sort][1]:'Snapshot';
 const count=compact()?`${data.length} shown`:`${data.length} shown · ${hidden} hidden`;
 const title='Sessions';
 let html=`<div class="picker-inset"><div class="line picker-title"><span class="heading">${title}</span>${' '.repeat(Math.max(2,available-title.length-count.length))}<span class="muted">${esc(count)}</span></div>`;
 if(state.editingFilters){
  const [name,label]=filterFields[state.filterIndex],values=filterValues(name),value=filterValue(name);
  html+=line(clip(`Filter  ‹ ${label} ›  ${state.filterIndex+1}/${filterFields.length}`,available),'accent');
  const choices=values.map(v=>v===value?'['+filterLabel(name,v)+']':filterLabel(name,v)).join('  ');
  const shown=width(choices)<=available-8?choices:clip(`‹ ${filterLabel(name,value)} ›  ${values.indexOf(value)+1}/${values.length}`,available-8);
  html+=`<div class="line"><span class="muted">Value   </span><span class="accent">${esc(shown)}</span></div>`;
 }else{
  html+=`<div class="line"><span class="muted">Filter  </span><span class="accent">${esc(clip(view+(Object.keys(state.facets).length?' + '+Object.keys(state.facets).length:''),available-8))}</span></div>`;
 }
 const next=state.sortOn?(sortFields[state.sort+1]?.[1]??'Snapshot'):'Last turn';
 const nextHint=available>=60?`  ${pickerKey('Ctrl-S')} → ${next}`:'';
 html+=`<div class="line"><span class="muted">Sort    </span><span class="accent">${esc(sort)}</span><span class="muted">  ${state.sortOn?state.sort+1:6}/6${esc(nextHint)}</span></div>`;
 if(!compact()&&!state.editingFilters&&Object.keys(state.facets).length){
  const labels=Object.entries(state.facets).map(([k,v])=>k+'='+v).join(' · ');
  html+=line(clip(labels,available),'muted');
 }
 if(state.scenario==='error')html+=line(clip('! mini unavailable; local rows usable',available),'warning');
 return html+'</div>'+gap();
}
function pickerFooter(){
 if(state.editingFilters)return `<div class="footer picker-inset">${gap()}${pickerGrid([hint('← →','Filter'),hint('↑ ↓','Value'),hint('Enter','Done'),hint('Esc','Done')])}</div>`;
 const primary=[hint('Enter','Open'),hint('Tab','Mark'),hint('Esc','Cancel'),hint('Ctrl-K',compact()?'Close':'Close focused')];
 const secondary=compact()?[hint('Ctrl-F','Filters'),hint('Ctrl-S','Sort'),hint('Ctrl-/','All keys')]:[
  hint('Ctrl-F','Filters'),hint('Ctrl-S','Next sort'),hint('Ctrl-X','Reset filters'),hint('Ctrl-/','All keys')];
 return `<div class="footer picker-inset">${gap()}${pickerGrid(primary)}${pickerGrid(secondary)}</div>`;
}
function showKeys(){state.page='keys';render();}
function hideKeys(){state.page='root';render();}
function renderKeys(){
 const groups=[['Selection',[["Enter","Open focused or marked"],["Tab","Mark session"],["Esc","Cancel selection"],["Ctrl-K","Close focused session"]]],
  ['Filters',[["Ctrl-F","Edit filters inline"],["← →","Choose filter"],["↑ ↓","Previous / next value"],["Enter / Esc","Keep changes; return"],["Ctrl-X","Reset filters"],["Ctrl-A","Pause filters"],["Ctrl-L","Apply filters"],["Ctrl-T","Attached sessions"],["Ctrl-U","Unattached sessions"]]],
  ['Match focused session',[["Ctrl-D","Interface"],["Ctrl-G","Agent"],["Ctrl-O","Host"],["Ctrl-R","Repository"],["Ctrl-B","Model"]]],
  ['Sorting',[["Ctrl-S","Next sort (Ctrl-Y also works)"],["","Last turn → Repository → Agent"],["","→ Host → Session → Snapshot"]]]];
 let body='';
 for(const [title,keys] of groups){body+=(body?gap():'')+heading(title);for(const [name,label] of keys){const shown=pickerKey(name);body+=`<div class="line picker-hints"><span class="control-key">${esc(pad(shown,7))}</span>${esc(label)}</div>`;}}
 $('screen').innerHTML=`<div class="picker-inset">${heading('Keyboard shortcuts')}${line('Search and marks are retained.','muted')}</div>${gap()}<div class="rows picker-inset" data-ui="key-list">${body}</div><div class="footer picker-inset">${gap()}${pickerGrid([hint('Esc','Back'),hint('Ctrl-/','Back')])}</div>`;
 action('Back to sessions',hideKeys);
}
function renderOpen(){title('t open','Refine the list without leaving it','Ctrl-F edits filters inline. ←/→ chooses the filter; ↑/↓ cycles its values, including All. Changes apply immediately; Enter or Esc returns to results. Ctrl-S cycles Last turn → Repository → Agent → Host → Session → Snapshot.','t open → session picker → inline filters → same results');const data=visible();state.focus=Math.min(state.focus,Math.max(0,data.length-1));
 if(state.page==='keys'){renderKeys();return;}
 if(state.page==='kill'){const s=data[state.focus];$('screen').innerHTML=heading('Close focused session?')+line(s?.id||'No session')+line('Stops this sample session.','warning')+footer('Enter close · Esc back');action('Close sample session',()=>{if(s){state.removed.add(s.id);state.marks.delete(s.id);}state.page='root';message('Simulated close; no process was stopped.');render();});action('Back',()=>{state.page='root';render();});return;}
 let html=pickerChrome(data);html+=`<label class="picker-query"><span aria-hidden="true">›</span><input data-ui="query" aria-label="Search sample sessions" placeholder="Search sessions…" value="${esc(state.query)}"></label>`;html+=gap()+line('    '+clip(sessionHeading(),pickerWidth()),'muted');html+=`<div class="rows">${data.length?data.map((s,i)=>row(sessionText(s),i,'session',state.marks.has(s.id))).join(''):line('    No matching sessions.')+line('    Clear search or reset filters.','muted')}</div>`;html+=pickerFooter();$('screen').innerHTML=html;
 $('query').readOnly=state.editingFilters;
 $('query').oninput=e=>{state.query=e.target.value;state.focus=0;const pos=e.target.selectionStart;render();$('query').focus();$('query').setSelectionRange(pos,pos);};
 if(state.editingFilters){action('← Previous filter',()=>changeFilter(-1));action('→ Next filter',()=>changeFilter(1));action('↑ Previous value',()=>changeFilterValue(-1));action('↓ Next value',()=>changeFilterValue(1));action('Enter / Esc · done',toggleFilterEditor);action('Reset filters',resetFilters);return;}
 action('Ctrl-F · edit filters',toggleFilterEditor);action('Ctrl-S · next sort',nextSort);action('↑',()=>move(-1));action('↓',()=>move(1));action('Tab · mark',mark);action('All keyboard shortcuts',showKeys);action('Return · open',accept);action('Reset filters',resetFilters);action('Ctrl-K · close focused',()=>{if(data.length){state.page='kill';render();}});action('Esc · cancel',()=>{state.page='cancelled';render();});
}
function prune(focused){const data=visible(),ids=new Set(data.map(s=>s.id));state.marks=new Set([...state.marks].filter(id=>ids.has(id)));state.focus=Math.max(0,data.findIndex(s=>s.id===focused));}
function resetFilters(){state.filters=true;state.attached=false;state.facets={};prune();render();}
function facet(name){const s=visible()[state.focus];if(!s)return;if(state.facets[name]===s[name])delete state.facets[name];else state.facets[name]=s[name];prune();render();}
function mark(){const s=visible()[state.focus];if(!s)return;state.marks.has(s.id)?state.marks.delete(s.id):state.marks.add(s.id);state.focus=Math.min(state.focus+1,visible().length-1);render();}
function changes(){return settings.filter(([k])=>k in defaults&&draft[k]!==saved[k]);}
function value(k){if(k==='password')return passwordPending?'on save':'Keychain';if(k==='discovery')return 'macOS Location permission';if(k==='save')return `${changes().length+Number(passwordPending)} pending`;if(k==='dim')return draft[k];if(k==='forever')return draft[k]?'disabled (until Ctrl-C)':'use selected checks';if(k==='requirement')return String(draft[k]);if(k==='hotspot_ssid')return draft[k]||'select a nearby network';if(k==='battery_below')return draft[k]+'%'+(!draft.battery_protection?' (inactive)':'');if(typeof draft[k]==='boolean')return draft[k]?'on':'off';if(typeof draft[k]==='number')return String(draft[k])+(k==='retries'?'':'s');return '';}
function showSettings(){state.page='root';state.focus=state.configFocus;render();}
function renderConfig(){title('nosleep config','Edit a setting, review, then save','Try changing Grace period, inspect the review, go back, and cancel with pending edits. The full existing menu is present in its source order. External actions are simulated.','nosleep config → '+({root:'Local settings',review:'Review changes',unsaved:'Unsaved changes',network:'Hotspot networks',number:'Edit value'}[state.page]||'Local settings'));
 if(state.page==='number'){const label=settings.find(([k])=>k===editKey)[1];$('screen').innerHTML=heading(label)+line('Current: '+value(editKey))+`<label>New value<input data-ui="number" type="number" value="${draft[editKey]}" aria-label="New value"></label>`+line(state.flash,'error')+footer('Enter apply · Esc back');action('Apply value',applyNumber);action('Back',showSettings);return;}
 if(state.page==='network'){const rows=[['demo','Demo hotspot'],['refresh','Refresh networks'],['authorize','Enable network discovery'],['manual','Enter Wi-Fi name manually'],['back','Back']];$('screen').innerHTML=heading('Nearby networks')+line('Sample observation; no scan','muted')+`<div class="rows">${rows.map(([id,label],i)=>row(label,i,'network:'+id)).join('')}</div>`+line(state.flash,'warning')+footer('Enter choose · Esc back');action('Back',showSettings);return;}
 if(state.page==='ssid'){ $('screen').innerHTML=heading('Hotspot Wi-Fi name')+`<label>Name<input data-ui="ssid" value="${esc(draft.hotspot_ssid)}" maxlength="32"></label>`+line(state.flash,'error')+footer('Enter apply · Esc back');action('Apply name',applySSID);action('Back to networks',()=>{state.page='network';render();});return;}
 if(state.page==='review'){const list=changes();$('screen').innerHTML=heading('Review changes')+`<div class="rows">${list.map(([k,label])=>line(label,'accent')+line(`${saved[k]} → ${draft[k]}`)).join('')}${passwordPending?line('Hotspot password → simulated Keychain save','warning'):''}</div>`+footer('Enter save · Esc back · q cancel');action('Save sample changes',save);action('Back to settings',showSettings);action('Cancel',()=>{state.page='cancelled';render();});return;}
 if(state.page==='unsaved'){const rows=[['keep','Keep editing'],['review','Review and save'],['discard','Discard changes and exit']];$('screen').innerHTML=heading('Unsaved changes')+`<div class="rows">${rows.map(([id,label],i)=>row(label,i,'unsaved:'+id)).join('')}</div>`+footer('Enter select · Esc keep editing');action('Keep editing',showSettings);action('Review and save',review);action('Discard changes',()=>{draft={...saved};passwordPending=false;state.page='cancelled';render();});return;}
 let html=heading('Local settings')+gap();if(state.scenario==='error')html+=line('! Sample save error: changes retained','warning');if(state.scenario==='empty')html+=line('No saved file · using defaults','muted');let body='';settings.forEach(([k,label],i)=>{if(sections[k])body+=(body?gap():'')+heading(sections[k])+gap();const labelWidth=state.cols>=60?32:Math.max(12,Math.floor((state.cols-6)*.6));const fullLabel=state.scenario==='long'&&k==='hotspot_ssid'?'Hotspot Wi-Fi name · 日本語 café':label;body+=row(pad(fullLabel,labelWidth)+' '+value(k),i,'setting:'+k);});html+=`<div class="rows">${body}</div>`;if(state.flash)html+=line(state.flash,'warning');html+=gap()+line(key(`s SAVE CHANGES · ${changes().length+Number(passwordPending)} pending`),'ok')+footer('↑↓ move · Enter change · Esc back');$('screen').innerHTML=html;action('↑',()=>move(-1));action('↓',()=>move(1));action('Return · change',accept);action('s · review changes',review);action('Esc · cancel',cancelConfig);}
function selectSetting(k){state.configFocus=state.focus;state.flash='';if(k==='save')return review();if(k==='cancel')return cancelConfig();if(k==='defaults'){draft={...defaults};passwordPending=false;}else if(k==='discovery'){state.flash='Simulated permission request; no OS change.';}else if(k==='password'){if(!draft.hotspot_ssid)state.flash='Select a hotspot Wi-Fi network first';else passwordPending=!passwordPending;}else if(k==='hotspot_ssid'||k==='hotspot'&&!draft.hotspot_ssid){state.page='network';state.focus=0;}else if(k==='dim'){const options=['Off','On','Dim'];draft.dim=options[(options.indexOf(draft.dim)+1)%3];}else if(k==='requirement'){const options=['all','none',1,2];draft[k]=options[(options.indexOf(draft[k])+1)%4];}else if(typeof draft[k]==='boolean')draft[k]=!draft[k];else {editKey=k;state.page='number';}render();}
function applyNumber(){const n=Number($('number').value);const limits={grace:[0,Infinity],every:[1,Infinity],retries:[0,10],backoff:[1,300],battery_below:[1,100],hotspot_after:[0,2147483647],hotspot_timeout:[1,300]};const [min,max]=limits[editKey];if(!$('number').value||!Number.isInteger(n)||n<min||n>max){state.flash=`Use an integer from ${min} to ${max===Infinity?'no upper limit':max}`;render();return;}draft[editKey]=n;state.flash='';showSettings();}
function applySSID(){const s=$('ssid').value;if(!s||new TextEncoder().encode(s).length>32||/[\x00-\x1f\x7f]/.test(s)){state.flash='Use 1–32 UTF-8 bytes without controls.';render();return;}draft.hotspot_ssid=s;draft.hotspot=true;passwordPending=true;state.flash='';showSettings();}
function network(id){if(id==='back')return showSettings();if(id==='refresh'||id==='authorize'){state.flash='Simulated '+(id==='refresh'?'scan refreshed':'permission enabled')+'; sample network retained';render();return;}if(id==='manual'){state.page='ssid';render();return;}draft.hotspot_ssid='Demo hotspot';draft.hotspot=true;passwordPending=true;showSettings();}
function review(){state.configFocus=state.page==='root'?state.focus:state.configFocus;if(!changes().length&&!passwordPending){message('No pending changes; sample settings unchanged.');return;}state.page='review';state.focus=0;render();}
function save(){if(state.scenario==='error'){state.flash='Sample write failed. Retry or keep editing.';state.page='root';render();message('Simulated save failure; pending changes retained.');return;}saved={...draft};passwordPending=false;state.page='saved';render();message('Saved in preview memory only. No file or credential was written.');}
function cancelConfig(){state.configFocus=state.focus;state.page=changes().length||passwordPending?'unsaved':'cancelled';state.focus=0;render();}
function renderHelp(){title('t open --help','Read a quick command reference','Compare hierarchy and wrapping. This abbreviated sample demonstrates proposed styling; the application’s full help remains authoritative.','t open --help → read-only help');$('screen').innerHTML=`<div class="rows">${heading('USAGE')}${line('  t open [repo] [slot] [options]')}${line()}${line('Open a session or choose from available sessions.')}${gap()}${heading('ARGUMENTS')}${gap()}${line('  repo  Repository alias or name')}${line('  slot  Session to open directly')}${gap()}${heading('EXAMPLES')}${gap()}${line('  t open')}${line('  t open api')}${gap()}${heading('NEXT')}${gap()}${line('  t help open')}${line()}${line('Sample quick reference; no selection.','muted')}</div>`;}
function renderProgress(){title('t system diagnose','Understand progress and recover','Step through a simulated bounded check. Errors identify the failed operation and a useful next action. No real diagnostic runs.','t system diagnose → simulated check → result');const fail=state.scenario==='error';const steps=['Checking shell integration','Checking local session metadata','Checking registered hosts'];$('screen').innerHTML=heading('DIAGNOSTICS')+gap()+line(state.progress<3?'◌ '+steps[state.progress]:'✓ Checks finished',state.progress<3?'accent':'ok')+`<div class="rows">${steps.slice(0,state.progress).map((s,i)=>line((fail&&i===2?'! ':'✓ ')+s,fail&&i===2?'warning':'ok')).join('')}</div>`+(state.progress===3&&fail?line('! mini unavailable · local data usable','warning')+line('Check host connectivity, then retry.'):state.progress===3?line('✓ No issues found','ok'):'')+footer('Ctrl-C cancel');action(state.progress<3?'Advance simulated check':'Restart check',()=>{state.progress=(state.progress+1)%4;render();});action('Cancel',()=>{state.page='cancelled';render();});}
function render(){try{renderContent();}finally{mirror();}}
function renderContent(){const wasFocused=$('terminal').contains(document.activeElement);colorize();$('terminal').style.setProperty('--cols',state.cols);$('terminal').style.setProperty('--rows',state.rows);$('geometry').textContent=`${state.cols} × ${state.rows}`;$('actions').replaceChildren();
 if(['cancelled','opened','saved'].includes(state.page)){if(state.page==='cancelled'){draft={...saved};passwordPending=false;state.marks.clear();}const text={cancelled:'Cancelled · nothing further started',opened:'Sample selection accepted',saved:'Sample settings saved'}[state.page];$('screen').innerHTML=heading(text)+line('Simulated outcome; no external effect.','muted')+footer('Return to command');action('Return to command',()=>{state.page='root';state.focus=state.flow==='config'?state.configFocus:0;render();});return;}
 ({list:renderList,open:renderOpen,config:renderConfig,help:renderHelp,progress:renderProgress}[state.flow])();
 $('screen').querySelectorAll('[data-action]').forEach(b=>b.onclick=()=>{state.focus=Number(b.dataset.index);if(b.dataset.action==='session'){render();return;}activate(b.dataset.action);});const focus=$('screen').querySelector('.focus');if(focus){const container=focus.parentElement;container.scrollTop=Math.max(0,focus.offsetTop-container.offsetTop-container.clientHeight/2);if(wasFocused)focus.focus({preventScroll:true});}
}
function activate(a){if(a.startsWith('setting:'))selectSetting(a.slice(8));else if(a.startsWith('network:'))network(a.slice(8));else if(a==='unsaved:keep')showSettings();else if(a==='unsaved:review')review();else if(a==='unsaved:discard'){draft={...saved};passwordPending=false;state.page='cancelled';render();}}
function move(delta){const n=state.flow==='open'?visible().length:state.page==='network'?5:state.page==='unsaved'?3:settings.length;state.focus=(state.focus+delta+n)%Math.max(1,n);render();}
function accept(){if(state.flow==='open'){const data=visible();if(!data.length)return;const targets=state.marks.size?[...state.marks]:[data[state.focus].id];state.page='opened';render();message('Would open '+targets.join(', ')+'. No session was launched.');}else if(state.flow==='config'){if(state.page==='review')save();else if(state.page==='number')applyNumber();else if(state.page==='ssid')applySSID();else if(state.page==='network')network(['demo','refresh','authorize','manual','back'][state.focus]);else if(state.page==='unsaved')activate(['unsaved:keep','unsaved:review','unsaved:discard'][state.focus]);else selectSetting(settings[state.focus][0]);}}
$('terminal').addEventListener('keydown',e=>{
 if(state.flow==='open'&&e.ctrlKey&&e.key==='/'){e.preventDefault();state.page==='keys'?hideKeys():showKeys();return;}
 if(state.flow==='open'&&state.page==='keys'){
  if(e.ctrlKey&&e.key.toLowerCase()==='c'){e.preventDefault();state.page='cancelled';render();}
  else if(e.key==='Escape'){e.preventDefault();hideKeys();}
  else if(['ArrowDown','ArrowUp','PageDown','PageUp'].includes(e.key)){e.preventDefault();const list=$('key-list');if(list)list.scrollTop+=(e.key.endsWith('Down')?1:-1)*(e.key.startsWith('Page')?list.clientHeight:21);}
  return;
 }
if(state.flow==='open'&&state.editingFilters&&!(e.ctrlKey&&e.key.toLowerCase()==='c')){
 e.preventDefault();
 if(e.key==='Escape'||e.key==='Enter'||(e.ctrlKey&&e.key.toLowerCase()==='f'))toggleFilterEditor();
 else if(e.key==='ArrowLeft'||e.key==='ArrowRight')changeFilter(e.key==='ArrowLeft'?-1:1);
 else if(e.key==='ArrowUp'||e.key==='ArrowDown')changeFilterValue(e.key==='ArrowUp'?-1:1);
 else if(e.ctrlKey&&['s','y'].includes(e.key.toLowerCase()))nextSort();
 else if(e.ctrlKey&&e.key.toLowerCase()==='x')resetFilters();
 return;
}
if(e.ctrlKey&&e.key.toLowerCase()==='c'){e.preventDefault();if(state.flow==='config'&&state.page==='root')cancelConfig();else{state.page='cancelled';render();}return;}if(e.target.tagName==='INPUT'&&!e.ctrlKey&&e.key!=='Enter'&&e.key!=='Escape'&&e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;if(e.key==='Escape'){e.preventDefault();if(state.flow==='config'){if(state.page==='root')cancelConfig();else showSettings();}else{state.page='cancelled';render();}return;}if(e.key==='Enter'){e.preventDefault();if(state.page==='kill'){$('actions').querySelector('button').click();}else accept();return;}if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();move(e.key==='ArrowDown'?1:-1);return;}if(e.key==='Tab'&&state.flow==='open'){e.preventDefault();mark();return;}if(e.ctrlKey&&state.flow==='open'){const k=e.key.toLowerCase();const handlers={f:toggleFilterEditor,a:()=>{state.filters=false;prune();render();},l:()=>{state.filters=true;prune();render();},x:resetFilters,t:()=>{state.filters=true;state.attached=true;prune();render();},u:()=>{state.filters=true;state.attached=false;prune();render();},o:()=>facet('host'),g:()=>facet('tool'),b:()=>facet('model'),r:()=>facet('repo'),d:()=>facet('interface'),s:nextSort,y:nextSort,k:()=>{if(visible().length){state.page='kill';render();}}};if(handlers[k]){e.preventDefault();handlers[k]();}}else if(state.flow==='config'&&e.key==='s'){e.preventDefault();review();}});
root.querySelector('[data-reset]').onclick=()=>begin(initialFlow);
render();
return {
 update(options){
  if(options.scenario!==undefined && options.scenario!==state.scenario){state.focus=0;state.marks.clear();}
  Object.assign(state,options);render();
 },
 reset(){begin(initialFlow);}
};
};
