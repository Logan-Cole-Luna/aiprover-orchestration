// The dependency graph of a plan: a project's results, or a run's lemmas.
// ELK computes the layered layout (https://github.com/kieler/elkjs) and
// Cytoscape.js displays it (https://js.cytoscape.org). Most visits open no
// plan, so both load on first use.
const PLAN_STATUS = {planned: "Planned", proved: "Proved", refuted: "Refuted", open: "Open: no proof known"};
const shortLemma = name => name === "solution" ? "Main theorem" : name;
// By key: the nodes last read, and what the viewer should find again after a
// redraw (layout, selection, zoom and position), which lasts while the plan's
// shape does. `graph` is the instance now drawn.
const plans = {};
let graphLibraries = null;
const READABLE_ZOOM = .9;
const loadGraph = () => graphLibraries ??= Promise.all(["cytoscape.min.js", "elk.bundled.js"].map(name => new Promise((resolve, reject) => {
  const script = document.createElement("script");
  script.src = `/static/vendor/${name}`;
  script.onload = resolve;
  script.onerror = reject;
  document.head.append(script);
})));

// A key is "project:<name>" or "run:<id>".
function planUrl(key) {
  const [kind, id] = [key.slice(0, key.indexOf(":")), key.slice(key.indexOf(":") + 1)];
  return kind === "run" ? `/api/runs/${encodeURIComponent(id)}/blueprint${PAGE_QUERY}`
    : `${projectPath(id)}/blueprint${PAGE_QUERY}`;
}

function setNodes(plan, nodes) {
  const shape = JSON.stringify(nodes.map(node => [node.name, node.uses]));
  if (plan.shape !== shape) Object.assign(plan, {shape, layout: null, selected: nodes.at(-1)?.name, focused: false, viewport: null});
  plan.nodes = nodes;
}

// Reads the plans on the page again for the page's refresh, and drops the
// nodes of the others, which are read again when opened.
async function refreshPlans() {
  const shown = new Set([...document.querySelectorAll("[data-plan][data-loaded]")].map(host => host.dataset.plan));
  for (const [key, plan] of Object.entries(plans)) if (!shown.has(key)) delete plan.nodes;
  return Promise.all([...shown].map(async key => {
    const {nodes} = await api(planUrl(key));
    setNodes(plans[key] ||= {}, nodes);
    return [key, nodes];
  }));
}

function planDetail(plan) {
  const node = plan.nodes.find(item => item.name === plan.selected);
  const users = plan.nodes.filter(item => item.uses.includes(node.name)).map(item => item.name);
  const links = names => `<div class="row">${names.map(name => `<button type="button" class="link" data-pick="${esc(name)}">${esc(shortLemma(name))}</button>`).join("")}</div>`;
  const part = (title, html) => `<p class="plan-label">${title}</p>${html}`;
  return `<p><code>${esc(shortLemma(node.name))}</code> <span class="note small">${PLAN_STATUS[node.status] || esc(node.status)}</span></p>
    ${node.statement ? part("Statement", `<p>${esc(node.statement)}</p>`) : ""}
    ${node.idea ? part("Proof idea", `<p>${esc(node.idea)}</p>`) : ""}
    ${node.lean ? part("Lean statement", `<pre class="box">${esc(node.lean)}</pre>`) : ""}
    ${node.uses.length ? part("Depends on", links(node.uses)) : ""}
    ${users.length ? part("Used by", links(users)) : ""}
    ${node.run ? part("Run", `<p><button type="button" class="plain" data-run-plan="${esc(node.run)}">Show its lemmas</button>
      <a href="${esc(themed(`/api/runs/${encodeURIComponent(node.run)}/files/trace_replay.html`))}" target="_blank" rel="noopener">Replay</a></p><div></div>`) : ""}`;
}

const cssColor = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

async function draw(host, plan) {
  const box = host.querySelector(".plan-graph");
  if (!await loadGraph().then(() => true, () => false)) {
    box.textContent = "The graph could not be loaded; the table holds the same plan.";
    return;
  }
  plan.layout ||= await new ELK().layout({id: "plan",
    layoutOptions: {"elk.algorithm": "layered", "elk.direction": "DOWN", "elk.layered.spacing.nodeNodeBetweenLayers": "54", "elk.spacing.nodeNode": "22", "elk.aspectRatio": "1.8"},
    children: plan.nodes.map(node => ({id: node.name, width: 150, height: 36})),
    edges: plan.nodes.flatMap(node => node.uses.map(used => ({id: `${used}>${node.name}`, sources: [used], targets: [node.name]})))});
  if (!box.isConnected) return;  // The page was redrawn meanwhile.
  const places = Object.fromEntries(plan.layout.children.map(child => [child.id, {x: child.x + 75, y: child.y + 18}]));
  plan.graph?.destroy();
  const graph = plan.graph = cytoscape({container: box, wheelSensitivity: .25, minZoom: .1, maxZoom: 2.4, autoungrabify: true, layout: {name: "preset"},
    elements: [...plan.nodes.map(node => ({data: {id: node.name, label: shortLemma(node.name)}, classes: node.status, position: places[node.name]})),
      ...plan.nodes.flatMap(node => node.uses.map(used => ({data: {source: used, target: node.name}})))],
    style: [
      {selector: "node", style: {shape: "round-rectangle", width: 150, height: 36, label: "data(label)", "text-valign": "center", "text-wrap": "ellipsis", "text-max-width": 138, "font-family": "Fira Mono, monospace", "font-size": 10,
        color: cssColor("--ink"), "background-color": cssColor("--surface"), "border-width": 1.5, "border-color": cssColor("--muted")}},
      {selector: "edge", style: {width: 1.2, "line-color": cssColor("--line"), "target-arrow-color": cssColor("--muted"), "target-arrow-shape": "triangle", "arrow-scale": .8, "curve-style": "bezier"}},
      {selector: ".proved", style: {"border-color": cssColor("--ok"), "background-color": cssColor("--ok-soft")}},
      {selector: ".refuted", style: {"border-color": cssColor("--fail"), "background-color": cssColor("--fail-soft")}},
      {selector: ".open", style: {"border-color": cssColor("--warn"), "border-style": "dashed", "background-color": cssColor("--warn-soft")}},
      {selector: ".dim", style: {opacity: .28}},
      {selector: "edge.near", style: {"line-color": cssColor("--accent"), "target-arrow-color": cssColor("--accent"), width: 2}},
    ]});
  const pick = (name, focus = true) => {
    plan.selected = name;
    plan.focused = focus;
    host.querySelector(".plan-detail").innerHTML = planDetail(plan);
    graph.elements().removeClass("dim near");
    if (!focus) return;
    const near = graph.getElementById(name).closedNeighborhood();
    graph.elements().not(near).addClass("dim");
    near.edges().addClass("near");
  };
  graph.on("tap", "node", event => pick(event.target.id()));
  host.pick = pick;
  // A large plan opens at a readable size around the selected statement,
  // and is explored by dragging and scrolling; "Fit" shows all of it.
  const fit = () => graph.fit(undefined, 16);
  if (plan.viewport) graph.viewport(plan.viewport);
  else {
    fit();
    if (graph.zoom() < READABLE_ZOOM) {
      graph.zoom(READABLE_ZOOM);
      graph.center(graph.getElementById(plan.selected));
    }
  }
  const keep = () => { plan.viewport = {zoom: graph.zoom(), pan: {...graph.pan()}}; };
  keep();
  graph.on("viewport", keep);
  host.querySelector("[data-fit]").onclick = fit;
  pick(plan.selected, plan.focused);
}

// Fills `host` with the plan of `key`, as a graph with the selected node's
// description or as a table; the viewer's choice is kept.
async function mountPlan(host, key) {
  host.dataset.loaded = "1";
  const plan = plans[key] ||= {};
  if (!plan.nodes) {
    try {
      setNodes(plan, (await api(planUrl(key))).nodes);
    } catch (error) {
      host.textContent = `The plan could not be read: ${error.message}`;
      return;
    }
  }
  if (!plan.nodes.length) {
    host.textContent = "No plan is recorded for this run; a run records its plan when it ends.";
    return;
  }
  const proved = plan.nodes.filter(node => node.status === "proved").length;
  host.innerHTML = `<div class="row" style="justify-content:space-between"><div class="seg" role="group" aria-label="How the plan is shown">${[["graph", "Graph"], ["table", "Table"]].map(([view, label]) =>
      `<button type="button" data-plan-view="${view}">${label}</button>`).join("")}</div>
      <span class="note small">${proved} of ${plan.nodes.length} proved</span></div>
    <div data-view-graph><p class="note small">An arrow points from a statement to one that uses it; select a node to read it. <button type="button" class="link" data-fit>Fit the whole graph</button></p>
      <div class="plan-grid"><div class="plan-graph" role="img" aria-label="Dependency graph of the plan; the table holds the same statements."></div><div class="plan-detail"></div></div></div>
    <div data-view-table><table class="table">${plan.nodes.map(node => `<tr><td><code>${esc(shortLemma(node.name))}</code><div class="sub">${esc(firstLine(node.statement || node.lean, 160))}</div></td>
      <td data-label="Status">${PLAN_STATUS[node.status] || esc(node.status)}${node.idea ? `<div class="sub">${esc(node.idea)}</div>` : ""}</td>
      <td data-label="Uses">${node.uses.map(used => esc(shortLemma(used))).join(", ")}</td></tr>`).join("")}</table></div>`;
  host.querySelector(".plan-detail").innerHTML = planDetail(plan);
  // The graph is drawn when first shown, since it needs a visible box.
  let drawn = false;
  const show = async view => {
    for (const button of host.querySelectorAll(":scope > div > .seg > [data-plan-view]")) button.setAttribute("aria-pressed", button.dataset.planView === view);
    host.querySelector(":scope > [data-view-graph]").classList.toggle("hidden", view !== "graph");
    host.querySelector(":scope > [data-view-table]").classList.toggle("hidden", view !== "table");
    if (view === "graph" && !drawn) {
      drawn = true;
      await draw(host, plan);
    }
  };
  host.addEventListener("click", event => {
    const button = event.target.closest("[data-pick], [data-run-plan], [data-plan-view]");
    if (!button || button.closest("[data-plan]") !== host) return;
    if (button.dataset.planView) {
      try { localStorage.setItem("aiprover-plan-view", button.dataset.planView); } catch {}
      return show(button.dataset.planView);
    }
    if (button.dataset.pick) return host.pick?.(button.dataset.pick);
    // A result's lemmas open below its description, as a plan of their own.
    const nested = button.parentElement.nextElementSibling;
    if (nested.dataset.loaded) return;
    nested.dataset.plan = `run:${button.dataset.runPlan}`;
    mountPlan(nested, nested.dataset.plan);
  });
  let view = "graph";
  try { view = localStorage.getItem("aiprover-plan-view") === "table" ? "table" : "graph"; } catch {}
  await show(view);
}
