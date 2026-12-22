"use strict";
const D=JSON.parse(document.getElementById("data").textContent);
const $=id=>document.getElementById(id);
const node=(tag,text,cls)=>{
  const el=document.createElement(tag);
  if(cls) el.className=cls;
  if(text!=null) el.textContent=String(text);
  return el;
};
function set(id,children){$(id).replaceChildren(...children)}
function svg(parent,tag,attrs={},value){
  const el=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [a,v] of Object.entries(attrs)) el.setAttribute(a,String(v));
  if(value!=null) el.textContent=value;
  parent.append(el);
  return el;
}
function option(id,label,value){
  const o=node("option",label);
  o.value=value;
  $(id).append(o);
}
const fmt=(v,n=3)=>Number.isFinite(v)?v.toFixed(n):"—";
const txrx=(a,b)=>[a,b].map(x=>x==null||x===""?"—":x).join(" / ");
const pct=(a,b)=>b?(100*a/b).toFixed(1)+"%":"—";
const no=t=>"#"+String(t.number).padStart(2,"0");
const names={"ssb.peak":"SSB 首遍","ssb.with_prior":"SSB 含首窗追检","prs.guided":"PRS 逐窗引导",
             "prs.from_first":"PRS 首锚外推","srs.single":"SRS 单周期","srs.five":"SRS 五周期"};
const metrics={raw_ns:"主峰",phase_ns:"相位斜率",first_ns:"首径",prs_minus_ssb_ns:"PRS − SSB",
  five_minus_single_median_ns:"五周期 − 单周期中位数",phase_minus_peak_ns:"相位 − 主峰",
  first_minus_peak_ns:"首径 − 主峰",readback_seconds_ns:"速率回读对照",pps_sensitivity_ns:"PPS 敏感性对照"};
const profiles={prs20:"PRS 20 MHz",prs40:"PRS 40 MHz",ssb20:"SSB 20 MHz",ssb40:"SSB 40 MHz",
                srs20:"SRS 20 MHz",srs40:"SRS 40 MHz"};
const shown={"ssb.peak":"SSB 首遍","prs.guided":"PRS 逐窗引导","srs.single":"SRS 单周期","srs.five":"SRS 五周期"};
const tones=["#087a70","#3459a1","#9a5b9d"];
const keys=["raw_ns","phase_ns","first_ns"];
const trial=i=>D.trials[i-1];
const group=()=>D.groups[Number($("group").value)];
const sample=()=>trial(Number($("trial").value));
const data=()=>sample().measurements[$("series").value];
const val=(r,k)=>r[D.fields.indexOf(k)];
const pageSize=100;
const state={i:0,draw:[true,true,true],x:null,track:null,start:-1};
function rowset(id,columns,rows){
  const table=node("table");
  table.setAttribute("aria-label",columns.join("、"));
  const head=table.createTHead().insertRow();
  for(const c of columns) head.append(node("th",c));
  const body=table.createTBody();
  for(const [values,css] of rows){
    const tr=body.insertRow();
    if(css) tr.className=css;
    for(let obj of values){
      const cell=tr.insertCell();
      if(Array.isArray(obj)){cell.className=obj[1];obj=obj[0]}
      if(obj instanceof Node)cell.append(obj);
      else cell.textContent=obj==null||obj===""?"—":String(obj);
    }
  }
  set(id,[table]);
}
function jump(t,key){
  const b=node("button",no(t));
  b.setAttribute("aria-label","检查试次 "+t.number);
  b.onclick=()=>showTrial(t.index,key,true);
  return b;
}
function stat(lbl,value){
  const box=node("div");
  box.append(node("small",lbl),node("b",value));
  return box;
}
function overview(){
  let ok=D.trials.filter(t=>t.complete).length;
  const count=D.events.length?D.events.length+" 次尝试 · ":"";
  const mode=D.trials.every(t=>t.physical)?"实采":D.trials.every(t=>!t.physical)?"模拟":"含实采与模拟";
  $("scope").textContent=count+D.trials.length+" 份"+mode+"记录 · "+ok+" 份完整 · "+(D.trials.length-ok)+" 份仅供诊断";
  for(const [basis,sums] of Object.entries(D.totals))for(const [key,label] of Object.entries(shown)){
    const a=sums[key];
    if(!a)continue;
    const box=node("div",null,"card");
    const v=node("div",a.ok,"big");
    v.append(node("span"," / "+a.rows));
    const line=node("div",null,"barline");
    const b=node("i");
    b.style.width=pct(a.ok,a.rows);
    line.append(b);
    const source=(basis==="physical"?"实采":"模拟或回放");
    box.append(node("h3",label,"dot"),v,line,node("small",pct(a.ok,a.rows)+" · "+a.trials+" 份完整"+source));
    $("cards").append(box);
  }
  $("cards").hidden=!$("cards").childElementCount;
  for(const t of D.trials){
    const e=D.events[t.number-1];
    const extra=e?.rx_mode==="track"?" · 跟踪":e?.rx_mode==="tune"?" · 寻优":"";
    option("trial",no(t)+"  "+(profiles[t.profile]||t.profile)+(t.physical?"":" · 回放")+(!t.complete?" · 中止":extra),t.index);
  }
  const p={"prs.guided":0,"srs.five":1,"srs.single":2,"ssb.peak":3,"ssb.with_prior":4,"prs.from_first":5};
  const order=D.groups.map((g,i)=>[g,i]).sort(([a],[b])=>
    (p[a.series]??6)-(p[b.series]??6) || a.profile.localeCompare(b.profile) || b.trials.length-a.trials.length);
  for(const [g,i] of order){
    const freq=(profiles[g.profile]||g.profile).split(" ").slice(1).join(" ");
    const extra=g.series.startsWith("ssb")&&g.profile.startsWith("prs")?" · PRS 模板":"";
    const d=g.distance_m!=null?" · "+g.distance_m+" m":"";
    option("group",(names[g.series]||g.series)+" · "+freq+extra+" · "+g.trials.length+" 轮"+d+(g.physical?"":" · 回放")+" · 组 "+(i+1),i);
  }
  $("repeat").hidden=!order.length;
  $("tie").hidden=!order.length;
  $("group").onchange=refreshMethods;
  $("metric").onchange=drawRepeat;
  $("trial").onchange=()=>showTrial(Number($("trial").value),$("series").value);
  $("series").onchange=drawRun;
  $("tie").onclick=()=>$("repeat").scrollIntoView({block:"start"});
  $("previous").onclick=()=>move(state.i-1);
  $("next").onclick=()=>move(state.i+1);
  $("seek").oninput=()=>move(Number($("seek").value));
  $("kind").onchange=ledger;
  $("prevPage").onclick=()=>move(state.start-pageSize);
  $("nextPage").onclick=()=>move(state.start+pageSize);
  $("detail").ontoggle=()=>{if($("detail").open)move(state.i)};
  for(const [label,v] of [["复核结果 SHA-256",D.seal],["台账 SHA-256",D.ledger_sha256]]){
    if(v){
      const g=node("div");
      g.append(node("span",label+"  "),node("code",v));
      $("proof").append(g);
    }
  }
}
function refreshMethods(){
  const prev=$("metric").value,g=group();
  set("metric",[]);
  for(const k of D.metrics){
    if(k==="prs_minus_ssb_ns"&&g.series!=="prs.guided")continue;
    if(k==="five_minus_single_median_ns"&&g.series!=="srs.five")continue;
    option("metric",metrics[k],k);
  }
  if([...$("metric").options].some(o=>o.value===prev))$("metric").value=prev;
  drawRepeat();
}
function drawRepeat(){
  const g=group();
  if(!g)return;
  const k=$("metric").value;
  const m=g.metrics[k],med=m.medians_ns,sd=m.within_stdev_ns;
  const items=g.trials.map(id=>{
    const t=trial(id),s=t.measurements[g.series];
    return {t,s,v:s.usable[k]};
  });
  const rows=items.map(({t,s,v})=>[[jump(t,g.series),txrx(g.tx_db,g.rx_db),s.accepted+" / "+s.rows,
    v?.n||0,fmt(v?.median),fmt(v?.stdev),fmt(v?.minimum),fmt(v?.maximum)]]);
  rowset("groupRows",["试次","TX / RX dB","检测通过","指标可用","中位数 ns","标准差 ns","最小值 ns","最大值 ns"],rows);
  set("summary",[stat("收发增益 dB",txrx(g.tx_db,g.rx_db)),stat("可用值 / 总窗数",m.observations+" / "+g.rows),
    stat("轮内标准差 ns",sd?fmt(sd.minimum)+" – "+fmt(sd.maximum):"—"),
    stat("中位数极差 ns",m.trials>=2?fmt(med.span):"—")]);
  const truth=g.distance_m!=null?"声明距离 "+g.distance_m+" m":"距离未提供";
  $("scale").textContent=(g.physical?"实采 · ":"模拟或回放 · ")+truth+" · "+m.trials+" / "+g.trials.length+" 轮有可用值。"+
    (k==="pps_sensitivity_ns"||k==="readback_seconds_ns"?"仅用于检查时标敏感性，原始结果未做修正。":"每轮只计一次中位数。");
  set("repeatPlot",[]);
  if(!med){set("repeatPlot",[node("div","本组没有通过条件的"+metrics[k]+"数值。","empty")]);return}
  const w=Math.max($("repeatPlot").clientWidth,255);
  const left=w<520?38:65,right=w<520?64:102;
  const width=w-left-right;
  const h=items.length*37+43;
  const interval=items.filter(z=>z.v).map(({v})=>[v.median-(v.stdev||0),v.median+(v.stdev||0)]);
  let min=Infinity,max=-Infinity;
  for(const [a,b] of interval){min=Math.min(min,a);max=Math.max(max,b)}
  const pad=Math.max(.003,(max-min)*.08);
  min-=pad;max+=pad;
  const x=v=>left+(v-min)*width/(max-min);
  const chart=svg($("repeatPlot"),"svg",{viewBox:[0,0,w,h].join(" "),role:"group","aria-label":"按轮次排列的时延分布"});
  const n=w<500?2:w<720?4:6;
  for(let i=0;i<=n;i++){
    const cx=left+i*width/n;
    svg(chart,"line",{x1:cx,x2:cx,y1:5,y2:h-32,stroke:"#d6e3e1","stroke-dasharray":"3 4"});
    svg(chart,"text",{x:cx,y:h-9,"text-anchor":"middle"},fmt(min+i*(max-min)/n,max-min<.2?3:2));
  }
  items.forEach(({v,t},i)=>{
    const y=23+i*37;
    const el=svg(chart,"g",{class:"target",role:"button",tabindex:0,"aria-label":no(t)+" 中位数 "+fmt(v?.median)+" ns"});
    svg(el,"rect",{x:0,y:y-17,width:w,height:34,rx:5,fill:"transparent"});
    svg(el,"text",{x:4,y:y+4,class:"strong"},no(t));
    svg(el,"text",{x:w-2,y:y+4,"text-anchor":"end",class:"strong"},fmt(v?.median,w<440?2:3));
    if(v){
      const c=v.median,s=v.stdev||0;
      svg(el,"line",{x1:x(c-s),x2:x(c+s),y1:y,y2:y,stroke:"#89c8c1","stroke-width":8,"stroke-linecap":"round"});
      svg(el,"circle",{cx:x(c),cy:y,r:6,fill:"#087a70",stroke:"#fff","stroke-width":1.5});
      svg(el,"title",{},no(t)+"  中位数 "+fmt(c)+" ns，标准差 "+fmt(v.stdev)+" ns");
    }
    el.onclick=()=>showTrial(t.index,g.series,true);
    el.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();el.onclick()}};
  });
}
function showTrial(id,preferred,focus=false){
  $("trial").value=String(id);
  const keys=Object.keys(sample().measurements);
  set("series",[]);
  keys.forEach(k=>option("series",names[k]||k,k));
  $("series").value=keys.includes(preferred)?preferred:keys.includes("prs.guided")?"prs.guided":keys[0];
  drawRun();
  if(focus){$("run").scrollIntoView({block:"start"});$("trial").focus({preventScroll:true})}
}
function drawRun(){
  const t=sample(),s=data(),event=D.events[t.number-1];
  $("runStatus").textContent=(t.physical?"实采":"模拟或回放")+" · "+(t.complete?"完整":"仅供诊断")+" · 主峰 "+s.accepted+" / "+s.rows;
  $("runStatus").className=t.complete?"":"bad";
  $("runMeta").textContent=[event?.time,"相位 "+(s.usable.phase_ns?.n||0),"首径 "+(s.usable.first_ns?.n||0),
    "过渡或未知 "+s.transition_or_unknown,"对照命中 "+s.false_detections].filter(Boolean).join(" · ");
  $("seek").max=String(s.rows-1);
  $("missing").disabled=!s.missing;
  $("transition").disabled=!s.transition_or_unknown;
  $("missing").onclick=()=>findNext(r=>val(r,"status")!=="ok");
  $("transition").onclick=()=>findNext(uncertain);
  state.i=0;
  set("curves",[]);
  const choices=node("div",null,"flex");
  keys.forEach((key,i)=>{
    const b=node("button",metrics[key]);
    const paint=()=>{
      b.setAttribute("aria-pressed",String(state.draw[i]));
      b.style.background=state.draw[i]?tones[i]:"#fff";
      b.style.color=state.draw[i]?"#fff":tones[i];
      b.style.borderColor=tones[i];
    };
    b.disabled=!s.usable[key];
    b.onclick=()=>{state.draw[i]=!state.draw[i];paint();drawPlot()};
    paint();choices.append(b);
  });
  $("curves").append(choices,node("small","切换曲线 · 横轴为计划周期编号"));
  const gainRows=s.intervals.map(a=>{
    const b=node("button",a.first+" – "+(a.stop-1));
    b.onclick=()=>{move(s.values.findIndex(r=>val(r,"first_index")===a.first));$("sliderRow").scrollIntoView({block:"center"})};
    return [[b,a.assigned?txrx(a.tx_db,a.rx_db):"过渡或未知",a.accepted+" / "+a.rows,
      fmt(a.peak_ns?.median),fmt(a.peak_ns?.stdev)],a.assigned?"":"bad"];
  });
  rowset("gains",["计划周期（含两端）","TX / RX dB","有效 / 总窗","中位数 ns","标准差 ns"],gainRows);
  state.start=-1;
  drawPlot();
}
function drawPage(s,start){
  state.start=start;
  const end=Math.min(s.values.length,start+pageSize);
  $("pages").hidden=s.values.length<=pageSize;
  $("detailStatus").textContent="第 "+(start+1)+" – "+end+" 窗，共 "+s.values.length+" 窗";
  $("prevPage").disabled=start===0;
  $("nextPage").disabled=end===s.values.length;
  const rows=s.values.slice(start,end).map((r,num)=>{
    const i=start+num;
    const b=node("button",val(r,"index"));
    b.onclick=()=>{move(i);$("sliderRow").scrollIntoView({block:"center"})};
    return [[b,val(r,"periods"),val(r,"status"),val(r,"reason"),...keys.map(k=>fmt(val(r,k))),
      txrx(val(r,"tx_db"),val(r,"rx_db")),uncertain(r)?"是":"否",val(r,"phase_status"),val(r,"first_status")],
      val(r,"status")==="ok"?"":"bad"];
  });
  rowset("rows",["周期","周期数","状态","原因","主峰 ns","相位 ns","首径 ns","TX / RX dB","增益不定","相位状态","首径状态"],rows);
  $("rows").scrollTop=0;
}
function uncertain(r){
  return val(r,"gain_transition")!==false||val(r,"tx_db")==null||val(r,"rx_db")==null;
}
function findNext(pred){
  const a=data().values;
  for(let j=1;j<=a.length;j++){
    const index=(state.i+j)%a.length;
    if(pred(a[index])){move(index);return}
  }
}
function move(index){
  const a=data().values;
  const i=state.i=Math.max(0,Math.min(a.length-1,index));
  const r=a[i],get=k=>val(r,k);
  $("seek").value=String(i);
  $("step").textContent=(i+1)+"/"+a.length;
  $("previous").disabled=i===0;
  $("next").disabled=i===a.length-1;
  if(state.track){
    const u=state.x(get("index"));
    state.track.setAttribute("x1",u);state.track.setAttribute("x2",u);
  }
  const status=get("status");
  const cursor=[stat("计划周期 · 个数",get("index")+" · "+get("periods")),stat("检测状态",status==="ok"?"通过":status),
    ...keys.map(k=>stat(metrics[k]+" ns",fmt(get(k)))),stat("TX / RX dB",txrx(get("tx_db"),get("rx_db")))];
  if(status!=="ok")cursor[1].className="bad";
  if(uncertain(r))cursor.at(-1).className="bad";
  set("cursor",cursor);
  const why=[];
  if(get("reason"))why.push("检测 "+get("reason"));
  if(uncertain(r))why.push("增益过渡或读数不确定");
  if(get("uses_future_anchor"))why.push("使用后续锚点回溯");
  for(const [k,title] of [["phase_status","相位"],["first_status","首径"],["path_model","路径模型"]]){
    if(get(k))why.push(title+" "+get(k));
  }
  if(get("submitted")!=null)why.push("确认 / 提交 "+txrx(get("confirmed"),get("submitted")));
  if(get("prs_minus_ssb_ns")!=null)why.push("同周期 PRS − SSB "+fmt(get("prs_minus_ssb_ns"))+" ns");
  if(get("five_minus_single_median_ns")!=null)why.push("五周期 − 单周期中位数 "+fmt(get("five_minus_single_median_ns"))+" ns");
  $("why").textContent=why.join(" · ")||"本窗没有附加标志。";
  const start=Math.floor(i/pageSize)*pageSize;
  if(start!==state.start)drawPage(data(),start);
  const box=$("rows"),table=box.querySelector("tbody");
  table.querySelector(".active-row")?.classList.remove("active-row");
  const focus=table.rows[i-start];
  focus.classList.add("active-row");
  if($("detail").open){
    const bounds=box.getBoundingClientRect(),item=focus.getBoundingClientRect();
    const pad=box.querySelector("thead").offsetHeight;
    if(item.top<bounds.top+pad||item.bottom>bounds.bottom)box.scrollTop+=item.top-bounds.top-pad-1;
  }
}
function drawPlot(){
  const s=data(),a=s.values;
  set("runPlot",[]);
  const w=Math.max(255,$("runPlot").clientWidth),h=250,base=h-34,top=14,left=w<430?62:78,right=w-16;
  const start=val(a[0],"index"),stop=val(a.at(-1),"index");
  const x=z=>start===stop?(left+right)/2:left+(z-start)*(right-left)/(stop-start);
  let lo=Infinity,hi=-Infinity;
  for(const r of a){
    if(val(r,"status")!=="ok")continue;
    keys.forEach((k,j)=>{
      if(!state.draw[j])return;
      const v=val(r,k);
      if(v!=null){lo=Math.min(v,lo);hi=Math.max(v,hi)}
    });
  }
  const empty=lo>hi;
  if(empty){lo=0;hi=1}
  const delta=Math.max(.005,(hi-lo)*.09);
  lo-=delta;hi+=delta;
  const y=z=>base-(z-lo)*(base-top)/(hi-lo);
  const plot=svg($("runPlot"),"svg",{viewBox:[0,0,w,h].join(" "),role:"img","aria-label":"时延、增益过渡和缺测窗口"});
  for(let i=0;i<=4;i++){
    const v=lo+i*(hi-lo)/4;
    svg(plot,"line",{x1:left,x2:right,y1:y(v),y2:y(v),stroke:"#dee9e7"});
    if(!empty)svg(plot,"text",{x:left-6,y:y(v)+4,"text-anchor":"end"},fmt(v,hi-lo<.3?3:2));
  }
  const count=Math.min(w<470?4:8,a.length-1);
  for(let i=0;i<=count;i++){
    const p=count?Math.round(i*(a.length-1)/count):0,z=val(a[p],"index");
    svg(plot,"text",{x:x(z),y:h-11,"text-anchor":"middle"},z);
  }
  const strip=Math.max(2,(right-left)/Math.max(1,a.length));
  for(const r of a){
    const u=x(val(r,"index"));
    if(uncertain(r))svg(plot,"rect",{x:Math.max(left,u-strip/2),y:top,width:Math.min(strip,right-left),height:base-top,fill:"#eab76e",opacity:.38});
    if(val(r,"status")!=="ok")svg(plot,"line",{x1:u,x2:u,y1:base-11,y2:base,stroke:"#c95224","stroke-width":Math.max(2,Math.min(5,strip))});
  }
  if(empty)svg(plot,"text",{x:(left+right)/2,y:116,"text-anchor":"middle"},"当前曲线无可用值");
  for(const j of [2,0,1]){
    if(!state.draw[j])continue;
    let path="",prev=false;
    for(const r of a){
      const v=val(r,keys[j]);
      if(v==null||val(r,"status")!=="ok"){prev=false;continue}
      const cx=x(val(r,"index")),cy=y(v);
      path+=(prev?" L":" M")+cx+" "+cy;
      if(a.length<=65||!prev)svg(plot,"circle",{cx,cy,r:2.6,fill:tones[j]});
      prev=true;
    }
    if(path)svg(plot,"path",{d:path,stroke:tones[j],fill:"none","stroke-width":j===2?3.7:1.55,opacity:j===2?.5:.9,"stroke-linejoin":"round"});
  }
  state.x=x;
  state.track=svg(plot,"line",{x1:left,x2:left,y1:top,y2:base,stroke:"#193d49","stroke-dasharray":"4 3"});
  function at(e){
    const box=plot.getBoundingClientRect(),px=(e.clientX-box.left)*w/box.width;
    let first=0,last=a.length-1;
    const pos=i=>x(val(a[i],"index"));
    while(first<last){
      const mid=Math.floor((first+last)/2);
      if(pos(mid)<px)first=mid+1;
      else last=mid;
    }
    move(first>0&&px-pos(first-1)<=pos(first)-px?first-1:first);
  }
  plot.onpointerdown=at;
  plot.onpointermove=e=>{if(e.buttons===1)at(e)};
  move(state.i);
}
function ledger(){
  $("ledger").hidden=$("navLog").hidden=!D.events.length;
  if(!D.events.length)return;
  const mode=$("kind").value;
  const labels={paired_ok:"双端完整",paired_failed:"双端未完成",preflight:"计划预检",memory_check:"内存对照",rx_ok:"单收",rx_failed:"单收失败"};
  const rows=[];
  for(const e of D.events){
    const failed=e.purpose.endsWith("failed")||e.rx_full==="False"||Number(e.rx_lost)>0||e.error||e.inactive!=="True";
    if(mode==="paired"&&!e.trial||mode==="rx"&&!e.purpose.startsWith("rx")&&e.purpose!=="memory_check"||mode==="flag"&&!failed)continue;
    const test=e.injected_stall_ms&&Number(e.injected_stall_ms)>0;
    const status=e.inactive!=="True"?"未确认":e.terminal_released==="False"||e.base_released==="False"?"事后确认停机":e.terminal_released==="True"?"正常释放":"无活动";
    const reasons=[test?"人为暂停 "+e.injected_stall_ms+" ms":"",e.rx_full==="False"?"接收不完整":"",
      e.usb_frames?"队列 "+e.usb_frames:"",e.error].filter(Boolean);
    const label=labels[e.purpose]||e.purpose;
    const b=e.trial?jump(trial(e.trial)):"#"+String(e.index).padStart(2,"0");
    rows.push([[b,e.time,profiles[e.profile]||e.profile,[label,failed?"bad":"good"],e.planned_s,e.rx_mode,
      e.tx_bursts?txrx(e.tx_acks,e.tx_bursts):"—",[e.rx_lost,Number(e.rx_lost)>0?"bad":""],status,
      [reasons.join(" · "),"explain"]]]);
  }
  $("logFoot").textContent="显示 "+rows.length+" / "+D.events.length+" 次 · 按台账当地时间顺序排列";
  rowset("history",["编号","当地时间","模板","类别","计划 s","RX 模式","确认 / 提交","丢样","停机","记录"],rows);
}
overview();
if(D.groups.length)refreshMethods();
const initial=group();
showTrial(initial?.trials[0]||1,initial?.series);
ledger();
let resizeID;
window.addEventListener("resize",()=>{
  window.clearTimeout(resizeID);
  resizeID=window.setTimeout(()=>{drawRepeat();drawPlot()},120);
});
document.documentElement.setAttribute("data-ready","yes");
