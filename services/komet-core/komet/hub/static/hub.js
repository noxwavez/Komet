"use strict";
(function(){
const $=id=>document.getElementById(id);
const signin=$("signin"),app=$("app"),main=$("main"),transcript=$("transcript"),terminal=$("terminal"),note=$("note");
const nowState=$("now-state"),nowDetail=$("now-detail"),stop=$("stop"),list=$("list"),text=$("text"),send=$("send");
let current=null,next=0,working=false,timer=null,busy=false,mood="idle",reading=0;
let fresh=false;
let chosen=[],filesAt=0,project="",projects=[],shown=null;
const owners=new Map();  /* each listed conversation's project, "" for none: its files are the project's then */
/* What the person chose in Settings (komet/hub/settings.py keeps it for the account; the page keeps nothing itself). */
let prefs={theme:"dark",text:"normal",motion:"full",work:"auto",steps:"folded",thoughts:true,dictate:true,recheck:true,enter:"send",project:"",accent:"theme",font:"sans",width:"normal",spacing:"normal",bubble:"round",orb:"sphere",terminal:"theme",code:"folded",length:"normal",tone:"normal",called:"",greeting:"",about:""};
let steps=null,stepCount=0,lastStep=null,workShut=false;
const MAX_FILE=50*1024*1024;

async function call(method,path,body,signal){
  const init={method,signal,headers:{},credentials:"same-origin",cache:"no-store"};
  if(body!==undefined){init.headers["content-type"]="application/json";init.body=JSON.stringify(body)}
  const response=await fetch(path,init);
  let data={};
  try{data=await response.json()}catch(error){data={}}
  if(response.status===401&&path!=="api/login"){showSignin();throw new Error("Sign in to KOMET.")}
  if(!response.ok){const failure=new Error(typeof data.error==="string"?data.error:"KOMET could not do that.");failure.data=data;throw failure}
  return data;
}
function showSignin(){rowMenu(null);document.dispatchEvent(new Event("komet-signed-out"));for(const box of document.querySelectorAll("dialog[open]"))box.close();app.hidden=true;signin.hidden=false;clearTimeout(timer);if(recorder)recorder.stop();$("name").focus()}
function say(message){note.textContent=message||""}
let lastMine=null,lastAnswer=null,offered=[],offeredFor="",editing=null;  /* Try again and Edit: see forkBefore */
function add(parent,cls,value){const node=document.createElement("div");node.className=cls;node.textContent=value;parent.appendChild(node);return node}
/* An answer's text with fenced code, inline code and bold shown as such. Built from text nodes only: nothing in an answer is ever markup. */
function inline(parent,value){
  const pattern=/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;let at=0,hit;
  while((hit=pattern.exec(value))){
    if(hit.index>at)parent.appendChild(document.createTextNode(value.slice(at,hit.index)));
    const code=hit[0][0]==="`",node=document.createElement(code?"code":"strong");
    node.textContent=code?hit[0].slice(1,-1):hit[0].slice(2,-2);parent.appendChild(node);at=hit.index+hit[0].length;
  }
  if(at<value.length)parent.appendChild(document.createTextNode(value.slice(at)));
}
function rich(parent,value){
  const parts=value.split(/^```[^\n]*\n?/m);
  parts.forEach((part,index)=>{
    if(index%2===1){const pre=document.createElement("pre"),code=document.createElement("code");code.textContent=part.replace(/\n$/,"");pre.appendChild(code);parent.appendChild(pre)}
    else blocks(parent,part);
  });
}
/* Headings, lists, tables and paragraphs of an answer, as elements made here; what the answer says goes in as text. */
function blocks(parent,value){
  const lines=value.split("\n"),row=/^\s*\|.*\|\s*$/;let para=[],list=null,kind="",hit;
  const flush=()=>{if(para.length){const p=document.createElement("p");inline(p,para.join("\n"));parent.appendChild(p);para=[]}};
  const cells=line=>line.trim().replace(/^\||\|$/g,"").split("|").map(cell=>cell.trim());
  for(let i=0;i<lines.length;i++){
    const line=lines[i];
    if(!line.trim()){flush();list=null;continue}
    if((hit=/^(#{1,4})\s+(.*)$/.exec(line))){flush();list=null;const head=document.createElement("h"+Math.min(5,hit[1].length+2));inline(head,hit[2]);parent.appendChild(head);continue}
    if(/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)){flush();list=null;parent.appendChild(document.createElement("hr"));continue}
    /* A picture of this conversation's own folder, named on a line of its own: shown. Any other address stays the text it is. */
    if(current&&(hit=/^\s*!\[([^\]\n]*)\]\(([^()\s:?#\\]+\.(?:png|jpe?g|gif|webp))\)\s*$/i.exec(line))&&!hit[2].startsWith("/")&&!hit[2].split("/").includes("..")){
      flush();list=null;
      const id=current,path=hit[2],words=hit[1],picture=document.createElement("img");picture.className="shown";picture.alt=words||path;picture.loading="lazy";
      picture.addEventListener("error",()=>{const gone=document.createElement("p");gone.className="dim";gone.textContent="(picture "+path+": not in this conversation's files)";picture.replaceWith(gone)});
      picture.addEventListener("click",()=>preview(id,{path,look:"picture"},false));
      picture.src=fileAddress(id,path,"view");parent.appendChild(picture);continue;
    }
    /* A picture on the web is not fetched by this page: its words and its site are said instead of a long address. */
    if((hit=/^\s*!\[([^\]\n]*)\]\(https?:\/\/([^\s\/)]+)\S*\)\s*$/i.exec(line))){flush();list=null;add(parent,"dim","(picture on the web: "+(hit[1]?hit[1]+", ":"")+hit[2]+")");continue}
    if(row.test(line)&&i+1<lines.length&&/^[\s:|-]+$/.test(lines[i+1])&&lines[i+1].includes("-")&&lines[i+1].includes("|")){
      flush();list=null;
      const table=document.createElement("table"),top=table.createTHead().insertRow(),body=table.createTBody();
      for(const cell of cells(line)){const th=document.createElement("th");inline(th,cell);top.appendChild(th)}
      for(i+=2;i<lines.length&&row.test(lines[i]);i++){const tr=body.insertRow();for(const cell of cells(lines[i]))inline(tr.insertCell(),cell)}
      i--;parent.appendChild(table);continue;
    }
    if((hit=/^\s*([-*\u2022]|\d{1,3}[.)])\s+(.*)$/.exec(line))){
      flush();const wanted=/\d/.test(hit[1])?"ol":"ul";
      if(!list||kind!==wanted){list=document.createElement(wanted);kind=wanted;parent.appendChild(list)}
      const item=document.createElement("li");if(wanted==="ol")item.value=parseInt(hit[1],10);inline(item,hit[2]);list.appendChild(item);continue;
    }
    if(list&&list.lastChild&&/^\s{2,}\S/.test(line)){list.lastChild.appendChild(document.createTextNode("\n"));inline(list.lastChild,line.trim());continue}
    list=null;para.push(line);
  }
  flush();
}
/* Files. KOMET's files are links to downloads; the person's files go into the conversation's folder before the message. */
function chips(){
  const box=$("attached");box.textContent="";
  chosen.forEach((file,index)=>{
    const item=document.createElement("li"),drop=document.createElement("button");
    item.appendChild(document.createTextNode(file.name+" · "+bytes(file.size)));
    drop.type="button";drop.textContent="×";drop.setAttribute("aria-label","Do not send "+file.name);
    drop.addEventListener("click",()=>{chosen.splice(index,1);chips()});item.appendChild(drop);box.appendChild(item);
  });
}
function choose(files){
  for(const file of files){
    if(file.size>MAX_FILE){say(file.name+" is larger than 50 MB.");continue}
    if(!chosen.some(have=>have.name===file.name))chosen.push(file);
  }
  chips();
}
/* A question with a few answers, in a small window of its own: the answer's key, or null when it is closed without one.
   The words are put in as text. The last answer is the one that changes nothing, and it has the focus. */
function ask(title,words,answers){
  const box=$("ask"),row=$("ask-acts");
  if(box.open)return Promise.resolve(null);
  $("ask-title").textContent=title;$("ask-text").textContent=words;row.textContent="";
  return new Promise(done=>{
    let given=null;
    for(const answer of answers){
      const button=document.createElement("button");button.type="button";button.textContent=answer.label;if(answer.kind)button.className=answer.kind;
      button.addEventListener("click",()=>{given=answer.key;box.close()});row.appendChild(button);
    }
    box.addEventListener("close",()=>done(given),{once:true});
    box.showModal();row.lastChild.focus();
  });
}
function ofProject(id){return id.startsWith("p:")||!!owners.get(id)}
/* Puts a file in: the name it has there, or null when the person chose to leave it out. The first try only asks
   (`taken=ask`): when the name is taken the hub writes nothing and the person says what should happen. */
async function upload(id,file,taken){
  const response=await fetch(filesBase(id)+"/files?name="+encodeURIComponent(file.name)+"&taken="+(taken||"ask"),
    {method:"POST",headers:{"content-type":"application/octet-stream"},credentials:"same-origin",cache:"no-store",body:file});
  let data={};try{data=await response.json()}catch(error){data={}}
  if(response.status===409&&data.taken===true&&!taken){
    const dot=file.name.lastIndexOf("."),like=dot>0?file.name.slice(0,dot)+" (2)"+file.name.slice(dot):file.name+" (2)";
    const what=await ask(file.name+" is already there",(ofProject(id)?"This project's files":"This conversation's files")+" already have a file named "+file.name+". Replace it with the new one, or keep both? Kept beside it, the new one gets another name, like "+like+".",
      [{key:"replace",label:"Replace",kind:"danger"},{key:"both",label:"Keep both",kind:"go"},{key:null,label:"Cancel"}]);
    return what?upload(id,file,what):null;
  }
  if(!response.ok)throw new Error(file.name+": "+(typeof data.error==="string"?data.error:"KOMET could not take that file."));
  return typeof data.name==="string"?data.name:file.name;
}
/* Removing a file, after a plain question that names it. KOMET's kept copies are not changed by this. */
async function removeFile(id,path,hint){
  const where=ofProject(id)?"this project's files, for all of its conversations":"this conversation's files";
  const sure=await ask("Remove "+fileName(path)+"?",path+" will be deleted from "+where+". A kept copy that has it can still be restored.",
    [{key:"remove",label:"Remove",kind:"danger"},{key:null,label:"Cancel"}]);
  if(sure!=="remove")return;
  try{await call("DELETE",filesBase(id)+"/files?path="+encodeURIComponent(path));hint.textContent="Removed "+path+".";hint.classList.remove("bad")}
  catch(error){hint.textContent=path+": "+error.message;hint.classList.add("bad")}
  hint.hidden=false;
  if(id===filesOf())loadFiles();
}
/* Whose files: a conversation's by its id, or a project's own ("p:" and its id), which has files before it has a conversation. */
function filesBase(id){return id.startsWith("p:")?"api/projects/"+encodeURIComponent(id.slice(2)):"api/conversations/"+encodeURIComponent(id)}
function fileAddress(id,path,what){return filesBase(id)+"/files/"+what+"?path="+encodeURIComponent(path)}
/* Opening a file. In KOMET's window (desktop/komet_window.py) the window says so with an event, and Open is then a
   download whose address names the folder the hub chose for this conversation (`into`): the window saves the file
   there, under Outputs on this computer, and starts the program for it. In a browser Open is a plain download.
   The window tells the page what it did with words in an event; they are put on the screen as text. The page asks
   the window to open a saved file again or to show its folder with a token the window gave for that file, never a path. */
let inWindow=false,outputs="",slash="/",kinds=[],place={id:null,folder:"",paths:[]},queue=null,hoping=null,toldAt=null;
const answers=new WeakMap();  /* each answer in the conversation and its words, to find the files it names (offer) */
function fileName(path){return path.split("/").pop()}
function ending(path){const name=fileName(path),dot=name.lastIndexOf(".");return dot>0?name.slice(dot+1).toLowerCase():""}
/* In the window, whether Open starts a program for this file: the window says which kinds it starts (documents, tables,
   slides, PDFs, texts, still pictures). Anything else is saved and its folder shown, and the button says that. */
function started(path){const name=fileName(path),dot=name.lastIndexOf(".");return !inWindow||(dot>0&&kinds.includes(name.slice(dot+1).toLowerCase()))}
function openAddress(id,path,open,what){
  const folder=inWindow&&place.id===id?place.folder:"";
  return fileAddress(id,path,what||"content")+(folder?"&into="+encodeURIComponent(folder)+(open?"&open=1":""):"");
}
function act(label,address,path,primary,under){
  const link=document.createElement("a");link.className=primary?"act open":"act";link.textContent=label;link.href=address;
  link.setAttribute("download",fileName(path));
  link.addEventListener("click",()=>pressed(fileName(path),under));
  return link;
}
/* A press on Open or Download. In a browser the file goes to its downloads, and the page says so. In the window the
   press is answered by the window ("fetching", then what became of the file); when nothing comes, the hub refused
   the download, which it does when the list here was out of date: the list is read again and the person told. */
function pressed(name,under){
  toldAt=under||null;  /* a press under an answer is answered there too: the Files panel may be shut */
  if(!inWindow){told({said:"Downloading "+name+". Open it from your browser's downloads."});return}
  clearTimeout(hoping);
  hoping=setTimeout(()=>{hoping=null;told({failed:name,kind:"fetch",why:"The list of files here was out of date and has been read again. Try once more."});loadFiles()},6000);
}
function askWindow(what,token){fetch("window/"+what+"?saved="+encodeURIComponent(token),{method:"POST"}).catch(()=>{})}
/* What the window, or a download in a browser, has to say about a file: in the Files panel, and in the preview when it is open. */
function told(detail){
  let line="",path="",after="",bad=false;
  if(typeof detail.said==="string")line=detail.said;
  else if(typeof detail.fetching==="string")line="Fetching "+detail.fetching+"...";
  else if(typeof detail.failed==="string"){bad=true;line="KOMET could not "+(detail.kind==="open"?"open ":detail.kind==="fetch"?"fetch ":"save ")+detail.failed+". "+(typeof detail.why==="string"?detail.why:"")}
  else if(typeof detail.saved==="string"){
    path=String(detail.folder||"");
    line=detail.count?"Saved "+detail.count+(detail.count===1?" file to":" files to"):detail.opened?"Opened "+detail.saved+". It is saved in":detail.how==="same"?detail.saved+" is already in":"Saved "+detail.saved+" to";
    if(detail.how==="beside")after="The file that was there had been changed, so this copy has a name of its own.";
    else if(detail.asked&&!detail.starts)after="Its folder was opened: KOMET does not start this kind of file.";
    else if(detail.asked&&!detail.opened)after="This computer has no program set for this kind of file.";
  }else return;
  for(const box of [$("files-saved"),$("preview-saved")].concat(toldAt&&toldAt.isConnected?[toldAt]:[])){
    box.textContent="";box.hidden=false;box.className=bad?"saved failed":"saved";
    box.appendChild(document.createTextNode(line+(path?" ":"")));
    if(path){const where=document.createElement("span");where.className="path";where.textContent=path;box.appendChild(where)}
    if(after){const more=document.createElement("div");more.textContent=after;box.appendChild(more)}
    if(typeof detail.token==="string"){
      const row=document.createElement("div");row.className="does";
      if(detail.starts&&!detail.count){const open=document.createElement("button");open.type="button";open.className="act open";open.textContent=detail.opened?"Open again":"Open";
        open.addEventListener("click",()=>askWindow("open",detail.token));row.appendChild(open)}
      const show=document.createElement("button");show.type="button";show.className="act";show.textContent="Show in folder";
      show.addEventListener("click",()=>askWindow("show",detail.token));row.appendChild(show);box.appendChild(row);
    }
  }
}
/* "Save all there": one file after another, each when the window has said what became of the one before. */
function saveNext(detail){
  if(!queue)return false;
  clearTimeout(queue.timer);
  if(detail&&typeof detail.saved==="string"){queue.done+=1;queue.last=detail}
  if(detail&&typeof detail.failed==="string")queue.failed.push(detail.failed);
  const path=queue.paths.shift();
  if(path===undefined){
    const end=queue;queue=null;$("files-all").disabled=false;
    if(end.failed.length)told({failed:end.failed.join(", "),why:end.done?"The other "+end.done+(end.done===1?" file was":" files were")+" saved.":""});
    else if(end.last)told({saved:end.last.saved,folder:end.folder,token:end.last.token,count:end.done});
    return true;
  }
  queue.timer=setTimeout(()=>saveNext({failed:path}),8000);  /* stopped when the window says it is fetching it */
  const link=document.createElement("a");link.href=openAddress(queue.id,path,false);link.setAttribute("download",fileName(path));link.click();
  return true;
}
document.addEventListener("komet-window",event=>{
  let detail=null;
  try{detail=JSON.parse(event.detail)}catch(error){return}
  if(!detail||typeof detail!=="object")return;
  if(detail.window===true){
    inWindow=true;outputs=typeof detail.outputs==="string"?detail.outputs:"";slash=detail.sep==="\\"?"\\":"/";
    kinds=Array.isArray(detail.starts)?detail.starts.filter(kind=>typeof kind==="string"):[];
    more.folders({window:true,home:typeof detail.home==="string"?detail.home:"",outputs});
    loadFiles();if(looking&&$("preview").open)$("preview-open").href=openAddress(looking.id,looking.file.path,true);
    return;
  }
  if(typeof detail.showed==="string"){more.showed(detail);return}
  if(typeof detail.saved==="string")more.saved(place.folder);
  if(typeof detail.fetching==="string"||typeof detail.saved==="string"||typeof detail.failed==="string"){clearTimeout(hoping);hoping=null}
  if(detail.kind==="fetch")loadFiles();  /* the hub refused: the folder's name here was out of date */
  if(queue&&typeof detail.fetching==="string"){clearTimeout(queue.timer);return}
  if(queue&&(typeof detail.saved==="string"||typeof detail.failed==="string")){saveNext(detail);return}
  told(detail);
});
/* Looking at a file. A picture is an image element; a text is put in as text; a web page is text until the person asks for
   it as a page, and then it is a frame without an origin whose own policy lets it load nothing (komet/hub/preview.py). */
let looking=null;
async function preview(id,file,asPage){
  const body=$("preview-body"),hint=$("preview-note"),toggle=$("preview-page"),address=fileAddress(id,file.path,"view");
  looking={id,file,asPage:asPage===true};
  $("preview-title").textContent=file.path;hint.textContent="";body.textContent="";
  $("preview-save").href=fileAddress(id,file.path,"content");$("preview-save").setAttribute("download",fileName(file.path));
  $("preview-open").href=openAddress(id,file.path,true);$("preview-open").setAttribute("download",fileName(file.path));
  $("preview-open").textContent=started(file.path)?"Open":"Show in folder";
  $("preview-saved").hidden=true;$("preview-pdf").hidden=file.look!=="document"||ending(file.path)==="pdf";
  toggle.hidden=file.look!=="page";toggle.textContent=asPage?"Show as text":"Show as page";
  if(!$("preview").open)$("preview").showModal();
  if(file.look==="picture"){
    const picture=document.createElement("img");picture.alt=file.path;
    picture.addEventListener("error",()=>{hint.textContent="KOMET could not show that picture. Open it instead."});
    picture.src=address;body.appendChild(picture);return;
  }
  if(asPage){
    const frame=document.createElement("iframe");frame.setAttribute("sandbox","allow-scripts");frame.title=file.path;
    frame.src=address+"&page=1";body.appendChild(frame);
    hint.textContent="Shown in a closed box: the page cannot reach KOMET, your files or the internet.";return;
  }
  const mine=looking;
  if(file.look==="document"){sheets(id,file,mine);return}
  try{
    const data=await call("GET",address);
    if(looking!==mine)return;
    const lines=document.createElement("pre");lines.textContent=data.text;body.appendChild(lines);
    if(data.cut)hint.textContent="Only the beginning is shown. Open the file for all of it.";
  }catch(error){if(looking===mine)hint.textContent=error.message}
}
/* "Save as PDF": the whole document, made in the engine when it is asked for. The hub makes it first and answers with its name, or
   in words with why there is none; only then is it downloaded, as any other file is, so the press is not waited on in silence. */
async function savePdf(){
  if(!looking)return;
  const {id,file}=looking,button=$("preview-pdf");
  button.disabled=true;told({said:"Making a PDF of "+fileName(file.path)+"..."});
  try{
    const data=await call("GET",fileAddress(id,file.path,"pdf/ready"));
    const link=document.createElement("a");link.href=openAddress(id,file.path,false,"pdf")+"&stamp="+encodeURIComponent(data.stamp);
    link.setAttribute("download",data.name);link.click();pressed(data.name);
  }catch(error){told({failed:fileName(file.path)+" as a PDF",why:error.message})}
  button.disabled=false;
}
/* A document: its first pages as pictures, one under another, as the hub had them laid out in the engine, and under them
   the text it holds, as before. The two are asked for at once and each fills its own place, so the text does not wait
   for the pages. A document that is not laid out (macros, too large, too slow) says why where the pages would be. The older
   formats (WORDED) have no text but what their pages say: theirs is asked for when the pages are there. */
const WORDED=["doc","xls","ppt","rtf"];
async function sheets(id,file,mine){
  const box=document.createElement("div"),pages=document.createElement("div"),lines=document.createElement("pre"),hint=$("preview-note");
  box.className="sheets";pages.className="sheet-list";
  const wait=document.createElement("p");wait.textContent="Laying out the pages...";pages.appendChild(wait);
  box.appendChild(pages);box.appendChild(lines);$("preview-body").appendChild(box);
  const worded=WORDED.includes(ending(file.path)),pdf=ending(file.path)==="pdf";
  let shown=0,count=0,more=false,cut=false,unlaid="",unread="",read=false;
  /* What is said depends on both answers: the pages' own line says why there are none and, only when the text did come,
     that it is below; the note under the preview says what is shown. One reason both gave is said once. */
  const say=()=>{if(looking!==mine)return;
    if(unlaid)wait.textContent=unread===unlaid?"":unlaid+(read?" Its text is below.":"");
    wait.hidden=!wait.textContent;
    if(shown)hint.textContent=(more?"The first "+shown+(count?" of "+count:"")+" pages"+(pdf?"":" as LibreOffice lays them out"):pdf?"The whole document":"The document as LibreOffice lays it out")+
      (read?(more?(worded?", and their text under them.":", and the document's text under them."):", and its text under it."):".")+(more||cut?" Open it for all of it.":"");
    else if(unread)hint.textContent=unread;
    else if(read)hint.textContent=cut?"The beginning of the document's text. Open it for all of it and for its layout.":"The document's text. Open it for its layout."};
  const fetched=()=>call("GET",fileAddress(id,file.path,"view")).then(data=>{if(looking!==mine)return;lines.textContent=data.text;cut=data.cut===true;read=true},
    error=>{unread=error.message});
  let text=worded?null:fetched();
  try{
    const data=await call("GET",fileAddress(id,file.path,"pages"));
    if(looking!==mine)return;
    for(let number=1;number<=data.pages;number+=1){
      const picture=document.createElement("img");picture.alt="Page "+number+" of "+fileName(file.path);
      picture.src=fileAddress(id,file.path,"page")+"&number="+number+"&stamp="+encodeURIComponent(data.stamp);pages.appendChild(picture);
    }
    wait.textContent="";shown=data.pages;more=data.more===true;count=typeof data.count==="number"?data.count:0;if(worded)text=fetched();
  }catch(error){unlaid=error.message}
  say();await text;say();
}
/* Whose folder the Files panel shows: the open conversation's; with none open and a project chosen, the project's own. */
function filesOf(){return current||(project?"p:"+project:null)}
async function loadFiles(){
  const id=filesOf(),mine=++filesAt,box=$("files"),hint=$("files-note"),where=$("files-where");
  if(!id){box.textContent="";$("tab-files").textContent="Files";hint.hidden=false;where.hidden=true;$("files-saved").hidden=true;$("files-did").hidden=true;$("files-title").textContent=project?"Project files":"Files";hint.textContent=project?"Files KOMET makes in this project appear here.":"Files KOMET makes in this conversation appear here.";$("copies").hidden=true;return}
  try{
    const data=await call("GET",filesBase(id)+"/files");
    if(mine!==filesAt||id!==filesOf())return;
    if(!current)homeFiles(id,data);
    if(!current)$("files-title").textContent="Project files";
    if(place.id!==id){$("files-saved").hidden=true;$("files-did").hidden=true}
    place={id,folder:typeof data.folder==="string"?data.folder:"",paths:[]};
    box.textContent="";
    for(const file of data.files||[]){
      /* Each file: its name and size, and under them what can be done with it. The name does the first of those:
         it shows a picture, a text or a page here, and opens anything else. */
      const item=document.createElement("li"),size=document.createElement("span"),acts=document.createElement("div");
      if(file.look){
        const button=document.createElement("button");button.type="button";button.className="look";button.textContent=file.path;
        button.addEventListener("click",()=>preview(id,file));item.appendChild(button);
      }else{
        const name=document.createElement("span");name.className="name";name.textContent=file.path;item.appendChild(name);
      }
      size.className="size";size.textContent=bytes(file.size);item.appendChild(size);
      acts.className="acts";acts.appendChild(act(started(file.path)?"Open":"Show in folder",openAddress(id,file.path,true),file.path,true));
      if(file.look){const look=document.createElement("button");look.type="button";look.className="act";look.textContent="Preview";
        look.addEventListener("click",()=>preview(id,file));acts.appendChild(look)}
      acts.appendChild(act("Download",fileAddress(id,file.path,"content"),file.path,false));
      const drop=document.createElement("button");drop.type="button";drop.className="act drop";drop.textContent="Remove";drop.setAttribute("aria-label","Remove "+file.path);
      drop.addEventListener("click",()=>removeFile(id,file.path,$("files-did")));acts.appendChild(drop);
      item.appendChild(acts);if(data.life&&data.life!=="keep")item.appendChild(goesRow(id,file));box.appendChild(item);
    }
    const count=(data.files||[]).length;
    $("tab-files").textContent=count?"Files ("+count+(data.more?"+":"")+")":"Files";
    hint.hidden=count>0&&!data.more;
    hint.textContent=data.more?"Only the first "+count+" files are listed.":ofProject(id)?"Files KOMET makes in this project appear here.":"Files KOMET makes in this conversation appear here.";
    /* Where Open puts a file, said plainly: a folder on this computer in the window, the browser's downloads otherwise. */
    where.hidden=!count;$("files-all").hidden=!(inWindow&&place.folder&&count);
    more.saved(inWindow&&count?place.folder:"");
    const shared=ofProject(id);  /* a conversation of a project shows the project's files, and they go when the project does */
    $("files-where-text").textContent=inWindow&&place.folder?"KOMET works on these files inside its engine. Open saves a file in "+outputs+slash+place.folder+" on this computer and opens it; only files you opened or saved are there. Download saves it in your Downloads folder. "+(shared?"The copies stay there when the project is deleted.":"The copies stay there when the conversation is deleted.")
      :"Open and Download save a file with your browser's downloads. In KOMET's window, Open saves it in a folder for this "+(shared?"project":"conversation")+" on this computer and opens it.";
    place.gone=data.gone||[];
    place.paths=(data.files||[]).map(file=>file.path);
    offer();
    const kept=current||shown;  /* kept copies are read through a conversation: a project's through its newest */
    if(kept)loadCopies(kept,mine,id);else $("copies").hidden=true;
  }catch(error){/* the list stays as it was; the next reading tries again */}
}
/* Where an answer first names a file (-1 when it does not): its path as Files lists it, or its name alone when that is
   one file's only and has an ending (a file called "notes" is also a word). A name inside a longer name (data.py in
   metadata.py) is not it. */
function names(words,path,among){
  const edge=/[A-Za-z0-9_]/,name=fileName(path),dot=name.lastIndexOf(".");
  const tries=[path];
  if(name!==path&&dot>0&&(among||place.paths).filter(other=>fileName(other)===name).length===1)tries.push(name);
  else if(name===path&&dot<=0)return -1;
  let first=-1;
  for(const wanted of tries){
    for(let at=words.indexOf(wanted);at>=0;at=words.indexOf(wanted,at+1)){
      const before=words[at-1]||"",after=words[at+wanted.length]||"";
      if(!edge.test(before)&&before!=="/"&&!edge.test(after)){if(first<0||at<first)first=at;break}
    }
  }
  return first;
}
/* Under an answer that names files of this conversation: an Open for each, in the order it names them (three at
   most, then a way to the list). One press opens the document without the Files panel. Only files that are there
   now are offered, and the same press as in the panel does it, so nothing here can open anything the panel cannot. */
function offer(){
  if(!current||place.id!==current)return;
  for(const box of transcript.querySelectorAll(".msg.assistant")){
    const words=answers.get(box);
    if(typeof words!=="string")continue;
    const found=place.paths.map(path=>[names(words,path),path]).filter(pair=>pair[0]>=0).sort((a,b)=>a[0]-b[0]).map(pair=>pair[1]);
    const lost=(place.gone||[]).filter(one=>names(words,one.path,place.paths.concat(one.path))>=0).slice(0,3),key=JSON.stringify([found,lost,inWindow,place.folder,kinds]);
    let row=box.querySelector(".made");
    if(row&&row.dataset.key===key)continue;
    if(row)row.remove();
    const said=box.querySelector(".saved");
    if(!found.length&&said)said.remove();
    if(!found.length&&!lost.length)continue;
    row=document.createElement("div");row.className="made";row.dataset.key=key;
    const under=said||document.createElement("div");
    if(!said){under.className="saved";under.hidden=true}
    for(const path of found.slice(0,3))row.appendChild(act(started(path)?"Open "+fileName(path):"Show "+fileName(path)+" in folder",openAddress(current,path,true),path,path===found[0],under));
    if(found.length>3){
      const more=document.createElement("button");more.type="button";more.className="act";more.textContent="All "+found.length+" files";
      more.addEventListener("click",()=>{showWork(true);tab("files")});row.appendChild(more);
    }
    for(const one of lost){const went=document.createElement("span");went.className="went";went.textContent=goneWords(one);row.appendChild(went)}
    const last=box.querySelector(".acts");
    if(!found.length){box.insertBefore(row,last);continue}
    box.insertBefore(row,last);if(!said)box.insertBefore(under,last);
  }
}
/* How long files stay (komet/hub/lifetime.py): what Files says beside a file, what an answer says of one that is gone,
   and the part of Settings where the person chooses. The hub counts and deletes; the page asks and says. */
const LIFE_WORDS={"48h":"48 hours","7d":"7 days","30d":"30 days"};
function goneWords(one){
  return fileName(one.path)+" is gone: "+(one.why==="flush"?"it was flushed.":one.why==="person"?"it was removed.":"its "+(LIFE_WORDS[one.why]||"time")+" were up.");
}
function wait(seconds){const h=seconds/3600;return h>=48?Math.round(h/24)+" days":h>=1?Math.round(h)+" h":Math.max(1,Math.round(seconds/60))+" min"}
function goesRow(id,file){
  const row=document.createElement("div"),words=document.createElement("span"),keep=document.createElement("button");
  row.className="goes";words.textContent=file.kept?"Kept: it is not deleted by itself":typeof file.goes==="number"?"Goes in "+wait(file.goes):"";
  if(!file.kept&&file.goes<6*3600)row.classList.add("soon");
  keep.type="button";keep.className="act";keep.textContent=file.kept?"Do not keep":"Keep";keep.setAttribute("aria-label",(file.kept?"Do not keep ":"Keep ")+file.path);
  keep.addEventListener("click",async()=>{
    keep.disabled=true;
    try{await call("PUT","api/conversations/"+encodeURIComponent(id)+"/files/keep",{path:file.path,keep:!file.kept});loadFiles()}
    catch(error){keep.disabled=false;$("files-did").hidden=false;$("files-did").textContent=error.message}
  });
  row.appendChild(words);row.appendChild(keep);return row;
}
let life=null;
function many(count,one,more){return count+" "+(count===1?one:more)}
async function loadLife(){
  try{life=await call("GET","api/files")}
  catch(error){life=null;$("life").disabled=$("flush").disabled=true;$("life-now").textContent=error.message;return}
  $("life").value=life.life;$("life").disabled=false;$("flush").disabled=!(life.files||life.copies);
  $("life-now").textContent=life.files?"Now: "+many(life.files,"file","files")+", "+bytes(life.size)+", in "+many(life.conversations,"conversation","conversations")+" outside projects."
    :life.copies?"Your conversations outside projects have no files now, but KOMET still has kept copies of earlier ones.":"Your conversations outside projects have no files now.";
}
$("life").addEventListener("change",async()=>{
  const wanted=$("life").value,words=$("life-note");let seen;
  $("life").disabled=true;words.textContent="";
  for(;;){
    try{
      const done=await call("PUT","api/files/life",seen===undefined?{life:wanted}:{life:wanted,seen});
      words.textContent=wanted==="keep"?"Files are kept until you delete them.":"From now on a file is deleted "+LIFE_WORDS[wanted]+" after it was last changed."+(done.files?" "+many(done.files,"file goes","files go")+" within a few minutes.":"");
      break;
    }catch(error){
      const count=error.data&&error.data.files;
      if(!count){words.textContent=error.message;break}
      const sure=await ask("Delete "+many(count,"file","files")+" now?",many(count,"file has","files have")+" not been changed for "+LIFE_WORDS[wanted]+" ("+bytes(error.data.size)+"). They will be deleted within a few minutes, with KOMET's kept copies of them. This cannot be undone. Files of projects are not touched. To save some first, cancel, open the conversation and choose Download or Keep.",
        [{key:"yes",label:"Turn on and delete "+many(count,"file","files"),kind:"danger"},{key:null,label:"Cancel"}]);
      if(sure!=="yes")break;
      seen=count;
    }
  }
  await loadLife();loadFiles();
});
$("flush").addEventListener("click",async()=>{
  const words=$("life-note");let count=life?life.files:0,size=life?life.size:0;
  $("flush").disabled=true;words.textContent="";
  for(;;){
    const kept=life&&life.marked?" "+many(life.marked,"of them is","of them are")+" marked Keep and will go too.":"";
    const sure=await ask(count?"Delete "+many(count,"file","files")+"?":"Delete the kept copies?",(count?many(count,"file","files")+" ("+bytes(size)+") of your conversations outside projects will be deleted, with KOMET's kept copies of them.":"KOMET's kept copies of your conversations' earlier files will be deleted.")+kept+" This cannot be undone. The conversations stay, and so do the files of projects, the Outputs folder and backups.",
      [{key:"yes",label:count?"Delete "+many(count,"file","files"):"Delete them",kind:"danger"},{key:null,label:"Cancel"}]);
    if(sure!=="yes")break;
    words.textContent="Deleting…";
    try{
      const done=await call("POST","api/files/flush",{seen:count}),busy=done.working||[];
      words.textContent="Deleted "+many(done.files,"file","files")+", "+bytes(done.size)+"."+(busy.length?" Left alone, because KOMET is working there: "+busy.slice(0,3).join(", ")+(busy.length>3?" and "+(busy.length-3)+" more":"")+".":"")+(done.left?" "+many(done.left,"file or part","files or parts")+" could not be deleted; flush again to try once more.":"");
      break;
    }catch(error){
      if(!(error.data&&error.data.files)){words.textContent=error.message;break}
      count=error.data.files;size=error.data.size;words.textContent="There are more files than a moment ago.";
    }
  }
  await loadLife();loadFiles();
});
$("settings-nav").addEventListener("click",event=>{const button=event.target.closest("button");if(button&&button.dataset.part==="files"){$("life-note").textContent="";loadLife()}});
async function loadCopies(id,mine,whose){
  const box=$("copies"),rows=$("copies-list");
  try{
    const data=await call("GET","api/conversations/"+encodeURIComponent(id)+"/files/copies");
    if(mine!==filesAt||whose!==filesOf())return;
    const found=data.copies||[];
    box.hidden=!found.length;rows.textContent="";
    $("copies-title").textContent="Kept copies ("+found.length+")";
    for(const copy of found){
      const item=document.createElement("li"),label=document.createElement("span"),button=document.createElement("button");
      label.textContent=new Date(copy.at*1000).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"})+" · "+copy.files+(copy.files===1?" file":" files")+" · "+bytes(copy.size);
      button.type="button";button.textContent="Restore";
      button.addEventListener("click",async()=>{
        button.disabled=true;
        try{const done=await call("POST","api/conversations/"+encodeURIComponent(id)+"/files/restore",{copy:copy.id});say("Put back "+done.restored+(done.restored===1?" file.":" files."));loadFiles()}
        catch(error){say(error.message)}
        finally{button.disabled=false}
      });
      item.appendChild(label);item.appendChild(button);rows.appendChild(item);
    }
  }catch(error){box.hidden=true}
}
/* Speech input. The microphone is open only between two presses of the button; the one recording goes to KOMET's own
   speech service and its words go into the message box, where the person reads them before sending. */
let recorder=null,asking=false,recordLimit=null,hears=false;  /* hears: this computer has the speech service */
/* `to` says where the words go: `take` gets them, `say` gets a line for the person, `still` whether they are still wanted,
   and `state` is told "listening", "writing" and "". The message box and "Try it" in Settings use the same recording. */
async function dictate(button,to){
  if(recorder){recorder.stop();return}
  if(asking)return;
  if(!navigator.mediaDevices||!window.MediaRecorder){to.say("This browser cannot record sound.");return}
  let stream;asking=true;
  try{stream=await navigator.mediaDevices.getUserMedia({audio:true})}catch(error){to.say("KOMET was not allowed to use the microphone.");return}finally{asking=false}
  if(!to.still()){stream.getTracks().forEach(track=>track.stop());return}
  const kind=["audio/webm","audio/ogg","audio/mp4"].find(type=>MediaRecorder.isTypeSupported(type))||"",heard=[];
  const state=now=>{button.dataset.state=now;button.setAttribute("aria-pressed",String(now==="listening"));button.disabled=now==="writing";if(to.state)to.state(now)};
  const mine=recorder=new MediaRecorder(stream,kind?{mimeType:kind}:{});
  mine.addEventListener("dataavailable",event=>{if(event.data.size)heard.push(event.data)});
  mine.addEventListener("stop",async()=>{
    const type=(mine.mimeType||kind||"audio/webm").split(";")[0];
    clearTimeout(recordLimit);stream.getTracks().forEach(track=>track.stop());recorder=null;
    if(!to.still()){state("");to.say("");return}
    state("writing");to.say("Writing down what you said…");
    try{
      const response=await fetch("api/listen",{method:"POST",headers:{"content-type":type},credentials:"same-origin",cache:"no-store",body:new Blob(heard,{type})});
      let data={};try{data=await response.json()}catch(error){data={}}
      if(!response.ok)throw new Error(typeof data.error==="string"?data.error:"KOMET could not hear that.");
      if(data.text){to.say("");to.take(data.text)}
      else to.say("KOMET heard no words.");
    }catch(error){to.say(error.message)}
    state("");if(to.done)to.done();
  });
  mine.start();state("listening");to.say(to.listening);
  recordLimit=setTimeout(()=>{if(recorder===mine)mine.stop()},300000);
}
const toBox={listening:"Listening. Press the microphone again when you are done.",say,still:()=>!app.hidden&&!$("mic").hidden,done:()=>text.focus(),
  take:words=>{text.value=(text.value&&!/\s$/.test(text.value)?text.value+" ":text.value)+words;grow()}};
const toTry={listening:"Listening. Press Stop when you are done.",say:words=>{$("try-text").textContent=words},still:()=>$("settings").open,
  take:words=>{$("try-text").textContent="KOMET heard: "+words},state:now=>{$("try-mic").textContent=now==="listening"?"Stop":now==="writing"?"Writing…":"Try it"}};
/* The microphone in the message box: there when this computer can hear and the person has not switched it off. */
function micShown(){const on=hears&&prefs.dictate!==false;$("mic").hidden=!on;if(!on&&recorder&&$("mic").dataset.state==="listening")recorder.stop()}
/* Projects: a name, a few lines about it, and one folder its conversations share. Choosing one shows its home in the
   middle: its name and lines (which can be changed there), its files with a way to add more, and its conversations.
   A message written there starts a new conversation in it. */
function projectHome(){
  const on=!!project&&!current&&main.classList.contains("home");
  main.classList.toggle("in-project",on);$("ph-head").hidden=!on;$("project-home").hidden=!on;
}
/* The home's parts and the project's settings are project.js; this is what it needs of the page. */
const parts=window.KometProject({call,ask,reload:()=>loadProjects(),go:id=>chooseProject(id),projectOf:id=>owners.get(id)||"",taskTime:(at,zone)=>taskTime(at,zone),
  talk:id=>open(id),pinned:()=>{if(!current)loadFiles()},filesSay:(words,bad)=>{$("ph-files-note").textContent=words;$("ph-files-note").classList.toggle("bad",bad===true)},
  task:task=>{const id=project;$("tasks-open").click();if(task)taskForm(task);else $("tasks-place").value="project:"+id}});
function homeFiles(id,data){
  const box=$("ph-files"),files=data.files||[];
  if(!id.startsWith("p:"))return;
  box.textContent="";
  for(const file of files){
    const item=document.createElement("li"),size=document.createElement("span"),save=document.createElement("a");
    if(file.look){
      const button=document.createElement("button");button.type="button";button.className="look";button.textContent=file.path;button.title="Open "+file.path;
      button.addEventListener("click",()=>preview(id,file));item.appendChild(button);
    }else{const name=document.createElement("span");name.className="name";name.textContent=file.path;item.appendChild(name)}
    size.className="size";size.textContent=bytes(file.size);item.appendChild(size);
    save.href=fileAddress(id,file.path,"content");save.textContent="Download";save.setAttribute("download",file.path.split("/").pop());
    save.setAttribute("aria-label","Download "+file.path);item.appendChild(save);
    const drop=document.createElement("button");drop.type="button";drop.className="drop";drop.textContent="Remove";drop.setAttribute("aria-label","Remove "+file.path);
    drop.addEventListener("click",()=>removeFile(id,file.path,$("ph-files-note")));item.appendChild(parts.pinButton(file.path));item.appendChild(drop);box.appendChild(item);
  }
  $("ph-files-title").textContent=files.length?"Files ("+files.length+(data.more?"+":"")+")":"Files";
  $("ph-drop").classList.toggle("some",files.length>0);
  $("ph-drop").textContent=files.length?"Drop more files here.":"No files yet. Drop files here, or press Add files (up to 50 MB each). Every conversation of this project works with them.";
  if(data.more)$("ph-files-note").textContent="Only the first "+files.length+" files are listed.";
}
/* Files into the project's own folder, one after the other; what did not go is said by name and the rest still goes. */
let adding=false;
async function addToProject(files){
  const id=project,hint=$("ph-files-note"),all=Array.from(files),failed=[],other=[];let done=0,left=0;
  if(!id||!all.length)return;
  if(adding){hint.textContent="KOMET is still adding the files before. Wait for them, then add these.";return}
  adding=true;$("ph-add").disabled=true;parts.show("files");
  try{
    for(const file of all){
      if(file.size>MAX_FILE){failed.push(file.name+" is larger than 50 MB.");continue}
      if(project===id)hint.textContent="Adding "+file.name+" ("+(done+left+failed.length+1)+" of "+all.length+")…";
      try{
        const name=await upload("p:"+id,file);
        if(name===null)left++;else{done++;if(name!==file.name)other.push(file.name+" was added as "+name+".")}
      }catch(error){failed.push(error.message)}
    }
  }finally{adding=false;$("ph-add").disabled=false}
  if(project!==id)return;
  hint.textContent=[done?"Added "+done+(done===1?" file.":" files."):"",left?left+(left===1?" file was":" files were")+" left out.":""].concat(other,failed).filter(Boolean).join(" ");
  hint.classList.toggle("bad",failed.length>0);
  loadFiles();
}
/* The line over the message box: the person's own when they wrote one, with their name when they gave one. */
function greet(){
  const found=projects.find(row=>row.id===project),name=prefs.called.trim();
  $("greeting").textContent=found?"What should KOMET do in "+found.name+"?":prefs.greeting.trim()||"What should KOMET do"+(name?", "+name:"")+"?";
}
function projectChosen(){
  const found=projects.find(row=>row.id===project);
  $("ph-name").textContent=found?found.name:"";
  $("ph-about").textContent=found?found.about||"No description yet. Press Edit to say what this project is about, and to give it rules.":"";
  $("ph-about").classList.toggle("dim",!(found&&found.about));
  parts.chosen(found);projectHome();
  $("crumb").hidden=!found||!current;$("crumb").textContent=found?found.name:"";
  $("in-project").hidden=!found;$("in-project").textContent=found?"In "+found.name:"";
  greet();
  for(const button of $("project").querySelectorAll("button[data-id]"))button.setAttribute("aria-current",String(button.dataset.id===project));
  if(!current)loadFiles();
}
/* The project the page shows is kept for the account (komet/hub/settings.py), so a reload comes back to it. */
function keepProject(){
  if(prefs.project===project)return;
  prefs.project=project;call("PUT","api/settings",{project}).catch(()=>{});  /* not kept: the next reload starts with none */
}
async function chooseProject(id){
  if(id&&id===project&&!current){  /* pressed again at its home: the home stays as it is, with what is being written in it */
    if(small.matches)side(false);main.scrollTop=0;return;
  }
  project=id;shown=null;keepProject();if(id&&small.matches)side(false);$("ph-note").textContent="";$("ph-files-note").textContent="";$("ph-files").textContent="";$("ph-list").textContent="";
  if(current)begin();  /* a project that is pressed shows its home, also when one of its conversations is open */
  projectChosen();
  try{await loadList()}catch(error){say(error.message)}
}
async function loadProjects(){
  const pick=$("project"),rows=$("projects-list"),hint=$("projects-note");
  try{projects=(await call("GET","api/projects")).projects||[]}catch(error){hint.textContent=error.message;return}
  if(project&&!projects.some(row=>row.id===project)){project="";keepProject()}
  pick.textContent="";
  /* Projects and conversations are two things, each with a part of the side list of its own (the owner: "All
     conversations" among the projects made conversations look like one of them). The list of conversations holds those
     of no project, whatever is chosen above it; a project's own stand in the project. New conversation, or any
     conversation in the list, is the way out of a project. */
  $("project-empty").hidden=projects.some(row=>!row.archived);
  for(const row of projects){
    if(row.archived)continue;  /* those are under Manage projects */
    const item=document.createElement("li"),button=document.createElement("button");
    button.type="button";button.dataset.id=row.id;button.appendChild(parts.mark(row.icon,row.colour));button.appendChild(document.createTextNode(row.name));button.title=row.about||row.name;button.className="folder";
    button.addEventListener("click",()=>chooseProject(row.id));item.appendChild(button);pick.appendChild(item);
  }
  $("project-manage").hidden=!projects.length;markRows();
  projectChosen();
  rows.textContent="";
  for(const row of projects){
    const item=document.createElement("li"),name=document.createElement("input"),about=document.createElement("textarea"),line=document.createElement("div");
    const count=document.createElement("small"),save=document.createElement("button"),drop=document.createElement("button");
    name.value=row.name;name.maxLength=60;name.setAttribute("aria-label","Name");
    about.value=row.about;about.rows=2;about.maxLength=2000;about.setAttribute("aria-label","What it is about");
    count.textContent=row.conversations+(row.conversations===1?" conversation":" conversations")+(row.archived?" · archived":"");
    save.type="button";save.textContent="Save";drop.type="button";drop.textContent="Delete";drop.disabled=row.conversations>0;
    drop.title=row.conversations>0?"Delete its conversations first":"Delete this project and its files";
    save.addEventListener("click",async()=>{try{await call("PUT","api/projects/"+encodeURIComponent(row.id),{name:name.value,about:about.value});hint.textContent="Saved. New conversations of the project are told, and an open one with your next message.";await loadProjects()}catch(error){hint.textContent=error.message}});
    const go=document.createElement("button");go.type="button";go.textContent="Open";go.title="To the project";go.addEventListener("click",()=>{$("projects").close();chooseProject(row.id)});
    drop.addEventListener("click",async()=>{
      if(drop.dataset.sure!=="yes"){drop.dataset.sure="yes";drop.textContent="Delete with its files?";setTimeout(()=>{drop.dataset.sure="";drop.textContent="Delete"},4000);return}
      try{await call("DELETE","api/projects/"+encodeURIComponent(row.id));hint.textContent="";await loadProjects();await loadList()}catch(error){hint.textContent=error.message}
    });
    line.appendChild(count);line.appendChild(go);line.appendChild(save);line.appendChild(drop);item.appendChild(name);item.appendChild(about);item.appendChild(line);rows.appendChild(item);
  }
}
/* What a new project can begin with: a starting point of the hub's, or the settings of a project there is. */
async function startsIn(){
  const pick=$("projects-start"),was=pick.value,choice=(value,words)=>{const option=document.createElement("option");option.value=value;option.textContent=words;pick.appendChild(option)};
  let starts=[];try{starts=(await call("GET","api/project-starts")).starts||[]}catch(error){/* then only the projects there are */}
  pick.textContent="";choice("","Nothing set");
  for(const start of starts)choice("start:"+start.key,start.name+": "+start.says);
  for(const row of projects)choice("like:"+row.id,"The settings of "+row.name);
  pick.value=was;if(pick.selectedIndex<0)pick.value="";
}
/* Memory: the notes KOMET keeps about the person between conversations, and the two switches. */
async function loadMemory(){
  const rows=$("memory-list"),hint=$("memory-note");
  try{
    const data=await call("GET","api/memory");
    $("memory-give").checked=data.give===true;$("memory-take").checked=data.take===true;$("memory-take").disabled=data.give!==true;
    rows.textContent="";
    for(const row of data.notes||[]){
      const item=document.createElement("li"),label=document.createElement("span"),from=document.createElement("small"),button=document.createElement("button");
      label.textContent=row.text;
      from.textContent=(row.source==="komet"?"KOMET noted this":"You added this")+" · "+new Date(row.at*1000).toLocaleDateString([], {month:"short",day:"numeric",year:"numeric"});
      label.appendChild(from);
      button.type="button";button.textContent="Forget";
      button.addEventListener("click",async()=>{button.disabled=true;try{await call("DELETE","api/memory/"+row.id);hint.textContent="";await loadMemory()}catch(error){hint.textContent=error.message;button.disabled=false}});
      item.appendChild(label);item.appendChild(button);rows.appendChild(item);
    }
    const count=(data.notes||[]).length;
    $("memory-empty").hidden=count>0;$("memory-clear").hidden=!count;
    $("memory-title").textContent=count?"Memory ("+count+(data.limit?" of "+data.limit:"")+")":"Memory";
  }catch(error){hint.textContent=error.message}
}
async function setMemory(change){
  try{await call("PUT","api/memory/settings",change);$("memory-note").textContent=""}catch(error){$("memory-note").textContent=error.message}
  loadMemory();
}
/* Tasks: what KOMET is to do later, or again and again (komet/hub/tasks.py). The list, the form and the two switches;
   and, while the page is looked at, a quiet line when a task ended. Nothing here decides whether a task runs: the
   gateway does, and this only shows what it says. */
let taskEdit=null,tasksTimer=null,newsAt=0,newsTimer=null,newsWhere=null;
const ZONE=(()=>{try{return Intl.DateTimeFormat().resolvedOptions().timeZone||""}catch(error){return ""}})();
function two(n){return String(n).padStart(2,"0")}
function taskTime(seconds,zone){
  const how={weekday:"short",month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"};
  try{return new Date(seconds*1000).toLocaleString([],Object.assign({timeZone:zone},how))}catch(error){return new Date(seconds*1000).toLocaleString([],how)}
}
function span(seconds){const m=Math.round(seconds/60);return m<60?m+" min":Math.floor(m/60)+" h"+(m%60?" "+m%60+" min":"")}
function taskLast(task){
  const last=task.last;
  if(!last)return "Has not run yet.";
  const at=typeof last.at==="number"?" "+taskTime(last.at,task.zone):"";
  const said={recorded:"Waiting to run"+(last.held==="busy"?": KOMET is busy with another turn":""),starting:"Starting",started:"Running now",finished:"Ran"+at,stopped:"Stopped"+at,
    failed:"Failed"+at,missed:"Missed"+at,skipped:"Not run"+at,"not known":"Not known whether it ran"+at};
  let out=said[last.state]||String(last.state);
  if(typeof last.late==="number"&&last.late>=90&&["started","finished","stopped","failed"].includes(last.state))
    out+=", "+span(last.late)+" late"+(last.held==="busy"?" because KOMET was busy":last.held==="down"?" because KOMET was not running":"");
  return out+"."+(last.why?" "+last.why:"");
}
function tasksSwitches(data){
  const on=data.on===true,auto=data.auto===true;
  parts.hasTasks(on);
  $("tasks-auto").checked=auto;$("set-tasks-auto").checked=auto;
  $("tasks-state").className=on&&auto?"":"off";
  $("tasks-state").textContent=!on?"Tasks are switched off on this KOMET, so nothing runs, not at its time and not with Run now. Your tasks are kept. Whoever looks after this KOMET turns them on with: komet-hub.sh tasks on"
    :!auto?"KOMET does not run your tasks by itself: they are kept, and none runs at its time. Run now still works. The switch below lets them run."
    :"KOMET runs your tasks at their times, one after another, when no other turn is running.";
  $("set-tasks-small").textContent=!on?"Tasks are switched off on this KOMET: nothing runs until whoever looks after it turns them on."
    :"Tasks are under Tasks in the menu. With this off they are kept and none runs at its time.";
}
function taskForm(task){
  const now=new Date(Date.now()+3600000),schedule=task?task.schedule:{kind:"once",date:now.getFullYear()+"-"+two(now.getMonth()+1)+"-"+two(now.getDate()),time:two(now.getHours())+":00"};
  const place=$("tasks-place"),choice=(value,words)=>{const option=document.createElement("option");option.value=value;option.textContent=words;place.appendChild(option)};
  taskEdit=task?task.id:null;
  $("tasks-form-title").textContent=task?"Change the task":"A new task";$("tasks-save").textContent=task?"Save":"Add task";$("tasks-cancel").hidden=!task;
  $("tasks-text").value=task?task.text:"";$("tasks-kind").value=schedule.kind;$("tasks-time").value=schedule.time;
  if(schedule.date)$("tasks-date").value=schedule.date;
  $("tasks-every").value=String(schedule.every||4);
  for(const box of $("tasks-days").querySelectorAll("input"))box.checked=(schedule.days||[]).includes(Number(box.value));
  place.textContent="";choice("new","In a new conversation each time");
  for(const row of projects)if(!row.archived||task&&task.target===row.id)choice("project:"+row.id,"In a new conversation of the project "+row.name);
  if(current)choice("conversation:"+current,"In the conversation that is open: "+($("title").textContent||"this one"));
  if(task&&task.place==="conversation"&&task.target!==current)choice("conversation:"+task.target,"In the conversation "+(task.where||"(deleted)"));
  place.value=task&&task.place!=="new"?task.place+":"+task.target:"new";
  if(place.selectedIndex<0)place.value="new";  /* its project is gone: the form offers what there is */
  taskKind();
}
function taskKind(){
  const kind=$("tasks-kind").value;
  $("tasks-date").hidden=kind!=="once";$("tasks-date").required=kind==="once";$("tasks-days").hidden=kind!=="weekly";$("tasks-every").hidden=kind!=="hours";
  $("tasks-time-label").textContent=kind==="hours"?"from":"at";
}
async function loadTasks(){
  const rows=$("tasks-list"),hint=$("tasks-note");
  clearTimeout(tasksTimer);
  let data;
  try{data=await call("GET","api/tasks")}catch(error){hint.textContent=error.message;return}
  tasksSwitches(data);parts.tasks();
  $("tasks-zone").textContent="Times are in "+data.zone+".";
  rows.textContent="";
  let soon=null,under=false;
  for(const task of data.tasks||[]){
    const item=document.createElement("li"),what=document.createElement("span"),when=document.createElement("small"),last=document.createElement("small"),line=document.createElement("div");
    const own=task.source==="komet"&&task.confirmed!==true,state=task.last?task.last.state:"";
    const place=task.place==="project"?"in the project "+(task.where||"(deleted)"):task.place==="conversation"?"in the conversation "+(task.where||"(deleted)"):"in a new conversation";
    what.className="what";what.textContent=task.text;
    when.textContent=task.when+(task.zone!==data.zone?" ("+task.zone+")":"")+" · "+place+(task.done?" · done":task.paused?" · off":typeof task.next==="number"?" · next "+taskTime(task.next,task.zone):"");
    last.textContent=taskLast(task);
    if(task.waiting||["recorded","starting","started"].includes(state))under=true;
    else if(!task.paused&&!task.done&&typeof task.next==="number"&&(soon===null||task.next<soon))soon=task.next;
    item.appendChild(what);item.appendChild(when);
    if(own){
      const made=document.createElement("small");made.className="made";
      made.textContent="Made by KOMET in "+(task.made_in?"the conversation "+task.made_in.title.replace(/[.\s]+$/,""):"a conversation that was deleted")+". It is off until you turn it on.";
      item.appendChild(made);
    }
    item.appendChild(last);
    const press=(words,title,act)=>{
      const button=document.createElement("button");button.type="button";button.textContent=words;if(title)button.title=title;
      button.addEventListener("click",async()=>{try{if(await act(button)!==false)await loadTasks()}catch(error){hint.textContent=error.message}});
      line.appendChild(button);return button;
    };
    if(task.last&&task.last.conversation)press("Open","Open the conversation it last ran in",async()=>{$("tasks").close();await loadList().catch(()=>{});open(task.last.conversation);return false}).className="quiet";
    if(!task.done){
      const turn=press(task.paused?"Turn on":"Pause",task.paused?"Let this task run at its times":"Keep this task, and do not run it",async()=>{await call("PUT","api/tasks/"+encodeURIComponent(task.id),{paused:!task.paused});hint.textContent=""});
      turn.setAttribute("aria-pressed",String(!task.paused));if(own)turn.className="go";
    }
    const run=press("Run now",data.on===true?"Run it once now, whatever its time":"Tasks are switched off on this KOMET",async()=>{await call("POST","api/tasks/"+encodeURIComponent(task.id)+"/run",{});hint.textContent="KOMET runs it as soon as no other turn is running."});
    run.disabled=data.on!==true||under&&(task.waiting||["recorded","starting","started"].includes(state));
    press("Edit","",async()=>{taskForm(task);hint.textContent="";$("tasks-text").focus();return false});
    press("Delete","Delete this task. Its conversations stay.",async button=>{
      if(button.dataset.sure!=="yes"){button.dataset.sure="yes";button.textContent="Delete the task?";setTimeout(()=>{button.dataset.sure="";button.textContent="Delete"},4000);return false}
      await call("DELETE","api/tasks/"+encodeURIComponent(task.id));hint.textContent="";if(taskEdit===task.id)taskForm(null);
    });
    item.appendChild(line);rows.appendChild(item);
  }
  const count=(data.tasks||[]).length;
  $("tasks-empty").hidden=count>0;
  $("tasks-title").textContent=count?"Tasks ("+count+(data.limit?" of "+data.limit:"")+")":"Tasks";
  /* The list is read again while a run is under way, and once just after the next due time: not on a timer of its own. */
  const wait=under?3000:soon!==null&&data.on===true&&data.auto===true&&soon-data.now<3600?Math.max(3000,(soon-data.now+3)*1000):0;
  if(wait&&$("tasks").open&&!document.hidden)tasksTimer=setTimeout(()=>{if($("tasks").open)loadTasks()},wait);
}
async function setTasksAuto(value){
  try{tasksSwitches(await call("PUT","api/tasks/settings",Object.assign({auto:value},ZONE?{zone:ZONE}:{})));$("tasks-note").textContent="";$("settings-note").textContent=""}
  catch(error){$("tasks-note").textContent=error.message;$("settings-note").textContent=error.message}
  if($("tasks").open)loadTasks();else tasksState();
}
async function tasksState(){try{tasksSwitches(await call("GET","api/tasks/news"))}catch(error){/* the switch shows what it showed */}}
/* Twice a minute, and only while the page is looked at, the gateway is asked which of the account's runs ended. The
   request does not count as the person being there (the gateway reads the session without marking it), and it stops
   while the window is hidden. The line it shows makes no sound and takes nothing away from what is being written. */
async function taskNews(){
  clearTimeout(newsTimer);newsTimer=null;
  if(app.hidden||document.hidden)return;
  try{
    const data=await call("GET","api/tasks/news"+(newsAt?"?after="+encodeURIComponent(newsAt):""));
    const ended=data.ended||[],last=ended[ended.length-1];
    if(typeof data.now==="number")newsAt=data.now;
    parts.hasTasks(data.on===true);
    if(last){
      const said={finished:"A task finished: ",stopped:"A task was stopped: ",failed:"A task failed: ",missed:"A task was missed: ",skipped:"A task was not run: "}[last.state]||"KOMET does not know whether a task ran: ";
      newsWhere=last.conversation||null;
      $("task-news-text").textContent=said+last.text+(ended.length>1?" (and "+(ended.length-1)+" more)":"");
      $("task-news-open").textContent=newsWhere&&newsWhere!==current?"Open":"Tasks";$("task-news").hidden=false;
      loadList().catch(()=>{});
      if($("tasks").open)loadTasks();
    }
  }catch(error){/* asked again next time */}
  if(!app.hidden&&!document.hidden)newsTimer=setTimeout(taskNews,30000);
}
function bytes(n){return n>=1073741824?(n/1073741824).toFixed(1)+" GB":n>=1048576?Math.round(n/1048576)+" MB":n>=1024?Math.round(n/1024)+" KB":n+" B"}

/* Who is speaking. The person's messages are bubbles on the right. Everything of KOMET's (its steps, thoughts, pictures,
   answers and errors) is on the left under a line with its mark and name, put in once where its turn begins: a turn
   begins with the first thing of KOMET's after a message of the person, or at the top. */
const KOMETS=new Set(["assistant","thought","error","command","file","tool"]);  /* the kinds that draw something of KOMET's in the conversation */
/* A specialist KOMET handed work to speaks under its own name: its part of the conversation is a block of its own,
   with a line that names it, and the next thing of KOMET's begins a block of KOMET's again. The name is the hub's
   (one short lower-case word); anything else is taken for KOMET. */
function specialist(name){return typeof name==="string"&&/^[a-z]{1,20}$/.test(name)?name:""}
function titled(name){return name.charAt(0).toUpperCase()+name.slice(1)}
function komet(by){
  by=specialist(by);
  for(let node=transcript.lastElementChild;node;node=node.previousElementSibling){
    if(node.classList.contains("who")){if((node.dataset.by||"")===by)return;break}
    if(node.classList.contains("user"))break;
  }
  endSteps();  /* its steps are counted on their own */
  const who=document.createElement("div"),name=document.createElement("span");
  who.className="who"+(by?" by":"");who.dataset.by=by;who.appendChild(orbMark(Boolean(by)));name.textContent=by?titled(by):"KOMET";who.appendChild(name);
  if(by){const role=document.createElement("small");role.textContent="specialist, working for KOMET";who.appendChild(role)}
  transcript.appendChild(who);
}
/* A thought is KOMET talking to itself: smaller and dimmer than an answer, and a long one shows its first lines until asked for. */
function thought(value){
  const box=add(transcript,"msg thought",""),words=document.createElement("span");
  words.textContent=value;box.appendChild(words);
  if(value.length<=280&&value.split("\n").length<=4)return;
  const more=document.createElement("button");
  box.classList.add("folded");more.type="button";more.textContent="Show all";more.setAttribute("aria-expanded","false");
  more.addEventListener("click",()=>{const open=!box.classList.toggle("folded");more.textContent=open?"Show less":"Show all";more.setAttribute("aria-expanded",String(open))});
  box.appendChild(more);
}
/* What KOMET did before it answered, in the conversation itself: one line a step, folded under a count. The terminal
   beside the conversation has the same steps with what they printed. */
function endSteps(){if(steps){steps.classList.remove("live");steps=null;lastStep=null}}
function step(value,live){
  if(!steps){
    steps=document.createElement("details");steps.className="steps"+(live?" live":"");steps.open=prefs.steps==="open";
    steps.appendChild(document.createElement("summary"));transcript.appendChild(steps);stepCount=0;
  }
  stepCount++;lastStep=add(steps,"",value.split("\n")[0]);
  steps.firstChild.textContent=stepCount+(stepCount===1?" step":" steps");
  if(live&&$("workspace").hidden){if(prefs.work==="auto"&&!workShut&&!small.matches)showWork(true);else $("work-toggle").classList.add("fresh")}
}
/* The words of a step as KOMET writes them. Asked often while KOMET works, from a route that costs the hub nothing; what
   is shown is replaced by the real step when the conversation is next read. Without it the answer still arrives whole. */
let draft=null,draftText="",draftTimer=null,watching=false;
let browserOn=false;
function dropDraft(){
  if(draft){draft.remove();draft=null;const end=transcript.lastElementChild;if(end&&end.classList.contains("who"))end.remove()}  /* a line with nothing under it says nothing */
  draftText="";
}
async function watchWriting(){
  clearTimeout(draftTimer);
  const id=current;
  if(!id||!working){watching=false;dropDraft();return}
  watching=true;
  try{
    const data=await call("GET","api/conversations/"+encodeURIComponent(id)+"/writing");
    if(id!==current||!working){watching=false;dropDraft();return}
    const said=data.writing&&typeof data.writing.text==="string"?data.writing.text:"";
    const thought=data.writing&&typeof data.writing.thinking==="string"?data.writing.thinking:"";
    /* The answer's words when there are some; before that, the end of what the model is thinking (hidden with the thoughts). */
    terminalLive(thought,said,specialist(data.who));
    const value=said||(thought.length>400?"…"+thought.slice(-400):thought),kind=said?"assistant":"thought";
    if(!value)dropDraft();
    else if(value!==draftText){
      const stage=$("stage"),stick=stage.scrollHeight-stage.scrollTop-stage.clientHeight<80;
      if(!draft)draft=document.createElement("div");
      draft.className="msg "+kind+" writing"+(specialist(data.who)?" by":"");draft.textContent="";
      if(said)rich(draft,value);else draft.textContent=value;
      draftText=value;komet(data.who);transcript.appendChild(draft);
      if(stick)stage.scrollTop=stage.scrollHeight;
    }
  }catch(error){/* nothing early; the answer arrives whole */}
  if(current===id&&working)draftTimer=setTimeout(watchWriting,250);else{watching=false;dropDraft()}
}
/* KOMET's own browser: each step as a line, and above them what the browser shows. While KOMET works and the Browser tab
   is looked at, that is a live feed: the hub sends a picture whenever the page changes, and it is drawn on a canvas.
   A page that stands still sends none, which is as live as before. A picture KOMET took earlier is shown only when the
   person asks for it, or when there is nothing newer; it never takes the place of the feed by itself. Pictures only:
   nothing of a page is ever put into this page as markup. */
let browserLast=null,browserTurn=false;
const canvas=$("browser-canvas"),canvasPen=canvas.getContext("2d");
/* on: the feed that is open. drawn: the canvas holds a picture of this conversation. state: what the feed last said.
   asked: an idle conversation's browser was looked at once. picked: the earlier picture the person chose. taken: the last one KOMET took. */
let feed=null,feedTimer=null,feedTries=0,browse={};
function browserClear(){
  feedStop();feedTries=0;browse={drawn:false,state:null,at:null,asked:false,picked:null,taken:null,steps:false,title:"",url:""};
  $("browser-trail").textContent="";browserLast=null;browserTurn=false;canvas.width=canvas.height=1;canvas.classList.remove("large");
  $("tab-browser").hidden=!browserOn;if(!browserOn&&!$("browser-panel").hidden)tab("terminal");
  browserShow();
}
function clock(value){const at=value instanceof Date?value:new Date(value);return isNaN(at)?"":at.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit",second:"2-digit"})}
/* What is in view, and the words that say how old it is. */
function browserShow(){
  const picked=browse.picked||(!browse.drawn&&!(working&&browse.state&&browse.state.open)?browse.taken:null),box=$("browser-shot"),old=box.querySelector("img");
  const live=working&&feed&&browse.state&&browse.state.open===true,shown=picked||(browse.drawn||live?browse:null);
  if(old&&(!picked||old.dataset.address!==picked.address))old.remove();
  if(picked&&!box.querySelector("img")){
    const picture=document.createElement("img");
    picture.dataset.address=picked.address;picture.alt=picked.url?"KOMET's browser at "+picked.url:"KOMET's browser";
    picture.addEventListener("click",()=>picture.classList.toggle("large"));
    picture.src=picked.address;box.appendChild(picture);
  }
  canvas.hidden=!!picked||!browse.drawn;
  canvas.setAttribute("aria-label",browse.url?"KOMET's browser at "+browse.url:"KOMET's browser");
  $("browser-title").textContent=shown?shown.title:"";$("browser-url").textContent=shown?shown.url:"";
  $("browser-live").hidden=!live||!!picked;
  let when="";
  if(picked)when=(picked===browse.taken&&!browse.picked?"Picture KOMET took":"Earlier picture")+(clock(picked.at)?", "+clock(picked.at):"");
  else if(browse.drawn&&!live)when=(working&&feedTries?"Reconnecting. ":"")+"Last seen "+clock(browse.at);
  $("browser-when").textContent=when;$("browser-when").hidden=!when;
  $("browser-back").hidden=!browse.picked;$("browser-back").textContent=live?"Back to live":"Back to the last view";
  $("browser-none").hidden=!!picked||browse.drawn;
  $("browser-none").textContent=live?"KOMET's browser is open. The page appears here in a moment."
    :!browse.steps?"KOMET has not opened its browser in this conversation."
    :working?"KOMET's browser is not open right now. The page appears here as soon as it is.":"KOMET's browser is no longer open for this conversation. Its steps are listed below.";
}
/* Whether the feed is wanted: only while it is looked at. Once KOMET has stopped, one look at where it left its browser. */
function feedWanted(){
  return !!current&&browserOn&&!app.hidden&&!document.hidden&&!$("workspace").hidden&&!$("browser-panel").hidden&&(working||(browse.steps&&!browse.drawn&&!browse.asked));
}
function browserLive(){
  if(!feedWanted())feedStop();
  else if(!feed&&!feedTimer)feedOpen(current);
  browserShow();
}
function feedStop(){
  clearTimeout(feedTimer);feedTimer=null;
  if(feed){if(browse.drawn)browse.at=new Date();const mine=feed;feed=null;browse.state=null;clearTimeout(mine.quiet);mine.stop.abort()}
}
async function feedOpen(id){
  const mine=feed={stop:new AbortController(),quiet:null};let again=true;
  const heard=()=>{clearTimeout(mine.quiet);mine.quiet=setTimeout(()=>mine.stop.abort(),12000)};  /* the hub says something every few seconds: silence is a broken line */
  try{
    heard();
    const answer=await fetch("api/conversations/"+encodeURIComponent(id)+"/browser",{credentials:"same-origin",cache:"no-store",signal:mine.stop.signal});
    if(!answer.ok){again=answer.status===429||answer.status>=500;throw new Error("no feed")}
    const reader=answer.body.getReader();let held=new Uint8Array(0);
    while(feed===mine){
      const part=await reader.read();if(part.done)break;heard();
      const more=new Uint8Array(held.length+part.value.length);more.set(held);more.set(part.value,held.length);held=more;
      while(feed===mine&&held.length>=8){
        const view=new DataView(held.buffer,held.byteOffset),words=view.getUint32(0),size=view.getUint32(4);
        if(words>65536||size>4194304)throw new Error("not a feed");
        if(held.length<8+words+size)break;
        const about=JSON.parse(new TextDecoder().decode(held.subarray(8,8+words))),raw=held.slice(8+words,8+words+size);
        held=held.slice(8+words+size);
        await feedRecord(mine,about,raw);
      }
    }
  }catch(error){/* broken off, or left on purpose: below */}
  clearTimeout(mine.quiet);
  if(feed!==mine)return;  /* left on purpose, or another conversation is open */
  if(browse.drawn&&browse.state&&browse.state.open)browse.at=new Date();
  mine.stop.abort();feed=null;browse.state=null;
  if(again&&feedWanted()){feedTries++;feedTimer=setTimeout(()=>{feedTimer=null;browserLive()},Math.min(5000,300*2**(feedTries-1)))}
  else if(!again)feedTimer=setTimeout(()=>{feedTimer=null},10000);  /* refused: not asked again at once */
  browserShow();
}
async function feedRecord(mine,about,raw){
  let picture=null;
  if(raw.length){try{picture=await createImageBitmap(new Blob([raw],{type:"image/jpeg"}))}catch(error){picture=null}}
  if(feed!==mine){if(picture)picture.close();return}
  feedTries=0;
  const was=browse.state;browse.state=about;
  if(about.open===true){
    browse.url=typeof about.url==="string"?about.url:"";browse.title=typeof about.title==="string"?about.title:"";
    if(picture){
      if(canvas.width!==picture.width||canvas.height!==picture.height){canvas.width=picture.width;canvas.height=picture.height}
      canvasPen.drawImage(picture,0,0);picture.close();browse.drawn=true;browse.at=new Date();
    }
  }else if(was&&was.open&&browse.drawn)browse.at=new Date();
  if(!working&&(picture||about.open!==true)){browse.asked=true;feedStop()}  /* KOMET has stopped: one look is all there is to see */
  browserShow();
}
canvas.addEventListener("click",()=>canvas.classList.toggle("large"));
$("browser-back").addEventListener("click",()=>{browse.picked=null;browserShow()});
document.addEventListener("visibilitychange",()=>browserLive());
function browserPick(picture){browse.picked=picture;showWork(true);tab("browser")}
function browserItem(item,value,live){
  $("tab-browser").hidden=false;browse.steps=true;
  /* KOMET's first browser step of a turn that is watched brings the Browser tab to the front, once */
  if(live&&item.kind==="tool"&&!browserTurn&&!workShut&&prefs.work!=="closed"){browserTurn=true;showWork(true);tab("browser")}
  if(item.kind==="tool"){browserLast=document.createElement("li");browserLast.textContent=value.replace(/^browser: /,"");$("browser-trail").appendChild(browserLast);return}
  if(item.failed&&browserLast)browserLast.className="failed";
  if(typeof item.shot==="string"&&current){
    const id=current,words=typeof item.url==="string"?item.url:"";
    const picture={address:"api/conversations/"+encodeURIComponent(id)+"/shots/"+encodeURIComponent(item.shot),url:words,title:typeof item.title==="string"?item.title:"",at:item.at};
    browse.taken=picture;
    /* And in the conversation itself, where the person asked to see the page; a click opens it under Work, Browser. */
    const box=add(transcript,"msg shot",""),small=document.createElement("img"),said=document.createElement("span");
    small.className="shown";small.alt=words?"KOMET's browser at "+words:"KOMET's browser";small.loading="lazy";
    small.addEventListener("error",()=>box.remove());
    small.addEventListener("click",()=>{if(current===id)browserPick(picture)});
    small.src=picture.address;
    said.textContent=words?"KOMET's browser at "+words:"KOMET's browser";box.appendChild(small);box.appendChild(said);
    if(browserLast){const again=document.createElement("button");again.type="button";again.textContent="show";again.addEventListener("click",()=>{if(current===id)browserPick(picture)});browserLast.appendChild(again)}
    if(live&&!$("workspace").hidden)tab("browser");
  }
}
/* The Terminal tab: what KOMET does, each action a card of its own, with the code and
   the thinking. A card has the action's name as the model gave it, whether it runs, how long it took and how it
   ended, the code with its lines numbered, and apart from that what came back. The thinking before a step is a block
   between the cards. Everything is made of text nodes: neither code nor output is ever markup. */
const WORD=new Set(("and as assert async await break case catch class const continue def del do done echo elif else esac except export exit extends fi finally for from function global if import in is let local new None not null or "+
  "pass raise return self set sudo switch then this throw True False true false try undefined until var while with yield cd python python3 pip ls cat mkdir rm cp mv grep sed awk curl head tail find SELECT FROM WHERE INSERT UPDATE DELETE CREATE TABLE JOIN GROUP ORDER BY").split(" "));
const TOKENS=/("""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|(\/\*[\s\S]*?(?:\*\/|$)|<!--[\s\S]*?(?:-->|$)|(?:^|(?<=\s))#(?![0-9a-fA-F]{3,8}\b)[^\n]*|(?:^|(?<=\s))\/\/[^\n]*)|\b(\d[\d_.]*(?:e[+-]?\d+)?)\b|([A-Za-z_]\w*)(?=(\()?)/gm;
const FOLD=14;  /* more lines than this are folded until asked for */
/* Code as lines, each a block with its number put there by the stylesheet, so that copying takes the code alone. */
function codeLines(value,mark,prose){
  const pre=document.createElement("pre");let line=null;
  const fresh=()=>{line=document.createElement("span");line.className="ln"+(mark?" "+mark:"");pre.appendChild(line)};
  const put=(words,cls)=>words.split("\n").forEach((part,at)=>{
    if(at)fresh();
    if(!part)return;
    if(!cls){line.appendChild(document.createTextNode(part));return}
    const span=document.createElement("span");span.className=cls;span.textContent=part;line.appendChild(span);
  });
  fresh();
  let at=0;
  for(const hit of prose?[]:value.matchAll(TOKENS)){
    const cls=hit[1]!==undefined?"c-text":hit[2]!==undefined?"c-note":hit[3]!==undefined?"c-number":WORD.has(hit[4])?"c-word":hit[5]?"c-call":"";
    if(!cls)continue;
    if(hit.index>at)put(value.slice(at,hit.index),"");
    put(hit[0],cls);at=hit.index+hit[0].length;
  }
  put(value.slice(at),"");
  return pre;
}
function part(card,label,copied){
  const box=document.createElement("div"),head=document.createElement("div"),name=document.createElement("span");
  box.className="t-part";head.className="t-part-head";name.textContent=label;head.appendChild(name);
  if(copied){
    const copy=document.createElement("button");copy.type="button";copy.textContent="Copy";copy.setAttribute("aria-label","Copy: "+label);
    copy.addEventListener("click",()=>{navigator.clipboard.writeText(copied).then(()=>{copy.textContent="Copied";setTimeout(()=>{copy.textContent="Copy"},1500)},()=>say("The browser did not allow copying."))});
    head.appendChild(copy);
  }
  box.appendChild(head);card.appendChild(box);return box;
}
function foldable(box,lines,shut,show){
  if(lines<=FOLD)return;
  const more=document.createElement("button");let open=prefs.code==="open";more.type="button";more.className="t-more";
  const set=()=>{box.classList.toggle("folded",!open);more.textContent=open?"Show less":shut;more.setAttribute("aria-expanded",String(open));if(show)show(open)};
  more.addEventListener("click",()=>{open=!open;set()});box.appendChild(more);set();
}
const PROSE=/\.(md|txt|csv|tsv|log)$/i;  /* files of words: a "from" in them is no keyword */
function showCode(card,label,value,prose){
  value=value.replace(/\s+$/,"");
  const box=part(card,label,value),count=value.split("\n").length;
  box.classList.add("t-code");if(count<4)box.classList.add("short");
  box.appendChild(codeLines(value,"",prose));foldable(box,count,"Show all "+count+" lines");
}
/* A change to a file: the lines that went and the ones that came, with two of what stayed on either side. */
function showChange(card,was,now,prose){
  const a=was?was.split("\n"):[],b=now?now.split("\n"):[];let top=0,end=0;
  while(top<a.length&&top<b.length&&a[top]===b[top])top++;
  while(end<a.length-top&&end<b.length-top&&a[a.length-1-end]===b[b.length-1-end])end++;
  const box=part(card,"Change",now),pre=document.createElement("pre");box.classList.add("t-code","t-change");
  const rows=[...a.slice(Math.max(0,top-2),top).map(x=>["",x]),...a.slice(top,a.length-end).map(x=>["gone",x]),...b.slice(top,b.length-end).map(x=>["came",x]),...b.slice(b.length-end,b.length-end+2).map(x=>["",x])];
  for(const [mark,words] of rows)for(const line of [...codeLines(words,mark,prose).children])pre.appendChild(line);
  box.appendChild(pre);foldable(box,rows.length,"Show all "+rows.length+" lines");
}
function showOutput(card,value,failed){
  value=value.replace(/^\n+|\s+$/g,"");
  const box=part(card,failed?"What went wrong":"Output",value),pre=document.createElement("pre"),lines=value.split("\n");
  box.classList.add("t-out");
  if(!value){pre.textContent="Nothing was printed.";pre.className="none";box.appendChild(pre);return}
  pre.textContent=value;box.appendChild(pre);
  /* folded it shows its end, where the result or the error is */
  foldable(box,lines.length,"Show all "+lines.length+" lines",open=>{pre.textContent=open?value:"…\n"+lines.slice(-FOLD+2).join("\n")});
}
const DOES={create:"Writes",replace:"Writes anew",edit:"Changes",view:"Reads",undo:"Takes back the last change to"};  /* a file step the model gave no name */
const FACES={command:"Command",file:"File",tool:"Tool",browser:"Browser"};
let cards=[],lastWhy="",turnWords=null;
function when(item){const at=typeof item.at==="string"&&item.at?Date.parse(/(Z|[+-]\d\d:?\d\d)$/.test(item.at)?item.at:item.at+"Z"):NaN;return at}
function lasted(ms){const s=ms/1000;return s<0||!isFinite(s)?"":s<10?s.toFixed(1)+" s":s<90?Math.round(s)+" s":Math.floor(s/60)+" min "+Math.round(s%60)+" s"}
function terminalClear(){terminal.textContent="";cards=[];lastWhy="";turnWords=null;thinking=null}
/* What the person asked stands over what was done for it, once something was. */
function terminalTurn(){
  if(turnWords===null)return;
  const head=document.createElement("div"),label=document.createElement("span"),words=document.createElement("b");
  head.className="t-turn";label.textContent="You asked";words.textContent=turnWords.split("\n")[0].slice(0,160);head.append(label,words);terminal.appendChild(head);turnWords=null;
}
function think(value,by){
  value=value.trim();
  if(!value||value===lastWhy)return;
  lastWhy=value;terminalTurn();
  const box=document.createElement("div"),label=document.createElement("span"),words=document.createElement("p");
  box.className="t-think"+(by?" by":"");label.textContent=by?titled(by)+" is thinking":"Thinking";words.textContent=value;box.append(label,words);terminal.appendChild(box);
  if(value.length>420||value.split("\n").length>6){
    const more=document.createElement("button");more.type="button";more.className="t-more";box.classList.add("folded");more.textContent="Show all";more.setAttribute("aria-expanded","false");
    more.addEventListener("click",()=>{const open=!box.classList.toggle("folded");more.textContent=open?"Show less":"Show all";more.setAttribute("aria-expanded",String(open))});box.appendChild(more);
  }
}
function stepCard(item,value,by){
  if(typeof item.why==="string")think(item.why,by);
  terminalTurn();
  const face=item.browser===true?"browser":item.kind,card=document.createElement("article"),head=document.createElement("header"),icon=document.createElement("i"),name=document.createElement("b"),state=document.createElement("span");
  const line=value.split("\n")[0],title=typeof item.title==="string"&&item.title?item.title:"";
  card.className="t-act running "+face+(by?" by":"");icon.textContent=FACES[face]||"Step";name.textContent=title||(item.kind==="command"?"Runs a command":item.kind==="file"?line.replace(/^\w+/,verb=>DOES[verb]||verb):line);state.className="t-state";state.textContent="running";
  if(by){const who=document.createElement("em");who.textContent=titled(by);head.appendChild(who)}
  head.append(icon,name,state);card.appendChild(head);
  if(item.kind==="command")showCode(card,"Code",value);
  else{
    if(title){const what=document.createElement("p");what.className="t-what";what.textContent=value;card.appendChild(what)}
    if(typeof item.made==="string"&&item.made)showCode(card,"Written",item.made,PROSE.test(value));
    else if(typeof item.was==="string"||typeof item.now==="string")showChange(card,item.was||"",item.now||"",PROSE.test(value));
  }
  terminal.appendChild(card);cards.push({card,state,by,kind:item.kind,at:when(item)});
}
/* What came back goes to the oldest action of the same speaker that waits for it: the engine answers them in order. */
function stepEnds(item,value,by){
  const wants=item.kind==="output"?["command"]:["file","tool"],at=cards.findIndex(row=>row.by===by&&wants.includes(row.kind)),row=at<0?null:cards.splice(at,1)[0];
  if(!row){if(item.failed||value){const card=document.createElement("article");card.className="t-act"+(item.failed?" failed":"");showOutput(card,value,item.failed);terminal.appendChild(card)}return}
  const took=lasted(when(item)-row.at);
  row.card.classList.remove("running");row.card.classList.add(item.failed?"failed":"done");
  row.state.textContent=(item.failed?(typeof item.exit==="number"?"failed, exit "+item.exit:"failed"):"done")+(took?" · "+took:"");
  if(item.kind==="output"||item.failed||value)showOutput(row.card,value,item.failed);
}
/* While KOMET works: the clock of the action that runs, or what the model is thinking for the next one. */
let thinking=null;
function terminalLive(thought,said,by){
  const stick=terminal.scrollHeight-terminal.scrollTop-terminal.clientHeight<60;
  for(const row of cards){const took=lasted(Date.now()-row.at);row.state.textContent="running"+(took?" · "+took:"")}
  if(!working||cards.length){if(thinking){thinking.remove();thinking=null}}
  else{
    terminalTurn();
    if(!thinking){thinking=document.createElement("div");thinking.append(document.createElement("span"),document.createElement("p"))}
    thinking.className="t-think live"+(by?" by":"");
    thinking.firstChild.textContent=said?"Writing to you":thought?"Thinking":"Preparing the next step";
    thinking.lastChild.textContent=!said&&thought&&prefs.thoughts!==false?(thought.length>700?"…"+thought.slice(-700):thought):"";
    if(terminal.lastElementChild!==thinking)terminal.appendChild(thinking);
  }
  if(stick)terminal.scrollTop=terminal.scrollHeight;
}
function terminalStill(){for(const row of cards){row.card.classList.remove("running");row.state.textContent="stopped"}if(thinking){thinking.remove();thinking=null}}
/* A message that Search found: the conversation opens at it, and it is marked for a moment (komet/hub/words.py). */
let seek=null;
function spokenAs(box,item){if(typeof item.event==="string")box.dataset.event=item.event}
function seekNow(all){
  if(!seek||seek.id!==current)return;
  const box=Array.from(transcript.children).find(node=>node.dataset.event===seek.event);
  if(!box){if(all){seek=null;say("That message is no longer in this conversation.")}return}
  seek=null;box.scrollIntoView({block:"center"});box.classList.add("sought");
  setTimeout(()=>box.classList.remove("sought"),4000);
}
function render(items){
  const stage=$("stage");
  if(items.length){dropDraft();if(thinking){thinking.remove();thinking=null}}
  const stickT=stage.scrollHeight-stage.scrollTop-stage.clientHeight<80;
  const stickP=terminal.scrollHeight-terminal.scrollTop-terminal.clientHeight<60;
  for(const item of items){
    const value=typeof item.text==="string"?item.text:"",by=specialist(item.who);
    if(KOMETS.has(item.kind))komet(by);
    const before=transcript.lastElementChild;
    if(item.kind==="assistant"){
      endSteps();
      const box=add(transcript,"msg assistant",""),acts=document.createElement("div"),copy=document.createElement("button");rich(box,value);
      acts.className="acts";copy.type="button";copy.textContent="Copy";
      copy.addEventListener("click",()=>{navigator.clipboard.writeText(value).then(()=>{copy.textContent="Copied";setTimeout(()=>{copy.textContent="Copy"},1500)},()=>say("The browser did not allow copying."))});
      acts.appendChild(copy);box.appendChild(acts);answers.set(box,value);spokenAs(box,item);forkHere(acts,item);
      if(typeof item.event==="string")lastAnswer=acts;
    }
    else if(item.kind==="user"){
      endSteps();browserTurn=false;turnWords=value;const mine=add(transcript,"msg user",value);spokenAs(mine,item);
      lastMine=item.task!==true&&typeof item.event==="string"?{box:mine,event:item.event,value}:null;lastAnswer=null;
      /* What a task sent, not what the person typed just now: the gateway says which (komet/hub/tasks.py), the words never do. */
      if(item.task===true){const label=document.createElement("span");label.className="task-label";label.textContent="Task";mine.classList.add("by-task");mine.insertBefore(label,mine.firstChild)}
    }
    else if(item.kind==="thought"){thought(value);think(value,by)}
    else if(item.check===true){endSteps();checkMark=add(transcript,"msg note check",value);checkMark.setAttribute("role","status")}  /* KOMET's own second look (komet/hub/second.py) */
    else if(item.kind==="error"||item.kind==="note")add(transcript,"msg "+item.kind,value);
    else if(item.kind==="command"){stepCard(item,value,by);const words=typeof item.title==="string"&&item.title?item.title:"$ "+value;step(words,fresh);nowDetail.textContent=words}
    else if(item.kind==="output"){
      stepEnds(item,value,by);
      if(item.failed&&lastStep)lastStep.className="failed";
    }
    if(item.browser===true&&(item.kind==="tool"||item.kind==="result"))browserItem(item,value,fresh);
    if(item.kind==="file"||item.kind==="tool"){stepCard(item,value,by);step(value,fresh);nowDetail.textContent=value}
    else if(item.kind==="result"){stepEnds(item,value,by);if(item.failed&&lastStep)lastStep.className="failed"}
    if(by)for(let node=before?before.nextElementSibling:transcript.firstElementChild;node;node=node.nextElementSibling)node.classList.add("by");  /* what this item put there is the specialist's */
  }
  if(stickT)stage.scrollTop=stage.scrollHeight;
  if(stickP)terminal.scrollTop=terminal.scrollHeight;
}
function setContext(context){
  const box=$("context"),ok=context&&typeof context.used==="number"&&context.of>0;
  box.hidden=!ok;if(!ok)return;
  const share=Math.min(100,Math.round(100*context.used/context.of));
  $("context-fill").style.width=share+"%";$("context-bar").setAttribute("aria-valuenow",String(share));
  box.className=share>=60?"full":"";
  $("context-text").textContent="Context about "+share+"% full ("+Math.round(context.used/1000)+"K of "+Math.round(context.of/1024)+"K)"+(share>=60?". KOMET summarises the earlier part when it runs short.":"");
}
function setNow(status,isWorking,by){
  working=isWorking;stop.hidden=!isWorking;
  const failed=status==="error"||status==="stuck";
  $("now").hidden=!isWorking&&!failed&&status!=="paused";nowDetail.className=status==="stuck"?"long":"";
  if(!isWorking&&steps)steps.classList.remove("live");
  if(!isWorking)terminalStill();
  nowState.className=isWorking?"working":failed?"failed":"";
  nowState.textContent=isWorking?(specialist(by)?titled(by)+" working":"Working"):status==="paused"?"Stopped":status==="stuck"?"Stopped: it was going in circles":failed?"Stopped on an error":"Idle";
  if(isWorking&&checking&&!specialist(by))nowState.textContent="Checking its work";
  if(status==="stuck")nowDetail.textContent="KOMET repeated the same step without getting further and was stopped. Say what to do differently, or start a new conversation.";
  if(!isWorking&&!failed)nowDetail.textContent="";
  look(isWorking?"working":failed?"failed":"idle");
  offerAgain();
}
/* The line above a second look says that it is under way only while it is. */
let checkMark=null,checking=false,mayCheck=false;
function markChecks(data){
  checking=data.checking===true;mayCheck=data.check===true;
  for(const line of transcript.querySelectorAll(".msg.check")){
    const live=checking&&line===checkMark,words=live?"KOMET is checking its work":"KOMET's check of its work";
    line.classList.toggle("live",live);if(line.textContent!==words)line.textContent=words;
  }
}
async function checkAgain(id){
  if(busy)return;
  busy=true;send.disabled=true;say("");
  try{await call("POST","api/conversations/"+encodeURIComponent(id)+"/check",{});if(id===current){setNow("running",true);turnMarks.set(id,"working");poll();turns()}}
  catch(error){say(error.message)}finally{busy=false;send.disabled=false}
}
let missed="";
async function poll(){
  clearTimeout(timer);
  if(!current)return;
  const mine=++reading,id=current;
  try{
    const data=await call("GET","api/conversations/"+encodeURIComponent(id)+"/events?after="+next);
    if(mine!==reading||id!==current)return;
    if(missed&&note.textContent===missed)say("");  /* what the last look could not do is over; any other notice stays */
    missed="";
    const was=working;
    render(data.items||[]);seekNow((data.items||[]).length<500);next=data.next;markChecks(data);setNow(data.status,data.working===true,data.who);setContext(data.context);forkedFrom(data.forked);
    if(!$("title").textContent&&data.title)$("title").textContent=data.title;  /* opened before the project's own list was there */
    if(working)turnMarks.set(id,"working");else turnMarks.delete(id);  /* for when the person goes on to another one */
    if(working!==was)turns();
    if(working&&!watching)watchWriting();else if(!working)dropDraft();
    browserLive();  /* opens the feed, or ends it with the last picture and its time */
    $("files-title").textContent=data.project?"Project files":"Files";
    if((data.items||[]).length||was!==working)loadFiles();
    if(!(data.items||[]).length||data.items.length<500)fresh=true;
    if((data.items||[]).length>=500){timer=setTimeout(poll,50);return}
  }catch(error){if(mine===reading){say(error.message);missed=error.message}}
  if(current===id)timer=setTimeout(poll,working?1000:5000);
}
function open(id){
  const its=owners.get(id);
  if(its!==undefined&&its!==project){  /* a conversation brings its project with it, or none */
    project=its;shown=null;keepProject();
    for(const part of ["ph-note","ph-files-note","ph-files","ph-list"])$(part).textContent="";
    current=id;projectChosen();loadList().catch(()=>{});
  }
  fresh=false;dropDraft();$("crumb").hidden=!project;
  if(editing&&editing.id!==id)editLast(null);
  lastMine=lastAnswer=checkMark=null;checking=mayCheck=false;current=id;next=0;transcript.textContent="";terminalClear();browserClear();say("");setNow("idle",false);setContext(null);
  steps=null;lastStep=null;workShut=false;home(false);if(prefs.work!=="open"||small.matches)showWork(false);if(small.matches)side(false);
  $("title").textContent="";
  for(const button of talks()){button.setAttribute("aria-current",String(button.dataset.id===id));if(button.dataset.id===id)$("title").textContent=button.textContent}
  turnMarks.delete(id);markRows();
  loadFiles();poll();
}
async function loadList(){
  /* All of the account's, newest first; the hub gives a hundred. Only when there are more are the two lists asked for by themselves. */
  const at=project,all=(await call("GET","api/conversations")).conversations||[],many=all.length>=100;
  const free=many?(await call("GET","api/conversations?project=")).conversations||[]:all.filter(row=>!row.project);
  const its=!at?[]:many?(await call("GET","api/conversations?project="+encodeURIComponent(at))).conversations||[]:all.filter(row=>row.project===at);
  if(at!==project)return;  /* another project was pressed meanwhile: its own reading follows */
  for(const row of all.concat(free,its))owners.set(row.id,row.project||"");
  shown=its.length?its[0].id:null;
  if(!current)loadFiles();
  const now=new Date();
  rowMenu(null);listed.clear();listedOn=now.toDateString();
  $("ph-none").hidden=!project||its.length>0;$("list-empty").hidden=free.length>0;
  $("ph-list-title").textContent=its.length?"Conversations ("+its.length+")":"Conversations";
  /* The pinned ones first, then the rest by the day they were begun, newest first as the hub gives them. */
  for(const [box,rows] of [[list,free],[$("ph-list"),its]]){
    let word="";box.textContent="";
    for(const row of rows.filter(row=>row.pinned).concat(rows.filter(row=>!row.pinned))){
      const day=row.pinned?"Pinned":dayWord(row.created,now);
      if(day!==word){const head=document.createElement("li");head.className="group";head.textContent=word=day;box.appendChild(head)}
      listed.set(row.id,row);box.appendChild(listRow(row));
    }
  }
  markRows();
}
const talks=()=>document.querySelectorAll(".talks button[data-id]");  /* the rows of both lists */
/* The day a conversation was begun, by this device's own clock and calendar: days are not always 24 hours long. */
const listed=new Map();let listedOn="";
function dayWord(at,now){
  const day=new Date(now.getFullYear(),now.getMonth(),now.getDate()).getTime()/1000,before=new Date(now.getFullYear(),now.getMonth(),now.getDate()-1).getTime()/1000;
  return at>=day?"Today":at>=before?"Yesterday":"Earlier";
}
/* Which conversations KOMET is working in and which have ended a turn that was not looked at. One small question to the
   hub about all of them (GET /api/turns): often while there is work, seldom otherwise. The open one is being looked at. */
let turnMarks=new Map(),turnsTimer=null,turnsAsked=0;
async function turns(){
  clearTimeout(turnsTimer);
  if(app.hidden)return;
  const mine=++turnsAsked;let wait=15000;
  try{
    const data=await call("GET","api/turns");
    if(mine!==turnsAsked)return;
    turnMarks=new Map((data.working||[]).map(id=>[id,"working"]).concat((data.new||[]).map(id=>[id,"new"])));markRows();
    if((data.working||[]).length&&!document.hidden)wait=3000;
    if(listedOn&&listedOn!==new Date().toDateString()&&!rowAt&&!document.querySelector(".talks .rename"))await loadList();  /* past midnight: today is another day */
  }catch(error){if(mine!==turnsAsked)return}  /* the marks stay as they were */
  if(!app.hidden)turnsTimer=setTimeout(turns,wait);
}
function markRows(){
  for(const button of talks()){
    const id=button.dataset.id,what=id===current?"":turnMarks.get(id)||"",item=button.parentElement;
    item.classList.toggle("at-work",what==="working");item.classList.toggle("news",what==="new");
    const words=what==="working"?"KOMET is working in it":what==="new"?"something new in it":"";
    if(words){button.setAttribute("aria-label",button.textContent+", "+words);button.title=button.textContent+" ("+words+")"}
    else{button.removeAttribute("aria-label");button.title=button.textContent}
  }
  /* A project shows what goes on in its conversations, since they are not in the list below it. */
  const of=new Map();
  for(const [id,what] of turnMarks)if(id!==current&&owners.get(id)&&of.get(owners.get(id))!=="working")of.set(owners.get(id),what);
  for(const button of $("project").querySelectorAll("button[data-id]")){
    const what=of.get(button.dataset.id)||"",item=button.parentElement;
    item.classList.toggle("at-work",what==="working");item.classList.toggle("news",what==="new");
    if(what)button.setAttribute("aria-label",button.textContent+(what==="working"?", KOMET is working in it":", something new in it"));else button.removeAttribute("aria-label");
  }
}
document.addEventListener("visibilitychange",()=>{if(!document.hidden)turns()});
/* One conversation in the side list: its title, which opens it, and a button for its menu (rename, pin, delete). */
function listRow(row){
  const item=document.createElement("li"),button=document.createElement("button"),more=document.createElement("button"),name=row.title||"Conversation";
  button.type="button";button.dataset.id=row.id;button.textContent=name;button.title=name;
  button.setAttribute("aria-current",String(row.id===current));
  button.addEventListener("click",()=>open(row.id));
  more.type="button";more.className="more";more.title="Rename, pin or delete";more.appendChild($("dots").content.cloneNode(true));
  more.setAttribute("aria-label","Menu of the conversation "+name);more.setAttribute("aria-haspopup","menu");more.setAttribute("aria-expanded","false");
  more.addEventListener("click",()=>rowMenu(rowAt&&rowAt.more===more?null:{row,item,more}));
  /* The same menu where the row is pressed with the right button, held with a finger, or asked for with the menu key. */
  item.addEventListener("contextmenu",event=>{if(event.target.closest("input"))return;event.preventDefault();rowMenu({row,item,more,at:event})});
  item.appendChild(button);item.appendChild(more);return item;
}
async function submit(event){
  event.preventDefault();
  const value=text.value;
  if(!value.trim()||busy)return;
  busy=true;send.disabled=true;say("");
  try{
    if(editing)await forkBefore(editing.id,editing.event);  /* opens the fork; what follows sends the message there */
    let held=true;  /* with files, a new conversation is made first and the message follows the files */
    if(!current){held=chosen.length>0;const made=await call("POST","api/conversations",Object.assign({text:value},held?{send:false}:{},project?{project}:{},added.picked()?{tools:added.picked()}:{}));current=made.id;next=0;fresh=true;owners.set(made.id,project);home(false);$("crumb").hidden=!project;$("title").textContent=value.split("\n")[0].slice(0,120);await loadList()}
    if(held){
      while(chosen.length){  /* a file the person would not replace or keep stops the message: it may be about that file */
        if(await upload(current,chosen[0])===null)throw new Error("Nothing was sent: "+chosen[0].name+" was not added. Take it off the message, or send again and choose.");
        chosen.shift();chips();
      }
      await call("POST","api/conversations/"+encodeURIComponent(current)+"/messages",{text:value});
    }
    text.value="";grow();setNow("running",true);turnMarks.set(current,"working");poll();turns();
  }catch(error){
    const data=error.data||{};
    say(data.uncertain?error.message+" KOMET does not know whether the agent took it and has not sent it again. Look at the conversation before sending it again.":error.message);
    if(data.id&&!current){current=data.id;next=0;home(false);loadList().catch(()=>{});poll()}
  }finally{busy=false;send.disabled=false;text.focus()}
}
let systemTimer=null,elsewhere=false;  /* elsewhere: this window is on another device than KOMET */
async function system(){
  clearTimeout(systemTimer);
  const health=$("health"),line=$("health-text");
  try{
    const data=await call("GET","api/system");
    $("sys-engine").textContent=data.engine?"Ready":"Not reachable";
    const model=(data.models||[])[0];
    $("sys-model").textContent=model?model.name:(!data.ollama?"Ollama not reachable":data.model_state==="loading"?"Loading…":data.model_state==="failed"?"Did not load":data.model_state==="away"?"Off the graphics card for now":"Not loaded");
    $("sys-card").textContent=model&&model.size?Math.round(100*model.on_graphics_card/model.size)+"% of "+bytes(model.size):"–";
    $("sys-listen").textContent=data.listen===true?"Ready":data.listen===false?"Not reachable":"Off";
    $("sys-internet").textContent=data.internet===true?"On: public web addresses, through KOMET's proxy. The words of a web search go to Parallel, a search service":"Off";
    browserOn=data.browser===true;if(browserOn)$("tab-browser").hidden=false;
    $("sys-browser").textContent=browserOn?"On: KOMET's own browser, in the engine; its pages appear under Work":"Off";
    $("sys-remote").textContent=data.remote&&data.remote.on?"On: "+data.remote.address+" · your Tailscale network only":"Off";
    $("sys-team").textContent=data.team===true?"On: KOMET can hand work to a researcher, a coder, a writer and a reviewer; they report back to it":"Off";
    const counts=data.tasks_counts;
    $("sys-tasks").textContent=(data.tasks===true?"On: each account's own switch decides whether its tasks run":data.tasks===false?"Off: tasks are kept, none runs":"–")
      +(counts?" · "+counts.tasks+(counts.tasks===1?" task":" tasks")+", "+counts.accounts_on+(counts.accounts_on===1?" account lets":" accounts let")+" them run, "+counts.runs_in_a_day+(counts.runs_in_a_day===1?" run":" runs")+" in the last day":"");
    lowDisk(data.disk);
    const kept=data.backup;  /* made on the computer with komet-hub.sh backup, by hand or every day; the page only says when */
    $("sys-backup").textContent=kept?new Date(kept.made*1000).toLocaleString([], {weekday:"short",month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"})+" · "+(kept.encrypted?"encrypted":"not encrypted"):kept===null?"None noted yet":"–";
    const made=data.version;  /* a day without a time: read as a day here, or it would be the day before west of Greenwich */
    $("about-version").textContent=made?"KOMET of "+new Date(made.date+"T12:00:00").toLocaleDateString([],{year:"numeric",month:"long",day:"numeric"})+", version "+made.commit+(made.installed?"":", run from a checkout and not installed"):"The version is not noted. It is after the next start with komet-hub.sh up.";
    $("about-update").hidden=!made||!made.installed||elsewhere;
    $("sys-memory").textContent=data.memory_total?bytes(data.memory_used)+" of "+bytes(data.memory_total):"–";
    $("sys-load").textContent=typeof data.load==="number"?data.load.toFixed(1)+" on "+data.cores+" threads":"–";
    health.className=!data.engine||!data.ollama||data.model_state==="failed"?"bad":model||data.model_state==="away"?"good":"wait";
    line.textContent=!data.engine?"The agent engine is not reachable":!data.ollama?"The model server is not reachable":model?"Ready · "+model.name.replace(/:latest$/,""):data.model_state==="failed"?"The model did not load":data.model_state==="away"?"Ready · the model comes back with the next step":"Loading the model…";
  }catch(error){$("sys-engine").textContent="–";health.className="bad";line.textContent="KOMET is not answering"}
  /* every 5 seconds while the System page is looked at, otherwise four times a minute */
  if(!app.hidden)systemTimer=setTimeout(system,$("settings").open&&!document.querySelector('#settings-parts section[data-part="system"]').hidden?5000:15000);
}
/* One page. With no conversation open it is the sphere and the message box; with one, the conversation, and the
   terminal and files slide in beside it when KOMET works or when asked for. */
function home(is){forkedFrom(null);if(is&&editing)editLast(null);main.classList.toggle("home",is);$("head-more").hidden=is;if(is)$("title").textContent="";projectHome();size()}
/* The list on the left: on a small window it lies over the conversation, so it closes when something is chosen. The Work
   panel there (a phone) covers the whole page, so it never opens by itself: the Work button lights up and the person opens it. */
const small=matchMedia("(max-width:760px)"),over=matchMedia("(max-width:1100px)");  /* over: the Work panel lies over the conversation */
let sideShut=false;  /* the person hid the list while there was room for it: it then stays hidden when there is room again */
small.addEventListener("change",()=>side(!small.matches&&!sideShut));
function side(open){app.classList.toggle("narrow",!open);$("side-open").hidden=open;size()}
function showWork(open){
  $("workspace").hidden=!open;$("work-toggle").setAttribute("aria-pressed",String(open));
  if(open)$("work-toggle").classList.remove("fresh");
  size();browserLive();
}
function tab(name){
  for(const which of ["terminal","files","browser"]){$(which+"-panel").hidden=which!==name;$("tab-"+which).setAttribute("aria-selected",String(which===name))}
  $("workspace").classList.toggle("wide",name==="browser");size();browserLive();
}
function menuOpen(open){
  $("menu").hidden=!open;$("brand").setAttribute("aria-expanded",String(open));
  if(open){const first=$("menu").querySelector("button:not([hidden])");if(first)first.focus()}
}
function grow(){text.style.height="auto";text.style.height=Math.min(text.scrollHeight,224)+"px"}
/* The look: dark, grey or light, or whichever of dark and light the system is set to. The class on <html> chooses the
   colours in hub.css; the sphere is drawn here, so it is told the look's colour for its points. */
const lightSystem=matchMedia("(prefers-color-scheme: light)");
let orbTint="69,184,177",orbBad="240,131,122",orbSecond="226,169,92";
const triple=colour=>{const hit=/^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/.exec(colour.trim());return hit?hit.slice(1).map(x=>parseInt(x,16)).join(","):""};
const THEMES=[["dark","Dark"],["black","Black"],["grey","Gray"],["forest","Forest"],["plum","Plum"],["light","Light"],["paper","Paper"],["system","As the system"]];
const ACCENTS=[["theme","The theme's own"],["teal","Teal"],["green","Green"],["gold","Gold"],["orange","Orange"],["red","Red"],["pink","Pink"],["violet","Violet"],["blue","Blue"],["plain","Plain"]];
const FIGURES=[["sphere","Sphere"],["ring","Ring"],["wave","Wave"],["galaxy","Galaxy"]];
const LOOK={theme:"dark",accent:"theme",orb:"sphere",motion:"full",font:"sans",text:"normal",width:"normal",spacing:"normal",bubble:"round",terminal:"theme",code:"folded"};
/* The choices that are seen rather than read: a tile or a dot each, in its own colours, that answer to the arrow keys. */
function picks(){
  for(const box of document.querySelectorAll("[data-pick]")){
    const key=box.dataset.pick;
    for(const [value,label] of key==="theme"?THEMES:key==="accent"?ACCENTS:FIGURES){
      const button=document.createElement("button");
      button.type="button";button.dataset.value=value;button.setAttribute("role","radio");button.title=label;
      if(key==="accent"){button.className=value==="theme"?"own":"accent-"+value;button.setAttribute("aria-label",label)}
      else{
        if(key==="theme"){button.className="theme-"+value;const sample=document.createElement("span");sample.className="sample";sample.append(document.createElement("i"),document.createElement("i"),document.createElement("i"));button.appendChild(sample)}
        else button.appendChild(orbMark(false,value));
        const name=document.createElement("span");name.textContent=label;button.appendChild(name);
      }
      button.addEventListener("click",()=>setPref(key,value));box.appendChild(button);
    }
    box.addEventListener("keydown",event=>{
      const all=[...box.children],by={ArrowRight:1,ArrowDown:1,ArrowLeft:-1,ArrowUp:-1}[event.key];
      if(!by)return;
      event.preventDefault();const next=all[(all.indexOf(document.activeElement)+by+all.length)%all.length];next.focus();next.click();
    });
  }
}
function applyTheme(){
  const root=document.documentElement,want=prefs.theme==="system"?(lightSystem.matches?"light":"dark"):prefs.theme;
  for(const name of ["grey","light","black","paper","forest","plum"])root.classList.toggle("theme-"+name,want===name);
  root.classList.toggle("lit",want==="light"||want==="paper");
  for(const [name] of ACCENTS)if(name!=="theme")root.classList.toggle("accent-"+name,prefs.accent===name);
  const made=getComputedStyle(root);
  orbTint=made.getPropertyValue("--orb").trim()||orbTint;orbBad=made.getPropertyValue("--orb-bad").trim()||orbBad;orbSecond=triple(made.getPropertyValue("--warm"))||orbSecond;
}
function applyPrefs(){
  const root=document.documentElement;
  applyTheme();
  root.classList.toggle("text-small",prefs.text==="small");root.classList.toggle("text-large",prefs.text==="large");
  root.classList.toggle("motion-off",prefs.motion==="off");root.classList.toggle("motion-calm",prefs.motion==="calm");root.classList.toggle("no-thoughts",prefs.thoughts===false);
  root.classList.toggle("steps-hidden",prefs.steps==="hidden");
  for(const control of document.querySelectorAll("#settings [data-key]")){
    const value=prefs[control.dataset.key];
    if(control.type==="checkbox")control.checked=value===true;else control.value=String(value);
  }
  for(const [key,values] of [["font",["serif","round","mono"]],["width",["narrow","wide"]],["spacing",["tight","airy"]],["bubble",["square","line","colour"]]])
    for(const value of values)root.classList.toggle(key+"-"+value,prefs[key]===value);
  terminal.className=prefs.terminal==="theme"?"":"term-"+prefs.terminal;
  for(const field of document.querySelectorAll("[data-words]"))if(field!==document.activeElement)field.value=prefs[field.dataset.words]||"";
  for(const box of document.querySelectorAll("[data-pick]"))for(const button of box.querySelectorAll("button")){
    const on=button.dataset.value===prefs[box.dataset.pick];button.setAttribute("aria-checked",String(on));button.tabIndex=on?0:-1;
  }
  greet();stillMarks();micShown();
  if(prefs.work==="open"&&!small.matches)showWork(true);
  size();run();
}
async function loadSettings(){
  try{
    const data=await call("GET","api/settings");
    prefs=Object.assign(prefs,data.settings||{});
  }catch(error){/* the page works with what holds before anything is chosen */}
  applyPrefs();
}
async function setPref(key,value){
  const before=prefs[key];
  prefs[key]=value;applyPrefs();
  try{const data=await call("PUT","api/settings",{[key]:value});prefs=Object.assign(prefs,data.settings||{});$("settings-note").textContent=""}
  catch(error){prefs[key]=before;$("settings-note").textContent=error.message}
  applyPrefs();
}
/* The person's own words: kept when the field is left. */
for(const field of document.querySelectorAll("[data-words]"))field.addEventListener("change",()=>setPref(field.dataset.words,field.value.trim()));
$("look-reset").addEventListener("click",async()=>{
  const before=Object.assign({},prefs);Object.assign(prefs,LOOK);applyPrefs();
  try{prefs=Object.assign(prefs,(await call("PUT","api/settings",LOOK)).settings||{});$("settings-note").textContent="The look is as it came."}
  catch(error){prefs=before;$("settings-note").textContent=error.message}
  applyPrefs();
});
function openSettings(part){
  for(const section of document.querySelectorAll("#settings-parts section"))section.hidden=section.dataset.part!==part;
  for(const button of document.querySelectorAll("#settings-nav button"))button.setAttribute("aria-current",String(button.dataset.part===part));
  $("settings-note").textContent="";
  if(!$("settings").open)$("settings").showModal();
  system();tasksState();if(part==="system")healthLook();
}
async function start(){
  try{
    const me=await call("GET","api/me");
    await loadSettings();  /* before the page is shown, so it never appears in a look the person did not choose */
    signin.hidden=true;app.hidden=false;$("who").textContent=me.name;$("who-role").textContent=me.role==="admin"?"Administrator":"Member";
    hears=me.listen===true;$("listen-none").hidden=hears;$("listen-here").hidden=!hears;
    $("nav-advanced").hidden=$("nav-tools").hidden=me.role!=="admin";$("nav-update").hidden=me.role!=="admin"||me.remote===true;
    $("nav-remove").hidden=me.role!=="admin"||me.remote===true;  /* KOMET refuses it to others whatever the page shows */
    elsewhere=me.remote===true;$("password-form").hidden=me.remote===true;$("pw-remote").hidden=me.remote!==true;  /* from another device the password is not changed: KOMET refuses it there */
    more.folders({home:typeof me.home==="string"?me.home:"",remote:me.remote===true});
    project=prefs.project||"";  /* the project this account was looking at; loadProjects drops one that is gone */
    home(true);side(!small.matches&&!sideShut);applyPrefs();await loadProjects();await loadList();system();turns();newsAt=0;$("task-news").hidden=true;taskNews();text.focus();if(me.welcome===true)more.welcome(true);
  }catch(error){showSignin()}
}
$("signin-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const go=$("signin-go"),message=$("signin-note");
  go.disabled=true;message.textContent="";
  try{await call("POST","api/login",{name:$("name").value,password:$("password").value});$("password").value="";await start()}
  catch(error){message.textContent=error.message}
  finally{go.disabled=false}
});
$("signout").addEventListener("click",async()=>{begin();if(recorder)recorder.stop();try{await call("POST","api/logout",{})}catch(error){say(error.message)}current=null;showSignin()});
/* An empty page for the next message, in the project that is chosen if one is. The button at the top of the side list begins
   one outside any project; the one in a project's home begins one there. */
$("new").addEventListener("click",()=>{if(project){project="";shown=null;keepProject()}begin();projectChosen();loadList().catch(error=>say(error.message))});
$("project-add").addEventListener("click",()=>{$("projects-open").click();$("projects-name").focus()});
$("project-manage").addEventListener("click",()=>$("projects-open").click());
$("crumb").addEventListener("click",()=>chooseProject(project));
function begin(){added.forget();fresh=true;current=null;next=0;clearTimeout(timer);transcript.textContent="";terminalClear();browserClear();say("");setNow("idle",false);setContext(null);loadFiles();
  steps=null;lastStep=null;workShut=false;home(true);if(prefs.work!=="open"||small.matches)showWork(false);if(small.matches)side(false);
  for(const button of talks())button.setAttribute("aria-current","false");markRows();$("crumb").hidden=true;greet();text.focus()}
$("memory-open").addEventListener("click",()=>{$("memory-note").textContent="";$("memory").showModal();loadMemory()});
$("memory-close").addEventListener("click",()=>$("memory").close());
$("memory-give").addEventListener("change",event=>setMemory({give:event.target.checked}));
$("memory-take").addEventListener("change",event=>setMemory({take:event.target.checked}));
$("memory-add").addEventListener("submit",async event=>{
  event.preventDefault();
  const box=$("memory-text");
  try{await call("POST","api/memory",{text:box.value});box.value="";$("memory-note").textContent="";await loadMemory()}catch(error){$("memory-note").textContent=error.message}
});
$("memory-clear").addEventListener("click",async()=>{
  const button=$("memory-clear");
  if(button.dataset.sure!=="yes"){button.dataset.sure="yes";button.textContent="Forget everything: press again to confirm";setTimeout(()=>{button.dataset.sure="";button.textContent="Forget everything"},5000);return}
  button.dataset.sure="";button.textContent="Forget everything";
  try{await call("DELETE","api/memory");await loadMemory()}catch(error){$("memory-note").textContent=error.message}
});
$("tasks-open").addEventListener("click",()=>{$("tasks-note").textContent="";taskForm(null);$("tasks").showModal();loadTasks()});
$("tasks-close").addEventListener("click",()=>$("tasks").close());
$("tasks").addEventListener("close",()=>clearTimeout(tasksTimer));
$("tasks-auto").addEventListener("change",event=>setTasksAuto(event.target.checked));
$("set-tasks-auto").addEventListener("change",event=>setTasksAuto(event.target.checked));
$("tasks-kind").addEventListener("change",taskKind);
$("tasks-cancel").addEventListener("click",()=>{taskForm(null);$("tasks-note").textContent=""});
$("tasks-add").addEventListener("submit",async event=>{
  event.preventDefault();
  const kind=$("tasks-kind").value,schedule={kind,time:$("tasks-time").value},where=$("tasks-place").value,cut=where.indexOf(":"),hint=$("tasks-note");
  if(kind==="once")schedule.date=$("tasks-date").value;
  if(kind==="weekly")schedule.days=Array.from($("tasks-days").querySelectorAll("input")).filter(box=>box.checked).map(box=>Number(box.value));
  if(kind==="hours")schedule.every=Number($("tasks-every").value);
  const body={text:$("tasks-text").value,schedule,place:cut<0?"new":where.slice(0,cut)};
  if(cut>=0)body.target=where.slice(cut+1);
  try{
    if(taskEdit)await call("PUT","api/tasks/"+encodeURIComponent(taskEdit),body);
    else await call("POST","api/tasks",Object.assign(body,ZONE?{zone:ZONE}:{}));
    hint.textContent=taskEdit?"Saved.":"Added.";taskForm(null);await loadTasks();
  }catch(error){hint.textContent=error.message}
});
$("task-news-close").addEventListener("click",()=>{$("task-news").hidden=true});
$("task-news-open").addEventListener("click",async()=>{
  const where=newsWhere;$("task-news").hidden=true;
  if(where&&where!==current){await loadList().catch(()=>{});open(where)}else $("tasks-open").click();
});
document.addEventListener("visibilitychange",()=>{if(document.hidden){clearTimeout(newsTimer);newsTimer=null;clearTimeout(tasksTimer)}else{taskNews();if($("tasks").open)loadTasks()}});
$("projects-open").addEventListener("click",()=>{$("projects-note").textContent="";$("projects").showModal();loadProjects().then(startsIn)});
$("projects-close").addEventListener("click",()=>$("projects").close());
$("projects-add").addEventListener("submit",async event=>{
  event.preventDefault();
  try{
    const from=$("projects-start").value,about=$("projects-about").value,body={name:$("projects-name").value,about};
    if(from.startsWith("start:"))body.start=from.slice(6);
    if(from.startsWith("like:")){body.like=from.slice(5);if(!about.trim())delete body.about}  /* nothing written: the other's lines come along too */
    const made=await call("POST","api/projects",body);
    $("projects-start").value="";$("projects-name").value="";$("projects-about").value="";$("projects-note").textContent="";
    project=made.id;keepProject();if(current)begin();
    await loadProjects();await loadList();
    $("projects").close();  /* the new project's home is in front: its files can be added at once */
  }catch(error){$("projects-note").textContent=error.message}
});
$("files-all").addEventListener("click",()=>{
  if(queue||!place.id||!place.folder||!place.paths.length)return;
  $("files-all").disabled=true;
  toldAt=null;queue={id:place.id,folder:outputs+slash+place.folder,paths:place.paths.slice(),done:0,failed:[],last:null,timer:null};saveNext(null);
});
for(const id of ["preview-open","preview-save"])$(id).addEventListener("click",()=>{if(looking)pressed(fileName(looking.file.path))});
$("preview-pdf").addEventListener("click",savePdf);
$("preview-close").addEventListener("click",()=>$("preview").close());
$("preview").addEventListener("close",()=>{$("preview-body").textContent="";looking=null});
$("preview-page").addEventListener("click",()=>{if(looking)preview(looking.id,looking.file,!looking.asPage)});
$("mic").addEventListener("click",()=>dictate($("mic"),toBox));
$("try-mic").addEventListener("click",()=>dictate($("try-mic"),toTry));
$("settings").addEventListener("close",()=>{if(recorder&&$("try-mic").dataset.state==="listening")recorder.stop();$("try-text").textContent=""});
$("attach").addEventListener("click",()=>$("pick").click());
$("pick").addEventListener("change",event=>{choose(event.target.files);event.target.value="";text.focus()});
/* Files dropped on the page go with the next message; dropped on a project's home (not on its message box) they go
   into the project's folder at once. While files are held over the home, the place to drop them is marked. */
let dropMark=0;
function intoProject(event){return main.classList.contains("in-project")&&!(event.target instanceof Element&&event.target.closest("#dock"))}
$("app").addEventListener("dragover",event=>{
  if(!(event.dataTransfer&&Array.from(event.dataTransfer.types||[]).includes("Files")))return;
  event.preventDefault();
  main.classList.toggle("dropping",intoProject(event));clearTimeout(dropMark);dropMark=setTimeout(()=>main.classList.remove("dropping"),250);
});
$("app").addEventListener("drop",event=>{
  if(!(event.dataTransfer&&event.dataTransfer.files.length))return;
  event.preventDefault();main.classList.remove("dropping");
  if(intoProject(event))addToProject(event.dataTransfer.files);else{choose(event.dataTransfer.files);text.focus()}
});
$("ph-add").addEventListener("click",()=>$("ph-pick").click());
$("ph-pick").addEventListener("change",event=>{addToProject(event.target.files);event.target.value=""});
$("ph-new").addEventListener("click",()=>{$("dock").scrollIntoView({block:"nearest"});text.focus()});
$("ph-edit").addEventListener("click",()=>{parts.show("set");$("ph-tabs").scrollIntoView({block:"start"});$("ph-name-in").focus({preventScroll:true})});
$("stop").addEventListener("click",async()=>{if(!current)return;try{await call("POST","api/conversations/"+encodeURIComponent(current)+"/stop",{});poll()}catch(error){say(error.message)}});
$("bar").addEventListener("submit",submit);
text.addEventListener("keydown",event=>{if(event.key==="Enter"&&!event.isComposing&&event.shiftKey===(prefs.enter==="newline")){event.preventDefault();$("bar").requestSubmit()}});
text.addEventListener("input",grow);
$("brand").addEventListener("click",()=>menuOpen($("menu").hidden));
$("menu").addEventListener("click",event=>{if(event.target.closest("button"))menuOpen(false)});
document.addEventListener("click",event=>{if(!$("menu").hidden&&!$("brand-box").contains(event.target))menuOpen(false)});
$("brand-box").addEventListener("keydown",event=>{
  if($("menu").hidden)return;
  const items=Array.from($("menu").querySelectorAll("button:not([hidden])")),at=items.indexOf(document.activeElement);
  if(event.key==="ArrowDown"||event.key==="ArrowUp"){event.preventDefault();items[(at+(event.key==="ArrowDown"?1:items.length-1))%items.length].focus()}
});
$("settings-open").addEventListener("click",()=>openSettings("general"));
$("system-open").addEventListener("click",()=>openSettings("system"));
$("health").addEventListener("click",()=>openSettings("system"));
$("settings-close").addEventListener("click",()=>$("settings").close());
/* The account's own password. The page sends the one it has and the new one once; KOMET ends every sign-in of the account. */
$("password-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const note=$("pw-note"),go=$("pw-go");
  if($("pw-new").value!==$("pw-again").value){note.textContent="The two new passwords differ.";return}
  go.disabled=true;note.textContent="";
  try{
    await call("POST","api/password",{current:$("pw-current").value,new:$("pw-new").value});
    event.target.reset();$("settings").close();if(recorder)recorder.stop();current=null;showSignin();
    $("signin-note").textContent="The password is changed. Sign in with the new one.";
  }catch(error){note.textContent=error.message}
  finally{go.disabled=false}
});
$("settings-nav").addEventListener("click",event=>{const button=event.target.closest("button");if(button)openSettings(button.dataset.part)});
/* Remote access: the account's own sign-ins, under Account. KOMET tells when each was made and last used, which came
   through the remote door and which is this window; it never tells a token. One button ends the remote ones (a lost phone). */
async function loadSignIns(){
  const list=$("sign-ins-list"),note=$("sign-ins-note"),end=$("sign-ins-end");
  const day=at=>new Date(at*1000).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
  try{
    const rows=(await call("GET","api/sessions")).sessions||[];
    list.replaceChildren();
    for(const row of rows){
      const item=document.createElement("li"),when=document.createElement("span"),used=document.createElement("small");
      when.textContent="Signed in "+day(row.made);used.textContent="Last used "+day(row.used);when.appendChild(used);item.appendChild(when);
      for(const [is,word] of [[row.remote,"remote"],[row.this,"this one"]])if(is){const mark=document.createElement("em");mark.textContent=word;if(word==="remote")mark.className="far";item.appendChild(mark)}
      list.appendChild(item);
    }
    end.hidden=!rows.some(row=>row.remote);
  }catch(error){note.textContent=error.message}
}
$("settings-nav").addEventListener("click",event=>{const button=event.target.closest("button");if(button&&button.dataset.part==="account"){$("sign-ins-note").textContent="";loadSignIns()}});
$("sign-ins-end").addEventListener("click",async event=>{
  const note=$("sign-ins-note");event.target.disabled=true;
  try{
    const done=await call("POST","api/sessions/end-remote");
    note.textContent=done.ended===1?"1 remote sign-in was ended.":done.ended+" remote sign-ins were ended.";
    await loadSignIns();  /* from another device this window was one of them: KOMET asks for the sign-in again */
  }catch(error){note.textContent=error.message}
  finally{event.target.disabled=false}
});
/* Health (Settings, System) and the line above the message box when the disk is nearly full (komet/hub/health.py). What is
   wrong and what to type comes from KOMET as words and is put in as text. "Not now" holds until the page is loaded again. */
let diskLater=false;
function lowDisk(room){
  const low=!!room&&room.low===true&&!diskLater;
  if(low)$("low-disk-text").textContent="This computer has only "+Math.floor(room.free/1e9)+" GB of free space left. Below 20 GB, backups and updates can fail.";
  if($("low-disk").hidden===low){$("low-disk").hidden=!low;size()}
}
$("low-disk-later").addEventListener("click",()=>{diskLater=true;lowDisk(null)});
$("low-disk-more").addEventListener("click",()=>openSettings("system"));
const el=(tag,cls,words)=>{const node=document.createElement(tag);if(cls)node.className=cls;if(words)node.textContent=words;return node};
const HEALTH={good:"Good",look:"Look",wrong:"Wrong"};
async function healthLook(){
  const says=[$("health-says"),$("support-says")],lists=[$("health-lines"),$("support-lines")],again=$("health-again");
  again.disabled=true;for(const one of says)one.textContent="Looking…";
  try{
    const {lines}=await call("GET","api/health"),of=state=>lines.filter(line=>line.state===state).length;
    for(const list of lists)list.replaceChildren(...lines.map(line=>{
      const row=el("li",line.state in HEALTH?line.state:"look"),words=el("div");
      words.append(el("b","",line.name),el("p","",line.says));if(line.do)words.append(el("p","do",line.do));
      row.append(el("span","mark",HEALTH[line.state]||"Look"),words);return row;
    }));
    for(const one of says)one.textContent=of("wrong")?"KOMET is not well. What to do is under each part that is marked Wrong.":of("look")?"KOMET works. What is marked Look is worth seeing to.":lines.length?"KOMET is well.":"This KOMET cannot look at itself.";
  }catch(error){for(const list of lists)list.replaceChildren();for(const one of says)one.textContent=error.message}
  finally{again.disabled=false}
}
$("health-again").addEventListener("click",healthLook);

/* Delete everything. The page only asks: the list is made by a service on the computer, and so is the removal, after a
   question on the computer's own screen (komet/hub/removal.py). Every name in the list is put in as text. */
const REMOVE_GROUPS=[["Your data, the models and KOMET's folder",["volume","file"]],["Containers and their networks",["container","network"]],["Images in Docker",["image"]],
  ["Menu, command, services and remote access",["entry","window","unit","serve"]]];
let removeList=null,removeWait=null,removeTimer=null,removeCut=false;
function removeRows(rows){
  const list=document.createElement("ul");
  for(const row of rows){
    const item=document.createElement("li"),what=document.createElement("span"),name=document.createElement("small");
    what.textContent=row.words;name.textContent=row.name;what.appendChild(name);item.appendChild(what);
    if(row.size!==null){const size=document.createElement("b");size.textContent=bytes(row.size);item.appendChild(size)}
    list.appendChild(item);
  }
  return list;
}
function removeHead(level,text,size){
  const head=document.createElement(level),words=document.createElement("span");words.textContent=text;head.appendChild(words);
  if(size){const amount=document.createElement("span");amount.textContent=bytes(size);head.appendChild(amount)}
  return head;
}
const removeSum=rows=>rows.reduce((sum,row)=>sum+(row.size||0),0);
function showRemoval(){
  const box=$("remove-lists"),list=removeList;box.textContent="";
  box.appendChild(removeHead("h3","What goes, about "+bytes(removeSum(list.goes))));
  for(const [title,kinds] of REMOVE_GROUPS){
    const rows=list.goes.filter(row=>kinds.includes(row.kind));
    if(rows.length){box.appendChild(removeHead("h4",title,removeSum(rows)));box.appendChild(removeRows(rows.map(row=>({...row,words:row.words.charAt(0).toUpperCase()+row.words.slice(1)}))))}
  }
  box.appendChild(removeHead("h3","What stays"));box.appendChild(removeRows(list.stays.map(row=>({words:row.name,name:row.words,size:row.size}))));
  $("remove-keep").checked=false;$("remove-password").value="";$("remove-phrase").value="";$("remove-said").textContent="";removeCut=false;
  removeReady();if(!$("remove").open)$("remove").showModal();box.scrollTop=0;box.focus();
}
function removeReady(){
  const keep=$("remove-keep").checked;
  $("remove-kept").textContent=removeList?(keep?"Saved files (Outputs) and the backups in KOMET's folder are moved to "+removeList.kept+" first."
    :"Not ticked: saved files (Outputs) and the backups in KOMET's folder are deleted too."):"";
  $("remove-cancel").textContent=removeWait?"Close":"Cancel";  /* closing takes back nothing: the question on the screen is answered there */
  $("remove-go").disabled=!!removeWait||$("remove-phrase").value!=="DELETE KOMET"||!$("remove-password").value;
  for(const id of ["remove-keep","remove-password","remove-phrase"])$(id).disabled=!!removeWait;
}
async function loadRemoval(){
  clearTimeout(removeTimer);
  try{
    const data=await call("GET","api/removal"),last=data.last,ready=data.may&&data.on&&data.here,why=$("remove-why");
    why.textContent=ready?"":!data.may?"An administrator does this, at the computer KOMET runs on."
      :"This page cannot do it on this computer, because the switches' service is "+(data.on?"not running":"not turned on")+". In a terminal there: komet-hub.sh remove-everything";
    why.hidden=ready;$("remove-look").disabled=!ready||!!removeWait;
    if(removeWait&&last&&last.id===removeWait.id&&!switchGoing(last)){
      const ended=removeWait;removeWait=null;$("remove-look").disabled=!ready;
      if(ended.what==="list"){
        $("remove-note").textContent=last.state==="done"?"":last.text;
        if(last.state==="done"&&data.list){removeList=data.list;showRemoval()}
        return;
      }
      removeCut=last.state==="busy";
      $("remove-said").textContent=removeCut?"KOMET is working in a conversation. Nothing was deleted. Wait until it has finished, or press Delete everything again to cut it off.":last.text;
      removeReady();return;
    }
    if(removeWait&&removeWait.what!=="list")$("remove-said").textContent=last&&last.id===removeWait.id&&last.state==="asking"
      ?"Waiting for your answer on the computer's screen: Allow or Not now. No answer within 90 seconds means no."
      :last&&last.id===removeWait.id&&removeWait.asked?"KOMET is being deleted. This page stops answering now; the computer's screen says when it is done.":"Looking whether KOMET can be deleted now…";
    if(removeWait&&last&&last.id===removeWait.id&&last.state==="asking")removeWait.asked=true;
  }catch(error){
    if(removeWait&&removeWait.asked){  /* it does not answer any more: that is the removal */
      $("remove-said").textContent="KOMET has stopped and is being deleted. The computer's screen says when it is done, and a file in your home folder has the whole list. You can close this window.";return;
    }
    $(removeWait&&removeWait.what!=="list"?"remove-said":"remove-note").textContent=error.message;removeWait=null;removeReady();return;
  }
  if(removeWait&&!app.hidden)removeTimer=setTimeout(loadRemoval,1500);
}
async function askRemoval(what,more){
  const line=$(what==="list"?"remove-note":"remove-said");
  removeWait={what};removeReady();$("remove-look").disabled=true;line.textContent=what==="list"?"Looking at what belongs to KOMET on this computer. This can take a minute…":"Asking…";
  try{removeWait.id=(await call("POST","api/removal",Object.assign({do:what},more||{}))).id;removeTimer=setTimeout(loadRemoval,700)}
  catch(error){removeWait=null;line.textContent=error.message;$("remove-look").disabled=false;removeReady()}
}
$("settings-nav").addEventListener("click",event=>{const button=event.target.closest("button");if(button&&button.dataset.part==="remove"){if(!removeWait)$("remove-note").textContent="";loadRemoval()}});
$("remove-look").addEventListener("click",()=>askRemoval("list"));
$("remove-form").addEventListener("input",removeReady);
$("remove-form").addEventListener("submit",event=>{
  event.preventDefault();if($("remove-go").disabled)return;
  const more={list:removeList.at,phrase:$("remove-phrase").value,password:$("remove-password").value};if(removeCut)more.stop=true;
  askRemoval($("remove-keep").checked?"keep":"all",more);
});
$("remove-cancel").addEventListener("click",()=>$("remove").close());
$("remove-close").addEventListener("click",()=>$("remove").close());
$("remove").addEventListener("close",()=>{$("remove-password").value="";$("remove-phrase").value="";removeReady()});
/* The install's switches, under Switches. The page asks komet-core, komet-core asks a service on the computer, and that
   makes the change and restarts KOMET: so the page asks every two seconds what became of it, and KOMET not answering in
   between is part of it. A change is asked for once and never again by itself. For what lets the agent reach more the
   service first asks on the computer's screen; the page only says that it waits for that. */
const switchGoing=last=>last.state==="working"||last.state==="asking";
const SWITCH_NAMES={internet:"the internet",browser:"the browser",team:"specialists",tasks:"tasks",context:"how much KOMET reads at a time",loaded:"how long the model stays loaded",model:"the model"};
let switchState=null,switchTimer=null,switchWait=null,switchWant=null;
const switchControls=()=>document.querySelectorAll("#settings [data-switch]");
function switchWords(word,value){return word==="model"?"Changing the model":word==="loaded"?"Changing "+SWITCH_NAMES[word]:value==="on"?"Turning "+SWITCH_NAMES[word]+" on":value==="off"?"Turning "+SWITCH_NAMES[word]+" off":"Changing "+SWITCH_NAMES[word]+" to "+value.toUpperCase()}
/* What became of a change is said where it was asked for: Advanced has two of these controls, Switches the others. */
function switchNote(){return $("advanced").hidden?$("switches-note"):$("advanced-switch")}
function showSwitches(ended){
  const data=switchState;if(!data)return;
  for(const control of switchControls()){
    const word=control.dataset.switch,want=switchWait||switchWant,value=want&&want.word===word?want.value:data.values[word];
    if(control.type==="checkbox")control.checked=value==="on";else control.value=value;
    control.disabled=!data.may||!data.on||!data.here||!!switchWait||!!switchWant;
  }
  const why=$("switches-why");
  why.textContent=data.may&&data.on&&data.here?"":!data.may?"An administrator changes these, at the computer KOMET runs on."
    :!data.on?"To change them here, run this once on the computer: komet-hub.sh switches on. Until then: komet-hub.sh internet on, and so on."
    :"The service that makes the change is not running on this computer. Change them there: komet-hub.sh internet on, and so on.";
  why.hidden=!why.textContent;$("advanced-why").textContent=why.textContent.replace("internet on, and so on","help");$("advanced-why").hidden=why.hidden;
  more.switched(data,ended);
}
async function loadSwitches(){
  clearTimeout(switchTimer);
  try{
    switchState=await call("GET","api/switches");const last=switchState.last;
    if(!switchWait&&last&&switchGoing(last))switchWait={id:last.id,word:last.word,value:last.value,since:Date.now()};  /* asked for in another window */
    if(switchWait&&last&&last.id===switchWait.id&&!switchGoing(last)){
      const ended=switchWait;switchWait=null;
      switchNote().textContent=last.state==="busy"?"":last.text;
      showSwitches(last.state);system();
      if(last.state==="busy"){
        const sure=await ask("KOMET is working",switchWords(ended.word,ended.value)+" restarts KOMET and cuts off the answer it is working on. Do it now?",
          [{key:"stop",label:"Stop and change",kind:"danger"},{key:null,label:"Leave it"}]);
        if(sure==="stop")return changeSwitch(ended.word,ended.value,ended.password,true);
        switchNote().textContent="Nothing was changed.";
      }
      return;
    }
    if(switchWait)switchNote().textContent=last&&last.id===switchWait.id&&last.state==="asking"
      ?"Waiting for your answer on the computer's screen: Allow or Not now. No answer within 90 seconds means no."
      :switchWords(switchWait.word,switchWait.value)+"…";
  }catch(error){
    if(!switchWait){switchNote().textContent=error.message;return}
    if(!app.hidden)switchNote().textContent=switchWords(switchWait.word,switchWait.value)+"… KOMET is restarting.";
  }
  showSwitches();
  if(!switchWait||app.hidden)return;
  if(Date.now()-switchWait.since>20*60*1000){switchWait=null;switchNote().textContent="KOMET has not said what became of it. Look at the computer: komet-hub.sh status";showSwitches();return}
  switchTimer=setTimeout(loadSwitches,2000);
}
async function changeSwitch(word,value,password,stop){
  switchWant={word,value};showSwitches();switchNote().textContent=switchWords(word,value)+"…";
  try{
    const made=await call("POST","api/switches",Object.assign({word,value},password?{password}:{},stop?{stop:true}:{}));
    switchWait={id:made.id,word,value,password,since:Date.now()};switchWant=null;switchTimer=setTimeout(loadSwitches,1000);
  }catch(error){switchWant=null;switchNote().textContent=error.message}
  showSwitches();
}
function switchAsk(word){  /* the password again, for what lets the agent reach more */
  $("switch-sure").hidden=!word;$("switch-password").value="";
  if(word){$("switch-sure-text").textContent="Your password, to turn "+SWITCH_NAMES[word]+" on. The computer then asks once more on its own screen.";$("switch-password").focus()}
}
$("settings-nav").addEventListener("click",event=>{const button=event.target.closest("button");if(button&&button.dataset.part==="switches"){if(!switchWait)switchNote().textContent="";switchWant=null;switchAsk("");loadSwitches()}});
const more=window.KometMore({call,ask,bytes,change:(word,value)=>changeSwitch(word,value,"",false),changing:()=>!!switchWait||!!switchWant,health:()=>healthLook(),
  ready:()=>!!switchState&&switchState.may&&switchState.on&&switchState.here,folderHere:()=>inWindow?place.folder:"",write:words=>{text.value=words;grow();text.focus()}});
const added=window.KometTools({call,ask,current:()=>current,project:()=>project,fresh:()=>$("new").click(),write:words=>{text.value=words;grow();text.focus()}});
window.KometKontext({call,project:()=>project,working:()=>working,settings:part=>openSettings(part),
  begin:(where,ids,words)=>{if(where&&where===project)begin();else $("new").click();added.begin(ids);text.value=words;grow();text.focus()}});
$("settings-nav").addEventListener("click",event=>{
  const button=event.target.closest("button"),part=button?button.dataset.part:"";
  if(part==="support")more.support();
  if(part==="tools")added.tools();
  if(part==="update")added.update();
  if(part==="advanced"){if(!switchWait)switchNote().textContent="";switchWant=null;switchAsk("");more.advanced();loadSwitches()}
});
$("switch-cancel").addEventListener("click",()=>{switchWant=null;switchAsk("");showSwitches()});
$("switch-sure").addEventListener("submit",event=>{event.preventDefault();const want=switchWant,password=$("switch-password").value;switchAsk("");if(want)changeSwitch(want.word,want.value,password,false)});
$("settings-parts").addEventListener("change",event=>{
  const word=event.target.dataset.switch;if(!word||!switchState)return;
  const value=event.target.type==="checkbox"?(event.target.checked?"on":"off"):event.target.value;
  if(switchState.wider.includes(word+" "+value)){switchNote().textContent="";switchWant={word,value};showSwitches();switchAsk(word)}
  else changeSwitch(word,value,"",false);
});
$("settings-parts").addEventListener("change",event=>{
  const control=event.target,key=control.dataset.key;
  if(key)setPref(key,control.type==="checkbox"?control.checked:control.value);
});
$("work-toggle").addEventListener("click",()=>{const open=$("workspace").hidden;workShut=!open;showWork(open)});
$("work-close").addEventListener("click",()=>{workShut=true;showWork(false)});
$("tab-terminal").addEventListener("click",()=>tab("terminal"));
$("tab-files").addEventListener("click",()=>tab("files"));
$("tab-browser").addEventListener("click",()=>tab("browser"));
$("side-close").addEventListener("click",()=>sideBy(false));
$("side-open").addEventListener("click",()=>sideBy(true));
function sideBy(open){if(!small.matches)sideShut=!open;side(open)}  /* the person's own word about the list */
/* The menu of one conversation: from its row in the side list, or from the head of the open one. There is one menu on the
   page; it is put beside the button that asked for it or where the row was pressed, higher when there is no room below.
   `rowAt` is what it is open for: the conversation, the element its name is in, and the button. */
let rowAt=null;
$("head-more").appendChild($("dots").content.cloneNode(true));
$("head-more").addEventListener("click",()=>{
  if(!current)return;
  if(rowAt&&rowAt.head){rowMenu(null);return}
  rowMenu({row:listed.get(current)||{id:current,title:$("title").textContent,pinned:false,project:owners.get(current)||null},item:$("head"),more:$("head-more"),head:true});
});
function rowBack(at){const to=at.head?$("head-more"):rowButton(at.row.id,"more");if(to&&!to.hidden)to.focus()}
function rowMenu(at,back){
  const menu=$("row-menu"),was=rowAt;
  if(was){was.more.setAttribute("aria-expanded","false");was.item.classList.remove("chosen")}
  rowAt=at;menu.hidden=!at;
  if(!at){if(back&&was&&was.more.isConnected)was.more.focus();return}
  at.more.setAttribute("aria-expanded","true");at.item.classList.add("chosen");
  $("row-pin").textContent=at.row.pinned?"Unpin":"Pin to top";
  $("row-move").hidden=!movesTo(at.row).length;$("row-out").hidden=!at.row.project;
  const box=at.at&&(at.at.clientX||at.at.clientY)?{left:at.at.clientX,top:at.at.clientY,bottom:at.at.clientY}:at.more.getBoundingClientRect(),tall=menu.offsetHeight,wide=menu.offsetWidth;
  menu.style.top=Math.max(8,box.bottom+tall+12>innerHeight?box.top-tall-4:box.bottom+4)+"px";
  menu.style.left=Math.max(8,Math.min(box.left,innerWidth-wide-8))+"px";
  $("row-rename").focus();
}
function rowButton(id,which){for(const button of talks())if(button.dataset.id===id)return which==="more"?button.nextElementSibling:button;return null}
/* Another name, written in the row itself: Enter or leaving the field keeps it, Esc leaves the old one. */
function renameRow(at){
  const {row,item}=at;
  const box=document.createElement("input");let over=false;
  box.className="rename";box.value=row.title||"";box.maxLength=80;box.autocomplete="off";box.setAttribute("aria-label","A name for this conversation");
  item.classList.add("renaming");item.appendChild(box);box.focus();box.select();
  async function end(keep,back){
    if(over)return;over=true;
    const title=box.value.trim();
    item.classList.remove("renaming");box.remove();
    if(keep&&title&&title!==row.title){
      try{
        const made=await call("PUT","api/conversations/"+encodeURIComponent(row.id),{title});
        if(current===row.id)$("title").textContent=made.title;
        await loadList();
      }catch(error){say(error.message)}
    }
    if(back)rowBack(at);
  }
  box.addEventListener("keydown",event=>{
    if(event.isComposing)return;
    if(event.key==="Enter"){event.preventDefault();end(true,true)}
    else if(event.key==="Escape"){event.preventDefault();event.stopPropagation();end(false,true)}
  });
  box.addEventListener("blur",()=>{if(document.hasFocus())end(true,false)});  /* another window in front for a moment ends nothing */
}
async function pinRow(at){
  const {row}=at;
  try{await call("PUT","api/conversations/"+encodeURIComponent(row.id),{pinned:!row.pinned});say("");await loadList();rowBack(at)}
  catch(error){say(error.message)}
}
/* Fork chat (komet/hub/forks.py): a copy of the conversation to go on from in another way, opened at once. From the menu
   all of it is copied, beside one of KOMET's answers all up to that answer. One at a time: a copy takes a moment. */
let forking=false;
async function fork(id,event){
  if(forking)return;
  forking=true;say("Copying the conversation...");
  try{
    const made=await call("POST","api/conversations/"+encodeURIComponent(id)+"/fork",event?{event}:{});
    await loadList();open(made.id);text.focus();
    if(made.left)say(made.left===1?"One file could not be copied.":made.left+" files could not be copied.");
  }catch(error){say(error.message)}finally{forking=false}
}
function forkHere(acts,item){
  if(typeof item.event!=="string")return;  /* a specialist's answer: its conversation is not the person's */
  const id=current,button=document.createElement("button");
  button.type="button";button.className="fork-here";button.textContent="Fork from here";button.title="Copy the conversation up to this answer and go on from there";
  button.addEventListener("click",()=>fork(id,item.event));acts.appendChild(button);
}
/* Try again, under KOMET's last answer, and Edit, under the person's last message. The engine cannot take back what was
   said without the risk of losing it, so both ask in a fork that ends before that message, and this conversation stays. */
async function forkBefore(id,event){
  say("Copying the conversation up to that message...");
  const made=await call("POST","api/conversations/"+encodeURIComponent(id)+"/fork",{before:event});
  editing=null;$("editing").hidden=true;  /* the words stay in the box until they are sent */
  await loadList();open(made.id);
}
/* What was said, as a file to keep: a plain download, which KOMET's own window saves like any other. */
function exportRow(at){const link=document.createElement("a");link.href="api/conversations/"+encodeURIComponent(at.row.id)+"/export";link.setAttribute("download","");link.click()}
function offerAgain(){
  const at=current&&!working&&lastMine?current+" "+lastMine.event+" "+(lastAnswer?1:0)+(mayCheck?1:0):"";
  if(at===offeredFor)return;  /* looked at every few seconds: the buttons keep their focus */
  offeredFor=at;for(const node of offered)node.remove();offered=[];
  if(!at)return;
  const mine=lastMine,id=current,button=(name,title,does)=>{const made=document.createElement("button");made.type="button";made.textContent=name;made.title=title;made.addEventListener("click",does);return made};
  const row=document.createElement("div");row.className="acts mine";
  row.appendChild(button("Edit","Change this message and ask again in a fork; this conversation stays as it is",()=>editLast({id,event:mine.event,value:mine.value})));
  mine.box.parentElement.insertBefore(row,mine.box.nextElementSibling);offered.push(row);
  if(lastAnswer){const again=button("Try again","Ask the same again in a fork; this answer stays here",()=>askAgain(id,mine));again.className="try-again";lastAnswer.appendChild(again);offered.push(again);
    if(mayCheck){const check=button("Check again","KOMET looks at the files it made once more, against your words, and puts right what it finds",()=>checkAgain(id));check.className="check-again";lastAnswer.appendChild(check);offered.push(check)}}
  else row.appendChild(button("Try again","Ask the same again in a fork; this conversation stays as it is",()=>askAgain(id,mine)));  /* stopped, or failed, before there was an answer */
}
async function askAgain(id,mine){
  if(busy||forking)return;
  forking=true;busy=true;send.disabled=true;
  try{
    await forkBefore(id,mine.event);
    try{await call("POST","api/conversations/"+encodeURIComponent(current)+"/messages",{text:mine.value})}
    catch(error){if(!text.value&&!(error.data||{}).uncertain){text.value=mine.value;grow()}throw error}
    setNow("running",true);turnMarks.set(current,"working");poll();turns();
  }catch(error){say(error.message)}finally{forking=false;busy=false;send.disabled=false}
}
function editLast(what){
  if(what&&text.value.trim()&&!editing){say("There is something in the message box. Send it or clear it first.");return}
  if(!what&&editing&&text.value===editing.value){text.value="";grow()}
  editing=what;$("editing").hidden=!what;
  if(what){text.value=what.value;grow();text.focus()}
}
$("editing-stop").addEventListener("click",()=>{text.value="";grow();editLast(null);text.focus()});
function forkedFrom(from){
  const box=$("forked"),said=from?JSON.stringify([from.title,from.id,from.part]):"";
  if(box.dataset.said===said)return;  /* read again every second while KOMET works: the button keeps its focus */
  box.dataset.said=said;box.textContent="";box.hidden=!from;
  if(!from)return;
  box.appendChild(document.createTextNode("Forked from "));
  if(from.id){const back=document.createElement("button");back.type="button";back.textContent=from.title;back.addEventListener("click",()=>open(from.id));box.appendChild(back)}
  else box.appendChild(document.createTextNode(from.title+", which was deleted since"));
  if(from.part)box.appendChild(document.createTextNode(", up to a point in it. The files are as they were when it was forked, not as they were at that point."));
}
/* Move to project, and Take out of the project (komet/hub/moves.py). The window says what happens to the files, what
   changes and what does not, before anything is done; it stays open until the hub has answered. */
let movingRow=null;
function movesTo(row){return projects.filter(one=>!one.archived&&one.id!==row.project)}
function moveRow({row},out){
  const box=$("move"),pick=$("move-to"),says=$("move-says");
  if(box.open)return;
  movingRow={row,out};
  $("move-title").textContent=out?"Take out of the project":"Move to project";$("move-go").textContent=out?"Take out":"Move";
  $("move-name").textContent=row.title||"Conversation";$("move-note").textContent="";$("move-go").disabled=$("move-cancel").disabled=false;
  pick.hidden=pick.previousElementSibling.hidden=out;pick.textContent="";
  for(const one of movesTo(row)){const option=document.createElement("option");option.value=one.id;option.textContent=one.name;pick.appendChild(option)}
  const files=!row.project?"Its files are copied into a folder named after it in the project's folder. Nothing that is there is written over."
    :"All files stay in the project it leaves, also those this conversation made. Download first what you need from there.";
  const works=out?"KOMET then works in a new, empty folder that belongs to this conversation alone. The project's rules no longer hold in it."
    :"KOMET then works in the project's folder with the project's other conversations, and is told the project's rules with your next message. The project's Brain, if it is on, learns from what no project has learned from yet.";
  says.textContent="";
  for(const line of [files,works,"What was said stays, and so do its name, pin and tasks. Internet, browser and specialists stay as they were when the conversation began.",
    "A program KOMET left running in it does not move along. If you still need it, ask KOMET to start it again.",
    "How: KOMET makes a whole copy first and lets go of the old place only when the new one has proved complete. If anything fails, the conversation stays where it is."]){
    const item=document.createElement("li");item.textContent=line;says.appendChild(item)}
  box.showModal();(out?$("move-cancel"):pick).focus();
}
$("move-cancel").addEventListener("click",()=>$("move").close());
$("move").addEventListener("cancel",event=>{if($("move-go").disabled)event.preventDefault()});  /* on its way: the answer is waited for */
$("move-go").addEventListener("click",async()=>{
  const {row,out}=movingRow,note=$("move-note"),was=current;
  $("move-go").disabled=$("move-cancel").disabled=true;note.textContent=out?"Taking it out...":"Moving...";
  try{
    const made=await call("POST","api/conversations/"+encodeURIComponent(row.id)+"/move",{project:out?null:$("move-to").value});
    owners.set(row.id,made.project);$("move").close();
    await loadProjects();await loadList();
    if(was===row.id&&current===row.id){open(row.id);say(made.files?"Moved. Its files are in the project's folder "+made.files+".":out?"Taken out of the project.":"Moved.")}
  }catch(error){note.textContent=error.message;$("move-go").disabled=$("move-cancel").disabled=false}
});
/* Deleting asks first and names the conversation. One that KOMET is working in is only deleted after a second question:
   the hub refuses it until the request says to stop the work. */
async function deleteRow({row}){
  const name=row.title||"Conversation",cancel={key:null,label:"Cancel"},address="api/conversations/"+encodeURIComponent(row.id);
  if(await ask("Delete this conversation?",name+(row.project?": it is deleted for good. The project's files stay.":": it is deleted for good, with the files KOMET made in it."),
    [{key:"delete",label:"Delete",kind:"danger"},cancel])!=="delete")return;
  try{
    try{await call("DELETE",address)}
    catch(error){
      if(!(error.data&&error.data.working===true))throw error;
      if(await ask("KOMET is working in it","KOMET is still working in "+name+". Stop the work and delete the conversation?",[{key:"stop",label:"Stop and delete",kind:"danger"},cancel])!=="stop")return;
      await call("DELETE",address+"?working=stop");
    }
    if(current===row.id)begin();
    await loadList();loadProjects();
  }catch(error){say(error.message)}
}
for(const [id,does] of [["row-rename",renameRow],["row-pin",pinRow],["row-fork",at=>fork(at.row.id)],["row-move",at=>moveRow(at,false)],["row-out",at=>moveRow(at,true)],["row-export",exportRow],["row-delete",deleteRow]])$(id).addEventListener("click",()=>{const at=rowAt;rowMenu(null,true);if(at)does(at)});
$("row-menu").addEventListener("keydown",event=>{
  const items=Array.from($("row-menu").querySelectorAll("button:not([hidden])")),at=items.indexOf(document.activeElement);
  const to={ArrowDown:(at+1)%items.length,ArrowUp:(at+items.length-1)%items.length,Home:0,End:items.length-1}[event.key];
  if(to!==undefined){event.preventDefault();items[to].focus()}else if(event.key==="Tab"){event.preventDefault();rowMenu(null,true)}
});
document.addEventListener("pointerdown",event=>{if(rowAt&&!$("row-menu").contains(event.target)&&!rowAt.more.contains(event.target))rowMenu(null)});
for(const box of [list,$("stage")])box.addEventListener("scroll",()=>rowMenu(null));
addEventListener("resize",()=>rowMenu(null));

/* Finding: a small window with one field over what it found. Conversations and projects come from the hub (the account's
   own, by title and name); the actions are the page's. The field keeps the keyboard and says which row is chosen. */
let findAt=0,findRows=[],findOn=-1,findWaits=false,findGo=false,findTimer=null;
function findActions(){
  const made=[
    {label:"New conversation",keys:"Ctrl Shift O",go:()=>$("new").click()},
    {label:"Kontext: plan a prompt",also:"idea brainstorm tools prompt help",go:()=>$("kontext-open").click()},
    {label:"Settings",keys:"Ctrl ,",go:()=>openSettings("general")},
  ];
  /* What the menu under KOMET holds is here too, whatever it holds: its own buttons are pressed. */
  for(const button of $("menu").querySelectorAll("button:not([hidden])"))if(!["settings-open","signout"].includes(button.id))made.push({label:button.textContent.trim(),go:()=>button.click()});
  for(const [theme,name] of THEMES){const label=theme==="system"?"Look: same as the system":name+" look";
    made.push({label,also:"theme appearance colours",mark:prefs.theme===theme?"Chosen":"",go:async()=>{await setPref("theme",theme);if($("settings-note").textContent)say($("settings-note").textContent)}})}
  made.push({label:$("workspace").hidden?"Show the Work panel":"Hide the Work panel",also:"terminal files browser",go:()=>$("work-toggle").click()});
  made.push({label:app.classList.contains("narrow")?"Show the side list":"Hide the side list",also:"sidebar history",go:()=>sideBy(app.classList.contains("narrow"))});
  made.push({label:"Add files to the message",also:"attach upload",go:()=>$("attach").click()});
  if(working&&current)made.push({label:"Stop KOMET",also:"halt cancel",go:()=>stop.click()});
  made.push({label:"Keyboard shortcuts",also:"keys help",go:()=>openSettings("shortcuts")},{label:"Sign out",go:()=>$("signout").click()});
  return made;
}
/* A conversation of another project than the chosen one brings its project with it, so the side list shows where it is. */
async function openFound(row){
  const its=row.project||"";
  seek=row.event?{id:row.id,event:row.event}:null;
  owners.set(row.id,its);open(row.id);$("title").textContent=row.title;text.focus();
  try{await loadList()}catch(error){say(error.message)}
}
async function findNow(){
  const mine=++findAt,typed=$("find-text").value,words=typed.toLowerCase().split(/\s+/).filter(Boolean);
  let data={},failed="";
  try{data=await call("GET","api/search?q="+encodeURIComponent(typed))}catch(error){failed=error.message}
  if(mine!==findAt||!$("find").open)return;
  findWaits=false;
  const day=at=>new Date(at*1000).toLocaleDateString([], {month:"short",day:"numeric"}),named=id=>{const found=projects.find(row=>row.id===id);return found?found.name+" · ":""};
  const dayOf=at=>{const read=when({at});return isNaN(read)?"":day(read/1000)};
  const talks=(data.conversations||[]).slice(0,words.length?20:7).map(row=>({label:row.title||"Conversation",note:named(row.project)+day(row.created),go:()=>openFound(row)}));
  const spoken=(data.said||[]).map(row=>({label:row.title||"Conversation",note:named(row.project)+(row.task?"Task":row.who==="you"?"You":"KOMET")+" · "+dayOf(row.at),excerpt:row.excerpt||[],go:()=>openFound(row)}));
  const places=(data.projects||[]).map(row=>({label:row.name,note:"Project",go:()=>chooseProject(row.id)}));
  const acts=findActions().filter(row=>words.every(word=>(row.label+" "+(row.also||"")).toLowerCase().includes(word)));
  const parts=[[words.length?"Conversations":"Recent",talks],["Projects",places],["In what was said",spoken]];
  /* An action whose name begins with what was typed stands first: "set" and Enter opens Settings. */
  if(words.length&&acts.some(row=>row.label.toLowerCase().startsWith(typed.trim().toLowerCase())))parts.unshift(["Actions",acts]);else parts.push(["Actions",acts]);
  const box=$("find-list");box.textContent="";box.scrollTop=0;findRows=[];
  parts.forEach(([word,rows],number)=>{
    if(!rows.length)return;
    const group=document.createElement("div"),head=document.createElement("div");
    group.setAttribute("role","group");head.id="find-head-"+number;head.className="find-head";head.textContent=word;group.setAttribute("aria-labelledby",head.id);group.appendChild(head);
    for(const row of rows){
      const at=findRows.length,line=document.createElement("div"),label=document.createElement("span"),note=document.createElement("small");
      line.id="find-row-"+at;line.className="find-row";line.setAttribute("role","option");line.setAttribute("aria-selected","false");
      label.textContent=row.label;label.title=row.label;line.appendChild(label);
      if(row.keys)for(const key of row.keys.split(" ")){const cap=document.createElement("kbd");cap.textContent=key;note.appendChild(cap)}else note.textContent=row.mark||row.note||"";
      if(note.textContent)line.appendChild(note);
      if(row.excerpt){  /* what was said around the words; each piece a text of its own, the found ones marked */
        const cut=document.createElement("p");line.classList.add("spoken");
        for(const piece of row.excerpt){const node=document.createElement(piece.hit===true?"mark":"span");node.textContent=typeof piece.text==="string"?piece.text:"";cut.appendChild(node)}
        line.appendChild(cut);
      }
      line.addEventListener("pointermove",()=>{if(findOn!==at)findChoose(at,false)});
      line.addEventListener("click",()=>findTake(at));
      group.appendChild(line);findRows.push(row);
    }
    box.appendChild(group);
  });
  $("find-text").setAttribute("aria-expanded",String(findRows.length>0));
  $("find-note").textContent=((failed||(!findRows.length?"Nothing has that in its name, and nothing like it was said.":(data.more||data.said_more)&&words.length?"There are more conversations. Type more words.":""))
    +(!failed&&words.length&&data.reading===true?" KOMET is still reading older conversations, so more may be found in a while.":"")).trim();
  findChoose(findRows.length?0:-1,true);
  if(findGo){findGo=false;if(!failed)findTake(findOn)}
}
function findChoose(at,scroll){
  const before=$("find-row-"+findOn),now=$("find-row-"+at),field=$("find-text");
  if(before)before.setAttribute("aria-selected","false");
  findOn=at;
  if(!now){field.removeAttribute("aria-activedescendant");return}
  now.setAttribute("aria-selected","true");field.setAttribute("aria-activedescendant",now.id);
  if(scroll){if(at===0)$("find-list").scrollTop=0;else now.scrollIntoView({block:"nearest"})}
}
function findTake(at){
  const row=findRows[at];if(!row)return;
  for(const box of document.querySelectorAll("dialog[open]"))box.close();  /* what was chosen is in front, not under a window that was open before */
  row.go();
}
function findClear(){clearTimeout(findTimer);findAt++;findRows=[];findOn=-1;findGo=false;$("find-list").textContent="";$("find-note").textContent="";$("find-text").removeAttribute("aria-activedescendant")}
function findOpen(){
  if($("find").open){$("find").close();return}
  rowMenu(null);menuOpen(false);findClear();$("find-text").value="";$("find").showModal();$("find-text").focus();findWaits=true;findNow();
}
$("find-open").addEventListener("click",findOpen);
$("find").addEventListener("close",()=>{if(!$("find").open)findClear()});  /* the browser says so a moment later: by then it may be open again */
$("find").addEventListener("pointerdown",event=>{if(event.target===$("find"))$("find").close();else if(event.target!==$("find-text"))event.preventDefault()});
$("find-text").addEventListener("input",()=>{clearTimeout(findTimer);findAt++;findWaits=true;findGo=false;findTimer=setTimeout(findNow,90)});
$("find-text").addEventListener("keydown",event=>{
  if(event.isComposing)return;
  const many=findRows.length;
  if(event.key==="Enter"){event.preventDefault();if(findWaits)findGo=true;else findTake(findOn)}  /* never the row of what was typed before */
  else if((event.key==="ArrowDown"||event.key==="ArrowUp")&&many){event.preventDefault();findChoose((findOn+(event.key==="ArrowDown"?1:many-1))%many,true)}
});

/* The page's shortcuts. Each needs Ctrl (Command on a Mac), so none is a key of typing; AltGr, which some keyboards send
   as Ctrl with Alt, is none of them. While a question waits for its answer only Esc does something. */
const mac=/^(Mac|iP)/.test(navigator.platform||"");
document.addEventListener("keydown",event=>{
  if(app.hidden||event.isComposing||event.defaultPrevented)return;
  if(event.key==="Escape"){
    if(document.querySelector("dialog[open]"))return;  /* the browser closes the window on top by itself */
    if(rowAt)rowMenu(null,true);
    else if(!$("menu").hidden){menuOpen(false);$("brand").focus()}
    else if(small.matches&&!app.classList.contains("narrow")){side(false);$("side-open").focus()}
    else if(over.matches&&!$("workspace").hidden){$("work-close").click();$("work-toggle").focus()}
    return;
  }
  if((mac?event.metaKey:event.ctrlKey)!==true||(mac?event.ctrlKey:event.metaKey)||event.altKey)return;
  const key=event.key.toLowerCase(),does=key==="k"&&!event.shiftKey?"find":key==="o"&&event.shiftKey?"new":key===","&&!event.shiftKey?"settings":"";
  if(!does)return;
  event.preventDefault();
  if(event.repeat||$("ask").open)return;
  if(does==="find"){findOpen();return}
  for(const box of document.querySelectorAll("dialog[open]"))box.close();
  rowMenu(null);menuOpen(false);
  if(does==="new")$("new").click();else openSettings("general");
});

/* The presence: points on a sphere. It moves with what KOMET is really doing: idle, working, or stopped on an error. */
const orb=$("orb"),pen=orb.getContext("2d"),reduced=matchMedia("(prefers-reduced-motion: reduce)");
/* Where the points of a figure rest: x to the right, y down, z towards the person, about 1 from the middle. */
function figure(kind,count){
  const made=[];
  for(let i=0;i<count;i++){
    const share=(i+.5)/count,turn=i*2.399963229728653,p=Math.random()*6.283;let x,y,z;
    if(kind==="ring"){const a=share*6.283,r=.76+.24*Math.cos(turn);x=Math.cos(a)*r;z=Math.sin(a)*r;y=.24*Math.sin(turn)}
    else if(kind==="wave"){const side=Math.ceil(Math.sqrt(count)),col=i%side,row=Math.floor(i/side);x=(2*col/(side-1)-1)*.95;z=(2*row/(side-1)-1)*.95;y=0}
    else if(kind==="galaxy"){const r=Math.sqrt(share),a=(i%3)*2.094+r*4.2+Math.sin(p)*.28*(1.1-r);x=Math.cos(a)*r*1.05;z=Math.sin(a)*r*1.05;y=Math.cos(p*3)*.2*(1-r)*(1-r)}
    else{y=1-2*share;const r=Math.sqrt(1-y*y);x=Math.cos(turn)*r;z=Math.sin(turn)*r}
    made.push({x,y,z,p});
  }
  return made;
}
const figures={};
function pointsOf(kind,count){const name=kind+count;return figures[name]=figures[name]||figure(kind,count)}
/* One figure, drawn once: turned by `at`, swelling with `power`; a flat one is tilted so that it is seen from above. */
function plot(on,wide,high,kind,count,at,power,time,colour,share,dot){
  on.clearRect(0,0,wide,high);
  const radius=Math.min(wide,high)*share,cx=wide/2,cy=high/2,cos=Math.cos(at),sin=Math.sin(at),flat=kind!=="sphere",tc=flat?.848:1,ts=flat?.53:0;
  for(const point of pointsOf(kind,count)){
    const swell=1+power*.07*Math.sin(time/260+point.p),lift=kind==="wave"?(.13+.1*power)*Math.sin(time/(900-480*power)+point.x*4+point.z*2.6):0;
    const x=(point.x*cos-point.z*sin)*swell,flatZ=(point.x*sin+point.z*cos)*swell,up=point.y*swell+lift,y=up*tc+flatZ*ts,z=flatZ*tc-up*ts,depth=Math.max(0,(z+1.2)/2.2);
    on.fillStyle="rgba("+colour+","+(.15+.75*depth).toFixed(3)+")";
    on.beginPath();on.arc(cx+x*radius,cy+y*radius,(.6+1.3*depth)*dot,0,6.283);on.fill();
  }
}
/* The same figure, small, beside KOMET's name in a conversation: alive like the large one, quicker beside the turn it is
   working on, in the second colour beside a specialist. Only those in view are drawn; still when nothing may move. */
const marks=new Set(),seen=typeof IntersectionObserver==="function"?new IntersectionObserver(all=>{for(const one of all)one.target.inView=one.isIntersecting;stillMarks()}):null;
const still=()=>reduced.matches||prefs.motion==="off";
function orbMark(second,kind){
  const made=document.createElement("canvas"),big=kind?44:22,ratio=Math.min(devicePixelRatio||1,2);
  made.className="mark";made.width=made.height=big*ratio;made.setAttribute("aria-hidden","true");made.inView=!seen;
  made.pen=made.getContext("2d");made.pen.setTransform(ratio,0,0,ratio,0,0);made.kind=kind||"";made.second=second;made.big=big;
  marks.add(made);if(seen)seen.observe(made);return made;
}
function drawMarks(time){
  const whos=transcript.querySelectorAll(".who"),now=mood==="working"&&whos.length?whos[whos.length-1].firstChild:null;
  for(const made of marks){
    if(!made.isConnected){if(made.was){marks.delete(made);if(seen)seen.unobserve(made)}continue}
    made.was=true;
    if(!made.inView)continue;
    const busy=made===now;
    plot(made.pen,made.big,made.big,made.kind||prefs.orb,made.kind?130:56,busy?angle*2.4:angle,busy?energy:0,time,made.second?orbSecond:orbTint,.42,made.kind?.6:.52);
  }
}
function stillMarks(){if(still()&&!app.hidden)drawMarks(0)}
let width=0,height=0,angle=0,speed=.12,energy=0,last=0,marksAt=0,running=false;
function size(){const box=orb.getBoundingClientRect(),ratio=Math.min(devicePixelRatio||1,2);width=box.width;height=box.height;orb.width=Math.round(width*ratio);orb.height=Math.round(height*ratio);pen.setTransform(ratio,0,0,ratio,0,0);if(reduced.matches)paint(0)}
function look(nextMood){mood=nextMood;if(reduced.matches)paint(0)}
/* The sphere is drawn only while it is shown and allowed to move; Calm turns it slowly and draws it less often. */
function run(){if(running||reduced.matches||prefs.motion==="off"||document.hidden)return;running=true;requestAnimationFrame(paint)}
function paint(time){
  const calm=prefs.motion==="calm",tiny=width<90;
  if(calm&&time-last<66&&time){running=false;run();return}
  const wantSpeed=(mood==="working"?.9:.12)*(calm?.4:1),wantEnergy=(mood==="working"?1:0)*(calm?.5:1);
  const step=Math.min(.05,(time-last)/1000||0);last=time;
  speed+=(wantSpeed-speed)*Math.min(1,step*2.5);energy+=(wantEnergy-energy)*Math.min(1,step*2.5);angle+=speed*step;
  const colour=mood==="failed"?orbBad:orbTint;
  if(width&&height)plot(pen,width,height,prefs.orb,tiny?150:720,angle,energy,time,colour,tiny?.44:.38,tiny?.6:1);
  if(time-marksAt>(calm?120:40)||!time){marksAt=time;drawMarks(time)}
  running=false;run();
}
addEventListener("resize",size);
document.addEventListener("visibilitychange",run);
reduced.addEventListener("change",()=>{if(!reduced.matches)run();else paint(0)});
lightSystem.addEventListener("change",()=>{applyTheme();if(reduced.matches)paint(0)});
picks();size();run();
start();
})();
