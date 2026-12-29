/* A small stand-in for a browser, so that the hub's own hub.js runs in node, without a browser and without a dependency.
   It holds only what the page's script touches. What it keeps to on purpose is the order of things: a dialog is closed at
   once and its "close" event comes later, as in a browser. It shows nothing about how the page looks.
   Used by tests/test_hub_list.py: node stand_in.js <hub.js> <a scenario in this folder's sense: the text after it>. */
"use strict";
const fs=require("fs"),vm=require("vm");
const tick=()=>new Promise(done=>setImmediate(done));
class Target{
  constructor(){this.hears={}}
  addEventListener(name,does){(this.hears[name]=this.hears[name]||[]).push(does)}
  removeEventListener(){}
  fire(name,more){
    const event=Object.assign({type:name,target:this,defaultPrevented:false,preventDefault(){this.defaultPrevented=true},stopPropagation(){this.stopped=true}},more);
    for(let at=this;at&&!event.stopped;at=at.parentElement)for(const does of (at.hears||{})[name]||[])does.call(at,event);
    return event;
  }
}
const nothing=()=>new Proxy(function(){},{get:(_,name)=>name===Symbol.toPrimitive?()=>0:nothing(),apply:()=>nothing(),set:()=>true});
class El extends Target{
  constructor(tag){super();this.tagName=tag.toUpperCase();this.children=[];this.parentElement=null;this.words="";this.attributes={};this.dataset={};this.style={setProperty(){},removeProperty(){}};
    this.hidden=false;this.offsetWidth=170;this.offsetHeight=110;this.value="";this.open=false;this.names=new Set();
    const names=this.names;this.classList={add:n=>names.add(n),remove:(...all)=>all.forEach(n=>names.delete(n)),contains:n=>names.has(n),toggle:(n,on)=>{on=on===undefined?!names.has(n):on;if(on)names.add(n);else names.delete(n);return on}}}
  get className(){return [...this.names].join(" ")} set className(v){this.names.clear();String(v).split(/\s+/).filter(Boolean).forEach(n=>this.names.add(n))}
  get textContent(){return this.words+this.children.map(c=>c.textContent).join("")} set textContent(v){for(const c of this.children)c.parentElement=null;this.children=[];this.words=String(v)}
  get isConnected(){return true} get firstChild(){return this.children[0]||null} get lastChild(){return this.children[this.children.length-1]||null}
  get nextElementSibling(){const all=this.parentElement?this.parentElement.children:[];return all[all.indexOf(this)+1]||null}
  get content(){return this} cloneNode(){return new El(this.tagName)}
  appendChild(c){if(c.parentElement)c.remove();c.parentElement=this;this.children.push(c);return c}
  append(...all){for(const c of all)if(c instanceof El)this.appendChild(c);else this.words+=c}
  insertBefore(c,before){c.parentElement=this;const at=this.children.indexOf(before);this.children.splice(at<0?this.children.length:at,0,c);return c}
  remove(){if(this.parentElement){this.parentElement.children=this.parentElement.children.filter(c=>c!==this);this.parentElement=null}}
  setAttribute(n,v){this.attributes[n]=String(v)} getAttribute(n){return n in this.attributes?this.attributes[n]:null} removeAttribute(n){delete this.attributes[n]}
  is(part){const m=/^([a-z]*)(.*)$/.exec(part);if(m[1]&&m[1].toUpperCase()!==this.tagName)return false;
    for(const bit of m[2].match(/\.[\w-]+|#[\w-]+|\[[^\]]+\]/g)||[]){
      if(bit[0]==="."&&!this.names.has(bit.slice(1)))return false;
      if(bit[0]==="#"&&this.id!==bit.slice(1))return false;
      if(bit==="[data-id]"&&!("id" in this.dataset)||bit==="[open]"&&!this.open)return false}
    return true}
  within(){return this.children.flatMap(c=>[c,...c.within()])}
  querySelectorAll(what){const last=what.split(",").map(one=>one.trim().split(/\s+/).pop());return this.within().filter(c=>last.some(one=>c.is(one)))}
  querySelector(what){return this.querySelectorAll(what)[0]||null}
  closest(what){for(let at=this;at;at=at.parentElement)if(at.is(what))return at;return null}
  contains(other){for(let at=other;at;at=at.parentElement)if(at===this)return true;return false}
  focus(){page.activeElement=this} blur(){} select(){} scrollIntoView(){} click(){this.fire("click")} reset(){}
  getBoundingClientRect(){return {left:10,top:20,bottom:40,right:30,width:20,height:20}}
  getContext(){return nothing()}
  showModal(){this.open=true} close(){if(!this.open)return;this.open=false;setImmediate(()=>this.fire("close"))}
}
const page=new Target(),root=new El("html"),byId={},queries={};
Object.assign(page,{documentElement:root,activeElement:null,hidden:false,hasFocus:()=>true,createElement:tag=>new El(tag),createTextNode:v=>{const node=new El("text");node.textContent=v;return node},createElementNS:(_,tag)=>new El(tag),
  getElementById(id){return byId[id]||null},querySelectorAll:what=>root.querySelectorAll(what),querySelector:what=>root.querySelector(what)});
page.body=root.appendChild(new El("body"));
/* every element of the real index.html that has an id, with its tag and whether it starts hidden */
for(const [,tag,rest] of fs.readFileSync(process.argv[2].replace(/hub\.js$/,"index.html"),"utf8").matchAll(/<([a-z][a-z0-9]*)\b([^>]*\bid="[^>]*)>/g)){
  const made=new El(tag);made.id=/\bid="([^"]+)"/.exec(rest)[1];made.hidden=/\shidden\b/.test(rest);byId[made.id]=page.body.appendChild(made)}
const world={document:page,console,navigator:{platform:"Linux"},location:{href:"http://hub/",hash:""},innerHeight:900,innerWidth:1500,devicePixelRatio:1,setImmediate,AbortController,TextDecoder,URL,Date,
  timers:[],setTimeout(does,wait){world.timers.push({does,wait});return world.timers.length},clearTimeout(at){if(at)world.timers[at-1]=null},setInterval:()=>0,clearInterval(){},requestAnimationFrame(){},cancelAnimationFrame(){},
  getComputedStyle:()=>({getPropertyValue:()=>"#000000"}),ResizeObserver:class{observe(){} disconnect(){}},MutationObserver:class{observe(){} disconnect(){}},
  addEventListener(){},matchMedia(what){return queries[what]=queries[what]||Object.assign(new Target(),{matches:false})},
  asked:[],answers:{},async fetch(path,init){world.asked.push(init.method+" "+path);await tick();const give=world.answers[path.split("?")[0]];const data=typeof give==="function"?give(path,init):give;
    return {ok:data!==undefined,status:data===undefined?404:200,json:async()=>data===undefined?{error:"none"}:JSON.parse(JSON.stringify(data)),headers:{get:()=>null},body:null}}};
world.window=world;world.globalThis=world;
const settle=async()=>{for(let n=0;n<40;n++)await tick()};
const kit={world,page,queries,settle,tick,$:id=>byId[id],
  begin:async answers=>{Object.assign(world.answers,answers);vm.createContext(world);
    /* the page's scripts in the page's order; a test that changes hub.js in a folder of its own has only that one there */
    const beside=process.argv[2].replace(/hub\.js$/,"project.js"),first=fs.existsSync(beside)?beside:__dirname+"/../../komet/hub/static/project.js";
    vm.runInContext(fs.readFileSync(first.replace(/project\.js$/,"brain.js"),"utf8"),world,{filename:"brain.js"});
    vm.runInContext(fs.readFileSync(first.replace(/project\.js$/,"more.js"),"utf8"),world,{filename:"more.js"});
    vm.runInContext(fs.readFileSync(first.replace(/project\.js$/,"tools.js"),"utf8"),world,{filename:"tools.js"});
    vm.runInContext(fs.readFileSync(first.replace(/project\.js$/,"kontext.js"),"utf8"),world,{filename:"kontext.js"});
    vm.runInContext(fs.readFileSync(first,"utf8"),world,{filename:"project.js"});vm.runInContext(fs.readFileSync(process.argv[2],"utf8"),world,{filename:"hub.js"});await settle()},
  key:(name,more)=>page.fire("keydown",Object.assign({key:name,ctrlKey:false,metaKey:false,altKey:false,shiftKey:false},more)),
  rows:()=>byId.list.children.map(item=>item.is("li.group")?"# "+item.textContent:item.children[0].textContent)};
module.exports=kit;
new (Object.getPrototypeOf(async function(){}).constructor)("kit",process.argv[3])(kit).then(found=>process.stdout.write(JSON.stringify(found)),error=>{console.error(error);process.exit(1)});
