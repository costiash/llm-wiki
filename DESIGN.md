# Design Specification: llm-wiki Landing Page

## Design Read

Open-source research-tool landing page and interactive forensic dossier for engineers and technical researchers using Claude Code, in an Editorial Archival / Cobalt-on-Paper ledger language extending `src/llm_wiki/audit_style.py`, dial **ENERGY 3 / RHYTHM 3 / MOTION 2**.

## Dials

- **ENERGY 3**: Editorial confidence through oversized display serif typography, crisp asymmetric splits, museum-framed technical plates, and interactive forensic tools rather than neon effects or marketing hype.
- **RHYTHM 3**: Five visibly distinct full-bleed bands alternating `--sheet` and `--desk` surfaces, changing composition on every section (asymmetric split hero, wide tabbed workbench, tinted two-column calculation lab, magazine plate + exclusive disclosures, composer + skill matrix).
- **MOTION 2**: Purposeful, restrained motion: a top-edge scroll-progress thread (`animation-timeline: scroll()` with JS fallback) and gentle scroll-entry rises (`animation-timeline: view()`) strictly gated under `prefers-reduced-motion: no-preference`. No idle pulse loops.

## Decision Rationales

- **Palette**: Extends `src/llm_wiki/audit_style.py` so the landing page and generated audit reports look like one instrument; `#f8f9fc` light sheet matches the paper ground of both custom editorial plates directly.
- **Single Accent**: Cobalt carries every active control, link, and verified chain link; amber (`--care-*`) marks caveats and registration points; brick-red (`--gap`) appears strictly for tampered, failed, or critical states.
- **Typography**: System-installed editorial serif (`Charter` / `Iowan Old Style` / `Georgia`) for display and headings, humanist sans for UI and tables, and monospace strictly for code, file paths, and hashes. Zero external font CDNs avoids render blocking and matches the tool's offline philosophy.
- **Identity Motif**: Interlocking verification-chain links (closed cobalt ovals for verified records; dashed brick-red oval for a broken link) paired with hairline folio dividers and subtle amber registration dots tie directly to `audit_style.py` and the bespoke plates.
- **Layout Rhythm**: Asymmetric editorial bands separated by surface tint and single hairline rules avoid template bento grids and card-inside-card nesting while foregrounding real interactive mechanics (vault inspector, hash-chain simulator, Poisson doubt lab, install composer).
- **Custom Artwork**: Two text-free archival print plates (`hero-dossier` and `custody-chain`) are framed in crisp museum-plate containers (`#f8f9fc` mat with subtle archival border and `Plate I` / `Plate II` caption) so dark mode never inverts or washes out the line work.
- **Motion**: Scroll-linked progress and entry reveals use native CSS timelines with safe static defaults (`opacity: 1`) so content never hides when timelines or motion are disabled.
- **Zero-Build Stack**: Semantic HTML5, layered modern CSS (`@layer`), and dependency-free vanilla JS mirror the repository's zero-runtime-dependency Python design and deploy cleanly to GitHub Pages.

## Verified Color Tokens

All foreground/background pairs were verified with `antislop-human/contrast-check.py` (normal text >= 4.5:1, non-text UI borders >= 3.0:1).

### Light Theme (`#f8f9fc` sheet)

| Token | Value | Role / Verified Contrast |
|---|---|---|
| `--sheet` | `#f8f9fc` | Primary reading surface, matches editorial plate paper |
| `--desk` | `#e6ebf8` | Full-bleed tinted section surface |
| `--well` | `#eef2fa` | Code blocks and inset specification surfaces |
| `--ink` | `#141a33` | Primary text (16.28:1 sheet, 14.37:1 desk, 15.28:1 well) |
| `--ink-soft` | `#434b72` | Secondary text and captions (8.02:1 sheet, 7.08:1 desk, 7.52:1 well) |
| `--accent` | `#2438c9` | Links, active controls, primary buttons on sheet (8.03:1; `#ffffff` on accent 8.45:1) |
| `--accent-desk` | `#1e30b5` | Links and active markers on desk/well (8.21:1 desk, 8.72:1 well) |
| `--on-accent` | `#ffffff` | Text on solid cobalt controls |
| `--care-ink` | `#6b4300` | Caveat label text on `--care-wash` (7.67:1) |
| `--care-wash` | `#fff1c2` | Caveat band background |
| `--care-mark` | `#f2b21b` | Decorative amber registration dots and markers only |
| `--gap` | `#a8231b` | Tampered, failed, or critical status text (6.83:1 sheet, 6.03:1 desk, 6.41:1 well) |
| `--border` | `#747fa6` | Non-text control borders on sheet (3.74:1) |
| `--border-strong` | `#5c668f` | Emphasized control borders and focus/desk UI rules (4.69:1 desk, 5.32:1 sheet) |
| `--rule-hair` | `#cbd3e8` | Decorative ledger dividers between rows |

### Dark Theme (`#0c1021` sheet)

| Token | Value | Role / Verified Contrast |
|---|---|---|
| `--sheet` | `#0c1021` | Primary dark reading surface |
| `--desk` | `#151c36` | Full-bleed dark tinted section surface |
| `--well` | `#1b2342` | Dark code blocks and inset surfaces |
| `--ink` | `#eef1fb` | Primary dark text (16.74:1 sheet, 14.87:1 desk, 13.63:1 well) |
| `--ink-soft` | `#a9b3d6` | Secondary dark text (9.09:1 sheet, 8.08:1 desk, 7.40:1 well) |
| `--accent` | `#94a7ff` | Dark links, active controls, primary buttons (8.30:1; `#0c1021` on accent 8.30:1) |
| `--accent-desk` | `#a0b1ff` | Dark links and active markers on desk/well (8.17:1 desk, 7.49:1 well) |
| `--on-accent` | `#0c1021` | Text on solid light-cobalt controls in dark mode |
| `--care-ink` | `#f6cf6b` | Dark caveat label text on `--care-wash` (10.54:1) |
| `--care-wash` | `#2a220e` | Dark caveat wash |
| `--care-mark` | `#f2b21b` | Decorative amber registration dots and markers only |
| `--gap` | `#ff9e92` | Dark tampered, failed, or critical text (9.50:1 sheet, 8.44:1 desk, 7.73:1 well) |
| `--border` | `#5c6996` | Non-text control borders on sheet (3.52:1) |
| `--border-strong` | `#6d7ba8` | Emphasized control borders (4.54:1 sheet, 4.04:1 desk, 3.70:1 well) |
| `--rule-hair` | `#2a345a` | Decorative dark ledger dividers |

### Museum Plate Frame (Theme-Invariant)

Both custom illustrations sit on `#f8f9fc` paper. In both light and dark themes, `--plate-ground: #f8f9fc`, `--plate-ink: #141a33`, `--plate-ink-soft: #434b72`, `--plate-border` (`#747fa6` light, `#6d7ba8` dark), and `--plate-inner: #d4dbec` preserve ink fidelity without inversion.

## Typography

- **Display / Headings**: `Charter, "Iowan Old Style", "Palatino Linotype", Georgia, serif` (weight `650`, tight tracking `-0.02em`, `line-height: 1.08` to `1.18`, `text-wrap: balance`).
- **UI / Tables / Controls**: `"Segoe UI Variable Text", "SF Pro Text", "Helvetica Neue", Cantarell, system-ui, sans-serif` (`font-variant-numeric: tabular-nums` on figures and tables).
- **Code / Paths / Hashes**: `ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, monospace` (strictly for real file paths, commands, JSON lines, and SHA-256 digests).
- **Fluid Scale (`max <= 2.5 * min` for 200% zoom safety)**:
  - `--text-h1`: `clamp(2.25rem, 1.55rem + 2.4vw, 3.75rem)`
  - `--text-h2`: `clamp(1.625rem, 1.25rem + 1.2vw, 2.375rem)`
  - `--text-h3`: `clamp(1.1875rem, 1.1rem + 0.35vw, 1.375rem)`
  - `--text-lead`: `clamp(1.0625rem, 1rem + 0.3vw, 1.25rem)`
  - `--text-body`: `1rem`
  - `--text-ui`: `0.9375rem`
  - `--text-meta`: `0.875rem`

## Spacing & Structure

- Base rhythm uses `0.25rem` increments (`--space-1` through `--space-8`), responsive container edge `clamp(1.125rem, 4.5vw, 4rem)`, maximum reading measure `42rem`, wide workbench width `76rem`.
- Minimum tap target: `44px x 44px` (`2.75rem`) on interactive buttons, tabs, links, checkboxes, radios, and disclosure summaries.
- No global `*` CSS reset; targeted resets inside `@layer base`.
- Layer order: `@layer tokens, base, layout, components, motion, utilities;`.
- Full `@media (forced-colors: active)` support using CSS system colors and border-based active tab indicators.

## Artwork Inventory (`site/assets/`)

| File | Format | Natural Size | Placement | Loading |
|---|---|---|---|---|
| `hero-dossier.webp` / `hero-dossier.jpg` | WebP / JPEG | `1152x864` (4:3) | Hero Plate I | `fetchpriority="high"`, eager |
| `custody-chain.webp` / `custody-chain.jpg` | WebP / JPEG | `1344x756` (16:9) | Protocol Plate II | `loading="lazy"` |
| `social-preview.png` | PNG | `1280x640` (2:1) | Open Graph / Twitter Card | Meta |
| `favicon.svg` | SVG | `32x32` viewBox | Site icon | Link |

## Interaction & State Coverage

- **Navbar**: `ResizeObserver` `is-wide` switch with native `popover="auto"` menu on narrow viewports.
- **Theme Toggle**: Two-state sun/moon control reading `<meta name="color-scheme">` via CSS `:has()` with `localStorage` persistence (inside `try/catch`), cross-tab `storage` sync, and revert-to-system behavior when matching OS preference.
- **Architecture Tabs**: Keyboard-navigable ARIA tabs (`ArrowLeft`, `ArrowRight`, `Home`, `End`), `hidden="until-found"`, and `beforematch` reveal.
- **Vault Inspector**: Interactive directory ledger with scope filter (`All paths`, `Read-only for project`, `Tool-only writes`) and honest empty-state notice.
- **Custody Hash-Chain Simulator**: Clean, tampered (unrecorded edit breaking `before`/`after` and `prev` hashes), and empty-vault states with icon + text diagnostics.
- **Doubt Score Lab**: Exact Lanczos log-gamma Poisson tail port of `src/llm_wiki/ask/doubt.py`, range controls, critical-finding checkbox, real presets, and December 2026 empirical table verbatim from `docs/doubt.md`.
- **Protocol Disclosures**: Exclusive native `<details name="protocol-pillars">` accordion with no headings inside `<summary>`.
- **Install Composer**: Generates exact `curl` or `gh repo clone` commands matching `install.sh` flags, validates `--dir`, and copies cleanly with clipboard fallback and `aria-live` status updates.
