"use strict";

// Extra desktop views. The reader stays independent of the desktop host.
window.createSuite = function({button,modal,action,dialog,navigate,runJob,tip,refresh,read,library,job,requestDownload}) {
  const scheme = matchMedia("(prefers-color-scheme: dark)");
  let prefs = {}, searchSerial=0, shelfIds=new Set(), newlyAdded=[];
  const official = item => /^\d+$/.test(item.id);
  const field = (caption, control) => {
    const wrap = el("label",caption,"suite-line");
    wrap.append(control);
    return wrap;
  };
  function select(options,value) {
    const s = el("select");
    for(const [key, title] of options) s.add(new Option(title,key));
    if (value!==undefined) s.value = value;
    return s;
  }
  function number(min,max,value,id) {
    const n = el("input");
    return Object.assign(n,{type:"number",min,max,value,id,required:true});
  }
  function check(title, checked, value) {
    const box = el("input"), wrap = el("label",null,"d-check");
    Object.assign(box,{type:"checkbox",checked,value});
    wrap.append(box,title);
    return wrap;
  }
  function appearance() {
    const mode=prefs.appearance==="dark" || (prefs.appearance==="system" && scheme.matches) ? "dark":"light";
    if($("desk").dataset.mode===mode) return;
    $("desk").dataset.mode=mode;
    api("titlebar",{dark:mode==="dark"}).catch(()=>{});
  }
  scheme.addEventListener("change",appearance);
  function setPreferences(data) {
    prefs = data;
    appearance();
    $("outPath").title = $("outPath").textContent = prefs.directory || "书库内的导出文件夹";
    $("resetDir").hidden = !prefs.directory;
    for(const node of all("[data-pref]")) {
      const value=prefs[node.dataset.pref];
      if (node.type==="checkbox") node.checked=value;
      else node.value=value;
    }
  }
  for(const node of all("[data-pref]")) node.onchange=action(async()=>{
    if(!node.checkValidity() || node.value==="" && node.type==="number") {
      node.reportValidity();
      setPreferences(prefs);
      return;
    }
    const value=node.type==="checkbox"?node.checked:node.type==="number"?+node.value:node.value;
    try { setPreferences(await api("preferences",{[node.dataset.pref]:value})); }
    catch(err) { setPreferences(prefs); throw err; }
  });
  async function folder(reset=false) {
    const data=await api("directory",{reset});
    if(!data.dismissed) setPreferences(data);
  }
  $("chooseDir").onclick=action(()=>folder());
  $("resetDir").onclick=action(()=>folder(true));
  async function voiceList(node,kind) {
    const list=await api("voices",{kind});
    node.replaceChildren();
    if(kind==="wav") node.add(new Option("默认中文语音",""));
    for(const v of list) node.add(new Option(v.name,v.id));
    if(kind==="wav" && list.some(v=>v.id===prefs.voice)) node.value=prefs.voice;
  }
  function toggle(advanced) {
    $("common").setAttribute("aria-pressed",!advanced);
    $("advanced").setAttribute("aria-pressed",advanced);
    $("basicPanel").hidden=advanced;
    $("advancedPanel").hidden=!advanced;
  }
  $("common").onclick=()=>toggle(false);
  $("advanced").onclick=action(async()=>{
    toggle(true);
    await voiceList(document.querySelector('[data-pref="voice"]'),"wav");
  });
  $("diagnose").onclick=action(async()=>{
    const out=$("diagnosis");
    $("diagnose").disabled=true;
    out.textContent="正在检查服务，请稍候…";
    try {
      const checks=await api("diagnose",{});
      out.replaceChildren(...checks.map(c=>{
        const row=el("div",null,"suite-line");
        row.append(icon(c.ok?"checked":"alert"),el("strong",c.name),el("span",c.message,c.ok?"":"danger"));
        return row;
      }));
    } catch(e) { out.textContent=e.message; }
    finally { $("diagnose").disabled=false; }
  });

  function populate(data,initial) {
    const selectBook=$("pubBook"), prev=selectBook.value;
    selectBook.replaceChildren(...data.books.map(b=>new Option(b.title+"　"+(b.author||""),b.id)));
    if(data.books.some(b=>b.id===prev)) selectBook.value=prev;
    if(!data.books.length) selectBook.add(new Option("书架还没有书",""));
    if(initial) setPreferences(data.preferences);
    if(!initial && data.job.action==="update") {
      for (const b of data.books) if(official(b) && !shelfIds.has(b.id)) newlyAdded.push(b.id);
    }
    shelfIds=new Set(data.books.map(b=>b.id));
  }
  async function completed(state) {
    if(state.action!=="update") return;
    const fresh=newlyAdded;
    newlyAdded=[];
    for (const id of fresh) {
      try { await api("detail",{book:id,refresh:true}); }
      catch { /* Missing metadata never changes a successful download. */ }
    }
    if(fresh.length) await refresh().catch(()=>{});
  }

  function citation(b) {
    return [b.author,b.category,b.status,(b.count||b.total)?(b.count||b.total)+" 章":"",
      b.words?Math.round(b.words/1000)/10+" 万字":""].filter(Boolean).join("　·　");
  }
  function detailContent(data,local) {
    const b={...local,...data,hasCover:!!(data.filename||local?.hasCover)};
    const pane=el("div",null,"profile"), header=el("div",null,"d-row");
    const info=el("div");
    info.append(el("h2",b.title),el("p",citation(b)));
    if(b.latest) info.append(el("p","最新章节　"+b.latest));
    if(local && b.count && b.count!==local.total) info.append(el("small","本地已保存 "+local.total+" 章"));
    header.append(cover(b),info);
    pane.append(header);
    if(b.summary) pane.append(el("p",b.summary,"synopsis"));
    else if(local && official(local)) pane.append(el("p","可联网更新作者、简介和封面。","synopsis"));
    const row=el("div",null,"d-row wrap");
    if(local) {
      if(official(b)) row.append(button("刷新资料","d-btn",()=>details(local,true),"sync"));
      row.append(button("导出电子书","d-btn",()=>publish(local,false),"file"));
      row.append(button(local.progress?"继续阅读":"开始阅读","d-btn green d-right",async()=>{
        dialog.close(); await read({...local,hasCover:b.hasCover});
      },"read"));
    } else {
      const reviews=check("同时下载段评",$("withReviews").checked,"reviews");
      reviews.firstChild.id="previewReviews";
      const time=el("p","正文先入库，长篇段评可能需要数小时以上。","suite-note");
      time.hidden=!reviews.firstChild.checked;
      reviews.firstChild.onchange=()=>{time.hidden=!reviews.firstChild.checked;};
      pane.append(reviews,time);
      row.append(button("下载选项","d-btn",()=>{
        dialog.close();navigate("download");$("downloadIds").value=b.id;
        $("withReviews").checked=reviews.firstChild.checked;
        $("withReviews").onchange();
      }));
      row.append(button(job()?.busy && job().action==="update"?"加入队列":"下载本书","d-btn green d-right",()=>{
        dialog.close();
        $("downloadIds").value=b.id;
        return requestDownload("update",false,reviews.firstChild.checked);
      },"down"));
    }
    pane.append(row);
    return pane;
  }
  async function details(item,force=false) {
    const local=library().find(b=>b.id===item.id);
    const online=official(item) && (!local || force || item.remote);
    const note=el("p",online?"正在获取作品资料…":"正在读取本地资料…");
    modal(local?"书籍详情":"作品预览",note);
    try {
      const data=official(item)?await api("detail",{book:item.id,refresh:online}):{};
      if(!note.isConnected || !dialog.open) return;
      if(!local && !data.title) throw new Error("暂时无法读取作品资料");
      if(!local) data.id=item.id;
      note.replaceWith(detailContent(data,local));
      if(online && local) await refresh();
    } catch(e) {
      if(!note.isConnected) return;
      note.textContent=e.message;
      note.append(button("重试","d-btn",()=>details(item,force),"sync"));
    }
  }
  function lookupRow(b) {
    const row=el("div",null,"shelf-book lookup-row"), info=el("div",null,"d-info");
    const inspect=()=>details({...b,remote:true});
    info.append(button(b.title,"",inspect),el("p",citation(b)));
    if(b.summary) info.append(el("p",b.summary,"brief"));
    row.append(cover(b),info,button("查看详情","d-btn",inspect,"read"));
    return row;
  }
  async function lookup(raw,preview=false) {
    const text=raw.trim();
    if(!text) throw new Error("请先输入书名或分享内容");
    const token=++searchSerial;
    const out=$("lookupList"), hint=$("lookupHint");
    const byId=preview||/https?:\/\/|书号\s*[:：]?\s*\d|^\d[\d\s,，、;；]*$|\d{18,20}/i.test(text);
    const submit=preview?$("previewBook"):$("lookupSubmit");
    submit.disabled=true;
    out.replaceChildren();
    hint.textContent=byId?"正在识别作品…":"正在搜索，请稍候…";
    try {
      if(byId) {
        const ids=await api("resolve",{text});
        if(!ids.length) throw new Error("未识别到作品链接或书号");
        if(token!==searchSerial) return;
        if(ids.length===1) {
          hint.textContent="已识别作品，可预览后确认下载。";
          await details({id:ids[0],remote:true});
          return;
        }
        if(preview) { navigate("discover"); $("lookupText").value=raw; }
        hint.textContent="已识别 "+ids.length+" 本作品，点击预览查看资料。";
        ids.forEach((id,i)=>{
          const row=el("div",null,"shelf-book");
          row.append(el("strong",library().find(b=>b.id===id)?.title || "作品 "+(i+1)+"　尾号 "+id.slice(-4)),
            button("预览","d-btn d-right",()=>details({id,remote:true})));
          out.append(row);
        });
        return;
      }
      const results=await api("lookup",{text});
      if(token!==searchSerial) return;
      hint.textContent=results.length?"找到 "+results.length+" 本作品，点击书名查看详情。":"未找到匹配的作品，试试更短的书名。";
      out.replaceChildren(...results.map(lookupRow));
    } catch(e) {
      hint.textContent=e.message;
      if(preview) tip(e.message);
    } finally { submit.disabled=false; }
  }
  $("lookupForm").onsubmit=action(e=>{e.preventDefault();return lookup($("lookupText").value);});
  $("previewBook").onclick=action(()=>lookup($("downloadIds").value,true));

  async function publish(item,audio) {
    if(!item) throw new Error("请先选择书籍");
    if(job()?.busy) throw new Error("请先等待当前任务完成");
    const data=official(item)?await api("detail",{book:item.id}):{};
    const form=el("form",null,"publish-form");
    const name=el("input");
    Object.assign(name,{id:"publishName",type:"text",value:item.title,maxLength:120,required:true});
    const nameWrap=el("label",null,"d-input stretch");
    nameWrap.append(name);
    const names=el("div",null,"d-row");
    names.append("书名",nameWrap);
    const short=item.title.split(/[（(｜|]/)[0].trim().slice(0,16);
    const variants=[["当前书名",item.title],["原名",data.original],["短名",short]].filter(([,n])=>n);
    const picker=select(variants.map(([title])=>[title,title]),"当前书名");
    picker.add(new Option("自定义","custom"));
    name.oninput=()=>{picker.value="custom";};
    name.onfocus=()=>name.select();
    picker.onchange=()=>{const found=variants.find(v=>v[0]===picker.value);if(found) name.value=found[1];else name.focus();};
    names.append(picker);form.append(names);
    const options=el("div",null,"d-row wrap");
    const picture=check("包含已缓存的封面与插图",true,"pictures");
    const comment=check("EPUB 包含已缓存的段评",false,"comments");
    const first=number(1,item.total,1,"firstChapter"),last=number(1,item.total,1,"lastChapter");
    const rate=number(-50,100,prefs.rate,"publishRate"), volume=number(1,100,prefs.volume,"publishVolume");
    const kind=select([["wav","WAV · 本机语音"],["mp3","MP3 · 在线语音"]],"wav");
    kind.id="audioKind";
    const voice=el("select");
    const hint=el("p",null,"suite-note");
    const after=select([["none","仅提示"],["folder","打开文件夹"],["file","打开成品"]],prefs.after);
    const submit=el("button",audio?"开始制作":"导出","d-btn green d-right");
    submit.type="submit"; submit.id="confirmPublish";
    if(audio) {
      const range=el("div",null,"d-row wrap");
      range.append("目录第",first,"至",last,"章",button("全书","d-bare",()=>{first.value=1; last.value=item.total;}));
      const knobs=el("div",null,"d-row wrap");
      knobs.append("语速变化（%）",rate,"音量（%）",volume);
      form.append(range,field("格式",kind),field("声音",voice),knobs,hint);
      let version=0;
      kind.onchange=action(async()=>{
        const request=++version, target=el("select");
        submit.disabled=true;
        hint.textContent=kind.value==="mp3"?"在线生成会将所选章节正文发送给微软语音服务，提交前需确认。":"使用本机语音，无需联网。建议先制作一章，确认音色后再批量生成。";
        await voiceList(target,kind.value);
        if(request!==version) return;
        voice.replaceChildren(...target.children);
        if(kind.value==="wav" && [...voice.options].some(o=>o.value===prefs.voice)) voice.value=prefs.voice;
        submit.disabled=false;
      });
      kind.onchange();
    } else {
      const onFormat=()=>{
        const kinds=[...options.querySelectorAll("input:checked")].map(n=>n.value);
        submit.disabled=!kinds.length;
        picture.hidden=!official(item)||!kinds.some(k=>k==="epub"||k==="pdf");
        comment.hidden=!official(item)||!kinds.includes("epub");
        hint.textContent=kinds.includes("chapters")?"分章导出将生成 "+item.total+" 个 TXT 文件，保存在独立文件夹。":
          kinds.length>1?"多种格式会分别保存。若选打开成品，将打开所在目录。":"导出不会改变阅读进度或覆盖同名文件。";
      };
      for(const [f,title] of [["epub","EPUB"],["pdf","PDF"],["txt","整本 TXT"],["chapters","分章 TXT"]]) {
        options.append(check(title,prefs.format===f,f));
      }
      options.onchange=onFormat;
      form.append(options,picture,comment,hint);
      onFormat();
    }
    const destination=el("div",null,"suite-line"), path=el("span",prefs.directory||"书库内的导出文件夹","path-label");
    path.title=path.textContent;
    destination.append("保存到",path,button("选择目录","d-btn",async()=>{
      await folder(); path.title=path.textContent=prefs.directory||"书库内的导出文件夹";
    },"folder"));
    const tail=el("div",null,"d-row");
    tail.append("完成后",after,submit);
    const warning=el("p",null,"danger");
    form.append(destination,tail,warning);
    modal(audio?"制作分章有声书":"导出电子书",form);
    form.onsubmit=action(async e=>{
      e.preventDefault();
      const formats=audio?[kind.value]:[...options.querySelectorAll("input:checked")].map(n=>n.value);
      if(!name.value.trim()||!formats.length) {warning.textContent="请填写书名并选择格式";return;}
      const task={action:"publish",book:item.id,name:name.value.trim(),formats,after:after.value};
      if(audio) {
        if(+first.value>+last.value) {warning.textContent="起始章不能在结束章之后";return;}
        Object.assign(task,{start:+first.value,end:+last.value,voice:voice.value,rate:+rate.value,volume:+volume.value});
      } else Object.assign(task,{pictures:picture.firstChild.checked,comments:comment.firstChild.checked});
      if(formats.includes("mp3")) {
        const prompt=el("div");
        prompt.append("将把 ",el("strong",item.title)," 第 "+task.start+" 至 "+task.end+" 章的正文发送给微软在线语音服务生成 MP3。仅在你同意发送这些内容时继续。");
        modal("确认在线合成",prompt,()=>runJob({...task,onlineConfirmed:true}),"同意并生成");
      } else {dialog.close();await runJob(task);}
    });
  }
  function supplement(items) {
    if(job()?.busy) throw new Error("请先等待当前任务完成，或在下载管理里停止任务");
    if(!items.length || !items.every(official)) throw new Error("请先选择已下载的番茄小说");
    const one=items.length===1 ? items[0] : null;
    const total=items.reduce((n,b)=>n+b.total,0);
    const form=el("form",null,"publish-form");
    const heading=el("div",null,"d-row wrap");
    heading.append(el("strong",one ? one.title : "全部下载作品，共 "+items.length+" 本"),
                   el("span","共 "+total.toLocaleString("zh-CN")+" 章","d-right"));
    form.append(heading);
    const first=number(1,total,1,"reviewStart"), last=number(1,total,total,"reviewEnd");
    const force=check("重新获取已有段评",false,"refresh");
    force.firstChild.id="reviewRefresh";
    const status=el("p",null,"suite-note");
    status.id="reviewCoverage";
    status.setAttribute("aria-live","polite");
    const hint=el("p","只保存段评文字，正文和阅读进度不变。长篇可能需要数小时，可随时停止，之后继续补下载。","review-hint");
    const foot=el("div",null,"d-row");
    const submit=el("button","开始补下载","d-btn green d-right");
    submit.type="submit"; submit.id="confirmReviews";
    foot.append(button("取消","d-btn",()=>dialog.close()),submit);
    let serial=0, timer;
    function update() {
      const token=++serial, start=+first.value, end=+last.value;
      clearTimeout(timer);
      const valid=first.checkValidity() && last.checkValidity() && start<=end;
      submit.disabled=!valid;
      submit.textContent=force.firstChild.checked?"重新下载":"开始补下载";
      if(!valid) {status.textContent="请输入 1 到 "+total+" 之间的目录序号，起点不能晚于终点。";return;}
      if(force.firstChild.checked) {
        status.textContent="将联网重新获取所选 "+(end-start+1)+" 章的段评，原有评论会在获取成功后更新。";
        return;
      }
      if(!one) {status.textContent="按书逐本检查，跳过已缓存的段评。";return;}
      status.textContent="正在检查本地段评…";
      timer=setTimeout(async()=>{
        if(!form.isConnected || !dialog.open) return;
        try {
          const {total,ready}=await api("review-coverage",{book:one.id,start,end});
          if(serial!==token)return;
          status.replaceChildren("已有 ",el("strong",ready+" 章")," 缓存，还需补下载 ",el("strong",(total-ready)+" 章"),"。");
        } catch {if(serial===token) status.textContent="开始后会逐章检查，跳过已有段评。";}
      },200);
    }
    if(one) {
      const range=el("div",null,"d-row wrap");
      label(first,"起始章"); label(last,"结束章");
      first.oninput=last.oninput=update;
      range.append("目录第",first,"至",last,"章",button("全书","d-bare",()=>{
        first.value=1;last.value=total;update();
      }));
      if(total>20) range.append(button("从当前章起 20 章","d-bare",()=>{
        first.value=one.lastPos||1;last.value=Math.min(total,+first.value+19);update();
      }));
      form.append(range);
    }
    force.firstChild.onchange=update;
    form.append(status,force,hint,foot);
    form.onsubmit=action(async e=>{
      e.preventDefault();
      if(submit.disabled || +first.value>+last.value) return;
      clearTimeout(timer);
      const task={action:"reviews",ids:items.map(item=>item.id),refresh:force.firstChild.checked};
      if(one) Object.assign(task,{start:+first.value,end:+last.value});
      dialog.close();
      await runJob(task);
    });
    modal("补下载段评",form);
    update();
  }
  $("supplementReviews").onclick=action(()=>{
    const scope=$("toolScope").value;
    supplement(library().filter(b=>official(b)&&(scope==="all"||b.id===scope)));
  });
  for(const id of ["pubText","pubAudio"]) $(id).onclick=action(()=>publish(library().find(b=>b.id===$("pubBook").value),id==="pubAudio"));
  $("backup").onclick=action(()=>runJob({action:"backup"}));
  $("restore").onclick=action(async()=>{
    const info=await api("restore-preview",{});
    if(info.dismissed)return;
    const preview=el("div");
    preview.append(el("strong",info.created)," 创建的备份\n"+info.books+" 本书，"+info.chapters+" 章，"+info.marks+" 条书签。\n\n恢复会替换当前的书架、进度和书签。通过校验后，原数据库将保留在书库的恢复前备份文件夹。");
    modal("恢复书库",preview,()=>runJob({action:"restore",token:info.token}),"确认恢复");
  });
  window.readingExtras = window.createReadingExtras(()=>prefs);
  return {details,publish,populate,completed,supplement};
};
