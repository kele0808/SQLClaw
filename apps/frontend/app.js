"use strict";

const byId = id => document.getElementById(id);
const sessionKey = "sqlclaw.apiKey";
let source = "";
let parentId = "";
let busy = false;

// Every server-provided string, including SQL and column names, is plain text.
function element(tag, value, style) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value === null ? "NULL" : String(value);
  if (style) node.className = style;
  return node;
}

async function run(action) {
  if (busy) return;
  busy = true;
  const controls = document.querySelectorAll("button, input, textarea, select");
  controls.forEach(control => { control.disabled = true; });
  byId("notice").textContent = "处理中…";
  try {
    byId("notice").textContent = (await action()) || "";
  } catch (error) {
    byId("notice").textContent = error.message;
  } finally {
    controls.forEach(control => { control.disabled = false; });
    busy = false;
  }
}

function submit(id, action) {
  byId(id).addEventListener("submit", event => {
    event.preventDefault();
    run(action);
  });
}

function button(label, action) {
  const node = element("button", label, "quiet");
  node.type = "button";
  node.addEventListener("click", () => run(action));
  return node;
}

async function request(path, body, key = sessionStorage.getItem(sessionKey)) {
  const response = await fetch("/api/v1/" + path, {
    method: body ? "POST" : "GET",
    headers: { Authorization: "Bearer " + key, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
    redirect: "error",
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) disconnect();
    const trace = response.headers.get("X-Trace-Id") || "";
    throw new Error((data.error?.message || "请求失败") + "　" + trace);
  }
  return data;
}

function disconnect() {
  sessionStorage.removeItem(sessionKey);
  source = parentId = "";
  byId("permissions").textContent = "我的表权限";
  for (const id of ["workspace", "result", "follow", "access", "disconnect"]) byId(id).hidden = true;
  for (const id of ["tables", "table", "result", "notice"]) byId(id).replaceChildren();
  document.querySelectorAll("form").forEach(form => form.reset());
  byId("source").textContent = "尚未连接";
  byId("connect").hidden = false;
}

async function connect() {
  const key = byId("key").value.trim();
  const [current] = await request("datasources", undefined, key);
  source = current.datasource_id;
  sessionStorage.setItem(sessionKey, key);
  byId("key").value = "";
  byId("source").textContent = source;
  byId("connect").hidden = true;
  byId("workspace").hidden = byId("disconnect").hidden = false;
}

function grid(columns, rows) {
  const container = element("div", undefined, "grid");
  const table = element("table");
  const head = table.createTHead().insertRow();
  for (const name of columns) head.append(element("th", name));
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) row.append(element("td", value));
  }
  container.append(table);
  return container;
}

async function permissions() {
  const states = await request("access/tables");
  const labels = { APPROVED: "已授权", PENDING: "待审批", NOT_GRANTED: "未授权" };
  const rows = Object.entries(states).map(([name, state]) => [name, labels[state]]);
  byId("tables").replaceChildren(grid(["表名", "个人权限"], rows));
  const select = byId("table");
  select.replaceChildren();
  for (const [name, state] of Object.entries(states)) {
    if (state === "NOT_GRANTED") select.add(new Option(name, name));
  }
  byId("apply").hidden = !select.length;
  byId("access").hidden = false;
  byId("permissions").textContent = "刷新表权限";
}

function showTurn(data, title) {
  const result = byId("result");
  const status = { completed: "已完成", needs_clarification: "请确认", rejected: "已拒绝", failed: "失败" };
  result.replaceChildren(element("small", status[data.status]), element("h2", title));
  if (data.error) result.append(element("p", data.error.message, "warning"));
  if (data.plan_mode === "FALLBACK_SQL" && !data.certified) {
    result.append(element("p", "非认证口径：该查询未经结构化规划生成", "warning"));
  }
  for (const warning of data.warnings) result.append(element("p", warning, "warning"));
  if (data.clarification) {
    const { question, options, default_option_id } = data.clarification;
    result.append(element("p", question));
    for (const option of options) {
      result.append(button(option.label, () => follow({ option_id: option.id }, option.label)));
    }
    if (default_option_id) result.append(button("都行", () => follow({ accept_default: true }, "采用默认项")));
  }
  if (data.explanation) result.append(element("p", data.explanation));
  if (data.columns.length) {
    result.append(grid(data.columns, data.data));
    if (!data.data.length) result.append(element("p", "没有匹配的记录"));
    if (data.execution?.truncated) result.append(element("p", "结果已截断", "warning"));
  }
  const assumptions = data.assumption_label || data.assumptions.join(" · ");
  if (assumptions) result.append(element("p", assumptions));
  for (const item of data.adjustments) {
    result.append(button(item.label, () => follow({ edits: item.edits }, item.label)));
  }
  if (data.sql) {
    const details = element("details");
    details.append(element("summary", "执行的 SQL"), element("pre", data.sql));
    result.append(details);
  }
  const feedback = element("div", undefined, "feedback");
  feedback.append(element("span", "这条回答有帮助吗？"));
  for (const [rating, label] of [["up", "👍 有"], ["down", "👎 没有"]]) {
    feedback.append(button(label, async () => {
      await request("feedback", { query_id: data.query_id, rating });
      feedback.textContent = "已收到反馈，谢谢。";
    }));
  }
  result.append(feedback, element("code", "trace_id  " + data.trace_id));
  parentId = data.query_id;
  byId("message").value = "";
  byId("follow").hidden = !["completed", "needs_clarification"].includes(data.status);
  result.hidden = false;
  result.scrollIntoView({ block: "nearest" });
}

async function follow(body, title) {
  const data = await request("query/" + encodeURIComponent(parentId) + "/continue", body);
  showTurn(data, title);
}

submit("connect", connect);
byId("disconnect").onclick = disconnect;
byId("permissions").onclick = () => run(permissions);
submit("apply", async () => {
  await request("access/requests", { table_name: byId("table").value, reason: byId("reason").value.trim() });
  byId("reason").value = "";
  await permissions();
  return "申请已提交，请等待审批。";
});
submit("ask", async () => {
  const question = byId("question").value.trim();
  const data = await request("query", { datasource_id: source, question });
  showTurn(data, question);
  if (data.error?.code === "TABLE_ACCESS_REQUIRED") await permissions();
});
submit("follow", () => follow({ message: byId("message").value.trim() }, byId("message").value.trim()));

if (sessionStorage.getItem(sessionKey)) {
  byId("key").value = sessionStorage.getItem(sessionKey);
  run(connect);
}
