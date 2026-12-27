(() => {
  "use strict";

  /* Two-state theme toggle with localStorage persistence and cross-tab sync */
  const metaScheme = document.querySelector('meta[name="color-scheme"]');
  const themeToggle = document.getElementById("theme-toggle");
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

  function getStoredScheme() {
    try {
      const value = localStorage.getItem("color-scheme");
      return value === "light" || value === "dark" ? value : null;
    } catch {
      return null;
    }
  }

  function effectiveScheme() {
    const stored = getStoredScheme();
    if (stored) return stored;
    return systemDark.matches ? "dark" : "light";
  }

  function applyScheme(scheme) {
    if (!metaScheme) return;
    metaScheme.setAttribute("content", scheme || "light dark");
  }

  if (themeToggle && metaScheme) {
    themeToggle.addEventListener("click", () => {
      const next = effectiveScheme() === "dark" ? "light" : "dark";
      const systemNow = systemDark.matches ? "dark" : "light";
      try {
        if (next === systemNow) {
          localStorage.removeItem("color-scheme");
          applyScheme(null);
        } else {
          localStorage.setItem("color-scheme", next);
          applyScheme(next);
        }
      } catch {
        applyScheme(next);
      }
    });

    window.addEventListener("storage", (event) => {
      if (event.key === "color-scheme") {
        applyScheme(event.newValue === "light" || event.newValue === "dark" ? event.newValue : null);
      }
    });
  }

  /* Responsive navbar with ResizeObserver and native popover fallback */
  const header = document.getElementById("site-header");
  const menu = document.getElementById("site-menu");
  const menuLinks = menu ? Array.from(menu.querySelectorAll("a")) : [];

  if (header && menu) {
    const headerInner = header.querySelector(".header-inner");

    const syncNavbar = () => {
      if (!headerInner) return;
      header.classList.add("is-measuring");
      header.classList.remove("is-wide");
      menu.removeAttribute("popover");
      const fits = headerInner.scrollWidth <= headerInner.clientWidth + 1;
      if (fits) {
        header.classList.add("is-wide");
        menu.removeAttribute("popover");
      } else {
        header.classList.remove("is-wide");
        menu.setAttribute("popover", "auto");
      }
      requestAnimationFrame(() => {
        header.classList.remove("is-measuring");
      });
    };

    if ("ResizeObserver" in window) {
      const observer = new ResizeObserver(syncNavbar);
      observer.observe(header);
    } else {
      window.addEventListener("resize", syncNavbar);
    }
    syncNavbar();

    menuLinks.forEach((link) => {
      link.addEventListener("click", () => {
        if (menu.hasAttribute("popover") && typeof menu.hidePopover === "function") {
          try {
            menu.hidePopover();
          } catch {
            // Ignore when popover is already closed.
          }
        }
      });
    });
  }

  /* Scroll progress thread fallback when CSS animation-timeline is unavailable */
  const scrollThread = document.getElementById("scroll-thread");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const supportsScrollTimeline =
    typeof CSS !== "undefined" &&
    typeof CSS.supports === "function" &&
    CSS.supports("animation-timeline", "scroll()");

  if (scrollThread && !supportsScrollTimeline) {
    const updateProgress = () => {
      if (reducedMotion.matches) {
        scrollThread.style.transform = "scaleX(0)";
        return;
      }
      const max = document.documentElement.scrollHeight - window.innerHeight;
      const ratio = max > 0 ? Math.min(Math.max(window.scrollY / max, 0), 1) : 0;
      scrollThread.style.transform = `scaleX(${ratio.toFixed(4)})`;
    };
    window.addEventListener("scroll", updateProgress, { passive: true });
    window.addEventListener("resize", updateProgress, { passive: true });
    updateProgress();
  }

  /* Accessible ARIA tabs with ArrowLeft/ArrowRight/Home/End and hidden=until-found */
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));

  function selectTab(targetTab, moveFocus) {
    tabs.forEach((tab) => {
      const active = tab === targetTab;
      tab.setAttribute("aria-selected", String(active));
      tab.setAttribute("tabindex", active ? "0" : "-1");
      const panelId = tab.getAttribute("aria-controls");
      const panel = panelId ? document.getElementById(panelId) : null;
      if (panel) {
        if (active) {
          panel.removeAttribute("hidden");
        } else {
          panel.setAttribute("hidden", "until-found");
        }
      }
    });
    if (moveFocus) targetTab.focus();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(tab, false));
    tab.addEventListener("keydown", (event) => {
      let nextIndex = -1;
      if (event.key === "ArrowRight") nextIndex = (index + 1) % tabs.length;
      if (event.key === "ArrowLeft") nextIndex = (index - 1 + tabs.length) % tabs.length;
      if (event.key === "Home") nextIndex = 0;
      if (event.key === "End") nextIndex = tabs.length - 1;
      if (nextIndex >= 0) {
        event.preventDefault();
        selectTab(tabs[nextIndex], true);
      }
    });
  });

  panels.forEach((panel) => {
    panel.addEventListener("beforematch", () => {
      const matchingTab = tabs.find((tab) => tab.getAttribute("aria-controls") === panel.id);
      if (matchingTab) selectTab(matchingTab, false);
    });
  });

  /* Tab 1: Two-layer vault inspector */
  const VAULT_ENTRIES = {
    raw: {
      title: "raw/",
      summary: "Original papers, web pages, and Markdown notes added with llm-wiki add. Once written, source files never change.",
      writer: "llm-wiki add only",
      project: "Denied (Read and Edit blocked by guard and settings)",
      wiki: "Read only (Edit denied; writers read sources to draft)",
      git: "Text and Markdown tracked; PDFs and images ignored by .gitignore",
      snippet: [
        "raw/",
        "  hayashibara-2004.pdf      # ignored by git; back up separately",
        "  article-notes.md          # tracked in git (published if your repo is public)",
        "wiki/.state/sources.json    # tracks each source id, path, and sha256",
      ].join("\n"),
    },
    wiki: {
      title: "wiki/",
      summary: "Verified Markdown pages, index.md, log.md, and internal state ledgers. Readable in Obsidian, llm-wiki view, and project sessions.",
      writer: "llm-wiki writer via atomic tx.json commits",
      project: "Read only (Edit denied by guard and settings)",
      wiki: "Read only directly; draft changes go through .work/ops/*/staging/",
      git: "Pages, index.md, log.md, and ledgers tracked; .state/seen, tx, queue, locks ignored",
      snippet: [
        "wiki/",
        "  index.md                  # maintained by the tool",
        "  log.md                    # append-only summary of committed steps",
        "  phi-accrual-detector.md   # source-grounded page",
        "  .state/history.json       # sha256 of the latest custody line",
      ].join("\n"),
    },
    derived: {
      title: "wiki/derived/",
      summary: "Filed answers to project questions. Kept separate so source pages never link back to derived answers.",
      writer: "llm-wiki op commit (from verified queue receipts)",
      project: "Read only (Edit denied)",
      wiki: "Read only directly; filed from wiki/.state/queue/ via /wiki-file-reviewed",
      git: "Tracked in git once filed; pending queue items stay untracked",
      snippet: [
        "wiki/derived/",
        "  derived-phi-thresholds.md # prefix enforced by paths.py",
        "                            # no page in wiki/ may link into derived/",
      ].join("\n"),
    },
    ops: {
      title: ".work/ops/",
      summary: "Per-operation staging area where wiki authors write drafts before deterministic checks and independent verifiers run.",
      writer: "Wiki author writes inside staging/ only; tool manages verdicts and lock",
      project: "Denied (Read and Edit blocked)",
      wiki: "Edit allowed only in .work/ops/*/staging/**; verdicts/ and earlier/ denied",
      git: "Ignored by .gitignore (/.work/)",
      snippet: [
        ".work/ops/<op-id>/",
        "  staging/                  # drafts being checked",
        "  verdicts/                 # verifier output (Edit denied)",
        "  earlier/                  # previous rejected drafts (Edit denied)",
      ].join("\n"),
    },
    custody: {
      title: ".custody/ops.jsonl",
      summary: "Append-only JSON Lines ledger recording every lasting change, verifier verdicts, file hashes before/after, and prev line hash.",
      writer: "custody.with_step() inside the same tx.json transaction",
      project: "Denied (Read and Edit blocked; contains quotes and findings)",
      wiki: "Edit denied; read via llm-wiki history and llm-wiki doctor",
      git: "Tracked in git; local filesystem paths stripped by without_places()",
      snippet: [
        '{"id":"3c74b1e8f209","kind":"ingest","subject":"raw/hayashibara-2004.pdf",',
        ' "result":"committed","files":{"wiki/index.md":["22df4189","84a17e65"]},',
        ' "tool":"0.1.0","prev":"c9d7373909ba..."}',
      ].join("\n"),
    },
    claude: {
      title: ".claude/",
      summary: "Holds Claude Code settings, session skills, verifier agent prompts, and PreToolUse / PostToolUse guard hooks.",
      writer: "llm-wiki init and llm-wiki upgrade",
      project: "Project .claude/ holds 3 query skills, rule, and guard hooks; wiki .claude/ Edit denied",
      wiki: "Edit denied; checked by llm-wiki doctor on every run",
      git: "settings.json tracked; settings.local.json ignored",
      snippet: [
        "PreToolUse       -> llm-wiki guard (blocks disallowed edits/commands)",
        "PostToolUse      -> llm-wiki guard --after (~0.15s integrity check)",
        "PostToolUseFail  -> llm-wiki guard --after",
      ].join("\n"),
    },
    config: {
      title: "CHARTER.md & llm-wiki.yaml",
      summary: "Human-owned vault purpose statement, page types, timezone, model choices, baseline rule, and timeout limits.",
      writer: "You (run llm-wiki upgrade after changing name, types, or models)",
      project: "Read only (Edit denied from project sessions)",
      wiki: "Ask permission required before Edit in wiki sessions",
      git: "Tracked in git",
      snippet: [
        "wiki_format: 1",
        "baseline: none             # none | declared",
        "models: {author: opus, verifier: sonnet}",
        "limits: {ask_minutes: 25, ingest_minutes: 60, verify_minutes: 10, ask_parallel: 3}",
      ].join("\n"),
    },
  };

  const vaultButtons = Array.from(document.querySelectorAll(".vault-row"));
  const filterButtons = Array.from(document.querySelectorAll(".filter-btn"));
  const vaultItems = Array.from(document.querySelectorAll("#vault-list > li"));
  const vaultEmpty = document.getElementById("vault-empty");
  const detailTitle = document.getElementById("detail-title");
  const detailSummary = document.getElementById("detail-summary");
  const detailWriter = document.getElementById("detail-writer");
  const detailProject = document.getElementById("detail-project");
  const detailWiki = document.getElementById("detail-wiki");
  const detailGit = document.getElementById("detail-git");
  const detailSnippet = document.getElementById("detail-snippet");

  function renderVaultEntry(key) {
    const entry = VAULT_ENTRIES[key];
    if (!entry || !detailTitle) return;
    detailTitle.innerHTML = `<code>${entry.title.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</code>`;
    detailSummary.textContent = entry.summary;
    detailWriter.textContent = entry.writer;
    detailProject.textContent = entry.project;
    detailWiki.textContent = entry.wiki;
    detailGit.textContent = entry.git;
    detailSnippet.textContent = entry.snippet;

    vaultButtons.forEach((btn) => {
      const selected = btn.dataset.path === key;
      btn.classList.toggle("is-selected", selected);
      btn.setAttribute("aria-pressed", String(selected));
    });
  }

  vaultButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.path) renderVaultEntry(btn.dataset.path);
    });
  });

  filterButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const filter = btn.dataset.filter || "all";
      filterButtons.forEach((other) => {
        const active = other === btn;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-pressed", String(active));
      });

      let firstVisibleBtn = null;
      let visibleCount = 0;
      let selectedVisible = false;

      vaultItems.forEach((item) => {
        const scopes = (item.dataset.scope || "").split(/\s+/);
        const matches = filter === "all" || scopes.includes(filter);
        item.hidden = !matches;
        if (matches) {
          visibleCount += 1;
          const rowBtn = item.querySelector(".vault-row");
          if (rowBtn && !firstVisibleBtn) firstVisibleBtn = rowBtn;
          if (rowBtn && rowBtn.classList.contains("is-selected")) selectedVisible = true;
        }
      });

      if (vaultEmpty) vaultEmpty.hidden = visibleCount > 0;
      if (!selectedVisible && firstVisibleBtn && firstVisibleBtn.dataset.path) {
        renderVaultEntry(firstVisibleBtn.dataset.path);
      }
    });
  });

  /* Tab 2: Custody hash-chain simulator */
  const btnTamper = document.getElementById("btn-tamper");
  const btnEmptyVault = document.getElementById("btn-empty-vault");
  const custodyStatus = document.getElementById("custody-status");
  const custodyStatusTitle = document.getElementById("custody-status-title");
  const custodyStatusText = document.getElementById("custody-status-text");
  const custodyEmpty = document.getElementById("custody-empty");
  const custodyChainWrap = document.getElementById("custody-chain-wrap");
  const tamperLink = document.getElementById("tamper-link");
  const tamperNode = document.getElementById("tamper-node");
  const afterTamperLink = document.getElementById("after-tamper-link");
  const step4State = document.getElementById("step4-state");
  const step4Before = document.getElementById("step4-before");
  const step4Hash = document.getElementById("step4-hash");
  const step5State = document.getElementById("step5-state");
  const custodyDiagText = document.getElementById("custody-diag-text");

  let isTampered = false;
  let isEmpty = false;

  function updateCustodyView() {
    if (!custodyStatus || !custodyEmpty || !custodyChainWrap) return;

    if (isEmpty) {
      custodyEmpty.hidden = false;
      custodyChainWrap.hidden = true;
      custodyStatus.className = "status-banner is-empty";
      custodyStatusTitle.textContent = "Empty vault: no .custody/ops.jsonl entries yet";
      custodyStatusText.textContent = "Initialize a wiki with llm-wiki init to create line 1 (kind: init, prev: \"\") and wiki/.state/history.json.";
      btnEmptyVault.setAttribute("aria-pressed", "true");
      btnEmptyVault.textContent = "Show sample chain";
      btnTamper.disabled = true;
      return;
    }

    custodyEmpty.hidden = true;
    custodyChainWrap.hidden = false;
    btnEmptyVault.setAttribute("aria-pressed", "false");
    btnEmptyVault.textContent = "Inspect empty vault";
    btnTamper.disabled = false;

    if (isTampered) {
      custodyStatus.className = "status-banner is-tampered";
      custodyStatusTitle.textContent = "Chain broken: unrecorded edit detected before step 4";
      custodyStatusText.textContent = "wiki/index.md changed outside llm-wiki between ingest (after: 84a17e65) and file (before: 4e99c0ab). Step 5's prev hash no longer matches step 4's digest.";
      btnTamper.textContent = "Restore clean chain";
      tamperLink.classList.add("is-broken");
      tamperNode.classList.add("is-broken");
      afterTamperLink.classList.add("is-broken");
      step4State.textContent = "Broken link";
      step4State.classList.add("state-broken");
      step4Before.textContent = "4e99c0ab (!= 84a17e65)";
      step4Hash.textContent = "2cfc045a687b (mismatch)";
      step5State.textContent = "prev mismatch";
      step5State.classList.add("state-broken");
      custodyDiagText.textContent = [
        "note    right before line 5 of .custody/ops.jsonl something is missing, or was changed by something else than the tool",
        "PROBLEM wiki/index.md: before hash 4e99c0ab does not match step 3 after hash 84a17e65",
        "note    guard --after reports the drift without reverting it, because a person may have edited the file",
      ].join("\n");
    } else {
      custodyStatus.className = "status-banner is-ok";
      custodyStatusTitle.textContent = "Chain verified: no gap across 4 recorded steps";
      custodyStatusText.textContent = "llm-wiki doctor confirms every prev digest matches the SHA-256 of the preceding line and every before hash matches the prior after hash.";
      btnTamper.textContent = "Simulate unrecorded edit";
      tamperLink.classList.remove("is-broken");
      tamperNode.classList.remove("is-broken");
      afterTamperLink.classList.remove("is-broken");
      step4State.textContent = "Link intact";
      step4State.classList.remove("state-broken");
      step4Before.textContent = "84a17e65";
      step4Hash.textContent = "9685dac838e1";
      step5State.textContent = "Link intact";
      step5State.classList.remove("state-broken");
      custodyDiagText.textContent = [
        "ok      the history has no gap (5 steps, starting with init)",
        "ok      every page is as the tool wrote it",
      ].join("\n");
    }
  }

  if (btnTamper) {
    btnTamper.addEventListener("click", () => {
      if (isEmpty) return;
      isTampered = !isTampered;
      updateCustodyView();
    });
  }

  if (btnEmptyVault) {
    btnEmptyVault.addEventListener("click", () => {
      isEmpty = !isEmpty;
      updateCustodyView();
    });
  }

  /* Doubt Score Lab: exact port of src/llm_wiki/ask/doubt.py */
  const USUAL = 4 / 1000;
  const SHORTEST = 250;
  const TOO_MANY = 1.0;
  const HIGHEST = 99.0;

  const LANCZOS_COEFFS = [
    676.5203681218851,
    -1259.1392167224028,
    771.32342877765313,
    -176.61502916214059,
    12.507343278686905,
    -0.13857109526572012,
    9.9843695780195716e-6,
    1.5056327351493116e-7,
  ];

  function lgamma(z) {
    if (z < 0.5) {
      return Math.log(Math.PI / Math.sin(Math.PI * z)) - lgamma(1 - z);
    }
    let x = 0.99999999999980993;
    const t = z - 1;
    for (let i = 0; i < LANCZOS_COEFFS.length; i += 1) {
      x += LANCZOS_COEFFS[i] / (t + i + 1);
    }
    const w = t + LANCZOS_COEFFS.length - 0.5;
    return 0.5 * Math.log(2 * Math.PI) + (t + 0.5) * Math.log(w) - w + Math.log(x);
  }

  function computeDoubt(remarks, words) {
    if (remarks <= 0) return 0.0;
    const expected = USUAL * Math.max(words, SHORTEST);
    const most = remarks + Math.trunc(expected) + 100;
    let chance = 0.0;
    const logExp = Math.log(expected);
    for (let n = remarks; n < most; n += 1) {
      chance += Math.exp(n * logExp - expected - lgamma(n + 1));
    }
    if (chance <= 0) return HIGHEST;
    const raw = Math.min(Math.max(0.0, -Math.log10(chance)), HIGHEST);
    return Math.floor(100 * raw) / 100;
  }

  const wordsInput = document.getElementById("words-input");
  const remarksInput = document.getElementById("remarks-input");
  const criticalInput = document.getElementById("critical-input");
  const wordsOutput = document.getElementById("words-output");
  const remarksOutput = document.getElementById("remarks-output");
  const doubtVerdict = document.getElementById("doubt-verdict");
  const verdictBadge = document.getElementById("verdict-badge");
  const doubtValue = document.getElementById("doubt-value");
  const verdictCopy = document.getElementById("verdict-copy");
  const doubtChain = document.getElementById("doubt-chain");
  const presetBtns = Array.from(document.querySelectorAll(".preset-btn"));

  function updateDoubtLab() {
    if (!wordsInput || !remarksInput || !criticalInput || !doubtVerdict) return;
    const words = Number(wordsInput.value);
    const remarks = Number(remarksInput.value);
    const hasCritical = criticalInput.checked;
    const score = computeDoubt(remarks, words);
    const expected = USUAL * Math.max(words, SHORTEST);
    const tooHigh = score >= TOO_MANY;
    const sentBack = hasCritical || tooHigh;

    wordsOutput.textContent = words.toLocaleString("en-US");
    remarksOutput.textContent = String(remarks);
    doubtValue.textContent = score.toFixed(2);
    doubtVerdict.classList.toggle("is-return", sentBack);
    doubtVerdict.classList.toggle("is-pass", !sentBack);

    if (hasCritical) {
      verdictBadge.textContent = "Sent back: critical finding";
      verdictCopy.textContent = `Expected minor remarks for ${words.toLocaleString("en-US")} words: ${expected.toFixed(2)}. Doubt is ${score.toFixed(2)}, yet Rule 1 sends the draft back regardless of doubt because a critical finding would mislead the reader.`;
    } else if (tooHigh) {
      verdictBadge.textContent = "Sent back: doubt at or above 1.00";
      verdictCopy.textContent = `Expected minor remarks for ${words.toLocaleString("en-US")} words: ${expected.toFixed(2)}. ${remarks} minor remarks push doubt to ${score.toFixed(2)}, so the author retries while tries remain.`;
    } else {
      verdictBadge.textContent = "Passes with remarks";
      const remarkWord = remarks === 1 ? "remark" : "remarks";
      verdictCopy.textContent = `Expected minor remarks for ${words.toLocaleString("en-US")} words: ${expected.toFixed(2)}. Doubt stays below 1.00 with no critical finding, so the answer goes out with its ${remarks} minor ${remarkWord} attached.`;
    }

    if (doubtChain) {
      const totalLinks = 6;
      const brokenCount = hasCritical ? 3 : tooHigh ? Math.min(3, Math.ceil(score)) : 0;
      const linksHtml = [];
      for (let i = 0; i < totalLinks; i += 1) {
        const broken = i >= totalLinks - brokenCount;
        linksHtml.push(`<span class="mini-link${broken ? " is-broken" : ""}"></span>`);
      }
      doubtChain.innerHTML = linksHtml.join("");
    }
  }

  if (wordsInput && remarksInput && criticalInput) {
    wordsInput.addEventListener("input", updateDoubtLab);
    remarksInput.addEventListener("input", updateDoubtLab);
    criticalInput.addEventListener("change", updateDoubtLab);
    presetBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        wordsInput.value = btn.dataset.words || "1000";
        remarksInput.value = btn.dataset.remarks || "4";
        criticalInput.checked = btn.dataset.critical === "true";
        updateDoubtLab();
      });
    });
    updateDoubtLab();
  }

  /* Install Command Composer */
  const methodRadios = Array.from(document.querySelectorAll('input[name="install-method"]'));
  const flagBoxes = Array.from(document.querySelectorAll("#flag-vault-only, #flag-no-align, #flag-dry-run, #flag-yes"));
  const flagDir = document.getElementById("flag-dir");
  const dirInput = document.getElementById("install-dir-input");
  const dirError = document.getElementById("install-dir-error");
  const cmdOutput = document.getElementById("install-cmd-output");
  const copyBtn = document.getElementById("copy-cmd-btn");
  const copyStatus = document.getElementById("copy-status");

  const DIR_PATTERN = /^[A-Za-z0-9._-]+$/;

  function validateDir(value) {
    if (!value) return "Enter a folder name, or uncheck --dir.";
    if (value.startsWith("-")) return "Folder name cannot start with a hyphen.";
    if (value.includes("..")) return "Folder name cannot contain '..'.";
    if (!DIR_PATTERN.test(value)) return "Use letters, digits, dots, underscores, or hyphens only (no spaces or slashes).";
    return "";
  }

  function updateInstallCommand() {
    if (!cmdOutput) return;
    const selectedMethod = methodRadios.find((r) => r.checked)?.value || "curl";
    const flags = flagBoxes.filter((box) => box.checked).map((box) => box.value);

    let dirInvalid = false;
    if (flagDir && dirInput && dirError) {
      dirInput.disabled = !flagDir.checked;
      if (flagDir.checked) {
        const error = validateDir(dirInput.value);
        if (error) {
          dirInvalid = true;
          dirInput.setAttribute("aria-invalid", "true");
          dirError.textContent = error;
          dirError.hidden = false;
        } else {
          dirInput.removeAttribute("aria-invalid");
          dirError.textContent = "";
          dirError.hidden = true;
          flags.push("--dir", dirInput.value);
        }
      } else {
        dirInput.removeAttribute("aria-invalid");
        dirError.textContent = "";
        dirError.hidden = true;
      }
    }

    if (copyBtn) copyBtn.disabled = dirInvalid;
    if (dirInvalid) {
      cmdOutput.textContent = "# Fix the --dir folder name above to generate the command.";
      return;
    }

    if (selectedMethod === "curl") {
      const base = "curl -fsSL https://raw.githubusercontent.com/costiash/llm-wiki/main/install.sh | bash";
      cmdOutput.textContent = flags.length ? `${base} -s -- ${flags.join(" ")}` : base;
    } else {
      const base = "git clone https://github.com/costiash/llm-wiki.git ~/llm-wiki-clone && bash ~/llm-wiki-clone/install.sh --from ~/llm-wiki-clone";
      cmdOutput.textContent = flags.length ? `${base} ${flags.join(" ")}` : base;
    }
  }

  function fallbackCopy(text) {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    document.body.removeChild(area);
    return ok;
  }

  const doubtForm = document.getElementById("doubt-form");
  if (doubtForm) {
    doubtForm.addEventListener("submit", (event) => event.preventDefault());
  }

  if (cmdOutput) {
    methodRadios.forEach((radio) => radio.addEventListener("change", updateInstallCommand));
    flagBoxes.forEach((box) => box.addEventListener("change", updateInstallCommand));
    if (flagDir) flagDir.addEventListener("change", updateInstallCommand);
    if (dirInput) dirInput.addEventListener("input", updateInstallCommand);
    updateInstallCommand();
  }

  if (copyBtn && cmdOutput && copyStatus) {
    let statusTimer = 0;
    copyBtn.addEventListener("click", async () => {
      if (copyBtn.disabled) return;
      const text = cmdOutput.textContent || "";
      let copied = false;
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(text);
          copied = true;
        } catch {
          copied = fallbackCopy(text);
        }
      } else {
        copied = fallbackCopy(text);
      }
      copyStatus.textContent = copied ? "Copied" : "Copy blocked; select command manually";
      clearTimeout(statusTimer);
      statusTimer = window.setTimeout(() => {
        copyStatus.textContent = "";
      }, 2800);
    });
  }
})();
