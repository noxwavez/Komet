"use strict";
/* Kontext (komet/hub/kontext.py): one idea in, and back come a clearer prompt and the tools that fit. Nothing starts by
   itself: "Start with this" opens a new conversation with the prompt in the message box. Everything is built from text nodes. */
window.KometKontext=function(hub){
const $=id=>document.getElementById(id);
const {call}=hub;
const el=(tag,cls,words)=>{const node=document.createElement(tag);if(cls)node.className=cls;if(words)node.textContent=words;return node};
const press=(words,does,cls)=>{const button=el("button",cls||"",words);button.type="button";button.addEventListener("click",does);return button};
const box=$("kontext"),talk=$("kontext-talk"),idea=$("kontext-idea"),form=$("kontext-form"),note=$("kontext-note");
let work=null,told=null,where="",prompt=null,rows=[],off=new Set();

const grow=area=>{area.style.height="auto";area.style.height=Math.min(area.scrollHeight+2,260)+"px"};
function clear(){if(work)work.abort();work=null;told=null;prompt=null;off=new Set();talk.replaceChildren();note.textContent="";form.hidden=false;$("kontext-hint").hidden=false;$("kontext-foot").hidden=true}
function again(){const words=idea.value;clear();idea.value=words;grow(idea);idea.focus();idea.select()}

function toolRow(one){
  const row=el("li"),state=rows.some(each=>each.id===one.id)?"here":one.state==="here"?"add":one.state;
  const words=el("span");words.append(el("b","",one.title),el("small","",one.why||one.about));
  if(state==="here"){
    const label=el("label"),tick=el("input");tick.type="checkbox";tick.checked=!off.has(one.id);tick.dataset.id=one.id;
    tick.addEventListener("change",()=>{if(tick.checked)off.delete(one.id);else off.add(one.id)});label.append(tick,words);row.append(label);return row}
  words.append(el("small","warn",state==="off"?"Switched off. It is under Settings, Switches."+(one.id==="web"?" It needs the internet.":""):"Not installed yet."+(one.key?" It needs a key of your own.":"")+(told.may?"":" An administrator can add it.")));
  row.append(words);
  if(told.may)row.append(press(state==="off"?"Open Switches":"Open Tools",()=>{box.close();hub.settings(state==="off"?"switches":"tools")}));
  return row;
}
function draw(){
  const said=el("div","kontext-you",idea.value.trim()),back=el("div","kontext-komet"),kept=prompt?prompt.value:told.prompt;
  back.append(el("h3","","A prompt to try"));
  prompt=el("textarea");prompt.value=kept;prompt.maxLength=20000;prompt.setAttribute("aria-label","The prompt. You can change it.");prompt.addEventListener("input",()=>grow(prompt));back.append(prompt);
  if(told.ask.length){back.append(el("h3","","Better still if you say"));const list=el("ul","plain");for(const one of told.ask)list.append(el("li","",one));back.append(list)}
  back.append(el("h3","","Recommended tools"));
  if(told.tools.length){const list=el("ul","kontext-tools");for(const one of told.tools)list.append(toolRow(one));back.append(list)}
  else back.append(el("p","","None. KOMET's own terminal and files are enough for this."));
  if(told.limit)back.append(el("p","warn",told.limit));
  talk.replaceChildren(said,back);grow(prompt);form.hidden=true;$("kontext-hint").hidden=true;$("kontext-foot").hidden=false;
}
async function look(){try{rows=(await call("GET","api/chat-tools"+(where?"?project="+encodeURIComponent(where):""))).tools||[]}catch(error){rows=[]}}

form.addEventListener("submit",async event=>{
  event.preventDefault();const words=idea.value.trim();if(!words||work)return;
  const mine=work=new AbortController();where=hub.project()||"";note.textContent="";form.hidden=true;$("kontext-hint").hidden=true;
  talk.replaceChildren(el("div","kontext-you",words),el("p","kontext-wait",hub.working()?"KOMET is working in a conversation. Kontext is next…":"Thinking about it…"));
  try{const answer=await call("POST","api/kontext",{text:words,project:where||null},mine.signal);await look();if(work!==mine)return;told=answer;work=null;draw();talk.scrollTop=0;$("kontext-go").focus()}
  catch(error){if(work!==mine)return;clear();note.textContent=error.message;idea.focus()}
});
idea.addEventListener("input",()=>grow(idea));
idea.addEventListener("keydown",event=>{if(event.key==="Enter"&&!event.shiftKey&&!event.isComposing){event.preventDefault();form.requestSubmit()}});
$("kontext-go").addEventListener("click",()=>{
  if(!told||!prompt)return;
  /* only what is ticked; when nothing here was recommended, what every new conversation begins with */
  const some=told.tools.some(one=>rows.some(row=>row.id===one.id)),words=prompt.value.trim(),ids=told.tools.filter(one=>rows.some(row=>row.id===one.id)&&!off.has(one.id)).map(one=>one.id);
  box.close();clear();idea.value="";hub.begin(where,some?ids:null,words);
});
$("kontext-again").addEventListener("click",again);
$("kontext-close").addEventListener("click",()=>box.close());
box.addEventListener("close",()=>{if(work)again()});  /* closed while it was thinking: the model is free again */
/* An answer stays while the page is open: a tool can be added under Settings in between. */
async function open(){if(box.open)return;if(told&&where!==(hub.project()||""))clear();box.showModal();if(told){await look();draw()}else{grow(idea);idea.focus()}}
$("kontext-open").addEventListener("click",open);
document.addEventListener("komet-signed-out",()=>{clear();idea.value=""});
return {open};
};
