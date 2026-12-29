/* PlanCloud — Google-inspired Search Engine Frontend */

const state = {
  view: "home", // home | results
  query: "",
  category: "all",
  sort: "relevance",
  domain: "",
  mode: localStorage.getItem("plancloud_mode") || "local",
  page: 1,
  perPage: 10,
  theme: localStorage.getItem("plancloud_theme") || "light",
  suggestions: [],
  activeSuggestion: -1,
  suggestAbort: null,
  searchAbort: null,
  lastData: null,
};

const SUN_SVG = `<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>`;
const MOON_SVG = `<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3a7 7 0 0 0 9.79 9.79z"/></svg>`;
const SEARCH_MINI_SVG = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.2" y2="16.2"/></svg>`;

const FAVICON_COLORS = ["#1a73e8", "#2563eb", "#0284c7", "#3b82f6", "#1d4ed8", "#0369a1", "#1e40af", "#0ea5e9"];

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeHref(url) {
  const s = String(url || "").trim();
  if (s.startsWith("https://") || s.startsWith("http://") || s.startsWith("/assets/")) return s;
  return "#";
}

function colorForDomain(domain) {
  let h = 0;
  for (let i = 0; i < domain.length; i++) h = (h * 31 + domain.charCodeAt(i)) >>> 0;
  return FAVICON_COLORS[h % FAVICON_COLORS.length];
}

function siteNameFromDomain(domain) {
  const d = (domain || "plancloud").replace(/^www\./, "");
  if (d === "plancloud.dev") return "PlanCloud";
  if (d === "workspace.local") return "Workspace Notes";
  if (d === "en.wikipedia.org") return "Wikipedia";
  if (d === "docs.python.org") return "Python Docs";
  if (d === "developer.mozilla.org") return "MDN Web Docs";
  const base = d.split(".")[0];
  return base.charAt(0).toUpperCase() + base.slice(1);
}

function breadcrumbUrl(url) {
  if (url.startsWith("note://") || url.startsWith("local://")) {
    return url.replace("://", " › ").replace(/\//g, " › ");
  }
  try {
    const u = new URL(url);
    const parts = u.pathname.split("/").filter(Boolean).slice(0, 3);
    return u.hostname.replace(/^www\./, "") + (parts.length ? " › " + parts.join(" › ") : "");
  } catch {
    return url;
  }
}

function applyTheme(theme) {
  state.theme = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", state.theme);
  localStorage.setItem("plancloud_theme", state.theme);
  const icon = state.theme === "dark" ? SUN_SVG : MOON_SVG;
  document.getElementById("home-theme-btn").innerHTML = icon;
  document.getElementById("serp-theme-btn").innerHTML = icon;
}

function applyMode(mode) {
  state.mode = ["local", "hybrid", "web"].includes(mode) ? mode : "local";
  localStorage.setItem("plancloud_mode", state.mode);
  document.querySelectorAll("[data-mode]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === state.mode);
  });
}

function switchView(view) {
  state.view = view;
  const home = document.getElementById("home-view");
  const results = document.getElementById("results-view");
  if (view === "home") {
    home.classList.remove("hidden");
    results.classList.add("hidden");
    document.body.className = "view-home";
    document.title = "PlanCloud";
    document.getElementById("home-search-input").focus();
    hideSuggestions("home");
    window.history.replaceState({}, "", "/");
  } else {
    home.classList.add("hidden");
    results.classList.remove("hidden");
    document.body.className = "view-results";
    hideSuggestions("serp");
  }
}

async function fetchHomeSummary() {
  try {
    const res = await fetch("/api/stats");
    const data = await res.json();
    const el = document.getElementById("home-index-summary");
    el.textContent = `PlanCloud Index · ${data.total_documents} documents · ${data.total_links} graph links · ${data.total_words.toLocaleString()} words`;
  } catch {
    document.getElementById("home-index-summary").textContent = "PlanCloud Index";
  }
}

// ======================= SEARCH EXECUTION =======================
async function runSearch(query, opts = {}) {
  clearTimeout(suggestTimer);
  if (state.suggestAbort) state.suggestAbort.abort();
  hideSuggestions("home");
  hideSuggestions("serp");

  state.query = (query ?? "").trim();
  if (opts.category) state.category = opts.category;
  if (opts.page) state.page = opts.page;
  else if (!opts.keepPage) state.page = 1;
  if (opts.domain !== undefined) state.domain = opts.domain;
  if (opts.sort) state.sort = opts.sort;

  // Update inputs & tabs
  document.getElementById("home-search-input").value = state.query;
  document.getElementById("serp-search-input").value = state.query;
  if (document.activeElement?.id === "serp-search-input" || document.activeElement?.id === "home-search-input") {
    document.activeElement.blur();
  }
  syncClearButtons();
  switchView("results");
  updateActiveTab();

  document.title = state.query ? `${state.query} - PlanCloud Search` : "PlanCloud Search";
  const urlParams = new URLSearchParams();
  if (state.query) urlParams.set("q", state.query);
  if (state.category !== "all") urlParams.set("cat", state.category);
  if (state.mode !== "local") urlParams.set("mode", state.mode);
  if (state.page > 1) urlParams.set("page", String(state.page));
  window.history.replaceState({}, "", "/?" + urlParams.toString());

  if (state.searchAbort) state.searchAbort.abort();
  state.searchAbort = new AbortController();

  const statsEl = document.getElementById("result-stats");
  statsEl.textContent = "Searching PlanCloud…";

  try {
    const qs = new URLSearchParams({
      q: state.query,
      category: state.category,
      sort: state.sort,
      domain: state.domain,
      mode: state.mode,
      page: String(state.page),
      per_page: String(state.perPage),
    });
    const res = await fetch(`/api/search?${qs.toString()}`, { signal: state.searchAbort.signal });
    const data = await res.json();
    state.lastData = data;
    renderSearchResults(data);
  } catch (err) {
    if (err.name === "AbortError") return;
    statsEl.textContent = "Unable to reach PlanCloud search API.";
  }
}

async function runFeelingLucky(query) {
  const q = (query || "").trim();
  const qs = new URLSearchParams({ q, category: "all", sort: "relevance", mode: "local", page: "1", per_page: "1" });
  try {
    const res = await fetch(`/api/search?${qs.toString()}`);
    const data = await res.json();
    if (data.results && data.results.length > 0) {
      const top = data.results[0];
      if (!q) {
        // Pick a curated interesting query when input is empty
        const pool = ["plancloud", "bm25", "cloud architecture", "roadmap", "pagerank"];
        return runSearch(pool[Math.floor(Math.random() * pool.length)]);
      }
      openPreview(top);
    } else {
      runSearch(q || "plancloud");
    }
  } catch {
    runSearch(q || "plancloud");
  }
}

function updateActiveTab() {
  document.querySelectorAll(".serp-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.category === state.category);
  });
}

function renderSearchResults(data) {
  const main = document.querySelector(".serp-main");
  const isImages = data.active_category === "images";
  main.classList.toggle("wide-grid", isImages);

  // Sync active tab count badges
  const cats = data.facets?.categories || {};
  ["all", "images", "news", "docs", "notes", "web"].forEach((k) => {
    const el = document.getElementById(`cnt-${k}`);
    if (el) el.textContent = cats[k] ? `(${cats[k]})` : "";
  });

  // Update domain dropdown facet
  const domainSelect = document.getElementById("domain-select");
  const prevDomain = state.domain;
  domainSelect.innerHTML = `<option value="">Any domain</option>` +
    (data.facets?.domains || []).map((d) =>
      `<option value="${esc(d.domain)}" ${d.domain === prevDomain ? "selected" : ""}>${esc(d.domain)} (${d.count})</option>`
    ).join("");

  // Stats line
  const sec = (data.duration_ms / 1000).toFixed(3);
  const modeNote = data.mode === "hybrid" ? " · Hybrid index + live web" : data.mode === "web" ? " · Live web" : "";
  document.getElementById("result-stats").textContent =
    data.total === 1
      ? `1 result (${sec} seconds)${modeNote}`
      : `About ${data.total.toLocaleString()} results (${sec} seconds)${modeNote}`;

  // Live web status notice
  const noticeEl = document.getElementById("web-notice");
  if (data.web_status === "offline" && data.web_message) {
    noticeEl.textContent = data.web_message;
    noticeEl.classList.remove("hidden");
  } else {
    noticeEl.classList.add("hidden");
  }

  // Did you mean
  const dymEl = document.getElementById("did-you-mean");
  if (data.did_you_mean && data.did_you_mean.toLowerCase() !== data.query.toLowerCase()) {
    dymEl.innerHTML = `Did you mean: <button type="button" id="dym-btn">${esc(data.did_you_mean)}</button>`;
    dymEl.classList.remove("hidden");
    document.getElementById("dym-btn").onclick = () => runSearch(data.did_you_mean);
  } else {
    dymEl.classList.add("hidden");
  }

  // Render Results
  const container = document.getElementById("results-container");
  if (!data.results || data.results.length === 0) {
    container.innerHTML = `
      <div class="empty-state">
        <h3>No documents matched <strong>${esc(data.query || "your filter")}</strong>.</h3>
        <ul>
          <li>Check spelling or remove strict operators like <code>site:</code> or <code>type:</code>.</li>
          <li>Try searching broader terms like <a href="#" data-quick="plancloud">plancloud</a>, <a href="#" data-quick="bm25">bm25</a>, or <a href="#" data-quick="cloud">cloud</a>.</li>
          <li>Add new pages or private notes via the <strong>Index Console</strong>.</li>
        </ul>
      </div>`;
    container.querySelectorAll("[data-quick]").forEach((el) => {
      el.onclick = (e) => { e.preventDefault(); runSearch(el.dataset.quick, { category: "all", domain: "" }); };
    });
  } else if (isImages) {
    container.innerHTML = `<div class="images-grid">${data.results.map(renderImageCard).join("")}</div>`;
    container.querySelectorAll(".image-card").forEach((card, i) => {
      card.onclick = () => openPreview(data.results[i]);
    });
  } else {
    container.innerHTML = data.results.map(renderResultCard).join("");
    container.querySelectorAll("[data-preview-idx]").forEach((btn) => {
      btn.onclick = (e) => {
        e.preventDefault();
        openPreview(data.results[Number(btn.dataset.previewIdx)]);
      };
    });
    container.querySelectorAll("[data-tag-query]").forEach((btn) => {
      btn.onclick = () => runSearch(`tag:${btn.dataset.tagQuery}`, { category: "all", domain: "" });
    });
  }

  // Knowledge Panel
  const kpEl = document.getElementById("knowledge-panel");
  if (!isImages && data.knowledge) {
    kpEl.innerHTML = renderKnowledgePanel(data.knowledge);
    kpEl.classList.remove("hidden");
    kpEl.querySelectorAll("[data-kp-query]").forEach((btn) => {
      btn.onclick = () => runSearch(btn.dataset.kpQuery, { category: "all", domain: "" });
    });
  } else {
    kpEl.classList.add("hidden");
  }

  // Related searches
  const relSec = document.getElementById("related-section");
  const relChips = document.getElementById("related-chips");
  const related = buildRelatedQueries(data);
  if (related.length > 0 && !isImages) {
    relChips.innerHTML = related.map((rq) =>
      `<button type="button" class="related-pill" data-rq="${esc(rq)}">${SEARCH_MINI_SVG}<span>${esc(rq)}</span></button>`
    ).join("");
    relSec.classList.remove("hidden");
    relChips.querySelectorAll(".related-pill").forEach((b) => {
      b.onclick = () => runSearch(b.dataset.rq, { category: "all", domain: "" });
    });
  } else {
    relSec.classList.add("hidden");
  }

  // Classic Pagination
  renderPagination(data);
}

function renderResultCard(r, idx) {
  const letter = siteNameFromDomain(r.domain).charAt(0);
  const bg = colorForDomain(r.domain);
  const isExternal = r.url.startsWith("http://") || r.url.startsWith("https://");
  const isLive = r.origin === "web";
  const tagsHtml = (r.tags || []).slice(0, 3).map((t) =>
    `<button type="button" class="result-tag" data-tag-query="${esc(t)}">#${esc(t)}</button>`
  ).join("");
  const scoreTip = `Total ${r.score.total} = BM25 ${r.score.bm25} + Authority ${r.score.authority} + Fresh ${r.score.freshness} + Title ${r.score.title_bonus}`;

  return `
    <article class="result-card">
      <div class="result-cite-row">
        <span class="favicon-circle" style="color:${bg}">${esc(letter)}</span>
        <div class="cite-meta">
          <span class="cite-site">${esc(siteNameFromDomain(r.domain))}</span>
          <span class="cite-url">${esc(breadcrumbUrl(r.url))}</span>
        </div>
        <span class="origin-badge ${isLive ? "live-web" : ""}">${isLive ? "Live Web" : esc(r.category)}</span>
      </div>
      ${isExternal
        ? `<a class="result-title" href="${esc(safeHref(r.url))}" target="_blank" rel="noopener noreferrer" data-preview-idx="${idx}">${r.title_html || esc(r.title)}</a>`
        : `<button type="button" class="result-title" data-preview-idx="${idx}">${r.title_html || esc(r.title)}</button>`}
      <p class="result-snippet">
        ${r.published_at ? `<span class="result-date">${esc(r.published_at)} —</span>` : ""}${r.snippet}
      </p>
      <div class="result-foot">
        <button type="button" class="preview-btn" data-preview-idx="${idx}">Quick preview</button>
        <span class="score-pill" title="${esc(scoreTip)}">Score ${r.score.total.toFixed(2)}</span>
        ${tagsHtml}
      </div>
    </article>`;
}

function renderImageCard(r) {
  const src = safeHref(r.image_url) !== "#" ? safeHref(r.image_url) : "/assets/plancloud_arch_diagram.jpg";
  return `
    <button type="button" class="image-card">
      <div class="image-thumb-wrap">
        <img src="${esc(src)}" alt="${esc(r.title)}" loading="lazy" />
      </div>
      <div class="image-card-meta">
        <div class="image-card-domain">${esc(r.domain)}</div>
        <div class="image-card-title">${esc(r.title)}</div>
      </div>
    </button>`;
}

function renderKnowledgePanel(kp) {
  const hero = kp.image_url ? `<img class="kp-hero" src="${esc(safeHref(kp.image_url))}" alt="${esc(kp.title)}" />` : "";
  const facts = (kp.facts || []).map((f) =>
    `<div class="kp-fact"><strong>${esc(f.label)}:</strong> <span>${esc(f.value)}</span></div>`
  ).join("");
  const rel = (kp.related_queries || []).map((q) =>
    `<button type="button" class="kp-chip" data-kp-query="${esc(q)}">${esc(q)}</button>`
  ).join("");
  return `
    ${hero}
    <div class="kp-content">
      <h2 class="kp-title">${esc(kp.title)}</h2>
      <p class="kp-subtitle">${esc(kp.subtitle)} · ${esc(kp.category)}</p>
      <p class="kp-desc">${esc(kp.description)}</p>
      ${facts ? `<div class="kp-facts">${facts}</div>` : ""}
      ${rel ? `<div class="kp-related-label">People also search for</div><div class="kp-related-row">${rel}</div>` : ""}
    </div>`;
}

function buildRelatedQueries(data) {
  const out = [];
  const seen = new Set([data.query.toLowerCase()]);
  const add = (t) => {
    const k = (t || "").trim().toLowerCase();
    if (k && !seen.has(k) && out.length < 6) { seen.add(k); out.push(t.trim()); }
  };
  (data.knowledge?.related_queries || []).forEach(add);
  (data.results || []).forEach((r) => (r.tags || []).slice(0, 2).forEach((t) => add(t)));
  ["plancloud", "bm25", "pagerank", "cloud architecture", "type:docs", "roadmap"].forEach(add);
  return out;
}

function renderPagination(data) {
  const nav = document.getElementById("pagination");
  if (!data.total_pages || data.total_pages <= 1) {
    nav.classList.add("hidden");
    return;
  }
  const buttons = [];
  if (data.page > 1) buttons.push(`<button type="button" class="page-btn" data-page="${data.page - 1}">‹ Previous</button>`);
  for (let p = 1; p <= Math.min(data.total_pages, 10); p++) {
    buttons.push(`<button type="button" class="page-btn ${p === data.page ? "active" : ""}" data-page="${p}">${p}</button>`);
  }
  if (data.page < data.total_pages) buttons.push(`<button type="button" class="page-btn" data-page="${data.page + 1}">Next ›</button>`);

  const cloudsSvg = `<svg class="cloud-emblem" width="54" height="33" viewBox="0 0 140 86" fill="none" aria-hidden="true">
    <path class="cloud-back" d="M74 53h46a13 13 0 0 0 2.1-25.83A18 18 0 0 0 88.2 21.5 14.5 14.5 0 0 0 74 53Z" />
    <path class="cloud-front" d="M27 77h64a19 19 0 0 0 3.2-37.73A27 27 0 0 0 42.3 33.4 22 22 0 0 0 27 77Z" />
  </svg>`;
  nav.innerHTML = `${cloudsSvg}<div class="page-word wordmark">PlanCloud</div><div class="page-buttons">${buttons.join("")}</div>`;
  nav.classList.remove("hidden");
  nav.querySelectorAll("[data-page]").forEach((btn) => {
    btn.onclick = () => {
      const target = Number(btn.dataset.page);
      if (target !== state.page) {
        runSearch(state.query, { page: target, keepPage: true });
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    };
  });
}

// ======================= AUTOCOMPLETE =======================
let suggestTimer = null;
function bindSearchAutocomplete(which) {
  const input = document.getElementById(`${which}-search-input`);
  const list = document.getElementById(`${which}-suggestions`);
  const pill = document.getElementById(`${which}-search-pill`);

  input.addEventListener("input", () => {
    syncClearButtons();
    clearTimeout(suggestTimer);
    suggestTimer = setTimeout(() => fetchSuggestions(which, input.value), 120);
  });

  input.addEventListener("focus", () => {
    if (state.suggestions.length > 0 || input.value.trim().length === 0) {
      fetchSuggestions(which, input.value);
    }
  });

  input.addEventListener("keydown", (e) => {
    if (list.classList.contains("hidden")) return;
    const items = list.querySelectorAll(".suggestion-item");
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.activeSuggestion = (state.activeSuggestion + 1) % items.length;
      updateActiveSuggestion(list);
      if (items[state.activeSuggestion]) input.value = items[state.activeSuggestion].dataset.text;
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.activeSuggestion = state.activeSuggestion <= 0 ? items.length - 1 : state.activeSuggestion - 1;
      updateActiveSuggestion(list);
      if (items[state.activeSuggestion]) input.value = items[state.activeSuggestion].dataset.text;
    } else if (e.key === "Escape" || e.key === "Enter") {
      hideSuggestions(which);
    }
  });

  input.addEventListener("blur", () => {
    setTimeout(() => hideSuggestions(which), 120);
  });

  document.addEventListener("click", (e) => {
    if (!pill.contains(e.target) && !list.contains(e.target)) hideSuggestions(which);
  });
}

async function fetchSuggestions(which, value) {
  if (state.suggestAbort) state.suggestAbort.abort();
  state.suggestAbort = new AbortController();
  const list = document.getElementById(`${which}-suggestions`);
  const pill = document.getElementById(`${which}-search-pill`);
  const input = document.getElementById(`${which}-search-input`);
  try {
    const res = await fetch(`/api/suggest?q=${encodeURIComponent(value)}&limit=7`, { signal: state.suggestAbort.signal });
    const data = await res.json();
    // Do not reopen dropdown if user already blurred or navigated away while fetching
    if (document.activeElement !== input) return;
    state.suggestions = data.suggestions || [];
    state.activeSuggestion = -1;
    if (state.suggestions.length === 0) {
      hideSuggestions(which);
      return;
    }
    const itemsHtml = state.suggestions.map((s) => `
      <li class="suggestion-item" role="option" data-text="${esc(s.text)}">
        <span class="suggestion-icon">${s.kind === "history" ? "↺" : SEARCH_MINI_SVG}</span>
        <span>${esc(s.text)}</span>
        <span class="suggestion-kind">${esc(s.kind)}</span>
      </li>
    `).join("");
    const footerHtml = which === "home"
      ? `<li class="suggestions-footer" role="presentation">
           <button type="button" class="g-btn" data-dd-action="search">PlanCloud Search</button>
           <button type="button" class="g-btn" data-dd-action="lucky">I'm Feeling Lucky</button>
         </li>`
      : "";
    list.innerHTML = itemsHtml + footerHtml;
    list.classList.remove("hidden");
    pill.classList.add("has-suggestions");
    list.querySelectorAll(".suggestion-item").forEach((li) => {
      li.addEventListener("mousedown", (e) => {
        e.preventDefault();
        runSearch(li.dataset.text);
        hideSuggestions(which);
      });
    });
    list.querySelectorAll("[data-dd-action]").forEach((btn) => {
      btn.addEventListener("mousedown", (e) => {
        e.preventDefault();
        const act = btn.dataset.ddAction;
        const q = input.value;
        hideSuggestions(which);
        if (act === "lucky") runFeelingLucky(q);
        else runSearch(q, { category: "all", domain: "" });
      });
    });
  } catch (err) {
    if (err.name !== "AbortError") hideSuggestions(which);
  }
}

function updateActiveSuggestion(list) {
  list.querySelectorAll(".suggestion-item").forEach((el, idx) => {
    el.classList.toggle("active", idx === state.activeSuggestion);
  });
}

function hideSuggestions(which) {
  const list = document.getElementById(`${which}-suggestions`);
  const pill = document.getElementById(`${which}-search-pill`);
  if (list) list.classList.add("hidden");
  if (pill) pill.classList.remove("has-suggestions");
  state.activeSuggestion = -1;
}

function syncClearButtons() {
  document.getElementById("home-clear-btn").classList.toggle("hidden", !document.getElementById("home-search-input").value);
  document.getElementById("serp-clear-btn").classList.toggle("hidden", !document.getElementById("serp-search-input").value);
}

// ======================= VOICE SEARCH =======================
function bindVoiceButton(btnId, inputId) {
  const btn = document.getElementById(btnId);
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  btn.addEventListener("click", () => {
    if (!SpeechRec) {
      openConsole("add");
      return;
    }
    const rec = new SpeechRec();
    rec.lang = "en-US";
    rec.interimResults = false;
    btn.classList.add("listening");
    rec.onresult = (e) => {
      const text = e.results?.[0]?.[0]?.transcript || "";
      document.getElementById(inputId).value = text;
      btn.classList.remove("listening");
      if (text) runSearch(text);
    };
    rec.onerror = () => btn.classList.remove("listening");
    rec.onend = () => btn.classList.remove("listening");
    rec.start();
  });
}

// ======================= PREVIEW MODAL =======================
function openPreview(r) {
  document.getElementById("preview-domain").textContent = `${r.domain} · ${r.category} · ${r.published_at || ""}`;
  document.getElementById("preview-title").textContent = r.title;
  const imgHtml = r.image_url && safeHref(r.image_url) !== "#"
    ? `<img class="preview-image" src="${esc(safeHref(r.image_url))}" alt="${esc(r.title)}" />`
    : "";
  const sc = r.score || { total: 0, bm25: 0, authority: 0, freshness: 0, title_bonus: 0 };
  const extLink = r.url.startsWith("http://") || r.url.startsWith("https://")
    ? `<a class="preview-footer-link" href="${esc(safeHref(r.url))}" target="_blank" rel="noopener noreferrer">Open original URL ↗</a>`
    : `<span class="preview-footer-link muted-small">Local workspace URL: ${esc(r.url)}</span>`;
  document.getElementById("preview-body").innerHTML = `
    ${imgHtml}
    <p class="preview-text">${esc(r.body || r.summary)}</p>
    <div class="preview-score-box">
      <div><strong>Total:</strong> ${Number(sc.total).toFixed(3)}</div>
      <div><strong>BM25:</strong> ${Number(sc.bm25).toFixed(3)}</div>
      <div><strong>PageRank:</strong> ${Number(sc.authority).toFixed(3)}</div>
      <div><strong>Freshness:</strong> ${Number(sc.freshness).toFixed(3)}</div>
      <div><strong>Title Bonus:</strong> ${Number(sc.title_bonus).toFixed(3)}</div>
    </div>
    ${extLink}`;
  showModal("preview-modal");
}

// ======================= MODALS & CONSOLE =======================
function showModal(id) { document.getElementById(id).classList.remove("hidden"); }
function hideModal(id) { document.getElementById(id).classList.add("hidden"); }

function openConsole(tab = "crawler") {
  document.getElementById("apps-popover").classList.add("hidden");
  showModal("console-modal");
  activateModalTab(tab);
}

function activateModalTab(tab) {
  document.querySelectorAll(".modal-tab").forEach((b) => b.classList.toggle("active", b.dataset.mtab === tab));
  document.querySelectorAll(".mtab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `mtab-${tab}`));
  if (tab === "crawler") loadCrawlJobs();
  if (tab === "manage") loadIndexedDocs();
  if (tab === "stats") loadStats();
}

async function loadCrawlJobs() {
  const el = document.getElementById("crawl-jobs-list");
  try {
    const res = await fetch("/api/crawl/jobs");
    const data = await res.json();
    if (!data.jobs.length) {
      el.innerHTML = `<div class="muted-small">No crawls run yet. Enter a public URL above to index it.</div>`;
      return;
    }
    el.innerHTML = data.jobs.map((j) => `
      <div class="job-row">
        <div class="manage-row-info">
          <div class="manage-row-title">${esc(j.seed_url)}</div>
          <div class="manage-row-meta">${esc(j.status)} · ${j.pages_indexed} indexed · ${j.pages_failed} failed · ${esc(j.created_at.slice(0, 16).replace("T", " "))}</div>
        </div>
      </div>`).join("");
  } catch {
    el.innerHTML = `<div class="muted-small">Unable to load crawl jobs.</div>`;
  }
}

async function loadIndexedDocs() {
  const listEl = document.getElementById("manage-list");
  const countEl = document.getElementById("manage-count");
  try {
    const res = await fetch("/api/documents?limit=150");
    const data = await res.json();
    countEl.textContent = `${data.total} indexed documents`;
    listEl.innerHTML = data.documents.map((d) => `
      <div class="manage-row">
        <div class="manage-row-info">
          <div class="manage-row-title">${esc(d.title)}</div>
          <div class="manage-row-meta">${esc(d.domain)} · ${esc(d.category)} · PR ${d.pagerank.toFixed(2)} · ${esc(d.source)}</div>
        </div>
        <button type="button" class="delete-btn" data-del-id="${d.id}">Delete</button>
      </div>`).join("");
    listEl.querySelectorAll("[data-del-id]").forEach((btn) => {
      btn.onclick = async () => {
        await fetch(`/api/documents/${btn.dataset.delId}`, { method: "DELETE" });
        loadIndexedDocs();
        fetchHomeSummary();
      };
    });
  } catch {
    listEl.innerHTML = `<div class="muted-small">Unable to load indexed documents.</div>`;
  }
}

async function loadStats() {
  try {
    const res = await fetch("/api/stats");
    const s = await res.json();
    document.getElementById("stats-grid").innerHTML = `
      <div class="stat-card"><div class="stat-val">${s.total_documents}</div><div class="stat-lbl">Documents</div></div>
      <div class="stat-card"><div class="stat-val">${s.total_words.toLocaleString()}</div><div class="stat-lbl">Indexed Words</div></div>
      <div class="stat-card"><div class="stat-val">${s.total_links}</div><div class="stat-lbl">Graph Links</div></div>
      <div class="stat-card"><div class="stat-val">${s.total_queries}</div><div class="stat-lbl">Queries Served</div></div>
      <div class="stat-card"><div class="stat-val">${s.avg_latency_ms} ms</div><div class="stat-lbl">Avg Latency</div></div>`;
    const maxDom = Math.max(1, ...(s.top_domains || []).map((d) => d.count));
    document.getElementById("stats-domains").innerHTML = (s.top_domains || []).map((d) => `
      <div class="bar-row">
        <span class="bar-label" title="${esc(d.domain)}">${esc(d.domain)}</span>
        <span class="bar-track"><span class="bar-fill" style="display:block;width:${Math.round((d.count / maxDom) * 100)}%"></span></span>
        <span class="bar-count">${d.count}</span>
      </div>`).join("") || `<div class="muted-small">No domains yet</div>`;
    const maxQ = Math.max(1, ...(s.top_queries || []).map((q) => q.count));
    document.getElementById("stats-queries").innerHTML = (s.top_queries || []).map((q) => `
      <div class="bar-row">
        <span class="bar-label" title="${esc(q.query)}">${esc(q.query)}</span>
        <span class="bar-track"><span class="bar-fill" style="display:block;width:${Math.round((q.count / maxQ) * 100)}%;background:var(--pc-blue-mid)"></span></span>
        <span class="bar-count">${q.count}</span>
      </div>`).join("") || `<div class="muted-small">Run a search to see analytics</div>`;
  } catch {
    document.getElementById("stats-grid").innerHTML = `<div class="muted-small">Unable to load stats.</div>`;
  }
}

// ======================= EVENT BINDINGS =======================
function init() {
  applyTheme(state.theme);
  applyMode(state.mode);
  fetchHomeSummary();

  bindSearchAutocomplete("home");
  bindSearchAutocomplete("serp");
  bindVoiceButton("home-mic-btn", "home-search-input");
  bindVoiceButton("serp-mic-btn", "serp-search-input");

  // Search forms
  document.getElementById("home-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch(document.getElementById("home-search-input").value, { category: "all", domain: "" });
  });
  document.getElementById("serp-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch(document.getElementById("serp-search-input").value);
  });

  // Lucky & Clear
  document.getElementById("btn-feeling-lucky").onclick = () => runFeelingLucky(document.getElementById("home-search-input").value);
  document.getElementById("home-clear-btn").onclick = () => {
    const inp = document.getElementById("home-search-input");
    inp.value = ""; syncClearButtons(); inp.focus();
  };
  document.getElementById("serp-clear-btn").onclick = () => {
    const inp = document.getElementById("serp-search-input");
    inp.value = ""; syncClearButtons(); inp.focus();
  };

  // Logo & Topbar
  document.getElementById("serp-logo-btn").onclick = () => switchView("home");
  document.getElementById("home-about-btn").onclick = () => runSearch("plancloud", { category: "all", domain: "" });
  document.getElementById("home-docs-link").onclick = () => runSearch("", { category: "docs", domain: "" });
  document.getElementById("home-images-link").onclick = () => runSearch("", { category: "images", domain: "" });
  document.getElementById("home-index-btn").onclick = () => openConsole("crawler");
  document.getElementById("home-crawl-shortcut").onclick = () => openConsole("crawler");
  document.getElementById("home-avatar-btn").onclick = () => openConsole("stats");
  document.getElementById("serp-avatar-btn").onclick = () => openConsole("manage");
  document.getElementById("serp-console-btn").onclick = () => openConsole("crawler");
  document.getElementById("footer-crawler-btn").onclick = () => openConsole("crawler");
  document.getElementById("footer-upload-btn").onclick = () => openConsole("upload");
  document.getElementById("footer-stats-btn").onclick = () => openConsole("stats");
  document.getElementById("footer-operators-btn").onclick = () => showModal("operators-modal");
  document.getElementById("serp-operators-btn").onclick = () => showModal("operators-modal");

  // Theme toggle
  const toggleTheme = () => applyTheme(state.theme === "dark" ? "light" : "dark");
  document.getElementById("home-theme-btn").onclick = toggleTheme;
  document.getElementById("serp-theme-btn").onclick = toggleTheme;

  // Quick chips
  document.querySelectorAll(".quick-chip").forEach((b) => {
    b.onclick = () => runSearch(b.dataset.query, { category: "all", domain: "" });
  });

  // Mode buttons
  document.querySelectorAll("[data-mode]").forEach((btn) => {
    btn.onclick = () => {
      applyMode(btn.dataset.mode);
      if (state.view === "results") runSearch(state.query, { keepPage: false });
    };
  });

  // Vertical Tabs
  document.querySelectorAll(".serp-tab").forEach((tab) => {
    tab.onclick = () => runSearch(state.query, { category: tab.dataset.category, page: 1 });
  });

  // Tools bar
  const toolsBtn = document.getElementById("tools-toggle-btn");
  const toolsBar = document.getElementById("tools-bar");
  toolsBtn.onclick = () => {
    const open = toolsBar.classList.toggle("hidden");
    toolsBtn.setAttribute("aria-expanded", String(!open));
  };
  document.getElementById("sort-select").onchange = (e) => runSearch(state.query, { sort: e.target.value });
  document.getElementById("domain-select").onchange = (e) => runSearch(state.query, { domain: e.target.value });
  document.getElementById("op-exact-btn").onclick = () => {
    const q = state.query.replace(/^"|"$/g, "");
    if (q) runSearch(`"${q}"`);
  };
  document.getElementById("clear-filters-btn").onclick = () => {
    document.getElementById("sort-select").value = "relevance";
    runSearch(state.query, { sort: "relevance", domain: "", category: "all" });
  };

  // App launcher popover
  const popover = document.getElementById("apps-popover");
  const togglePopover = (e) => {
    e.stopPropagation();
    popover.classList.toggle("hidden");
  };
  document.getElementById("home-apps-btn").onclick = togglePopover;
  document.getElementById("serp-apps-btn").onclick = togglePopover;
  document.addEventListener("click", (e) => {
    if (!popover.contains(e.target)) popover.classList.add("hidden");
  });
  popover.querySelectorAll(".app-tile").forEach((tile) => {
    tile.onclick = () => {
      popover.classList.add("hidden");
      const act = tile.dataset.action;
      if (act === "home") switchView("home");
      else if (["images", "news", "docs"].includes(act)) runSearch("", { category: act, domain: "" });
      else if (act === "crawler") openConsole("crawler");
      else if (act === "add-note") openConsole("add");
      else if (act === "upload") openConsole("upload");
      else if (act === "stats") openConsole("stats");
      else if (act === "operators") showModal("operators-modal");
    };
  });

  // Modal close & tab switches
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.onclick = () => hideModal(btn.dataset.closeModal);
  });
  document.querySelectorAll(".modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (e) => { if (e.target === bd) bd.classList.add("hidden"); });
  });
  document.querySelectorAll(".modal-tab").forEach((tab) => {
    tab.onclick = () => activateModalTab(tab.dataset.mtab);
  });
  document.querySelectorAll("[data-try-query]").forEach((btn) => {
    btn.onclick = () => { hideModal("operators-modal"); runSearch(btn.dataset.tryQuery, { category: "all", domain: "" }); };
  });

  // Crawler form
  document.getElementById("crawl-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("crawl-submit-btn");
    const status = document.getElementById("crawl-status");
    const logEl = document.getElementById("crawl-output");
    btn.disabled = true;
    status.className = "status-text";
    status.textContent = "Crawling…";
    logEl.classList.add("hidden");
    try {
      const res = await fetch("/api/crawl", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: document.getElementById("crawl-url").value.trim(),
          max_pages: Number(document.getElementById("crawl-max-pages").value) || 5,
          max_depth: Number(document.getElementById("crawl-max-depth").value) || 1,
          same_domain_only: document.getElementById("crawl-same-domain").checked,
          respect_robots: document.getElementById("crawl-robots").checked,
        }),
      });
      const data = await res.json();
      status.className = data.job.pages_indexed > 0 ? "status-text ok" : "status-text err";
      status.textContent = `Indexed ${data.job.pages_indexed} page(s), ${data.job.pages_failed} skipped/failed.`;
      logEl.textContent = (data.job.log || []).join("\n") || "No log output.";
      logEl.classList.remove("hidden");
      loadCrawlJobs();
      fetchHomeSummary();
    } catch (err) {
      status.className = "status-text err";
      status.textContent = `Crawl error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });

  // Add document form
  document.getElementById("add-doc-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const status = document.getElementById("add-doc-status");
    try {
      const res = await fetch("/api/documents", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: document.getElementById("doc-title").value.trim(),
          url: document.getElementById("doc-url").value.trim(),
          category: document.getElementById("doc-category").value,
          tags: document.getElementById("doc-tags").value.trim(),
          summary: document.getElementById("doc-summary").value.trim(),
          body: document.getElementById("doc-body").value.trim(),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to index");
      status.className = "status-text ok";
      status.textContent = `Indexed "${data.document.title}"!`;
      e.target.reset();
      fetchHomeSummary();
    } catch (err) {
      status.className = "status-text err";
      status.textContent = err.message;
    }
  });

  // Upload form
  document.getElementById("upload-file").addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    document.getElementById("upload-file-label").textContent = f ? `Selected: ${f.name} (${(f.size / 1024).toFixed(1)} KB)` : "Extracted text is immediately searchable in PlanCloud.";
  });
  document.getElementById("upload-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById("upload-file");
    const status = document.getElementById("upload-status");
    if (!fileInput.files?.[0]) return;
    const fd = new FormData();
    fd.append("file", fileInput.files[0]);
    fd.append("category", document.getElementById("upload-category").value);
    fd.append("tags", document.getElementById("upload-tags").value);
    try {
      const res = await fetch("/api/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Upload failed");
      status.className = "status-text ok";
      status.textContent = `Uploaded & indexed "${data.document.title}"!`;
      e.target.reset();
      fetchHomeSummary();
    } catch (err) {
      status.className = "status-text err";
      status.textContent = err.message;
    }
  });

  // Recompute PageRank button
  document.getElementById("recompute-pr-btn").onclick = async () => {
    const btn = document.getElementById("recompute-pr-btn");
    btn.textContent = "Computing…";
    await fetch("/api/pagerank", { method: "POST" });
    btn.textContent = "Recompute PageRank";
    loadIndexedDocs();
  };

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    const tag = document.activeElement?.tagName;
    if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(tag)) {
      e.preventDefault();
      document.getElementById(state.view === "home" ? "home-search-input" : "serp-search-input").focus();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openConsole("crawler");
    } else if (e.key === "Escape") {
      document.querySelectorAll(".modal-backdrop").forEach((m) => m.classList.add("hidden"));
      popover.classList.add("hidden");
    }
  });

  // Restore URL query params on direct load
  const sp = new URLSearchParams(window.location.search);
  const initQ = sp.get("q");
  const initCat = sp.get("cat") || "all";
  const initMode = sp.get("mode");
  if (initMode) applyMode(initMode);
  if (initQ !== null || sp.has("cat")) {
    runSearch(initQ || "", { category: initCat, page: Number(sp.get("page")) || 1 });
  }
}

document.addEventListener("DOMContentLoaded", init);
