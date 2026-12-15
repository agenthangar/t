// Minimal DOM harness for behavior checks; NOT a browser or layout engine.
var registry={},globals={},buttons=[],roots=[],document,window={};
class Element {
 constructor(id,scope){this.id=id;this.scope=scope;this.value='';this.dataset={};this.classList={toggle(){}};this.style={values:{},setProperty(k,v){this.values[k]=v;}};this.attrs={};this.children=[];this.textContent='';this._html='';this.parentElement={scrollTop:0,offsetTop:0,clientHeight:200};this.offsetTop=0;this.tagName='DIV';}
 set innerHTML(v){this._html=v;this.children=[];for(const m of v.matchAll(/<input[^>]*data-ui="([^"]+)"[^>]*>/g)){const e=new Element(m[1],this.scope);e.tagName='INPUT';e.value=(m[0].match(/value="([^"]*)"/)||[])[1]||'';if(this.id!=='mirror-screen')this.scope[e.id]=e;this.children.push(e);}for(const m of v.matchAll(/<button[^>]*data-index="([^"]+)"[^>]*data-action="([^"]+)"[^>]*>(.*?)<\/button>/g)){const e=new Element('',this.scope);e.dataset={index:m[1],action:m[2]};e.textContent=m[3];e.focused=m[0].includes('termrow focus');this.children.push(e);}}
 get innerHTML(){return this._html;}
 setAttribute(k,v){this.attrs[k]=v;}
 replaceChildren(){this.children=[];}
 append(e){this.children.push(e);}
 addEventListener(k,f){this['on'+k]=f;}
 querySelectorAll(){return this.children.filter(e=>e.dataset.action);}
 querySelector(s){if(s==='[data-reset]')return this.reset;const key=s.match(/\[data-ui="([^"]+)"\]/);if(key)return this.scope?.[key[1]];return s==='.focus'?this.children.find(e=>e.focused):this.children[0];}
 contains(e){return e&&this.id==='terminal'&&e.scope===this.scope;}
 focus(){document.activeElement=this;}
 setSelectionRange(){}
 scrollIntoView(){this.scrolled=true;}
 click(){if(this.onclick)this.onclick();}
}
for(const id of ['contrast','description','background','density','size','platform','scenario','dataset','auditsearch','audithead','auditrows','auditcount','inventorySummary'])globals[id]=new Element(id);
globals.dataset.value='surfaces';globals.auditsearch.value='';
for(const d of ['air','ocean','pine','iris']){const b=new Element('');b.dataset.design=d;buttons.push(b);}
for(const f of ['list','open','config','help','progress']){
 const scope={...globals},root=new Element('preview-'+f,scope);root.dataset.preview=f;root.reset=new Element('',scope);
 for(const id of ['terminal','screen','result','actions','command','tasktitle','taskhint','path','geometry','mirror','mirror-screen','mirror-command','mirror-geometry','white-view','pair','primary-label'])scope[id]=new Element(id,scope);
 globals[root.id]=root;roots.push(root);
}
registry=roots[0].scope;
document={activeElement:null,getElementById:id=>globals[id],createElement:()=>new Element(''),querySelectorAll:s=>s==='[data-preview]'?roots:s==='[data-design]'?buttons:[]};
class TextEncoder{encode(s){return unescape(encodeURIComponent(s)).split('').map(c=>c.charCodeAt(0));}}
