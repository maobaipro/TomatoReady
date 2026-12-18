"use strict";

// This script is loaded only by the desktop host, after the offline reader.
(() => {
  const desk = $("desk"), menu = $("menu"), pane = $("settings"), dialog = $("deskDialog");
  const actionName = {update:"下载与追更", reviews:"下载段评", plan:"目录检查", export:"导出 TXT", verify:"完整性检查", import:"缓存导入",publish:"导出书籍",backup:"备份书库",restore:"恢复书库"};
  const titles = {shelf:"我的书架", marks:"我的书签", discover:"在线搜书",download:"下载管理", tools:"书库工具", settings:"设置与帮助"};
  const states = {running:"执行中", stopping:"正在停止", done:"已完成", cancelled:"已取消", failed:"未完成", idle:"暂无任务"};
  Object.assign(paths, {
    talk:"M5 4h14q2 0 2 2v10q0 2-2 2h-8l-6 4v-4q-2 0-2-2V6q0-2 2-2zM7 9h10M7 13h6",
    sound:"M3 10h4l5-5v14l-5-5H3zM16 8q4 4 0 8M19 5q7 7 0 14",
    checked:"M4.5 12l5 5 10-11", alert:"M12 5v9m0 4v.5",
    shelf:"M3 4h4v16H3zm7 0h3v16h-3zm6 1 3-1 3 15-3 1z",
    down:"M12 3v12m-5-5 5 5 5-5M4 14v5q0 2 2 2h12q2 0 2-2v-5",
    box:"M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5",
    folder:"M2 7V5q0-2 2-2h5l3 3h8q2 0 2 2v10q0 2-2 2H4q-2 0-2-2zM2 9h20",
    gear:"M9 5l1-3h4l1 3 2 1 3-.5 2 3.5-2 2v2l2 2-2 3.5-3-.5-2 1-1 3h-4l-1-3-2-1-3 .5L2 15l2-2v-2L2 9l2-3.5L7 6zM15.4 12a3.4 3.4 0 1 1-6.8 0 3.4 3.4 0 1 1 6.8 0",
    read:"M12 6Q8 3 2 4v15q6-1 10 2 4-3 10-2V4q-6-1-10 2v15",
    chev:"M5 9l7 7 7-7", toc:"M3 6h1m4 0h13M3 12h1m4 0h13M3 18h1m4 0h13",
    filter:"M3 5h18M6 12h12m-9 7h6", rows:"M3 4h4v4H3zm0 6h4v4H3zm0 6h4v4H3zM11 6h10m-10 6h10m-10 6h10",
    grid:"M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z",
    link:"M10 14l4-4m-5-1 4-4a4 4 0 1 1 6 6l-4 4m0 0-4 4a4 4 0 1 1-6-6l4-4",
    sync:"M20 5v5h-5M4 19v-5h5M4 9a8 8 0 0 1 14-2l2 3M4 14l2 3a8 8 0 0 0 14-2",
    shield:"M12 2q3 3 8 3v6q0 6-8 11-8-5-8-11V5q5 0 8-3m-4 9 3 3 5-5",
    more:"M5 12a.8.8 0 1 1-1.6 0 .8.8 0 1 1 1.6 0M12.8 12a.8.8 0 1 1-1.6 0 .8.8 0 1 1 1.6 0M20.6 12a.8.8 0 1 1-1.6 0 .8.8 0 1 1 1.6 0",
    arrow:"M3 12h17m-6-6 6 6-6 6", back:"M21 12H4m6-6-6 6 6 6"
  });
  all("[data-d]").forEach(i => icon(i.dataset.d,i));
  let page = "shelf", library = [], pending = [], currentJob, lastOperation, allMarks = [];
  let source = "全部来源", order = "最近阅读", noticeTimer, menuOwner, polling, fetching = 0;
  const imported = b => b.id.startsWith("txt-");
  const official = () => library.filter(b=>!imported(b));
  const activePage = () => !desk.hidden;
  const queueUI = window.createQueue({api,runJob,paintJob,navigate,refresh,tip,failure});
  const suite = window.createSuite({button,modal,action,dialog,navigate,runJob,tip,refresh,read,
    library:()=>library,job:()=>currentJob,requestDownload});
  window.desktopSnapshot = () => ({
    progress:chapter && !app.hidden ? progressData() : null,
    settings:prefTimer ? settings : null
  });
  const sourceName = b => imported(b) ? "本地 TXT" : "番茄小说";
  const format = n => Number(n).toLocaleString("zh-CN");
  const words = b => b.chars >= 10000 ? (b.chars / 10000).toFixed(1) + " 万字" : format(b.chars || 0) + " 字";

  function tip(text,timeout = 3200) {
    if (!activePage()) return toast(text);
    $("deskToast").textContent = text;
    $("deskToast").hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { $("deskToast").hidden = true; },timeout);
  }
  function failure(e) { tip(e.message || String(e),5500); }
  function action(fn) {
    return async e => {
      try { await fn(e); } catch (err) { failure(err); }
    };
  }
  function button(text, cls, fn, symbol) {
    const node = el("button",text,cls);
    node.type = "button";
    if (symbol) node.prepend(icon(symbol));
    node.onclick = action(fn);
    return node;
  }
  function blank(message,symbol="books") {
    const node = el("div",null,"d-blank");
    node.append(icon(symbol),message);
    return node;
  }
  function modal(title,text,proceed,verb) {
    $("dialogTitle").textContent = title;
    $("deskContent").replaceChildren(text);
    $("confirmRow").hidden = !proceed;
    $("acceptBtn").textContent = verb || "确认";
    $("acceptBtn").onclick = action(async () => {
      dialog.close();
      if (proceed) await proceed();
    });
    dialog.showModal();
    if (proceed) $("abortBtn").focus();
  }
  function emphasize(before, name, after) {
    const message = document.createDocumentFragment();
    message.append(before,el("strong",name),after);
    return message;
  }
  $("abortBtn").onclick = $("closeDesk").onclick = () => dialog.close();
  function closeMenu() { menu.hidden = true; menuOwner = null; }
  function popup(anchor,choices) {
    if (anchor === menuOwner) return closeMenu();
    menuOwner = anchor;
    const rect = anchor.getBoundingClientRect();
    menu.replaceChildren();
    for (const [name,symbol,fn,id,cls] of choices) {
      const option = button(name, cls, async () => { closeMenu(); await fn(); },symbol);
      if (id) option.id = id;
      menu.append(option);
    }
    menu.hidden = false;
    menu.style.left = Math.max(8,rect.right-menu.offsetWidth) + "px";
    const y = rect.bottom+7+menu.offsetHeight < innerHeight ? rect.bottom+7 : rect.top-7-menu.offsetHeight;
    menu.style.top = Math.max(8,y)+"px";
  }
  window.addEventListener("resize",closeMenu);
  $("dMain").addEventListener("scroll",closeMenu);
  document.addEventListener("pointerdown",e => {
    if (!menu.contains(e.target) && !menuOwner?.contains(e.target)) closeMenu();
  });
  document.addEventListener("keydown",e => {
    if (!activePage() || dialog.open) return;
    if (e.key === "Escape") closeMenu();
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if ($("searchWrap").hidden) navigate("shelf");
      $("searchBooks").focus();
      $("searchBooks").select();
    }
  });
  const homeButton = button("书架","", () => leaveReader(), "back");
  homeButton.id = "backHome";
  document.querySelector(".tools").prepend(homeButton);
  $("shelfBtn").onclick = action(() => leaveReader());
  $("continue").onclick = action(() => toc[index+1] ? go(index+1) : leaveReader());
  $("shelfBtn").hidden = true;
  $("hideRail").style.marginLeft = "auto";
  document.querySelector(".brandbar img").src = "brand.svg";

  function setPanel() {
    if (page === "settings" && activePage()) {
      $("deskSettings").append(pane);
      pane.hidden = false;
    } else {
      app.append(pane);
      preferences(false);
    }
  }
  async function read(b,mode,target) {
    if (!b || !activePage()) return;
    if (currentJob?.busy && currentJob.action==="restore") throw new Error("书库恢复后即可阅读");
    closeMenu();
    desk.hidden = true;
    setPanel();
    app.classList.remove("open-rail","collapsed","focused");
    app.hidden = false;
    $("focus").replaceChildren(icon("focus"));
    label($("focus"),"专注阅读　F");
    try {
      const item = target ? {...b,progress:target} : b;
      await openBook(item);
      if (target) {
        restore(target,true);
        refreshProgress();
      }
      if (mode === "toc") { rail(true); selectTab("toc"); locate(true); }
      if (mode === "marks") { rail(true); selectTab("marks"); }
    } catch (err) {
      await leaveReader();
      throw err;
    }
  }
  async function leaveReader() {
    await window.readingExtras.leave();
    await persist();
    ++navigation;
    ++searchVersion;
    clearTimeout(searchTimer);
    clearTimeout(progressTimer);
    chapter = book = savedPlace = null;
    index = -1;
    marks = []; toc = [];
    $("items").replaceChildren();
    body.replaceChildren();
    app.hidden = true;
    desk.hidden = false;
    document.title = "番茄书房";
    await refresh();
  }
  function progressOf(b) {
    if (!b.progress || !b.lastPos) return 0;
    const line = b.portion ?? ((b.progress.paragraph + b.progress.fraction) / Math.max(1,b.lastLines));
    return Math.min(100,100*(b.lastPos-1+line)/b.total);
  }
  function hero(b) {
    const has = !!b, started = !!b?.progress;
    $("heroLabel").textContent = has ? (started ? "最近阅读" : "书架精选") : "欢迎来到番茄书房";
    $("heroName").textContent = has ? b.title : "从第一本书开始";
    $("heroName").title = $("heroName").textContent;
    $("heroSubtitle").textContent = has ? (started ? "上次读到　" + b.lastTitle :
      (b.author || "佚名")+"　·　"+format(b.total)+" 章　·　"+words(b)) : "导入本地 TXT，或通过书号添加小说。";
    $("heroSubtitle").title = $("heroSubtitle").textContent;
    $("openHero").replaceChildren(has ? (started ? "继续阅读" : "开始阅读") : "导入 TXT", icon("arrow"));
    $("openHero").onclick = action(() => has ? read(b) : $("desktopFile").click());
    $("heroToc").replaceChildren(icon(has ? "toc" : "down"),has ? "目录" : "下载小说");
    $("heroToc").onclick = action(() => has ? read(b,"toc") : navigate("download"));
  }
  function bookOptions(b,anchor) {
    const choices = [
      ["书籍详情","read",()=>suite.details(b),"bookDetails"],
      ["查看目录","toc",()=>read(b,"toc")],
      ["本书书签","bookmark",()=>read(b,"marks")],
      ["导出电子书","file",()=>suite.publish(b,false),"bookPublish"],
      ["制作有声书","sound",()=>suite.publish(b,true),"bookAudio"]
    ];
    if (imported(b)) {
      choices.push(["移除副本","trash",()=>modal("移除导入的 TXT",emphasize("移除 ",b.title," 的导入副本、进度和书签？原始文件会保留。"),async ()=>{
        await api("remove-import",{book:b.id});
        await refresh();
        tip("已移除导入的副本");
      },"确认移除"),null,"danger"]);
    } else {
      choices.push(queueUI.bookOption(b),["追更本书","sync",()=>runJob({action:"update",ids:[b.id]})],
        ["补下载段评","talk",()=>suite.supplement([b]),"bookReviews"],
        ["检查目录","toc",()=>runJob({action:"plan",ids:[b.id]})],
        ["完整性检查","shield",()=>runJob({action:"verify",ids:[b.id],txt:true})],
        ["导出 TXT","file",()=>runJob({action:"export",ids:[b.id]})]);
    }
    popup(anchor,choices);
  }
  function bookRow(b) {
    const entry = el("div",null,"shelf-book");
    entry.dataset.id = b.id;
    const face = button("","d-cover",()=>read(b));
    label(face,"阅读 "+b.title);
    face.append(cover(b));
    const info = el("div",null,"d-info");
    const name = button(b.title,"",()=>read(b)); name.title = b.title;
    const tags = el("div",null,"d-tags");
    tags.append(el("span",sourceName(b),imported(b)?"imported":""),el("small",format(b.total)+" 章 · "+words(b)));
    if (b.paused || b.status) tags.append(el("span",b.paused?"已暂停追更":b.status));
    info.append(name,el("p",b.author || "佚名"),tags);
    const progress = el("div",null,"d-progress");
    const row = el("div",null,"d-row"), trackNode = el("div",null,"d-track"), bar = el("div");
    const ratio = progressOf(b);
    const pct = ratio === 0 ? "0%" : ratio === 100 ? "100%" : ratio < .1 ? "<0.1%" : (Math.floor(ratio*10)/10).toFixed(1)+"%";
    row.append(el("span",ratio === 100 ? "已读完" : b.progress ? "阅读进度" : "未开始"),el("small",pct));
    bar.style.width = ratio+"%";
    trackNode.append(bar); progress.append(row,trackNode);
    progress.title = b.lastTitle || "未开始阅读";
    const actions = el("div",null,"d-actions");
    const more = button("","icon",()=>bookOptions(b,more),"more");
    label(more,"更多操作");
    actions.append(button(b.progress?"继续阅读":"开始阅读","d-btn read-book",()=>read(b)),more);
    entry.append(face,info,progress,actions);
    return entry;
  }
  function drawShelf() {
    const q = $("searchBooks").value.toLowerCase().trim();
    $("hero").hidden = !!q;
    $("listLabel").textContent = q ? "搜索结果" : "全部书籍";
    const rows = library.filter(b=>(source==="全部来源" || source===sourceName(b)) &&
      [b.title,b.author,b.id].join(" ").toLowerCase().includes(q));
    if (order === "按书名") rows.sort((a,b)=>a.title.localeCompare(b.title,"zh-CN"));
    if (order === "按字数") rows.sort((a,b)=>b.chars-a.chars);
    $("bookCount").textContent = rows.length;
    $("deskBooks").replaceChildren(...rows.map(bookRow));
    if (!rows.length) $("deskBooks").append(blank(library.length ?
      "没有匹配的作品，试试其他关键词或来源。" : "你的书架还是空的。添加的书会显示在这里。",library.length?"search":"shelf"));
  }
  for (const [id,choices] of [["filterType",["全部来源","番茄小说","本地 TXT"]],["sortBooks",["最近阅读","按书名","按字数"]]]) {
    $(id).onclick = ()=>popup($(id),choices.map(value=>[value,null,()=>{
      if (id === "sortBooks") order = value;
      else source = value;
      $(id).querySelector("span").textContent = value;
      drawShelf();
    },null,$(id).querySelector("span").textContent === value ? "chosen" : ""]));
  }
  for (const id of ["asList","asGrid"]) {
    $(id).onclick = () => {
      $("deskBooks").classList.toggle("tiles",id==="asGrid");
      for (const btn of all("#layouts button")) btn.setAttribute("aria-pressed",btn.id===id);
    };
  }

  function drawMarks() {
    const q = $("searchBooks").value.trim().toLowerCase();
    const list = allMarks.filter(({b,m})=> [m.title,m.excerpt,b.title,b.author].join(" ").toLowerCase().includes(q));
    const results = list.map(({b,m})=>{
      const box = el("div",null,"d-mark");
      const excerpt = button("","passage",()=>read(b,"",m));
      excerpt.append(el("strong",b.title+"　·　"+m.title),el("p",m.excerpt),
        el("small",new Date(m.updated).toLocaleDateString("zh-CN")+"　·　第 "+(m.paragraph+1)+" 段"));
      const remove = button("","icon",()=>modal("移除书签",emphasize("移除 ",b.title," 中这一段的书签？"),async ()=>{
        await api("mark",{book:b.id,chapter:m.chapter,paragraph:m.paragraph,fraction:m.fraction,enabled:false});
        await refresh();
      },"移除"),"trash");
      label(remove,"移除书签");
      box.append(icon("bookmark"),excerpt,remove);
      return box;
    });
    $("deskMarks").replaceChildren(...results);
    if (!results.length) $("deskMarks").append(blank(q?"没有匹配的书签":"阅读时按 B，收藏当前段落。","bookmark"));
    $("markLead").textContent = "共 "+results.length+" 条书签，点击摘录回到原文。";
  }
  async function loadMarks() {
    const token = ++fetching;
    const rows = [];
    for (const b of library.filter(b=>b.marks)) {
      if (token !== fetching) return;
      const result = await api(forBook("marks",b.id));
      for (const m of result) rows.push({b,m});
    }
    if (token === fetching && page === "marks") {
      allMarks = rows.sort((a,b)=>b.m.updated-a.m.updated);
      drawMarks();
    }
  }
  $("searchBooks").oninput = () => page === "marks" ? drawMarks() : drawShelf();

  function renderScope(job) {
    const list = official(), select = $("toolScope"), prev = select.value;
    select.replaceChildren(new Option("全部下载作品　"+list.length+" 本","all"));
    for (const b of list) select.add(new Option(b.title,b.id));
    select.value = list.some(b=>b.id===prev) ? prev : "all";
    $("pendingCard").hidden = !pending.length;
    $("pendingList").replaceChildren(...pending.map((item,i)=>{
      const row = el("div",null,"d-row");
      const title = library.find(b=>b.id===item.id)?.title || job.results.find(r=>r.book===item.id)?.title;
      row.append(el("strong",title || "待下载的书 "+(i+1)),el("span","已下载 "+format(item.count)+" 章"),
        button("继续下载","d-btn d-right job-start",()=>runJob({action:"update",ids:[item.id],workers:+$("threads").value,withReviews:$("withReviews").checked})));
      return row;
    }));
  }
  function navigate(name) {
    closeMenu();
    if (name !== page) $("searchBooks").value = "";
    page = name;
    $("pageTitle").textContent = titles[page];
    for (const node of all("[data-page]")) {
      if (node.dataset.page === page) node.setAttribute("aria-current","page");
      else node.removeAttribute("aria-current");
    }
    for (const key in titles) $("page-"+key).hidden = key!==page;
    $("searchWrap").hidden = !["shelf","marks"].includes(page);
    $("searchBooks").placeholder = page==="marks"?"搜索书名、书签内容":"搜索书名、作者";
    $("addBook").hidden = page==="settings";
    setPanel();
    if (page==="shelf") { hero(library[0]); drawShelf(); }
    if (page==="marks") loadMarks().catch(failure);
    if (page==="discover") $("lookupText").focus();
    $("dMain").scrollTop = 0;
  }
  all("[data-page]").forEach(btn=>btn.onclick=()=>navigate(btn.dataset.page));
  async function refresh(initial = false) {
    const data = await api("shelf",{});
    library = data.books;
    pending = data.pending;
    books = library;
    suite.populate(data,initial);
    if (initial) configure(data.settings,false);
    $("homePath").textContent = data.home;
    $("markBadge").textContent = library.reduce((sum,b)=>sum+b.marks,0) || "";
    renderScope(data.job);
    paintJob(data.job);
    if (activePage()) {
      if (page === "shelf") { hero(library[0]); drawShelf(); }
      if (page === "marks") await loadMarks();
    }
  }
  $("addBook").onclick = () => popup($("addBook"),[
    ["在线搜书","search",()=>navigate("discover"),"addSearch"],
    ["导入本地 TXT","file",()=>$("desktopFile").click(),"addTxt"],
    ["通过书号下载","down",()=>{navigate("download");$("downloadIds").focus();},"addOnline"]
  ]);
  $("desktopFile").onchange = action(async () => {
    const input = $("desktopFile"), files = [...input.files];
    input.value = "";
    if (!files.length) return;
    $("addBook").disabled = $("openHero").disabled = true;
    const failed = [];
    let added = 0;
    try {
      for (const [i,file] of files.entries()) {
        tip("正在导入 "+(i+1)+" / "+files.length+"　"+file.name,30000);
        try {
          if (file.size>64*1024*1024) throw new Error("文件超过 64 MiB");
          const info = await api("import?name="+encodeURIComponent(file.name),file);
          if (!info.existing) added++;
        } catch (e) { failed.push(file.name+"　"+e.message); }
      }
      source = "全部来源";
      $("filterType").querySelector("span").textContent = source;
      $("searchBooks").value = "";
      navigate("shelf");
      await refresh();
      const duplicate = files.length-added-failed.length;
      const summary = [added && "已导入 "+added+" 本", duplicate && duplicate+" 本已在书架"].filter(Boolean).join("，");
      clearTimeout(noticeTimer);
      $("deskToast").hidden = true;
      if (failed.length) modal("有文件未能导入",[summary,...failed].filter(Boolean).join("\n"));
      else tip(summary);
    } finally { $("addBook").disabled = $("openHero").disabled = false; }
  });

  function resultRow(result,job,i) {
    const row = el("div",null,"task-result");
    row.dataset.state = result.state;
    const item = library.find(b=>b.id === result.book);
    const title = result.title || item?.title || (job.results.length>1 ? "第 "+(i+1)+" 本" : "");
    const details = el("div");
    if (title) details.append(el("strong",title));
    details.append(el("span",result.message));
    const symbol = result.state==="done" ? "checked" : result.state==="cancelled" ? "x" : "alert";
    row.append(icon(symbol),details);
    const readable = item && (result.reviewResult || (job.action==="update" && ["done","warning"].includes(result.state)));
    if ((result.state === "done" && !job.busy) || readable) {
      if (["publish","backup","restore"].includes(job.action)) {
        row.append(button(job.action==="restore"?"查看原库":"打开文件夹","d-btn d-right",()=>api("reveal",{location:"output"}),"folder"));
      } else if (job.action==="export") {
        if (job.results.length===1) row.append(button("打开文件夹","d-btn d-right",()=>api("reveal",{location:"txt"}),"folder"));
      } else if (item) {
        row.append(button(item.progress ? "继续阅读" : "开始阅读","d-btn d-right",()=>read(item),"read"));
      }
    }
    return row;
  }
  function paintJob(job) {
    currentJob = job;
    $("jobDot").hidden = !job.busy;
    $("jobPanel").hidden = job.state==="idle";
    const single = job.state==="done" && job.results.length===1;
    $("jobHeading").hidden = single && job.action!=="verify";
    $("jobTitle").textContent = actionName[job.busy ? job.phase || job.action : job.action] || "任务进度";
    $("jobState").textContent = states[job.state];
    $("jobState").dataset.state = job.state;
    $("jobMeter").hidden = !job.busy;
    $("jobBook").textContent = job.title;
    $("jobBook").hidden = !job.title;
    const downloading = job.total>0 && job.action!=="plan";
    if (downloading) {
      $("jobProgress").max = job.total;
      $("jobProgress").value = job.current;
    } else $("jobProgress").removeAttribute("value");
    $("jobDetail").textContent = downloading ? format(job.current)+" / "+format(job.total)+" 章" :
      (job.phase==="reviews" ? "检查本地段评…" : "");
    $("jobResults").replaceChildren(...job.results.map((r,i)=>resultRow(r,job,i)));
    const tool = ["publish","backup","restore"].includes(job.action);
    $("jobReport").hidden = tool || !job.results.some(r=>!r.reviewResult && (r.state==="warning" || r.state==="failed"));
    $("stopJob").hidden = !job.busy;
    $("stopJob").disabled = job.state==="stopping";
    $("retryJob").hidden = tool || !lastOperation || !["failed","cancelled"].includes(job.state);
    for (const btn of all(".job-start")) {
      const needBooks = ["updateAll","verifyAll","exportAll","syncScope","supplementReviews"].includes(btn.id);
      btn.disabled = job.busy || (needBooks && !official().length) || (["pubText","pubAudio"].includes(btn.id)&&!library.length);
    }
    queueUI.paint(job,library);
    clearTimeout(polling);
    if (job.busy) polling = setTimeout(pollJob,650);
  }
  async function pollJob() {
    try {
      const state = await api("job",{});
      const newResult = state.busy && state.action==="update" &&
        state.results.length !== currentJob?.results.length;
      paintJob(state);
      if (newResult) {
        // Make committed editions readable while the longer review pass continues.
        await refresh();
        suite.completed(state);
      }
      if (!state.busy) {
        await refresh(state.action==="restore" && state.state==="done");
        suite.completed(state);
        if (!activePage() || page!=="download") {
          const r = state.results[0];
          tip(state.results.length===1 && r.title ? r.title+"　"+r.message :
            (actionName[state.action] || "任务")+states[state.state]);
        }
      }
    } catch (err) {
      failure(err);
      polling = setTimeout(pollJob,2500);
    }
  }
  async function runJob(obj) {
    if (currentJob?.busy) {
      if(queueUI.canAppend(currentJob,obj)) return queueUI.append(obj);
      navigate("download");
      throw new Error("请等待当前任务结束，或先停止任务。");
    }
    if (obj.all && !official().length) throw new Error("书库中还没有下载作品");
    const route = {import:"cache",backup:"backup",restore:"restore"}[obj.action] || "run";
    const data = await api(route,obj);
    if (data.dismissed) return;
    lastOperation = obj;
    navigate("download");
    paintJob(data);
    $("jobPanel").scrollIntoView({block:"nearest"});
    if (!data.busy) await refresh();
  }
  $("stopJob").onclick = action(async () => {
    const state = await api("stop",{});
    paintJob(state);
    if (!state.busy) await refresh();
  });
  $("retryJob").onclick = action(()=>currentJob?.retryable ? queueUI.retry() : runJob(lastOperation));
  $("strategy").onchange = ()=>{ $("recentWrap").hidden = $("strategy").value!=="recent"; };
  $("withReviews").onchange = ()=>{ $("reviewNotice").hidden = !$("withReviews").checked; };
  async function requestDownload(mode,whole=false,withReviews=$("withReviews").checked) {
    const raw = $("downloadIds").value.trim();
    let ids = [];
    if (!whole) {
      if(!/\d|https?:\/\//i.test(raw)) {
        $("downloadIds").focus();
        throw new Error("请输入数字书号或粘贴作品分享链接");
      }
      ids = await api("resolve",{text:raw});
      if (!ids.length) { $("downloadIds").focus(); throw new Error("请先输入番茄小说书号"); }
    }
    const strategy = $("strategy").value;
    const count = +$("recent").value;
    if (strategy==="recent" && (!Number.isInteger(count) || count<1 || count>100000)) throw new Error("复核章数应为 1 至 100000 的整数");
    const opts = {action:mode,ids,all:whole,workers:+$("threads").value,withReviews:mode==="update" && withReviews,
      recent: strategy==="new"?0:strategy==="recent"?count:null,full:strategy==="full",
      markPrivate:$("markPrivate").checked,acceptRemoved:$("acceptRemoved").checked};
    if (mode==="update" && (opts.acceptRemoved || opts.full || whole)) {
      const what = whole ? "书架上未暂停追更的作品" : ids.length+" 本作品";
      modal("确认追更",emphasize("即将联网更新",what,"。"+(opts.full?"将重新下载全书进行核对。":"")+
        (opts.withReviews?"正文保存后将补齐全书段评，长篇耗时较久。":"")+
        (opts.acceptRemoved?"目录中已撤下的条目会从正式书库移除。原先导出的 TXT 会保留。":"")),()=>runJob(opts),"开始");
    } else return runJob(opts);
  }
  $("downloadForm").onsubmit = action(e=>{ e.preventDefault(); return requestDownload("update"); });
  $("runPlan").onclick = action(()=>requestDownload("plan"));
  $("updateAll").onclick = action(()=>requestDownload("update",true));
  for (const [id,op] of [["verifyAll","verify"],["exportAll","export"],["syncScope","update"]]) {
    $(id).onclick = action(()=>{
      const scope = $("toolScope").value;
      const params = scope==="all"?{all:true}:{ids:[scope]};
      return runJob({action:op,...params,txt:$("checkTxt").checked});
    });
  }
  $("importCache").onclick = action(()=>runJob({action:"import"}));
  all("[data-folder]").forEach(btn=>btn.onclick=action(()=>api("reveal",{location:btn.dataset.folder})));
  $("helpBtn").onclick = () => {
    const guide = el("div");
    for (const [title,copy] of [
      ["添加书籍","在线搜书可按书名查找并预览，也可粘贴分享文字。支持导入 64 MiB 以内的 UTF-8、GB18030 和带 BOM 的 UTF-16 文本。"],
      ["朗读与段评","点扬声器从当前段落朗读。开启段评后，点段尾的数字查看评论。可在高级设置关闭预加载，按需加载本章段评。"],
      ["阅读快捷键","左右方向键翻章，空格下翻。按 B 收藏段落，Ctrl + K 搜正文，G 跳章，F 切换专注，N 切换夜间。"],
      ["下载管理","检查目录、追更和续传。校验通过后自动导出简体 TXT。可勾选同时下载段评，正文就绪后即可阅读。"],
      ["离线段评","在书架的更多操作或书库工具中选择补下载段评。默认只补缺失的章节，已保存的评论可离线阅读，也可随 EPUB 导出。"],
      ["书库工具","导出 EPUB、PDF 和 TXT，生成分章有声书，或备份与恢复书库。在线 MP3 会将所选正文发给微软，本地 WAV 和阅读页朗读无需联网。"]
    ]) {
      const section = el("div",null,"guide-section");
      section.append(el("strong",title),el("p",copy));
      guide.append(section);
    }
    modal("使用指南",guide);
  };
  $("licenseBtn").onclick = action(async ()=>{
    const {text} = await api("guide",{license:true});
    modal("TomatoReady · 番茄书房 1.2.0",el("pre","本地阅读与下载管理工具\n内置 Tomato Novel Downloader v2.5.2，使用 OpenCC 词典和 Microsoft Edge WebView2。\n\n"+text));
  });
  refresh(true).catch(e => modal("载入书库失败",e.message,()=>refresh(true),"重试"));
})();
