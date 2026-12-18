"use strict";

const $ = id => document.getElementById(id);
const all = selector => document.querySelectorAll(selector);
const view = $("viewport"), body = $("body"), app = $("app");
const mobile = matchMedia("(max-width:860px)");
const client = crypto.randomUUID();
let books = [], book, toc = [], chapter, index = -1, marks = [];
let tab = "toc", reverse = false, navigation = 0, seq = 0, searchVersion = 0;
let queries = {toc: "", marks: "", find: ""};
let toastTimer, progressTimer, searchTimer, prefTimer;
let savedPlace, settings, light = "paper";

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function svg(tag, props) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(props)) node.setAttribute(k, v);
  return node;
}
const paths = {
  books: "M3 4h4v16H3zM10 4v16M13 5l4-1 4 15-4 1z",
  x: "M6 6l12 12M6 18 18 6",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0M16 16l5 5",
  sort: "M3 6h11M3 11h8M3 16h5M18 4v16m-4-4 4 4 4-4",
  locate: "M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0M12 1v5m0 12v5M1 12h5m12 0h5M14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
  keys: "M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M6 9h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M6 12h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M9 15h6",
  panel: "M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M9 4v16",
  bookmark: "M5.5 21V5a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v16L12 16.6z",
  moon: "M20.6 14A9 9 0 0 1 10 3.4 9 9 0 1 0 20.6 14z",
  sun: "M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M1 12h2m18 0h2M12 1v2m0 18v2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4",
  focus: "M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5",
  exit: "M8 3v6H2m14-6v6h6M8 21v-6H2m14 6v-6h6",
  left: "m15 5-7 7 7 7", right: "m9 5 7 7-7 7",
  plus: "M12 4v16M4 12h16",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2",
  file: "M5 3h10l4 4v14H5zM9 11h6m-6 4h5",
  trash: "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
};
function icon(name, node = el("i")) {
  const pic = svg("svg", {viewBox: "0 0 24 24", "aria-hidden": "true"});
  pic.append(svg("path", {d: paths[name]}));
  node.replaceChildren(pic);
  return node;
}
function label(node, text) {
  node.title = text;
  node.setAttribute("aria-label", text);
}
all("i[data-i]").forEach(node => icon(node.dataset.i, node));
all(".icon[title]").forEach(node => label(node, node.title));

// A local vector cover for books with no bundled cover image.
function cover(item) {
  if (item.hasCover && document.body.hasAttribute("data-desktop")) {
    const image = el("img", null, "cover");
    image.alt = "";
    image.onerror = () => image.replaceWith(cover({...item,hasCover:false}));
    image.src = "media/" + encodeURIComponent(item.id) + "/cover";
    return image;
  }
  const pic = svg("svg", {viewBox: "0 0 96 128", class: "cover", "aria-hidden": "true"});
  const palettes = [
    ["#dcaa76","#be613e","#843e31","#462c2b"],
    ["#d0b48e","#788b79","#456961","#243f40"],
    ["#d2b597","#8794a2","#58627a","#2c364e"]
  ];
  const [sky, far, mid, ink] = palettes[item.title.codePointAt(0) % palettes.length || 0];
  pic.append(
    svg("rect", {width:96, height:128, fill:sky}),
    svg("circle", {cx:32, cy:44, r:17, fill:"#ffebbd"}),
    svg("path", {d:"M0 66l11-5 8 1 13-10 7 3 10-7 7-1 10 8 4-2 26 8v67H0Z", fill:far}),
    svg("path", {d:"M0 72l14-4 17 7 6-4 10 2 22-13 11 2 16-8v74H0Z", fill:mid}),
    svg("path", {d:"M0 75l15 3 8 5 17-1 10 6 13-4 8 1 25-9v52H0Z", fill:ink}),
    svg("path", {d:"M22 19q5 0 7 3 1-4 6-5M36 26q3-1 5 1 1-3 4-4", fill:"none", stroke:ink, "stroke-width":1.4}),
    svg("path", {d:"M7 0v128", stroke:"#0002", "stroke-width":2})
  );
  const title = Array.from(item.title.replace(/[\s：:·，。]/gu,"")).slice(0,7);
  const top = 17, size = Math.min(15, Math.floor(98 / title.length));
  pic.append(svg("rect", {x:65, y:10, width:22, height:size*title.length+11, fill:"#fff2d6"}));
  title.forEach((c, i) => {
    const glyph = svg("text", {x:76, y:top+(i+0.77)*size, "text-anchor":"middle",
      "font-family":"serif", "font-weight":600, "font-size":size-1, fill:"#392d23"});
    glyph.textContent = c;
    pic.append(glyph);
  });
  pic.append(svg("rect", {x:72, y:top+size*title.length+9, width:8, height:8, fill:"#c84328"}));
  return pic;
}

async function api(route, payload, signal) {
  const upload = payload instanceof File;
  let result;
  try {
    result = await fetch("api/" + route, payload == null ? {} : {
      method:"POST", signal, headers:{"Content-Type":upload ? "application/octet-stream" : "application/json"},
      body:upload ? payload : JSON.stringify(payload)
    });
  } catch {
    throw new Error(document.body.hasAttribute("data-desktop")
      ? "本地连接已断开，请重新打开番茄书房。"
      : "本地连接已断开，请重新双击启动阅读器.cmd。");
  }
  const data = await result.json();
  if (!result.ok) throw new Error(data.error || "操作失败，请重试");
  return data;
}
const forBook = (route, id) => route + "?book=" + encodeURIComponent(id);
function beacon(route, data) {
  navigator.sendBeacon("api/" + route, new Blob([JSON.stringify(data)], {type:"application/json"}));
}
function toast(text) {
  clearTimeout(toastTimer);
  $("toast").textContent = text;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 2300);
}
function error(e) {
  if ($("shelf").open) {
    $("libraryNote").classList.add("error");
    $("libraryNote").textContent = e.message;
  } else toast(e.message);
}

function summary(item) {
  const n = item.chars || 0;
  return item.total + " 章 · " + (n >= 10000 ? (n/10000).toFixed(1) + " 万" : n) + "字";
}
function guide(text, symbol = "search") {
  const box = el("div", null, "empty");
  box.append(icon(symbol), text);
  return box;
}
function drawBooks() {
  const needle = $("filter").value.trim().toLowerCase();
  const rows = books.filter(b => (b.title + " " + b.author).toLowerCase().includes(needle)).map(item => {
    const row = el("button", null, "book");
    const info = el("div");
    const imported = item.id.startsWith("txt-");
    info.append(el("b", item.title), el("span", (item.author || "佚名") + (imported ? " · 本地 TXT" : "")), el("span", summary(item)));
    if (item.lastTitle) {
      const last = el("span", "上次读到　" + item.lastTitle);
      last.title = item.lastTitle;
      info.append(last);
    }
    row.append(cover(item), info, el("span", item.progress ? "继续阅读" : "开始阅读", "open"));
    row.onclick = () => openBook(item).catch(error);
    const entry = el("div", null, "shelf-row");
    entry.append(row);
    if (imported) {
      const remove = el("button", null, "icon");
      remove.append(icon("trash"));
      label(remove, "移除导入的 TXT 副本");
      remove.onclick = () => confirmRemoval(item);
      entry.append(remove);
    }
    return entry;
  });
  $("books").replaceChildren(...(rows.length ? rows : [guide(needle ? "没有找到这本书" : "书架还是空的，导入一本 TXT 开始阅读吧。", "books")]));
}
function confirmRemoval(item) {
  $("removeNote").replaceChildren("移除 ",el("strong",item.title)," 的本机副本、阅读进度和书签？原始 TXT 文件会保留。");
  $("confirmRemove").onclick = async () => {
    $("confirmRemove").disabled = true;
    try {
      await api("remove-import", {book:item.id});
      books = books.filter(b => b.id !== item.id);
      if (book?.id === item.id) {
        ++navigation;
        ++searchVersion;
        clearTimeout(progressTimer);
        clearTimeout(searchTimer);
        chapter = book = savedPlace = null;
        toc = [];
        marks = [];
        index = -1;
        document.title = "番茄书房";
        for (const id of ["body","items","cover","bookTitle","author","summary","markCount","heading","meta","crumb"]) {
          $(id).replaceChildren();
        }
        $("ending").hidden = $("dismissShelf").hidden = true;
      }
      $("filter").value = "";
      drawBooks();
    } catch (e) { error(e); }
    finally {
      $("confirmRemove").disabled = false;
      $("removeDialog").close();
    }
  };
  $("removeDialog").showModal();
}
const note = $("libraryNote").textContent;
async function shelf() {
  preferences(false);
  $("filter").value = "";
  $("libraryNote").textContent = note;
  $("libraryNote").classList.remove("error");
  $("dismissShelf").hidden = !chapter;
  if (chapter) {
    await persist();
    books = (await api("start")).books;
  }
  drawBooks();
  $("shelf").showModal();
}
$("shelf").oncancel = e => { if (!chapter) e.preventDefault(); };
$("shelfBtn").onclick = () => shelf().catch(error);
$("filter").oninput = drawBooks;
$("import").onclick = () => $("file").click();
$("file").onchange = async () => {
  const file = $("file").files[0];
  if (!file) return;
  $("file").value = "";
  $("import").disabled = true;
  $("libraryNote").classList.remove("error");
  $("libraryNote").textContent = "正在分章并保存到本机…";
  try {
    if (file.size > 64*1024*1024) throw new Error("请选择 64 MiB 以内的 TXT 文件");
    const imported = await api("import?name=" + encodeURIComponent(file.name), file);
    books = (await api("start")).books;
    $("filter").value = "";
    drawBooks();
    await openBook(books.find(b => b.id === imported.id));
    toast(imported.existing ? "书架中已有这本书，已继续阅读" : "已导入 " + imported.total + " 章");
  } catch (e) { error(e); }
  finally { $("import").disabled = false; }
};


// Paragraph IDs stay meaningful when a different font reflows the page.
function place() {
  const lines = body.children;
  if (!lines.length || view.scrollTop < lines[0].offsetTop) return {paragraph:0, fraction:0};
  let low = 0, high = lines.length;
  while (low + 1 < high) {
    const mid = Math.floor((low + high)/2);
    if (lines[mid].offsetTop <= view.scrollTop) low = mid;
    else high = mid;
  }
  const start = lines[low].offsetTop;
  const end = lines[low+1]?.offsetTop ?? start + lines[low].offsetHeight;
  return {paragraph:low, fraction:Math.min(1, (view.scrollTop - start)/Math.max(1, end - start))};
}
function restore(pos, highlight = false) {
  const n = Math.min(pos?.paragraph || 0, body.children.length - 1);
  const line = body.children[n];
  if (!line || (!n && !pos?.fraction && !highlight)) {
    view.scrollTop = 0;
    return;
  }
  const height = line.nextElementSibling ? line.nextElementSibling.offsetTop - line.offsetTop : line.offsetHeight;
  view.scrollTop = line.offsetTop + height * (pos?.fraction || 0);
  if (highlight) {
    line.classList.add("flash");
    line.onanimationend = () => line.classList.remove("flash");
  }
}
function chapterPortion() {
  const max = view.scrollHeight - view.clientHeight;
  return max <= 0 || view.scrollTop >= max-1 ? 1 : Math.max(0, view.scrollTop / max);
}
function progressData() {
  return {book:book.id, chapter:chapter.id, ...place(), portion:chapterPortion(), client, seq:++seq};
}
function persist(leaving = false) {
  clearTimeout(progressTimer);
  if (!chapter) return;
  const data = progressData();
  if (leaving) beacon("progress", data);
  else return api("progress", data).catch(error);
}
function track(range) {
  const max = +range.max, min = +range.min;
  range.style.setProperty("--pct", (max === min ? 0 : 100*(+range.value-min)/(max-min)) + "%");
}
function previewPosition(number) {
  $("position").textContent = number + " / " + toc.length;
  $("slider").value = number;
  $("slider").title = toc[number-1]?.title || "";
  $("slider").setAttribute("aria-valuetext", $("slider").title);
  track($("slider"));
}
function hasMark(pos) {
  return marks.some(m => m.chapter === chapter.id && m.paragraph === pos.paragraph);
}
function refreshProgress() {
  if (!chapter) return;
  savedPlace = place();
  const active = hasMark(savedPlace);
  $("save").setAttribute("aria-pressed", active);
  label($("save"), active ? "移除此处书签　B" : "添加书签　B");
  const amount = (index + chapterPortion()) / toc.length;
  $("percent").textContent = (amount === 1 ? "100" : (Math.floor(amount*1000)/10).toFixed(1)) + "%";
}
view.onscroll = () => {
  refreshProgress();
  clearTimeout(progressTimer);
  progressTimer = setTimeout(persist, 350);
};
function refreshMarks() {
  $("markCount").textContent = marks.length || "";
  for (const line of body.querySelectorAll(".marked")) line.classList.remove("marked");
  for (const m of marks) {
    if (m.chapter === chapter.id) body.children[m.paragraph]?.classList.add("marked");
  }
  refreshProgress();
}
async function changeMark(pos, enabled) {
  const id = book.id;
  const updated = await api("mark", {book:id, chapter:pos.chapter || chapter.id,
    paragraph:pos.paragraph, fraction:pos.fraction, enabled});
  if (book.id !== id) return;
  marks = updated;
  refreshMarks();
  if (tab === "marks") list();
  if (tab === "toc") {
    const scroll = $("items").scrollTop;
    list();
    $("items").scrollTop = scroll;
  }
  toast(enabled ? "已添加书签" : "已移除书签");
}
$("save").onclick = () => {
  if (!chapter) return;
  const pos = place();
  changeMark(pos, !hasMark(pos)).catch(error);
};

function locate(center = false) {
  if (tab !== "toc") return;
  const box = $("items");
  box.querySelector("[aria-current]")?.removeAttribute("aria-current");
  const current = box.querySelector('[data-index="' + index + '"]');
  if (!current) return;
  current.setAttribute("aria-current", "true");
  if (center && box.offsetHeight) {
    const delta = current.getBoundingClientRect().top - box.getBoundingClientRect().top;
    if (delta < 0 || delta + current.offsetHeight > box.clientHeight) {
      box.scrollTop += delta - (box.clientHeight-current.offsetHeight)/2;
    }
  }
}
function showChapter(next, n, pos, highlight = false) {
  index = n;
  chapter = next;
  document.title = chapter.title + " · " + book.title;
  $("crumb").textContent = book.title + "　/　" + chapter.title;
  $("heading").textContent = chapter.title;
  const length = el("span"), time = el("span");
  length.append(icon("file"), chapter.chars.toLocaleString("zh-CN") + " 字");
  time.append(icon("clock"), "约 " + Math.max(1, Math.ceil(chapter.chars/500)) + " 分钟");
  $("meta").replaceChildren(length, "·", time);
  const lines = document.createDocumentFragment();
  for (const text of chapter.body.split("\n")) lines.append(el("p", text));
  body.replaceChildren(lines);
  window.readingExtras?.entered();
  $("prev").disabled = !index;
  $("next").disabled = !toc[index+1];
  $("ending").hidden = false;
  $("continue").textContent = toc[index+1] ? "下一章　" + toc[index+1].title : "已读至最后一章 · 返回书架";
  $("slider").max = toc.length;
  $("slider").disabled = toc.length < 2;
  previewPosition(index+1);
  app.classList.remove("open-rail");
  preferences(false);
  locate(true);
  view.focus({preventScroll:true});
  restore(pos, highlight);
  refreshMarks();
  persist();
}
function fetchChapter(id, entry) {
  return api(forBook("chapter", id) + "&chapter=" + encodeURIComponent(entry.id));
}
async function openBook(item) {
  if (!item) throw new Error("书架已变化，请重新打开书架");
  const token = ++navigation;
  const [catalog, bookmarks] = await Promise.all([
    api(forBook("catalog",item.id)), api(forBook("marks",item.id))
  ]);
  if (token !== navigation) return;
  if (!catalog.length) throw new Error("本书还没有可读章节");
  const n = Math.max(0, catalog.findIndex(c => c.id === item.progress?.chapter));
  const data = await fetchChapter(item.id, catalog[n]);
  if (token !== navigation) return;
  if (chapter && book.id !== item.id) await persist();
  if (token !== navigation) return;
  book = item;
  marks = bookmarks;
  toc = catalog;
  queries = {toc:"", marks:"", find:""};
  $("bookTitle").textContent = $("bookTitle").title = item.title;
  $("author").textContent = item.author || "本地 TXT";
  $("summary").textContent = summary(item);
  $("cover").replaceChildren(cover(item));
  $("shelf").close();
  selectTab("toc");
  showChapter(data, n, item.progress);
}
async function go(n, pos) {
  if (!toc[n]) return;
  const token = ++navigation;
  try {
    const next = await fetchChapter(book.id, toc[n]);
    if (token === navigation) showChapter(next, n, pos, !!pos);
  } catch (e) {
    if (token === navigation) {
      previewPosition(index+1);
      error(e);
    }
  }
}
$("prev").onclick = () => go(index-1);
$("next").onclick = () => go(index+1);
$("continue").onclick = () => toc[index+1] ? go(index+1) : shelf().catch(error);
$("slider").oninput = e => previewPosition(+e.target.value);
$("slider").onchange = e => go(+e.target.value-1);
$("position").onclick = () => {
  if (!chapter) return;
  $("jumpLabel").textContent = "请输入 1 至 " + toc.length + " 之间的目录序号";
  $("jumpTo").max = toc.length;
  $("jumpTo").value = index+1;
  $("jumpTo").oninput();
  $("jumpDialog").showModal();
  $("jumpTo").select();
};
$("jumpTo").oninput = () => {
  $("jumpPreview").textContent = toc[+$("jumpTo").value-1]?.title || "请输入有效的目录序号";
};
$("jumpForm").onsubmit = e => {
  e.preventDefault();
  $("jumpDialog").close();
  go(+$("jumpTo").value-1);
};


function resultRow(item, query = "") {
  const row = el("div", null, "result");
  const button = el("button");
  const text = el("p"), excerpt = item.excerpt;
  const hit = query ? excerpt.toLowerCase().indexOf(query.toLowerCase()) : -1;
  if (hit < 0) text.textContent = excerpt;
  else text.append(excerpt.slice(0,hit), el("mark",excerpt.slice(hit,hit+query.length)), excerpt.slice(hit+query.length));
  button.append(el("b",item.title), text);
  button.title = item.title + "\n" + excerpt;
  button.onclick = () => go(toc.findIndex(c => c.id === item.chapter), item);
  row.append(button);
  if (tab === "marks") {
    const remove = el("button", null, "icon");
    label(remove, "移除书签");
    remove.append(icon("trash"));
    remove.onclick = () => changeMark(item,false).catch(error);
    row.append(remove);
  }
  return row;
}
function statusLine(text = "") {
  $("status").hidden = !text;
  $("status").textContent = text;
}
async function fullSearch(query, token) {
  try {
    const results = await api("search", {book:book.id, query});
    if (token !== searchVersion) return;
    const rows = results.map(hit => resultRow(hit,query));
    statusLine(rows.length >= 80 ? "显示前 80 个匹配段落" : "找到 " + rows.length + " 个匹配段落");
    $("items").replaceChildren(...(rows.length ? rows : [guide("没有找到匹配的正文")]));
  } catch (e) { if (token === searchVersion) statusLine(e.message); }
}
function list() {
  const token = ++searchVersion;
  clearTimeout(searchTimer);
  const box = $("items"), query = $("query").value.trim();
  const word = query.toLowerCase();
  const matches = text => text.toLowerCase().includes(word);
  statusLine();
  box.scrollTop = 0;
  if (tab === "find") {
    if (!query) box.replaceChildren(guide("输入关键词，在本书正文中搜索"));
    else {
      box.replaceChildren();
      statusLine("正在搜索本书…");
      searchTimer = setTimeout(() => fullSearch(query, token), 240);
    }
  } else if (tab === "marks") {
    const filtered = marks.filter(m => matches(m.title) || matches(m.excerpt));
    const rows = (reverse ? filtered.reverse() : filtered).map(item => resultRow(item));
    box.replaceChildren(...(rows.length ? rows : [guide(query ? "没有匹配的书签" : "按 B 或点击顶部书签图标收藏段落", "bookmark")]));
  } else {
    const marked = new Set(marks.map(m => m.chapter));
    const rows = document.createDocumentFragment();
    const digits = /^[0-9]+$/.test(word);
    let count = 0;
    for (let i=0; i<toc.length; ++i) {
      const n = reverse ? toc.length-1-i : i;
      const entry = toc[n];
      if (digits) {
        const number = entry.title.match(/第\s*([0-9]+)\s*[章回节]|^([0-9]+)\b/);
        if (number ? Number(number[1] || number[2]) !== Number(word) : !matches(entry.title)) continue;
      } else if (!matches(entry.title)) continue;
      const row = el("button", null, "toc-row");
      row.title = entry.title;
      row.dataset.index = n;
      row.append(el("span",entry.title));
      if (marked.has(entry.id)) row.append(icon("bookmark"));
      rows.append(row);
      count++;
    }
    if (!count) rows.append(guide("没有匹配的章节"));
    if (query) statusLine("找到 " + count + " 个章节");
    box.replaceChildren(rows);
    locate(!query);
  }
}
$("items").addEventListener("click", e => {
  const row = e.target.closest(".toc-row");
  if (row) go(+row.dataset.index);
});
function selectTab(next) {
  tab = next;
  all("[data-tab]").forEach(button => button.setAttribute("aria-pressed",button.dataset.tab === tab));
  const hint = {toc:"搜索章名或章号", marks:"搜索书签", find:"在本书正文中搜索"}[tab];
  $("query").placeholder = hint;
  $("query").setAttribute("aria-label",hint);
  $("query").value = queries[tab];
  $("sort").hidden = tab === "find";
  list();
  if (tab === "find") $("query").focus();
}
all("[data-tab]").forEach(button => button.onclick = () => selectTab(button.dataset.tab));
$("query").oninput = e => {
  queries[tab] = e.target.value;
  if (!e.isComposing) list();
};
$("query").oncompositionend = list;
$("query").onkeydown = e => {
  if (e.key === "Enter" && !e.isComposing) {
    if (tab === "find" && searchTimer) {
      clearTimeout(searchTimer);
      searchTimer = null;
      if ($("query").value.trim()) fullSearch($("query").value.trim(),++searchVersion);
    } else $("items").querySelector("button")?.click();
  }
};
$("sort").onclick = () => {
  reverse = !reverse;
  $("sort").firstElementChild.style.transform = reverse ? "scaleY(-1)" : "";
  label($("sort"), reverse ? "正序排列" : "倒序排列");
  list();
  $("items").scrollTop = 0;
};
$("locate").onclick = () => {
  queries.toc = "";
  selectTab("toc");
  locate(true);
};
function reflow(change) {
  const pos = place();
  change();
  if (chapter) {
    restore(pos);
    refreshProgress();
  }
}
function focusMode(enabled) {
  preferences(false);
  reflow(() => {
    app.classList.remove("open-rail");
    app.classList.toggle("focused", enabled);
    $("focus").replaceChildren(icon(enabled ? "exit" : "focus"));
    label($("focus"),enabled ? "退出专注　Esc" : "专注阅读　F");
  });
  view.focus({preventScroll:true});
}
function rail(visible) {
  if (app.classList.contains("focused")) focusMode(false);
  preferences(false);
  reflow(() => {
    app.classList.toggle("open-rail",mobile.matches && visible);
    app.classList.toggle("collapsed",!mobile.matches && !visible);
  });
  if (visible) locate(true);
}
$("focus").onclick = () => focusMode(!app.classList.contains("focused"));
$("panel").onclick = () => rail(!$("rail").offsetWidth);
$("hideRail").onclick = $("shade").onclick = () => rail(false);
$("find").onclick = () => {
  if (!chapter) return;
  rail(true);
  selectTab("find");
  $("query").select();
};
window.addEventListener("resize", () => {
  if (chapter && savedPlace) {
    restore(savedPlace);
    refreshProgress();
  }
});

const defaults = {theme:"paper", font:"song", size:21, line:1.95, width:760, spacing:0.72};
const sliders = [
  ["size","字号",14,36,1," px"], ["line","行距",1.4,2.8,0.05," 倍"],
  ["spacing","段间距",0,1.8,0.04," em"], ["width","正文宽度",540,1080,20," px"]
];
for (const [key, title, min, max, step] of sliders) {
  const caption = el("label",null,"setting-label");
  const output = el("output");
  output.id = key + "Value";
  const input = el("input");
  Object.assign(input, {id:key, type:"range", min, max, step});
  caption.htmlFor = key;
  caption.append(el("span",title),output);
  input.oninput = () => configure({[key]:+input.value});
  $("sliders").append(caption,input);
}
function preferences(visible) {
  $("settings").hidden = !visible;
  $("type").setAttribute("aria-expanded", visible);
}
function configure(changes, save = true) {
  settings = {...settings,...changes};
  const {theme, font, size, line, width, spacing} = settings;
  const root = document.documentElement, dark = theme === "dark";
  if (!dark) light = theme;
  reflow(() => {
    root.dataset.theme = theme;
    root.style.setProperty("--font", {song:"var(--serif)", sans:"var(--ui)", kai:"var(--kai)"}[font]);
    root.style.setProperty("--size",size+"px");
    root.style.setProperty("--line",line);
    root.style.setProperty("--width",width+"px");
    root.style.setProperty("--space",spacing+"em");
  });
  all("[data-theme-value]").forEach(b => b.setAttribute("aria-pressed",b.dataset.themeValue === theme));
  all("[data-font]").forEach(b => b.setAttribute("aria-pressed",b.dataset.font === font));
  $("night").setAttribute("aria-pressed",dark);
  $("night").replaceChildren(icon(dark ? "sun" : "moon"));
  label($("night"),dark ? "日间模式　N" : "夜间模式　N");
  for (const [key,,,,,unit] of sliders) {
    $(key).value = settings[key];
    $(key+"Value").textContent = settings[key] + unit;
    track($(key));
  }
  if (save) {
    clearTimeout(prefTimer);
    prefTimer = setTimeout(() => {
      prefTimer = null;
      api("settings",settings).catch(error);
    },180);
  }
}
all("[data-theme-value]").forEach(b => b.onclick = () => configure({theme:b.dataset.themeValue}));
all("[data-font]").forEach(b => b.onclick = () => configure({font:b.dataset.font}));
$("night").onclick = () => configure({theme: settings.theme === "dark" ? light : "dark"});
$("reset").onclick = () => configure(defaults);
$("type").onclick = () => preferences($("settings").hidden);
document.addEventListener("pointerdown", e => {
  if (!e.target.closest("#type,#settings")) preferences(false);
});


const keys = [
  ["上一章 / 下一章","←　→"], ["向上 / 向下翻页","PgUp　PgDn / 空格"],
  ["章首 / 章末","Home　End"], ["切换侧栏","C"], ["跳转到目录序号","G"],
  ["搜索本书正文","Ctrl + K"], ["添加或移除书签","B"],
  ["日间 / 夜间","N"], ["专注阅读","F"], ["退出专注或关闭面板","Esc"]
];
for (const [description, key] of keys) {
  const row = el("div", description, "keyrow");
  row.append(el("kbd", key));
  $("keyList").append(row);
}
$("keys").onclick = () => $("shortcuts").showModal();
all("[data-close]").forEach(b => b.onclick = () => $(b.dataset.close).close());
all("dialog").forEach(dialog => dialog.onclick = e => {
    if (e.target !== dialog || (!chapter && dialog.id === "shelf")) return;
  const rect = dialog.getBoundingClientRect();
  if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom)
    dialog.close();
});
document.addEventListener("keydown", e => {
  if (app.hidden || !chapter || document.querySelector("dialog[open]") || e.isComposing || e.altKey) return;
  const key = e.key.toLowerCase();
  if (e.ctrlKey || e.metaKey) {
    if (key === "k") {
      e.preventDefault();
      $("find").click();
    }
    return;
  }
  if (key === "escape") {
    if (!$("settings").hidden) preferences(false);
    else if (app.classList.contains("focused")) focusMode(false);
    else if (app.classList.contains("open-rail")) rail(false);
    else if (e.target instanceof HTMLInputElement) view.focus();
    else return;
    e.preventDefault();
    return;
  }
  if (e.target instanceof HTMLInputElement || (key === " " && e.target.closest("button"))) return;
  const page = Math.max(80, view.clientHeight - Math.ceil(settings.line*settings.size*1.5));
  const actions = {
    arrowleft: () => go(index-1), arrowright: () => go(index+1),
    " ": () => view.scrollBy(0, e.shiftKey ? -page : page),
    pagedown: () => view.scrollBy(0,page), pageup: () => view.scrollBy(0,-page),
    home: () => view.scrollTo(0,0), end: () => view.scrollTo(0,view.scrollHeight),
    b: () => $("save").click(), g: () => $("position").click(), c: () => $("panel").click(),
    f: () => $("focus").click(), n: () => $("night").click()
  };
  if (Object.hasOwn(actions,key)) {
    e.preventDefault();
    if (!e.repeat || [" ","pagedown","pageup"].includes(key)) actions[key]();
  }
});
function ping() {
  api("ping",{client}).catch(error);
}
setInterval(ping,20000);
window.addEventListener("pageshow", ping);
window.addEventListener("pagehide", () => {
  persist(true);
  if (prefTimer) beacon("settings",settings);
  beacon("close",{client});
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) persist(true);
  else ping();
});
$("retry").onclick = () => location.reload();
async function start() {
  const init = await api("start");
  configure(init.settings,false);
  books = init.books;
  if (books.length) {
    const target = books.find(b => b.id === init.initial);
    if (init.initial && !target) {
      await shelf();
      error(new Error("找不到指定书号，请选择书架中的作品。"));
    } else {
      try { await openBook(target || books[0]); }
      catch (e) {
        await shelf();
        error(e);
      }
    }
  } else await shelf();
}
if (!document.body.hasAttribute("data-desktop")) start().catch(e => {
  $("fatal").querySelector("p").textContent = e.message;
  $("fatal").hidden = false;
});
