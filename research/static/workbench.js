"use strict";

const byId = (id) => document.getElementById(id);
const terminal = new Set(["completed", "partial", "failed"]);
const labels = {
  queued: "排队中", running: "运行中", waiting: "等待补充条件",
  resumed: "已提交补充条件", completed: "已完成", partial: "已生成部分报告",
  failed: "执行失败", planned: "研究计划已生成", collecting: "收集证据",
  verified: "证据核验", call: "调用",
};
let token = "";
let selected = null;
let stream = null;
let generation = 0;
let cursor = 0;

function node(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", "Bearer " + token);
  if ("json" in options) {
    headers.set("Content-Type", "application/json");
    options = {...options, body: JSON.stringify(options.json)};
  }
  const response = await fetch("/api/v1" + path, {...options, headers});
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(typeof detail.detail === "string" ? detail.detail : "请求失败（" + response.status + "）");
  }
  return response;
}

function notice(message) {
  byId("notice").textContent = message;
}

function action(id, event, callback) {
  byId(id).addEventListener(event, async (event) => {
    event.preventDefault();
    const button = event.submitter || (event.currentTarget.tagName === "BUTTON" ? event.currentTarget : null);
    if (button) button.disabled = true;
    notice("");
    try { await callback(); }
    catch (error) { notice(error.message); }
    finally { if (button) button.disabled = false; }
  });
}

function render(run) {
  selected = run;
  byId("run-state").textContent = labels[run.status] + " · " + run.input.question;
  byId("clarification").hidden = run.status !== "waiting";
  if (run.status === "waiting") byId("clarification-label").textContent = run.clarification;
  byId("followup").hidden = !run.result;
  byId("result").hidden = !run.result;
  if (!run.result) return;
  const {dimensions, assessments, evidence, coverage, recommendation = []} = run.result;
  byId("coverage").textContent = "有据维度 " + coverage.map(value => value + "/" + dimensions.length).join(" → ");
  byId("report").replaceChildren();
  byId("evidence").replaceChildren();
  const items = new Map(Object.values(evidence).flat().map(item => [item.id, item]));
  const sections = dimensions.map((dimension, index) => [dimension.title, assessments[index]]);
  if (recommendation.length) sections.unshift(["选型建议", {claims: recommendation}]);
  for (const [title, assessment] of sections) {
    const section = node("section", "", "finding");
    section.append(node("h3", title));
    for (const claim of assessment.claims) {
      const finding = node("p", claim.text + "（" + claim.condition + "）");
      for (const id of claim.sources) {
        const item = items.get(id);
        const ref = node("small", " [" + item.title + "]");
        finding.append(ref);
      }
      section.append(finding);
    }
    if (assessment.gap) section.append(node("p", "未决 · " + assessment.gap, "gap"));
    byId("report").append(section);
  }
  for (const item of items.values()) {
    const title = node("p", item.title + " · " + item.locator);
    if (item.url && /^https?:\/\//.test(item.url)) {
      const link = node("a", "打开来源");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(" · ", link);
    }
    byId("evidence").append(title, node("blockquote", item.quote));
  }
}

async function loadHistory() {
  const runs = await (await api("/runs")).json();
  const options = runs.map(run => {
    const option = node("option", labels[run.status] + " · " + run.question);
    option.value = run.id;
    return option;
  });
  byId("history").replaceChildren(node("option", "历史任务"), ...options);
  byId("history").options[0].value = "";
  if (selected && runs.some(run => run.id === selected.id)) byId("history").value = selected.id;
}

async function loadDocuments() {
  const documents = await (await api("/documents")).json();
  const checked = new Set(documentIds());
  byId("documents").replaceChildren(...documents.map(doc => {
    const label = node("label", "");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = doc.id;
    input.checked = checked.has(doc.id);
    label.append(input, " " + doc.name + " · " + doc.chunks + " 片");
    return label;
  }));
}

function documentIds() {
  return [...document.querySelectorAll("#documents input:checked")].map(input => input.value);
}

async function monitor(id, version) {
  let networkFailures = 0;
  while (version === generation) {
    stream = new AbortController();
    try {
      const response = await api("/runs/" + id + "/events", {
        headers: {"Last-Event-ID": String(cursor)}, signal: stream.signal,
      });
      let buffer = "";
      for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
        if (version !== generation) return;
        buffer += chunk;
        let split;
        while ((split = buffer.indexOf("\n\n")) >= 0) {
          const frame = buffer.slice(0, split);
          buffer = buffer.slice(split + 2);
          const data = frame.split("\n").find(line => line.startsWith("data: "));
          if (!data) continue;
          const event = JSON.parse(data.slice(6));
          cursor = event.id;
          const suffix = event.kind === "collecting" ? " · " + event.data.dimensions.join("、")
            : event.kind === "verified" ? " · " + event.data.covered + " 个有据维度"
            : event.kind === "call" ? " · " + event.data.key + " · " + (event.data.error || "完成")
            : "";
          byId("events").append(node("li", labels[event.kind] + suffix));
          if (event.kind !== "call") byId("run-state").textContent = labels[event.kind] + suffix;
        }
      }
      const run = await (await api("/runs/" + id)).json();
      if (version !== generation) return;
      render(run);
      if (terminal.has(run.status) || run.status === "waiting") {
        await loadHistory();
        return;
      }
      networkFailures = 0;
    } catch (error) {
      if (version !== generation || error.name === "AbortError") return;
      networkFailures += 1;
      if (networkFailures === 4) {
        notice("事件连接中断。可从历史任务重新打开。");
        return;
      }
    }
    await new Promise(resolve => setTimeout(resolve, 500 * (networkFailures + 1)));
  }
}

async function openRun(id) {
  const version = ++generation;
  stream?.abort();
  cursor = 0;
  const run = await (await api("/runs/" + id)).json();
  if (version !== generation) return;
  byId("events").replaceChildren();
  byId("progress").hidden = false;
  render(run);
  void monitor(id, version);
}

function requestBody(parent = null) {
  const ids = documentIds();
  if (ids.length > 5) throw new Error("每次研究最多选 5 份资料。");
  const constraints = byId("constraints").value;
  const body = {
    question: byId("question").value,
    topic: parent?.input.topic ?? byId("topic").value,
    clarify: byId("clarify").checked,
  };
  if (!parent || constraints.trim()) body.constraints = constraints;
  if (!parent || ids.length) body.document_ids = ids;
  return body;
}

async function submit(path, json) {
  const run = await (await api(path, {method: "POST", json})).json();
  await openRun(run.id);
  await loadHistory();
}

function download(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function connect() {
  const settings = await (await api("/settings")).json();
  byId("mode").textContent = settings.mode === "demo" ? "离线样例 · 固定来源快照" : "联网研究";
  await Promise.all([loadHistory(), loadDocuments()]);
}

action("access-form", "submit", async () => {
  ++generation;
  stream?.abort();
  token = byId("token").value.trim();
  byId("token").value = "";
  await connect();
  if (selected) await openRun(selected.id);
  notice("已连接。");
});
action("research-form", "submit", () => submit("/runs", requestBody()));
action("followup", "click", () => submit("/runs/" + selected.id + "/follow-ups", requestBody(selected)));
action("history", "change", () => byId("history").value && openRun(byId("history").value));
action("clarification", "submit", async () => {
  const id = selected.id;
  await api("/runs/" + id + "/clarification", {method: "POST", json: {answer: byId("answer").value}});
  byId("answer").value = "";
  await openRun(id);
});
action("upload", "click", async () => {
  const file = byId("file").files[0];
  if (!file) throw new Error("请选择 TXT、Markdown 或可提取文本的 PDF。");
  const response = await api("/documents?filename=" + encodeURIComponent(file.name), {
    method: "POST", body: file, headers: {"Content-Type": "application/octet-stream"},
  });
  const doc = await response.json();
  await loadDocuments();
  if (documentIds().length < 5) {
    for (const input of byId("documents").querySelectorAll("input")) {
      if (input.value === doc.id) input.checked = true;
    }
  }
  byId("file").value = "";
  notice("资料已索引。");
});
action("preferences", "submit", async () => {
  await api("/preferences", {method: "PUT", json: {topic: byId("topic").value, note: byId("note").value}});
  notice("主题偏好已保存。");
});
action("download", "click", async () => {
  const id = selected.id;
  download(await (await api("/runs/" + id + "/report")).blob(), "research-" + id + ".md");
});
action("audit", "click", async () => {
  const run = selected;
  const calls = await (await api("/runs/" + run.id + "/calls")).json();
  download(new Blob([JSON.stringify({run, calls}, null, 2)], {type: "application/json"}), "research-" + run.id + ".json");
});
connect().catch(error => notice(error.message));
