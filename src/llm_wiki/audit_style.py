"""The looks of the page of an audit. Change the values between the two marks; the rules below only use their names."""

STYLE = """
/* Aesthetic direction: Swiss international style x harbour signals
   Mood anchors: deep harbour water, sea fog, signal flag, buoy, wet slate
   Type pairing: a geometric sans, tight and heavy / a humanist sans, open and calm. Only fonts the reader has:
   the page loads nothing
   Elevation philosophy: flat. Colour, lines and place carry the order, no shadows */
/* tokens:start */
:root {
  color-scheme: light;
  --paper: #f3f7f6; /* sea fog */
  --sunken: #e6eeec;
  --ink: #0f211f; /* wet slate */
  --ink-soft: #465a57;
  --line: #c9d6d3;
  --link: #0a655c;
  --stage: #0b3a37; /* deep harbour water */
  --stage-raised: #124a46;
  --stage-ink: #f2f8f6;
  --stage-soft: #b3cfca;
  --signal: #d6f35f; /* signal flag */
  --signal-ink: #16250a;
  --care: #8f3b06; /* buoy */
  --care-wash: #fdeadc;
  --care-line: #ee7a35;

  --font-display: "Avenir Next", Avenir, "Segoe UI Variable Display", Montserrat, "URW Gothic", "Helvetica Neue",
    "Noto Sans Display", sans-serif;
  --font-body: Seravek, "Segoe UI Variable Text", "Gill Sans Nova", Ubuntu, "Source Sans 3", "Noto Sans", Calibri,
    sans-serif;
  --font-mono: ui-monospace, "Cascadia Code", "Source Code Pro", "Ubuntu Mono", Menlo, Consolas, monospace;
  --text-xs: .8125rem;
  --text-sm: .9375rem;
  --text-base: 1.0625rem;
  --text-lead: clamp(1.125rem, 1.05rem + .4vw, 1.3125rem);
  --text-section: clamp(1.5rem, 1.3rem + .9vw, 2.125rem);
  --text-title: clamp(2.125rem, 1.5rem + 3vw, 4rem);
  --weight-strong: 650;
  --weight-heavy: 750;
  --leading-tight: 1.08;
  --leading-snug: 1.35;
  --leading-body: 1.62;
  --tracking-tight: -.028em;
  --measure: 68ch;

  --s1: .25rem; --s2: .5rem; --s3: .75rem; --s4: 1rem; --s5: 1.5rem; --s6: 2rem; --s7: 3rem; --s8: 4.5rem;
  --edge: clamp(1.125rem, 4vw, 3.5rem);
  --page: 80rem;
  --rail: 13.5rem;
  --margin-notes: 13rem;
  --hair: 1px;
  --bar: 4px;
  --round: 3px;
  --quick: 160ms;
}
/* the harbour at night; paper stays white */
@media screen and (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --paper: #0a1312;
    --sunken: #0f1b19;
    --ink: #e7f0ee;
    --ink-soft: #a3b8b4;
    --line: #2a3d3a;
    --link: #74d9cb;
    --stage: #0f302d;
    --stage-raised: #163e3a;
    --care: #ffb585;
    --care-wash: #2b1a10;
  }
}
/* tokens:end */

@layer base, parts, wide, paper;

@layer base {
  *, ::before, ::after { box-sizing: border-box; margin: 0; }
  html { scroll-behavior: smooth; scroll-padding-top: var(--s8); -webkit-text-size-adjust: 100%;
    text-size-adjust: 100%; }
  body { background: var(--paper); color: var(--ink); font-family: var(--font-body); font-size: var(--text-base);
    line-height: var(--leading-body); overflow-wrap: break-word; }
  h1, h2 { font-family: var(--font-display); font-weight: var(--weight-heavy); letter-spacing: var(--tracking-tight);
    line-height: var(--leading-tight); text-wrap: balance; }
  h2 { font-size: var(--text-section); }
  h3, h4 { font-family: var(--font-body); font-size: var(--text-base); font-weight: var(--weight-strong);
    line-height: var(--leading-snug); }
  p, li { text-wrap: pretty; }
  p, li, h1, h2, h3, h4, th, td, summary span { unicode-bidi: plaintext; text-align: start; }
  a { color: var(--link); text-underline-offset: .2em; text-decoration-thickness: var(--hair); }
  a:hover { text-decoration-thickness: 2px; }
  :focus-visible { outline: 3px solid var(--link); outline-offset: 3px; border-radius: var(--round); }
  ::selection { background: var(--signal); color: var(--signal-ink); }
  code, pre { font-family: var(--font-mono); font-size: .9em; }
  code { background: var(--sunken); border-radius: var(--round); padding: .1em .35em; }
  pre { background: var(--sunken); border-left: var(--bar) solid var(--line); padding: var(--s4); overflow-x: auto;
    line-height: var(--leading-snug); }
  blockquote { border-left: var(--bar) solid var(--line); padding-left: var(--s4); color: var(--ink-soft); }
  hr { border: 0; border-top: var(--hair) solid var(--line); }
  table { border-collapse: collapse; font-size: var(--text-sm); font-variant-numeric: tabular-nums; }
  th, td { border-bottom: var(--hair) solid var(--line); padding: var(--s2) var(--s4) var(--s2) 0;
    vertical-align: top; }
}

@layer parts {
  .skip { position: absolute; left: var(--s4); top: -10rem; background: var(--signal); color: var(--signal-ink);
    padding: var(--s2) var(--s4); z-index: 2; }
  .skip:focus { top: var(--s4); }
  .flow > * + * { margin-top: var(--s4); }
  .flow > h4 { margin-top: var(--s5); }
  .wide { overflow-x: auto; }
  .list { list-style: none; padding: 0; }
  .list li { position: relative; padding-left: 1.4em; }
  .list li + li { margin-top: var(--s2); }
  .list li:not(.numbered)::before { content: ""; position: absolute; left: 0; top: .72em; width: .6em;
    height: 2px; background: currentColor; opacity: .55; }
  .list .number { position: absolute; left: 0; font-variant-numeric: tabular-nums; }
  .list .numbered { padding-left: 1.9em; }
  .in1 { margin-left: 1.4em; } .in2 { margin-left: 2.8em; } .in3 { margin-left: 4.2em; } .in4 { margin-left: 5.6em; }
  .cite { font-size: .92em; overflow-wrap: anywhere; }
  .soft { color: var(--ink-soft); }

  /* The stage: the question, the answer, and how much of it is backed */
  .stage { background: var(--stage); color: var(--stage-ink); padding: var(--s5) var(--edge) var(--s7); }
  .stage > * { max-width: var(--page); margin-inline: auto; }
  .stage { color-scheme: dark; }
  .stage a { color: var(--signal); }
  .stage :focus-visible { outline-color: var(--signal); }
  .head { font-weight: var(--weight-strong); color: var(--stage-ink); }
  .stage code, .stage pre { background: var(--stage-raised); border-color: var(--stage-soft); }
  .bar { display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--s1) var(--s5);
    font-size: var(--text-sm); color: var(--stage-soft); border-bottom: var(--hair) solid var(--stage-raised);
    padding-bottom: var(--s4); }
  .bar strong { color: var(--stage-ink); font-weight: var(--weight-strong); }
  .opening { padding-top: var(--s6); display: grid; gap: var(--s6); }
  .opening > * { min-width: 0; }
  .asked { color: var(--stage-soft); max-width: var(--measure); }
  .stage h1 { font-size: var(--text-title); margin-block: var(--s5); max-width: 22ch; }
  .answer { font-size: var(--text-lead); max-width: var(--measure); }
  .backing { background: var(--stage-raised); padding: var(--s5); align-self: start; font-size: var(--text-sm); }
  .backing > * + * { margin-top: var(--s3); }
  .backing strong { font-size: var(--text-lead); font-weight: var(--weight-strong); display: block;
    line-height: var(--leading-snug); }
  .meter { display: flex; gap: var(--s1); }
  .meter i { flex: 1; height: .75rem; border: 2px solid var(--signal); }
  .meter .full { background: var(--signal); }

  /* The index: where everything is, and how much of it */
  .layout { max-width: calc(var(--page) + 2 * var(--edge)); margin-inline: auto; }
  .index { position: sticky; top: 0; z-index: 1; background: var(--paper); border-bottom: var(--hair) solid var(--line);
    overflow-x: auto; scrollbar-width: none; }
  .index ul { list-style: none; display: flex; gap: var(--s5); padding: 0 var(--edge); }
  .index a { display: flex; gap: var(--s2); justify-content: space-between; padding-block: var(--s3); color: var(--ink);
    text-decoration: none; white-space: nowrap; font-size: var(--text-sm); }
  .index a:focus-visible { outline-offset: calc(-1 * var(--s1)); }
  .index a:hover { color: var(--link); text-decoration: underline; }
  .index span { color: var(--ink-soft); font-variant-numeric: tabular-nums; }

  .body { padding: var(--s7) var(--edge) var(--s8); min-width: 0; }
  section + section { margin-top: var(--s8); }
  section > h2 { margin-bottom: var(--s3); }
  .about { color: var(--ink-soft); max-width: var(--measure); margin-bottom: var(--s5); }

  /* Rows: what is said, and in the margin what it rests on */
  .rows { list-style: none; padding: 0; border-top: 2px solid var(--ink); }
  .rows > li { display: grid; gap: var(--s2) var(--s6); padding-block: var(--s4);
    border-bottom: var(--hair) solid var(--line); }
  .rows > li > * { min-width: 0; }
  .rows p { max-width: var(--measure); }
  .notes { font-size: var(--text-sm); display: flex; flex-wrap: wrap; gap: var(--s1) var(--s4); align-content: start; }
  .place code { background: var(--signal); color: var(--signal-ink); overflow-wrap: anywhere; }

  .care { background: var(--care-wash); border-top: var(--bar) solid var(--care-line); padding: var(--s5); }
  .care h2 { color: var(--care); }
  .care > div + div { margin-top: var(--s5); }
  .care h3 { margin-bottom: var(--s3); }
  .care .flow { max-width: var(--measure); }

  .custody { list-style: none; padding: 0; display: grid; gap: var(--s5); counter-reset: step; }
  .custody li { border-top: 2px solid var(--ink); padding-top: var(--s3); font-size: var(--text-sm); }
  .custody h3 { margin-bottom: var(--s1); }
  .unchecked { margin-top: var(--s5); max-width: var(--measure); }

  details { border-bottom: var(--hair) solid var(--line); }
  details:first-of-type { border-top: 2px solid var(--ink); }
  summary { cursor: pointer; display: grid; grid-template-columns: 1fr auto; gap: var(--s2) var(--s5);
    padding-block: var(--s4); font-weight: var(--weight-strong); list-style: none; }
  summary::-webkit-details-marker { display: none; }
  summary:hover { color: var(--link); }
  summary > * { min-width: 0; }
  .state { font-size: var(--text-xs); font-weight: var(--weight-strong); align-self: start; padding: .15em .6em;
    border-radius: var(--round); background: var(--signal); color: var(--signal-ink); white-space: nowrap; }
  .state::after { content: " +"; }
  [open] > summary .state::after { content: " \\2212"; }
  .none { background: var(--care-wash); color: var(--care); }
  details > div { padding-bottom: var(--s5); max-width: var(--measure); }

  .sources { list-style: none; padding: 0; border-top: 2px solid var(--ink); }
  .sources li { padding-block: var(--s3); border-bottom: var(--hair) solid var(--line);
    transition: background-color var(--quick); }
  .sources li:target { background: var(--signal); color: var(--signal-ink); padding-inline: var(--s4); }
  .sources li:target * { color: inherit; }
  .sources strong { font-weight: var(--weight-strong); }
  .sources code { background: none; padding: 0; overflow-wrap: anywhere; }
  footer { border-top: var(--hair) solid var(--line); padding: var(--s5) var(--edge); font-size: var(--text-sm);
    color: var(--ink-soft); }
  footer p { max-width: var(--page); margin-inline: auto; }
}

@layer wide {
  @media (min-width: 48rem) {
    .custody { grid-template-columns: repeat(4, 1fr); }
    .rows > li { grid-template-columns: minmax(0, 1fr) var(--margin-notes); }
    .rows .place { grid-column: 1 / -1; }
    .notes { flex-direction: column; }
  }
  @media (min-width: 64rem) {
    .opening { grid-template-columns: minmax(0, 1fr) 17rem; gap: var(--s7); }
    .layout { display: grid; grid-template-columns: var(--rail) minmax(0, 1fr); column-gap: var(--s7);
      padding-inline: var(--edge); }
    .body { padding-inline: 0; }
    .index { border: 0; align-self: start; padding-top: var(--s7); overflow: visible; }
    .index ul { display: block; padding: 0; }
    .index a { white-space: normal; }
    .index span { white-space: nowrap; }
    .index li { border-bottom: var(--hair) solid var(--line); }
    .care { padding: var(--s6); }
  }
  @media (prefers-reduced-motion: reduce) {
    html { scroll-behavior: auto; }
    .sources li { transition: none; }
  }
}

@layer paper {
  @media print {
    body { background: none; }
    .stage { background: none; color: var(--ink); padding-inline: 0; }
    .stage *, .stage a { color: inherit; }
    .stage code, .stage pre { background: var(--sunken); }
    .backing { background: none; border: var(--hair) solid var(--line); }
    .meter i { border-color: var(--ink); print-color-adjust: exact; }
    .index, .skip { display: none; }
    .layout { display: block; padding: 0; }
    .body { padding: 0; }
    pre { white-space: pre-wrap; overflow-wrap: anywhere; }
    .wide, pre { overflow: visible; }
    th, td { overflow-wrap: anywhere; padding-right: var(--s2); }
    section + section { margin-top: var(--s6); }
    .about, summary { break-after: avoid; }
    details::details-content { content-visibility: visible; display: block; }
    .rows > li, .custody li { break-inside: avoid; }
    h2, h3, h4 { break-after: avoid; }
    .state::after, [open] > summary .state::after { content: none; }
  }
}
"""
