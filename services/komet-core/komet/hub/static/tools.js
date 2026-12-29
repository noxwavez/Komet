"use strict";
/* Settings > Tools (komet/hub/tools.py) and Settings > Update KOMET (komet/hub/release.py). What may be done is decided by
   KOMET, not here. Everything is built from text nodes: names and descriptions of tools are other people's words. */
window.KometTools=function(hub){
const $=id=>document.getElementById(id);
const {call,ask}=hub;
const el=(tag,cls,words)=>{const node=document.createElement(tag);if(cls)node.className=cls;if(words)node.textContent=words;return node};
const press=(words,does,cls,label)=>{const button=el("button",cls||"",words);button.type="button";if(label)button.setAttribute("aria-label",label);button.addEventListener("click",does);return button};
const link=(words,to)=>{const a=el("a","",words);a.href=to;a.target="_blank";a.rel="noopener noreferrer";return a};
const web=to=>/^https:\/\//.test(to||"");
const host=to=>{try{return new URL(to).hostname}catch(error){return to}};
let data=null,found=null,timer=0,sending=false,dialog=null;

const say=words=>{$("tools-note").textContent=words||""};
const away=()=>!$("settings").open||$("tools").hidden;
const still=()=>sending||!data||!data.may||data.busy;
const many=(count,one,more)=>count+" "+(count===1?one:more);

async function send(body){
  sending=true;draw();
  try{const answer=await call("POST","api/tools",body);if(answer.tools)data={...data,...answer};return answer}
  catch(error){if(dialog)$("tool-says").textContent=error.message;else say(error.message);return null}
  finally{sending=false;draw();again()}
}
function again(){clearTimeout(timer);if(data&&data.busy&&!away())timer=setTimeout(load,1200)}
async function load(){
  clearTimeout(timer);
  try{const was=data;data=await call("GET","api/tools");
    if(was&&was.busy&&!data.busy){const done=data.tools.find(one=>{const old=was.tools.find(each=>each.id===one.id);return old&&old.state==="installing"&&one.state==="ready"});
      if(done&&done.use.length)say(done.title+" is ready. "+(done.on?"New conversations begin with it.":"Turn it on in a conversation with the plus beside the message box, or make it a default here."))}
  }catch(error){say(error.message)}
  draw();again();
}

/* ---- the lists ---- */
function facts(one){
  const line=el("small");
  line.append(el("span","",one.kind==="remote"?"On the internet, at "+host(one.what):one.kind?"A program on this computer":""));
  if(one.by)line.append(" · by "+one.by);
  if(web(one.site)){line.append(" · ",link("About it",one.site))}
  return line;
}
function mine(one){
  const line=el("li"),words=el("div"),acts=el("div","acts"),off=still();
  words.append(el("b","",one.title));
  if(one.state==="installing")words.append(el("em","",one.text));
  else if(one.state==="failed")words.append(el("em","bad","Not working"));
  else if(one.on&&one.use.length)words.append(el("em","","Default"));
  if(one.about)words.append(el("small","",one.about));
  if(one.state==="ready")words.append(el("small","",one.use.length+" of "+many(one.actions.length,"action","actions")+" on"+(one.actions.some(each=>each.changes&&one.use.includes(each.name))?". It may change things for you":"")));
  if(one.state!=="installing"&&one.text)words.append(el("small","warn",one.text));
  if(one.state==="ready"&&one.kind==="remote"&&!data.internet)words.append(el("small","warn","It waits until KOMET's internet is on."));
  if(one.state==="ready"&&one.use.length&&one.ask&&!one.text)words.append(press("Try it: "+one.ask.trim(),()=>{$("settings").close();hub.fresh();choice=null;openWith(one.id);hub.write(one.ask)},"try-it"));
  if(one.state==="ready"){const box=el("input"),label=el("label","in-new","");box.type="checkbox";box.checked=one.on;box.disabled=off;box.setAttribute("aria-label",one.title+" is on in every new conversation");box.addEventListener("change",()=>send({do:"change",id:one.id,on:box.checked}));label.append(box," On in every new conversation");words.append(label)}
  if(one.state==="failed"){const more=press("Try again",()=>send({do:"again",id:one.id}),"go","Try "+one.title+" again");more.disabled=off;acts.append(more)}
  if(one.state!=="installing"&&(one.actions.length||one.needs.length)){const own=press("Customize",()=>customize(one),"","Customize "+one.title);own.disabled=off;acts.append(own)}
  const go=press("Remove",()=>remove(one),"danger","Remove "+one.title);go.disabled=off;acts.append(go);
  line.append(words,acts);return line;
}
function offer(one,from){
  const line=el("li"),words=el("div"),acts=el("div","acts");
  words.append(el("b","",one.title));
  if(from==="found"){
    if(one.why)words.append(el("em","dim","Not for KOMET"));
    else if(one.paid)words.append(el("em","warm","Costs money"));
    else if(one.needs.some(need=>need.must))words.append(el("em","warm","Needs a key"));
    else if(one.kind==="remote")words.append(el("em","warm","May want a sign-in"));
    else words.append(el("em","","Should work"));
  }
  words.append(el("small","",one.about),facts(one));
  if(one.why)words.append(el("small","warn",one.why));
  if(one.here)words.append(el("small","","It is here already."));
  else if(!one.why){const add=press(one.needs.some(need=>need.must)?"Connect":"Install",()=>begin(one,from),"","Add "+one.title);add.disabled=still()||!data.internet;acts.append(add)}
  line.append(words,acts);return line;
}
function draw(){
  if(!data)return;
  $("tools-far").hidden=data.may;$("tools-offline").hidden=data.internet;$("tools-more").hidden=!data.may;
  $("tools-none").hidden=data.tools.length>0;$("tools-mine").replaceChildren(...data.tools.map(mine));
  const share=Math.min(100,Math.round(100*Math.max(data.used.room/data.most.room,data.used.actions/data.most.actions)));
  $("tools-room").hidden=!data.tools.length;$("tools-bar").value=share;
  $("tools-room-says").textContent=many(data.used.actions,"action","actions")+" on by default, "+share+"% of what the model can keep apart."+(share>70?" With this many it picks the wrong one more often: turn off what you do not need.":"");
  $("tools-free").replaceChildren(...data.vetted.filter(one=>!one.key).map(one=>offer(one,"vetted")));
  $("tools-keyed").replaceChildren(...data.vetted.filter(one=>one.key).map(one=>offer(one,"vetted")));
  $("tools-free-part").hidden=!data.vetted.some(one=>!one.key);$("tools-keyed-part").hidden=!data.vetted.some(one=>one.key);
  $("tools-words").disabled=$("tools-look").disabled=still()||!data.internet;
  $("tools-hand").disabled=$("tools-hand-go").disabled=still()||!data.internet;
  $("tools-found-part").hidden=!found;
  if(found){
    const tried=data.vetted.filter(one=>found.vetted.includes(one.id));
    $("tools-found-says").textContent=found.found.length||tried.length?(tried.length?"Those tried with KOMET come first. The others":"These")+" are from the public list of MCP tools. Anybody can put a tool there, and KOMET's makers have not tried them."
      :"Nothing was found. Try one plain word, like weather or calendar.";
    $("tools-found").replaceChildren(...tried.map(one=>offer(one,"vetted")),...found.found.map(one=>offer(one,"found")));
  }
}

/* ---- the dialog: before a tool is added, and Customize ---- */
function field(need,filled){
  const label=el("label","field"),words=el("span","",need.name.replace(/_/g," ")+(need.must?"":" (optional)"));
  let input;
  if(need.choices&&need.choices.length){input=el("select");input.append(new Option("",""),...need.choices.map(one=>new Option(one,one)));input.value=need.default}
  else{input=el("input");input.type=need.secret?"password":"text";input.autocomplete="off";input.spellcheck=false;input.placeholder=filled?"Kept. Type here to replace it":need.default||""}
  input.name=need.name;input.required=need.must&&!filled&&!need.default;
  label.append(words,input);
  if(need.about||web(need.get)){const small=el("small","",need.about);if(web(need.get))small.append(" ",link("Get one here",need.get));label.append(small)}
  return label;
}
const values=()=>Object.fromEntries([...$("tool-body").querySelectorAll("input[name],select[name]")].map(input=>[input.name,input.value]));
function open(title,parts,word,does){
  dialog=does;$("tool-title").textContent=title;$("tool-says").textContent="";$("tool-body").replaceChildren(...parts);$("tool-go").textContent=word;$("tool-go").disabled=false;
  if(!$("tool-dialog").open)$("tool-dialog").showModal();
}
$("tool-dialog").addEventListener("close",()=>{dialog=null;$("tool-body").replaceChildren()});
$("tool-cancel").addEventListener("click",()=>$("tool-dialog").close());
$("tool-form").addEventListener("submit",async event=>{event.preventDefault();if(!dialog)return;$("tool-go").disabled=true;const done=await dialog();$("tool-go").disabled=false;if(done)$("tool-dialog").close()});

function before(one,from,text){
  const parts=[];
  if(one.about)parts.push(el("p","",one.about));
  if(from!=="vetted")parts.push(el("p","warn","KOMET's makers have not tried this tool. Add it only when you trust who made it."+(one.paid?" Its description speaks of a price.":"")));
  parts.push(el("p","",one.kind==="remote"?"It is a service on the internet. What KOMET asks it goes to "+host(one.what)+"."
    :"It is somebody else's program, "+one.what+". It runs shut in: of your files it sees only the folder of the conversation it is used in, and it can send out what it is given."));
  if(one.key)parts.push(el("p","","KOMET's makers saw it start. With an account they have not used it."));
  parts.push(...one.needs.map(need=>field(need,(one.filled||[]).includes(need.name))));
  if(one.needs.some(need=>need.secret))parts.push(el("p","dim","A key is kept on this computer, and in KOMET's backups. The page never shows it again."));
  open("Add "+one.title+"?",parts,"Add it",async()=>{
    const answer=await send({do:"add",from,what:text||one.id,values:values()});
    if(answer&&answer.added){say("");$("tools-hand").value="";$("tools-mine").scrollIntoView({block:"nearest"});return true}
    return false;
  });
}
function begin(one,from){
  say("");
  if(from==="vetted"&&!one.needs.length){send({do:"add",from,what:one.id,values:{}});return}
  before(one,from);
}
$("tools-by-hand").addEventListener("submit",async event=>{
  event.preventDefault();say("");const text=$("tools-hand").value.trim();if(!text)return;
  let answer=null;
  try{answer=await call("POST","api/tools",{do:"add",from:"plan",what:text})}catch(error){say(error.message);return}
  before(answer.asks,"hand",text);
});
$("tools-search").addEventListener("submit",async event=>{
  event.preventDefault();const words=$("tools-words").value.trim();if(!words)return;
  say("Searching…");const answer=await send({do:"search",words});if(answer){found=answer;say("");draw()}
});
$("tools-found-close").addEventListener("click",()=>{found=null;$("tools-words").value="";draw()});
async function remove(one){
  if(await ask("Remove "+one.title+"?","KOMET cannot use it any more, in old conversations too. A key you gave it is deleted here. To end the key itself, delete it at the service.",
    [{key:"yes",label:"Remove",kind:"danger"},{key:null,label:"Cancel"}])==="yes"){say("");send({do:"remove",id:one.id})}
}
function customize(one){
  const name=el("label","field"),title=el("input");title.type="text";title.maxLength=60;title.value=one.title;title.required=true;name.append(el("span","","Name"),title);
  const parts=[name,...one.needs.map(need=>field(need,need.filled))],boxes=[],line=el("p","dim");
  const others={actions:data.used.actions,room:data.used.room};
  if(!one.on)others.actions=others.room=0;
  else if(one.state==="ready")for(const each of one.actions)if(one.use.includes(each.name)){others.actions--;others.room-=each.room}
  const count=()=>{
    const on=boxes.filter(box=>box.checked),room=others.room+on.reduce((sum,box)=>sum+Number(box.dataset.room),0),share=Math.round(100*Math.max(room/data.most.room,(others.actions+on.length)/data.most.actions));
    line.textContent=many(on.length,"action","actions")+" on. "+(one.on?"With the other default tools it takes ":"It takes ")+share+"% of what the model can keep apart."+(share>100?" That is too much: turn some off.":"");
    line.className=share>100?"warn":"dim";$("tool-go").disabled=share>100&&on.length>0;
  };
  if(one.actions.length){
    const head=el("div","row"),pick=only=>()=>{for(const box of boxes)box.checked=only&&box.dataset.changes==="";count()};
    head.append(el("h3","","What KOMET may do with it"),press("Only what reads",pick(true)),press("None",pick(false)));parts.push(head,line);
    const list=el("ul");list.id="tool-actions";
    for(const each of one.actions){
      const row=el("li"),label=el("label"),box=el("input"),words=el("span");
      box.type="checkbox";box.checked=one.use.includes(each.name);box.value=each.name;box.dataset.room=each.room;box.dataset.changes=each.changes?"1":"";box.addEventListener("change",count);boxes.push(box);
      words.append(el("b","",each.name.replace(/[_-]+/g," ").trim()));if(each.changes)words.append(el("em","warm","Can change things"));
      words.append(el("small","",each.about));label.append(box,words);row.append(label);list.append(row);
    }
    parts.push(list);
  }
  open("Customize "+one.title,parts,"Save",async()=>{
    const body={do:"change",id:one.id,title:title.value,use:boxes.filter(box=>box.checked).map(box=>box.value)},typed=values();
    if(!one.actions.length)delete body.use;
    if(Object.values(typed).some(Boolean))body.values=typed;
    const answer=await send(body);if(answer)say("Kept. It holds for new conversations.");return !!answer;
  });
  if(boxes.length)count();
}
function tools(){say("");load()}

/* ---- Update KOMET ---- */
let waits=null,updateTimer=0;
const told=words=>{$("update-note").textContent=words||""};
function notes(text){
  const out=[];let list=null;
  const plain=line=>line.replace(/\*\*|__|`/g,"").replace(/\[([^\]]+)\]\([^)]*\)/g,"$1");
  for(const raw of text.split(/\r?\n/)){
    const line=raw.trim();if(!line){list=null;continue}
    const item=/^[-*] +(.*)/.exec(line);
    if(item){if(!list){list=el("ul");out.push(list)}list.append(el("li","",plain(item[1])));continue}
    list=null;out.push(el(/^#|^\*\*.*\*\*$/.test(line)?"b":"p","",plain(line.replace(/^#+ */,""))));
  }
  return out;
}
function drawUpdate(state){
  const ready=state.may&&state.on&&state.here,release=state.release,why=$("update-why");
  why.textContent=ready?"":!state.may?"An administrator does this, at the computer KOMET runs on."
    :"This page cannot do it on this computer, because the switches' service is "+(state.on?"not running":"not turned on")+". In a terminal there: ~/Komet/app/scripts/hub/komet-hub.sh update";
  why.hidden=ready;$("update-look").disabled=!ready||!!waits;$("update-go").disabled=!ready||!!waits;
  $("update-now").textContent=release&&release.now?"You have KOMET "+release.now+".":"";
  $("update-found").hidden=!release||!release.newer;
  if(release&&release.newer){
    $("update-title").textContent="KOMET "+release.latest+" is there";$("update-notes").replaceChildren(...notes(release.notes));
    $("update-page").hidden=!web(release.page);if(web(release.page))$("update-page").href=release.page;
  }
}
async function loadUpdate(){
  clearTimeout(updateTimer);
  try{
    const state=await call("GET","api/release"),last=state.last;
    if(waits&&last&&last.id===waits.id&&!["asking","working"].includes(last.state)){
      const ended=waits;waits=null;
      if(ended.what==="go"&&last.state==="done"){told(last.text+" The page loads again…");setTimeout(()=>location.reload(),1500);return}
      if(ended.what==="go"&&last.state==="busy"){drawUpdate(state);if(await ask("Update now?",last.text+" Update all the same and cut it off?",[{key:"yes",label:"Update now",kind:"danger"},{key:null,label:"Wait"}])==="yes")askUpdate("go",true);return}
      told(last.text);
    }
    drawUpdate(state);
  }catch(error){if(!waits||waits.what!=="go"){told(error.message);waits=null;return}}  /* during an update KOMET does not answer for a while */
  if(waits){
    if(waits.what==="go")told("Updating. This can take from one minute to a quarter of an hour. KOMET stops answering for a moment and comes back by itself.");
    updateTimer=setTimeout(loadUpdate,1500);
  }
}
async function askUpdate(what,stop){
  told(what==="look"?"Looking for a newer release…":"Beginning…");
  try{waits={what,id:(await call("POST","api/release",stop?{do:what,stop:true}:{do:what})).id}}catch(error){waits=null;told(error.message);return}
  loadUpdate();
}
$("update-look").addEventListener("click",()=>askUpdate("look"));
$("update-go").addEventListener("click",async()=>{
  if(await ask("Update KOMET?","KOMET fetches the new release and starts again. Your conversations, files and settings stay. A copy of the accounts and conversations is made first, and if the new version does not start, this one comes back by itself.",
    [{key:"yes",label:"Update",kind:"go"},{key:null,label:"Not now"}])==="yes")askUpdate("go");
});
function update(){if(!waits)told("");loadUpdate().then(()=>{if(!waits&&!$("update-look").disabled)askUpdate("look")})}

/* ---- the plus beside the message box: the tools of one conversation ---- */
let choice=null,rows=[],settings=false,asks=0;  /* choice: what a new conversation will begin with, once something was changed */
const plus=$("plus"),menu=$("chat-tools");
const shut=()=>{menu.hidden=true;plus.setAttribute("aria-expanded","false")};
function drawMenu(note){
  const at=menu.contains(document.activeElement)?document.activeElement.dataset.id:null,parts=[];
  const group=(title,some)=>{if(!some.length)return;parts.push(el("h3","",title));for(const one of some){
    const row=el("button");row.type="button";row.dataset.id=one.id;row.setAttribute("role","menuitemcheckbox");row.setAttribute("aria-checked",String(one.on));
    const words=el("span");words.append(el("b","",one.title));if(one.about)words.append(el("small","",one.about));row.append(words);row.addEventListener("click",()=>flip(one));parts.push(row)}};
  group("On by default",rows.filter(one=>one.default));group("Also installed",rows.filter(one=>!one.default));
  if(!rows.length)parts.push(el("p","","KOMET's internet is off, and no tools are installed."));
  const says=el("p","warn",note||"");says.setAttribute("role","status");parts.push(says);
  if(settings){const more=press("Add or customize tools…",()=>{shut();$("settings-open").click();$("nav-tools").click()},"more");more.setAttribute("role","menuitem");parts.push(more)}
  menu.replaceChildren(...parts);
  if(at){const back=menu.querySelector('[data-id="'+CSS.escape(at)+'"]');if(back)back.focus()}
}
async function read(){
  const mine=++asks,id=hub.current(),project=hub.project(),told=await call("GET","api/chat-tools"+(id?"?conversation="+encodeURIComponent(id):project?"?project="+encodeURIComponent(project):""));
  if(mine!==asks)return false;
  rows=told.tools||[];settings=told.settings===true;if(told.none)plus.hidden=true;
  if(!id&&choice)for(const one of rows)one.on=choice.includes(one.id);
  return true;
}
let line=Promise.resolve(),flips=0;  /* two quick clicks: one after the other, and each with what the menu shows */
function flip(one){
  const id=hub.current();one.on=!one.on;const want=rows.filter(each=>each.on).map(each=>each.id),mine=++flips;drawMenu();
  if(!id){choice=want;return}
  line=line.then(async()=>{
    let note="From your next message on.",now;
    try{now=(await call("POST","api/conversations/"+encodeURIComponent(id)+"/tools",{tools:want})).tools}catch(error){note=error.message}
    if(mine!==flips||hub.current()!==id)return;
    if(now)rows=now;else try{await read()}catch(error){note=error.message}
    drawMenu(note)});
}
async function openWith(id){try{if(await read()){choice=rows.filter(one=>one.on||one.id===id).map(one=>one.id)}}catch(error){choice=null}}
plus.addEventListener("click",async()=>{
  if(!menu.hidden){shut();return}
  rows=[];try{if(!await read())return}catch(error){menu.replaceChildren(el("p","warn",error.message));menu.hidden=false;return}
  drawMenu();menu.hidden=false;plus.setAttribute("aria-expanded","true");const first=menu.querySelector("button");if(first)first.focus();
});
menu.addEventListener("keydown",event=>{
  const items=Array.from(menu.querySelectorAll("button")),at=items.indexOf(document.activeElement);
  if(event.key==="Escape"){event.preventDefault();event.stopPropagation();shut();plus.focus()}
  else if(event.key==="ArrowDown"||event.key==="ArrowUp"){event.preventDefault();const to=items[(at+(event.key==="ArrowDown"?1:-1)+items.length)%items.length];if(to)to.focus()}
});
document.addEventListener("pointerdown",event=>{if(!menu.hidden&&!menu.contains(event.target)&&!plus.contains(event.target))shut()});
return {tools,update,picked:()=>choice,begin:ids=>{choice=ids},forget:()=>{choice=null;asks++;shut()}};
};
