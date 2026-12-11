import { api } from "./api.js";

const $ = (id) => document.getElementById(id);
const EVALUATION_LABELS = ["same", "paraphrase", "opposing", "unrelated"];
const state = {
  investigationId: null,
  overview: null,
  landingCy: null,
  appCy: null,
  communityData: null,
  busy: false,
};

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
}[char]));

function safeExternalUrl(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function externalLink(value, label) {
  const href = safeExternalUrl(value);
  if (!href) return escapeHtml(label || value || "Unavailable");
  return `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label || href)}</a>`;
}

function setStatus(message = "", tone = "") {
  const status = $("app-status");
  status.textContent = message;
  if (tone) status.dataset.tone = tone;
  else delete status.dataset.tone;
}

async function perform(action, { success = null, refresh = false, errorTarget = null } = {}) {
  if (state.busy) return;
  state.busy = true;
  setStatus("WORKING…");
  setDisabled(true);
  try {
    await action();
    if (refresh && state.investigationId) await selectInvestigation(state.investigationId, false);
    if (success !== null) setStatus(success, success ? "success" : "");
  } catch (error) {
    const message = error.message || "The request could not be completed.";
    setStatus(message, "error");
    if (errorTarget && $(errorTarget)) $(errorTarget).textContent = `ERROR: ${message}`;
  } finally {
    state.busy = false;
    setDisabled(false);
  }
}

function setDisabled(disabled) {
  for (const id of [
    "collect-button", "add-url-button", "add-url-list-button", "export-button", "demo-button",
    "new-investigation-toggle", "refresh-communities", "embed-claims-button",
    "run-temporal-analysis", "run-coordination-button", "run-evaluation",
  ]) {
    const element = $(id);
    if (element) element.disabled = disabled || (!state.investigationId && ["collect-button", "add-url-button", "add-url-list-button", "export-button"].includes(id));
  }
  $("create-form").querySelectorAll("button").forEach((button) => { button.disabled = disabled; });
}

function isAppRoute() {
  return window.location.hash.startsWith("#/app");
}

function renderRoute() {
  const appRoute = isAppRoute();
  $("landing-view").hidden = appRoute;
  $("app-view").hidden = !appRoute;
  document.body.classList.toggle("in-app", appRoute);
  if (appRoute) {
    loadInvestigations().catch((error) => setStatus(error.message, "error"));
  } else {
    loadLandingGraph().catch(() => {
      $("landing-data-label").textContent = "RECORDS UNAVAILABLE";
      $("landing-empty").hidden = false;
    }, { errorTarget: "community-results" });
  }
  window.scrollTo({ top: 0, behavior: "instant" });
}

async function loadInvestigations() {
  const investigations = await api.investigations();
  const select = $("investigation-select");
  const remembered = localStorage.getItem("vyron.currentInvestigation");
  const candidate = investigations.find((item) => String(item.id) === String(state.investigationId || remembered))
    || investigations[0];
  select.innerHTML = "";
  if (!investigations.length) {
    select.add(new Option("NO INVESTIGATIONS", ""));
    state.investigationId = null;
    updateActionAvailability();
    renderOverview(null);
    return;
  }
  for (const item of investigations) {
    const option = new Option(
      `${item.title || item.query}${item.status ? ` · ${item.status.toUpperCase()}` : ""}`,
      String(item.id),
    );
    select.add(option);
  }
  state.investigationId = candidate ? candidate.id : investigations[0].id;
  select.value = String(state.investigationId);
  localStorage.setItem("vyron.currentInvestigation", String(state.investigationId));
  await selectInvestigation(state.investigationId, false);
}

async function selectInvestigation(id, showStatus = true) {
  if (!id) return;
  const overview = await api.investigation(id);
  state.investigationId = Number(id);
  state.overview = overview;
  localStorage.setItem("vyron.currentInvestigation", String(id));
  $("investigation-select").value = String(id);
  renderOverview(overview);
  updateActionAvailability();
  try {
    const semantic = await api.semanticStatus();
    $("claim-comparison-result").innerHTML =
      `<strong>AI MODEL STATUS</strong><br>` +
      `${escapeHtml(semantic.available ? "AVAILABLE" : "UNAVAILABLE")} — ` +
      `${escapeHtml(semantic.model)}<br>` +
      (semantic.available
        ? "384-dimensional pretrained embeddings are available."
        : `TF-IDF fallback remains available. ${escapeHtml(semantic.error || "")}`);
  } catch (error) {
    $("claim-comparison-result").textContent = `MODEL STATUS UNAVAILABLE: ${error.message}`;
  }
  if (showStatus) setStatus("INVESTIGATION LOADED", "success");
}

function updateActionAvailability() {
  const hasCase = Boolean(state.investigationId);
  for (const id of [
    "collect-button", "add-url-button", "add-url-list-button", "export-button", "refresh-communities",
    "embed-claims-button", "run-temporal-analysis", "run-coordination-button",
  ]) $(id).disabled = !hasCase;
}

function renderOverview(data) {
  if (!data) {
    $("case-id").textContent = "NO CASE SELECTED";
    $("workspace-title").textContent = "Investigation workspace.";
    $("investigation-topic").textContent = "Create or select an investigation to begin.";
    $("synthetic-badge").hidden = true;
    setMetrics({ articles: 0, claims: 0, websites: 0, entities: 0, findings: 0 });
    renderGraph("app", { nodes: [], edges: [] });
    renderFindings([]);
    renderEvidence([]);
    renderTimeline([]);
    renderCommunities({ nodes: [], edges: [], communities: [] });
    clearTemporal();
    populateClaimSelectors([]);
    $("community-results").textContent = "Community members will appear here.";
    $("graph-count-label").textContent = "NO RECORDS";
    $("app-graph-empty").hidden = false;
    return;
  }

  const investigation = data.investigation || {};
  const articles = Array.isArray(data.articles) ? data.articles : [];
  const nodes = Array.isArray(data.nodes) ? data.nodes : [];
  const edges = Array.isArray(data.edges) ? data.edges : [];
  const findings = Array.isArray(data.findings) ? data.findings : [];
  const savedClaims = Array.isArray(data.claims) ? data.claims : [];
  const claims = nodes.filter((node) => node.type === "claim");
  const websites = nodes.filter((node) => node.type === "website");
  const entities = nodes.filter((node) => node.type === "entity");
  const synthetic = articles.some((article) => Number(article.synthetic) === 1);

  $("case-id").textContent = `CASE ${investigation.id ?? state.investigationId}`;
  $("workspace-title").textContent = investigation.title || investigation.query || "Investigation workspace.";
  $("investigation-topic").textContent = investigation.query || "Topic not recorded.";
  $("graph-case-label").textContent = (investigation.title || investigation.query || "INVESTIGATION GRAPH").toUpperCase();
  $("synthetic-badge").hidden = !synthetic;
  setMetrics({
    articles: articles.length,
    claims: claims.length,
    websites: websites.length,
    entities: entities.length,
    findings: findings.length,
  }, { errorTarget: "claim-comparison-result" });
  $("graph-count-label").textContent = `${nodes.length} NODES / ${edges.length} EDGES`;
  $("app-graph-empty").hidden = nodes.length > 0;
  renderGraph("app", { nodes, edges });
  renderCommunities({ nodes, edges, communities: data.communities || [] });
  populateClaimSelectors(savedClaims);
  clearTemporal();
  renderFindings(findings);
  renderEvidence(articles, data.article_records || [], data.social_posts || []);
  renderTimeline(articles, data.article_records || [], data.social_posts || []);
}

function setMetrics(metrics) {
  for (const [key, value] of Object.entries(metrics)) {
    $(`metric-${key}`).textContent = String(value);
  }
}

function renderGraph(target, graph) {
  const isLanding = target === "landing";
  const container = $(isLanding ? "landing-graph" : "app-graph");
  const old = isLanding ? state.landingCy : state.appCy;
  if (old) old.destroy();
  if (!window.cytoscape) {
    if (isLanding) $("landing-data-label").textContent = "GRAPH LIBRARY UNAVAILABLE";
    else setStatus("The graph library did not load. Check your internet connection and reload.", "error");
    return;
  }
  const nodes = (graph.nodes || []).map((node) => ({ data: { ...node } }));
  const validIds = new Set(nodes.map((element) => element.data.id));
  const edges = (graph.edges || [])
    .filter((edge) => validIds.has(edge.source) && validIds.has(edge.target))
    .map((edge) => ({ data: { ...edge } }));

  const cy = window.cytoscape({
    container,
    elements: [...nodes, ...edges],
    minZoom: .25,
    maxZoom: 3,
    wheelSensitivity: .18,
    layout: {
      name: "cose",
      animate: false,
      nodeRepulsion: 6500,
      idealEdgeLength: 100,
      padding: 34,
    },
    style: [
      { selector: "node", style: {
        label: "",
        "font-family": "IBM Plex Mono, monospace",
        "font-size": 9,
        color: "#101010",
        "text-wrap": "ellipsis",
        "text-max-width": 115,
        "text-valign": "bottom",
        "text-margin-y": 8,
        "background-color": "#fffefa",
        "border-color": "#101010",
        "border-width": 1.5,
        width: 23,
        height: 23,
      } },
      { selector: 'node[type="website"]', style: {
        shape: "rectangle",
        "background-color": "#101010",
        "border-color": "#101010",
        width: 25,
        height: 25,
        color: "#101010",
        label: "data(label)",
      } },
      { selector: 'node[type="article"]', style: {
        shape: "ellipse",
        "background-color": "#fffefa",
      } },
      { selector: 'node[type="claim"]', style: {
        shape: "diamond",
        "background-color": "#e30613",
        "border-color": "#e30613",
        color: "#9b0009",
      } },
      { selector: 'node[type="entity"]', style: {
        shape: "ellipse",
        "background-color": "#aaa69c",
        "border-color": "#77736b",
      } },
      { selector: 'node[type="reference"]', style: {
        shape: "hexagon",
        "background-color": "#e8e4da",
      } },
      { selector: 'node[type="author"]', style: {
        shape: "round-rectangle",
        "background-color": "#c5a45a",
      } },
      { selector: 'node[type="account"]', style: {
        shape: "rectangle",
        "background-color": "#4d7c78",
      } },
      { selector: 'node[type="social_post"]', style: {
        shape: "vee",
        "background-color": "#7d5a8c",
      } },
      { selector: 'node[synthetic]', style: {
        "border-style": "dashed",
        "border-color": "#e30613",
      } },
      { selector: "edge", style: {
        width: 1.4,
        "line-color": "#171715",
        "target-arrow-shape": "triangle",
        "target-arrow-color": "#171715",
        "curve-style": "bezier",
        opacity: .8,
      } },
      { selector: "edge[inferred]", style: {
        "line-style": "dashed",
        "line-color": "#e30613",
        width: 2,
      } },
      { selector: ".dimmed", style: { opacity: .12 } },
      { selector: ".focused", style: { opacity: 1, "border-width": 3, "border-color": "#e30613" } },
      { selector: "node.focused", style: { label: "data(label)" } },
      { selector: "edge.focused", style: { width: 3, opacity: 1 } },
    ],
  }, { errorTarget: "claim-comparison-result" });
  cy.on("tap", "node", (event) => selectGraphItem(cy, event.target, target));
  cy.on("tap", "edge", (event) => selectGraphItem(cy, event.target, target));
  cy.on("tap", (event) => {
    if (event.target === cy) {
      cy.elements().removeClass("dimmed focused");
      if (!isLanding) showDefaultDetail();
    }
  }, { errorTarget: "temporal-results" });

  if (isLanding) {
    state.landingCy = cy;
    $("landing-empty").hidden = nodes.length > 0;
  } else {
    state.appCy = cy;
    applyGraphFilter();
    showDefaultDetail();
  }
}

function selectGraphItem(cy, item, target) {
  cy.elements().addClass("dimmed").removeClass("focused");
  const selected = item.isNode() ? item.closedNeighborhood() : item;
  selected.removeClass("dimmed").addClass("focused");
  if (item.isNode()) {
    const links = item.connectedEdges().map((edge) => edge.data());
    if (target === "landing") {
      $("landing-case-label").textContent = `SELECTED / ${String(item.data("type")).toUpperCase()}`;
    } else {
      renderNodeDetail(item.data(), links, cy);
    }
  } else {
    const data = item.data();
    if (target === "landing") {
      $("landing-case-label").textContent = `${String(data.type || "RELATIONSHIP").toUpperCase()} / EVIDENCE LINKED`;
    } else {
      renderEdgeDetail(data, cy);
    }
  }
}

function renderNodeDetail(node, edges, cy) {
  $("detail-kind").textContent = String(node.type || "RECORD").toUpperCase();
  $("detail-title").textContent = node.label || node.id || "Selected record";
  const recordId = node.article_id ? `ARTICLE ${node.article_id}` : node.claim_id ? `CLAIM ${node.claim_id}` : `NODE ${node.id || "UNKNOWN"}`;
  const relationships = edges.length
    ? edges.map((edge) => {
      const source = cy.getElementById(edge.source).data("label") || edge.source;
      const destination = cy.getElementById(edge.target).data("label") || edge.target;
      return `<div class="detail-edge"><strong>${escapeHtml(edge.type || "RELATIONSHIP")}</strong><p>${escapeHtml(source)} → ${escapeHtml(destination)}</p><p><strong>RECORD</strong> ${escapeHtml(recordId)}</p><p>${escapeHtml(edge.method || "Method not recorded")}</p>${edge.url ? `<p>${externalLink(edge.url, "OPEN SOURCE ↗")}</p>` : ""}${edge.synthetic ? '<span class="synthetic-label">SYNTHETIC RECORD</span>' : ""}</div>`;
    }).join("")
    : "<p>No connected evidence records are available for this item.</p>";
  $("detail-content").innerHTML = relationships;
}

function renderEdgeDetail(edge, cy) {
  const source = cy.getElementById(edge.source).data("label") || edge.source;
  const target = cy.getElementById(edge.target).data("label") || edge.target;
  $("detail-kind").textContent = edge.inferred ? "INFERRED" : "OBSERVED";
  $("detail-title").textContent = edge.type || "Relationship";
  $("detail-content").innerHTML = `
    <p><strong>RELATIONSHIP ID</strong><br>${escapeHtml(edge.id || "NOT RECORDED")}</p>
    <p><strong>CONNECTED RECORDS</strong><br>${escapeHtml(source)} → ${escapeHtml(target)}</p>
    <p><strong>EVIDENCE EXCERPT</strong><br>${escapeHtml(edge.excerpt || "No excerpt recorded.")}</p>
    <p><strong>METHOD</strong><br>${escapeHtml(edge.method || "Method not recorded")}</p>
    <p><strong>RELATIONSHIP</strong><br>${edge.inferred ? "Inferred from analysis" : "Observed in source record"}</p>
    ${edge.url ? `<p><strong>SOURCE</strong><br>${externalLink(edge.url, edge.url)}</p>` : ""}
    ${edge.synthetic ? '<span class="synthetic-label">SYNTHETIC RECORD</span>' : ""}
  `;
}

function showDefaultDetail() {
  $("detail-kind").textContent = "—";
  $("detail-title").textContent = "Select a graph item.";
  $("detail-content").innerHTML = "<p>Choose a node or relationship to view its record and supporting evidence.</p>";
}

function applyGraphFilter() {
  const cy = state.appCy;
  if (!cy) return;
  const filter = $("graph-filter").value;
  const shownTypes = {
    all: null,
    articles: new Set(["article", "website"]),
    claims: new Set(["claim", "article"]),
    entities: new Set(["entity", "article", "website"]),
    authors: new Set(["author", "account", "social_post", "article"]),
    communities: null,
  }[filter];
  cy.nodes().forEach((node) => {
    const visible = !shownTypes || shownTypes.has(node.data("type"));
    node.style("display", visible ? "element" : "none");
  }, { errorTarget: "evaluation-results" });
  cy.edges().forEach((edge) => {
    const sourceVisible = edge.source().style("display") !== "none";
    const targetVisible = edge.target().style("display") !== "none";
    edge.style("display", sourceVisible && targetVisible ? "element" : "none");
  });
  cy.fit(cy.elements(":visible"), 30);
}

function renderCommunities(graph) {
  state.communityData = graph;
  const select = $("community-select");
  const communities = Array.isArray(graph.communities) ? graph.communities : [];
  select.innerHTML = '<option value="">SELECT A COMMUNITY</option>';
  for (const community of communities) {
    select.add(new Option(
      `COMMUNITY ${community.community} · ${community.size} RECORDS`,
      String(community.community),
    ));
  }
  $("community-results").textContent = communities.length
    ? `${communities.length} structural communities detected. Select one to inspect members and internal relationships.`
    : "No graph communities are available yet.";

  const palette = ["#e30613", "#101010", "#77736b", "#c5a45a", "#4d7c78", "#7d5a8c"];
  if (state.appCy) {
    state.appCy.nodes().forEach((node) => {
      const community = Number(node.data("community") || 0);
      node.style("background-color", palette[community % palette.length]);
    });
  }
  inspectCommunity("");
}

function inspectCommunity(communityId) {
  const graph = state.communityData;
  const community = (graph?.communities || []).find(
    (item) => String(item.community) === String(communityId),
  );
  if (!community) {
    if (state.appCy) state.appCy.elements().removeClass("dimmed focused");
    if (communityId) $("community-results").textContent = "The selected community is no longer available.";
    return;
  }
  const members = new Set(community.members);
  const nodeById = new Map((graph.nodes || []).map((node) => [node.id, node]));
  const internalEdges = (graph.edges || []).filter(
    (edge) => members.has(edge.source) && members.has(edge.target),
  );
  const memberList = community.members.slice(0, 40).map((id) => {
    const node = nodeById.get(id);
    if (!node) return "";
    return `<li><strong>${escapeHtml(String(node.type || "record").toUpperCase())}</strong> ${escapeHtml(node.label || id)}${node.synthetic ? ' <span class="synthetic-label">DEMO DATA</span>' : ""}</li>`;
  }).join("");
  const relationshipTypes = [...new Set(internalEdges.map((edge) => edge.type))];
  $("community-results").innerHTML =
    `<p><strong>COMMUNITY ${community.community}</strong> / ${community.size} nodes / ${internalEdges.length} internal relationships</p>` +
    `<p><strong>RELATIONSHIPS</strong> ${escapeHtml(relationshipTypes.join(", ") || "No internal edges")}</p>` +
    `<ul>${memberList}</ul>` +
    `<p class="caution-note">A community is a structural graph cluster, not proof of coordination or wrongdoing.</p>`;
  if (state.appCy) {
    state.appCy.elements().addClass("dimmed").removeClass("focused");
    for (const member of members) {
      state.appCy.getElementById(member).removeClass("dimmed").addClass("focused");
    }
    for (const edge of internalEdges) {
      state.appCy.getElementById(edge.id).removeClass("dimmed").addClass("focused");
    }
    if (members.size) {
      state.appCy.fit(state.appCy.nodes().filter((node) => members.has(node.id())), 40);
    }
  }
}

function clearTemporal() {
  $("temporal-results").textContent = state.investigationId
    ? "Run the 1,000-shuffle test to compare observed linked-article clustering with randomized timestamp assignments."
    : "Select an investigation before running temporal analysis.";
  const canvas = $("temporal-chart");
  const context = canvas?.getContext("2d");
  if (canvas && context) context.clearRect(0, 0, canvas.width, canvas.height);
}

function renderTemporal(model) {
  if (!model) {
    clearTemporal();
    return;
  }
  $("temporal-results").innerHTML =
    `<p><strong>Observed clustering:</strong> ${model.observed_clustering}</p>` +
    `<p><strong>Randomizations:</strong> ${model.randomizations}</p>` +
    `<p><strong>Empirical p-value:</strong> ${model.empirical_p_value}</p>` +
    `<p><strong>Observed percentile:</strong> ${model.observed_percentile}%</p>` +
    `<p><strong>Linked article pairs / dated articles:</strong> ${model.related_article_pairs} / ${model.dated_articles}</p>` +
    `<p><strong>Null hypothesis:</strong> ${escapeHtml(model.null_hypothesis)}</p>` +
    `<p><strong>Method:</strong> ${escapeHtml(model.randomization)}</p>` +
    `<p><strong>Limitations and alternatives:</strong> ${escapeHtml(model.limitations)}</p>`;
  const canvas = $("temporal-chart");
  const context = canvas?.getContext("2d");
  if (!canvas || !context) return;
  const values = Array.isArray(model.null_distribution) ? model.null_distribution : [];
  context.clearRect(0, 0, canvas.width, canvas.height);
  if (!values.length) return;
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const range = maximum - minimum || 1;
  const binCount = 20;
  const bins = Array(binCount).fill(0);
  for (const value of values) {
    const bin = Math.min(binCount - 1, Math.floor(((value - minimum) / range) * binCount));
    bins[bin] += 1;
  }
  const chartLeft = 34;
  const chartRight = canvas.width - 16;
  const chartTop = 16;
  const chartBottom = canvas.height - 34;
  const binWidth = (chartRight - chartLeft) / binCount;
  const largest = Math.max(...bins, 1);
  context.fillStyle = "#77736b";
  bins.forEach((count, index) => {
    const barHeight = (count / largest) * (chartBottom - chartTop);
    context.fillRect(
      chartLeft + index * binWidth + 1,
      chartBottom - barHeight,
      Math.max(1, binWidth - 2),
      barHeight,
    );
  });
  context.strokeStyle = "#101010";
  context.beginPath();
  context.moveTo(chartLeft, chartBottom);
  context.lineTo(chartRight, chartBottom);
  context.stroke();
  const observedX = chartLeft + Math.max(0, Math.min(1, (model.observed_clustering - minimum) / range)) * (chartRight - chartLeft);
  context.strokeStyle = "#e30613";
  context.lineWidth = 2;
  context.beginPath();
  context.moveTo(observedX, chartTop);
  context.lineTo(observedX, chartBottom);
  context.stroke();
  context.lineWidth = 1;
  context.fillStyle = "#101010";
  context.font = "11px IBM Plex Mono, monospace";
  context.fillText(`NULL DISTRIBUTION · OBSERVED ${model.observed_clustering}`, chartLeft, canvas.height - 8);
}

function renderEvaluation(result) {
  const tfidf = result.tfidf_baseline;
  const semantic = result.sentence_transformer;
  const semanticMetrics = semantic.metrics;
  const rows = [
    ["TF-IDF baseline", tfidf],
    ["Sentence Transformer", semanticMetrics],
  ].map(([label, metrics]) => metrics
    ? `<tr><th>${escapeHtml(label)}</th><td>${metrics.accuracy.toFixed(3)}</td><td>${metrics.precision_macro.toFixed(3)}</td><td>${metrics.recall_macro.toFixed(3)}</td><td>${metrics.f1_macro.toFixed(3)}</td></tr>`
    : `<tr><th>${escapeHtml(label)}</th><td colspan="4">Unavailable: ${escapeHtml(semantic.status || "model unavailable")}</td></tr>`
  ).join("");
  const classRows = EVALUATION_LABELS.map((label) => {
    const metric = tfidf.classification_report[label];
    return `<tr><th>${escapeHtml(label)}</th><td>${metric.precision.toFixed(3)}</td><td>${metric.recall.toFixed(3)}</td><td>${metric["f1-score"].toFixed(3)}</td></tr>`;
  }).join("");
  const matrix = tfidf.confusion_matrix;
  const matrixHeader = EVALUATION_LABELS.map((label) => `<th>${escapeHtml(label)}</th>`).join("");
  const matrixRows = matrix.map((row, index) =>
    `<tr><th>${escapeHtml(EVALUATION_LABELS[index])}</th>${row.map((count) => `<td>${count}</td>`).join("")}</tr>`
  ).join("");
  $("evaluation-results").innerHTML =
    `<p>Pairs: ${result.pair_count} total; ${result.split_counts.train} train / ${result.split_counts.dev} development / ${result.split_counts.test} held-out test.</p>` +
    `<table><thead><tr><th>Model</th><th>Accuracy</th><th>Macro precision</th><th>Macro recall</th><th>Macro-F1</th></tr></thead><tbody>${rows}</tbody></table>` +
    `<h3>Held-out per-class metrics (TF-IDF baseline)</h3>` +
    `<table><thead><tr><th>Label</th><th>Precision</th><th>Recall</th><th>F1</th></tr></thead><tbody>${classRows}</tbody></table>` +
    `<h3>TF-IDF confusion matrix / ground truth by row</h3>` +
    `<table><thead><tr><th>Actual \\ Predicted</th>${matrixHeader}</tr></thead><tbody>${matrixRows}</tbody></table>` +
    `<p><strong>Limitations:</strong> ${escapeHtml(result.limitations)}</p>`;
}

function findingMethod(finding) {
  const type = String(finding.type || finding.finding_type || "").toLowerCase();
  if (type.includes("repeated")) return "TF-IDF cosine similarity; word-overlap threshold 0.45.";
  if (type.includes("shared")) return "Exact shared external links found in article records.";
  if (type.includes("temporal")) return "Three or more publication timestamps within one hour.";
  return finding.method || "Rule-based analysis of stored investigation records.";
}

function renderFindings(findings) {
  $("finding-count").textContent = `${findings.length} ${findings.length === 1 ? "RECORD" : "RECORDS"}`;
  if (!findings.length) {
    $("findings-list").innerHTML = '<div class="empty-row mono">NO FINDINGS FOR THIS INVESTIGATION</div>';
    return;
  }
  $("findings-list").innerHTML = findings.map((finding) => {
    const explanation = String(finding.explanation || "");
    const isInterpretation = explanation.includes("model_interpretation");
    const classification = isInterpretation ? "AI-GENERATED INTERPRETATION" : "DIRECTLY OBSERVED / DERIVED SIGNAL";
    const evidenceStatus = explanation.includes("Evidence status: supported")
      ? "SOURCE-SUPPORTED"
      : "UNSUPPORTED OR WEAKLY SUPPORTED";
    const urls = Array.isArray(finding.urls) ? finding.urls : [];
    const sourceLinks = urls.map((url) => {
      let label = url;
      try { label = new URL(url).hostname; } catch { /* preserve malformed URL as plain text */ }
      return externalLink(url, label);
    });
    const opposing = String(finding.type || finding.finding_type || "").toLowerCase().includes("oppos");
    const evidence = opposing
      ? `<div class="finding-evidence"><strong>SUPPORTING CLAIM</strong><p>${escapeHtml(finding.detail || "Claim A")}</p>${sourceLinks[0] || "<span>No source URL returned.</span>"}</div><div class="finding-evidence"><strong>COUNTER-EVIDENCE / OPPOSING CLAIM</strong><p>Review the paired claim and its source; this is not an adjudication.</p>${sourceLinks[1] || "<span>No counter-source URL returned.</span>"}</div>`
      : `<div class="finding-evidence"><strong>SUPPORTING SOURCE URLS</strong>${urls.length
        ? sourceLinks.join("")
        : "<span>No source URLs returned.</span>"}</div>`;
    return `<article class="finding-card">
      <div class="finding-type">${escapeHtml(classification)}<br>${escapeHtml(finding.type || finding.finding_type || "Finding")}<br>${escapeHtml(evidenceStatus)}</div>
      <div>
        <h3>${escapeHtml(finding.detail || finding.description || "Finding details unavailable.")}</h3>
        <p><strong>METHOD</strong> ${escapeHtml(findingMethod(finding))}</p>
        <p><strong>LIMITATIONS</strong> ${escapeHtml(finding.limits || finding.limitations || "Review the source context; this signal is not proof of intent or truth.")}</p>
        <p><strong>ALTERNATIVE EXPLANATIONS</strong> Breaking news, shared public sources, wire-service distribution, or official announcements may explain the pattern.</p>
      </div>
      ${evidence}
    </article>`;
  }).join("");
}

function parseMetadata(articleRecord) {
  try {
    return JSON.parse(articleRecord?.metadata || "{}");
  } catch {
    return {};
  }
}

function formatDate(value) {
  if (!value) return "DATE NOT AVAILABLE";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return escapeHtml(value);
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: value.includes("T") ? "short" : undefined,
  }).format(date);
}

function renderEvidence(articles, articleRecords = [], socialPosts = []) {
  const recordsByUrl = new Map(articleRecords.map((record) => [record.canonical_url, record]));
  const sorted = [...articles].sort((a, b) => {
    const dateA = new Date(a.published || a.collected || 0).valueOf();
    const dateB = new Date(b.published || b.collected || 0).valueOf();
    return dateA - dateB;
  });
  $("evidence-count").textContent = `${sorted.length} ${sorted.length === 1 ? "RECORD" : "RECORDS"}`;
  if (!sorted.length) {
    $("evidence-list").innerHTML = '<div class="empty-row mono">COLLECTED SOURCE RECORDS WILL APPEAR HERE</div>';
    renderSocialPosts(socialPosts);
    return;
  }
  $("evidence-list").innerHTML = sorted.map((article, index) => {
    const record = recordsByUrl.get(article.url);
    const metadata = parseMetadata(record);
    const domain = (() => {
      try { return new URL(article.url).hostname; } catch { return article.url; }
    })();
    const links = Array.isArray(article.links) ? article.links : [];
    const synthetic = Number(article.synthetic) === 1;
    return `<details class="evidence-card" ${index === 0 ? "open" : ""}>
      <summary>
        <span class="evidence-title">${escapeHtml(article.title || "Untitled public article")}${synthetic ? ' <span class="synthetic-label">SYNTHETIC</span>' : ' <span class="synthetic-label">PUBLIC SOURCE RECORD</span>'}</span>
        <span class="evidence-date">${escapeHtml(formatDate(article.published))} / PUBLISHED</span>
        <span class="evidence-domain">${escapeHtml(domain)}</span>
      </summary>
      <div class="evidence-body">
        <p>${escapeHtml(article.text || "No article text was stored.")}</p>
        <div class="evidence-meta">
          <div><strong>ORIGINAL SOURCE URL</strong>${externalLink(metadata.original_url || article.url, metadata.original_url || article.url)}</div>
          <div><strong>PUBLISHER</strong>${escapeHtml(metadata.publisher || domain)}</div>
          ${metadata.author ? `<div><strong>BYLINE</strong>${escapeHtml(metadata.author)}</div>` : ""}
          <div><strong>PUBLISHED</strong>${escapeHtml(formatDate(article.published))}</div>
          <div><strong>COLLECTED</strong>${escapeHtml(formatDate(article.collected))}</div>
          <div><strong>CONTENT HASH</strong>${escapeHtml(record?.content_hash || article.hash || "NOT RECORDED")}</div>
          ${links.length ? `<div><strong>REFERENCED LINKS</strong>${links.map((url) => `<span>${externalLink(url)}</span>`).join("<br>")}</div>` : ""}
        </div>
      </div>
    </details>`;
  }).join("");
  renderSocialPosts(socialPosts);
}

function renderSocialPosts(posts) {
  const container = $("social-post-list");
  if (!posts.length) {
    container.innerHTML = '<div class="empty-row mono">NO SOCIAL POSTS IN THIS INVESTIGATION</div>';
    return;
  }
  container.innerHTML = posts.map((post) => `
    <article class="finding-card">
      <div class="finding-type">${Number(post.synthetic) === 1 ? "DEMO DATA / SYNTHETIC POST" : "PUBLIC SOCIAL POST"}</div>
      <div>
        <h3>${escapeHtml(post.text)}</h3>
        <p><strong>AUTHOR</strong> ${escapeHtml(post.author_name)} / <strong>ACCOUNT</strong> ${escapeHtml(post.account_name)}</p>
        <p><strong>PUBLISHED</strong> ${escapeHtml(formatDate(post.published_at))}</p>
        <p><strong>PROVENANCE</strong> ${escapeHtml(post.provenance)}</p>
        ${post.evidence_id ? `<p><strong>EVIDENCE RECORD</strong> ${externalLink(`/api/evidence/${encodeURIComponent(post.evidence_id)}`, "OPEN EVIDENCE")}</p>` : ""}
      </div>
      <div class="finding-evidence"><strong>REFERENCED ARTICLE</strong>${post.canonical_url ? externalLink(post.canonical_url) : "<span>No linked article.</span>"}</div>
    </article>
  `).join("");
}

function renderTimeline(articles, articleRecords = [], socialPosts = []) {
  const list = $("timeline-list");
  if (!articles.length && !socialPosts.length) {
    list.innerHTML = '<li class="empty-row mono">PUBLISHED ARTICLES WILL APPEAR HERE</li>';
    return;
  }
  const recordsByUrl = new Map(articleRecords.map((record) => [record.canonical_url, record]));
  const items = [
    ...articles.map((article) => ({ kind: "article", record: article })),
    ...socialPosts.map((post) => ({ kind: "social_post", record: post })),
  ];
  const ordered = items.sort((a, b) => {
    const left = new Date(a.record.published || a.record.published_at || a.record.collected || 0).valueOf();
    const right = new Date(b.record.published || b.record.published_at || b.record.collected || 0).valueOf();
    return left - right;
  });
  list.innerHTML = ordered.map(({ kind, record }) => {
    if (kind === "social_post") {
      return `<li class="timeline-item">
        <time>${escapeHtml(formatDate(record.published_at))}</time>
        <div><strong>${escapeHtml(record.text)}</strong>
          <p>${escapeHtml(record.author_name)} / ${escapeHtml(record.account_name)}</p>
          ${Number(record.synthetic) === 1 ? '<span class="synthetic-label">DEMO DATA</span>' : ""}
        </div>
      </li>`;
    }
    const metadata = parseMetadata(recordsByUrl.get(record.url));
    const date = formatDate(record.published);
    return `<li class="timeline-item">
      <time>${escapeHtml(date)}</time>
      <div><strong>${externalLink(record.url, record.title || "Untitled public article")}</strong>
        <p>${escapeHtml(metadata.author ? `By ${metadata.author} / ` : "")}${escapeHtml(metadata.publisher || record.url)}</p>
        ${Number(record.synthetic) === 1 ? '<span class="synthetic-label">DEMO DATA</span>' : ""}
      </div>
    </li>`;
  }).join("");
}

function populateClaimSelectors(claims) {
  for (const id of ["stored-claim-left", "stored-claim-right"]) {
    const select = $(id);
    select.innerHTML = "";
    select.add(new Option("SELECT A SAVED CLAIM", ""));
    for (const claim of claims) {
      select.add(new Option(
        `${claim.claim_text.slice(0, 130)}${claim.claim_text.length > 130 ? "…" : ""}`,
        claim.id,
      ));
    }
  }
}

function renderClaimComparison(result) {
  const semantic = result.semantic_similarity === null
    ? "UNAVAILABLE"
    : result.semantic_similarity;
  const tfidf = result.tfidf_similarity === null
    ? "UNAVAILABLE"
    : result.tfidf_similarity;
  $("claim-comparison-result").innerHTML =
    `<strong>${escapeHtml(String(result.relation || "undetermined").toUpperCase())}</strong><br>` +
    `SEMANTIC COSINE: ${escapeHtml(semantic)} / TF-IDF COSINE: ${escapeHtml(tfidf)}<br>` +
    `${result.opposition_markers ? "OPPOSITION CUES FOUND" : "NO SIMPLE OPPOSITION CUE FOUND"} / ` +
    `${result.model_available ? "PRETRAINED MODEL USED" : "MODEL UNAVAILABLE; SEMANTIC SCORE NOT INFERRED"}` +
    `<p>Similarity is not proof of agreement, truth, or misinformation.</p>`;
}

async function loadLandingGraph() {
  const investigations = await api.investigations();
  if (!investigations.length) {
    $("landing-case-label").textContent = "LATEST INVESTIGATION";
    $("landing-data-label").textContent = "NO STORED RECORDS";
    $("landing-empty").hidden = false;
    renderGraph("landing", { nodes: [], edges: [] });
    return;
  }
  const latest = investigations[0];
  const data = await api.investigation(latest.id);
  const articleCount = Array.isArray(data.articles) ? data.articles.length : 0;
  const nodeCount = Array.isArray(data.nodes) ? data.nodes.length : 0;
  $("landing-case-label").textContent = latest.title || latest.query || "LATEST INVESTIGATION";
  $("landing-data-label").textContent = `${articleCount} ARTICLES / ${nodeCount} NETWORK RECORDS`;
  renderGraph("landing", data);
}

async function refreshAll() {
  if (state.investigationId) await selectInvestigation(state.investigationId, false);
  await loadLandingGraph();
}

function wireControls() {
  window.addEventListener("hashchange", () => {
    if (window.location.hash.startsWith("#/")) renderRoute();
  });
  $("investigation-select").addEventListener("change", (event) => {
    perform(() => selectInvestigation(event.target.value), {});
  });

  $("new-investigation-toggle").addEventListener("click", () => {
    const panel = $("create-panel");
    panel.hidden = !panel.hidden;
    $("new-investigation-toggle").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) {
      panel.scrollIntoView({ behavior: "smooth", block: "start" });
      $("new-query").focus({ preventScroll: true });
    }
  });
  $("close-create").addEventListener("click", () => {
    $("create-panel").hidden = true;
    $("new-investigation-toggle").setAttribute("aria-expanded", "false");
  });
  $("create-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!event.currentTarget.reportValidity()) return;
    const formData = new FormData(event.currentTarget);
    const details = Object.fromEntries(formData.entries());
    for (const key of Object.keys(details)) {
      if (typeof details[key] === "string" && !details[key].trim()) details[key] = null;
    }
    perform(async () => {
      const created = await api.createInvestigation(details);
      state.investigationId = created.id;
      $("create-panel").hidden = true;
      event.currentTarget.reset();
      await loadInvestigations();
      if (details.seed_url) {
        await api.ingestUrl(state.investigationId, details.seed_url);
        await selectInvestigation(state.investigationId, false);
      }
    }, { success: details.seed_url ? "INVESTIGATION CREATED / STARTING URL ADDED" : "INVESTIGATION CREATED" });
  });

  $("demo-button").addEventListener("click", () => perform(async () => {
    const demo = await api.syntheticDemo();
    state.investigationId = demo.id;
    await loadInvestigations();
  }, { success: "SYNTHETIC DEMO LOADED" }));

  $("collect-button").addEventListener("click", () => perform(async () => {
    setStatus("COLLECTING GDELT, RSS AND SAVED SOURCES…");
    const result = await api.collect(state.investigationId);
    await selectInvestigation(state.investigationId, false);
    const errors = Array.isArray(result.errors) ? result.errors : [];
    const gdelt = result.source_results?.gdelt || {};
    const rss = result.source_results?.rss || {};
    const message =
      `${Number(result.saved || 0)} ARTICLES SAVED / ${Number(result.duplicates || 0)} DUPLICATES` +
      ` / GDELT ${Number(gdelt.saved || 0)} SAVED` +
      ` / RSS ${Number(rss.saved || 0)} SAVED`;
    setStatus(
      errors.length ? `${message} / ${errors.length} SOURCE ISSUE${errors.length === 1 ? "" : "S"}` : message,
      result.status === "collection_failed" ? "error" : (result.status === "partial" ? "warning" : "success")
    );
  }));

  $("add-url-button").addEventListener("click", () => {
    const input = $("article-url");
    if (!input.reportValidity() || !input.value.trim()) {
      input.focus();
      return;
    }
    perform(async () => {
      const result = await api.ingestUrl(state.investigationId, input.value.trim());
      input.value = "";
      await selectInvestigation(state.investigationId, false);
      if (result?.duplicate) setStatus("THIS ARTICLE IS ALREADY IN THE INVESTIGATION", "success");
    }, { success: "PUBLIC ARTICLE ADDED" });
  });
  $("article-url").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      $("add-url-button").click();
    }
  });
  $("add-url-list-button").addEventListener("click", () => {
    const urls = $("article-url-list").value
      .split(/\r?\n/)
      .map((url) => url.trim())
      .filter(Boolean);
    if (!urls.length) {
      setStatus("ENTER AT LEAST ONE PUBLIC ARTICLE URL", "error");
      return;
    }
    perform(async () => {
      const result = await api.ingestUrls(state.investigationId, urls);
      $("article-url-list").value = "";
      await selectInvestigation(state.investigationId, false);
      setStatus(
        `${result.saved} ARTICLES SAVED / ${result.duplicates} DUPLICATES / ${result.errors.length} ERRORS`,
        result.errors.length ? "warning" : "success",
      );
    }, { errorTarget: "app-status" });
  });

  $("export-button").addEventListener("click", () => perform(async () => {
    const report = await api.exportReport(state.investigationId);
    const blob = new Blob([report], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `nexora-investigation-${state.investigationId}.md`;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }, { success: "REPORT EXPORTED" }));

  $("fit-graph").addEventListener("click", () => {
    if (state.appCy && state.appCy.elements().length) state.appCy.fit(state.appCy.elements(":visible"), 34);
  });
  $("zoom-in").addEventListener("click", () => {
    if (state.appCy) state.appCy.zoom({ level: state.appCy.zoom() * 1.2, renderedPosition: {
      x: state.appCy.width() / 2,
      y: state.appCy.height() / 2,
    } });
  });
  $("zoom-out").addEventListener("click", () => {
    if (state.appCy) state.appCy.zoom({ level: state.appCy.zoom() / 1.2, renderedPosition: {
      x: state.appCy.width() / 2,
      y: state.appCy.height() / 2,
    } });
  });
  $("graph-filter").addEventListener("change", applyGraphFilter);
  $("community-select").addEventListener("change", (event) => {
    inspectCommunity(event.currentTarget.value);
  });
  $("refresh-communities").addEventListener("click", () => {
    if (!state.investigationId) return;
    perform(async () => {
      const graph = await api.communities(state.investigationId);
      state.communityData = graph;
      state.overview.communities = graph.communities;
      state.overview.nodes = graph.nodes;
      state.overview.edges = graph.edges;
      $("graph-count-label").textContent = `${graph.nodes.length} NODES / ${graph.edges.length} EDGES`;
      renderGraph("app", graph);
      renderCommunities(graph);
    }, { success: "LOUVAIN COMMUNITY DETECTION COMPLETE" });
  });
  $("embed-claims-button").addEventListener("click", () => {
    if (!state.investigationId) return;
    $("claim-comparison-result").textContent = "GENERATING / RETRIEVING CLAIM EMBEDDINGS…";
    perform(async () => {
      const result = await api.generateClaimEmbeddings(state.investigationId);
      $("claim-comparison-result").textContent = result.available
        ? `${result.embeddings_generated} NEW EMBEDDINGS / ${result.embeddings_reused} REUSED / ${result.claims_processed} CLAIMS`
        : `EMBEDDINGS UNAVAILABLE: ${result.error || "Model not available"}`;
      setStatus(
        result.available ? "CLAIM EMBEDDINGS READY" : "CLAIM EMBEDDINGS UNAVAILABLE",
        result.available ? "success" : "error",
      );
    }, { errorTarget: "claim-comparison-result" });
  });
  $("compare-claims-button").addEventListener("click", () => {
    const savedLeft = $("stored-claim-left").value;
    const savedRight = $("stored-claim-right").value;
    const left = $("claim-left").value.trim();
    const right = $("claim-right").value.trim();
    const useSavedClaims = savedLeft && savedRight;
    if (!useSavedClaims && (!left || !right)) {
      $("claim-comparison-result").textContent = "SELECT TWO SAVED CLAIMS OR ENTER TWO CLAIMS";
      return;
    }
    $("claim-comparison-result").textContent = "COMPARING CLAIMS…";
    perform(async () => {
      const result = useSavedClaims
        ? await api.compareStoredClaims(state.investigationId, savedLeft, savedRight)
        : await api.compareClaims(left, right);
      renderClaimComparison(result);
    }, { success: "CLAIM COMPARISON COMPLETE", errorTarget: "claim-comparison-result" });
  });
  $("run-temporal-analysis").addEventListener("click", () => {
    if (!state.investigationId) return;
    $("temporal-results").textContent = "Running 1,000 reproducible timestamp shuffles…";
    perform(async () => {
      const result = await api.temporalNullModel(state.investigationId);
      renderTemporal(result);
    }, { success: "TEMPORAL ANALYSIS COMPLETE", errorTarget: "temporal-results" });
  });
  $("run-coordination-button").addEventListener("click", () => {
    if (!state.investigationId) return;
    $("coordination-results").textContent = "Analyzing repeated claims, shared entities and publication windows…";
    perform(async () => {
      const result = await api.coordinationIndicators(state.investigationId);
      const repeated = result.repeated_claims || [];
      const entities = result.shared_entities || [];
      const windows = result.publication_windows || [];
      $("coordination-results").innerHTML =
        `<p><strong>STATUS</strong> ${escapeHtml(result.status || "analyzed").toUpperCase()}</p>` +
        `<p><strong>DISCLAIMER</strong> ${escapeHtml(result.disclaimer)}</p>` +
        `<p><strong>Repeated claim signals:</strong> ${repeated.length}</p>` +
        `<p><strong>Shared entity signals:</strong> ${entities.length}</p>` +
        `<p><strong>Publication-window signals:</strong> ${windows.length}</p>` +
        (repeated.length
          ? repeated.slice(0, 8).map((item) =>
            `<article><strong>${escapeHtml(item.signal)}</strong><p>${escapeHtml(item.claim)}</p><p>${escapeHtml(item.source_urls.join(", "))}</p></article>`
          ).join("")
          : "<p>No repeated cross-source claims were detected.</p>");
    }, { success: "INVESTIGATIVE SIGNAL ANALYSIS COMPLETE", errorTarget: "coordination-results" });
  });
  $("run-evaluation").addEventListener("click", () => {
    $("evaluation-results").textContent = "Loading the separated train, development, and held-out test data; running evaluation…";
    perform(async () => {
      const result = await api.evaluationReport();
      renderEvaluation(result);
    }, { success: "EVALUATION COMPLETE", errorTarget: "evaluation-results" });
  });
  $("new-query").addEventListener("input", (event) => {
    event.currentTarget.setCustomValidity(event.currentTarget.value.trim().length < 3 ? "Enter at least 3 characters." : "");
  });
}

wireControls();
renderRoute();
