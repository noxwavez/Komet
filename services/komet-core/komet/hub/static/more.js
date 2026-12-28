"use strict";
/* The welcome, Settings > Advanced and Settings > Support (komet/hub/advanced.py, models.py, support.py). What may be done
   is decided by KOMET, not here. Everything is built from text nodes. */
window.KometMore=function(hub){
const $=id=>document.getElementById(id);
const {call,ask,bytes}=hub;
const el=(tag,cls,words)=>{const node=document.createElement(tag);if(cls)node.className=cls;if(words)node.textContent=words;return node};
const press=(words,does,cls,label)=>{const button=el("button",cls||"",words);button.type="button";if(label)button.setAttribute("aria-label",label);button.addEventListener("click",does);return button};
const sure=async(title,words,word,kind)=>await ask(title,words,[{key:"yes",label:word,kind:kind||"danger"},{key:null,label:"Cancel"}])==="yes";
const gone=()=>!$("settings").open||$("advanced").hidden;

/* The welcome: four cards. Closing it in any way (Skip, Done, Escape, the cross) is seen, and it does not come again. */
const cards=[...document.querySelectorAll("#welcome .card")];
let card=0,unasked=false;
function show(at){
  card=at;cards.forEach((one,index)=>{one.hidden=index!==at});
  $("welcome-at").textContent=(at+1)+" of "+cards.length;
  $("welcome-back").hidden=at===0;$("welcome-skip").hidden=at===cards.length-1;$("welcome-next").textContent=at===cards.length-1?"Done":"Next";
}
function welcome(first){unasked=first===true;show(0);if(!$("welcome").open)$("welcome").showModal();$("welcome-next").focus({preventScroll:true});$("welcome").scrollTop=0}
$("welcome-back").addEventListener("click",()=>show(card-1));
$("welcome-next").addEventListener("click",()=>{if(card<cards.length-1)show(card+1);else $("welcome").close()});
$("welcome-skip").addEventListener("click",()=>$("welcome").close());
$("welcome").addEventListener("close",()=>{if(unasked){unasked=false;call("POST","api/welcome",{}).catch(()=>{/* it comes once more at the next sign-in */})}});
$("welcome-try").addEventListener("click",event=>{const button=event.target.closest("button");if(button){$("welcome").close();hub.write(button.textContent)}});
$("welcome-again").addEventListener("click",()=>{$("settings").close();welcome(false)});

/* Support */
async function support(){
  $("support-note").textContent="";$("support-text").textContent="Looking…";$("support-copy").disabled=true;hub.health();
  try{$("support-text").textContent=(await call("GET","api/support")).text;$("support-copy").disabled=false}
  catch(error){$("support-text").textContent="";$("support-note").textContent=error.message}
}
$("support-copy").addEventListener("click",async()=>{
  const words=$("support-text").textContent;
  try{await navigator.clipboard.writeText(words);$("support-note").textContent="Copied. Nothing was sent anywhere."}
  catch(error){getSelection().selectAllChildren($("support-text"));$("support-note").textContent="The browser did not allow copying. The text is selected: press Ctrl C."}
});

/* Advanced: the models */
let data=null,timer=0,busy=false,left=[],switches=null;
const K=size=>size+"K";
const chosen=()=>data?data.models.find(one=>one.used):null;
function modelsSay(words){$("models-note").textContent=words||""}
async function act(body,words){
  busy=true;draw();modelsSay(words||"");
  try{const answer=await call("POST","api/models",body);modelsSay("");return answer}
  catch(error){modelsSay(error.message);return null}
  finally{busy=false;await models()}
}
async function models(){
  clearTimeout(timer);
  try{data=await call("GET","api/models")}
  catch(error){if(!data||!hub.changing())modelsSay(error.message)}
  draw();
  if(data&&data.download&&data.download.state==="fetching"&&!gone())timer=setTimeout(models,1500);
}
function row(one){
  const line=el("li"),words=el("div"),acts=el("div","acts"),still=busy||hub.changing()||!data.may;
  words.append(el("b","",one.name));if(one.used)words.append(el("em","","In use"));
  words.append(el("small","",[bytes(one.size),one.reads?"reads up to "+K(Math.round(one.reads/1024)):"",one.tools?"can use tools":"",one.own?"KOMET was tested with this one":""].filter(Boolean).join(", ")));
  if(one.why)words.append(el("small","warn",one.why));else if(one.slow&&!one.own)words.append(el("small","warn",one.slow));
  if(!one.used&&!one.why){const use=press("Use",()=>useModel(one),"","Use "+one.name);use.disabled=still||!hub.ready();acts.append(use)}
  if(!one.used){const go=press("Remove",()=>removeModel(one),"danger","Remove "+one.name);go.disabled=still;acts.append(go)}
  line.append(words,acts);return line;
}
async function useModel(one){
  const now=parseInt((switches&&switches.values.context)||"32",10),fits=one.sizes.filter(size=>size<=now),size=fits.length?Math.max(...fits):one.sizes[0];
  const words=(one.own?"":"KOMET was tested only with its own model. Another may work less well, or not follow its instructions. ")+(one.slow&&!one.own?one.slow+" ":"")
    +"It will read "+K(size)+" at a time. KOMET restarts, and the first answer takes longer. Your conversations go on with this model, except those that were begun with a larger reading size: KOMET says so when you write in one.";
  if(await sure("Use "+one.name+"?",words,"Use it","go"))hub.change("model",(one.own?"own":one.name)+" "+size+"k");
}
async function removeModel(one){
  const words="This deletes the model from this computer and frees about "+bytes(one.size)+", less if another model shares parts with it. Your conversations stay."
    +(one.own?" It is KOMET's own model. You can fetch it again here, which downloads "+bytes(one.size)+". Going back to an earlier version of KOMET also needs it.":" To have it again, it must be downloaded again.");
  if(!await sure("Remove "+one.name+"?",words,"Remove"))return;
  const answer=await act({do:"remove",name:one.name},"Removing "+one.name+"…");
  if(answer)modelsSay(answer.removed+" was removed.");
}
function draw(){
  if(!data)return;
  $("models").replaceChildren(...data.models.map(row));
  const own=data.models.some(one=>one.own),job=data.download,still=busy||!data.may,going=!!job&&job.state==="fetching";
  $("models-own").hidden=own||(!!job&&job.own);$("models-own-go").disabled=still||going;
  $("model-add").hidden=!data.may;$("model-name").disabled=$("model-look").disabled=still||going;
  $("models-far").hidden=data.may;
  $("download").hidden=!job||(job.state==="done"&&!job.text);
  if(job){
    const free=data.free===null?"":" "+bytes(data.free)+" are free on the disk.";
    const known=job.size>0,part=known?Math.floor(100*job.done/job.size):0;
    $("download-name").textContent=job.name;$("download-bar").hidden=!(going||job.state==="stopped")||!known;$("download-bar").max=job.size||1;$("download-bar").value=job.done;
    $("download-says").textContent=job.state==="asked"?"It is "+(known?"about "+bytes(job.size):"of a size the model server did not say")+" to download."+free
      :going?(known?bytes(job.done)+" of "+bytes(job.size)+", "+part+"%. You can go on using KOMET.":"Beginning…"):job.text;
    $("download-warn").textContent=job.state==="asked"?(job.own?"":(job.slow?job.slow+" ":"")+"KOMET was tested only with its own model. Whether this one can use tools is known once it is here. One that cannot is refused, because KOMET works with tools."):"";
    const acts=[],does=(words,body,cls)=>{const button=press(words,()=>act(body),cls);button.disabled=still;acts.push(button)};
    if(job.state==="asked"){does("Download",{do:"fetch"},"go");does("Not now",{do:"forget"})}
    if(going)does("Cancel",{do:"cancel"});
    if(job.state==="stopped"||job.state==="failed"){does(job.state==="stopped"?"Continue":"Try again",{do:"fetch"},"go");does("Leave it",{do:"forget"})}
    if(job.state==="done")does("OK",{do:"forget"});
    $("download-acts").replaceChildren(...acts);
  }
  const now=chosen();
  for(const option of $("sw-context").options)option.disabled=!!now&&now.sizes.length>0&&!now.sizes.includes(parseInt(option.value,10));
}
async function look(name){if(name&&await act({do:"look",name},"Asking how large it is…"))$("model-name").value=""}
$("model-add").addEventListener("submit",event=>{event.preventDefault();look($("model-name").value.trim())});
$("models-own-go").addEventListener("click",()=>look(data.own));

/* Advanced: the rest */
async function tuned(change){
  try{
    const answer=await call(change?"PUT":"GET","api/advanced",change);
    for(const control of document.querySelectorAll("#advanced [data-tune]"))control.value=String(answer.values[control.dataset.tune]);
    if(change)$("advanced-note").textContent="Kept. It holds for conversations begun from now on.";
  }catch(error){$("advanced-note").textContent=error.message}
}
for(const control of document.querySelectorAll("#advanced [data-tune]"))
  control.addEventListener("change",()=>tuned({[control.dataset.tune]:control.dataset.tune==="steps"?Number(control.value):control.value}));
$("advanced-reset").addEventListener("click",async()=>{
  const now=chosen(),most=now&&now.sizes.length?Math.min(128,Math.max(...now.sizes))+"k":"128k",want=[["context",most],["loaded","always"]].filter(([word,value])=>switches&&switches.values[word]!==value);
  if(!await sure("Back to the defaults?",(want.length?"KOMET restarts, once for each setting that changes that way. ":"")+"The model stays the one you chose, and no model is removed.","Back to the defaults","go"))return;
  await tuned({});$("advanced-note").textContent="The defaults are back.";
  left=hub.ready()?want:[];next();
});
function next(){if(left.length&&!hub.changing()){const [word,value]=left.shift();hub.change(word,value)}}
/* hub.js says how the switches stand after every look; `ended`: a change has just ended, and how. */
function switched(state,ended){
  switches=state;draw();
  if(!ended)return;
  if(ended!=="done")left=[];
  models();next();
}
function advanced(){$("advanced-note").textContent="";modelsSay("");left=[];models();tuned()}

/* Folders in this computer's file manager. A web page cannot open one: KOMET's own window can, and is asked for it with a
   fixed word, or with the folder name the hub gave, never a path. In a browser on this computer the path is shown with a
   button that copies it. Another device is told neither. */
let where={window:false,home:"",outputs:"",remote:false},toldOf="";
const rows={home:["home-path","home-note","home-open"],outputs:["outputs-path","outputs-note","outputs-open"]};
const askFor=(what,query)=>fetch("window/"+what+"?"+query,{method:"POST"}).catch(()=>{/* the window stops the request on purpose and answers with an event */});
function folders(told){
  if(where.window&&!told.window)delete told.home;  /* what the window says of its own folders holds */
  where={...where,...told};
  if(!where.window){const path=where.home,back=/^[A-Za-z]:\\/.test(path)?"\\":"/";where.outputs=path?path+back+"Outputs":""}
  for(const [what,[path,note,button]] of Object.entries(rows)){
    $(path).textContent=where[what]||(where.remote?"The folder is on the computer KOMET runs on. Its place is shown only there.":"The place of the folder is not known here.");
    $(note).textContent="";$(button).hidden=!where[what];$(button).textContent=where.window?"Open folder":"Copy path";
  }
}
for(const [what,[,note,button]] of Object.entries(rows))$(button).addEventListener("click",async()=>{
  if(where.window){$(note).textContent="";askFor("folder","of="+what);return}
  try{await navigator.clipboard.writeText(where[what]);$(note).textContent="Copied. Paste it into your file manager's address line."}
  catch(error){$(note).textContent="The browser did not allow copying. Select the path and copy it."}
});
$("files-folder").addEventListener("click",()=>{const name=hub.folderHere();if(name)askFor("folder","into="+encodeURIComponent(name))});
/* Work, Files: whether the conversation's folder is there yet is asked of the window; until it says so there is no button. */
function saved(name){if(name!==toldOf)$("files-folder").hidden=true;toldOf=name;if(name)askFor("has","into="+encodeURIComponent(name))}
function showed(detail){
  if(detail.showed==="has"){if(detail.name===hub.folderHere())$("files-folder").hidden=detail.there!==true;return}
  const line=typeof detail.why==="string"?detail.why:"";
  if(rows[detail.showed])$(rows[detail.showed][1]).textContent=line;
  else if(line){$("files-did").textContent=line;$("files-did").hidden=false}
}
return {welcome,support,advanced,switched,folders,saved,showed};
};
