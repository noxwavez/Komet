"use strict";
/* The Brain of a project in the page (komet/hub/brain.py holds it): its pages by kind, each with its day and the
   conversation it came from, to read, search, write, correct, lock and delete. project.js says which project is shown.
   Everything is built from text nodes. */
window.KometBrain=function(hub){
const $=id=>document.getElementById(id);
const {call,ask}=hub;
let project="",held=null,round=0,editing=null,timer=0,said="";
const opened=new Set();  /* pages whose earlier wording is open */

function made(tag,cls,words){const node=document.createElement(tag);if(cls)node.className=cls;if(words!==undefined)node.textContent=words;return node}
function press(words,label,does,cls){const button=made("button",cls||"",words);button.type="button";if(label)button.setAttribute("aria-label",label);button.addEventListener("click",does);return button}
const address=more=>"api/projects/"+encodeURIComponent(project)+"/brain"+(more||"");
/* A question before something goes for good; true only when it was answered with the word on the red button. */
const sure=async(title,words,word)=>await ask(title,words,[{key:"yes",label:word,kind:"danger"},{key:null,label:"Cancel"}])==="yes";
const day=at=>new Date(at*1000).toLocaleDateString(undefined,{year:"numeric",month:"short",day:"numeric"});
const time=at=>new Date(at*1000).toLocaleString(undefined,{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});

function shown(id){
  clearTimeout(timer);
  if(id!==project){project=id;held=null;editing=null;said="";opened.clear();$("br-find").value="";$("br-pages").textContent="";$("br-state").textContent="";$("br-orphans").hidden=$("br-foot").hidden=$("br-none").hidden=true}
  if(id)load();
}
async function load(){
  const mine=++round,id=project,words=$("br-find").value.trim();clearTimeout(timer);
  try{
    const data=await call("GET",address(words?"?q="+encodeURIComponent(words):""));
    if(mine!==round||id!==project)return;
    const was=held&&held.doing;held=data;
    if(was&&!data.doing)said="";
    if(!editing)draw();else state();
    if(data.doing)timer=setTimeout(load,2000);
  }catch(error){if(mine===round&&id===project)tell(error.message,true)}
}
function tell(words,bad){said=words;$("br-state").textContent=words;$("br-state").classList.toggle("bad",bad===true)}
/* Something the person did: say it, then read the pages again. */
async function did(work,words){
  const id=project;
  try{await work();if(id!==project)return false;editing=null;said=words||"";await load();return true}
  catch(error){if(id===project)tell(error.message,true);return false}
}
function state(){
  $("br-on").checked=held.on;$("br-again").disabled=$("br-update").disabled=!held.on||!held.learns||!!held.doing;$("br-state").classList.remove("bad");
  $("br-state").textContent=said||(!held.on?"The Brain is off for this project: nothing is learned, and no conversation is given these pages.":
    held.doing==="reading"?"KOMET is reading what was said …":held.doing?"KOMET reads as soon as no conversation is at work.":
    !held.learns?"Nothing is learned here now.":held.looked?"Last read "+time(held.looked)+": "+held.said+".":"KOMET reads by itself when nobody has used it for a few minutes.");
}
function draw(){
  state();
  const box=$("br-pages"),lost=held.pages.filter(page=>page.orphan).length,seeking=!!$("br-find").value.trim();box.textContent="";
  for(const kind in held.kinds){
    const its=held.pages.filter(page=>page.kind===kind);if(!its.length&&!(editing&&editing.kind===kind&&!editing.id))continue;
    const part=made("section"),head=made("h3","",held.kinds[kind]);
    part.append(head);for(const page of its)part.append(editing&&editing.id===page.id?form(page):card(page));
    box.append(part);
  }
  if(editing&&!editing.id)box.prepend(form(null));
  $("br-orphans").hidden=!lost||seeking;$("br-lost").textContent=(lost===1?"One page comes":lost+" pages come")+" only from conversations you have deleted.";
  $("br-none").hidden=held.pages.length>0||!!editing;
  $("br-none").textContent=seeking?"No page holds these words.":"No pages yet. After conversations in this project KOMET keeps here what is lastingly true: decisions, people and things, how something is done, what is still open. You can write pages too.";
  $("br-foot").hidden=seeking||!held.pages.length;
  $("br-count").textContent=held.pages.length+(held.pages.length===1?" page":" pages")+", up to "+held.most+". A new conversation is given about "+held.given.toLocaleString()+" characters of them.";
}
function card(page){
  const item=made("article",page.orphan?"lost":""),head=made("header"),meta=made("p","meta"),acts=made("span","acts");
  head.append(made("h4","",page.title),acts);
  acts.append(press("Edit","Edit: "+page.title,()=>{editing={id:page.id,kind:page.kind};draw()}));
  const lock=press(page.locked?"Locked":"Lock",(page.locked?"Unlock: ":"Lock: ")+page.title,()=>did(()=>call("PUT",address("/pages/"+page.id),{locked:!page.locked})));
  lock.setAttribute("aria-pressed",String(page.locked));lock.title=page.locked?"KOMET cannot change this page. Press to let it.":page.by==="person"?"You wrote this: KOMET does not change it, locked or not":"Keep KOMET from changing this page";
  acts.append(lock,press("Delete","Delete: "+page.title,async()=>{
    if(await sure("Delete this page?","The page and what it said before go. KOMET does not learn the same words again.","Delete"))did(()=>call("DELETE",address("/pages/"+page.id)),"Deleted.");
  },"drop"));
  meta.append(made("span","",day(page.at)+(page.by==="person"?" · written by you":"")));
  if(page.conversation){const from=press(page.from,"Open the conversation it came from: "+page.from,()=>hub.talk(page.conversation),"from");from.title="Open the conversation it came from";meta.append(made("span",""," · from "),from)}
  else if(page.orphan)meta.append(made("span",""," · its conversation is deleted"));
  item.append(head,made("p","text",page.text),meta);
  if(page.earlier.length){
    const more=made("details"),list=made("ul");more.open=opened.has(page.id);more.append(made("summary","","Before"),list);
    more.addEventListener("toggle",()=>{if(more.open)opened.add(page.id);else opened.delete(page.id)});
    for(const old of page.earlier)list.append(made("li","",day(old.at)+": "+old.text));
    item.append(more);
  }
  return item;
}
function form(page){
  const box=made("form","page"),kind=made("select"),title=made("input"),text=made("textarea"),count=made("small"),row=made("div","acts"),keep=made("button","go","Save");
  for(const key in held.kinds){const one=made("option","",held.kinds[key]);one.value=key;kind.append(one)}
  kind.value=page?page.kind:"decisions";title.value=page?page.title:"";text.value=page?page.text:"";title.maxLength=held.title;text.maxLength=held.text;text.rows=4;title.required=text.required=true;
  kind.setAttribute("aria-label","Kind of page");title.setAttribute("aria-label","Title");text.setAttribute("aria-label","What it says");title.placeholder="Title";text.placeholder="What is so, in a few sentences";
  const counted=()=>{count.textContent=text.value.length+" of "+held.text};text.addEventListener("input",counted);counted();
  keep.type="submit";row.append(count,press("Cancel","",()=>{editing=null;said="";draw()}),keep);
  box.append(kind,title,text,row);
  box.addEventListener("submit",event=>{
    event.preventDefault();const body={kind:kind.value,title:title.value,text:text.value};
    did(()=>page?call("PUT",address("/pages/"+page.id),body):call("POST",address("/pages"),body),"Saved. KOMET does not change what you write.");
  });
  setTimeout(()=>{if(box.isConnected)(page?text:title).focus()},0);
  return box;
}
$("br-new").addEventListener("click",()=>{if(!held)return;$("br-find").value="";editing={id:0,kind:""};said="";draw()});
$("br-find").addEventListener("input",()=>{clearTimeout(timer);editing=null;timer=setTimeout(load,200)});
$("br-update").addEventListener("click",()=>did(()=>call("POST",address("/update"),{}),""));
$("br-again").addEventListener("click",()=>did(()=>call("POST",address("/update"),{again:true}),""));
$("br-on").addEventListener("change",()=>{const on=$("br-on").checked;did(()=>call("PUT",address(),{on}),on?"On. What was said while it was off is not read.":"")});
$("br-orphans-keep").addEventListener("click",()=>did(()=>call("POST",address("/orphans"),{keep:true}),"Kept."));
$("br-orphans-drop").addEventListener("click",async()=>{
  if(await sure("Delete these pages?","The pages that come only from conversations you deleted go, with what they said before. The others stay.","Delete"))did(()=>call("POST",address("/orphans"),{keep:false}),"Deleted.");
});
$("br-forget").addEventListener("click",async()=>{
  if(await sure("Forget everything in this Brain?","All "+held.pages.length+" pages go, also those you wrote or locked, and what they said before. The conversations and files stay. What was said until now is not learned again.","Forget everything"))did(()=>call("DELETE",address()),"Forgotten.");
});
return {shown};
};
