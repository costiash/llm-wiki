"""Client-side force-directed graph, gravity algorithms, theming, and drawers for `llm-wiki view`."""

from __future__ import annotations

JS = r"""
(() => {
  "use strict";

  const STORAGE_THEME = "llm-wiki-viewer-theme";
  const STORAGE_BG = "llm-wiki-viewer-bg";
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const compactMedia = window.matchMedia("(max-width: 63.999rem)");

  /* Concrete hex palettes for Canvas 2D (avoids light-dark() canvas parsing failure). */
  const THEMES = {
    paper: {
      scheme: "light",
      sheet: "#f8f9fc",
      sheetGlow: "#ffffff",
      sheetEdge: "#dde5f5",
      ink: "#141a33",
      inkSoft: "#434b72",
      accent: "#2438c9",
      edge: "#6a78a8",
      edgeIn: "#0f766e",
      edgeMutual: "#b45309",
      gap: "#a8231b",
      careMark: "#f2b21b",
      pattern: "rgba(67, 75, 114, 0.20)",
      patternMajor: "rgba(36, 56, 201, 0.14)",
      labelBg: "rgba(248, 249, 252, 0.88)",
    },
    vellum: {
      scheme: "light",
      sheet: "#faf6ee",
      sheetGlow: "#fffdf8",
      sheetEdge: "#e6dcc7",
      ink: "#1e1a14",
      inkSoft: "#52493b",
      accent: "#1d4ed8",
      edge: "#7d715c",
      edgeIn: "#0f766e",
      edgeMutual: "#a16207",
      gap: "#a6241c",
      careMark: "#d99b16",
      pattern: "rgba(82, 73, 59, 0.20)",
      patternMajor: "rgba(161, 98, 7, 0.14)",
      labelBg: "rgba(250, 246, 238, 0.90)",
    },
    midnight: {
      scheme: "dark",
      sheet: "#0c1021",
      sheetGlow: "#182348",
      sheetEdge: "#070a16",
      ink: "#eef1fb",
      inkSoft: "#a9b3d6",
      accent: "#94a7ff",
      edge: "#6e80bd",
      edgeIn: "#5eead4",
      edgeMutual: "#fbbf24",
      gap: "#ff9e92",
      careMark: "#f2b21b",
      pattern: "rgba(148, 167, 255, 0.18)",
      patternMajor: "rgba(148, 167, 255, 0.13)",
      labelBg: "rgba(12, 16, 33, 0.86)",
    },
    graphite: {
      scheme: "dark",
      sheet: "#111318",
      sheetGlow: "#1f2532",
      sheetEdge: "#0a0c10",
      ink: "#f1f3f8",
      inkSoft: "#adb5c7",
      accent: "#8aaeff",
      edge: "#7a859e",
      edgeIn: "#5eead4",
      edgeMutual: "#f5c156",
      gap: "#ff9e92",
      careMark: "#eab308",
      pattern: "rgba(173, 181, 199, 0.18)",
      patternMajor: "rgba(138, 174, 255, 0.12)",
      labelBg: "rgba(17, 19, 24, 0.88)",
    },
  };

  const ALGO_LABELS = {
    force: "Obsidian Force",
    cluster: "Cluster Gravity",
    radial: "Radial Hub",
    hierarchy: "Knowledge Layers",
    ring: "Chord Ring",
  };

  const LAYER_ORDER = {
    source: 0,
    entity: 1,
    methodology: 1,
    concept: 2,
    derived: 3,
    unresolved: 3,
  };

  const state = {
    data: null,
    selected: null,
    selectedKind: "page",
    focusNodeId: null,
    search: "",
    activeGroups: new Set(),
    live: true,
    fingerprint: "",
    theme: document.documentElement.dataset.theme || "paper",
    canvasBg: "dots",
    algorithm: "force",
    explorerOpen: !compactMedia.matches,
    rightDrawer: compactMedia.matches ? "none" : "reader",
    readerWide: false,
    simRunning: !reducedMotion.matches,
    simEnergy: 1.0,
    graphOpts: {
      showEdges: true,
      edgeStyle: "curved",
      focusHops: "1hop",
      edgeOpacity: 0.55,
      showArrow: false,
      showOrphans: true,
      hideUnresolved: false,
      alwaysLabels: false,
      centerStrength: 0.18,
      repelStrength: 18,
      linkStrength: 0.95,
      linkDistance: 250,
      nodeSizeMultiplier: 1.0,
      lineSizeMultiplier: 1.0,
    },
    nodes: [],
    nodeMap: new Map(),
    edges: [],
    mutualPairs: new Set(),
    neighbors: new Map(),
    targets: new Map(),
    camera: { x: 0, y: 0, scale: 1 },
    hoverNode: null,
    dragNode: null,
    panning: false,
    panStart: { x: 0, y: 0, camX: 0, camY: 0 },
    pointerMoved: false,
    switcherIndex: 0,
    switcherMatches: [],
  };

  const $ = (id) => document.getElementById(id);

  function palette() {
    return THEMES[state.theme] || THEMES.paper;
  }

  function announce(msg) {
    const el = $("live-status");
    if (el) el.textContent = msg;
  }

  function escapeHtml(text) {
    return String(text)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function safeHexColor(color) {
    return /^#[0-9a-fA-F]{6}$/.test(String(color || "")) ? color : "#4a90e2";
  }

  function pairKey(a, b) {
    return a < b ? `${a}\0${b}` : `${b}\0${a}`;
  }

  /* Slide-in / slide-out drawer coordination */
  function syncDrawerState() {
    document.body.dataset.explorer = state.explorerOpen ? "open" : "closed";
    document.body.dataset.right = state.rightDrawer;
    document.body.dataset.readerWide = String(state.readerWide);

    $("vault-sidebar").inert = !state.explorerOpen;
    $("graph-studio").inert = state.rightDrawer !== "studio";
    $("reader-drawer").inert = state.rightDrawer !== "reader";

    $("explorer-toggle").setAttribute("aria-expanded", String(state.explorerOpen));
    $("studio-toggle").setAttribute("aria-expanded", String(state.rightDrawer === "studio"));
    $("reader-toggle").setAttribute("aria-expanded", String(state.rightDrawer === "reader"));
    $("reader-expand").setAttribute("aria-pressed", String(state.readerWide));
    $("reader-expand").textContent = state.readerWide ? "Dock" : "Wide";

    const showBackdrop = compactMedia.matches && (state.explorerOpen || state.rightDrawer !== "none");
    $("drawer-backdrop").hidden = !showBackdrop;
    updateHudPosition();
  }

  function updateHudPosition() {
    const hud = $("canvas-hud");
    const stage = $("canvas-stage");
    if (!hud || !stage) return;
    if (compactMedia.matches) {
      hud.style.left = "50%";
      return;
    }
    const safe = visibleCanvasBox(stage.getBoundingClientRect());
    const cx = safe.left + safe.width / 2;
    hud.style.left = `${Math.round(cx)}px`;
  }

  function visibleCanvasBox(rect) {
    if (compactMedia.matches) {
      return { left: 16, top: 16, width: Math.max(120, rect.width - 32), height: Math.max(120, rect.height - 84) };
    }
    let leftPad = 24;
    let rightPad = 24;
    if (state.explorerOpen) {
      const el = $("vault-sidebar");
      leftPad = (el ? el.getBoundingClientRect().width : 304) + 20;
    }
    if (state.rightDrawer === "studio") {
      const el = $("graph-studio");
      rightPad = (el ? el.getBoundingClientRect().width : 368) + 20;
    } else if (state.rightDrawer === "reader") {
      const el = $("reader-drawer");
      rightPad = (el ? el.getBoundingClientRect().width : 520) + 20;
    }
    const width = Math.max(160, rect.width - leftPad - rightPad);
    return { left: leftPad, top: 20, width, height: Math.max(160, rect.height - 92) };
  }

  function openExplorer(open) {
    state.explorerOpen = open;
    if (open && compactMedia.matches) state.rightDrawer = "none";
    syncDrawerState();
    drawGraph();
  }

  function setRightDrawer(which) {
    state.rightDrawer = state.rightDrawer === which ? "none" : which;
    if (state.rightDrawer !== "none" && compactMedia.matches) state.explorerOpen = false;
    syncDrawerState();
    drawGraph();
  }

  function ensureRightDrawer(which) {
    state.rightDrawer = which;
    if (compactMedia.matches) state.explorerOpen = false;
    syncDrawerState();
  }

  /* Theme & Canvas Backdrop System */
  function applyTheme(themeId, persist = true) {
    if (!THEMES[themeId]) themeId = "paper";
    state.theme = themeId;
    document.documentElement.dataset.theme = themeId;
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = THEMES[themeId].scheme;
    document.querySelectorAll('input[name="surface-theme"]').forEach((r) => {
      r.checked = r.value === themeId;
    });
    if (persist) {
      try {
        localStorage.setItem(STORAGE_THEME, themeId);
      } catch {
        /* Ignore storage blocks in restricted contexts. */
      }
    }
    drawGraph();
  }

  function applyCanvasBg(bgId, persist = true) {
    if (!["dots", "grid", "radial", "plain"].includes(bgId)) bgId = "dots";
    state.canvasBg = bgId;
    document.querySelectorAll('input[name="canvas-bg"]').forEach((r) => {
      r.checked = r.value === bgId;
    });
    if (persist) {
      try {
        localStorage.setItem(STORAGE_BG, bgId);
      } catch {
        /* Ignore storage blocks in restricted contexts. */
      }
    }
    drawGraph();
  }

  function setupThemeAndDrawers() {
    try {
      const savedBg = localStorage.getItem(STORAGE_BG);
      if (savedBg) applyCanvasBg(savedBg, false);
    } catch {
      /* Ignore storage blocks. */
    }
    applyTheme(state.theme, false);

    $("theme-toggle").addEventListener("click", () => {
      const next = palette().scheme === "dark" ? "paper" : "midnight";
      applyTheme(next, true);
      announce(`Switched to ${next} theme`);
    });

    document.querySelectorAll('input[name="surface-theme"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (radio.checked) applyTheme(radio.value, true);
      });
    });

    document.querySelectorAll('input[name="canvas-bg"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (radio.checked) applyCanvasBg(radio.value, true);
      });
    });

    $("explorer-toggle").addEventListener("click", () => openExplorer(!state.explorerOpen));
    $("explorer-close").addEventListener("click", () => openExplorer(false));
    $("studio-toggle").addEventListener("click", () => setRightDrawer("studio"));
    $("studio-close").addEventListener("click", () => {
      state.rightDrawer = "none";
      syncDrawerState();
      drawGraph();
    });
    $("reader-toggle").addEventListener("click", () => setRightDrawer("reader"));
    $("reader-close").addEventListener("click", () => {
      state.rightDrawer = "none";
      syncDrawerState();
      drawGraph();
    });
    $("reader-expand").addEventListener("click", () => {
      state.readerWide = !state.readerWide;
      syncDrawerState();
      drawGraph();
    });
    $("drawer-backdrop").addEventListener("click", () => {
      state.explorerOpen = false;
      state.rightDrawer = "none";
      syncDrawerState();
    });
    $("hud-algo-btn").addEventListener("click", () => {
      ensureRightDrawer("studio");
      activateTabGroup('.studio-tabs [role="tab"]', $("stab-gravity"), false);
    });
    $("hud-clear-focus").addEventListener("click", () => {
      state.focusNodeId = null;
      $("hud-clear-focus").hidden = true;
      drawGraph();
    });

    compactMedia.addEventListener("change", () => {
      if (compactMedia.matches) {
        state.explorerOpen = false;
        state.rightDrawer = "none";
      }
      syncDrawerState();
      resizeCanvas();
      fitCamera();
      drawGraph();
    });

    window.addEventListener("storage", (ev) => {
      if (ev.key === STORAGE_THEME && ev.newValue && THEMES[ev.newValue]) {
        applyTheme(ev.newValue, false);
      } else if (ev.key === STORAGE_BG && ev.newValue) {
        applyCanvasBg(ev.newValue, false);
      }
    });

    syncDrawerState();
  }

  /* Accessible keyboard-navigable tab groups (Inspector + Graph Studio) */
  function activateTabGroup(selector, targetTab, moveFocus) {
    const tabs = Array.from(document.querySelectorAll(selector));
    for (const each of tabs) {
      const on = each === targetTab;
      each.setAttribute("aria-selected", String(on));
      each.tabIndex = on ? 0 : -1;
      const panel = $(each.getAttribute("aria-controls") || "");
      if (panel) panel.hidden = !on;
    }
    if (moveFocus) targetTab.focus();
  }

  function wireTabGroup(selector) {
    const tabs = Array.from(document.querySelectorAll(selector));
    tabs.forEach((tab, idx) => {
      tab.tabIndex = idx === 0 ? 0 : -1;
      tab.addEventListener("click", () => activateTabGroup(selector, tab, false));
      tab.addEventListener("keydown", (ev) => {
        let next = -1;
        if (ev.key === "ArrowRight") next = (idx + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") next = 0;
        else if (ev.key === "End") next = tabs.length - 1;
        if (next >= 0) {
          ev.preventDefault();
          activateTabGroup(selector, tabs[next], true);
        }
      });
    });
  }

  /* Load vault data from local stdlib API */
  async function loadVault({ preserveCamera = false } = {}) {
    try {
      const resp = await fetch("/api/vault", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const payload = await resp.json();
      $("error-banner").hidden = true;
      applyVault(payload, preserveCamera);
    } catch {
      $("error-banner").hidden = false;
      $("reader-loading").hidden = true;
    }
  }

  function initGraphOptsFromObsidian(obsGraph) {
    state.graphOpts = {
      showEdges: true,
      edgeStyle: "curved",
      focusHops: "1hop",
      edgeOpacity: 0.55,
      showArrow: Boolean(obsGraph.showArrow),
      showOrphans: obsGraph.showOrphans !== false,
      hideUnresolved: Boolean(obsGraph.hideUnresolved),
      alwaysLabels: false,
      centerStrength: Number(obsGraph.centerStrength ?? 0.18),
      repelStrength: Number(obsGraph.repelStrength ?? 18),
      linkStrength: Number(obsGraph.linkStrength ?? 0.95),
      linkDistance: Number(obsGraph.linkDistance ?? 250),
      nodeSizeMultiplier: Number(obsGraph.nodeSizeMultiplier ?? 0.95),
      lineSizeMultiplier: Math.max(0.6, Number(obsGraph.lineSizeMultiplier ?? 0.5) * 1.8),
    };
    state.algorithm = "force";
    syncGraphOptionInputs();
  }

  function syncGraphOptionInputs() {
    const o = state.graphOpts;
    $("opt-edges").checked = o.showEdges;
    $("opt-arrows").checked = o.showArrow;
    $("opt-orphans").checked = o.showOrphans;
    $("opt-unresolved").checked = o.hideUnresolved;
    $("opt-labels").checked = o.alwaysLabels;

    $("opt-center").value = o.centerStrength.toFixed(2);
    $("val-center").textContent = o.centerStrength.toFixed(2);
    $("opt-repel").value = String(Math.min(40, Math.max(4, Math.round(o.repelStrength))));
    $("val-repel").textContent = $("opt-repel").value;
    $("opt-link-strength").value = o.linkStrength.toFixed(2);
    $("val-link-strength").textContent = o.linkStrength.toFixed(2);
    $("opt-distance").value = String(Math.min(420, Math.max(60, Math.round(o.linkDistance))));
    $("val-distance").textContent = $("opt-distance").value;
    $("opt-edge-width").value = o.lineSizeMultiplier.toFixed(1);
    $("val-edge-width").textContent = o.lineSizeMultiplier.toFixed(1);
    $("opt-edge-opacity").value = o.edgeOpacity.toFixed(2);
    $("val-edge-opacity").textContent = o.edgeOpacity.toFixed(2);
    $("opt-node-scale").value = o.nodeSizeMultiplier.toFixed(2);
    $("val-node-scale").textContent = o.nodeSizeMultiplier.toFixed(2);

    document.querySelectorAll('input[name="gravity-algo"]').forEach((r) => {
      r.checked = r.value === state.algorithm;
    });
    document.querySelectorAll('input[name="edge-style"]').forEach((r) => {
      r.checked = r.value === o.edgeStyle;
    });
    document.querySelectorAll('input[name="focus-hops"]').forEach((r) => {
      r.checked = r.value === o.focusHops;
    });
    $("hud-algo-btn").textContent = ALGO_LABELS[state.algorithm] || "Obsidian Force";
  }

  function applyVault(payload, preserveCamera) {
    const firstLoad = state.data === null;
    state.data = payload;
    state.fingerprint = payload.fingerprint;

    const meta = payload.meta;
    $("vault-stats").textContent = `${meta.page_count} pages · ${meta.source_count} sources · ${meta.edge_count} links`;

    const badge = $("custody-pill");
    badge.hidden = false;
    badge.className = "custody-badge " + (meta.custody_ok ? "is-ok" : "is-warn");
    if (meta.custody_unfinished) {
      badge.textContent = "Write in progress";
    } else if (meta.custody_ok) {
      badge.textContent = `Custody intact (${meta.custody_steps})`;
    } else {
      badge.textContent = `Custody gaps (${meta.custody_gaps.length})`;
    }

    const obs = payload.obsidian;
    $("graph-source-note").textContent = obs.graph_source;
    const footerCfg = $("footer-config");
    if (footerCfg) footerCfg.textContent = `Graph config: ${obs.graph_source}`;
    if (firstLoad) {
      initGraphOptsFromObsidian(obs.graph);
      state.activeGroups = new Set(payload.graph.nodes.map((n) => n.group));
    } else {
      for (const n of payload.graph.nodes) {
        if (!state.nodeMap.has(n.id)) state.activeGroups.add(n.group);
      }
    }

    buildGraphModel(payload.graph, preserveCamera);
    renderGroupChips();
    renderExplorer();

    $("reader-loading").hidden = true;
    const slugs = Object.keys(payload.pages);
    $("graph-empty").hidden = payload.graph.nodes.length > 0;
    if (slugs.length === 0) {
      $("reader-empty").hidden = false;
      $("reader-article").hidden = true;
    } else {
      $("reader-empty").hidden = true;
      const fromHash = readHashSelection(payload);
      if (fromHash) {
        selectItem(fromHash.kind, fromHash.id, { updateHash: false, openReader: !compactMedia.matches });
      } else if (state.selected && ((state.selectedKind === "page" && payload.pages[state.selected]) ||
                 (state.selectedKind === "doc" && payload.docs[state.selected]))) {
        selectItem(state.selectedKind, state.selected, { updateHash: false, openReader: false });
      } else {
        /* Pick the highest-degree page first so the initial view showcases real connections. */
        const best = [...state.nodes].filter((n) => !n.unresolved).sort((a, b) => b.degree - a.degree)[0];
        selectItem("page", best ? best.id : slugs[0], { updateHash: false, openReader: false, focusNode: false });
      }
    }
    if (!preserveCamera) {
      computeLayoutTargets();
      settleLayout(150);
      fitCamera();
    }
    drawGraph();
  }

  function readHashSelection(payload) {
    const raw = window.location.hash.replace(/^#/, "");
    try {
      if (raw.startsWith("page/")) {
        const slug = decodeURIComponent(raw.slice(5));
        if (Object.hasOwn(payload.pages, slug)) return { kind: "page", id: slug };
      } else if (raw.startsWith("doc/")) {
        const id = decodeURIComponent(raw.slice(4));
        if (Object.hasOwn(payload.docs, id)) return { kind: "doc", id };
      }
    } catch {
      return null;
    }
    return null;
  }

  function buildGraphModel(graphData, preservePositions) {
    const prev = state.nodeMap;
    const nodes = [];
    const map = new Map();
    const golden = Math.PI * (3 - Math.sqrt(5));
    const total = Math.max(1, graphData.nodes.length);

    graphData.nodes.forEach((raw, idx) => {
      const old = preservePositions ? prev.get(raw.id) : null;
      const r = 38 * Math.sqrt(idx + 1) * (total > 20 ? 1.25 : 1.55);
      const angle = idx * golden;
      const node = {
        ...raw,
        x: old ? old.x : Math.cos(angle) * r,
        y: old ? old.y : Math.sin(angle) * r,
        vx: old ? old.vx : 0,
        vy: old ? old.vy : 0,
      };
      nodes.push(node);
      map.set(node.id, node);
    });

    const edges = [];
    const directedSet = new Set();
    const neighbors = new Map();
    for (const node of nodes) neighbors.set(node.id, new Set());
    for (const e of graphData.edges) {
      if (!map.has(e.source) || !map.has(e.target)) continue;
      edges.push(e);
      directedSet.add(`${e.source}\0${e.target}`);
      neighbors.get(e.source).add(e.target);
      neighbors.get(e.target).add(e.source);
    }

    const mutualPairs = new Set();
    for (const e of edges) {
      if (directedSet.has(`${e.target}\0${e.source}`)) {
        mutualPairs.add(pairKey(e.source, e.target));
      }
    }

    state.nodes = nodes;
    state.nodeMap = map;
    state.edges = edges;
    state.mutualPairs = mutualPairs;
    state.neighbors = neighbors;
    state.simEnergy = 1.0;
  }

  /* Compute target attractors for Cluster, Radial Hub, Knowledge Layers, and Chord Ring gravity modes */
  function computeLayoutTargets() {
    const targets = new Map();
    const nodes = state.nodes;
    if (nodes.length === 0) {
      state.targets = targets;
      return;
    }

    if (state.algorithm === "cluster") {
      const groups = [...new Set(nodes.map((n) => n.group))].sort();
      const radius = Math.max(180, Math.min(340, 110 + nodes.length * 6));
      groups.forEach((group, idx) => {
        const ang = (idx / Math.max(1, groups.length)) * Math.PI * 2 - Math.PI / 2;
        const cx = Math.cos(ang) * radius;
        const cy = Math.sin(ang) * radius;
        for (const node of nodes) {
          if (node.group === group) targets.set(node.id, { x: cx, y: cy });
        }
      });
    } else if (state.algorithm === "radial") {
      const hubId = state.focusNodeId || (state.selectedKind === "page" && state.nodeMap.has(state.selected)
        ? state.selected
        : [...nodes].sort((a, b) => b.degree - a.degree)[0].id);
      const dist = new Map([[hubId, 0]]);
      const queue = [hubId];
      while (queue.length > 0) {
        const cur = queue.shift();
        const d = dist.get(cur);
        for (const nb of (state.neighbors.get(cur) || [])) {
          if (!dist.has(nb)) {
            dist.set(nb, d + 1);
            queue.push(nb);
          }
        }
      }
      const rings = new Map();
      for (const node of nodes) {
        const hop = dist.has(node.id) ? dist.get(node.id) : 4;
        const bucket = rings.get(hop) || [];
        bucket.push(node);
        rings.set(hop, bucket);
      }
      for (const [hop, items] of rings.entries()) {
        items.sort((a, b) => a.group.localeCompare(b.group) || b.degree - a.degree);
        const r = hop === 0 ? 0 : 120 + (hop - 1) * 135;
        items.forEach((node, idx) => {
          const ang = (idx / Math.max(1, items.length)) * Math.PI * 2 - Math.PI / 2;
          targets.set(node.id, { x: Math.cos(ang) * r, y: Math.sin(ang) * r });
        });
      }
    } else if (state.algorithm === "hierarchy") {
      const cols = new Map();
      for (const node of nodes) {
        const layer = node.layer === "derived" ? 3 : (LAYER_ORDER[node.type] ?? 1);
        const bucket = cols.get(layer) || [];
        bucket.push(node);
        cols.set(layer, bucket);
      }
      const presentLayers = [...cols.keys()].sort((a, b) => a - b);
      const colGap = 250;
      const startX = -((presentLayers.length - 1) * colGap) / 2;
      presentLayers.forEach((layer, colIdx) => {
        const items = cols.get(layer);
        items.sort((a, b) => b.degree - a.degree || a.title.localeCompare(b.title));
        const rowGap = Math.max(66, Math.min(108, 620 / Math.max(1, items.length)));
        const startY = -((items.length - 1) * rowGap) / 2;
        items.forEach((node, rowIdx) => {
          targets.set(node.id, { x: startX + colIdx * colGap, y: startY + rowIdx * rowGap });
        });
      });
    } else if (state.algorithm === "ring") {
      const ordered = [...nodes].sort(
        (a, b) => a.group.localeCompare(b.group) || b.degree - a.degree || a.title.localeCompare(b.title)
      );
      const r = Math.max(210, Math.min(400, ordered.length * 14));
      ordered.forEach((node, idx) => {
        const ang = (idx / Math.max(1, ordered.length)) * Math.PI * 2 - Math.PI / 2;
        targets.set(node.id, { x: Math.cos(ang) * r, y: Math.sin(ang) * r });
      });
    }

    state.targets = targets;
  }

  function visibleNodesSet() {
    const allowed = new Set();
    const query = state.search.trim().toLowerCase();
    const pages = state.data ? state.data.pages : {};
    for (const node of state.nodes) {
      if (node.unresolved && state.graphOpts.hideUnresolved) continue;
      if (!state.graphOpts.showOrphans && node.degree === 0) continue;
      if (state.activeGroups.size > 0 && !state.activeGroups.has(node.group)) continue;
      if (query) {
        const rec = pages[node.id];
        const hay = rec ? rec.searchable : `${node.id} ${node.title}`.toLowerCase();
        if (!hay.includes(query)) continue;
      }
      allowed.add(node.id);
    }
    return allowed;
  }

  function renderGroupChips() {
    const container = $("group-chips");
    if (!container || !state.data) return;
    const counts = new Map();
    const colors = new Map();
    for (const node of state.nodes) {
      counts.set(node.group, (counts.get(node.group) || 0) + 1);
      if (!colors.has(node.group)) colors.set(node.group, node.color);
    }
    const entries = Array.from(counts.entries());
    container.innerHTML = "";
    const allGroupsCount = entries.length;
    $("reset-groups").hidden = state.activeGroups.size === allGroupsCount || allGroupsCount === 0;

    for (const [label, count] of entries) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "group-chip";
      const on = state.activeGroups.has(label);
      btn.setAttribute("aria-pressed", String(on));
      const swatch = document.createElement("span");
      swatch.className = "swatch";
      swatch.setAttribute("aria-hidden", "true");
      swatch.style.backgroundColor = safeHexColor(colors.get(label));
      const textSpan = document.createElement("span");
      textSpan.textContent = label;
      const degSpan = document.createElement("span");
      degSpan.className = "file-degree";
      degSpan.textContent = String(count);
      btn.append(swatch, textSpan, degSpan);
      btn.addEventListener("click", () => {
        if (state.activeGroups.has(label)) {
          if (state.activeGroups.size === 1) return;
          state.activeGroups.delete(label);
        } else {
          state.activeGroups.add(label);
        }
        renderGroupChips();
        renderExplorer();
        drawGraph();
      });
      container.appendChild(btn);
    }
  }

  function renderExplorer() {
    const host = $("explorer-groups");
    const empty = $("explorer-empty");
    if (!host || !state.data) return;
    const pages = state.data.pages;
    const query = state.search.trim().toLowerCase();
    const grouped = new Map();
    let shownCount = 0;

    for (const rec of Object.values(pages)) {
      if (state.activeGroups.size > 0 && !state.activeGroups.has(rec.group)) continue;
      if (query && !rec.searchable.includes(query)) continue;
      const list = grouped.get(rec.kind_heading) || [];
      list.push(rec);
      grouped.set(rec.kind_heading, list);
      shownCount += 1;
    }

    host.innerHTML = "";
    empty.hidden = shownCount > 0 || Object.keys(pages).length === 0;

    for (const [heading, items] of grouped.entries()) {
      items.sort((a, b) => a.title.localeCompare(b.title));
      const block = document.createElement("div");
      block.className = "explorer-group";
      const countLabel = escapeHtml(heading);
      block.innerHTML = `<div class="group-title"><span>${countLabel}</span><span>${items.length}</span></div>`;
      const ul = document.createElement("ul");
      ul.className = "file-list";
      for (const rec of items) {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "file-btn";
        btn.dataset.slug = rec.slug;
        if (state.selectedKind === "page" && state.selected === rec.slug) {
          btn.setAttribute("aria-current", "page");
        }
        const degree = rec.outgoing.length + rec.backlinks.length;
        const swatch = document.createElement("span");
        swatch.className = "swatch";
        swatch.setAttribute("aria-hidden", "true");
        swatch.style.backgroundColor = safeHexColor(rec.color);
        const labelSpan = document.createElement("span");
        labelSpan.className = "file-label";
        labelSpan.title = rec.title;
        labelSpan.textContent = rec.title;
        const degSpan = document.createElement("span");
        degSpan.className = "file-degree";
        degSpan.textContent = String(degree);
        btn.append(swatch, labelSpan, degSpan);
        btn.addEventListener("click", () => {
          selectItem("page", rec.slug, { updateHash: true, openReader: true, focusNode: true });
        });
        li.appendChild(btn);
        ul.appendChild(li);
      }
      block.appendChild(ul);
      host.appendChild(block);
    }

    const docs = Object.values(state.data.docs || {});
    if (docs.length > 0 && !query) {
      const block = document.createElement("div");
      block.className = "explorer-group";
      block.innerHTML = `<div class="group-title"><span>Vault files</span><span>${docs.length}</span></div>`;
      const ul = document.createElement("ul");
      ul.className = "file-list";
      for (const doc of docs) {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "file-btn";
        if (state.selectedKind === "doc" && state.selected === doc.id) {
          btn.setAttribute("aria-current", "page");
        }
        btn.innerHTML = `<span class="file-label">${escapeHtml(doc.title)}</span>`
          + `<span class="file-degree">${escapeHtml(doc.rel_path)}</span>`;
        btn.addEventListener("click", () => {
          selectItem("doc", doc.id, { updateHash: true, openReader: true, focusNode: false });
        });
        li.appendChild(btn);
        ul.appendChild(li);
      }
      block.appendChild(ul);
      host.appendChild(block);
    }
  }

  function selectItem(kind, id, { updateHash = true, openReader = true, focusNode = true } = {}) {
    if (!state.data) return;
    state.selectedKind = kind;
    state.selected = id;
    if (kind === "page" && focusNode) {
      state.focusNodeId = id;
      $("hud-clear-focus").hidden = false;
    } else if (kind === "doc") {
      state.focusNodeId = null;
      $("hud-clear-focus").hidden = true;
    }

    if (updateHash) {
      const nextHash = `#${kind}/${encodeURIComponent(id)}`;
      if (window.location.hash !== nextHash) {
        history.replaceState(null, "", nextHash);
      }
    }

    if (openReader) {
      ensureRightDrawer("reader");
    }

    if (kind === "doc") {
      renderDoc(state.data.docs[id]);
    } else {
      renderPage(state.data.pages[id]);
      if (state.algorithm === "radial") {
        computeLayoutTargets();
        state.simEnergy = Math.max(state.simEnergy, 0.7);
      }
    }
    renderExplorer();
    drawGraph();
  }

  function renderDoc(doc) {
    if (!doc) return;
    $("reader-article").hidden = false;
    $("page-swatch").style.background = "var(--ink-soft)";
    $("page-type-label").textContent = "Vault file";
    $("page-path-label").textContent = doc.rel_path;
    $("page-title").textContent = doc.title;
    $("page-summary").textContent = "";
    $("page-stale").hidden = true;
    $("page-dates").textContent = "";
    $("page-tags").innerHTML = "";
    $("page-body").innerHTML = doc.html;
    bindWikiLinks($("page-body"));
    $("count-links").textContent = "0";
    $("count-outline").textContent = "0";
    $("count-custody").textContent = "0";
    $("backlinks-list").innerHTML = '<li class="link-snippet">Not a wiki page.</li>';
    $("outgoing-list").innerHTML = '<li class="link-snippet">Follow links inside the text above.</li>';
    $("outline-list").innerHTML = '<li class="link-snippet">No section outline.</li>';
    $("props-list").innerHTML = '<p class="link-snippet">No frontmatter properties.</p>';
    $("custody-list").innerHTML = '<li class="link-snippet">Vault-level file.</li>';
    $("reader-main").scrollTop = 0;
    announce(`Opened ${doc.title}`);
  }

  function renderPage(rec) {
    if (!rec) return;
    $("reader-article").hidden = false;
    $("page-swatch").style.background = rec.color;
    $("page-type-label").textContent = rec.kind_heading;
    $("page-path-label").textContent = rec.rel_path;
    $("page-title").textContent = rec.title;
    $("page-summary").textContent = rec.summary || "";

    const stale = $("page-stale");
    if (rec.stale) {
      stale.hidden = false;
      stale.textContent = "Marked stale: newer sources may change what this page says.";
    } else if (rec.stale_by_citation && Object.keys(rec.stale_by_citation).length > 0) {
      stale.hidden = false;
      stale.textContent = "Cites a stale derived page; review before relying on it.";
    } else {
      stale.hidden = true;
    }

    const dates = [];
    if (rec.created) dates.push(`Created ${rec.created.slice(0, 10)}`);
    if (rec.updated) dates.push(`Updated ${rec.updated.slice(0, 10)}`);
    dates.push(`${rec.word_count} words`);
    if (rec.source_origin) dates.push(`Source ${rec.source_origin}`);
    $("page-dates").textContent = dates.join(" · ");

    const tagHost = $("page-tags");
    tagHost.innerHTML = "";
    for (const tag of rec.tags) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tag-btn";
      btn.textContent = `#${tag}`;
      btn.addEventListener("click", () => {
        $("page-search").value = tag;
        state.search = tag;
        $("clear-search").hidden = false;
        openExplorer(true);
        renderExplorer();
        drawGraph();
        announce(`Filtered by tag ${tag}`);
      });
      tagHost.appendChild(btn);
    }

    $("page-body").innerHTML = rec.html;
    bindWikiLinks($("page-body"));
    renderInspector(rec);
    $("reader-main").scrollTop = 0;
    announce(`Opened ${rec.title}`);
  }

  function renderInspector(rec) {
    $("count-links").textContent = String(rec.backlinks.length + rec.outgoing.length);
    $("count-outline").textContent = String(rec.outline.length);
    $("count-custody").textContent = String(rec.provenance.length);

    const backHost = $("backlinks-list");
    if (rec.backlinks.length === 0) {
      backHost.innerHTML = '<li class="link-snippet">No other pages link here yet.</li>';
    } else {
      backHost.innerHTML = rec.backlinks.map((b) =>
        `<li class="link-card"><a href="#page/${encodeURIComponent(b.slug)}" data-slug="${escapeHtml(b.slug)}">`
        + `${escapeHtml(b.title)}</a>`
        + (b.snippet ? `<span class="link-snippet">${escapeHtml(b.snippet)}</span>` : "")
        + "</li>"
      ).join("");
      bindWikiLinks(backHost);
    }

    const outHost = $("outgoing-list");
    if (rec.outgoing.length === 0) {
      outHost.innerHTML = '<li class="link-snippet">No outgoing links.</li>';
    } else {
      const pages = state.data.pages;
      outHost.innerHTML = rec.outgoing.map((item) => {
        if (item.exists && pages[item.slug]) {
          const target = pages[item.slug];
          const href = `#page/${encodeURIComponent(item.slug)}`;
          return `<li class="link-card"><a href="${href}" data-slug="${escapeHtml(item.slug)}">`
            + `${escapeHtml(target.title)}</a>`
            + `<span class="link-snippet">${escapeHtml(target.summary || target.rel_path)}</span></li>`;
        }
        return `<li class="link-card"><span class="wikilink is-unresolved">${escapeHtml(item.slug)}</span>`
          + '<span class="link-snippet">Unresolved target</span></li>';
      }).join("");
      bindWikiLinks(outHost);
    }

    const outlHost = $("outline-list");
    if (rec.outline.length === 0) {
      outlHost.innerHTML = '<li class="link-snippet">No sections on this page.</li>';
    } else {
      outlHost.innerHTML = rec.outline.map((s) =>
        `<li><a href="#sec-${escapeHtml(s.id)}">${escapeHtml(s.title)}</a></li>`
      ).join("");
    }

    const propsHost = $("props-list");
    propsHost.innerHTML = rec.properties.length === 0
      ? '<p class="link-snippet">No frontmatter properties.</p>'
      : rec.properties.map((p) =>
          `<div><dt>${escapeHtml(p.key)}</dt><dd>${escapeHtml(p.value)}</dd></div>`
        ).join("");

    const custHost = $("custody-list");
    if (rec.provenance.length === 0) {
      custHost.innerHTML = '<li class="link-snippet">No custody steps recorded for this page.</li>';
    } else {
      custHost.innerHTML = rec.provenance.map((step) => {
        const verdicts = step.verdicts
          .map((v) => `${v.name}: ${v.outcome}${v.model ? ` (${v.model})` : ""}`)
          .join(" · ");
        return `<li class="custody-item">`
          + `<div class="custody-head"><span>${escapeHtml(step.kind)}: ${escapeHtml(step.action)}</span>`
          + `<span class="custody-meta">${escapeHtml(step.at.slice(0, 16).replace("T", " "))}</span></div>`
          + (step.subject ? `<div>${escapeHtml(step.subject)}</div>` : "")
          + (verdicts ? `<div class="custody-meta">${escapeHtml(verdicts)}</div>` : "")
          + `<div class="custody-meta">step ${escapeHtml(step.id)}</div></li>`;
      }).join("");
    }
  }

  function bindWikiLinks(root) {
    root.querySelectorAll("a[data-slug]").forEach((anchor) => {
      anchor.addEventListener("click", (ev) => {
        const slug = anchor.getAttribute("data-slug");
        if (slug && state.data && state.data.pages[slug]) {
          ev.preventDefault();
          selectItem("page", slug, { updateHash: true, openReader: true, focusNode: true });
        }
      });
    });
  }

  /* Multi-algorithm gravity and force simulation */
  function stepPhysics(alpha) {
    const nodes = state.nodes;
    const n = nodes.length;
    if (n === 0) return;

    const opts = state.graphOpts;
    const algo = state.algorithm;
    const isStructured = algo === "radial" || algo === "hierarchy" || algo === "ring";
    const repelScale = algo === "ring" ? 0.08 : (isStructured ? 0.32 : 1.0);
    const linkScale = algo === "ring" ? 0.0 : (isStructured ? 0.14 : (algo === "cluster" ? 0.55 : 1.0));

    const repel = opts.repelStrength * 310 * repelScale;
    const linkDist = opts.linkDistance * 0.58;
    const linkK = opts.linkStrength * 0.055 * linkScale;
    const center = opts.centerStrength * 0.06;

    if (repel > 0.1) {
      for (let i = 0; i < n; i++) {
        const a = nodes[i];
        const ra = nodeRadius(a);
        for (let j = i + 1; j < n; j++) {
          const b = nodes[j];
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const d2 = dx * dx + dy * dy + 24;
          const d = Math.sqrt(d2);
          let f = (repel / d2) * alpha;
          const minSep = (ra + nodeRadius(b) + 20);
          if (d < minSep) f += (minSep - d) * 0.08 * alpha;
          const fx = (dx / d) * f;
          const fy = (dy / d) * f;
          a.vx -= fx;
          a.vy -= fy;
          b.vx += fx;
          b.vy += fy;
        }
      }
    }

    if (linkK > 0.0001) {
      for (const edge of state.edges) {
        const a = state.nodeMap.get(edge.source);
        const b = state.nodeMap.get(edge.target);
        if (!a || !b) continue;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const pull = (d - linkDist) * linkK * alpha;
        const fx = (dx / d) * pull;
        const fy = (dy / d) * pull;
        a.vx += fx;
        a.vy += fy;
        b.vx -= fx;
        b.vy -= fy;
      }
    }

    const wellPull = algo === "ring"
      ? 0.24
      : (isStructured ? (0.10 + opts.centerStrength * 0.16) : (0.04 + opts.centerStrength * 0.14));

    for (const node of nodes) {
      if (node === state.dragNode) {
        node.vx = 0;
        node.vy = 0;
        continue;
      }
      if (algo === "force") {
        node.vx += -node.x * center * alpha;
        node.vy += -node.y * center * alpha;
      } else {
        const tgt = state.targets.get(node.id);
        if (tgt) {
          node.vx += (tgt.x - node.x) * wellPull * alpha;
          node.vy += (tgt.y - node.y) * wellPull * alpha;
        }
      }
      node.vx *= 0.82;
      node.vy *= 0.82;
      node.x += Math.max(-28, Math.min(28, node.vx));
      node.y += Math.max(-28, Math.min(28, node.vy));
    }
  }

  function settleLayout(iterations = 140) {
    for (let i = 0; i < iterations; i++) {
      stepPhysics(Math.max(0.08, 1 - i / (iterations + 10)));
    }
    state.simEnergy = reducedMotion.matches ? 0 : 0.22;
  }

  function resizeCanvas() {
    const canvas = $("graph-canvas");
    const stage = $("canvas-stage");
    if (!canvas || !stage) return;
    const rect = stage.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    updateHudPosition();
  }

  function fitCamera() {
    const stage = $("canvas-stage");
    if (!stage) return;
    const visible = visibleNodesSet();
    const pts = state.nodes.filter((n) => visible.has(n.id));
    if (pts.length === 0) return;

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of pts) {
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.y > maxY) maxY = p.y;
    }
    const rect = stage.getBoundingClientRect();
    const safe = visibleCanvasBox(rect);
    const spanX = Math.max(180, maxX - minX + 160);
    const spanY = Math.max(180, maxY - minY + 140);
    const scale = Math.min(1.65, Math.max(0.24, Math.min(safe.width / spanX, safe.height / spanY)));
    const midX = (minX + maxX) / 2;
    const midY = (minY + maxY) / 2;
    const safeCenterX = safe.left + safe.width / 2;
    const safeCenterY = safe.top + safe.height / 2;

    state.camera.scale = scale;
    state.camera.x = -midX + (safeCenterX - rect.width / 2) / scale;
    state.camera.y = -midY + (safeCenterY - rect.height / 2) / scale;
    updateZoomReadout();
  }

  function updateZoomReadout() {
    const el = $("zoom-fit");
    if (el) el.textContent = `${Math.round(state.camera.scale * 100)}%`;
  }

  function worldToScreen(x, y, rect) {
    return {
      x: (x + state.camera.x) * state.camera.scale + rect.width / 2,
      y: (y + state.camera.y) * state.camera.scale + rect.height / 2,
    };
  }

  function screenToWorld(sx, sy, rect) {
    return {
      x: (sx - rect.width / 2) / state.camera.scale - state.camera.x,
      y: (sy - rect.height / 2) / state.camera.scale - state.camera.y,
    };
  }

  function nodeRadius(node) {
    const base = 5.8 + Math.min(9.5, Math.sqrt(node.degree || 0) * 2.45);
    return base * state.graphOpts.nodeSizeMultiplier;
  }

  /* World-space canvas backdrop renderer */
  function drawBackdrop(ctx, rect, pal) {
    if (state.canvasBg === "radial") {
      const cx = rect.width * 0.5;
      const cy = rect.height * 0.46;
      const r = Math.max(rect.width, rect.height) * 0.72;
      const grad = ctx.createRadialGradient(cx, cy, 12, cx, cy, r);
      grad.addColorStop(0, pal.sheetGlow);
      grad.addColorStop(0.65, pal.sheet);
      grad.addColorStop(1, pal.sheetEdge);
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, rect.width, rect.height);
      return;
    }

    ctx.fillStyle = pal.sheet;
    ctx.fillRect(0, 0, rect.width, rect.height);

    if (state.canvasBg === "plain") return;

    const spacing = Math.max(22, Math.min(72, 40 * state.camera.scale));
    const origin = worldToScreen(0, 0, rect);
    const startX = ((origin.x % spacing) + spacing) % spacing;
    const startY = ((origin.y % spacing) + spacing) % spacing;

    ctx.save();
    if (state.canvasBg === "dots") {
      ctx.fillStyle = pal.pattern;
      for (let x = startX; x < rect.width; x += spacing) {
        for (let y = startY; y < rect.height; y += spacing) {
          ctx.fillRect(x - 0.85, y - 0.85, 1.7, 1.7);
        }
      }
    } else if (state.canvasBg === "grid") {
      ctx.strokeStyle = pal.pattern;
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = startX; x < rect.width; x += spacing) {
        ctx.moveTo(x, 0);
        ctx.lineTo(x, rect.height);
      }
      for (let y = startY; y < rect.height; y += spacing) {
        ctx.moveTo(0, y);
        ctx.lineTo(rect.width, y);
      }
      ctx.stroke();

      const major = spacing * 4;
      const mx0 = ((origin.x % major) + major) % major;
      const my0 = ((origin.y % major) + major) % major;
      ctx.strokeStyle = pal.patternMajor;
      ctx.beginPath();
      for (let x = mx0; x < rect.width; x += major) {
        ctx.moveTo(x, 0);
        ctx.lineTo(x, rect.height);
      }
      for (let y = my0; y < rect.height; y += major) {
        ctx.moveTo(0, y);
        ctx.lineTo(rect.width, y);
      }
      ctx.stroke();
    }
    ctx.restore();
  }

  function computeHopSets(focusId) {
    const hop1 = new Set();
    const hop2 = new Set();
    if (!focusId || state.graphOpts.focusHops === "all") return { hop1, hop2 };
    hop1.add(focusId);
    for (const nb of (state.neighbors.get(focusId) || [])) hop1.add(nb);
    if (state.graphOpts.focusHops === "2hop") {
      for (const n1 of hop1) {
        for (const n2 of (state.neighbors.get(n1) || [])) {
          if (!hop1.has(n2)) hop2.add(n2);
        }
      }
    }
    return { hop1, hop2 };
  }

  function drawArrowHead(ctx, tipX, tipY, angle, size, color) {
    ctx.beginPath();
    ctx.moveTo(tipX, tipY);
    ctx.lineTo(tipX - Math.cos(angle - 0.42) * size, tipY - Math.sin(angle - 0.42) * size);
    ctx.lineTo(tipX - Math.cos(angle + 0.42) * size, tipY - Math.sin(angle + 0.42) * size);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
  }

  function drawGraph() {
    const canvas = $("graph-canvas");
    const stage = $("canvas-stage");
    if (!canvas || !stage) return;
    const rect = stage.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    const dpr = canvas.width / rect.width;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const pal = palette();
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawBackdrop(ctx, rect, pal);

    const visible = visibleNodesSet();
    const focusId = state.hoverNode ? state.hoverNode.id : state.focusNodeId;
    const useFocus = Boolean(focusId && state.graphOpts.focusHops !== "all");
    const { hop1, hop2 } = computeHopSets(focusId);
    const originScreen = worldToScreen(0, 0, rect);

    /* 1. Draw connectivity edges */
    if (state.graphOpts.showEdges) {
      const baseW = Math.max(0.85, state.graphOpts.lineSizeMultiplier * 1.45);
      const restAlpha = state.graphOpts.edgeOpacity;
      const curved = state.graphOpts.edgeStyle === "curved" || state.algorithm === "ring";

      for (const edge of state.edges) {
        if (!visible.has(edge.source) || !visible.has(edge.target)) continue;
        const a = state.nodeMap.get(edge.source);
        const b = state.nodeMap.get(edge.target);
        if (!a || !b) continue;

        const p1 = worldToScreen(a.x, a.y, rect);
        const p2 = worldToScreen(b.x, b.y, rect);
        const dx = p2.x - p1.x;
        const dy = p2.y - p1.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 1) continue;

        const isOut = useFocus && edge.source === focusId;
        const isIn = useFocus && edge.target === focusId;
        const isDirect = isOut || isIn;
        const isMutual = state.mutualPairs.has(pairKey(edge.source, edge.target));
        const isHop2 = useFocus && !isDirect && state.graphOpts.focusHops === "2hop"
          && (hop1.has(edge.source) || hop1.has(edge.target))
          && (hop1.has(edge.source) || hop2.has(edge.source))
          && (hop1.has(edge.target) || hop2.has(edge.target));

        let stroke = pal.edge;
        let alpha = useFocus ? Math.max(0.14, restAlpha * 0.42) : restAlpha;
        let width = baseW;

        if (!edge.resolved) {
          stroke = pal.gap;
          alpha = isDirect ? 0.92 : Math.max(0.35, restAlpha * 0.75);
        } else if (isDirect) {
          stroke = isMutual ? pal.edgeMutual : (isOut ? pal.accent : pal.edgeIn);
          alpha = 0.94;
          width = baseW * 1.75;
        } else if (isHop2) {
          stroke = pal.accent;
          alpha = 0.56;
          width = baseW * 1.2;
        }

        let ctrlX = (p1.x + p2.x) / 2;
        let ctrlY = (p1.y + p2.y) / 2;
        if (curved) {
          if (state.algorithm === "ring") {
            ctrlX = ctrlX * 0.65 + originScreen.x * 0.35;
            ctrlY = ctrlY * 0.65 + originScreen.y * 0.35;
          } else {
            const bend = Math.min(42, dist * (isMutual ? 0.16 : 0.10));
            const nx = -dy / dist;
            const ny = dx / dist;
            ctrlX += nx * bend;
            ctrlY += ny * bend;
          }
        }

        ctx.save();
        if (!edge.resolved) ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(p1.x, p1.y);
        if (curved) ctx.quadraticCurveTo(ctrlX, ctrlY, p2.x, p2.y);
        else ctx.lineTo(p2.x, p2.y);
        ctx.strokeStyle = stroke;
        ctx.lineWidth = width;
        ctx.globalAlpha = alpha;
        ctx.stroke();

        if (state.graphOpts.showArrow || isDirect) {
          const tx = curved ? (p2.x - ctrlX) : dx;
          const ty = curved ? (p2.y - ctrlY) : dy;
          const ang = Math.atan2(ty, tx);
          const targetR = Math.max(4, nodeRadius(b) * Math.min(1.35, Math.max(0.65, state.camera.scale))) + 4;
          const tipX = p2.x - Math.cos(ang) * targetR;
          const tipY = p2.y - Math.sin(ang) * targetR;
          ctx.setLineDash([]);
          drawArrowHead(ctx, tipX, tipY, ang, isDirect ? 8.5 : 6.5, stroke);
        }
        ctx.restore();
      }
    }

    /* 2. Draw nodes */
    const labelCandidates = [];
    for (const node of state.nodes) {
      if (!visible.has(node.id)) continue;
      const pt = worldToScreen(node.x, node.y, rect);
      const r = Math.max(4.5, nodeRadius(node) * Math.min(1.35, Math.max(0.68, state.camera.scale)));
      const isSelected = state.selectedKind === "page" && state.selected === node.id;
      const isHover = state.hoverNode && state.hoverNode.id === node.id;
      const isPrimary = !useFocus || hop1.has(node.id);
      const isSecondary = useFocus && !isPrimary && hop2.has(node.id);

      ctx.save();
      ctx.globalAlpha = isPrimary ? 1.0 : (isSecondary ? 0.72 : 0.30);
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, r, 0, Math.PI * 2);
      ctx.fillStyle = node.color;
      ctx.fill();

      /* Crisp hairline ring separates nodes cleanly from converging edges */
      ctx.lineWidth = isSelected || isHover ? 2.8 : 1.5;
      ctx.strokeStyle = isSelected || isHover ? pal.ink : (node.stale ? pal.careMark : pal.sheet);
      ctx.stroke();
      ctx.restore();

      const priority = (isHover ? 1000 : 0) + (isSelected ? 900 : 0)
        + (useFocus && hop1.has(node.id) ? 500 : 0) + (node.degree || 0);
      labelCandidates.push({ node, pt, r, isSelected, isHover, isPrimary, isSecondary, priority });
    }

    /* 3. Draw crisp halo-backed labels with screen-space collision avoidance */
    labelCandidates.sort((a, b) => b.priority - a.priority);
    const placedBoxes = [];
    const fontFamily = getComputedStyle(document.documentElement).getPropertyValue("--font-sans").trim()
      || "system-ui, sans-serif";
    ctx.font = `600 12px ${fontFamily}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    for (const item of labelCandidates) {
      const forceShow = state.graphOpts.alwaysLabels || item.isSelected || item.isHover
        || (useFocus && item.isPrimary);
      if (!forceShow && state.camera.scale < 0.52 && item.node.degree < 3) continue;

      const label = item.node.title.length > 34 ? `${item.node.title.slice(0, 32)}...` : item.node.title;
      const textW = ctx.measureText(label).width;
      const padX = 5;
      const boxW = textW + padX * 2;
      const boxH = 18;
      const cx = item.pt.x;
      const cy = item.pt.y + item.r + 12;
      const box = { x1: cx - boxW / 2, y1: cy - boxH / 2, x2: cx + boxW / 2, y2: cy + boxH / 2 };

      if (!state.graphOpts.alwaysLabels && !item.isHover && !item.isSelected) {
        const collides = placedBoxes.some(
          (b) => !(box.x2 < b.x1 || box.x1 > b.x2 || box.y2 < b.y1 || box.y1 > b.y2)
        );
        if (collides) continue;
      }
      placedBoxes.push(box);

      ctx.save();
      ctx.globalAlpha = item.isPrimary ? 1.0 : (item.isSecondary ? 0.78 : 0.45);
      ctx.fillStyle = pal.labelBg;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(box.x1, box.y1, boxW, boxH, 4);
      else ctx.rect(box.x1, box.y1, boxW, boxH);
      ctx.fill();
      ctx.fillStyle = item.isSelected || item.isHover ? pal.ink : pal.inkSoft;
      ctx.fillText(label, cx, cy + 0.5);
      ctx.restore();
    }

    ctx.restore();
  }

  function findNodeAt(sx, sy, rect) {
    const visible = visibleNodesSet();
    for (let i = state.nodes.length - 1; i >= 0; i--) {
      const node = state.nodes[i];
      if (!visible.has(node.id)) continue;
      const pt = worldToScreen(node.x, node.y, rect);
      const r = Math.max(11, nodeRadius(node) * state.camera.scale + 5);
      const dx = sx - pt.x;
      const dy = sy - pt.y;
      if (dx * dx + dy * dy <= r * r) return node;
    }
    return null;
  }

  function updateHoverCard(node, sx, sy, rect) {
    const card = $("hover-card");
    if (!card || !state.data) return;
    const previewOn = state.data.obsidian.plugins["page-preview"] !== false;
    if (!node || !previewOn) {
      card.hidden = true;
      return;
    }
    const rec = state.data.pages[node.id];
    const linksLine = rec
      ? `${rec.outgoing.length} outgoing · ${rec.backlinks.length} backlinks`
      : `${node.degree || 0} connections`;
    card.hidden = false;
    card.innerHTML = `<strong>${escapeHtml(node.title)}</strong>`
      + `<p>${escapeHtml(node.summary || node.group)}</p>`
      + `<div class="hover-meta">${escapeHtml(node.group)} · ${escapeHtml(linksLine)}</div>`;
    const left = Math.min(rect.width - 290, Math.max(12, sx + 16));
    const top = Math.min(rect.height - 115, Math.max(12, sy + 16));
    card.style.left = `${left}px`;
    card.style.top = `${top}px`;
  }

  function setupCanvasInteraction() {
    const canvas = $("graph-canvas");
    const stage = $("canvas-stage");
    if (!canvas || !stage) return;

    canvas.addEventListener("pointerdown", (ev) => {
      const rect = stage.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const hit = findNodeAt(sx, sy, rect);
      state.pointerMoved = false;
      canvas.setPointerCapture(ev.pointerId);
      canvas.classList.add("is-dragging");
      if (hit) {
        state.dragNode = hit;
        state.simEnergy = Math.max(state.simEnergy, 0.35);
      } else {
        state.panning = true;
        state.panStart = { x: ev.clientX, y: ev.clientY, camX: state.camera.x, camY: state.camera.y };
      }
    });

    canvas.addEventListener("pointermove", (ev) => {
      const rect = stage.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (state.dragNode) {
        state.pointerMoved = true;
        const w = screenToWorld(sx, sy, rect);
        state.dragNode.x = w.x;
        state.dragNode.y = w.y;
        drawGraph();
        return;
      }
      if (state.panning) {
        const dx = ev.clientX - state.panStart.x;
        const dy = ev.clientY - state.panStart.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) state.pointerMoved = true;
        state.camera.x = state.panStart.camX + dx / state.camera.scale;
        state.camera.y = state.panStart.camY + dy / state.camera.scale;
        drawGraph();
        return;
      }
      const hit = findNodeAt(sx, sy, rect);
      if (hit !== state.hoverNode) {
        state.hoverNode = hit;
        canvas.style.cursor = hit ? "pointer" : "grab";
        drawGraph();
      }
      updateHoverCard(hit, sx, sy, rect);
    });

    function release(ev) {
      const rect = stage.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (!state.pointerMoved) {
        const hit = state.dragNode || findNodeAt(sx, sy, rect);
        if (hit && !hit.unresolved && state.data && state.data.pages[hit.id]) {
          selectItem("page", hit.id, { updateHash: true, openReader: true, focusNode: true });
        } else if (!hit) {
          state.focusNodeId = null;
          $("hud-clear-focus").hidden = true;
          drawGraph();
        }
      }
      state.dragNode = null;
      state.panning = false;
      canvas.classList.remove("is-dragging");
      if (canvas.hasPointerCapture(ev.pointerId)) canvas.releasePointerCapture(ev.pointerId);
    }

    canvas.addEventListener("pointerup", release);
    canvas.addEventListener("pointercancel", release);
    canvas.addEventListener("pointerleave", () => {
      state.hoverNode = null;
      $("hover-card").hidden = true;
      drawGraph();
    });

    canvas.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.12 : 0.89;
      state.camera.scale = Math.min(3.2, Math.max(0.2, state.camera.scale * factor));
      updateZoomReadout();
      drawGraph();
    }, { passive: false });

    $("zoom-in").addEventListener("click", () => {
      state.camera.scale = Math.min(3.2, state.camera.scale * 1.2);
      updateZoomReadout();
      drawGraph();
    });
    $("zoom-out").addEventListener("click", () => {
      state.camera.scale = Math.max(0.2, state.camera.scale * 0.82);
      updateZoomReadout();
      drawGraph();
    });
    $("zoom-fit").addEventListener("click", () => {
      fitCamera();
      drawGraph();
    });

    const simBtn = $("sim-toggle");
    simBtn.textContent = state.simRunning ? "Pause" : "Resume";
    simBtn.addEventListener("click", () => {
      state.simRunning = !state.simRunning;
      if (state.simRunning) state.simEnergy = Math.max(state.simEnergy, 0.4);
      simBtn.textContent = state.simRunning ? "Pause" : "Resume";
    });

    function reheatSimulation() {
      computeLayoutTargets();
      if (reducedMotion.matches || !state.simRunning) {
        settleLayout(90);
        fitCamera();
        drawGraph();
      } else {
        state.simEnergy = 0.95;
      }
    }

    $("sim-reheat").addEventListener("click", reheatSimulation);
    $("studio-reheat").addEventListener("click", reheatSimulation);

    reducedMotion.addEventListener("change", (ev) => {
      if (ev.matches) {
        state.simRunning = false;
        simBtn.textContent = "Resume";
      }
    });
  }

  function setupGraphStudioControls() {
    document.querySelectorAll('input[name="gravity-algo"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (!radio.checked) return;
        state.algorithm = radio.value;
        $("hud-algo-btn").textContent = ALGO_LABELS[state.algorithm] || state.algorithm;
        computeLayoutTargets();
        if (reducedMotion.matches || !state.simRunning) {
          settleLayout(110);
          fitCamera();
          drawGraph();
        } else {
          settleLayout(40);
          state.simEnergy = 0.85;
          fitCamera();
          drawGraph();
        }
        announce(`Layout switched to ${ALGO_LABELS[state.algorithm]}`);
      });
    });

    document.querySelectorAll('input[name="edge-style"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (radio.checked) {
          state.graphOpts.edgeStyle = radio.value;
          drawGraph();
        }
      });
    });

    document.querySelectorAll('input[name="focus-hops"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        if (radio.checked) {
          state.graphOpts.focusHops = radio.value;
          drawGraph();
        }
      });
    });

    $("opt-edges").addEventListener("change", (ev) => {
      state.graphOpts.showEdges = ev.target.checked;
      drawGraph();
    });
    $("opt-arrows").addEventListener("change", (ev) => {
      state.graphOpts.showArrow = ev.target.checked;
      drawGraph();
    });
    $("opt-orphans").addEventListener("change", (ev) => {
      state.graphOpts.showOrphans = ev.target.checked;
      drawGraph();
    });
    $("opt-unresolved").addEventListener("change", (ev) => {
      state.graphOpts.hideUnresolved = ev.target.checked;
      drawGraph();
    });
    $("opt-labels").addEventListener("change", (ev) => {
      state.graphOpts.alwaysLabels = ev.target.checked;
      drawGraph();
    });

    function nudgePhysics() {
      state.simEnergy = 0.65;
      if (!state.simRunning) {
        settleLayout(25);
        drawGraph();
      }
    }

    $("opt-center").addEventListener("input", (ev) => {
      state.graphOpts.centerStrength = Number(ev.target.value);
      $("val-center").textContent = state.graphOpts.centerStrength.toFixed(2);
      nudgePhysics();
    });
    $("opt-repel").addEventListener("input", (ev) => {
      state.graphOpts.repelStrength = Number(ev.target.value);
      $("val-repel").textContent = ev.target.value;
      nudgePhysics();
    });
    $("opt-link-strength").addEventListener("input", (ev) => {
      state.graphOpts.linkStrength = Number(ev.target.value);
      $("val-link-strength").textContent = state.graphOpts.linkStrength.toFixed(2);
      nudgePhysics();
    });
    $("opt-distance").addEventListener("input", (ev) => {
      state.graphOpts.linkDistance = Number(ev.target.value);
      $("val-distance").textContent = ev.target.value;
      nudgePhysics();
    });
    $("opt-edge-width").addEventListener("input", (ev) => {
      state.graphOpts.lineSizeMultiplier = Number(ev.target.value);
      $("val-edge-width").textContent = state.graphOpts.lineSizeMultiplier.toFixed(1);
      drawGraph();
    });
    $("opt-edge-opacity").addEventListener("input", (ev) => {
      state.graphOpts.edgeOpacity = Number(ev.target.value);
      $("val-edge-opacity").textContent = state.graphOpts.edgeOpacity.toFixed(2);
      drawGraph();
    });
    $("opt-node-scale").addEventListener("input", (ev) => {
      state.graphOpts.nodeSizeMultiplier = Number(ev.target.value);
      $("val-node-scale").textContent = state.graphOpts.nodeSizeMultiplier.toFixed(2);
      drawGraph();
    });

    $("graph-cfg-reset").addEventListener("click", () => {
      if (!state.data) return;
      initGraphOptsFromObsidian(state.data.obsidian.graph);
      computeLayoutTargets();
      settleLayout(140);
      fitCamera();
      drawGraph();
      announce("Restored graph physics from .obsidian config");
    });
  }

  /* Quick Switcher native <dialog> with ranked relevance and guaranteed Enter close */
  function scoreMatch(page, q) {
    if (!q) return 50;
    const title = page.title.toLowerCase();
    const slug = page.slug.toLowerCase();
    if (title === q || slug === q) return 100;
    if (title.startsWith(q) || slug.startsWith(q)) return 85;
    if (title.includes(q) || slug.includes(q)) return 70;
    if ((page.tags || []).some((t) => t.toLowerCase().includes(q))) return 50;
    if ((page.summary || "").toLowerCase().includes(q)) return 35;
    if (page.searchable.includes(q)) return 15;
    return 0;
  }

  function setupQuickSwitcher() {
    const dialog = $("switcher-dialog");
    const input = $("switcher-input");
    const list = $("switcher-results");
    if (!dialog || !input || !list) return;

    function chooseMatch(chosen) {
      if (!chosen) return;
      selectItem("page", chosen.slug, { updateHash: true, openReader: true, focusNode: true });
      if (dialog.open) dialog.close();
      /* Move focus into the reader so returning focus to #switcher-open cannot re-trigger on Enter. */
      requestAnimationFrame(() => {
        if (dialog.open) dialog.close();
        $("reader-main").focus({ preventScroll: true });
      });
    }

    function renderMatches() {
      if (!state.data) return;
      const q = input.value.trim().toLowerCase();
      const pages = Object.values(state.data.pages);
      const scored = [];
      for (const p of pages) {
        const score = scoreMatch(p, q);
        if (score > 0) scored.push({ page: p, score });
      }
      scored.sort((a, b) => b.score - a.score || a.page.title.localeCompare(b.page.title));
      const matches = scored.slice(0, 30).map((s) => s.page);
      state.switcherMatches = matches;
      state.switcherIndex = 0;

      if (matches.length === 0) {
        list.innerHTML = '<li class="link-snippet">No matching pages.</li>';
        return;
      }
      list.innerHTML = "";
      matches.forEach((p, idx) => {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.role = "option";
        btn.className = "switcher-item" + (idx === 0 ? " is-active" : "");
        btn.innerHTML = `<span class="switcher-item-title">${escapeHtml(p.title)}</span>`
          + `<span class="switcher-item-sub">${escapeHtml(p.kind_heading)} · ${escapeHtml(p.slug)}</span>`;
        btn.addEventListener("click", () => chooseMatch(p));
        li.appendChild(btn);
        list.appendChild(li);
      });
    }

    let suppressReopenUntil = 0;

    function openSwitcher() {
      if (Date.now() < suppressReopenUntil) return;
      input.value = "";
      renderMatches();
      if (!dialog.open) dialog.showModal();
      input.focus();
    }

    $("switcher-open").addEventListener("click", openSwitcher);
    $("switcher-close").addEventListener("click", () => dialog.close());
    input.addEventListener("input", renderMatches);
    input.addEventListener("keydown", (ev) => {
      const items = list.querySelectorAll(".switcher-item");
      if (ev.key === "Enter") {
        ev.preventDefault();
        ev.stopPropagation();
        suppressReopenUntil = Date.now() + 250;
        chooseMatch(state.switcherMatches[state.switcherIndex]);
        return;
      }
      if (items.length === 0) return;
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        state.switcherIndex = (state.switcherIndex + 1) % items.length;
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        state.switcherIndex = (state.switcherIndex - 1 + items.length) % items.length;
      } else {
        return;
      }
      items.forEach((el, idx) => el.classList.toggle("is-active", idx === state.switcherIndex));
    });

    document.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        openSwitcher();
        return;
      }
      if (ev.key === "Escape" && !dialog.open) {
        if (state.rightDrawer !== "none") {
          state.rightDrawer = "none";
          syncDrawerState();
          drawGraph();
        } else if (compactMedia.matches && state.explorerOpen) {
          openExplorer(false);
        }
        return;
      }
      if (ev.ctrlKey || ev.metaKey || ev.altKey || dialog.open) return;
      const tag = document.activeElement ? document.activeElement.tagName : "";
      if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;
      if (ev.key === "/") {
        ev.preventDefault();
        openSwitcher();
      } else if (ev.key === "[") {
        ev.preventDefault();
        openExplorer(!state.explorerOpen);
      } else if (ev.key === "]") {
        ev.preventDefault();
        setRightDrawer("reader");
      } else if (ev.key.toLowerCase() === "g") {
        ev.preventDefault();
        setRightDrawer("studio");
      }
    });
  }

  function setupSearchAndLive() {
    const input = $("page-search");
    const clearBtn = $("clear-search");
    input.addEventListener("input", () => {
      state.search = input.value;
      clearBtn.hidden = !input.value;
      renderExplorer();
      drawGraph();
    });
    clearBtn.addEventListener("click", () => {
      input.value = "";
      state.search = "";
      clearBtn.hidden = true;
      renderExplorer();
      drawGraph();
      input.focus();
    });
    $("reset-groups").addEventListener("click", () => {
      state.activeGroups = new Set(state.nodes.map((n) => n.group));
      renderGroupChips();
      renderExplorer();
      drawGraph();
    });
    $("explorer-reset-btn").addEventListener("click", () => {
      input.value = "";
      state.search = "";
      clearBtn.hidden = true;
      state.activeGroups = new Set(state.nodes.map((n) => n.group));
      renderGroupChips();
      renderExplorer();
      drawGraph();
    });
    $("retry-btn").addEventListener("click", () => loadVault({ preserveCamera: true }));
    $("brand-home").addEventListener("click", (ev) => {
      ev.preventDefault();
      state.focusNodeId = null;
      $("hud-clear-focus").hidden = true;
      fitCamera();
      drawGraph();
    });

    const liveBtn = $("live-toggle");
    liveBtn.addEventListener("click", () => {
      state.live = !state.live;
      liveBtn.setAttribute("aria-pressed", String(state.live));
      $("live-label").textContent = state.live ? "Live" : "Paused";
    });

    setInterval(async () => {
      if (!state.live || document.hidden) return;
      try {
        const resp = await fetch("/api/fingerprint", { cache: "no-store" });
        if (!resp.ok) return;
        const { fingerprint } = await resp.json();
        if (fingerprint && fingerprint !== state.fingerprint) {
          await loadVault({ preserveCamera: true });
          announce("Vault updated from disk.");
        }
      } catch {
        /* Transient polling failures surface on user retry or reload. */
      }
    }, 4000);
  }

  function animationLoop() {
    if (state.simRunning && state.simEnergy > 0.006) {
      stepPhysics(state.simEnergy);
      state.simEnergy *= 0.984;
      drawGraph();
    }
    requestAnimationFrame(animationLoop);
  }

  window.addEventListener("resize", () => {
    resizeCanvas();
    fitCamera();
    drawGraph();
  });

  window.addEventListener("hashchange", () => {
    if (!state.data) return;
    const found = readHashSelection(state.data);
    if (found) selectItem(found.kind, found.id, { updateHash: false, openReader: true, focusNode: true });
  });

  setupThemeAndDrawers();
  wireTabGroup('.tab-bar [role="tab"]');
  wireTabGroup('.studio-tabs [role="tab"]');
  setupCanvasInteraction();
  setupGraphStudioControls();
  setupQuickSwitcher();
  setupSearchAndLive();
  resizeCanvas();
  loadVault().then(() => requestAnimationFrame(animationLoop));
})();
"""
