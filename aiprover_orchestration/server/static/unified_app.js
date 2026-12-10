// The page of projects: one list of projects, each with a goal, a ledger, and
// a sequence of Explore, Formalize, Review, and Write tasks. It reads
// GET /api/projects and /api/projects/{name} and acts through the project
// endpoints; a run that belongs to no project is a project of one goal, with
// the actions of a run. The System view holds the server's accounts, model
// servers, Lean versions, and libraries.
"use strict";
const $ = id => document.getElementById(id);
const esc = text => String(text ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const MONEY = value => `$${(value || 0).toFixed(2)}`;
const now = () => Date.now() / 1000;
const state = {projects: [], details: {}, models: null, libraries: null, problems: [], leanReleases: [], filter: "all", filters: {}, system: null, me: null,
  reports: {}, taskForm: "", changed: false};
const plural = (count, word, many = `${word}s`) => `${count} ${count === 1 ? word : many}`;
// With authentication, a project's owner acts on it; to other users it is
// read-only.
const mayAct = project => !project.external && (!state.me?.auth_required || project.owner === state.me?.user);

function ago(time) {
  if (!time) return "";
  const minutes = Math.max(0, (now() - time) / 60);
  if (minutes < 60) return `${Math.round(minutes)} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} d ago`;
}
const elapsed = time => time ? ago(time).replace(" ago", "") : "";
const clip = (text, size) => text.length > size ? text.slice(0, size - 1).trimEnd() + "…" : text;
const firstLine = (text, size = 140) => clip(String(text || "").split("\n").find(part => part.trim()) || "", size);
// The first sentence of a text, for one-line summaries.
const firstSentence = (text, size = 160) => clip((String(text || "").replace(/\s+/g, " ").match(/^.*?[.;](\s|$)/) || [String(text || "")])[0].trim(), size);
// A readable name from an identifier: a dataset problem such as
// "Set_164_SomeTheorem" becomes "Set 164: Some theorem", a slug such as
// "user_four_element_bound_20261130" becomes "Four element bound".
function humanize(id) {
  const parts = String(id || "").replace(/^user_/, "").split("_").filter(Boolean);
  while (parts.length > 1 && /^\d+$/.test(parts.at(-1))) parts.pop();
  const words = part => part.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/([A-Z])([A-Z][a-z])/g, "$1 $2");
  const sentence = text => text ? text[0].toUpperCase() + text.slice(1).toLowerCase() : "";
  if (parts.length > 2 && /^\d+$/.test(parts[1])) return `${parts[0]} ${parts[1]}: ${sentence(parts.slice(2).map(words).join(" "))}`;
  return sentence(parts.map(words).join(" "));
}

// ------------------------------------------------------------ Vocabulary
const PHASES = {
  exploring: ["Explore", "Agents work out the argument; a referee judges each round."],
  approval: ["Approve", "You approve before Lean work starts."],
  formalizing: ["Formalize", "The checked argument becomes a Lean proof."],
  writing: ["Write", "A report, write-up, or paper."],
};
const PHASE_ORDER = ["exploring", "approval", "formalizing", "writing", "done"];
const PHASE_WORD = {exploring: "Exploring", approval: "Approval", formalizing: "Formalizing", writing: "Writing", done: "Done"};
const STAGE_WORD = {exploring: "Explore", approval: "Approve", formalizing: "Formalize", writing: "Write", done: "Done"};
const PHASE_SENTENCE = {
  exploring: "The project is working out the mathematics. Explore rounds continue until a referee judges the argument complete.",
  approval: "The argument or plan is ready. Lean work starts once it is approved.",
  formalizing: "The argument is being turned into a Lean proof. Lemmas that fail return to the ledger as open statements.",
  writing: "The proof is checked. What remains is the report or paper.",
  done: "The goal is settled and written up.",
};
const TASK_KINDS = {explore: "Explore", formalize: "Formalize", review: "Review", write: "Write", adopt: "Adopt"};
const TASK_HELP = {explore: "Agents work on the goal and post what they find; a referee judges the round.",
  formalize: "Turns a checked argument into a Lean proof.", review: "Reviews the strategy when the open statements multiply.", write: "Writes a report or paper.",
  adopt: "Assembles the Lean files of a finished Explore task into a package library that Formalize imports."};
const STATUS_WORD = {running: "Running", queued: "Queued", waiting: "Needs approval", done: "Done", failed: "Failed", idle: "Idle",
  retired: "Earlier attempt", stopped: "Stopped at plan review", disproved: "Disproved"};
const statusOf = word => `<span class="status s-${word}">${STATUS_WORD[word] || esc(word)}</span>`;
const KINDS = {claim: "Claims", open: "Open statements", counterexample: "Counterexamples", refutation: "Refutations", failed: "Failed lemmas"};
// The ledger's sections, in the order of the proof draft.
const SECTIONS = [
  ["obstacles", "Main obstacles", item => item.kind === "open" && item.crux, "Open statements that every route needs. The autopilot works on these first."],
  ["open", "Open statements", item => item.kind === "open" && !item.crux, "Statements not yet proved or refuted."],
  ["established", "Established", item => item.kind === "claim" && item.established, "Results a referee accepted, with the evidence it reported."],
  ["claims", "Other claims", item => item.kind === "claim" && !item.established, "Claims made in task reports and not yet accepted by a referee."],
  ["refuted", "Counterexamples and refutations", item => ["counterexample", "refutation"].includes(item.kind), "Statements shown false, with what refutes them."],
  ["failed", "Failed lemmas", item => item.kind === "failed", "Lemmas Formalize could not prove. In mode prove each returns as an open statement."],
];

// ------------------------------------------------------------- Server data
async function api(path, options = {}) {
  const response = await fetch(path, {credentials: "same-origin", ...options,
    headers: options.body ? {"Content-Type": "application/json"} : {}});
  const json = response.headers.get("content-type")?.includes("json");
  const reply = json ? await response.json() : await response.text();
  if (response.status === 401) throw Object.assign(new Error(reply?.detail || "signed out"), {signedOut: true});
  if (!response.ok) {
    const detail = reply?.detail;
    throw new Error(typeof detail === "string" ? detail : detail?.message || (Array.isArray(detail) ? detail.map(item => `${item.loc?.slice(-1)[0]}: ${item.msg}`).join("; ") : `${response.status} ${response.statusText}`));
  }
  return reply;
}
const send = (path, method, body) => api(path, {method, ...(body ? {body: JSON.stringify(body)} : {})});
// A file as the body of a request; `path` carries its own query.
const upload = (path, file) => fetch(path, {method: "POST", credentials: "same-origin", body: file,
  headers: {"Content-Type": file.name.endsWith(".zip") ? "application/zip" : "application/octet-stream"}})
  .then(async response => { if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || response.statusText); return response.json(); });
const projectPath = id => `/api/projects/${encodeURIComponent(id)}`;
const runFile = (run, name) => `/api/runs/${encodeURIComponent(run.run_id)}/files/${name}`;
const gpuText = gpu => ["measured", "partial"].includes(gpu?.state) ? `${gpu.gpus || 1} × ${gpu.gpu || "GPU"}, ${gpu.gpu_hours} GPU hours` : "";
const numbered = tasks => { tasks.sort((a, b) => (a.when || 0) - (b.when || 0)).forEach((task, k) => { task.label = `t${k + 1}`; }); return tasks; };

// A project of the list (GET /api/projects); a run in no project is a single problem.
function fromSummary(p) {
  const single = p.kind === "run";
  return {id: p.name, title: single ? humanize(p.uuid) || firstLine(p.title, 80) : p.title, goal: p.goal || "", kind: single ? "single" : "project",
    phase: p.phase, activity: p.activity, gate: p.gate, mode: p.mode, settings: p.settings || {}, spent: p.spent_usd, budget: p.autopilot?.usd,
    last: p.last_activity, hidden: p.hidden, owner: p.owner, external: p.external, group: p.group, running: p.running || [], counts: p.task_counts || {}};
}

// The tasks and ledger of a project's detail (GET /api/projects/{name}) as the page shows them.
const EVIDENCE = {lean: "Lean-checked", paper: "paper proof"};
function fromDetail(summary, d) {
  const tasks = numbered(d.tasks.map(t => ({id: t.id, kind: t.kind, title: firstLine(t.question, 160) || TASK_KINDS[t.kind], status: t.status,
    cost: t.cost_usd, when: t.started, agents: t.agents, referee: t.referee, outcome: t.outcome, cruxes: t.cruxes, metrics: t.changed,
    findings: t.changed?.established?.length, error: t.error, autopilot: t.autopilot, run: t.run, lemmas: t.changed?.lemmas, gpu: gpuText(t.run?.gpu),
    verdict: t.run ? (t.run.state === "finished" ? t.run.status || "finished" : t.run.state).replace(/_/g, " ") : "",
    name: t.kind === "formalize" && t.run ? humanize(t.run.uuid) : "",
    reportUrl: t.has_report ? `${projectPath(d.name)}/tasks/${encodeURIComponent(t.id)}/report` : "",
    liveUrl: t.status === "running" && t.kind !== "formalize" ? `${projectPath(d.name)}/tasks/${encodeURIComponent(t.id)}/live` : ""})));
  const labels = Object.fromEntries(tasks.map(task => [task.id, task.label]));
  // An entry that a later one supersedes or refutes is retired.
  const later = {};
  for (const e of d.ledger) for (const field of ["supersedes", "refutes"]) if (e[field]) later[e[field]] = e;
  const judged = d.judgment || {}, cruxes = judged.outcome === "open" ? judged.cruxes || {} : {};
  const kindOf = e => e.kind === "open" || e.kind === "failed" || e.kind === "counterexample" ? e.kind
    : e.kind === "negative" ? "refutation" : e.kind === "positive" ? "claim" : "";
  const ledger = d.ledger.filter(kindOf).map(e => ({id: `L${e.id}`, kind: kindOf(e), title: e.title, body: e.body, task: e.task, taskLabel: labels[e.task] || "",
    topic: e.topic, established: e.kind === "positive" && e.status === "proved", evidence: EVIDENCE[e.evidence] || (e.agent !== "referee" ? e.status : ""),
    status: later[e.id] ? "retired" : "active", reason: later[e.id]?.reason, supersedes: e.supersedes && `L${e.supersedes}`, refutes: e.refutes && `L${e.refutes}`,
    crux: e.kind === "open" && e.name in cruxes, priority: e.kind === "open" ? (e.name in cruxes ? 3 : (judged.priority || []).includes(e.name) ? 2 : 1) : undefined,
    note: e.agent !== "referee" ? `Posted by ${e.agent}.` : ""}));
  return {...summary, ...fromSummary(d), tasks, ledger, labels, detail: d, proof: d.proof, autopilot: d.autopilot, autopilotSpent: d.autopilot_usd,
    strategyReview: d.strategy_review, members: d.members, library: d.library, judged};
}

async function load() {
  const [me, projects] = await Promise.all([api("/api/me"), api("/api/projects")]);
  const [models, libraries, problems, releases] = await Promise.all([`/api/models`, "/api/libraries", `/api/problems`, "/api/lean-releases"].map(path => api(path).catch(() => null)));
  const leanReleases = (releases?.releases || []).filter(item => item.state === "installed").map(item => item.release);
  Object.assign(state, {me, models, libraries, leanReleases, problems: problems || [], projects: projects.map(fromSummary), details: {}});
}
async function loadDetail(id) {
  const summary = projectById(id);
  state.details[id] = fromDetail(summary || {}, await api(projectPath(id)));
  return state.details[id];
}

// ----------------------------------------------------------------- Common
const isRunning = project => project.activity === "running";
const needsApproval = project => Boolean(project.gate);
const waitingProjects = () => state.projects.filter(project => needsApproval(project) && (state.showHidden || !project.hidden));
const isDone = project => project.phase === "done";
// One-off runs that ended are listed apart, so that the projects stay in view.
const inMainList = project => project.kind === "project" || isRunning(project) || needsApproval(project);
function nowWord(project) {
  if (needsApproval(project)) return statusOf("waiting");
  const running = project.running.filter(task => task.status === "running").length;
  if (running) return `<span class="status s-running">Running ${running > 1 ? `${running} tasks` : ""}</span>`;
  if (project.running.length) return statusOf("queued");
  return isDone(project) ? statusOf("done") : statusOf("idle");
}
function stageMarks(project) {
  const at = PHASE_ORDER.indexOf(project.phase);
  return `<span class="stage" aria-hidden="true">${[0, 1, 2, 3].map(k => `<i class="${k < at || (k === at && at < 4) || at === 4 ? "on" : ""}"></i>`).join("")}</span>`;
}

// ------------------------------------------------------------- Project list
const FILTERS = {all: [() => true, "All"], running: [isRunning, "Running"], approval: [needsApproval, "Needs approval"], done: [isDone, "Done"]};
function projectRows(list) {
  return `<table class="table"><thead><tr><th>Project</th><th>Stage</th><th>Now</th><th class="num">Spent</th><th class="num">Last activity</th></tr></thead><tbody>
    ${list.map(p => `<tr data-open="${esc(p.id)}">
      <td><div class="name"><a href="#project/${encodeURIComponent(p.id)}">${esc(p.title)}</a>${p.hidden ? ` <small class="note">hidden</small>` : ""}</div>
        ${p.goal && p.goal !== p.title ? `<div class="sub">${esc(firstLine(p.goal, 140))}</div>` : ""}</td>
      <td data-label="Stage" style="white-space:nowrap">${stageMarks(p)}${STAGE_WORD[p.phase] || ""}</td><td data-label="Now">${nowWord(p)}</td>
      <td data-label="Spent" class="num">${MONEY(p.spent)}${p.budget ? ` <small class="note">of ${MONEY(p.budget)}</small>` : ""}</td>
      <td data-label="Last activity" class="num">${ago(p.last)}</td></tr>`).join("")}</tbody></table>`;
}
function renderList(filter) {
  if (FILTERS[filter]) state.filter = filter;
  const words = (state.words || "").toLowerCase();
  const visible = state.projects.filter(p => (state.showHidden || !p.hidden) && (!words || `${p.title} ${p.goal} ${p.group || ""}`.toLowerCase().includes(words)));
  const test = FILTERS[state.filter][0];
  const order = (a, b) => needsApproval(b) - needsApproval(a) || isRunning(b) - isRunning(a) || (b.last || 0) - (a.last || 0);
  const main = visible.filter(p => inMainList(p) && test(p)).sort(order);
  const singles = visible.filter(p => !inMainList(p) && test(p)).sort(order);
  const waiting = waitingProjects();
  $("view-projects").innerHTML = `<div class="intro"><h1>Projects</h1>
      <p>A project pursues one goal. Explore tasks work out the mathematics, Formalize turns the checked argument into a Lean proof, and Write produces the report. What the tasks establish or leave open is kept in the project's ledger. A single problem is a project with one goal.</p></div>
    ${waiting.length ? `<div class="attention" role="status"><b>${plural(waiting.length, "project needs", "projects need")} your approval</b> before Lean work starts:
      <ul>${waiting.slice(0, 5).map(p => `<li><a href="#project/${encodeURIComponent(p.id)}">${esc(p.title)}</a></li>`).join("")}</ul>
      ${waiting.length > 5 ? `<button type="button" class="link" data-filter="approval">Show all ${waiting.length}</button>` : ""}</div>` : ""}
    <div class="toolbar"><div class="seg" role="group" aria-label="Filter">${Object.entries(FILTERS).map(([key, [check, label]]) =>
        `<button type="button" data-filter="${key}" aria-pressed="${state.filter === key}">${label}<small>${visible.filter(check).length}</small></button>`).join("")}</div>
      <input type="search" id="search" placeholder="Search" aria-label="Search projects" value="${esc(state.words || "")}">
      <label class="check" style="margin:0"><input type="checkbox" id="show-hidden" ${state.showHidden ? "checked" : ""}> Hidden</label>
      <label class="plain file end">Import a project <input type="file" accept=".zip" data-import="/api/projects/import" hidden></label>
      <label class="plain file">Import a run <input type="file" accept=".zip" data-import="/api/runs/import" hidden></label>
      <button type="button" class="primary" data-go="#new">New project</button></div><p class="error" id="import-error"></p>
    <div id="main-list">${main.length ? projectRows(main) : `<p class="note">No projects match. A new project starts from a goal: a statement, a dataset problem, or several related results.</p>`}</div>
    ${singles.length ? `<details class="singles" id="singles" ${words || state.singlesOpen ? "open" : ""}><summary>Single problems that ended <small>${singles.length}, most recent first</small></summary>
      <p class="note small">One-off runs that finished, stopped, or failed.</p>
      <div data-singles>${words || state.singlesOpen ? projectRows(singles.slice(0, 200)) : ""}</div></details>` : ""}`;
  state.singleList = singles;
}

// ------------------------------------------------------------- Project page
const projectById = id => state.projects.find(p => p.id === id);
const entryById = (project, id) => project.ledger.find(item => item.id === id);
function linkEntries(project) {
  for (const item of project.ledger) {
    if (item.supersedes && entryById(project, item.supersedes)) entryById(project, item.supersedes).supersededBy = item.id;
    if (item.refutes && entryById(project, item.refutes)) entryById(project, item.refutes).refutedBy = item.id;
  }
}

function stepper(project) {
  const at = PHASE_ORDER.indexOf(project.phase);
  return `<ol class="stepper" aria-label="Stages">${Object.entries(PHASES).map(([key, [label, help]], k) => {
    // Autoformalization starts from a given proof, so it never explores.
    const given = key === "exploring" && project.mode === "autoformalize";
    const skipped = given || (key === "approval" && project.settings.approval_gate === false && k < at);
    const kind = skipped ? "skipped" : k < at || at === 4 ? "past" : k === at ? `current${key === "approval" ? " waiting" : ""}` : "";
    const note = given ? "skipped: the proof is given" : skipped ? "off for this project" : esc(help);
    return `<li class="${kind}" title="${esc(help)}"${k === at ? ` aria-current="step"` : ""}>${label}<small>${note}</small></li>`;
  }).join("")}</ol>`;
}

function nowCard(project) {
  const running = project.tasks.filter(task => task.status === "running"), queued = project.tasks.filter(task => task.status === "queued");
  const kind = needsApproval(project) ? "waiting" : running.length ? "running" : isDone(project) ? "done" : "";
  const what = running.length ? `Running now: ${running.map(task => `${TASK_KINDS[task.kind]} ${task.label}, started ${ago(task.when)}`).join("; ")}.`
    : queued.length ? `Queued: ${queued.map(task => `${TASK_KINDS[task.kind]} ${task.label}`).join(", ")}.` : isDone(project) ? "" : "Nothing is running.";
  const action = needsApproval(project) ? `<button type="button" class="primary" data-scroll="approval">Review and approve</button>`
    : project.kind === "single" || !mayAct(project) ? "" : `<button type="button" class="${isDone(project) ? "plain" : "primary"}" data-new-task>Start a task</button>`;
  return `<div class="now ${kind}"><div><p><b>${project.phase === "approval" ? "Waiting for approval" : PHASE_WORD[project.phase] || ""}.</b> ${PHASE_SENTENCE[project.phase] || ""}</p>
    ${what ? `<p class="${running.length ? "s-running" : "note"}">${esc(what)}</p>` : ""}</div><div>${action}</div></div>`;
}

// The gate holds a complete argument (mode prove) or the plan of a run.
function approvalCard(project) {
  const gate = project.gate;
  if (!gate) return "";
  const plan = gate.kind === "plan";
  const items = plan ? gate.runs.map(run => [humanize(run.id), `${firstLine(run.question, 160)}${run.changed?.lemmas?.[1] ? ` (plan with ${run.changed.lemmas[1]} lemmas)` : ""}`, run.id])
    : gate.members.map(member => [member.uuid, firstLine(member.statement, 160)]);
  const what = plan ? `${plural(items.length, "proof plan")} ${items.length === 1 ? "waits" : "wait"} for review. Approving starts the Lean proofs of its lemmas.`
    : `Task ${project.labels[gate.task] || gate.task} returned a complete argument. Approving starts Formalize on ${plural(items.length, "result")}:`;
  const single = project.kind === "single";
  return `<section class="approval" id="approval"><div class="head"><b>Your approval is needed</b><div>${esc(what)}</div></div>
    <div><ul>${items.slice(0, 8).map(([name, text, run]) => `<li><b>${esc(name)}</b>${text ? `: ${esc(text)}` : ""}${run ? ` <a href="${esc(themed(runFile({run_id: run}, "trace.html")))}" target="_blank" rel="noopener">Read the plan</a>` : ""}</li>`).join("")}</ul>
      ${items.length > 8 ? `<p class="note">and ${items.length - 8} more</p>` : ""}
      <label for="gate-comment">Comment <small>${single ? "sent with Approve with guidance and Revise the plan" : "sent with Request changes"}</small></label><textarea id="gate-comment" placeholder="${plan ? "What should change in the plan" : "What the argument still needs"}"></textarea>
      <div class="row" style="margin-top:8px">${!mayAct(project) ? `<p class="note">The project's owner decides.</p>` : single ? `<button type="button" class="primary" data-plan="approve">Approve</button><button type="button" class="plain" data-plan="comment">Approve with guidance</button>
        <button type="button" class="plain" data-plan="revise">Revise the plan</button><button type="button" class="plain" data-plan="reject">Reject</button>`
        : `<button type="button" class="primary" data-approve>Approve</button><button type="button" class="plain" data-request-changes>Request changes</button>
        <button type="button" class="link" data-tab="proof">Read the proof draft</button>`}</div><p class="error" id="gate-error"></p></div></section>`;
}

function changeText(task) {
  const m = task.metrics || {}, parts = [];
  if (m.opened) parts.push(`${m.opened} new open`);
  if (m.closed) parts.push(`${m.closed} closed`);
  if (m.refuted) parts.push(`${m.refuted} refuted`);
  if (task.findings) parts.push(`+${plural(task.findings, "finding")}`);
  return parts.join(", ");
}
function taskCard(project, task) {
  const outcome = task.outcome === "argument" ? "complete argument" : task.outcome === "open" ? "argument still open" : task.verdict && !["done", "failed", "waiting"].includes(task.status) ? task.verdict : task.status === "done" && task.verdict && task.verdict !== "proved" ? task.verdict : "";
  const meta = [statusOf(task.status), task.kind === "explore" && task.agents ? plural(task.agents, "agent") + (task.referee ? " and a referee" : "") : "",
    outcome && esc(outcome), changeText(task) && `<span title="Change in the ledger: open statements added, closed, and refuted">${esc(changeText(task))}</span>`,
    task.cost ? MONEY(task.cost) : "", ago(task.when), task.autopilot ? "started by the autopilot" : ""].filter(Boolean);
  const detail = [];
  for (const [name, text] of Object.entries(task.cruxes || {})) detail.push(`<div class="obstacle"><small class="note">Main obstacle</small> <code>${esc(name)}</code><div>${esc(firstSentence(text, 300))}</div></div>`);
  if (task.lemmas?.[1]) detail.push(`<p>${task.lemmas[0]} of ${task.lemmas[1]} lemmas proved.</p>`);
  if (task.liveUrl) detail.push(`<div class="note" data-live="${esc(task.liveUrl)}">Loading what the sessions are doing…</div>`);
  if (task.reportUrl) detail.push(`<pre class="box" data-report="${esc(task.reportUrl)}">Loading the report…</pre><a href="${esc(task.reportUrl)}" target="_blank" rel="noopener">Open the report in a new tab</a>`);
  // The replay stands for the walkthrough, which remains the link for a run
  // recorded without one.
  const files = task.run?.files || [];
  const walkthrough = files.includes("trace_replay.html") ? "trace_replay.html" : "trace.html";
  if (task.run) detail.push(`<p>${[walkthrough, "report.pdf", "informal.pdf", "standalone.lean"].filter(file => files.includes(file))
    .map(file => `<a href="${esc(file.endsWith(".html") ? themed(runFile(task.run, file)) : runFile(task.run, file))}" target="_blank" rel="noopener">${file === "trace_replay.html" ? "Replay" : file}</a>`).join(" · ") || "No files yet."}</p><p class="note" data-run="${esc(task.run.run_id)}">Loading the run summary…</p><details class="plan-box" id="plan-run-${esc(task.run.run_id)}"><summary>Blueprint: the lemmas of this run</summary><div data-plan="run:${esc(task.run.run_id)}"><span class="note">Loading…</span></div></details>`);
  if (task.gpu) detail.push(`<p class="note">GPU: ${esc(task.gpu)}</p>`);
  if (task.run && project.kind === "project" && mayAct(project)) detail.push(runControls(task.run));
  const entries = project.ledger.filter(item => item.task === task.id).length;
  if (entries) detail.push(`<button type="button" class="link" data-ledger-task="${esc(task.id)}">${plural(entries, "ledger entry", "ledger entries")} from this task</button>`);
  return `<details class="task ${esc(task.status)}" data-task="${esc(task.id)}"><summary>
      <div class="line1"><span class="kind" title="${esc(TASK_HELP[task.kind])}">${TASK_KINDS[task.kind]} <span class="label">${esc(task.label)}</span></span><span class="title">${task.name ? `<b>${esc(task.name)}</b>: ` : ""}${esc(task.title)}</span></div>
      <div class="line2">${meta.join("<span aria-hidden=\"true\">·</span>")}</div>
      ${task.error ? `<div class="why${task.status === "failed" ? "" : " note"}">${task.status === "failed" ? "Why it failed: " : ""}${esc(task.error)}</div>` : ""}</summary>
    <div class="detail">${detail.join("") || `<p class="note">No further detail.</p>`}</div></details>`;
}
// A spending limit in USD: a number, or the switch "No limit" that disables
// it; `value` null starts with no limit, undefined with an empty field.
const limitField = (id, value, extra = "") => `<input id="${id}" type="number" min="1" aria-label="Limit (USD)" ${value ? `value="${value}"` : ""} ${value === null ? "disabled" : ""} ${extra}>
  <label class="check"><input type="checkbox" id="${id}-none" data-no-limit="${id}" ${value === null ? "checked" : ""}> No limit</label>`;
const limitValue = id => $(`${id}-none`).checked ? null : Number($(id).value);
// A resumption keeps the run's hosted-model limit when both are empty.
const limitBody = id => $(`${id}-none`).checked ? {no_limit: true} : $(id).value ? {max_hosted_usd: Number($(id).value)} : {};
// A project's limit of a task; one never set is the server's default.
const taskLimit = settings => "task_usd" in settings ? settings.task_usd : 20;
// The actions of a project's Formalize run: cancel, resume, and documents.
function runControls(run) {
  const id = esc(run.run_id), buttons = [
    ["running", "queued"].includes(run.state) && `<button type="button" class="plain" data-project-run="cancel" data-run-id="${id}">Cancel</button>`,
    run.resumable && `${limitField(`limit-${id}`, undefined, 'placeholder="Limit (USD)" style="width:9em"')}
      <button type="button" class="plain" data-project-run="resume" data-run-id="${id}">Resume</button>`,
    run.reportable && `<button type="button" class="plain" data-project-run="report" data-run-id="${id}">Write the documents</button>`].filter(Boolean);
  return buttons.length ? `<div class="row">${buttons.join("")}</div><p class="error" id="error-${id}"></p>` : "";
}
// The form of a new task: explore with its agents and referee, a strategy
// review, a write-up, or Formalize on the results without a run.
function taskForm(project) {
  const explore = project.settings.explore || {agents: 3, referee: true};
  return `<form class="form" id="task-form" novalidate><fieldset><legend>New task</legend>
    <label for="task-kind">Kind</label><select id="task-kind">${Object.entries(TASK_KINDS).map(([key, label]) => `<option value="${key}">${label}: ${esc(TASK_HELP[key])}</option>`).join("")}</select>
    <div data-task-part="explore review adopt"><label for="task-question">Question <small>what the task should settle; empty takes the goal, except in Adopt</small></label><textarea id="task-question"></textarea></div>
    <div data-task-part="explore" class="fields"><div><label for="task-agents">Agents</label><input id="task-agents" type="number" min="1" max="8" value="${explore.agents}"></div>
      <div><label class="check"><input type="checkbox" id="task-referee" ${explore.referee ? "checked" : ""}> Referee</label></div></div>
    <div data-task-part="explore review write adopt" class="fields"><div><label for="task-usd">Limit (USD)</label>${limitField("task-usd", taskLimit(project.settings))}</div></div>
    <div class="row" style="margin-top:8px"><button type="button" class="primary" data-start-task>Start</button><button type="button" class="plain" data-new-task>Cancel</button></div>
    <p class="error" id="task-error"></p></fieldset></form>`;
}
function tasksTab(project) {
  const tasks = [...project.tasks].sort((a, b) => (b.when || 0) - (a.when || 0)), limit = state.showAllTasks ? tasks.length : 20;
  return `<p class="tab-help">Each task is one step of work. Open a task for its report and results.</p>
    ${project.strategyReview ? `<p class="obstacle">${esc(project.strategyReview)}</p>` : ""}
    ${state.taskForm === project.id ? taskForm(project) : ""}
    ${project.kind === "project" ? membersEditor(project) : ""}
    ${project.kind === "project" && project.members.length ? `<details class="task" id="blueprint" ><summary><div class="line1"><span class="kind">Plan</span><span class="title">Blueprint: the ${plural(project.members.length, "result")} and how they depend on each other</span></div></summary><div class="detail" data-plan="project:${esc(project.id)}"><span class="note">Loading…</span></div></details>` : ""}
    ${tasks.slice(0, limit).map(task => taskCard(project, task)).join("") || `<p class="note">No tasks yet.</p>`}
    ${tasks.length > limit ? `<button type="button" class="plain" data-all-tasks>Show all ${tasks.length} tasks</button>` : ""}`;
}

// The project's results and the states of their runs; those without a run,
// which Formalize proves next, may be edited until they start.
const RESULT_WORD = {done: "proved", disproved: "disproved", running: "running", queued: "queued", waiting: "awaiting approval",
  stopped: "stopped", failed: "failed", retired: "earlier attempt"};
function membersEditor(project) {
  const unstarted = project.members.filter(member => !member.run);
  const status = Object.fromEntries(project.tasks.filter(task => task.kind === "formalize").map(task => [task.id, task.status]));
  const counts = {};
  for (const member of project.members) {
    const word = member.run ? RESULT_WORD[status[member.run]] || "started" : "not started";
    counts[word] = (counts[word] || 0) + 1;
  }
  const states = Object.entries(counts).map(([word, count]) => `${count} ${word}`).join(", ");
  return `<details class="task" id="members-editor"><summary><div class="line1"><span class="kind">Results</span><span class="title">${plural(project.members.length, "result")}${states ? `: ${states}` : ""}</span></div></summary>
    <div class="detail"><p class="note">${unstarted.length ? "The results without a run may be edited until Formalize starts them." : "Every result has a run; a new result may be added."}</p>
      <div id="edit-members">${unstarted.map(member => memberRow(member)).join("")}</div>
      ${mayAct(project) ? `<div class="row"><button type="button" class="plain" data-add-result>Add a result</button><button type="button" class="primary" data-save-members>Save the results</button></div>` : ""}
      <p class="error" id="members-error"></p></div></details>`;
}
const memberRow = (member = {uuid: "", statement: "", proof: ""}) => `<div class="member"><input value="${esc(member.uuid)}" aria-label="Result name" placeholder="name">
  <textarea aria-label="Statement" placeholder="Statement">${esc(member.statement)}</textarea><textarea aria-label="Proof" placeholder="Informal proof (optional)">${esc(member.proof)}</textarea>
  <button type="button" class="plain" data-remove-member>Remove</button></div>`;

// The ledger as sections (the headings of the proof draft), topics within a
// section, and one line per entry; retired entries are hidden by default.
const filtersOf = project => state.filters[project.id] ||= {kind: "", retired: false, task: "", words: ""};
const identifier = text => /^[\w.'-]+$/.test(text);
function entryLine(project, item) {
  const target = id => `<button type="button" class="cite" data-cite="${esc(id)}">${esc(id)}</button>`;
  const links = [item.supersedes && `replaces ${target(item.supersedes)}`, item.supersededBy && `replaced by ${target(item.supersededBy)}`,
    item.refutes && `refutes ${target(item.refutes)}`, item.refutedBy && `refuted by ${target(item.refutedBy)}`].filter(Boolean);
  const summary = identifier(item.title) ? firstSentence(item.body, 170) : "";
  const right = [item.evidence && `<span class="evidence">${esc(item.evidence)}</span>`,
    item.status === "retired" ? esc(item.reason || "retired") : "", item.taskLabel && `<span title="The task that posted it">${esc(item.taskLabel)}</span>`].filter(Boolean);
  return `<details class="entry${item.status === "retired" ? " retired" : ""}" id="entry-${esc(item.id)}"><summary>
      <span class="eid">${esc(item.id)}</span><span><span class="etitle">${identifier(item.title) ? `<code>${esc(item.title)}</code>` : esc(item.title)}</span>${summary ? `<span class="esum">${esc(summary)}</span>` : ""}</span>
      <span class="eright">${right.join(" · ")}</span></summary>
    <div class="ebody">${item.body ? `<p>${esc(item.body)}</p>` : ""}${item.note ? `<p class="note">${esc(item.note)}</p>` : ""}${links.length ? `<p>${links.join(" · ")}</p>` : ""}
      ${item.kind === "open" && item.status === "active" ? `<p class="note">Priority ${item.priority}${item.crux ? " (main obstacle)" : ""}.</p>` : ""}</div></details>`;
}
function ledgerTab(project) {
  const f = filtersOf(project), all = project.ledger;
  const retired = all.filter(item => item.status === "retired").length;
  const shown = all.filter(item => (!f.kind || item.kind === f.kind) && (f.retired || item.status === "active") && (!f.task || item.task === f.task)
    && (!f.words || `${item.id} ${item.title} ${item.body}`.toLowerCase().includes(f.words)));
  const tasks = project.tasks.filter(task => all.some(item => item.task === task.id));
  const sections = SECTIONS.map(([key, title, test, help]) => {
    const items = shown.filter(test);
    if (!items.length) return "";
    // Topics become groups only in long sections, and only when shared.
    const topics = new Map(), loose = [];
    const topicOf = item => (item.topic || "").split("/")[0];
    const counts = items.reduce((map, item) => map.set(topicOf(item), (map.get(topicOf(item)) || 0) + 1), new Map());
    for (const item of items) {
      const topic = topicOf(item);
      if (items.length >= 6 && topic && counts.get(topic) >= 2) topics.set(topic, [...(topics.get(topic) || []), item]);
      else loose.push(item);
    }
    return `<details class="ledger-section" open data-section="${key}"><summary>${title} <small>${items.length}</small></summary>
      <p class="tab-help">${help}</p>${loose.map(item => entryLine(project, item)).join("")}
      ${[...topics].map(([topic, list]) => `<details class="topic" ${topics.size <= 3 ? "open" : ""}><summary>Topic <code>${esc(topic)}</code> <small>${list.length}</small></summary>${list.map(item => entryLine(project, item)).join("")}</details>`).join("")}</details>`;
  }).join("");
  return `<p class="tab-help">The ledger records what the tasks found: claims, open statements, counterexamples, and failed lemmas. Entries are never edited; a later entry replaces or refutes an earlier one.</p>
    <div class="filters"><select data-ledger-kind aria-label="Kind"><option value="">All kinds</option>${Object.entries(KINDS).map(([key, label]) =>
        `<option value="${key}" ${f.kind === key ? "selected" : ""}>${label} (${all.filter(item => item.kind === key && (f.retired || item.status === "active")).length})</option>`).join("")}</select>
      <select data-ledger-task aria-label="Task"><option value="">All tasks</option>${tasks.map(task => `<option value="${esc(task.id)}" ${f.task === task.id ? "selected" : ""}>${esc(task.label)}: ${esc(clip(task.name || task.title, 50))}</option>`).join("")}</select>
      <input type="search" data-ledger-words placeholder="Search the ledger" aria-label="Search the ledger" value="${esc(f.words)}">
      ${retired ? `<label class="check" style="margin:0"><input type="checkbox" data-retired ${f.retired ? "checked" : ""}> Show ${retired} replaced or refuted</label>` : ""}</div>
    <div data-ledger-list>${sections || `<p class="note">No entries match.${f.kind || f.task || f.words ? ` <button type="button" class="link" data-reset-filters>Clear the filters</button>` : ""}</p>`}</div>`;
}

// The proof document (proof.md) that the curator keeps; without one, an
// outline of the ledger.
function proofTab(project) {
  if (project.proof) return `<p class="tab-help">The proof document, rewritten by the curator after each refereed round.</p><article class="proofdoc"><pre class="box">${esc(project.proof)}</pre></article>`;
  const active = project.ledger.filter(item => item.status === "active");
  const line = item => `${esc(identifier(item.title) ? item.title : firstSentence(item.title, 110))} <button type="button" class="cite" data-cite="${esc(item.id)}">[${esc(item.id)}]</button>`;
  const blocks = [["Goal", esc(project.goal || project.title)]];
  for (const [, title, test] of SECTIONS) {
    const items = active.filter(test);
    if (items.length) blocks.push([title, items.slice(0, 30).map(line).join("<br>") + (items.length > 30 ? `<br>and ${items.length - 30} more in the ledger` : "")]);
  }
  return `<p class="tab-help">No proof document yet; an outline of the ledger. Each bracketed reference opens its ledger entry.</p>
    <article class="proofdoc">${blocks.map(([title, html]) => `<h3>${esc(title)}</h3><p>${html}</p>`).join("")}</article>`;
}

function sideColumn(project) {
  const pilot = project.autopilot, single = project.kind === "single";
  // A project of another account's server is read-only, its autopilot included.
  const autopilot = single || project.external ? "" : `<section><h3><span class="term" title="Within a budget set once, it starts the next task itself, choosing from the open statements">Autopilot</span></h3>
    ${pilot ? `<p>${pilot.stopped ? `<span class="status s-idle">Stopped</span> <span class="note small">${esc(pilot.stopped)}</span>` : `<span class="status s-running">On</span>`}</p>
      ${pilot.usd == null ? "" : `<div class="meter" title="Budget used"><span style="width:${Math.min(100, 100 * (project.autopilotSpent || 0) / pilot.usd)}%"></span></div>`}
      <p class="small">${MONEY(project.autopilotSpent)} ${pilot.usd == null ? "spent without a budget limit" : `of ${MONEY(pilot.usd)} used`}; ${pilot.round_usd == null ? "no limit" : `up to ${MONEY(pilot.round_usd)}`} per task, ${pilot.parallel} at a time.</p>
      ${mayAct(project) ? `<button type="button" class="plain" data-autopilot-off>Stop</button>` : ""}`
    : !mayAct(project) ? `<p class="note small">Off.</p>`
    : `<p class="note small">Off. It can run tasks on its own within a budget.</p>
      <div class="fields"><div><label for="pilot-usd">Budget (USD)</label>${limitField("pilot-usd", 100)}</div>
        <div><label for="pilot-round">Per task</label>${limitField("pilot-round", taskLimit(project.settings))}</div></div>
      <button type="button" class="plain" data-autopilot-on>Turn on</button>`}<p class="error" id="pilot-error"></p></section>`;
  const open = project.ledger.filter(item => item.kind === "open" && item.status === "active").length;
  const established = project.ledger.filter(item => item.established && item.status === "active").length;
  const run = single && project.tasks[0]?.run;
  const runActions = run ? [["running", "queued"].includes(run.state) && `<button type="button" class="plain" data-run-action="cancel">Cancel</button>`,
    run.resumable && `<button type="button" class="plain" data-resume-form>Resume…</button>`,
    run.reportable && `<button type="button" class="plain" data-run-action="report">Write the documents</button>`,
    `<button type="button" class="plain" data-run-action="${run.hidden ? "unhide" : "hide"}">${run.hidden ? "Show in the list" : "Hide"}</button>`,
    `<a href="/api/runs/${encodeURIComponent(run.run_id)}/export">Export</a>`].filter(Boolean) : [];
  const resume = run?.resumable && state.resumeForm ? `<div class="form"><label for="resume-limit">Hosted-model limit (USD) <small>empty keeps the run's</small></label>${limitField("resume-limit", undefined)}
    <label for="resume-model">Orchestrator model <small>empty keeps the run's</small></label><select id="resume-model">${options(modelOptions("general"), "The run's")}</select>
    <label for="resume-group">GPU group</label><select id="resume-group">${options((state.models?.gpu_groups || []).map(name => [name, name]), "The run's")}</select>
    <div class="row" style="margin-top:8px"><button type="button" class="primary" data-run-action="resume">Resume</button></div></div>` : "";
  const actions = single ? `<section><h3>Run</h3><div class="row">${runActions.join("")}</div>${resume}<p class="error" id="run-error"></p></section>`
    : `<section><h3>Project</h3><div class="row"><button type="button" class="plain" data-project-action="${project.hidden ? "unhide" : "hide"}">${project.hidden ? "Show in the list" : "Hide"}</button>
      <a href="${projectPath(project.id)}/export">Export</a>
      ${project.detail.paper ? `<a href="${projectPath(project.id)}/paper.pdf" target="_blank" rel="noopener">Paper (PDF)</a>` : ""}
      ${project.library ? `<a href="${projectPath(project.id)}/library" target="_blank" rel="noopener">Library</a>` : ""}</div>
      ${(project.detail.source_files || []).length ? `<p class="small">Source: ${project.detail.source_files.slice(0, 12).map(file => `<a href="${projectPath(project.id)}/source/${file.split("/").map(encodeURIComponent).join("/")}" target="_blank" rel="noopener">${esc(file)}</a>`).join(", ")}${project.detail.source_files.length > 12 ? ", ..." : ""}</p>` : ""}
      <p class="error" id="project-error"></p></section>`;
  return `<aside class="side">${autopilot}${actions}
    <section><h3>Ledger</h3><p class="small">${plural(established, "established result")}, ${plural(open, "open statement")}. <button type="button" class="link" data-tab="ledger">Open the ledger</button></p></section>
    <section><h3>Spending</h3><dl class="kv small"><dt>Spent</dt><dd>${MONEY(project.spent)}${project.budget ? ` of ${MONEY(project.budget)}` : ""}</dd>
      <dt>Tasks</dt><dd>${project.tasks.length}</dd><dt>Last activity</dt><dd>${ago(project.last)}</dd></dl></section></aside>`;
}

// The models of the server's catalog as `provider/model`, for a role or the prover.
const SERVICES = ["claude", "codex"];
function modelOptions(kind) {
  const m = state.models || {};
  if (kind === "prover") return [...(m.aiprover || []).map(item => [item.model, item.label || item.model]),
    ...(m.servers || []).filter(server => server.kind === "aiprover").map(server => [`custom/${server.name}`, `${server.name} (${server.model})`])];
  // The model servers added to this server are the provider "custom".
  return [...SERVICES.flatMap(provider => (m[provider] || []).map(item => [`${provider}/${item.model}`, item.label || item.model])),
    ...(m.servers || []).filter(server => server.kind === "general").map(server => [`custom/${server.name}`, `${server.name} (${server.model})`])];
}
const options = (list, first, chosen = "") => (first !== undefined ? `<option value="">${esc(first)}</option>` : "") + list.map(([value, label]) => `<option value="${esc(value)}" ${value === chosen ? "selected" : ""}>${esc(label)}</option>`).join("");
const choiceOf = choice => choice ? `${choice.provider}/${choice.model}` : "";
// The last choice of each model picker is remembered in the browser; without
// one, a new project's default model is the first choice the server detected.
const remembered = () => JSON.parse(localStorage.getItem("model-choices") || "{}");
const preferred = (id, fresh) => fresh ? remembered()[id] ?? (id === "model-default" ? state.models?.detected?.[0] : undefined) : undefined;
const ROLES = [["orchestrator", "Orchestrator", "formalizes and sketches the proof"], ["checker", "Checker", "judges the formalization"], ["reviewer", "Reviewer", "judges the finished proof"], ["writer", "Writer", "reports and papers"]];
function modelFields(models = {}, fresh = false) {
  const prover = ["aiprover", "custom"].includes(models.subagent?.provider);
  return `<div class="role"><label for="model-default" style="margin:0">Default model<span class="help">used by every role</span></label><select id="model-default">${options(modelOptions("general"), "The server's defaults", choiceOf(models.orchestrator) || preferred("model-default", fresh))}</select></div>
    <div class="role"><label for="prover-backend" style="margin:0">Prover<span class="help">proves the Lean lemmas</span></label><div class="row">
      <select id="prover-backend" style="width:auto;max-width:100%"><option value="general">The default model with Lean tools</option><option value="aiprover" ${prover ? "selected" : ""}>AIProver</option></select>
      <select id="prover-model" class="${prover ? "" : "hidden"}" style="width:auto;max-width:100%">${options(modelOptions("prover"), undefined, models.subagent?.provider === "custom" ? choiceOf(models.subagent) : models.subagent?.model)}</select></div></div>
    <details class="more"><summary>Advanced: a different model per role</summary>
      ${ROLES.map(([key, label, help]) => `<div class="role"><label for="role-${key}" style="margin:0">${label}<span class="help">${help}</span></label><select id="role-${key}">${options(modelOptions("general"), "Same as the default", choiceOf(models[key]) !== choiceOf(models.orchestrator) ? choiceOf(models[key]) : preferred(`role-${key}`, fresh))}</select></div>`).join("")}</details>`;
}
const field = id => $(id).value.trim();
function modelChoice() {
  return {default: field("model-default"), overrides: Object.fromEntries(ROLES.map(([key]) => [key, field(`role-${key}`)]).filter(([, model]) => model)),
    prover: field("prover-backend") === "aiprover" ? {backend: "aiprover", model: field("prover-model")} : {backend: "general"}};
}

// Run settings a project sets otherwise: the mode and plan review by its
// lifecycle and gate, the spending limit by its limit of a task.
const PROJECT_SET = ["mode", "sketch_approval", "max_hosted_usd"];
// The run settings of the catalog a project's form offers; those of AIProver
// only where the project's prover may be AIProver.
const runSettings = project => (state.models?.settings || []).filter(item => !PROJECT_SET.includes(item.name)
  && (item.group !== "AIProver" || ["aiprover", "default"].includes(project.settings.prover)));
const settingValue = (project, item) => project.settings.run?.[item.name] ?? item.default;
const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

// One field of a run setting, its default in grey, a mark and a reset when
// the project changes it, and a sentence on what it does.
function settingField(project, item) {
  const id = `run-${item.name}`, value = settingValue(project, item);
  const mark = same(value, item.default) ? "" : ` <small class="note">changed · <button type="button" class="link" data-reset-setting="${item.name}">default ${esc(String(item.default ?? "none"))}</button></small>`;
  const help = `<small class="note">${esc(item.help || "")}</small>`;
  if (item.type === "bool") return `<div><label class="check"><input type="checkbox" id="${id}" ${value ? "checked" : ""}><span>${esc(item.label)}</span></label>${mark}${help}</div>`;
  const input = item.choices.length
    ? `<select id="${id}">${options(item.choices.map(choice => [choice, choice || "none"]), undefined, value)}</select>`
    : `<input id="${id}" type="number" min="${item.minimum}" max="${item.maximum}" value="${esc(value ?? "")}" placeholder="${esc(item.default ?? "none")}">`;
  return `<div><label for="${id}">${esc(item.label)}${mark}</label>${input}${help}</div>`;
}

// The value of a setting's field; null for an empty number.
function fieldSetting(item) {
  const input = $(`run-${item.name}`);
  if (item.type === "bool") return input.checked;
  if (item.choices.length) return input.value;
  return input.value === "" ? null : Number(input.value);
}

// Settings as a grid of fields whose labels, inputs, and help line up, then
// the switches in a list beneath.
function settingBlock(project, items) {
  const fields = items.filter(item => item.type !== "bool"), checks = items.filter(item => item.type === "bool");
  return (fields.length ? `<div class="setting-grid">${fields.map(item => settingField(project, item)).join("")}</div>` : "")
    + (checks.length ? `<div class="setting-checks">${checks.map(item => settingField(project, item)).join("")}</div>` : "");
}

// Formalize: the basic settings, the others by group under Advanced, and the
// whole set as JSON for those who prefer it.
function formalizeSettings(project) {
  const items = runSettings(project), groups = [...new Set(items.filter(item => !item.basic).map(item => item.group))];
  const values = Object.fromEntries(items.map(item => [item.name, settingValue(project, item)]));
  return `${settingBlock(project, items.filter(item => item.basic))}
    <details><summary>Advanced</summary>${groups.map(group => `<h4>${esc(group)}</h4>
      ${settingBlock(project, items.filter(item => !item.basic && item.group === group))}`).join("")}</details>
    <details><summary>Edit as JSON</summary><p class="note small">Values typed here replace the fields above when the settings are saved.</p>
      <textarea id="run-json" style="font-family:var(--font-mono);font-size:13px;min-height:260px">${esc(JSON.stringify(values, null, 1))}</textarea></details>`;
}

function settingsTab(project) {
  const s = project.settings;
  if (project.kind === "single") return `<p class="tab-help">The run's settings.</p><table class="table">
    ${[["Mode", project.mode], ["Plan review", s.approval_gate ? "on" : "off"], ["Prover", s.prover], ...Object.entries(s.models || {}).map(([role, m]) => [`Model: ${role}`, choiceOf(m)])]
      .map(([name, value]) => `<tr><td>${esc(name)}</td><td data-label="Value">${esc(value)}</td></tr>`).join("")}</table>`;
  if (!mayAct(project)) return `<p class="tab-help">Only the project's owner changes its settings.</p>`;
  return `<p class="tab-help">How the project runs. ${project.mode === "prove" ? "Prove: Explore works out the argument, then Formalize." : "Autoformalize: Formalize follows the given proof."} Models apply to the runs started from now on.</p>
    <form class="form" novalidate><fieldset><legend>Work</legend>
      <label class="check"><input type="checkbox" id="set-gate" ${s.approval_gate ? "checked" : ""}><span>${project.mode === "prove" ? "Ask for approval of a complete argument before Formalize" : "Ask for approval of each run's proof plan"}</span></label>
      <div class="fields"><div><label for="set-task-usd">Limit of a task (USD) <small>also the spending limit of each Formalize run</small></label>${limitField("set-task-usd", taskLimit(s))}</div></div>
      <p class="note small">Library ${esc(project.library || "none")}.</p>
      <label for="set-source">Source material <small>a paper, or a zip of its files, that sessions and runs read</small></label><input type="file" id="set-source"></fieldset>
      <fieldset><legend>Models</legend>${modelFields(s.models)}</fieldset>
      ${project.mode === "prove" ? `<div class="seg" role="tablist" aria-label="Settings of a kind of task" style="margin:14px 0 4px">
        ${[["formalize", "Formalize"], ["explore", "Explore"]].map(([kind, label], i) =>
          `<button type="button" role="tab" data-settings-kind="${kind}" aria-pressed="${!i}">${label}</button>`).join("")}</div>` : ""}
      <fieldset data-settings-panel="formalize"><legend>Formalize runs</legend>
        <p class="note small">Settings of the runs that prove results in Lean; started runs keep their own.</p>
        <div class="fields"><div><label for="set-gpu">GPU group</label><select id="set-gpu">${options((state.models?.gpu_groups || []).map(name => [name, name]), "The default group", project.detail.gpu_group)}</select></div>
          <div><label for="set-lean">Lean version</label><select id="set-lean">${options(state.leanReleases.map(name => [name, name]), "The default", s.lean_release)}</select></div></div>
        ${formalizeSettings(project)}
</fieldset>
      ${project.mode === "prove" ? `<fieldset data-settings-panel="explore" hidden><legend>Explore</legend>
        <p class="note small">Explore rounds work out the argument informally before Formalize.</p>
        <div class="fields"><div><label for="set-agents">Agents <small>1 to 8</small></label><input id="set-agents" type="number" min="1" max="8" value="${s.explore?.agents ?? 3}">
          <small class="note">Sessions that work on the question in parallel.</small></div>
          <div><label class="check"><input type="checkbox" id="set-referee" ${s.explore?.referee ?? true ? "checked" : ""}><span>Referee</span></label>
          <small class="note">A further session judges the agents' findings at the end of each round.</small></div></div></fieldset>` : ""}
      <div class="row" style="margin-top:14px"><button type="button" class="primary" data-save-settings>Save settings</button><span id="settings-message"></span></div></form>`;
}

const TABS = {tasks: "Tasks", ledger: "Ledger", proof: "Proof draft", settings: "Settings"};
async function renderProject(id, tab) {
  let project = state.details[id];
  if (!project) {
    $("view-project").innerHTML = `<a href="#projects" class="back">← All projects</a><p class="note">Loading…</p>`;
    try { project = await loadDetail(id); } catch (error) {
      $("view-project").innerHTML = `<a href="#projects" class="back">← All projects</a><p class="error">The project could not be read: ${esc(error.message)}</p>`;
      return;
    }
  }
  linkEntries(project);
  const body = {tasks: tasksTab, ledger: ledgerTab, proof: proofTab, settings: settingsTab}[tab](project);
  $("view-project").innerHTML = `<a href="#projects" class="back">← All projects</a>
    <h1>${esc(project.title)}</h1>
    ${project.goal && project.goal !== project.title ? (project.goal.length > 220 ? `<details class="goal"><summary>${esc(firstLine(project.goal, 200))}</summary><p>${esc(project.goal)}</p></details>` : `<p class="goal note">${esc(project.goal)}</p>`) : ""}
    ${project.owner ? `<p class="note small">Owner ${esc(project.owner)}${project.kind === "single" ? " · single problem" : ""}</p>` : ""}
    ${stepper(project)}${nowCard(project)}${approvalCard(project)}
    <div class="columns"><div><div class="tabs" role="tablist">${Object.entries(TABS).map(([key, label]) =>
      `<button type="button" role="tab" data-tab="${key}" aria-selected="${key === tab}">${label}${key === "tasks" ? ` <small>${project.tasks.length}</small>` : ""}</button>`).join("")}</div>
      ${body}</div>${sideColumn(project)}</div>`;
  hydrate();
  const card = state.focus && document.getElementById(`entry-${state.focus}`);
  if (card) {
    state.focus = null;
    for (let node = card; node; node = node.parentElement?.closest("details")) node.open = true;
    card.classList.add("flash"); card.scrollIntoView({block: "center"});
    setTimeout(() => card.classList.remove("flash"), 1600);
  }
}

// Drill-downs: reports, run summaries, and blueprints load when opened.
function hydrate() {
  for (const pre of document.querySelectorAll("details[open] [data-report]:not([data-loaded])")) {
    pre.dataset.loaded = "1";
    const shown = text => { pre.textContent = state.reports[pre.dataset.report] = typeof text === "string" ? text : JSON.stringify(text, null, 2); };
    if (state.reports[pre.dataset.report]) shown(state.reports[pre.dataset.report]);
    else api(pre.dataset.report).then(shown, error => { pre.textContent = `The report could not be read: ${error.message}`; });
  }
  for (const box of document.querySelectorAll("details[open] [data-run]:not([data-loaded])")) {
    box.dataset.loaded = "1";
    api(`/api/runs/${encodeURIComponent(box.dataset.run)}`).then(run => {
      const s = run.summary || {}, checks = s.checks || {};
      const phases = Object.entries(s.phase_seconds || {}).map(([name, sec]) => `${name} ${Math.round(sec / 60)} min`).join(", ");
      box.textContent = s.status ? `Outcome: ${s.status.replace(/_/g, " ")}${checks.verified !== undefined ? `; Lean ${checks.verified ? "verified the proof" : "did not verify a proof"}` : ""}.${phases ? ` Time by stage: ${phases}.` : ""}` : "No summary yet.";
    }, error => { box.textContent = `The run could not be read: ${error.message}`; });
  }
  for (const box of document.querySelectorAll("details[open] [data-live]:not([data-loaded])")) {
    box.dataset.loaded = "1";
    api(box.dataset.live).then(live => {
      box.innerHTML = live.sessions.map(session => `<p><b>${esc(session.name)}</b>, updated ${ago(session.updated)}</p>
        <pre class="box">${esc(session.steps.slice(-6).join("\n") || "No steps yet.")}</pre>`).join("") || "No session has started.";
    }, error => { box.textContent = `The sessions could not be read: ${error.message}`; });
  }
  for (const host of document.querySelectorAll("details[open] [data-plan]:not([data-loaded])")) mountPlan(host, host.dataset.plan);
}

// ---------------------------------------------------------------- Running now
function renderRunning() {
  const rows = state.projects.flatMap(project => project.running.map(task => ({project, task})))
    .sort((a, b) => (a.task.status === "queued") - (b.task.status === "queued") || (a.task.started || 0) - (b.task.started || 0));
  $("view-running").innerHTML = `<div class="intro"><h1>Running now</h1><p>Tasks executing or queued across all projects, oldest first.</p></div>
    ${rows.length ? `<table class="table"><thead><tr><th>Task</th><th>Project</th><th>Status</th><th class="num">Running for</th><th class="num">Cost so far</th></tr></thead><tbody>
      ${rows.map(({project, task}) => `<tr data-open="${esc(project.id)}"><td><div class="name">${TASK_KINDS[task.kind]}</div><div class="sub">${esc(clip(firstLine(task.question, 90), 90))}</div></td>
        <td data-label="Project"><a href="#project/${encodeURIComponent(project.id)}">${esc(project.title)}</a></td><td data-label="Status">${statusOf(task.status)}</td>
        <td data-label="Running for" class="num">${task.status === "running" ? elapsed(task.started) : ""}</td><td data-label="Cost so far" class="num">${task.cost_usd ? MONEY(task.cost_usd) : ""}</td></tr>`).join("")}</tbody></table>`
    : `<p class="note">Nothing is running. Tasks appear here while they execute or wait in the queue.</p>`}`;
}

// --------------------------------------------------------------------- System
// The server's state: sign-in, model servers, Lean versions, and library
// uploads. Sign-ins and model servers change only from the server's machine. The server's health, which probes its model
// servers, comes last and fills only its own sections.
async function loadSystem() {
  const models = state.models || {};
  const services = SERVICES.filter(service => models[service]);
  const [releases, accounts] = await Promise.all([api("/api/lean-releases").catch(error => ({error: error.message})),
    Promise.all(services.map(service => api(`/api/accounts/${service}`).then(reply => [service, reply.account], () => [service, null])))]);
  const system = {health: {checking: true}, releases, accounts, libraries: state.libraries, models: {servers: models.servers || [], gpu_groups: models.gpu_groups || [],
    default_gpu_group: models.default_gpu_group, catalog: [...SERVICES, "aiprover"].filter(key => models[key]?.length).map(key => [key, models[key].map(item => item.label || item.model)])}};
  api("/api/health").catch(error => ({error: error.message})).then(health => {
    system.health = health;
    if (location.hash.startsWith("#system") && state.system === system && $("system-server")) {
      $("system-server").innerHTML = serverHealth(system);
      $("system-groups").innerHTML = groupHealth(system);
    }
  });
  return system;
}
const yes = (ok, good = "up", bad = "down") => `<span class="status s-${ok ? "done" : "failed"}">${ok ? good : bad}</span>`;
function serverHealth({health}) {
  return health.checking ? `<p class="note">Checking the model servers, which takes a few seconds…</p>` : health.error ? `<p class="error">${esc(health.error)}</p>` : `<dl class="kv">
      <dt>Running</dt><dd>${health.running}</dd><dt>Queued</dt><dd>${health.queued}</dd>
      ${health.cluster ? `<dt>Cluster connection</dt><dd>${yes(health.control_master)}</dd>` : ""}</dl>`;
}
function groupHealth({health, models}) {
  const groups = Object.entries(health.groups || {});
  return groups.length ? `<table class="table"><thead><tr><th>Group</th><th>Server</th><th>Pool</th></tr></thead>${groups.map(([name, g]) => `<tr><td><b>${esc(name)}</b>${name === models.default_gpu_group ? ` <small class="note">default</small>` : ""}${g.persistent ? ` <small class="note">persistent</small>` : ""}</td>
        <td data-label="Server">${yes(g.endpoint_up)}</td><td data-label="Pool" class="small">${g.pool?.length ? `${g.pool.filter(item => item.healthy).length} of ${g.pool.length} healthy` : "none"}</td></tr>`).join("")}</table>` : `<p class="note">${esc(models.gpu_groups.join(", ") || "No groups.")}</p>`;
}
async function renderSystem() {
  const view = $("view-system");
  if (!state.system) { view.innerHTML = `<h1>System</h1><p class="note">Loading…</p>`; state.system = await loadSystem(); }
  const {releases, accounts, libraries, models} = state.system;
  const lean = options(state.leanReleases.map(name => [name, name]), "The default");
  view.innerHTML = `<div class="intro"><h1>System</h1><p>The server, its accounts, and what runs use.</p></div>
    <div class="grid2">
    <section class="panel"><h2>Server</h2><div id="system-server">${serverHealth(state.system)}</div></section>
    <section class="panel"><h2>Accounts</h2><p class="note small">The logins that runs use for hosted models.</p>
      ${accounts.length ? `<table class="table">${accounts.map(([service, account]) => `<tr><td>${esc(service)}</td><td data-label="Account">${account ? esc(account) : `<span class="note">not signed in</span>`}</td>
        <td>${state.me?.local ? `<button type="button" class="plain" data-sign-in="${esc(service)}">${account ? "Sign in again" : "Sign in"}</button>` : ""}</td></tr>`).join("")}</table>` : `<p class="note">No services.</p>`}
      ${state.me?.local ? "" : `<p class="note small">Sign-ins and model servers are managed from the server's machine.</p>`}
      <div id="sign-in-step"></div><p class="error" id="account-error"></p></section>
    <section class="panel"><h2>Model servers and GPU groups</h2><p class="note small">Runs of one GPU group share its model server.</p>
      <div id="system-groups">${groupHealth(state.system)}</div>
      ${models.servers.length ? `<table class="table">${models.servers.map(server => `<tr><td><code>${esc(server.name)}</code></td><td data-label="Kind" class="small">${esc(server.kind)}, ${esc(server.model)}</td>
        <td>${state.me?.local ? `<button type="button" class="plain" data-remove-server="${esc(server.name)}">Remove</button>` : ""}</td></tr>`).join("")}</table>` : `<p class="note small">No custom model servers.</p>`}
      <details class="more${state.me?.local ? "" : " hidden"}"><summary>Add a model server</summary><div class="form">
        <label for="server-name">Name</label><input id="server-name"><label for="server-url">URL</label><input id="server-url" placeholder="https://...">
        <label for="server-kind">Kind</label><select id="server-kind"><option value="general">General model</option><option value="aiprover">AIProver</option><option value="hosted">Hosted service</option></select>
        <label for="server-model">Model</label><input id="server-model"><label for="server-key">API key <small>kept by the server, never shown again</small></label><input id="server-key" type="password">
        <div class="row" style="margin-top:8px"><button type="button" class="primary" data-add-server>Add</button></div></div></details>
      <p class="error" id="server-error"></p></section>
    <section class="panel"><h2>Lean versions</h2>${releases.error ? `<p class="error">${esc(releases.error)}</p>` : `<p class="small">Default ${esc(releases.default)}; ${releases.free_gb} GB free, ${releases.needed_gb} GB per version.</p>
      <table class="table">${[...releases.releases.filter(item => item.state === "installed"), ...releases.releases.filter(item => item.state !== "installed").slice(0, 3)].map(item => `<tr><td>${esc(item.release)}</td><td data-label="State">${item.state === "installed" ? statusOf("done").replace("Done", "installed") : `<span class="note">${esc(item.state)}</span>`}</td>
        <td>${item.state === "available" ? `<button type="button" class="plain" data-install="${esc(item.release)}">Install</button>` : ""}</td></tr>`).join("")}</table>
      <p class="error" id="release-error"></p>`}</section>
    <section class="panel"><h2>Libraries</h2><p class="note small">Verified Lean results that projects build on.</p>
      ${!libraries ? `<p class="error">The library list could not be read from the server.</p>` : libraries.length ? `<table class="table">${libraries.map(item => `<tr><td class="library-name">${esc(item.name).replace(/([_.])/g, "$1<wbr>")}</td><td data-label="Contents" class="small">${item.package ? `package of ${item.modules} modules, Lean ${esc(item.release)}, ` : ""}${item.declarations} declarations</td></tr>`).join("")}</table>` : `<p class="note">No libraries.</p>`}
      <details class="more"><summary>Upload a library</summary><div class="form">
        <label for="library-file">A zip of a Lean package</label><input type="file" id="library-file" accept=".zip">
        <label for="library-lean">Lean version</label><select id="library-lean">${lean}</select>
        <div class="row" style="margin-top:8px"><button type="button" class="primary" data-upload-library>Upload and build</button></div></div></details>
      <p class="note" id="library-message"></p></section>
    <section class="panel"><h2>Models</h2><p class="note small">The models a project can assign to its roles.</p>
      <dl class="kv small">${models.catalog.map(([service, labels]) => `<dt>${esc(service)}</dt><dd>${labels.map(esc).join(", ")}</dd>`).join("")}</dl></section>
    </div>`;
}

// ---------------------------------------------------------------- New project
function renderNew() {
  const libraries = (state.libraries || []).map(item => [item.name, item.name]);
  const problems = state.problems.map(item => [item.uuid, item.label ? `${item.uuid}: ${item.label}` : item.uuid]);
  $("view-new").innerHTML = `<form class="form" novalidate><a href="#projects" class="back">← All projects</a><h1>New project</h1>
    <p class="note">A project works toward one goal. It explores the mathematics, asks for your approval, formalizes the argument in Lean, and writes it up.</p>
    <fieldset><legend>Goal</legend>
      <p class="label">Mode</p>
      <div class="seg" role="group" aria-label="Mode">${[["prove", "Prove: find a proof"], ["autoformalize", "Autoformalize: formalize a given proof"]].map(([key, label], k) =>
        `<button type="button" data-mode="${key}" aria-pressed="${k === 0}">${label}</button>`).join("")}</div>
      <p class="note" id="mode-note">Explore works out the argument, then Formalize proves it in Lean.</p>
      <label for="new-title">Title <small>a short name for the list</small></label><input id="new-title" maxlength="80">
      <p class="label">What to prove</p>
      <div class="seg" role="group" aria-label="Kind of goal">${[["statement", "Statement"], ["formal", "Lean statement"], ["dataset", "Dataset problem"], ["members", "Several results"]].map(([key, label], k) =>
        `<button type="button" data-goal-kind="${key}" aria-pressed="${k === 0}">${label}</button>`).join("")}</div>
      <div data-goal="statement"><label for="new-statement">Statement <small>setting, definitions, and the claim; LaTeX allowed</small></label><textarea id="new-statement"></textarea></div>
      <div data-goal="formal" class="hidden"><label for="new-formal">Lean statement <small>kept exactly as given; ends with := by sorry</small></label><textarea id="new-formal" placeholder="theorem name ... := by sorry" style="font-family:var(--font-mono);font-size:13px"></textarea>
        <label for="new-formal-text">Informal statement <small>optional; helps Explore</small></label><textarea id="new-formal-text" style="min-height:60px"></textarea></div>
      <div data-proof class="hidden"><label for="new-proof">Informal proof <small>the argument Formalize follows; a dataset problem uses its own</small></label><textarea id="new-proof" style="min-height:90px"></textarea></div>
      <div data-goal="dataset" class="hidden"><label for="new-problem">Problem</label><select id="new-problem">${problems.length ? options(problems) : `<option value="">No problems on this page</option>`}</select></div>
      <div data-goal="members" class="hidden"><p class="label">Results <small>proved in dependency order on one shared library</small></p><div id="members"></div>
        <button type="button" class="plain" data-add-member>Add a result</button></div>
      <label for="new-library">Library <small>verified Lean results to build on</small></label><select id="new-library">${options(libraries, "A new empty library")}</select>
    </fieldset>
    <fieldset><legend>Models</legend>${modelFields({}, true)}</fieldset>
    <fieldset><legend>How it runs</legend>
      <div data-explore><div class="fields"><div><label for="new-agents">Explore agents <small>1 to 8</small></label><input id="new-agents" type="number" min="1" max="8" value="3"></div></div>
      <label class="check"><input type="checkbox" id="new-referee" checked><span>Referee<span class="help">judges each Explore round and decides when the argument is complete</span></span></label></div>
      <label class="check"><input type="checkbox" id="new-gate" checked><span id="gate-label">Ask for approval before Formalize<span class="help">the project waits for you between a complete argument and Lean work</span></span></label>
      <label class="check"><input type="checkbox" id="new-autopilot"><span>Autopilot<span class="help">starts the next task itself, within the budget below</span></span></label>
      <div class="fields"><div><label for="new-budget">Budget (USD)</label>${limitField("new-budget", 100)}</div>
        <div><label for="new-round">Per task (USD)</label>${limitField("new-round", 20)}</div>
        <div><label for="new-parallel">Tasks at a time</label><input id="new-parallel" type="number" min="1" max="4" value="1"></div></div>
      <label class="check"><input type="checkbox" id="new-start" checked><span>Start now<span class="help">the first task, or Formalize in mode autoformalize; otherwise the project is created idle</span></span></label>
    </fieldset>
    <ul class="errors" id="new-errors"></ul>
    <div class="row" style="margin-top:16px"><button type="button" class="primary" id="new-create">Create the project</button><a href="#projects">Cancel</a></div></form>`;
  addMember(); addMember();
}
function addMember() {
  const index = document.querySelectorAll("#members .member").length + 1;
  $("members").insertAdjacentHTML("beforeend", `<div class="member"><input value="result_${index}" aria-label="Result name">
    <textarea placeholder="Statement" aria-label="Result statement"></textarea><button type="button" class="plain" data-remove-member>Remove</button></div>`);
}
function newRequest() {
  const kind = document.querySelector("[data-goal-kind][aria-pressed=true]").dataset.goalKind, errors = [];
  const mode = document.querySelector("[data-mode][aria-pressed=true]").dataset.mode;
  const goal = {kind};
  if (mode === "autoformalize" && kind !== "dataset") {
    goal.proof = field("new-proof");
    if (!goal.proof) errors.push("Autoformalize needs the informal proof to follow.");
  }
  if (kind === "statement") { goal.statement = field("new-statement"); if (!goal.statement) errors.push("Write the statement."); }
  if (kind === "formal") {
    goal.formal_statement = field("new-formal"); goal.statement = field("new-formal-text");
    if (!/\b(theorem|lemma)\b/.test(goal.formal_statement)) errors.push("The Lean statement needs a theorem or lemma.");
    else if (!/sorry\s*$/.test(goal.formal_statement)) errors.push("The Lean statement ends with := by sorry.");
  }
  if (kind === "dataset") { goal.problem = field("new-problem"); if (!goal.problem) errors.push("Choose a dataset problem."); }
  if (kind === "members") {
    goal.members = [...document.querySelectorAll("#members .member")].map(row => ({name: row.querySelector("input").value.trim(), statement: row.querySelector("textarea").value.trim()}));
    if (!goal.members.length) errors.push("Add at least one result.");
    goal.members.forEach((member, k) => {
      if (!/^[A-Za-z0-9_]+$/.test(member.name)) errors.push(`Result ${k + 1}: use letters, digits, and underscores in the name.`);
      if (!member.statement) errors.push(`Result ${k + 1}: write the statement.`);
    });
    if (new Set(goal.members.map(member => member.name)).size < goal.members.length) errors.push("Give each result a different name.");
  }
  const agents = Number(field("new-agents")), budget = limitValue("new-budget"), round = limitValue("new-round"), parallel = Number(field("new-parallel"));
  if (!field("new-title")) errors.push("Give the project a title.");
  if (mode === "prove" && (!Number.isInteger(agents) || agents < 1 || agents > 8)) errors.push("Explore agents: a whole number from 1 to 8.");
  if (budget !== null && !(budget > 0)) errors.push("The budget must be positive, or No limit.");
  if (round !== null && !(round > 0)) errors.push("The amount per task must be positive, or No limit.");
  if ($("new-autopilot").checked && budget !== null && (round === null || round > budget)) errors.push("With a budget, the amount per task needs a limit of at most the budget.");
  if (!Number.isInteger(parallel) || parallel < 1 || parallel > 4) errors.push("Tasks at a time: a whole number from 1 to 4.");
  const request = {title: field("new-title"), mode, goal, library: field("new-library"), models: modelChoice(),
    explore: {agents: mode === "prove" ? agents : 1, referee: $("new-referee").checked}, approval_gate: $("new-gate").checked,
    budget: {usd: budget, per_task_usd: round, parallel, autopilot: $("new-autopilot").checked}, start: $("new-start").checked};
  return {errors, request};
}

// ---------------------------------------------------------------- Actions
// Each action reloads the list and the project it changed.
async function act(id, work, error) {
  $(error) && ($(error).textContent = "");
  try { await work(); } catch (failure) { if ($(error)) $(error).textContent = failure.message; return false; }
  state.changed = false;
  await reload();
  return true;
}
const ACTIONS = {
  approve: project => act(project.id, () => send(`${projectPath(project.id)}/approve`, "POST"), "gate-error"),
  requestChanges: project => {
    const comment = field("gate-comment");
    if (!comment) { $("gate-error").textContent = "Write what should change."; return; }
    return act(project.id, () => send(`${projectPath(project.id)}/request-changes`, "POST", {comment}), "gate-error");
  },
  startTask: project => {
    const kind = field("task-kind");
    const body = {kind, question: field("task-question"), agents: Number(field("task-agents")), referee: $("task-referee").checked, max_usd: limitValue("task-usd")};
    return act(project.id, async () => { await send(`${projectPath(project.id)}/tasks`, "POST", body); state.taskForm = ""; }, "task-error");
  },
  saveSettings: project => act(project.id, async () => {
    const items = runSettings(project);
    let run = {...project.settings.run, ...Object.fromEntries(items.map(item => [item.name, fieldSetting(item)]))};
    if ($("run-json").dataset.edited) {
      try { run = {...run, ...JSON.parse(field("run-json") || "{}")}; } catch { throw new Error("The JSON of the run settings is not valid."); }
    }
    // Only the values that differ from the defaults are kept, so that the
    // project follows later changes of the defaults.
    const defaults = Object.fromEntries((state.models?.settings || []).map(item => [item.name, item.default]));
    run = Object.fromEntries(Object.entries(run).filter(([name, value]) => value != null && !same(value, defaults[name])));
    await send(`${projectPath(project.id)}/settings`, "PUT", {approval_gate: $("set-gate").checked,
      ...(project.mode === "prove" ? {explore: {agents: Number(field("set-agents")), referee: $("set-referee").checked}} : {}),
      task_usd: limitValue("set-task-usd"), models: modelChoice(), gpu_group: field("set-gpu"), lean_release: field("set-lean"), run});
    const file = $("set-source").files[0];
    if (file) await upload(`${projectPath(project.id)}/source?file=${encodeURIComponent(file.name)}`, file);
  }, "settings-message").then(saved => saved && ($("settings-message").textContent = "Saved.")),
  saveMembers: project => act(project.id, () => send(`${projectPath(project.id)}/members`, "PUT",
    [...document.querySelectorAll("#edit-members .member")].map(row => {
      const [statement, proof] = row.querySelectorAll("textarea");
      return {uuid: row.querySelector("input").value.trim(), role: "main", statement: statement.value.trim(), proof: proof.value.trim()};
    })), "members-error"),
  plan: (project, decision) => act(project.id, () => api(`/api/runs/${encodeURIComponent(project.gate.runs[0].id)}/plan`,
    {method: "POST", body: JSON.stringify({decision, comments: field("gate-comment")})}), "gate-error"),
  run: (project, action) => {
    const id = encodeURIComponent(project.tasks[0].run.run_id);
    const [provider, model] = action === "resume" ? field("resume-model").split("/") : [];
    const resume = action === "resume" && {...limitBody("resume-limit"), orchestrator: model ? {provider, model} : null, gpu_group: field("resume-group")};
    const call = {cancel: () => api(`/api/runs/${id}`, {method: "DELETE"}), resume: () => api(`/api/runs/${id}/resume`, {method: "POST", body: JSON.stringify(resume)})}[action]
      || (() => api(`/api/runs/${id}/${action}`, {method: "POST"}));
    return act(project.id, call, "run-error");
  },
  projectRun: (project, id, action) => act(project.id, () => send(`${projectPath(project.id)}/runs/${encodeURIComponent(id)}/${action}`, "POST",
    action === "resume" ? limitBody(`limit-${id}`) : {}), `error-${id}`),
  project: (project, action) => act(project.id, () => send(`${projectPath(project.id)}/${action}`, "POST"), "project-error"),
  autopilotOn: project => act(project.id, () => send(`${projectPath(project.id)}/autopilot`, "PUT", {usd: limitValue("pilot-usd"), round_usd: limitValue("pilot-round")}), "pilot-error"),
  autopilotOff: project => act(project.id, () => send(`${projectPath(project.id)}/autopilot`, "DELETE"), "pilot-error"),
};
// Actions of the System view; each redraws the view from the server.
async function system(work, error) {
  $(error).textContent = "";
  try { await work(); } catch (failure) { $(error).textContent = failure.message; return; }
  state.system = null;
  await reload();
}
const SYSTEM = {
  // The sign-in page gives a code to paste here, or shows one to enter there.
  signIn: async service => {
    $("account-error").textContent = "";
    try {
      const {url, code} = await api(`/api/accounts/${service}/sign-in`, {method: "POST"});
      $("sign-in-step").innerHTML = `<p class="small">Open <a href="${esc(url)}" target="_blank" rel="noopener">the sign-in page</a>${code ? ` and enter the code <code>${esc(code)}</code>; then reload this view.</p>`
        : `, then paste the code it shows.</p><input id="account-code" aria-label="Sign-in code"><div class="row" style="margin-top:6px"><button type="button" class="primary" data-account-code>Finish</button></div>`}`;
    } catch (error) { $("account-error").textContent = error.message; }
  },
  code: () => system(() => api("/api/accounts/claude/code", {method: "POST", body: JSON.stringify({value: field("account-code")})}), "account-error"),
  addServer: () => system(() => api("/api/model-servers", {method: "POST", body: JSON.stringify({name: field("server-name"), url: field("server-url"),
    kind: field("server-kind"), model: field("server-model"), api_key: $("server-key").value})}), "server-error"),
  removeServer: name => confirm(`Remove ${name}?`) && system(() => api(`/api/model-servers/${encodeURIComponent(name)}`, {method: "DELETE"}), "server-error"),
  install: release => system(() => api(`/api/lean-releases/${encodeURIComponent(release)}/install`, {method: "POST"}), "release-error"),
  uploadLibrary: () => {
    const file = $("library-file").files[0];
    if (!file) { $("library-message").textContent = "Choose a zip of the package."; return; }
    const name = file.name.replace(/\.zip$/, "").replace(/[^A-Za-z0-9_-]/g, "_");
    $("library-message").textContent = `Building the library ${name}; a large library takes minutes.`;
    return system(() => upload(`/api/libraries?name=${encodeURIComponent(name)}&lean_release=${encodeURIComponent(field("library-lean"))}`, file), "library-message");
  },
};

async function createProject() {
  const {errors, request} = newRequest();
  $("new-errors").innerHTML = errors.map(text => `<li>${esc(text)}</li>`).join("");
  if (errors.length) { $("new-errors").scrollIntoView({block: "nearest"}); return; }
  try {
    const {name} = await send("/api/projects", "POST", request);
    await reload();
    location.hash = `project/${encodeURIComponent(name)}`;
  } catch (error) { $("new-errors").innerHTML = `<li>${esc(error.message)}</li>`; }
}

// --------------------------------------------------------------------- Router
async function route() {
  const [view, rawId, tab] = (location.hash.slice(1) || "projects").split("/");
  const name = ["project", "running", "new", "system"].includes(view) ? view : "projects";
  // The other views are emptied, so that no two forms share field ids.
  for (const key of ["projects", "project", "running", "system", "new"]) {
    $(`view-${key}`).classList.toggle("hidden", key !== name);
    if (key !== name) $(`view-${key}`).innerHTML = "";
  }
  for (const link of document.querySelectorAll("[data-nav]")) {
    if (link.dataset.nav === name || (name === "project" && link.dataset.nav === "projects")) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (name === "project") await renderProject(decodeURIComponent(rawId || ""), TABS[tab] ? tab : "tasks");
  else if (name === "new") renderNew();
  else if (name === "running") renderRunning();
  else if (name === "system") await renderSystem();
  else renderList(rawId || "all");
}
function renderHeader() {
  const waiting = waitingProjects().length, running = state.projects.reduce((sum, p) => sum + p.running.filter(task => task.status === "running").length, 0);
  $("approval-count").textContent = `${waiting} need${waiting === 1 ? "s" : ""} approval`;
  $("approval-count").classList.toggle("hidden", !waiting);
  $("running-count").textContent = running;
  $("running-count").classList.toggle("hidden", !running);
  $("page-note").textContent = state.me?.auth_required ? state.me.user : "";
  $("signout").classList.toggle("hidden", !state.me?.auth_required);
  document.querySelector(".mast-nav").classList.remove("hidden");
}
function showSignIn() {
  $("signin").classList.remove("hidden");
  for (const key of ["projects", "project", "running", "system", "new"]) $(`view-${key}`).classList.add("hidden");
}
async function reload() {
  try { await load(); } catch (error) {
    if (error.signedOut) { showSignIn(); return; }
    $("signin").classList.add("hidden");
    for (const key of ["projects", "project", "running", "system", "new"]) $(`view-${key}`).classList.toggle("hidden", key !== "projects");
    $("view-projects").innerHTML = `<p class="error">The server could not be read: ${esc(error.message)}</p>`;
    return;
  }
  $("signin").classList.add("hidden");
  renderHeader();
  await route();
}

const currentProject = () => state.details[decodeURIComponent(location.hash.slice(1).split("/")[1] || "")];
const redrawLedger = project => { if (location.hash.includes("/ledger")) route(); else location.hash = `project/${encodeURIComponent(project.id)}/ledger`; };
document.addEventListener("click", event => {
  const target = event.target.closest("button, a, tr[data-open]");
  if (!target) return;
  const data = target.dataset, project = currentProject();
  if (data.go) location.hash = data.go;
  else if (data.open && !event.target.closest("a")) location.hash = `project/${encodeURIComponent(data.open)}`;
  else if (data.filter) { location.hash = data.filter === "all" ? "projects" : `projects/${data.filter}`; if (state.filter !== data.filter) renderList(data.filter); }
  else if (data.scroll) { event.preventDefault(); $(data.scroll)?.scrollIntoView({block: "start"}); }
  else if (data.tab && project) { event.preventDefault(); location.hash = `project/${encodeURIComponent(project.id)}/${data.tab}`; }
  else if (data.allTasks !== undefined) { state.showAllTasks = true; route(); }
  else if (data.newTask !== undefined && project) { state.taskForm = state.taskForm === project.id ? "" : project.id; state.changed = false; if (location.hash.split("/")[2] && location.hash.split("/")[2] !== "tasks") location.hash = `project/${encodeURIComponent(project.id)}/tasks`; else route(); }
  else if (project && data.approve !== undefined) ACTIONS.approve(project);
  else if (project && data.plan) ACTIONS.plan(project, data.plan);
  else if (project && data.runAction) { state.resumeForm = false; ACTIONS.run(project, data.runAction); }
  else if (data.resumeForm !== undefined) { state.resumeForm = !state.resumeForm; route(); }
  else if (project && data.projectAction) ACTIONS.project(project, data.projectAction);
  else if (project && data.projectRun) ACTIONS.projectRun(project, data.runId, data.projectRun);
  else if (data.addResult !== undefined) $("edit-members").insertAdjacentHTML("beforeend", memberRow());
  else if (project && data.saveMembers !== undefined) ACTIONS.saveMembers(project);
  else if (data.signIn) SYSTEM.signIn(data.signIn);
  else if (data.accountCode !== undefined) SYSTEM.code();
  else if (data.addServer !== undefined) SYSTEM.addServer();
  else if (data.removeServer) SYSTEM.removeServer(data.removeServer);
  else if (data.install) SYSTEM.install(data.install);
  else if (data.uploadLibrary !== undefined) SYSTEM.uploadLibrary();
  else if (target.id === "signout") api("/api/logout", {method: "POST"}).then(reload);
  else if (project && data.requestChanges !== undefined) ACTIONS.requestChanges(project);
  else if (project && data.startTask !== undefined) ACTIONS.startTask(project);
  else if (project && data.saveSettings !== undefined) ACTIONS.saveSettings(project);
  else if (data.settingsKind) {
    for (const tab of document.querySelectorAll("[data-settings-kind]")) tab.setAttribute("aria-pressed", tab === target);
    for (const panel of document.querySelectorAll("[data-settings-panel]")) panel.hidden = panel.dataset.settingsPanel !== data.settingsKind;
  }
  else if (project && data.resetSetting) {
    const item = state.models.settings.find(entry => entry.name === data.resetSetting), input = $(`run-${item.name}`);
    if (item.type === "bool") input.checked = item.default; else input.value = item.default ?? "";
    target.closest("small").remove();
  }
  else if (project && data.autopilotOn !== undefined) ACTIONS.autopilotOn(project);
  else if (project && data.autopilotOff !== undefined) ACTIONS.autopilotOff(project);
  else if (data.cite && project) {
    state.filters[project.id] = {...filtersOf(project), kind: "", task: "", words: "", retired: entryById(project, data.cite)?.status === "retired" || filtersOf(project).retired};
    state.focus = data.cite;
    redrawLedger(project);
  } else if (data.resetFilters !== undefined && project) { delete state.filters[project.id]; route(); }
  else if (data.ledgerTask && project) { filtersOf(project).task = data.ledgerTask; redrawLedger(project); }
  else if (data.goalKind) {
    for (const button of document.querySelectorAll("[data-goal-kind]")) button.setAttribute("aria-pressed", button === target);
    for (const part of document.querySelectorAll("[data-goal]")) part.classList.toggle("hidden", part.dataset.goal !== data.goalKind);
  } else if (data.mode) {
    for (const button of document.querySelectorAll("[data-mode]")) button.setAttribute("aria-pressed", button === target);
    const formalize = data.mode === "autoformalize";
    document.querySelector("[data-proof]").classList.toggle("hidden", !formalize);
    document.querySelector("[data-explore]").classList.toggle("hidden", formalize);
    $("mode-note").textContent = formalize ? "Explore is skipped: Formalize turns the given proof into a Lean proof."
      : "Explore works out the argument, then Formalize proves it in Lean.";
    $("gate-label").firstChild.textContent = formalize ? "Ask for approval of each run's proof plan" : "Ask for approval before Formalize";
  } else if (data.addMember !== undefined) addMember();
  else if (data.removeMember !== undefined) target.closest(".member").remove();
  else if (target.id === "new-create") createProject();

});
document.addEventListener("toggle", event => {
  if (event.target.id === "singles" && event.target.open && !state.singlesOpen) {
    state.singlesOpen = true;
    event.target.querySelector("[data-singles]").innerHTML = projectRows(state.singleList.slice(0, 200));
  }
  hydrate();
}, true);
document.addEventListener("change", event => {
  const project = currentProject(), target = event.target;
  if (/^(model-default|role-)/.test(target.id)) localStorage.setItem("model-choices", JSON.stringify({...remembered(), [target.id]: target.value}));
  if (target.id === "show-hidden") { state.showHidden = target.checked; renderList(); }
  else if (target.dataset.import && target.files[0]) {
    upload(target.dataset.import, target.files[0]).then(reload, error => { $("import-error").textContent = error.message; });
    target.value = "";
  }
  else if (target.dataset.noLimit) $(target.dataset.noLimit).disabled = target.checked;
  else if (target.id === "prover-backend") $("prover-model").classList.toggle("hidden", target.value !== "aiprover");
  else if (target.id === "task-kind") for (const part of document.querySelectorAll("[data-task-part]")) part.classList.toggle("hidden", !part.dataset.taskPart.split(" ").includes(target.value));
  else if (project && target.matches("[data-retired]")) { filtersOf(project).retired = target.checked; route(); }
  else if (project && target.matches("[data-ledger-kind]")) { filtersOf(project).kind = target.value; route(); }
  else if (project && target.matches("[data-ledger-task]")) { filtersOf(project).task = target.value; route(); }
});
document.addEventListener("input", event => {
  if (event.target.id === "run-json") event.target.dataset.edited = "true";
  if (event.target.id === "search") {
    state.words = event.target.value;
    // Only the lists are redrawn, so that the search field keeps its focus.
    const at = event.target.selectionStart;
    renderList();
    const search = $("search"); search.focus(); search.setSelectionRange(at, at);
  }
  if (event.target.matches("[data-ledger-words]")) {
    const project = currentProject();
    filtersOf(project).words = event.target.value.trim().toLowerCase();
    const holder = document.createElement("div");
    holder.innerHTML = ledgerTab(project);
    document.querySelector("[data-ledger-list]").replaceWith(holder.querySelector("[data-ledger-list]"));
  }
});
window.addEventListener("hashchange", () => { state.showAllTasks = false; route(); });
// Whether a field is being edited, so that a redraw would disturb it.
function editing() {
  const view = location.hash.slice(1).split("/");
  return document.visibilityState !== "visible" || document.activeElement?.matches("input, textarea, select")
    || state.changed || ["new", "system"].includes(view[0]) || view[2] === "settings";
}
// Reads only what the view shows, keeping the old view until the new data has
// arrived, and redraws only if the data changed.
async function refresh() {
  const hash = location.hash, [view, rawId] = hash.slice(1).split("/");
  const id = view === "project" ? decodeURIComponent(rawId) : "";
  let projects, detail;
  try {
    [projects, detail] = await Promise.all([api("/api/projects"),
      id ? api(projectPath(id)) : null]);
  } catch (error) {
    if (error.signedOut) showSignIn();
    return;  // The next refresh tries again.
  }
  const opened = await refreshPlans().catch(() => []);
  const seen = JSON.stringify([projects, detail, opened]);
  if (seen === state.seen || location.hash !== hash || editing()) return;
  state.seen = seen;
  state.projects = projects.map(fromSummary);
  state.details = id ? {[id]: fromDetail(projectById(id) || {}, detail)} : {};
  const open = [...document.querySelectorAll("main details[open]")].map(node => node.dataset.task || node.id).filter(Boolean);
  renderHeader();
  await route();
  for (const key of open) document.querySelector(`main details[data-task="${CSS.escape(key)}"], main details#${CSS.escape(key)}`)?.setAttribute("open", "");
}
// Every ten seconds while the page is in view and no field is being edited,
// the page reads the server again, keeping the sections that are open.
// Typing in a form marks it changed until the page is redrawn by an action
// or a change of view; the refresh then waits.
document.addEventListener("input", event => { if (event.target.closest("form, .form, #edit-members, .approval, .side")) state.changed = true; }, true);
window.addEventListener("hashchange", () => { state.changed = false; });
setInterval(() => { if (!editing() && $("signin").classList.contains("hidden")) refresh(); }, 10000);
$("signin").addEventListener("submit", event => {
  event.preventDefault();
  api("/api/login", {method: "POST", body: JSON.stringify({token: field("token")})}).then(reload, error => { $("signin-error").textContent = error.message; });
});
reload();
