"use strict";
/* A project's home in the page: its parts (Conversations, Files, Brain, Tasks, Settings) and the form of its settings
   (komet/hub/projects.py holds and checks them). hub.js makes one of these and tells it which project is shown; what it
   needs of hub.js is handed to it, and it keeps nothing itself. Everything is built from text nodes. */
window.KometProject=function(hub){
const $=id=>document.getElementById(id);
const {call,ask}=hub;
const PARTS=["talks","files","brain","tasks","set"];
/* Drawn as one line each on a field of 16, like the page's other marks. */
const SHAPES={
  folder:"M2 4.5h4l1.4 1.6H14V13H2z",
  book:"M8 4C6.5 3 4.5 2.8 2.5 3v9.3c2-.2 4 0 5.5 1 1.5-1 3.5-1.2 5.5-1V3C11.5 2.8 9.5 3 8 4zM8 4v9.3",
  code:"M5.5 4.5L2 8l3.5 3.5M10.5 4.5L14 8l-3.5 3.5M9 3.5L7 12.5",
  search:"M7 11.5a4.5 4.5 0 100-9 4.5 4.5 0 000 9zM10.3 10.3L14 14",
  plane:"M14 2L2 7l4.5 2L14 2zM14 2L9 14 6.5 9M6.5 9v4.5l2-2.3",
  home:"M2 8l6-5.5L14 8M3.8 6.5V13.5h8.4V6.5M6.6 13.5V9.5h2.8v4",
  chart:"M2.5 2.5v11h11M5.5 11V8M8.5 11V5M11.5 11V7",
  pen:"M3 13l.7-3L11 2.7l2.3 2.3L6 12.3zM9.5 4.2l2.3 2.3",
  star:"M8 2l1.8 3.9 4.2.5-3.1 2.9.8 4.2L8 11.4l-3.7 2.1.8-4.2L2 6.4l4.2-.5z",
  heart:"M8 13.5C3 10 2 7.8 2 6a3 3 0 016-1 3 3 0 016 1c0 1.8-1 4-6 7.5z",
  music:"M6 12V3.5l7-1.3v8.3M6 12a1.8 1.8 0 11-3.6 0A1.8 1.8 0 016 12zM13 10.5a1.8 1.8 0 11-3.6 0 1.8 1.8 0 013.6 0z",
  tools:"M9.5 6.5L3 13M13.7 4.3a3 3 0 01-4 4 3 3 0 01-1-4 3 3 0 013-1.8L10 4.2 11.8 6z"};
const NAMES={folder:"Folder",book:"Book",code:"Code",search:"Magnifier",plane:"Plane",home:"House",chart:"Chart",pen:"Pen",star:"Star",heart:"Heart",music:"Music",tools:"Tools"};
const COLOURS=[["","As the rest of the page"],["teal","Teal"],["green","Green"],["gold","Gold"],["orange","Orange"],["red","Red"],["pink","Pink"],["violet","Violet"],["blue","Blue"],["plain","Plain"]];
const WORDS={"ps-goal":"goal","ps-belongs":"belongs","ps-outside":"outside","ps-length":"length","ps-tone":"tone"};
const USES={"ps-notes":"notes","ps-internet":"internet","ps-browser":"browser","ps-team":"team"};
const AT_START=new Set(Object.values(USES));  /* these are fixed when a conversation starts; the words are told again */
const MOST_RULE=300;
let held=null,shownId="",part="talks",rules=[],reading=0,wanted=true;
const brain=window.KometBrain(hub);  /* the Brain part is brain.js */
const drafts=new Map();  /* what was written and not saved, by project, while the page is open */

function made(tag,cls,words){const node=document.createElement(tag);if(cls)node.className=cls;if(words!==undefined)node.textContent=words;return node}
function press(words,cls,does){const button=made("button",cls,words);button.type="button";button.addEventListener("click",does);return button}
function mark(name,colour,size){
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg"),path=document.createElementNS("http://www.w3.org/2000/svg","path");
  for(const [key,value] of [["viewBox","0 0 16 16"],["width",String(size||16)],["height",String(size||16)],["aria-hidden","true"],["class","p-mark"+(colour?" accent-"+colour:"")]])svg.setAttribute(key,value);
  for(const [key,value] of [["d",SHAPES[name]||SHAPES.folder],["fill","none"],["stroke","currentColor"],["stroke-width","1.4"],["stroke-linejoin","round"],["stroke-linecap","round"]])path.setAttribute(key,value);
  svg.appendChild(path);return svg;
}
const address=id=>"api/projects/"+encodeURIComponent(id);

/* The parts of the home: one is open at a time, and the arrow keys go from one to the next. */
function show(name){
  part=name;
  for(const which of PARTS){
    const on=which===name,tab=$("pht-"+which);
    $("php-"+which).hidden=!on;tab.setAttribute("aria-selected",String(on));tab.tabIndex=on?0:-1;
  }
  if(name==="tasks")tasks();
  brain.shown(name==="brain"?shownId:"");
}
for(const which of PARTS)$("pht-"+which).addEventListener("click",()=>show(which));
$("ph-tabs").addEventListener("keydown",event=>{
  const by={ArrowRight:1,ArrowLeft:-1}[event.key],open=PARTS.filter(which=>!$("pht-"+which).hidden);
  if(!by)return;
  event.preventDefault();const next=open[(open.indexOf(part)+by+open.length)%open.length];show(next);$("pht-"+next).focus();
});

/* The project the page shows. The same one again (its list was read anew) leaves what is being written alone. */
function chosen(row){
  const id=row?row.id:"";
  $("ph-mark").textContent="";if(row)$("ph-mark").appendChild(mark(row.icon,row.colour,26));
  $("ph-put-by").hidden=!(row&&row.archived);
  if(id===shownId){if(part==="brain")brain.shown(id);return}
  keep();shownId=id;held=null;show("talks");$("ps-note").textContent="";
  if(id)read();
}
function keep(){if(held&&shownId&&changes())drafts.set(shownId,collect());else drafts.delete(shownId)}
async function read(){
  const id=shownId,mine=++reading;
  try{
    const data=await call("GET",address(id));
    if(mine!==reading||id!==shownId)return;
    held=data;fill(Object.assign({name:data.name,about:data.about},data.settings,drafts.get(id)||{}));
    $("ps-form").hidden=false;if(drafts.has(id))tell("What you wrote here before is not saved yet.");
    hub.pinned();
  }catch(error){if(mine===reading){$("ps-form").hidden=true;tell(error.message,true)}}
}
function tell(words,bad){$("ps-note").textContent=words||"";$("ps-note").classList.toggle("bad",bad===true)}

/* The form. */
function fill(from){
  $("ph-name-in").value=from.name;$("ph-about-in").value=from.about||"";
  for(const id in WORDS)$(id).value=from[WORDS[id]];
  $("ps-sources").value=from.sources.join("\n");
  for(const id in USES){
    const key=USES[id],has=key==="notes"||held.here[key]===true;
    $(id).checked=from[key]===true&&has;$(id).disabled=!has;
    if(key!=="notes")$(id+"-none").hidden=has;
  }
  choice("ps-icons",from.icon);choice("ps-colours",from.colour);
  rules=from.rules.map(rule=>({text:rule.text,on:rule.on}));drawRules();pins();uses();
  $("ps-archive").textContent=held.settings.archived?"Take out of the archive":"Archive";
  $("ps-archive-says").textContent=held.settings.archived?"It is in the archive: nothing new begins in it.":"Nothing new begins in an archived project and it leaves the list on the left. Its conversations and files stay.";
  counted();ready();
}
function ready(){const some=!!changes();$("ps-save").disabled=$("ps-undo").disabled=!some;return some}
/* The browser is a way to the internet of its own, so without the internet there is none (projects.py `taken`). */
function uses(){
  const browser=$("ps-browser");if(!held||held.here.browser!==true)return;
  const off=!$("ps-internet").checked;
  if(off&&!browser.disabled){wanted=browser.checked;browser.checked=false}else if(!off&&browser.disabled)browser.checked=wanted;
  browser.disabled=off;
  $("ps-browser-says").textContent=browser.disabled?"Not without the internet.":"KOMET opens pages in its own browser.";
}
function choice(id,value){
  let found=false;
  for(const button of $(id).children){const on=button.dataset.value===value;found=found||on;button.setAttribute("aria-checked",String(on));button.tabIndex=on?0:-1}
  if(!found&&$(id).children[0])$(id).children[0].tabIndex=0;
}
const chosenIn=id=>{for(const button of $(id).children)if(button.getAttribute("aria-checked")==="true")return button.dataset.value;return ""};
function choices(id,all){
  const box=$(id);
  for(const [value,label,look] of all){
    const button=made("button",look.cls);button.type="button";button.dataset.value=value;button.title=label;button.setAttribute("aria-label",label);button.setAttribute("role","radio");
    if(look.mark)button.appendChild(mark(value));
    button.addEventListener("click",()=>{choice(id,value);changed()});box.appendChild(button);
  }
  box.addEventListener("keydown",event=>{
    const list=Array.from(box.children),by={ArrowRight:1,ArrowDown:1,ArrowLeft:-1,ArrowUp:-1}[event.key];
    if(!by)return;
    event.preventDefault();const next=list[(list.indexOf(document.activeElement)+by+list.length)%list.length];next.focus();next.click();
  });
}
choices("ps-icons",Object.keys(SHAPES).map(name=>[name,NAMES[name],{mark:true}]));
choices("ps-colours",COLOURS.map(([value,label])=>[value,label,{cls:value?"accent-"+value:"own"}]));

/* The rules: one line each, in the order KOMET is given them. */
function drawRules(at){
  const box=$("ps-rules");let focus=null;box.textContent="";
  rules.forEach((rule,index)=>{
    const item=made("li",rule.on?"":"off"),on=made("input"),text=made("textarea"),acts=made("span","acts"),number=index+1;
    on.type="checkbox";on.checked=rule.on;on.title="On: KOMET is given this rule";on.setAttribute("aria-label","Rule "+number+" is on");
    on.addEventListener("change",()=>{rule.on=on.checked;item.classList.toggle("off",!rule.on);changed()});
    text.rows=1;text.maxLength=MOST_RULE;text.value=rule.text;text.setAttribute("aria-label","Rule "+number);
    text.placeholder=index?"Another rule":"For example: Always answer in Spanish.";
    text.addEventListener("input",()=>{rule.text=text.value;changed()});
    text.addEventListener("keydown",event=>{if(event.key==="Enter"&&!event.isComposing){event.preventDefault();addRule(index+1)}});
    const move=(by,label,words)=>{const button=press(words,"icon",()=>{rules.splice(index+by,0,rules.splice(index,1)[0]);drawRules(index+by);changed()});button.title=label;button.setAttribute("aria-label",label+": rule "+number);return button};
    const up=move(-1,"Move up","↑"),down=move(1,"Move down","↓"),drop=press("×","icon",()=>{rules.splice(index,1);drawRules(Math.min(index,rules.length-1));changed()});
    up.disabled=index===0;down.disabled=index===rules.length-1;drop.title="Remove";drop.setAttribute("aria-label","Remove rule "+number);
    acts.append(up,down,drop);item.append(on,text,acts);box.appendChild(item);
    if(index===at)focus=text;
  });
  $("ps-rules-none").hidden=rules.length>0;$("ps-rule-add").disabled=rules.length>=(held?held.rules:30);
  if(focus)focus.focus();
}
function addRule(at){if(rules.length>=held.rules)return;rules.splice(at,0,{text:"",on:true});drawRules(at);changed()}
$("ps-rule-add").addEventListener("click",()=>addRule(rules.length));

/* Files that are read first: chosen in the Files part, by a button on each file. Kept at once, not with Save. */
function pins(){
  const box=$("ps-pins"),list=held?held.settings.pinned:[];box.textContent="";
  for(const path of list){
    const item=made("li"),name=made("span","name",path);
    const drop=press("Not first","",()=>pin(path));drop.setAttribute("aria-label","Do not read "+path+" first");item.append(name,drop);box.appendChild(item);
  }
  $("ps-pins-none").hidden=list.length>0;
}
async function pin(path){
  if(!held)return;
  const id=shownId,was=held.settings.pinned,next=was.includes(path)?was.filter(one=>one!==path):was.concat(path);
  try{
    await call("PUT",address(id),{settings:{pinned:next}});
    if(id!==shownId||!held)return;
    held.settings.pinned=next;pins();hub.pinned();
    hub.filesSay(next.includes(path)?"KOMET reads "+path+" first in this project.":"KOMET no longer reads "+path+" first.");
    refresh(id);
  }catch(error){hub.filesSay(error.message,true);tell(error.message,true)}
}
function pinButton(path){
  const on=!!held&&held.settings.pinned.includes(path),button=press("Read first","pin",()=>pin(path));
  button.setAttribute("aria-pressed",String(on));button.title=on?"KOMET reads this file at the start of each conversation here. Press to stop that.":"Have KOMET read this file at the start of each conversation here";
  button.setAttribute("aria-label","Read "+path+" first");return button;
}
/* After something that was kept at once: how much room is taken now, without touching what is being written. */
async function refresh(id){try{const data=await call("GET",address(id));if(id===shownId&&held){held.used=data.used;counted()}}catch(error){/* the count stays as it was */}}

function collect(){
  const out={name:$("ph-name-in").value.trim(),about:$("ph-about-in").value.trim(),icon:chosenIn("ps-icons"),colour:chosenIn("ps-colours")};
  for(const id in WORDS)out[WORDS[id]]=$(id).value.trim();
  out.sources=$("ps-sources").value.split("\n").map(line=>line.trim()).filter(Boolean);
  out.rules=rules.map(rule=>({text:rule.text.trim(),on:rule.on})).filter(rule=>rule.text);
  /* what this KOMET has not is left as it is set: a switch that cannot be moved must not change anything */
  for(const id in USES){const key=USES[id];out[key]=key==="browser"&&!$("ps-internet").checked||key!=="notes"&&held.here[key]!==true?held.settings[key]:$(id).checked}
  return out;
}
/* Only what differs is sent, so that a change made elsewhere meanwhile (`komet projects rules`) is not undone. */
function changes(){
  if(!held)return null;
  const now=collect(),was=Object.assign({name:held.name,about:held.about},held.settings),body={},settings={};let some=false;
  for(const key in now)if(JSON.stringify(now[key])!==JSON.stringify(was[key])){some=true;if(key==="name"||key==="about")body[key]=now[key];else settings[key]=now[key]}
  if(Object.keys(settings).length)body.settings=settings;
  return some?body:null;
}
function weight(of){
  let sum=of.about.length+of.goal.length+of.belongs.length+of.outside.length;
  for(const line of of.sources)sum+=line.length+3;
  for(const rule of of.rules)if(rule.on)sum+=rule.text.length+4;
  return sum;
}
function counted(){
  if(!held)return;
  const used=Math.max(0,held.used+weight(collect())-weight(Object.assign({about:held.about},held.settings))),count=rules.filter(rule=>rule.on&&rule.text.trim()).length;
  $("ps-count").textContent="About "+used.toLocaleString()+" of "+held.room.toLocaleString()+" characters";$("ps-count").classList.toggle("bad",used>held.room);
  $("ps-rules-count").textContent=count+(count===1?" rule is on":" rules are on")+", up to "+held.rules;
}
function changed(){uses();counted();tell(ready()?"Not saved yet.":"")}
$("ps-form").addEventListener("input",changed);$("ps-form").addEventListener("change",changed);
$("ps-undo").addEventListener("click",()=>{if(!held)return;drafts.delete(shownId);fill(Object.assign({name:held.name,about:held.about},held.settings));changed()});
$("ps-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const id=shownId,body=changes();if(!body)return;
  const keys=Object.keys(body.settings||{}).concat(Object.keys(body).filter(key=>key!=="settings"));
  $("ps-save").disabled=true;
  try{
    await call("PUT",address(id),body);drafts.delete(id);
    if(id===shownId){
      held=null;await read();changed();
      const start=keys.some(key=>AT_START.has(key)),told=keys.some(key=>!AT_START.has(key)&&!["icon","colour","name"].includes(key));
      tell("Saved."+(told?" An open conversation of this project is told with your next message in it.":"")+(start?" What may be used counts for new conversations; an open one keeps what it began with.":""));
    }
    await hub.reload();
  }catch(error){if(id===shownId){tell(error.message,true);$("ps-save").disabled=false}}
});

/* The settings (not its files or conversations) in a new project, which is then in front. */
$("ps-like").addEventListener("click",async()=>{
  const id=shownId,name=held?held.name:"";if(!id)return;
  if(changes()){tell("Save or undo your changes first: a copy is made of what is saved.",true);return}
  try{const copy=await call("POST","api/projects",{name:name.slice(0,53)+" (copy)",like:id});await hub.reload();await hub.go(copy.id);show("set");await read();$("ph-name-in").focus();$("ph-name-in").select()}
  catch(error){tell(error.message,true)}
});
async function archive(){
  const id=shownId;if(!held)return;
  const put=!held.settings.archived;
  try{
    await call("PUT",address(id),{settings:{archived:put}});
    if(id===shownId&&held){held.settings.archived=put;$("ps-archive").textContent=put?"Take out of the archive":"Archive";$("ps-archive-says").textContent=put?"It is in the archive: nothing new begins in it. You find it under Manage projects.":"Nothing new begins in an archived project and it leaves the list on the left. Its conversations and files stay."}
    await hub.reload();
  }catch(error){tell(error.message,true)}
}
$("ps-archive").addEventListener("click",archive);$("ph-unarchive").addEventListener("click",archive);

/* The tasks that run in this project or in one of its conversations. They are changed in the Tasks window. */
async function tasks(){
  const id=shownId,box=$("ph-tasks"),hint=$("ph-tasks-note");
  try{
    const all=(await call("GET","api/tasks")).tasks||[];if(id!==shownId)return;
    const its=all.filter(task=>task.place==="project"&&task.target===id||task.place==="conversation"&&hub.projectOf(task.target)===id);
    box.textContent="";hint.textContent="";
    for(const task of its){
      const item=made("li"),name=made("span","name",task.text),when=made("small","",task.when+(task.done?" · done":task.paused?" · off":typeof task.next==="number"?" · next "+hub.taskTime(task.next,task.zone):""));
      name.appendChild(when);item.append(name,press("Change","",()=>hub.task(task)));box.appendChild(item);
    }
    $("ph-tasks-none").hidden=its.length>0;
  }catch(error){hint.textContent=error.message}
}
$("ph-task-new").addEventListener("click",()=>hub.task(null));
return {mark,chosen,show,pinButton,tasks:()=>{if(part==="tasks"&&shownId)tasks()},
  hasTasks(on){$("pht-tasks").hidden=!on;if(!on&&part==="tasks")show("talks")},showing:()=>part};
};
