"""Stylesheet for the read-only localhost vault viewer."""

from __future__ import annotations

CSS = """
@layer tokens, base, layout, components, motion, utilities;

@layer tokens {
  :root, :root[data-theme="paper"] {
    color-scheme: light;
    --sheet: #f8f9fc;
    --desk: #e6ebf8;
    --well: #eef2fa;
    --ink: #141a33;
    --ink-soft: #434b72;
    --accent: #2438c9;
    --on-accent: #ffffff;
    --border: #667299;
    --rule: #cfd7ee;
    --care-ink: #6b4300;
    --care-wash: #fff1c2;
    --care-mark: #f2b21b;
    --gap: #a8231b;
    --ok: #146342;
    --edge-in: #0f766e;
    --edge-mutual: #b45309;
    --hud-bg: rgba(248, 249, 252, 0.90);
    --drawer-shadow: 0 12px 32px rgba(20, 26, 51, 0.14);

    --font-serif: Charter, "Bitstream Charter", "Iowan Old Style", Georgia, serif;
    --font-sans: "Segoe UI Variable Text", "SF Pro Text", Cantarell, "Noto Sans", system-ui, sans-serif;
    --font-mono: ui-monospace, "SF Mono", "Cascadia Code", "JetBrains Mono", Menlo, Consolas, monospace;

    --radius-sm: 0.375rem;
    --radius-md: 0.625rem;
    --topbar-h: 3.35rem;
    --statusbar-h: 1.9rem;
  }

  :root[data-theme="vellum"] {
    color-scheme: light;
    --sheet: #faf6ee;
    --desk: #efe8d8;
    --well: #f4efe4;
    --ink: #1e1a14;
    --ink-soft: #52493b;
    --accent: #1d4ed8;
    --on-accent: #ffffff;
    --border: #736857;
    --rule: #ddd3bf;
    --care-ink: #663f00;
    --care-wash: #fcefc2;
    --care-mark: #d99b16;
    --gap: #a6241c;
    --ok: #156343;
    --edge-in: #0f766e;
    --edge-mutual: #a16207;
    --hud-bg: rgba(250, 246, 238, 0.92);
    --drawer-shadow: 0 12px 32px rgba(30, 26, 20, 0.14);
  }

  :root[data-theme="midnight"] {
    color-scheme: dark;
    --sheet: #0c1021;
    --desk: #151c36;
    --well: #1b2342;
    --ink: #eef1fb;
    --ink-soft: #a9b3d6;
    --accent: #94a7ff;
    --on-accent: #0c1021;
    --border: #7a88b8;
    --rule: #2a345a;
    --care-ink: #f6cf6b;
    --care-wash: #2a220e;
    --care-mark: #f2b21b;
    --gap: #ff9e92;
    --ok: #7de2b5;
    --edge-in: #5eead4;
    --edge-mutual: #fbbf24;
    --hud-bg: rgba(21, 28, 54, 0.88);
    --drawer-shadow: 0 14px 36px rgba(0, 0, 0, 0.45);
  }

  :root[data-theme="graphite"] {
    color-scheme: dark;
    --sheet: #111318;
    --desk: #1a1e26;
    --well: #222732;
    --ink: #f1f3f8;
    --ink-soft: #adb5c7;
    --accent: #8aaeff;
    --on-accent: #111318;
    --border: #7c8599;
    --rule: #2d3442;
    --care-ink: #f6cf6b;
    --care-wash: #2c2410;
    --care-mark: #eab308;
    --gap: #ff9e92;
    --ok: #7de2b5;
    --edge-in: #5eead4;
    --edge-mutual: #f5c156;
    --hud-bg: rgba(26, 30, 38, 0.90);
    --drawer-shadow: 0 14px 36px rgba(0, 0, 0, 0.50);
  }
}

@layer base {
  html, body, header, footer, aside, section, main, nav, article, div, dialog, search,
  fieldset, legend, ul, ol, li, dl, dt, dd, p, h1, h2, h3, h4, pre, code, blockquote,
  table, th, td, button, input, label, span, a, canvas {
    box-sizing: border-box;
  }

  html {
    block-size: 100%;
    text-size-adjust: 100%;
    accent-color: var(--accent);
  }

  body {
    margin: 0;
    block-size: 100dvb;
    background: var(--sheet);
    color: var(--ink);
    font: 0.9375rem/1.55 var(--font-sans);
    display: flex;
    flex-direction: column;
    overflow: clip;
  }

  h1, h2, h3, h4, p, ul, ol, dl, dd, pre, blockquote, fieldset {
    margin: 0;
  }

  fieldset {
    border: 0;
    padding: 0;
  }

  a {
    color: var(--accent);
    text-underline-offset: 0.18em;
  }

  a[href], button:not(:disabled), summary, label, input[type="checkbox"],
  input[type="radio"], input[type="range"], [role="tab"], [role="option"] {
    cursor: pointer;
  }

  button:disabled {
    cursor: not-allowed;
    opacity: 0.55;
  }

  button, input {
    font: inherit;
    color: inherit;
  }

  :focus-visible {
    outline: 3px solid var(--accent);
    outline-offset: 2px;
    border-radius: 0.25rem;
  }

  code, pre {
    font-family: var(--font-mono);
    font-size: 0.87em;
  }

  code {
    background: var(--well);
    padding: 0.1em 0.35em;
    border-radius: 0.25rem;
    overflow-wrap: anywhere;
  }

  pre {
    background: var(--well);
    padding: 0.85rem 1rem;
    border-radius: var(--radius-sm);
    overflow-x: auto;
    line-height: 1.5;
  }

  pre code {
    background: none;
    padding: 0;
  }

  .skip-link {
    position: absolute;
    inset-inline-start: 0.75rem;
    inset-block-start: -8rem;
    z-index: 60;
    background: var(--accent);
    color: var(--on-accent);
    padding: 0.5rem 0.9rem;
    border-radius: var(--radius-sm);
    text-decoration: none;
    font-weight: 600;
  }

  .skip-link:focus {
    inset-block-start: 0.5rem;
  }
}

@layer layout {
  .topbar {
    position: relative;
    z-index: 30;
    min-block-size: var(--topbar-h);
    background: var(--desk);
    border-block-end: 1px solid var(--border);
    padding: 0.35rem 0.75rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    flex: none;
  }

  .topbar-left, .topbar-right {
    display: flex;
    align-items: center;
    gap: 0.45rem;
    min-inline-size: 0;
  }

  .workspace {
    position: relative;
    flex: 1 1 auto;
    min-block-size: 0;
    overflow: clip;
    background: var(--sheet);
  }

  .graph-stage {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
  }

  .canvas-stage {
    position: relative;
    flex: 1 1 auto;
    min-block-size: 0;
    overflow: hidden;
    touch-action: none;
  }

  .drawer-backdrop {
    position: fixed;
    inset: var(--topbar-h) 0 var(--statusbar-h) 0;
    z-index: 22;
    background: rgba(12, 16, 33, 0.42);
  }

  .drawer-backdrop[hidden] {
    display: none;
  }

  /* Slide-in / slide-out drawers on left and right edges */
  .drawer {
    position: absolute;
    inset-block: 0;
    z-index: 25;
    display: flex;
    flex-direction: column;
    background: var(--sheet);
    box-shadow: var(--drawer-shadow);
    min-inline-size: 0;
    overflow: hidden;
  }

  .drawer-left {
    inset-inline-start: 0;
    inline-size: min(19rem, 88dvw);
    border-inline-end: 1px solid var(--border);
    transform: translateX(-104%);
    visibility: hidden;
    pointer-events: none;
  }

  body[data-explorer="open"] .drawer-left {
    transform: translateX(0);
    visibility: visible;
    pointer-events: auto;
  }

  .drawer-right {
    inset-inline-end: 0;
    border-inline-start: 1px solid var(--border);
    transform: translateX(104%);
    visibility: hidden;
    pointer-events: none;
  }

  .drawer-studio {
    inline-size: min(23rem, 92dvw);
    z-index: 27;
  }

  .drawer-reader {
    inline-size: min(35rem, 48dvw);
    z-index: 26;
  }

  body[data-reader-wide="true"] .drawer-reader {
    inline-size: min(56rem, 92dvw);
  }

  body[data-right="studio"] .drawer-studio,
  body[data-right="reader"] .drawer-reader {
    transform: translateX(0);
    visibility: visible;
    pointer-events: auto;
  }

  .reader-pane {
    flex: 1 1 auto;
    min-inline-size: 0;
    overflow-y: auto;
    overflow-x: hidden;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    padding: 1.25rem clamp(1rem, 2.6vw, 2.2rem) 2.5rem;
  }

  .statusbar {
    flex: none;
    z-index: 30;
    min-block-size: var(--statusbar-h);
    background: var(--desk);
    border-block-start: 1px solid var(--border);
    padding: 0.25rem 0.8rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem 1rem;
    font-size: 0.75rem;
    color: var(--ink-soft);
  }

  @media (max-width: 63.999rem) {
    .drawer {
      position: fixed;
      inset-block: var(--topbar-h) var(--statusbar-h);
    }

    .drawer-reader {
      inline-size: min(34rem, 94dvw);
    }
  }
}

@layer components {
  .brand {
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
    color: var(--ink);
    text-decoration: none;
    font: 700 1.02rem/1.2 var(--font-serif);
    min-block-size: 2.75rem;
    padding-inline: 0.25rem;
    white-space: nowrap;
  }

  .brand-name {
    overflow: hidden;
    text-overflow: ellipsis;
    max-inline-size: 13rem;
  }

  .meta-pill, .custody-badge {
    font-size: 0.78rem;
    color: var(--ink-soft);
    padding: 0.2rem 0.55rem;
    border-radius: var(--radius-sm);
    background: var(--sheet);
    border: 1px solid var(--rule);
    white-space: nowrap;
  }

  .custody-badge.is-ok {
    color: var(--ok);
    border-color: var(--ok);
  }

  .custody-badge.is-warn {
    color: var(--gap);
    border-color: var(--gap);
  }

  .icon-btn, .tool-btn, .btn-small, .hud-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 0.38rem;
    min-block-size: 2.4rem;
    min-inline-size: 2.4rem;
    padding: 0.3rem 0.65rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--sheet);
    color: var(--ink);
    font-size: 0.82rem;
    font-weight: 600;
    white-space: nowrap;
  }

  .icon-btn:hover, .tool-btn:hover, .btn-small:hover, .hud-btn:hover {
    background: var(--well);
  }

  .icon-btn:active, .tool-btn:active, .btn-small:active, .hud-btn:active,
  .group-chip:active, .tag-btn:active, .file-btn:active {
    background: var(--desk);
    border-color: var(--accent);
  }

  .icon-btn[aria-expanded="true"],
  .tool-btn[aria-pressed="true"] {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
  }

  .icon-btn[aria-expanded="true"] svg circle {
    fill: var(--accent);
  }

  .icon-btn[aria-pressed="true"] .live-dot {
    background: var(--ok);
  }

  .live-dot {
    inline-size: 0.5rem;
    block-size: 0.5rem;
    border-radius: 50%;
    background: var(--ink-soft);
  }

  .kbd-hint {
    font-family: var(--font-mono);
    font-size: 0.72rem;
    padding: 0.04rem 0.32rem;
    border: 1px solid var(--rule);
    border-radius: 0.25rem;
    color: var(--ink-soft);
  }

  .theme-to-light {
    display: none;
  }

  :root[data-theme="midnight"] .theme-to-dark,
  :root[data-theme="graphite"] .theme-to-dark {
    display: none;
  }

  :root[data-theme="midnight"] .theme-to-light,
  :root[data-theme="graphite"] .theme-to-light {
    display: inline-flex;
  }

  .error-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    padding: 0.55rem 1rem;
    background: var(--care-wash);
    color: var(--care-ink);
    border-block-end: 1px solid var(--care-mark);
    font-weight: 600;
    z-index: 31;
  }

  .error-banner[hidden] {
    display: none;
  }

  /* Drawer chrome */
  .drawer-bar {
    flex: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    padding: 0.55rem 0.85rem;
    background: var(--well);
    border-block-end: 1px solid var(--rule);
  }

  .drawer-bar-actions {
    display: flex;
    align-items: center;
    gap: 0.35rem;
  }

  .drawer-title-stack {
    display: flex;
    align-items: baseline;
    gap: 0.5rem;
    min-inline-size: 0;
  }

  .drawer-heading {
    font-weight: 700;
    font-size: 0.88rem;
  }

  .muted-note {
    font-size: 0.74rem;
    color: var(--ink-soft);
    font-family: var(--font-mono);
  }

  .tool-btn {
    min-block-size: 2.15rem;
    min-inline-size: 2.15rem;
    padding: 0.22rem 0.55rem;
    font-size: 0.78rem;
  }

  /* Floating Canvas HUD (single subtle backdrop-filter accent per R-10) */
  .canvas-hud {
    position: absolute;
    inset-block-end: 0.9rem;
    inset-inline-start: 50%;
    transform: translateX(-50%);
    z-index: 15;
    display: flex;
    align-items: center;
    flex-wrap: nowrap;
    gap: 0.3rem;
    padding: 0.35rem 0.45rem;
    border-radius: var(--radius-md);
    border: 1px solid var(--border);
    background: var(--hud-bg);
    backdrop-filter: blur(8px);
    box-shadow: var(--drawer-shadow);
    max-inline-size: calc(100% - 1.5rem);
    overflow-x: auto;
  }

  .hud-btn {
    flex: none;
    min-block-size: 2.2rem;
    min-inline-size: 2.2rem;
    padding: 0.22rem 0.55rem;
    font-size: 0.78rem;
    border-color: var(--rule);
  }

  .hud-zoom-readout {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    min-inline-size: 3.4rem;
  }

  .hud-algo {
    border-color: var(--accent);
    color: var(--accent);
  }

  .hud-clear {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
  }

  .hud-clear[hidden] {
    display: none;
  }

  .hud-sep {
    inline-size: 1px;
    block-size: 1.35rem;
    background: var(--rule);
    flex: none;
  }

  #graph-canvas {
    display: block;
    inline-size: 100%;
    block-size: 100%;
    cursor: grab;
  }

  #graph-canvas.is-dragging {
    cursor: grabbing;
  }

  .graph-empty {
    position: absolute;
    inset: 0;
    display: grid;
    place-content: center;
    text-align: center;
    gap: 0.6rem;
    padding: 2rem;
    max-inline-size: 32rem;
    margin-inline: auto;
  }

  .graph-empty[hidden] {
    display: none;
  }

  .hover-card {
    position: absolute;
    pointer-events: none;
    z-index: 16;
    max-inline-size: 19rem;
    padding: 0.65rem 0.8rem;
    background: var(--sheet);
    color: var(--ink);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    box-shadow: var(--drawer-shadow);
    font-size: 0.8125rem;
    line-height: 1.4;
  }

  .hover-card strong {
    display: block;
    font-family: var(--font-serif);
    font-size: 0.95rem;
    margin-block-end: 0.2rem;
  }

  .hover-card p {
    color: var(--ink-soft);
  }

  .hover-meta {
    margin-block-start: 0.35rem;
    font-family: var(--font-mono);
    font-size: 0.72rem;
    color: var(--accent);
  }

  /* Left Explorer Drawer internals */
  .sidebar-head {
    flex: none;
    padding: 0.75rem;
    border-block-end: 1px solid var(--rule);
    display: grid;
    gap: 0.7rem;
    min-inline-size: 0;
  }

  .search-field {
    display: grid;
    gap: 0.28rem;
    min-inline-size: 0;
  }

  .field-label {
    font-size: 0.78rem;
    font-weight: 700;
    color: var(--ink-soft);
  }

  .search-box {
    display: flex;
    gap: 0.3rem;
    align-items: center;
    min-inline-size: 0;
    inline-size: 100%;
  }

  .search-box input {
    flex: 1 1 0;
    inline-size: 0;
    min-inline-size: 0;
    min-block-size: 2.4rem;
    padding: 0.35rem 0.6rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--sheet);
  }

  .clear-btn, .text-btn {
    flex: none;
    border: 0;
    background: transparent;
    color: var(--accent);
    font-size: 0.8rem;
    font-weight: 600;
    padding: 0.25rem 0.45rem;
    min-block-size: 2.25rem;
  }

  .clear-btn[hidden], .text-btn[hidden] {
    display: none;
  }

  .rail-heading {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.78rem;
    font-weight: 700;
    color: var(--ink-soft);
    margin-block-end: 0.35rem;
  }

  .group-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
  }

  .group-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.22rem 0.5rem;
    min-block-size: 2.05rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--sheet);
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--ink);
  }

  .group-chip[aria-pressed="false"] {
    opacity: 0.48;
    text-decoration: line-through;
  }

  .swatch {
    display: inline-block;
    inline-size: 0.65rem;
    block-size: 0.65rem;
    border-radius: 50%;
    flex: none;
  }

  .explorer-nav {
    flex: 1 1 auto;
    min-inline-size: 0;
    overflow-y: auto;
    overflow-x: hidden;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    padding: 0.5rem 0.5rem 1.5rem;
  }

  .explorer-group + .explorer-group {
    margin-block-start: 0.85rem;
  }

  .group-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.78rem;
    font-weight: 700;
    color: var(--ink-soft);
    padding: 0.2rem 0.45rem;
  }

  .file-list {
    list-style: none;
    padding: 0;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 2px;
    min-inline-size: 0;
  }

  .file-list li {
    min-inline-size: 0;
  }

  .file-btn {
    inline-size: 100%;
    min-inline-size: 0;
    text-align: start;
    border: 0;
    border-inline-start: 3px solid transparent;
    background: transparent;
    color: var(--ink);
    padding: 0.45rem 0.5rem;
    min-block-size: 2.45rem;
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    display: flex;
    align-items: center;
    gap: 0.45rem;
    font-size: 0.85rem;
    line-height: 1.3;
  }

  .file-btn:hover {
    background: var(--well);
  }

  .file-btn[aria-current="page"] {
    background: var(--desk);
    border-inline-start-color: var(--accent);
    font-weight: 700;
  }

  .file-label {
    flex: 1 1 0;
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .file-degree {
    flex: none;
    font-family: var(--font-mono);
    font-size: 0.74rem;
    color: var(--ink-soft);
    font-variant-numeric: tabular-nums;
  }

  /* Graph Studio Drawer internals */
  .studio-tabs {
    flex: none;
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    border-block-end: 1px solid var(--rule);
    background: var(--sheet);
  }

  .studio-tabs [role="tab"] {
    position: relative;
    border: 0;
    background: transparent;
    color: var(--ink-soft);
    font-size: 0.84rem;
    font-weight: 700;
    min-block-size: 2.75rem;
    padding: 0.45rem 0.5rem;
  }

  .studio-tabs [role="tab"][aria-selected="true"] {
    color: var(--ink);
  }

  .studio-tabs [role="tab"][aria-selected="true"]::after {
    content: "";
    position: absolute;
    inset-inline: 0.5rem;
    inset-block-end: 0;
    border-block-end: 3px solid var(--accent);
  }

  .studio-body {
    flex: 1 1 auto;
    overflow-y: auto;
    overflow-x: hidden;
    padding: 0.9rem;
    display: grid;
    align-content: start;
    gap: 1rem;
  }

  .studio-panel {
    display: grid;
    gap: 1rem;
  }

  .studio-panel[hidden] {
    display: none;
  }

  .choice-fieldset {
    display: grid;
    gap: 0.45rem;
  }

  .choice-fieldset legend {
    font-size: 0.78rem;
    font-weight: 700;
    color: var(--ink-soft);
    margin-block-end: 0.25rem;
  }

  .choice-card, .theme-card {
    display: flex;
    align-items: center;
    gap: 0.65rem;
    padding: 0.55rem 0.7rem;
    border: 1px solid var(--rule);
    border-radius: var(--radius-sm);
    background: var(--well);
  }

  .choice-card:has(input:checked), .theme-card:has(input:checked),
  .choice-pill:has(input:checked) {
    border-color: var(--accent);
    background: var(--desk);
  }

  .choice-copy {
    display: grid;
    gap: 0.1rem;
    font-size: 0.8rem;
  }

  .choice-copy strong {
    font-size: 0.85rem;
    color: var(--ink);
  }

  .choice-copy span {
    color: var(--ink-soft);
    line-height: 1.3;
  }

  .choice-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem;
  }

  .choice-pill {
    flex: 1 1 auto;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 0.35rem;
    min-block-size: 2.4rem;
    padding: 0.3rem 0.6rem;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--sheet);
    font-size: 0.8rem;
    font-weight: 600;
  }

  .theme-grid {
    display: grid;
    gap: 0.45rem;
  }

  .theme-preview {
    inline-size: 1.75rem;
    block-size: 1.75rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    flex: none;
  }

  .theme-prev-paper {
    background: linear-gradient(135deg, #f8f9fc 55%, #2438c9 55%);
  }

  .theme-prev-vellum {
    background: linear-gradient(135deg, #faf6ee 55%, #1d4ed8 55%);
  }

  .theme-prev-midnight {
    background: linear-gradient(135deg, #0c1021 55%, #94a7ff 55%);
  }

  .theme-prev-graphite {
    background: linear-gradient(135deg, #111318 55%, #8aaeff 55%);
  }

  .edge-legend {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.4rem 0.7rem;
    padding: 0.55rem 0.7rem;
    border-radius: var(--radius-sm);
    background: var(--well);
    font-size: 0.78rem;
    color: var(--ink-soft);
  }

  .edge-legend span {
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
  }

  .edge-sample {
    display: inline-block;
    inline-size: 1.25rem;
    block-size: 0;
    border-block-start: 2.5px solid var(--accent);
  }

  .edge-sample.is-in {
    border-block-start-color: var(--edge-in);
  }

  .edge-sample.is-mutual {
    border-block-start-color: var(--edge-mutual);
  }

  .edge-sample.is-unresolved {
    border-block-start: 2px dashed var(--gap);
  }

  .control-group {
    display: grid;
    gap: 0.55rem;
    font-size: 0.84rem;
  }

  .toggle-row {
    display: flex;
    align-items: center;
    gap: 0.55rem;
    min-block-size: 2.25rem;
  }

  .range-row {
    display: grid;
    gap: 0.2rem;
  }

  .range-row span {
    display: flex;
    justify-content: space-between;
    font-size: 0.8rem;
    color: var(--ink-soft);
  }

  .range-row output {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    color: var(--ink);
  }

  .studio-actions {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    padding-block-start: 0.35rem;
    border-block-start: 1px solid var(--rule);
  }

  /* Reader Pane internals */
  .panel-state {
    padding: 2rem 1rem;
    color: var(--ink-soft);
    display: grid;
    gap: 0.75rem;
    justify-items: start;
    max-inline-size: 38rem;
  }

  .panel-state[hidden] {
    display: none;
  }

  .reader-article {
    max-inline-size: 46rem;
    margin-inline: auto;
    display: grid;
    gap: 1.35rem;
  }

  .reader-article[hidden] {
    display: none;
  }

  .article-header {
    display: grid;
    gap: 0.65rem;
    padding-block-end: 1rem;
    border-block-end: 1px solid var(--rule);
  }

  .article-eyebrow {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.45rem;
    font-size: 0.8125rem;
    color: var(--ink-soft);
  }

  .type-label {
    font-weight: 700;
    color: var(--ink);
  }

  .path-label {
    font-family: var(--font-mono);
    font-size: 0.78rem;
    overflow-wrap: anywhere;
  }

  .article-header h1 {
    font: 700 clamp(1.45rem, 1.2rem + 1vw, 2.05rem)/1.18 var(--font-serif);
    letter-spacing: -0.018em;
    text-wrap: balance;
  }

  .article-summary {
    font: 1.03rem/1.5 var(--font-serif);
    color: var(--ink-soft);
  }

  .stale-banner {
    background: var(--care-wash);
    color: var(--care-ink);
    border-inline-start: 3px solid var(--care-mark);
    padding: 0.55rem 0.85rem;
    border-radius: var(--radius-sm);
    font-size: 0.85rem;
    font-weight: 600;
  }

  .stale-banner[hidden] {
    display: none;
  }

  .article-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem 1rem;
  }

  .meta-dates {
    font-family: var(--font-mono);
    font-size: 0.75rem;
    color: var(--ink-soft);
  }

  .tag-list {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
  }

  .tag-btn {
    border: 1px solid var(--border);
    background: var(--well);
    color: var(--ink);
    border-radius: var(--radius-sm);
    padding: 0.15rem 0.5rem;
    min-block-size: 2rem;
    font-family: var(--font-mono);
    font-size: 0.75rem;
  }

  .tag-btn:hover {
    border-color: var(--accent);
    color: var(--accent);
  }

  .prose {
    font: 1.02rem/1.66 var(--font-serif);
    display: grid;
    gap: 1.1rem;
  }

  .page-section {
    display: grid;
    gap: 0.7rem;
  }

  .page-section h2 {
    font: 700 1.2rem/1.28 var(--font-sans);
    padding-block-start: 0.5rem;
    border-block-start: 1px solid var(--rule);
    color: var(--ink);
  }

  .prose h3, .prose h4 {
    font: 700 1rem/1.35 var(--font-sans);
    margin-block-start: 0.4rem;
  }

  .prose .list {
    list-style: none;
    padding: 0;
    display: grid;
    gap: 0.45rem;
  }

  .prose .list li {
    position: relative;
    padding-inline-start: 1.25em;
  }

  .prose .list li:not(.numbered)::before {
    content: "";
    position: absolute;
    inset-inline-start: 0.15em;
    inset-block-start: 0.65em;
    inline-size: 0.36em;
    block-size: 0.36em;
    border-radius: 50%;
    background: var(--accent);
  }

  .prose .list .numbered {
    padding-inline-start: 1.8em;
  }

  .prose .list .number {
    position: absolute;
    inset-inline-start: 0;
    font-family: var(--font-mono);
    font-size: 0.88em;
    color: var(--ink-soft);
  }

  .prose .in1 { margin-inline-start: 1.25em; }
  .prose .in2 { margin-inline-start: 2.5em; }
  .prose .in3 { margin-inline-start: 3.75em; }

  .prose blockquote {
    border-inline-start: 3px solid var(--border);
    padding-inline-start: 0.9rem;
    color: var(--ink-soft);
  }

  .prose .wide {
    overflow-x: auto;
  }

  .prose table {
    border-collapse: collapse;
    font: 0.875rem/1.45 var(--font-sans);
    inline-size: 100%;
  }

  .prose th, .prose td {
    padding: 0.45rem 0.75rem 0.45rem 0;
    border-block-end: 1px solid var(--rule);
    text-align: start;
    vertical-align: top;
  }

  .wikilink {
    font-family: var(--font-sans);
    font-size: 0.92em;
    font-weight: 600;
    color: var(--accent);
    text-decoration-thickness: 1px;
  }

  .wikilink.is-unresolved {
    color: var(--gap);
    text-decoration: underline dashed;
  }

  /* Inspector Tabs */
  .inspector {
    border-block-start: 2px solid var(--border);
    padding-block-start: 1rem;
    display: grid;
    gap: 1rem;
  }

  .tab-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 0.25rem;
    border-block-end: 1px solid var(--rule);
  }

  .tab-bar [role="tab"] {
    position: relative;
    border: 0;
    background: transparent;
    color: var(--ink-soft);
    font-size: 0.85rem;
    font-weight: 600;
    padding: 0.55rem 0.8rem;
    min-block-size: 2.75rem;
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
  }

  .tab-bar [role="tab"][aria-selected="true"] {
    color: var(--ink);
  }

  .tab-bar [role="tab"][aria-selected="true"]::after {
    content: "";
    position: absolute;
    inset-inline: 0;
    inset-block-end: -1px;
    border-block-end: 3px solid var(--accent);
  }

  .tab-count {
    font-family: var(--font-mono);
    font-size: 0.75rem;
    color: var(--ink-soft);
  }

  .tab-panel[hidden] {
    display: none;
  }

  .links-columns {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
    gap: 1.15rem;
  }

  .links-columns h3 {
    font-size: 0.84rem;
    color: var(--ink-soft);
    margin-block-end: 0.5rem;
  }

  .link-list, .outline-list, .custody-list {
    list-style: none;
    padding: 0;
    display: grid;
    gap: 0.45rem;
  }

  .link-card {
    padding: 0.55rem 0.7rem;
    border-radius: var(--radius-sm);
    background: var(--well);
    display: grid;
    gap: 0.2rem;
  }

  .link-card a {
    font-weight: 600;
    text-decoration: none;
  }

  .link-card a:hover {
    text-decoration: underline;
  }

  .link-snippet {
    font-size: 0.8rem;
    color: var(--ink-soft);
  }

  .outline-list a {
    display: inline-flex;
    align-items: center;
    min-block-size: 2.25rem;
    font-size: 0.9rem;
    text-decoration: none;
  }

  .outline-list a:hover {
    text-decoration: underline;
  }

  .props-list {
    display: grid;
    gap: 0.5rem;
  }

  .props-list div {
    display: grid;
    grid-template-columns: minmax(7.5rem, 10.5rem) minmax(0, 1fr);
    gap: 0.75rem;
    padding-block-end: 0.45rem;
    border-block-end: 1px solid var(--rule);
    font-size: 0.86rem;
  }

  .props-list dt {
    font-family: var(--font-mono);
    color: var(--ink-soft);
  }

  .props-list dd {
    overflow-wrap: anywhere;
  }

  .custody-item {
    padding: 0.65rem 0.8rem;
    border-inline-start: 3px solid var(--accent);
    background: var(--well);
    border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    display: grid;
    gap: 0.25rem;
    font-size: 0.84rem;
  }

  .custody-head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 0.4rem;
    font-weight: 700;
  }

  .custody-meta {
    font-family: var(--font-mono);
    font-size: 0.76rem;
    color: var(--ink-soft);
  }

  /* Quick Switcher Dialog */
  .switcher-dialog {
    padding: 0;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--sheet);
    color: var(--ink);
    box-shadow: var(--drawer-shadow);
    inline-size: min(36rem, calc(100dvw - 2rem));
    max-block-size: 76dvb;
  }

  .switcher-dialog::backdrop {
    background: rgba(12, 16, 33, 0.55);
  }

  .switcher-inner {
    padding: 1rem;
    display: grid;
    gap: 0.7rem;
  }

  .switcher-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .switcher-head h2 {
    font-size: 1rem;
  }

  .switcher-input {
    inline-size: 100%;
    min-block-size: 2.75rem;
    padding: 0.5rem 0.75rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--well);
  }

  .switcher-results {
    list-style: none;
    padding: 0;
    max-block-size: 46dvb;
    overflow-y: auto;
    display: grid;
    gap: 0.25rem;
  }

  .switcher-item {
    inline-size: 100%;
    text-align: start;
    border: 1px solid transparent;
    background: transparent;
    padding: 0.55rem 0.7rem;
    min-block-size: 2.75rem;
    border-radius: var(--radius-sm);
    display: grid;
    gap: 0.15rem;
  }

  .switcher-item:hover, .switcher-item.is-active {
    background: var(--desk);
    border-color: var(--accent);
  }

  .switcher-item-title {
    font-weight: 700;
    font-size: 0.9rem;
  }

  .switcher-item-sub {
    font-size: 0.78rem;
    color: var(--ink-soft);
    font-family: var(--font-mono);
  }
}

@layer motion {
  @media (prefers-reduced-motion: no-preference) {
    .drawer {
      transition:
        transform 240ms cubic-bezier(0.22, 1, 0.36, 1),
        inline-size 220ms cubic-bezier(0.22, 1, 0.36, 1),
        visibility 240ms;
    }

    .drawer-backdrop {
      transition: opacity 200ms ease-out;
    }

    .switcher-dialog[open] {
      opacity: 1;
      translate: 0 0;
      transition: opacity 160ms ease-out, translate 180ms cubic-bezier(0.22, 1, 0.36, 1);
    }

    @starting-style {
      .switcher-dialog[open] {
        opacity: 0;
        translate: 0 -10px;
      }
    }
  }
}

@layer utilities {
  .sr-only {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
    border: 0;
  }

  @media (max-width: 63.999rem), (pointer: coarse) {
    .icon-btn, .tool-btn, .btn-small, .hud-btn, .group-chip, .tag-btn,
    .file-btn, .clear-btn, .text-btn, .outline-list a, .toggle-row, .choice-pill {
      min-block-size: 2.75rem;
    }

    .icon-btn, .tool-btn, .hud-btn {
      min-inline-size: 2.75rem;
    }
  }

  @media (max-width: 56rem) {
    .meta-pill, .custody-badge, .status-keys {
      display: none;
    }
  }

  @media (max-width: 48rem) {
    .btn-label, .kbd-hint, .muted-note {
      display: none;
    }
  }

  @media (max-width: 36rem) {
    .topbar {
      padding: 0.3rem 0.45rem;
      gap: 0.3rem;
    }

    .topbar-left, .topbar-right {
      gap: 0.28rem;
    }

    .brand {
      gap: 0.3rem;
      font-size: 0.92rem;
      padding-inline: 0.1rem;
    }

    .brand-mark {
      inline-size: 1.35rem;
      block-size: auto;
    }

    .brand-name {
      max-inline-size: 6.4rem;
    }

    #live-toggle {
      display: none;
    }
  }

  @media (forced-colors: active) {
    .file-btn[aria-current="page"],
    .tab-bar [role="tab"][aria-selected="true"]::after,
    .studio-tabs [role="tab"][aria-selected="true"]::after {
      border-color: Highlight;
    }
    .drawer, .canvas-hud, .custody-item, .hover-card, .switcher-dialog {
      border: 1px solid CanvasText;
    }
  }
}
"""
