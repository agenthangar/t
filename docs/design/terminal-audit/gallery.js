/* One shared set of controls; each command owns its own preview state. */
'use strict';
(() => {
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const previews={};
for(const root of document.querySelectorAll('[data-preview]')){
 previews[root.dataset.preview]=window.createTerminalPreview(root,root.dataset.preview);
}
const presentation={background:'paired'};
const update=options=>Object.values(previews).forEach(preview=>preview.update(options));
for(const b of document.querySelectorAll('[data-design]'))b.onclick=()=>{
 document.querySelectorAll('[data-design]').forEach(button=>button.setAttribute('aria-pressed',button===b));
 update({direction:b.dataset.design});
};
function background(value){
 presentation.background=value;
 for(const root of document.querySelectorAll('[data-preview]')){
  root.querySelector('[data-ui="white-view"]').hidden=value!=='paired';
  root.querySelector('[data-ui="pair"]').classList.toggle('single',value!=='paired');
  root.querySelector('[data-ui="primary-label"]').textContent=({paired:'Dark',dark:'Dark',light:'Pure white',mono:'Monochrome'}[value])+' · interactive';
 }
 update({background:value==='paired'?'dark':value});
}
$('background').onchange=e=>background(e.target.value);
$('density').onchange=e=>update({density:e.target.value});
background('paired');
$('size').onchange=e=>{const [cols,rows]=e.target.value.split(',').map(Number);update({cols,rows});};
$('platform').onchange=e=>update({platform:e.target.value});
$('scenario').onchange=e=>update({scenario:e.target.value});
function audit(){const data=window.T_AUDIT;if(!data)return;const kind=$('dataset').value;const query=$('auditsearch').value.toLowerCase();const rows=data[kind].filter(r=>JSON.stringify(r).toLowerCase().includes(query));const columns=kind==='surfaces'?['command','mode','patterns','renderer','disposition','tests']:kind==='rendering_sites'?['path','line','owner','primitive','title','disposition']:['path','line','source','disposition'];$('audithead').innerHTML='<tr>'+columns.map(c=>'<th>'+esc(c.replace(/_/g,' '))+'</th>').join('')+'</tr>';$('auditrows').innerHTML=rows.map(r=>'<tr>'+columns.map(c=>'<td>'+esc(Array.isArray(r[c])?r[c].join('\n'):r[c]??'')+'</td>').join('')+'</tr>').join('');$('auditcount').textContent=`${rows.length} of ${data[kind].length} records · static evidence; runtime acceptance pending`;$('inventorySummary').textContent=`Full static inventory · ${data.counts.commands} commands · ${data.counts.modes} modes · ${data.counts.rendering_sites} rendering sites`;}
$('dataset').onchange=audit;$('auditsearch').oninput=audit;audit();
})();
