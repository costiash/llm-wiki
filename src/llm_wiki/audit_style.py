"""The looks of the page of an audit. Change the values between the two marks; the rules below only use their names."""

STYLE = """
/* The claim stays in sight while its proof goes by. A chain shows how much of it holds: closed links were checked, a
   broken one has no answer. Cobalt is the thread through the page, yellow only what to keep in mind, red only what is
   missing. A serif to read, a plain sans to find things. Only fonts the reader has: the page loads nothing. */
/* values:start */
@layer values, base, text, parts, wide, paper;
@layer values {
:root {
  color-scheme: light;
  --sheet: #fcfdff; /* what is read */
  --desk: #e0e6f7; /* what the claim stands on */
  --well: #eef1fa; /* code, and what lies deeper */
  --ink: #141a33;
  --ink-soft: #48507a;
  --line: #c9d1ea;
  --link: #2438c9;
  --thread: #2f49e8;
  --on-thread: #ffffff;
  --care: #6b4300;
  --care-wash: #fff1c2;
  --care-mark: #f2b21b;
  --gap: #a8231b;

  --read: Charter, "Bitstream Charter", "Sitka Text", "Iowan Old Style", "Source Serif 4", "Noto Serif", Cambria,
    Georgia, serif;
  --find: "Segoe UI Variable Text", "SF Pro Text", "Inter Tight", Cantarell, "Noto Sans", system-ui, sans-serif;
  --type: ui-monospace, "SF Mono", "Cascadia Code", "JetBrains Mono", "DejaVu Sans Mono", Menlo, Consolas, monospace;
  --size-label: .8125rem;
  --size-find: .9375rem;
  --size-read: 1.125rem;
  --size-lead: clamp(1.25rem, 1.15rem + .45vw, 1.5rem);
  --size-section: clamp(1.5rem, 1.35rem + .6vw, 1.875rem);
  --size-title: clamp(2rem, 1.55rem + 1.9vw, 3.125rem);
  --heavy: 650;
  --close: 1.12;
  --near: 1.4;
  --open: 1.62;

  --a: .25rem; --b: .5rem; --c: .75rem; --d: 1rem; --e: 1.5rem; --f: 2.25rem; --g: 3.5rem; --h: 4.75rem;
  --edge: clamp(1.125rem, 4.5vw, 4.5rem);
  --column: 44rem;
  --gutter: 2.75rem;
  --hair: 1px;
  --thick: 3px;
  --node: .8125rem;
  --corner: .625rem;
  --round: 99rem;
  --quick: 140ms;
}
/* at night; paper stays white */
@media screen and (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --sheet: #0d1224;
    --desk: #161d3a;
    --well: #1a2140;
    --ink: #e8ebf8;
    --ink-soft: #a9b2d3;
    --line: #2f3960;
    --link: #a9b7ff;
    --thread: #8fa1ff;
    --on-thread: #0d1224;
    --care: #f6cf6b;
    --care-wash: #2b2411;
    --gap: #ffab9e;
  }
}
}
/* values:end */

@layer base {
  *, ::before, ::after { box-sizing: border-box; margin: 0; }
  html { scroll-behavior: smooth; scroll-padding-top: var(--h); -webkit-text-size-adjust: 100%;
    text-size-adjust: 100%; }
  body { background: var(--sheet); color: var(--ink); font: var(--size-read)/var(--open) var(--read);
    overflow-wrap: break-word; }
  h1, h2 { font-weight: var(--heavy); line-height: var(--close); letter-spacing: -.018em; text-wrap: balance; }
  h2 { font-size: var(--size-section); }
  h3, h4 { font-size: var(--size-read); font-weight: var(--heavy); line-height: var(--near); }
  p, li { text-wrap: pretty; }
  p, li, h1, h2, h3, h4, th, td, summary span { unicode-bidi: plaintext; text-align: start; }
  a { color: var(--link); text-decoration-thickness: var(--hair); text-underline-offset: .18em; }
  a:hover { text-decoration-thickness: 2px; }
  :focus-visible { outline: var(--thick) solid var(--thread); outline-offset: 3px; border-radius: var(--a); }
  ::selection { background: var(--thread); color: var(--on-thread); }
}

/* What Claude and people wrote */
@layer text {
  .flow > * + * { margin-top: var(--d); }
  .flow > h4 { margin-top: var(--e); }
  code, pre { font-family: var(--type); font-size: .86em; }
  code { background: var(--well); border-radius: var(--a); padding: .12em .35em; overflow-wrap: anywhere; }
  pre { background: var(--well); border-radius: var(--corner); padding: var(--d); overflow-x: auto;
    line-height: var(--near); }
  blockquote { padding-left: var(--d); border-left: var(--thick) solid var(--line); color: var(--ink-soft); }
  hr { border: 0; border-top: var(--hair) solid var(--line); }
  .wide { overflow-x: auto; }
  table { border-collapse: collapse; font: var(--size-find)/var(--near) var(--find);
    font-variant-numeric: tabular-nums; }
  th, td { padding: var(--b) var(--e) var(--b) 0; border-bottom: var(--hair) solid var(--line); vertical-align: top; }
  .list { list-style: none; padding: 0; }
  .list li { position: relative; padding-left: 1.35em; }
  .list li + li { margin-top: var(--b); }
  .list li:not(.numbered)::before { content: ""; position: absolute; left: .1em; top: .68em; width: .36em;
    height: .36em; border-radius: var(--round); background: currentColor; opacity: .6; }
  .list .numbered { padding-left: 1.9em; }
  .list .number { position: absolute; left: 0; font-variant-numeric: tabular-nums; }
  .in1 { margin-left: 1.35em; } .in2 { margin-left: 2.7em; } .in3 { margin-left: 4.05em; } .in4 { margin-left: 5.4em; }
  .soft { color: var(--ink-soft); font: var(--size-label)/var(--near) var(--find); }
}

@layer parts {
  .skip { position: absolute; left: var(--d); top: -10rem; z-index: 3; padding: var(--b) var(--d);
    background: var(--thread); color: var(--on-thread); font-family: var(--find); border-radius: var(--corner); }
  .skip:focus { top: var(--d); }
  .label { font: var(--heavy) var(--size-label)/var(--near) var(--find); color: var(--link); }

  /* On a narrow screen the way stays on top and the claim goes by, so the frame around the two does not count. */
  .side { display: contents; }

  /* The claim: what was asked, what came out, and how far it holds */
  .claim { background: var(--desk); padding: var(--e) var(--edge) var(--f); }
  .from { font: var(--size-label)/var(--near) var(--find); color: var(--ink-soft); display: flex; flex-wrap: wrap;
    justify-content: space-between; gap: var(--a) var(--e); }
  .from strong { color: var(--ink); font-weight: var(--heavy); }
  .asked { margin-top: var(--f); max-width: var(--column); color: var(--ink-soft); }
  .asked .flow { font-size: 1rem; line-height: 1.5; }
  .asked .head { font-weight: var(--heavy); }
  .asked pre, .asked code { background: var(--sheet); }
  .asked .label { margin-bottom: var(--a); }
  .claim h1 { font-size: var(--size-title); margin-top: var(--d); max-width: 24ch; }
  .backing { margin-top: var(--e); font: var(--size-find)/var(--near) var(--find); color: var(--ink-soft);
    max-width: 30rem; }
  .backing strong { display: block; color: var(--ink); font-weight: var(--heavy); margin-block: var(--c) var(--a); }
  .chain { display: flex; flex-wrap: wrap; row-gap: var(--a); }
  .chain i { width: 2.625rem; height: 1.25rem; border: .25rem solid var(--gap); border-radius: var(--round); }
  .chain i:not(.full) { border-style: dashed; border-width: .1875rem; margin-left: var(--b); }
  .chain i:not(.full):first-child { margin-left: 0; }
  .chain .full { border-color: var(--thread); }
  .chain .full + .full { margin-left: -.5625rem; }

  /* The way through the page */
  .way { position: sticky; top: 0; z-index: 2; background: var(--desk); border-bottom: var(--hair) solid var(--line);
    overflow-x: auto; scrollbar-width: none; font: var(--size-find)/var(--near) var(--find);
    scroll-target-group: auto; }
  .way ul { list-style: none; display: flex; gap: var(--a); padding: 0 calc(var(--edge) - var(--c)) var(--b); }
  .way a { display: flex; gap: var(--b); padding: var(--b) var(--c); white-space: nowrap; color: var(--ink);
    text-decoration: none; border-radius: var(--round); }
  .way a:hover { background: var(--sheet); }
  .way a:focus-visible { outline-offset: calc(-1 * var(--thick)); }
  .way span { color: var(--ink-soft); font-variant-numeric: tabular-nums; }

  /* The proof */
  .proof { padding: var(--f) var(--edge) var(--g); min-width: 0; }
  .proof:focus-visible { outline: 0; }
  .proof > * { max-width: var(--column); }
  .answer > p:first-child { font-size: var(--size-lead); line-height: 1.48; }
  section { margin-top: var(--h); }
  section > h2 { margin-bottom: var(--c); }
  .about { color: var(--ink-soft); font: var(--size-find)/var(--near) var(--find); margin-bottom: var(--d); }

  .rows { list-style: none; padding: 0; counter-reset: row; }
  .rows > li { counter-increment: row; position: relative; padding: var(--e) 0 var(--e) var(--gutter);
    border-top: var(--hair) solid var(--line); }
  .rows > li:last-child { padding-bottom: 0; }
  .rows > li::before { content: counter(row); position: absolute; left: 0; margin-top: .28em;
    font: var(--heavy) var(--size-find)/var(--near) var(--find); color: var(--link);
    font-variant-numeric: tabular-nums; }
  .place { margin-bottom: var(--b); }
  .place code { display: inline-block; color: var(--link); }
  .notes { display: flex; flex-wrap: wrap; gap: var(--b); margin-top: var(--c); }
  .notes .cite { font: var(--size-label)/var(--near) var(--find); padding: var(--a) var(--c);
    border: var(--hair) solid var(--line); border-radius: var(--round); text-decoration: none; overflow-wrap: anywhere;
    transition: background-color var(--quick), color var(--quick); }
  .notes .cite:hover { background: var(--thread); border-color: var(--thread); color: var(--on-thread); }

  .proof .care { background: var(--care-wash); border-radius: var(--corner); padding: var(--e); }
  .care h2 { color: var(--care); }
  .care h2::before { content: ""; display: inline-block; width: .5em; height: .5em; margin: 0 .4em .12em 0;
    border-radius: var(--round); background: var(--care-mark); }
  .care > div + div { margin-top: var(--e); }
  .care h2 { margin-bottom: var(--e); }
  .care h3 { margin-bottom: var(--b); }
  .care code, .care pre { background: var(--sheet); }

  /* How it was made: a thread from step to step, that ends where nobody checked */
  .custody, .unchecked { font-size: 1rem; line-height: 1.55; }
  .custody { list-style: none; padding: 0; margin-top: var(--e); }
  .custody li, .unchecked { position: relative; padding: 0 0 var(--e) var(--gutter); }
  .custody li::before, .unchecked::before { content: ""; position: absolute; left: 0; top: .35em; width: var(--node);
    height: var(--node); border-radius: var(--round); background: var(--thread); }
  .custody li::after { content: ""; position: absolute; left: calc(var(--node) / 2 - 1px); bottom: -.35em;
    top: calc(.35em + var(--node)); border-left: 2px solid var(--thread); }
  .custody li:last-child::after { border-left-style: dashed; border-left-color: var(--gap); }
  .custody h3 { font: var(--heavy) var(--size-find)/1.6 var(--find); }
  .unchecked { padding-bottom: 0; }
  .unchecked::before { background: none; border: 2px solid var(--gap); }
  .unchecked strong { color: var(--gap); }

  .proof details { border-top: var(--hair) solid var(--line); }
  .proof details:last-of-type { border-bottom: var(--hair) solid var(--line); }
  summary { cursor: pointer; list-style: none; }
  summary::-webkit-details-marker { display: none; }
  .proof summary { display: grid; grid-template-columns: 1fr auto; align-items: baseline;
    gap: var(--e); padding-block: var(--d);
    font-weight: var(--heavy); line-height: var(--near); }
  .proof summary:hover { color: var(--link); }
  summary > * { min-width: 0; }
  .state { font: var(--heavy) var(--size-label)/var(--near) var(--find); color: var(--link);
    white-space: nowrap; }
  .state::after { content: ""; display: inline-block; width: .45em; height: .45em; margin: 0 .2em .15em .7em;
    border: solid currentColor; border-width: 0 2px 2px 0; transform: rotate(45deg); }
  [open] > summary .state::after { transform: rotate(-135deg); margin-bottom: -.1em; }
  .none { color: var(--gap); }
  .proof details > div { padding-bottom: var(--e); }
  .proof details h3 { font: var(--heavy) var(--size-label)/var(--near) var(--find); color: var(--ink-soft); }
  .proof details h3 + * { margin-top: var(--a); }
  details.asked { font-size: 1rem; line-height: 1.5; }
  .asked summary .label { display: block; }
  .asked summary .label::after { content: " (show all of it)"; font-weight: normal; }
  .asked[open] summary .label::after { content: " (show less)"; }
  .asked summary:hover .label { text-decoration: underline; }
  .asked[open] .start { display: none; }
  .asked[open] .flow { margin-top: var(--b); }

  .sources { list-style: none; padding: 0; display: grid; gap: var(--c); margin-top: var(--e);
    font: var(--size-find)/var(--near) var(--find); }
  .sources li { padding: var(--d); background: var(--well); border-radius: var(--corner); }
  .sources li:target { outline: var(--thick) solid var(--thread); }
  .sources strong { font: var(--heavy) var(--size-read)/var(--near) var(--read); }
  .sources p { margin-block: var(--a) var(--b); color: var(--ink-soft); }
  .sources code { background: none; padding: 0; }
  footer { margin-top: var(--g); color: var(--ink-soft); font: var(--size-label)/var(--near) var(--find); }
}

@layer wide {
  @media (min-width: 40rem) {
    .sources { grid-template-columns: 1fr 1fr; }
    .proof .care { padding: var(--f); }
  }
  /* Side by side: the left half stays, the right half moves */
  @media (min-width: 64rem) {
    html { scroll-padding-top: var(--f); }
    body { background: linear-gradient(to right, var(--desk) var(--left), var(--sheet) var(--left)); }
    :root { --left: clamp(23rem, 37vw, 38rem); --edge: clamp(2rem, 3.4vw, 4.5rem);
      --size-title: clamp(1.75rem, min(2.8vw, 5.2vh), 3.25rem); }
    main { display: grid; grid-template-columns: var(--left) minmax(0, 1fr); }
    .side { display: flex; flex-direction: column; justify-content: space-between; position: sticky; top: 0;
      align-self: start; height: 100vh; height: 100dvh; overflow: auto; }
    .claim { padding: var(--f) var(--edge) 0; }
    .proof { padding: var(--g) var(--edge) var(--h); }
    .way { position: static; border: 0; padding: var(--f) var(--edge); overflow: visible; }
    .way ul { display: block; padding: 0; }
    .way li { position: relative; }
    .way li::before { content: ""; position: absolute; z-index: 1; left: 0; top: calc(50% - var(--node) / 2);
      width: var(--node); height: var(--node); border-radius: var(--round); background: var(--desk);
      border: 2px solid var(--thread); }
    .way li + li::after { content: ""; position: absolute; left: calc(var(--node) / 2 - 1px); top: -50%;
      height: 100%; border-left: 2px solid var(--thread); }
    .way .care::before { background: var(--care-mark); border-color: var(--care-mark); }
    .way a { white-space: normal; justify-content: space-between; margin-left: calc(var(--node) + var(--b)); }
    .way span { white-space: nowrap; }
    .way a:target-current { font-weight: var(--heavy); background: var(--sheet); }
  }
  @media (min-width: 64rem) and (max-height: 50rem) {
    .side { --f: 1.5rem; }
    .way a { padding-block: .3rem; }
  }
  @media (prefers-reduced-motion: reduce) {
    html { scroll-behavior: auto; }
    .notes .cite { transition: none; }
  }
}

@layer paper {
  @media print {
    html { font-size: 9.5pt; }
    body { background: none; }
    main { display: block; }
    .side { display: block; position: static; height: auto; overflow: visible; }
    .claim, .proof { background: none; padding: 0; }
    .proof { padding-top: var(--e); }
    .proof > * { max-width: none; }
    .way, .skip { display: none; }
    .chain i, .custody li::before, .proof .care { print-color-adjust: exact; }
    .sources li { background: none; border: var(--hair) solid var(--line); }
    pre { white-space: pre-wrap; overflow-wrap: anywhere; }
    .wide, pre { overflow: visible; }
    th, td { overflow-wrap: anywhere; padding-right: var(--c); }
    section { margin-top: var(--f); }
    .rows > li { padding-block: var(--c); }
    .rows > li, .custody li, .sources li { break-inside: avoid; }
    h1, h2, h3, h4, .about, summary { break-after: avoid; }
    /* An older browser cannot open them on paper, and there the signs that something is folded have to stay. */
    @supports selector(details::details-content) {
      details::details-content { content-visibility: visible; display: block; }
      .asked .start, .state::after, .asked summary .label::after { display: none; }
    }
  }
}
"""
