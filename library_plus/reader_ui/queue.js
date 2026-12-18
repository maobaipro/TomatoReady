"use strict";

// The desktop shell owns the task poller and book list. All mutations return a fresh snapshot.
window.createQueue = function createQueue({api, runJob, paintJob, navigate, refresh, tip, failure}) {
  const queue = $("taskQueue"), actions = $("batchActions");
  const scan = $("scanUpdates");
  let lastQueue = "", pending = false;
  const deselected = new Set();

  function handle(callback) {
    return async () => {
      try { await callback(); }
      catch (err) { failure(err); }
    };
  }

  function control(text, cls, fn) {
    const node = el("button", text, cls);
    node.type = "button";
    node.onclick = handle(fn);
    return node;
  }

  function bookOption(item) {
    return [item.paused ? "恢复追更" : "暂停追更", item.paused ? "sync" : "clock", async () => {
      const {paused} = await api("pause", {book:item.id, paused:!item.paused});
      await refresh();
      tip(paused ? "全架查新和追更将跳过这本书" : "已恢复这本书的追更");
    }, "togglePause"];
  }

  async function mutate(op, fields = {}) {
    if (pending) return;
    pending = true;
    try {
      const state = await api("queue", {op, ...fields});
      if (op === "retry" || op === "append") navigate("download");
      paintJob(state);
      if (!state.busy) await refresh();
      if (op === "append") tip("已加入队列，重复作品已跳过");
      if (op === "remove") tip("已从队列移除");
    } finally {
      pending = false;
    }
  }

  function canAppend(job, task) {
    return job?.state === "running" && ["update","plan"].includes(job.action) &&
      job.action === task.action && !task.all && !!task.ids?.length;
  }

  function paintQueue(job) {
    const waiting = job.queue || [];
    const key = JSON.stringify([job.state, waiting]);
    if (lastQueue === key) return;  // Keep focus and scroll position during progress polling.
    lastQueue = key;
    queue.hidden = !waiting.length;
    queue.replaceChildren();
    if (!waiting.length) return;
    const list = el("ol", null, "q-list");
    for (const [index, item] of waiting.entries()) {
      const row = el("li", null, "q-row");
      row.dataset.book = item.book;
      const name = (item.phase==="reviews"?"段评　":"")+(item.title || "待下载作品 · 尾号 " + item.book.slice(-4));
      const title = el("span", name, "q-name");
      title.title = name;
      row.append(el("small", String(index+1)), title);
      for (const [op, text, hint, boundary] of [
        ["up","↑","上移",index === 0], ["down","↓","下移",index === waiting.length-1],
        ["remove","移除","移除",false]
      ]) {
        const button = control(text, "q-edit", () => mutate(op, {book:item.book}));
        button.dataset.op = op;
        label(button, hint + " " + name);
        button.disabled = boundary || job.state !== "running";
        row.append(button);
      }
      list.append(row);
    }
    queue.append(el("strong", "等待中 · " + waiting.length + " 本"), list);
  }

  function selection(job, library) {
    actions.hidden = true;
    actions.replaceChildren();
    $("jobResults").classList.remove("q-selecting");
    if (job.action !== "plan" || job.busy || job.state === "cancelled") {
      deselected.clear();
      return;
    }
    const paused = new Set(library.filter(item => item.paused).map(item => item.id));
    const rows = $("jobResults").querySelectorAll(".task-result");
    const boxes = [];
    const submit = control("", "d-btn green", () => {
      const ids = boxes.filter(box => box.checked).map(box => box.value);
      if (ids.length) return runJob({action:"update", ids, recent:0, workers:+$("threads").value,withReviews:$("withReviews").checked});
    });
    submit.id = "updateSelected";
    const check = el("input");
    check.type = "checkbox";
    check.id = "selectUpdates";
    const toggle = el("label", null, "d-check");
    toggle.append(check, "全选可更新作品");
    function sync() {
      // A shelf refresh follows the final job poll. Preserve manual choices across both paints.
      deselected.clear();
      for (const box of boxes) if (!box.checked) deselected.add(box.value);
      const count = boxes.filter(box => box.checked).length;
      check.checked = count === boxes.length;
      check.indeterminate = !!count && count < boxes.length;
      submit.disabled = !count;
      submit.textContent = count ? "追更所选 " + count + " 本" : "追更所选";
    }
    for (const [i, result] of job.results.entries()) {
      if (!rows[i] || !result.selectable || paused.has(result.book)) continue;
      const box = el("input", null, "q-choice");
      box.type = "checkbox";
      box.value = result.book;
      box.checked = !deselected.has(result.book);
      box.onchange = sync;
      label(box, "选择 " + result.title);
      rows[i].prepend(box);
      boxes.push(box);
    }
    if (!boxes.length) return;
    $("jobResults").classList.add("q-selecting");
    check.onchange = () => {
      for (const box of boxes) box.checked = check.checked;
      sync();
    };
    sync();
    actions.append(toggle, submit);
    actions.hidden = false;
  }

  function paint(job, library) {
    paintQueue(job);
    const eligible = library.some(b => !b.id.startsWith("txt-") && !b.paused);
    scan.disabled = job.busy || !eligible;
    scan.title = eligible ? "只检查下载作品的目录，跳过已暂停追更的作品" : "暂无可查新的下载作品";
    $("updateAll").disabled = job.busy || !eligible;
    const updating = job.state === "running" && job.action === "update";
    const checking = job.state === "running" && job.action === "plan";
    const download = $("runDownload");
    download.disabled = job.busy && !updating;
    download.replaceChildren(icon(updating ? "plus" : "down"), updating ? "加入队列" : "开始下载");
    $("runPlan").disabled = job.busy && !checking;
    $("runPlan").textContent = checking ? "追加查新" : "仅检查目录";
    const retry = $("retryJob");
    if (job.retryable) {
      retry.hidden = false;
      retry.textContent = job.state === "cancelled" ? "继续未完成任务" : "仅重试失败项";
    } else {
      retry.textContent = "重试";
    }
    selection(job, library);
  }

  scan.onclick = handle(() => runJob({action:"plan", all:true, recent:0}));
  return {
    bookOption, paint, canAppend,
    append:task => mutate("append", {task}),
    retry:() => mutate("retry")
  };
};
