"""HTML document shell for the read-only localhost vault viewer."""

from __future__ import annotations

import html

from llm_wiki.state import Wiki

THEME_JS = """(function () {
  "use strict";
  try {
    var t = localStorage.getItem("llm-wiki-viewer-theme");
    var allowed = { paper: "light", vellum: "light", midnight: "dark", graphite: "dark" };
    if (t && Object.prototype.hasOwnProperty.call(allowed, t)) {
      document.documentElement.dataset.theme = t;
      document.querySelector('meta[name="color-scheme"]').content = allowed[t];
    } else if (window.matchMedia("(prefers-color-scheme: dark)").matches) {
      document.documentElement.dataset.theme = "midnight";
    } else {
      document.documentElement.dataset.theme = "paper";
    }
  } catch (e) {
    document.documentElement.dataset.theme = "paper";
  }
})();
"""

_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="color-scheme" content="light dark">
  <script src="/theme.js"></script>
  <title>{name} | llm-wiki viewer</title>
  <link rel="stylesheet" href="/styles.css">
  <script src="/app.js" defer></script>
</head>
<body data-explorer="open" data-right="reader">
  <a class="skip-link" href="#reader-main">Skip to page reader</a>

  <header class="topbar">
    <div class="topbar-left">
      <button id="explorer-toggle" class="icon-btn" type="button" aria-expanded="true"
              aria-controls="vault-sidebar" aria-label="Toggle vault explorer drawer">
        <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20" fill="none">
          <rect x="2.5" y="3.5" width="15" height="13" rx="2" stroke="currentColor" stroke-width="1.7"/>
          <path d="M7.5 3.5v13" stroke="currentColor" stroke-width="1.7"/>
        </svg>
        <span class="btn-label">Explorer</span>
      </button>

      <a class="brand" href="#home" id="brand-home">
        <svg class="brand-mark" aria-hidden="true" width="28" height="16" viewBox="0 0 32 18" fill="none">
          <rect x="1.5" y="2.5" width="16" height="13" rx="6.5" stroke="currentColor" stroke-width="2.2"/>
          <rect x="14.5" y="2.5" width="16" height="13" rx="6.5" stroke="var(--accent)" stroke-width="2.2"/>
        </svg>
        <span class="brand-name">{name}</span>
      </a>

      <span id="vault-stats" class="meta-pill" aria-live="polite">Loading vault...</span>
      <span id="custody-pill" class="custody-badge" hidden></span>
    </div>

    <div class="topbar-right">
      <button id="switcher-open" class="icon-btn" type="button" aria-label="Quick open page">
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none">
          <circle cx="9" cy="9" r="5.8" stroke="currentColor" stroke-width="1.8"/>
          <path d="M13.5 13.5L17.5 17.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
        </svg>
        <span class="btn-label">Search</span>
        <kbd class="kbd-hint">/</kbd>
      </button>

      <button id="studio-toggle" class="icon-btn" type="button" aria-expanded="false"
              aria-controls="graph-studio" aria-label="Toggle graph studio drawer">
        <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20" fill="none">
          <path d="M3 5.5h14M3 10h14M3 14.5h14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>
          <circle cx="7" cy="5.5" r="2" fill="var(--sheet)" stroke="currentColor" stroke-width="1.6"/>
          <circle cx="13" cy="10" r="2" fill="var(--sheet)" stroke="currentColor" stroke-width="1.6"/>
          <circle cx="9" cy="14.5" r="2" fill="var(--sheet)" stroke="currentColor" stroke-width="1.6"/>
        </svg>
        <span class="btn-label">Studio</span>
      </button>

      <button id="reader-toggle" class="icon-btn" type="button" aria-expanded="true"
              aria-controls="reader-drawer" aria-label="Toggle page reader drawer">
        <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20" fill="none">
          <rect x="2.5" y="3.5" width="15" height="13" rx="2" stroke="currentColor" stroke-width="1.7"/>
          <path d="M12.5 3.5v13" stroke="currentColor" stroke-width="1.7"/>
        </svg>
        <span class="btn-label">Reader</span>
      </button>

      <button id="live-toggle" class="icon-btn" type="button" aria-pressed="true"
              aria-label="Toggle automatic live refresh">
        <span class="live-dot" aria-hidden="true"></span>
        <span id="live-label" class="btn-label">Live</span>
      </button>

      <button id="theme-toggle" class="icon-btn theme-btn" type="button" aria-label="Switch light or dark theme">
        <span class="theme-to-dark">
          <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20" fill="none">
            <path d="M15.8 12.6A6.5 6.5 0 0 1 7.4 4.2a6.5 6.5 0 1 0 8.4 8.4Z"
                  stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>
          </svg>
        </span>
        <span class="theme-to-light">
          <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20" fill="none">
            <circle cx="10" cy="10" r="3.6" stroke="currentColor" stroke-width="1.7"/>
            <path d="M10 2.2v2.2M10 15.6v2.2M2.2 10h2.2M15.6 10h2.2M4.5 4.5l1.6 1.6M13.9 13.9l1.6 1.6
                     M15.5 4.5l-1.6 1.6M6.1 13.9l-1.6 1.6"
                  stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>
          </svg>
        </span>
      </button>
    </div>
  </header>

  <div id="error-banner" class="error-banner" role="alert" hidden>
    <span id="error-text">Unable to reach the local llm-wiki server.</span>
    <button id="retry-btn" class="btn-small" type="button">Retry</button>
  </div>

  <div class="workspace" id="workspace">
    <!-- Full-bleed interactive graph canvas stage -->
    <section id="graph-pane" class="graph-stage" aria-label="Interactive knowledge graph">
      <div class="canvas-stage" id="canvas-stage">
        <canvas id="graph-canvas" role="img"
                aria-label="Citation graph of wiki pages. Use Explorer or Search to navigate by keyboard."></canvas>

        <div id="graph-empty" class="graph-empty" hidden>
          <h2>No pages in the graph yet</h2>
          <p>Add sources with <code>llm-wiki add</code> and ingest them with <code>/wiki-ingest</code> or
            <code>llm-wiki batch run</code>. This view updates automatically once pages are committed.</p>
        </div>

        <div id="hover-card" class="hover-card" hidden aria-hidden="true"></div>

        <!-- Minimal floating HUD anchored at bottom center of unobstructed canvas -->
        <div class="canvas-hud" id="canvas-hud" role="toolbar" aria-label="Graph viewport controls">
          <button id="zoom-out" class="hud-btn" type="button" aria-label="Zoom out">-</button>
          <button id="zoom-fit" class="hud-btn hud-zoom-readout" type="button"
                  aria-label="Fit graph to view">Fit</button>
          <button id="zoom-in" class="hud-btn" type="button" aria-label="Zoom in">+</button>
          <span class="hud-sep" aria-hidden="true"></span>
          <button id="sim-toggle" class="hud-btn" type="button">Pause</button>
          <button id="sim-reheat" class="hud-btn" type="button">Reheat</button>
          <span class="hud-sep" aria-hidden="true"></span>
          <button id="hud-algo-btn" class="hud-btn hud-algo" type="button"
                  aria-label="Change gravity algorithm">Obsidian Force</button>
          <button id="hud-clear-focus" class="hud-btn hud-clear" type="button" hidden>All edges</button>
        </div>
      </div>
    </section>

    <!-- Click-away scrim for narrow viewport drawers -->
    <div id="drawer-backdrop" class="drawer-backdrop" hidden></div>

    <!-- Left Slide-In / Slide-Out Drawer: Vault Explorer -->
    <aside id="vault-sidebar" class="drawer drawer-left" aria-label="Vault explorer">
      <div class="drawer-bar">
        <span class="drawer-heading">Explorer</span>
        <button id="explorer-close" class="tool-btn" type="button" aria-label="Close explorer drawer">Close</button>
      </div>

      <div class="sidebar-head">
        <search class="search-field">
          <label class="field-label" for="page-search">Filter pages</label>
          <div class="search-box">
            <input id="page-search" type="search" placeholder="Title, tag, or text..." autocomplete="off">
            <button id="clear-search" class="clear-btn" type="button" hidden aria-label="Clear filter">Clear</button>
          </div>
        </search>

        <div class="legend-wrap" id="legend-wrap">
          <div class="rail-heading">
            <span>Obsidian groups</span>
            <button id="reset-groups" class="text-btn" type="button" hidden>Show all</button>
          </div>
          <div id="group-chips" class="group-chips" role="group" aria-label="Filter by page group"></div>
        </div>
      </div>

      <nav class="explorer-nav" aria-label="Pages and vault files">
        <div id="explorer-empty" class="panel-state" hidden>
          <p id="explorer-empty-text">No pages match this filter.</p>
          <button id="explorer-reset-btn" class="btn-small" type="button">Reset filters</button>
        </div>
        <div id="explorer-groups"></div>
      </nav>
    </aside>

    <!-- Right Slide-In / Slide-Out Drawer: Graph Studio (Gravity, Edges, Background Theme) -->
    <aside id="graph-studio" class="drawer drawer-right drawer-studio" aria-label="Graph display and gravity studio">
      <div class="drawer-bar">
        <div class="drawer-title-stack">
          <span class="drawer-heading">Graph studio</span>
          <span id="graph-source-note" class="muted-note"></span>
        </div>
        <button id="studio-close" class="tool-btn" type="button" aria-label="Close graph studio">Close</button>
      </div>

      <div class="studio-tabs" role="tablist" aria-label="Graph studio sections">
        <button type="button" role="tab" id="stab-gravity" aria-selected="true"
                aria-controls="spanel-gravity">Gravity</button>
        <button type="button" role="tab" id="stab-edges" aria-selected="false"
                aria-controls="spanel-edges">Edges</button>
        <button type="button" role="tab" id="stab-canvas" aria-selected="false"
                aria-controls="spanel-canvas">Canvas</button>
      </div>

      <div class="studio-body">
        <!-- Gravity Algorithms & Physics Panel -->
        <div id="spanel-gravity" class="studio-panel" role="tabpanel" aria-labelledby="stab-gravity">
          <fieldset class="choice-fieldset">
            <legend>Gravity algorithm</legend>
            <label class="choice-card">
              <input type="radio" name="gravity-algo" value="force" checked>
              <span class="choice-copy">
                <strong>Obsidian Force</strong>
                <span>Repulsion, spring links, and radial center pull</span>
              </span>
            </label>
            <label class="choice-card">
              <input type="radio" name="gravity-algo" value="cluster">
              <span class="choice-copy">
                <strong>Cluster Gravity</strong>
                <span>Separate gravity wells per Obsidian color group</span>
              </span>
            </label>
            <label class="choice-card">
              <input type="radio" name="gravity-algo" value="radial">
              <span class="choice-copy">
                <strong>Radial Hub</strong>
                <span>Concentric hop-distance orbits around focused page</span>
              </span>
            </label>
            <label class="choice-card">
              <input type="radio" name="gravity-algo" value="hierarchy">
              <span class="choice-copy">
                <strong>Knowledge Layers</strong>
                <span>Left-to-right flow: Source to Concept to Derived</span>
              </span>
            </label>
            <label class="choice-card">
              <input type="radio" name="gravity-algo" value="ring">
              <span class="choice-copy">
                <strong>Chord Ring</strong>
                <span>Grouped ring exposing cross-vault citation density</span>
              </span>
            </label>
          </fieldset>

          <div class="control-group">
            <label class="range-row" for="opt-center">
              <span>Center / well gravity <output id="val-center">0.18</output></span>
              <input type="range" id="opt-center" min="0.02" max="1.00" step="0.02" value="0.18">
            </label>
            <label class="range-row" for="opt-repel">
              <span>Repel force <output id="val-repel">18</output></span>
              <input type="range" id="opt-repel" min="4" max="40" step="1" value="18">
            </label>
            <label class="range-row" for="opt-link-strength">
              <span>Link strength <output id="val-link-strength">0.95</output></span>
              <input type="range" id="opt-link-strength" min="0.10" max="2.00" step="0.05" value="0.95">
            </label>
            <label class="range-row" for="opt-distance">
              <span>Link distance <output id="val-distance">250</output></span>
              <input type="range" id="opt-distance" min="60" max="420" step="10" value="250">
            </label>
          </div>

          <div class="studio-actions">
            <button id="studio-reheat" class="btn-small" type="button">Reheat simulation</button>
            <button id="graph-cfg-reset" class="text-btn" type="button">Reset to file</button>
          </div>
        </div>

        <!-- Connectivity Edges & Nodes Panel -->
        <div id="spanel-edges" class="studio-panel" role="tabpanel" aria-labelledby="stab-edges" hidden>
          <fieldset class="choice-fieldset">
            <legend>Edge geometry</legend>
            <div class="choice-row">
              <label class="choice-pill">
                <input type="radio" name="edge-style" value="curved" checked>
                <span>Curved arcs</span>
              </label>
              <label class="choice-pill">
                <input type="radio" name="edge-style" value="straight">
                <span>Straight lines</span>
              </label>
            </div>
          </fieldset>

          <fieldset class="choice-fieldset">
            <legend>Connectivity highlight</legend>
            <div class="choice-row">
              <label class="choice-pill">
                <input type="radio" name="focus-hops" value="1hop" checked>
                <span>1-Hop</span>
              </label>
              <label class="choice-pill">
                <input type="radio" name="focus-hops" value="2hop">
                <span>2-Hop</span>
              </label>
              <label class="choice-pill">
                <input type="radio" name="focus-hops" value="all">
                <span>All equal</span>
              </label>
            </div>
          </fieldset>

          <div class="edge-legend" aria-label="Edge color legend">
            <span><i class="edge-sample is-out" aria-hidden="true"></i>Outgoing</span>
            <span><i class="edge-sample is-in" aria-hidden="true"></i>Backlink</span>
            <span><i class="edge-sample is-mutual" aria-hidden="true"></i>Mutual</span>
            <span><i class="edge-sample is-unresolved" aria-hidden="true"></i>Unresolved</span>
          </div>

          <div class="control-group">
            <label class="toggle-row" for="opt-edges">
              <input type="checkbox" id="opt-edges" checked>
              <span>Show connectivity edges</span>
            </label>
            <label class="toggle-row" for="opt-arrows">
              <input type="checkbox" id="opt-arrows">
              <span>Show arrows on every edge</span>
            </label>
            <label class="toggle-row" for="opt-orphans">
              <input type="checkbox" id="opt-orphans" checked>
              <span>Show orphan pages</span>
            </label>
            <label class="toggle-row" for="opt-unresolved">
              <input type="checkbox" id="opt-unresolved">
              <span>Hide unresolved links</span>
            </label>
            <label class="toggle-row" for="opt-labels">
              <input type="checkbox" id="opt-labels">
              <span>Always show all labels</span>
            </label>
          </div>

          <div class="control-group">
            <label class="range-row" for="opt-edge-width">
              <span>Edge thickness <output id="val-edge-width">1.0</output></span>
              <input type="range" id="opt-edge-width" min="0.4" max="2.4" step="0.1" value="1.0">
            </label>
            <label class="range-row" for="opt-edge-opacity">
              <span>Resting edge opacity <output id="val-edge-opacity">0.55</output></span>
              <input type="range" id="opt-edge-opacity" min="0.15" max="1.00" step="0.05" value="0.55">
            </label>
            <label class="range-row" for="opt-node-scale">
              <span>Node scale <output id="val-node-scale">1.00</output></span>
              <input type="range" id="opt-node-scale" min="0.60" max="1.80" step="0.05" value="1.00">
            </label>
          </div>
        </div>

        <!-- Background Theming Display Panel -->
        <div id="spanel-canvas" class="studio-panel" role="tabpanel" aria-labelledby="stab-canvas" hidden>
          <fieldset class="choice-fieldset">
            <legend>Surface theme</legend>
            <div class="theme-grid">
              <label class="theme-card">
                <input type="radio" name="surface-theme" value="paper" checked>
                <span class="theme-preview theme-prev-paper" aria-hidden="true"></span>
                <span class="choice-copy">
                  <strong>Archival Paper</strong>
                  <span>Light editorial sheet</span>
                </span>
              </label>
              <label class="theme-card">
                <input type="radio" name="surface-theme" value="vellum">
                <span class="theme-preview theme-prev-vellum" aria-hidden="true"></span>
                <span class="choice-copy">
                  <strong>Warm Vellum</strong>
                  <span>Cream monograph tone</span>
                </span>
              </label>
              <label class="theme-card">
                <input type="radio" name="surface-theme" value="midnight">
                <span class="theme-preview theme-prev-midnight" aria-hidden="true"></span>
                <span class="choice-copy">
                  <strong>Midnight Ink</strong>
                  <span>Deep cobalt night</span>
                </span>
              </label>
              <label class="theme-card">
                <input type="radio" name="surface-theme" value="graphite">
                <span class="theme-preview theme-prev-graphite" aria-hidden="true"></span>
                <span class="choice-copy">
                  <strong>Obsidian Graphite</strong>
                  <span>Neutral dark studio</span>
                </span>
              </label>
            </div>
          </fieldset>

          <fieldset class="choice-fieldset">
            <legend>Canvas backdrop</legend>
            <div class="choice-row">
              <label class="choice-pill">
                <input type="radio" name="canvas-bg" value="dots" checked>
                <span>Dot matrix</span>
              </label>
              <label class="choice-pill">
                <input type="radio" name="canvas-bg" value="grid">
                <span>Archival grid</span>
              </label>
              <label class="choice-pill">
                <input type="radio" name="canvas-bg" value="radial">
                <span>Radial stage</span>
              </label>
              <label class="choice-pill">
                <input type="radio" name="canvas-bg" value="plain">
                <span>Clean sheet</span>
              </label>
            </div>
          </fieldset>
        </div>
      </div>
    </aside>

    <!-- Right Slide-In / Slide-Out Drawer: Page Reader & Inspector -->
    <div id="reader-drawer" class="drawer drawer-right drawer-reader">
      <div class="drawer-bar">
        <span class="drawer-heading">Page reader</span>
        <div class="drawer-bar-actions">
          <button id="reader-expand" class="tool-btn" type="button" aria-pressed="false">Wide</button>
          <button id="reader-close" class="tool-btn" type="button" aria-label="Close page reader">Close</button>
        </div>
      </div>

      <main id="reader-main" class="reader-pane" tabindex="-1">
        <div id="reader-loading" class="panel-state">
          <p>Loading vault pages and custody history...</p>
        </div>

        <div id="reader-empty" class="panel-state" hidden>
          <h1>This vault has no pages yet</h1>
          <p>Add a paper, article, or note with <code>llm-wiki add &lt;source&gt;</code>, then run
            <code>/wiki-ingest</code> or <code>llm-wiki batch run</code> to build verified Markdown pages.</p>
        </div>

        <article id="reader-article" class="reader-article" hidden>
          <header class="article-header">
            <div class="article-eyebrow">
              <span id="page-swatch" class="swatch" aria-hidden="true"></span>
              <span id="page-type-label" class="type-label"></span>
              <span id="page-path-label" class="path-label"></span>
            </div>
            <h1 id="page-title"></h1>
            <p id="page-summary" class="article-summary"></p>
            <div id="page-stale" class="stale-banner" hidden></div>
            <div class="article-meta">
              <div id="page-dates" class="meta-dates"></div>
              <div id="page-tags" class="tag-list"></div>
            </div>
          </header>

          <div id="page-body" class="prose"></div>

          <section class="inspector" aria-labelledby="inspector-heading">
            <h2 id="inspector-heading" class="sr-only">Page connections, outline, properties, and custody</h2>
            <div class="tab-bar" role="tablist" aria-label="Page inspector panels">
              <button type="button" role="tab" id="tab-links" aria-selected="true"
                      aria-controls="panel-links">Links <span id="count-links" class="tab-count">0</span></button>
              <button type="button" role="tab" id="tab-outline" aria-selected="false"
                      aria-controls="panel-outline">Outline <span id="count-outline" class="tab-count">0</span></button>
              <button type="button" role="tab" id="tab-props" aria-selected="false"
                      aria-controls="panel-props">Properties</button>
              <button type="button" role="tab" id="tab-custody" aria-selected="false"
                      aria-controls="panel-custody">Custody <span id="count-custody" class="tab-count">0</span></button>
            </div>

            <div id="panel-links" class="tab-panel" role="tabpanel" aria-labelledby="tab-links">
              <div class="links-columns">
                <div>
                  <h3>Backlinks</h3>
                  <ul id="backlinks-list" class="link-list"></ul>
                </div>
                <div>
                  <h3>Outgoing links</h3>
                  <ul id="outgoing-list" class="link-list"></ul>
                </div>
              </div>
            </div>

            <div id="panel-outline" class="tab-panel" role="tabpanel" aria-labelledby="tab-outline" hidden>
              <ol id="outline-list" class="outline-list"></ol>
            </div>

            <div id="panel-props" class="tab-panel" role="tabpanel" aria-labelledby="tab-props" hidden>
              <dl id="props-list" class="props-list"></dl>
            </div>

            <div id="panel-custody" class="tab-panel" role="tabpanel" aria-labelledby="tab-custody" hidden>
              <ol id="custody-list" class="custody-list"></ol>
            </div>
          </section>
        </article>
      </main>
    </div>
  </div>

  <footer class="statusbar">
    <span>Read-only local viewer for {name}</span>
    <span id="footer-config">Config: .obsidian/</span>
    <span class="status-keys"><code>[</code> explorer · <code>]</code> reader · <code>g</code> studio ·
      <code>/</code> search</span>
  </footer>

  <dialog id="switcher-dialog" class="switcher-dialog" closedby="any" aria-labelledby="switcher-heading">
    <div class="switcher-inner">
      <div class="switcher-head">
        <h2 id="switcher-heading">Quick open</h2>
        <button id="switcher-close" class="tool-btn" type="button" aria-label="Close quick open">Close</button>
      </div>
      <label class="field-label" for="switcher-input">Page title, slug, or tag</label>
      <input id="switcher-input" class="switcher-input" type="search"
             placeholder="Type to jump..." autocomplete="off">
      <ul id="switcher-results" class="switcher-results" role="listbox" aria-label="Matching pages"></ul>
    </div>
  </dialog>

  <div id="live-status" class="sr-only" aria-live="polite"></div>
</body>
</html>
"""


def render(wiki: Wiki) -> str:
    """Return the viewer HTML shell populated with the vault's escaped name."""
    return _TEMPLATE.format(name=html.escape(wiki.config.name))
