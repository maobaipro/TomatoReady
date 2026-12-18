"use strict";

window.createReadingExtras = function(getPrefs) {
  Object.assign(paths,{
    picture:"M3 5h18v14H3zM3 16l5-5 5 5 3-3 5 5M14 9a1.2 1.2 0 1 0 .1 0",
    pause:"M8 5v14M16 5v14", play:"M7 4l12 8-12 8z", stop:"M6 6h12v12H6z"
  });
  let session="", timer, generation=0, talking=false, paused=false;
  let comments=false, active, version=0, selected=null;
  let reviewRevision=Date.now()*100, registered=false, focusRequest, countTimer;
  const loadCounts=el("button");
  loadCounts.id="reviewCountsAction";
  loadCounts.type="button";
  function focusReviews(enabled) {
    clearTimeout(countTimer);
    loadCounts.remove();
    if(!enabled && !registered) return;
    registered=enabled;
    const revision=++reviewRevision;
    const request=enabled?{revision,book:book.id,chapter:chapter.id}:{revision};
    focusRequest=api("review-focus",request).catch(()=>null);
    if(enabled) updateCounts(request);
  }
  function renderCounts(counts) {
    const previous=body.querySelectorAll(".bubble");
    const entries=Object.entries(counts).filter(([i,n])=>body.children[i] && Number.isSafeInteger(n) && n>0);
    if(entries.length===previous.length && entries.every(([i,n],k)=>
      previous[k].parentNode===body.children[i] && previous[k].textContent===String(n))) return;
    reflow(()=>{
      previous.forEach(b=>b.remove());
      for(const [i,n] of entries) {
        const line=Number(i);
        const b=el("button",String(n),"bubble");
        b.type="button";
        label(b,"查看第 "+(line+1)+" 段的评论");
        b.setAttribute("aria-description",n+" 条评论");
        b.onclick=()=>reviewsFor(line).catch(error);
        body.children[line].append(b);
      }
    });
  }
  async function updateCounts(request,load=false) {
    const current=()=>registered && request.revision===reviewRevision;
    if(!current()) return;
    clearTimeout(countTimer);
    loadCounts.disabled=true;
    let state;
    try {
      await focusRequest;
      if(!current()) return;
      state=await api("review-counts",{...request,load});
    } catch(e) {
      if(current()) error(e);
    }
    if(!current() || state?.obsolete) return;
    if(state) renderCounts(state.counts);
    if(state?.pending) countTimer=setTimeout(()=>updateCounts(request),1000);
    if(state?.fresh || Object.keys(state?.counts||{}).length) {
      loadCounts.remove();
      return;
    }
    loadCounts.disabled=!!state?.pending;
    loadCounts.textContent=state?.pending?"正在加载段评…":"加载本章段评";
    loadCounts.onclick=()=>updateCounts(request,true);
    if(!loadCounts.isConnected) $("meta").append(loadCounts);
  }
  function tool(id,symbol,title,fn) {
    const b=el("button",null,"icon");
    b.id=id;
    b.append(icon(symbol)); label(b,title);
    b.onclick=()=>Promise.resolve(fn()).catch(error);
    return b;
  }
  const speak=tool("speak","sound","从当前段落朗读",()=>listening());
  const stop=tool("stopSpeaking","stop","停止朗读",()=>end());
  const comment=tool("talk","talk","显示段评入口",()=>toggleComments());
  const picture=tool("pictures","picture","联网补充本章插图",()=>loadPictures(true));
  $("find").before(speak,stop,picture,comment);
  const popup=el("dialog");
  let reviewRequest;
  popup.addEventListener("close",()=>{
    if(!popup.open) {
      ++version;
      reviewRequest?.abort();
    }
  });
  popup.id="paragraphDialog";
  const header=el("div",null,"dialog-head"), caption=el("h2","段评"), reviews=el("div");
  header.append(caption,tool("closeReviews","x","关闭",()=>popup.close()));
  popup.append(header,reviews);
  app.append(popup);
  function showState(mode) {
    talking=mode==="playing"||mode==="paused"||mode==="starting";
    paused=mode==="paused";
    stop.hidden=!talking;
    speak.replaceChildren(icon(paused?"play":talking?"pause":"sound"));
    speak.setAttribute("aria-pressed",talking);
    label(speak,paused?"继续朗读":talking?"暂停朗读":"从当前段落朗读");
    if(!talking) {selected?.classList.remove("spoken"); selected=null;}
  }
  async function end() {
    ++generation;
    clearTimeout(timer);
    const prev=session;
    session="";
    showState("idle");
    if(prev) await api("narrate",{op:"stop",session:prev});
  }
  async function poll(token) {
    if(token!==generation || !chapter) return;
    try {
      const data=await api("narrate",{op:"status"});
      if(token!==generation) return;
      if(data.session!==session) { showState("idle"); return; }
      showState(data.state);
      if(data.state==="failed") return toast("无法朗读，请检查本机语音包和音频输出设备");
      if(data.state==="finished") {
        const n=index+1, id=book.id;
        session="";
        if(getPrefs().continuous && toc[n]) {
          await go(n);
          if(book?.id===id && index===n && !app.hidden && !talking) await listening(0);
        }
        return;
      }
      if(!talking) return;
      const line=body.children[data.paragraph];
      if(line && selected!==line) {
        selected?.classList.remove("spoken");
        selected=line;
        line.classList.add("spoken");
        const bounds=line.getBoundingClientRect(), windowRect=view.getBoundingClientRect();
        if(bounds.bottom>windowRect.bottom || bounds.top<windowRect.top) line.scrollIntoView({block:"start"});
      }
      timer=setTimeout(()=>poll(token),300);
    } catch(e) { if(token===generation) { await end().catch(()=>{}); error(e); } }
  }
  async function listening(start) {
    if(!chapter) return;
    const token=++generation;
    clearTimeout(timer);
    const request=talking?{op:paused?"resume":"pause",session}:
      {op:"start",book:book.id,chapter:chapter.id,paragraph:start??place().paragraph};
    speak.disabled=true;
    try {
      const data=await api("narrate",request);
      if(token!==generation) {
        if(request.op==="start") await api("narrate",{op:"stop",session:data.session});
        return;
      }
      session=data.session;
      showState(data.state);
      poll(token);
    } finally { speak.disabled=false; }
  }
  function mediaURL(name) {
    return "media/"+book.id+"/"+chapter.id+"/"+encodeURIComponent(name);
  }
  async function reviewsFor(i) {
    const key=++version;
    reviewRequest?.abort();
    reviewRequest=new AbortController();
    const signal=reviewRequest.signal;
    caption.textContent="第 "+(i+1)+" 段的评论";
    reviews.textContent="正在读取段评…";
    popup.showModal();
    const waiting=setTimeout(()=>{
      if(key===version && popup.open) reviews.textContent="本章段评还在加载，可以先关闭窗口继续阅读。";
    },900);
    try {
      const params={book:book.id,chapter:chapter.id,paragraph:i,revision:reviewRevision};
      await focusRequest;
      if(key!==version||!popup.open) return;
      const rows=await api("comments",params,signal);
      clearTimeout(waiting);
      if(key!==version||!popup.open) return;
      reviews.replaceChildren();
      if(!rows.length) reviews.textContent="这一段暂无可显示的评论。";
      for(const row of rows) {
        const group=el("div",null,"review"), who=el("div",null,"d-row");
        if(row.avatar) who.append(Object.assign(el("img",null,"avatar"),{alt:"",src:mediaURL(row.avatar)}));
        who.append(el("strong",row.author),el("small",String(row.likes||0)+" 人赞同","d-right"));
        group.append(who,el("p",row.text));
        if(row.image) group.append(Object.assign(el("img",null,"attached"),{alt:"评论图片",src:mediaURL(row.image)}));
        reviews.append(group);
      }
      if(rows.length && (getPrefs().commentImages||getPrefs().avatars)) {
        // Never block text on remote media. Retain the visible comments if images fail.
        const extra=await api("review-pictures",params,signal).catch(()=>[]);
        if(key!==version||!popup.open) return;
        extra.forEach((row,n)=>{
          const group=reviews.children[n];
          if(!group || row.text!==rows[n].text || row.author!==rows[n].author) return;
          if(row.avatar && !rows[n].avatar) group.firstChild.prepend(Object.assign(el("img",null,"avatar"),{alt:"",src:mediaURL(row.avatar)}));
          if(row.image && !rows[n].image) group.append(Object.assign(el("img",null,"attached"),{alt:"评论图片",src:mediaURL(row.image)}));
        });
      }
    } catch(e) { if(key===version) reviews.textContent=e.message; }
    finally { clearTimeout(waiting); }
  }
  function toggleComments(value=!comments) {
    comments=value;
    focusReviews(value);
    comment.setAttribute("aria-pressed",value);
    label(comment,value?"关闭段评":getPrefs().preloadReviews?"显示段评并预加载本章和下一章":"显示段评入口");
    if(!value) renderCounts({});
  }
  async function loadPictures(refresh=false) {
    const current=chapter;
    if(refresh) {picture.disabled=true;toast("正在补充本章插图…");}
    try {
      let rows=await api("pictures",{book:book.id,chapter:current.id,refresh});
      if(current!==chapter) return;
      if(!refresh && !rows.length && getPrefs().images && current.body.includes("【插图】")) {
        return loadPictures(true);
      }
      if(refresh && !rows.length) return toast("本章没有可用的插图");
      if(!rows.length) return;
      const blocks=body.children;
      const anchored=[...blocks].filter(p=>p.textContent.includes("【插图】"));
      for (const [i,row] of rows.entries()) {
        const paragraph=blocks[row.paragraph] || anchored[i];
        if(!paragraph) continue;
        const img=el("img",null,"inline-art");
        img.alt="正文插图";
        img.style.maxWidth=getPrefs().imageWidth+"px";
        img.src=mediaURL(row.filename);
        try { await img.decode(); } catch { continue; }
        if(current!==chapter) return;
        reflow(()=>{
          if(paragraph.querySelector("img[src='"+img.getAttribute("src")+"']")) return;
          const node=Array.from(paragraph.childNodes).find(n=>n.nodeType===3 && n.data.includes("【插图】"));
          if(node) {
            const rest=node.splitText(node.data.indexOf("【插图】"));
            rest.data=rest.data.slice(4);
            paragraph.insertBefore(img,rest);
          } else paragraph.append(img);
        });
      }
      if(refresh) toast("已载入本章插图");
    } catch(e) { if(refresh && chapter===current) error(e); }
    finally { if(current===chapter) picture.disabled=false; }
  }
  function entered() {
    end().catch(error);
    ++version; popup.close();
    const online=/^\d+$/.test(book.id);
    if(active!==book.id) comments=false;
    active=book.id;
    picture.hidden=comment.hidden=!online;
    picture.disabled=false;
    toggleComments(online&&comments);
    if(online) loadPictures();
  }
  function leave() {
    focusReviews(false);
    ++version; popup.close();
    active=null;
    return end().catch(()=>{});
  }
  showState("idle");
  return {entered,leave};
};
