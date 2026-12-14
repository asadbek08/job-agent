(() => {
  const ALL_STAGES = [
    "applied",
    "external_ready",
    "needs_review",
    "received",
    "assessment",
    "interview",
    "offer",
    "rejected",
    "ignored",
    "skipped",
    "failed",
    "dry_run_ready",
  ];

  const STAGE_BUCKETS = [
    {
      id: "queue",
      label: "Queue & Review",
      icon: "○",
      iconColor: "#71717a",
      stages: ["external_ready", "needs_review", "dry_run_ready"],
      dropStage: "external_ready",
    },
    {
      id: "applied",
      label: "Applied",
      icon: "●",
      iconColor: "#2563eb",
      stages: ["applied", "received"],
      dropStage: "applied",
    },
    {
      id: "interview",
      label: "Interviews & Offers",
      icon: "◐",
      iconColor: "#f05223",
      stages: ["assessment", "interview", "offer"],
      dropStage: "interview",
    },
    {
      id: "closed",
      label: "Closed",
      icon: "✓",
      iconColor: "#10b981",
      stages: ["rejected", "ignored", "failed", "skipped"],
      dropStage: "rejected",
    },
  ];

  const STAGE_PILL_COLOR = {
    applied: "sky",
    received: "sky",
    external_ready: "urgent",
    needs_review: "urgent",
    assessment: "emerald",
    interview: "emerald",
    offer: "emerald",
    rejected: "rose",
    failed: "rose",
    ignored: "",
    skipped: "",
    dry_run_ready: "",
  };

  const REGION_MATCHERS = {
    turin: ["turin", "torino", "piedmont", "piemonte"],
    italy: ["italy", "italia", "turin", "torino", "milan", "milano", "rome", "roma", "bologna", "florence", "firenze", "venice", "naples", "genoa", "padua"],
    germany: ["germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt", "stuttgart", "cologne", "köln", "düsseldorf"],
    switzerland: ["switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "genève", "basel", "lausanne", "bern", "zug"],
    france: ["france", "paris", "lyon", "toulouse", "marseille", "nice", "bordeaux", "lille", "grenoble"],
    kazakhstan: ["kazakhstan", "almaty", "astana", "nur-sultan", "shymkent"],
    uzbekistan: ["uzbekistan", "tashkent", "toshkent", "samarkand", "bukhara"],
  };

  const TAB_META = {
    overview: ["Workspace", "Overview", "Pipeline KPIs, daily quotas, system health & live agent telemetry"],
    applications: ["Workspace", "Applications", "Interactive Board, List & Timeline pipeline — drag cards to update stages"],
    reports: ["Workspace", "Reports", "Daily Markdown run reports & pipeline summaries"],
    emails: ["Workspace", "Emails", "Automatically classified recruiter responses synced from Gmail"],
    search: ["Configuration", "Search & Regions", "Manage regional priority queries, GeoIDs, daily caps & scoring rules"],
    profile: ["Configuration", "Profile & CV", "Candidate identity, country-aware visa rules, JD tailor & Base LaTeX CV"],
    automation: ["Automation", "Cron & Logs", "Once-per-day catch-up schedule, crontab manager & real-time logs"],
  };

  const AVATAR_PALETTE = [
    "#111113",
    "#f05223",
    "#2563eb",
    "#059669",
    "#7c3aed",
    "#db2777",
    "#0891b2",
    "#ca8a04",
  ];

  const state = {
    tab: "applications",
    view: localStorage.getItem("job_agent_apps_view") || "board",
    filters: {
      q: "",
      easyOnly: false,
      includeSkipped: false,
      minScore: 0,
      region: "all",
    },
    overview: null,
    applications: [],
    emails: [],
    searchConfig: null,
    profileConfig: null,
    cronData: null,
    activeJobId: null,
    draggedJobId: null,
    pollTimer: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeParseJson(str, fallback) {
    try {
      return str ? JSON.parse(str) : fallback;
    } catch {
      return fallback;
    }
  }

  function hashColor(str) {
    let h = 0;
    const s = String(str || "X");
    for (let i = 0; i < s.length; i++) {
      h = (h * 31 + s.charCodeAt(i)) >>> 0;
    }
    return AVATAR_PALETTE[h % AVATAR_PALETTE.length];
  }

  function initials(str) {
    const parts = String(str || "?")
      .replace(/[^a-zA-Z0-9\s]/g, " ")
      .trim()
      .split(/\s+/)
      .filter(Boolean);
    if (!parts.length) return "?";
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }

  function countryCodeFromLocation(loc) {
    const s = String(loc || "").toLowerCase();
    if (REGION_MATCHERS.turin.some((k) => s.includes(k))) return "TO";
    if (REGION_MATCHERS.italy.some((k) => s.includes(k))) return "IT";
    if (REGION_MATCHERS.germany.some((k) => s.includes(k))) return "DE";
    if (REGION_MATCHERS.switzerland.some((k) => s.includes(k))) return "CH";
    if (REGION_MATCHERS.france.some((k) => s.includes(k))) return "FR";
    if (REGION_MATCHERS.kazakhstan.some((k) => s.includes(k))) return "KZ";
    if (REGION_MATCHERS.uzbekistan.some((k) => s.includes(k))) return "UZ";
    if (s.includes("remote") || s.includes("europe") || s.includes("emea")) return "EU";
    return "GL";
  }

  function formatShortDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    return d.toLocaleDateString("en-US", { month: "short", day: "2-digit" });
  }

  function bucketForStage(stage) {
    const st = stage || "external_ready";
    for (const b of STAGE_BUCKETS) {
      if (b.stages.includes(st)) return b.id;
    }
    return "queue";
  }

  function toast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type === "ok" ? "ok" : type === "err" ? "err" : ""}`;
    el.textContent = msg;
    $("#toast-stack").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text };
    }
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  function openModal(title, content) {
    $("#modal-title").textContent = title;
    $("#modal-content").textContent = content;
    $("#modal-backdrop").classList.remove("hidden");
  }

  function closeModal() {
    $("#modal-backdrop").classList.add("hidden");
  }

  // ---------------- Theme & Sidebar ----------------
  function applyTheme(theme) {
    const t = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", t);
    localStorage.setItem("job_agent_theme", t);
    const lbl = $("#theme-label");
    if (lbl) lbl.textContent = t === "dark" ? "Light Mode" : "Dark Mode";
  }

  function applySidebarState(collapsed) {
    const shell = $(".app-shell");
    if (!shell) return;
    shell.classList.toggle("sidebar-collapsed", Boolean(collapsed));
    localStorage.setItem("job_agent_sidebar_collapsed", collapsed ? "1" : "0");
    setTimeout(positionSegmentedIndicator, 280);
  }

  // ---------------- Tab Switching ----------------
  function setTab(tab) {
    if (!TAB_META[tab]) tab = "applications";
    state.tab = tab;
    hideHoverTooltip();

    $$(".nav-item[data-tab]").forEach((b) =>
      b.classList.toggle("active", b.dataset.tab === tab)
    );
    $$(".tab-panel").forEach((p) =>
      p.classList.toggle("active", p.id === `tab-${tab}`)
    );

    const [root, title, sub] = TAB_META[tab];
    $("#crumb-root").textContent = root;
    $("#crumb-current").textContent = title;
    $("#page-title").textContent = title;
    if (tab !== "applications" || !state.applications.length) {
      $("#page-subtitle").textContent = sub;
    } else {
      updateApplicationsSubtitle();
    }

    if (tab === "applications") {
      requestAnimationFrame(positionSegmentedIndicator);
      loadApplications();
    }
    if (tab === "overview") {
      loadOverview();
      loadOverviewExtras();
    }
    if (tab === "reports") loadReports();
    if (tab === "emails") loadEmails();
    if (tab === "search") loadSearchConfig();
    if (tab === "profile") loadProfileAndCv();
    if (tab === "automation") {
      loadCron();
      loadLog();
    }
  }

  // ---------------- Smooth 3-View Switcher ----------------
  function positionSegmentedIndicator() {
    const activeBtn = $(`#view-switcher .seg-btn[data-view="${state.view}"]`);
    const indicator = $("#segmented-indicator");
    if (!activeBtn || !indicator) return;
    const left = activeBtn.offsetLeft - 4;
    const width = activeBtn.offsetWidth;
    indicator.style.width = `${width}px`;
    indicator.style.transform = `translateX(${left}px)`;
  }

  function switchView(nextView) {
    if (!["board", "list", "timeline"].includes(nextView)) return;
    if (state.view === nextView) return;
    state.view = nextView;
    localStorage.setItem("job_agent_apps_view", nextView);
    hideHoverTooltip();

    $$("#view-switcher .seg-btn").forEach((btn) => {
      const active = btn.dataset.view === nextView;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    positionSegmentedIndicator();

    const doRender = () => {
      renderApplicationsView(true);
    };

    if (typeof document.startViewTransition === "function") {
      try {
        document.startViewTransition(doRender);
        return;
      } catch {
        // Fallback below
      }
    }
    doRender();
  }

  // ---------------- SVG Fit Ring ----------------
  function renderFitRing(score, highlight = false) {
    const pct = Math.max(0, Math.min(100, Number(score) || 0));
    const r = 7;
    const circ = 2 * Math.PI * r;
    const dashOffset = circ * (1 - pct / 100);
    const strokeColor = highlight || pct >= 82 ? "var(--accent)" : pct >= 76 ? "var(--ink)" : "var(--ink-muted)";

    return `
      <span class="ring-wrap" title="Fit Score ${pct}/100">
        <svg width="18" height="18" viewBox="0 0 18 18" style="transform: rotate(-90deg)">
          <circle cx="9" cy="9" r="${r}" fill="none" stroke="var(--border-strong)" stroke-width="2.2" />
          <circle cx="9" cy="9" r="${r}" fill="none" stroke="${strokeColor}" stroke-width="2.2"
            stroke-linecap="round" stroke-dasharray="${circ.toFixed(2)}" stroke-dashoffset="${dashOffset.toFixed(2)}" />
        </svg>
        <span>${pct}/100</span>
      </span>
    `;
  }

  // ---------------- Hover Tooltip (List & Timeline) ----------------
  function showHoverTooltip(app, clientX, clientY) {
    const tip = $("#hover-tooltip");
    if (!tip || !app) return;
    $("#ht-title").textContent = app.title || "Untitled Role";
    const mode = app.is_easy_apply ? "Easy Apply" : "External ATS";
    const loc = app.location || "Unspecified";
    $("#ht-meta").textContent = `${app.company || "Company"} · Fit ${app.fit_score ?? 0}/100 · ${mode} · ${loc}`;

    const pad = 16;
    const x = Math.max(150, Math.min(window.innerWidth - 150, clientX));
    const y = Math.max(90, clientY - 14);
    tip.style.left = `${x}px`;
    tip.style.top = `${y}px`;
    tip.classList.remove("hidden");
  }

  function hideHoverTooltip() {
    const tip = $("#hover-tooltip");
    if (tip) tip.classList.add("hidden");
  }

  // ---------------- Applications Data & Filtering ----------------
  function getFilteredApplications() {
    const { q, easyOnly, includeSkipped, minScore, region } = state.filters;
    const qLow = q.trim().toLowerCase();

    return state.applications.filter((a) => {
      const stage = a.pipeline_stage || a.status || "";
      if (!includeSkipped && (stage === "skipped" || a.status === "skipped_low_fit" || a.status === "skipped_filter")) {
        return false;
      }
      if (easyOnly && !a.is_easy_apply) return false;
      if ((Number(a.fit_score) || 0) < minScore) return false;
      if (region !== "all") {
        const matchers = REGION_MATCHERS[region] || [region];
        const loc = String(a.location || "").toLowerCase();
        if (!matchers.some((m) => loc.includes(m))) return false;
      }
      if (qLow) {
        const hay = `${a.title || ""} ${a.company || ""} ${a.location || ""} ${a.job_summary || ""} ${a.reason || ""}`.toLowerCase();
        if (!hay.includes(qLow)) return false;
      }
      return true;
    });
  }

  function updateFilterIndicator() {
    const { easyOnly, includeSkipped, minScore, region } = state.filters;
    const active = easyOnly || includeSkipped || minScore > 0 || region !== "all";
    const dot = $("#filter-active-dot");
    if (dot) dot.classList.toggle("hidden", !active);
  }

  function updateApplicationsSubtitle() {
    if (state.tab !== "applications") return;
    const items = getFilteredApplications();
    const queueCnt = items.filter((a) => bucketForStage(a.pipeline_stage || a.status) === "queue").length;
    const appliedCnt = items.filter((a) => bucketForStage(a.pipeline_stage || a.status) === "applied").length;
    const intCnt = items.filter((a) => bucketForStage(a.pipeline_stage || a.status) === "interview").length;
    $("#page-subtitle").textContent = `${items.length} visible roles · ${queueCnt} in queue · ${appliedCnt} applied · ${intCnt} interviews`;
  }

  async function loadApplications() {
    try {
      const res = await api("/api/applications?include_skipped=true&limit=500");
      state.applications = res.items || [];
      const activeCount = state.applications.filter(
        (a) => (a.pipeline_stage || a.status) !== "skipped" && a.status !== "skipped_low_fit" && a.status !== "skipped_filter"
      ).length;
      const badge = $("#nav-badge-apps");
      if (badge) badge.textContent = String(activeCount);
      renderApplicationsView(false);
    } catch (err) {
      toast(`Failed to load applications: ${err.message}`, "err");
    }
  }

  function renderApplicationsView(animate = false) {
    const stage = $("#apps-view-stage");
    if (!stage) return;
    updateFilterIndicator();
    updateApplicationsSubtitle();

    const items = getFilteredApplications();

    if (animate) {
      stage.classList.remove("anim-enter");
      void stage.offsetWidth;
      stage.classList.add("anim-enter");
    }

    if (state.view === "board") {
      renderBoardView(stage, items);
    } else if (state.view === "list") {
      renderListView(stage, items);
    } else {
      renderTimelineView(stage, items);
    }
  }

  // ---------------- VIEW 1: KANBAN BOARD ----------------
  function renderBoardView(stage, items) {
    const grouped = Object.fromEntries(STAGE_BUCKETS.map((b) => [b.id, []]));
    for (const item of items) {
      grouped[bucketForStage(item.pipeline_stage || item.status)].push(item);
    }

    stage.innerHTML = `
      <div class="kanban-board">
        ${STAGE_BUCKETS.map((bucket) => {
          const cards = grouped[bucket.id];
          return `
            <div class="kanban-col" data-bucket="${bucket.id}" data-drop-stage="${bucket.dropStage}">
              <div class="kanban-col-head">
                <div class="col-title-group">
                  <span class="stage-icon" style="color:${bucket.iconColor}">${bucket.icon}</span>
                  <span>${esc(bucket.label)}</span>
                </div>
                <span class="col-count">${cards.length}</span>
              </div>
              <div class="kanban-cards">
                ${
                  cards.length
                    ? cards.map((a, idx) => renderBoardCard(a, idx)).join("")
                    : `<div class="empty-state">Drop a card here or run Auto-Apply</div>`
                }
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;

    // Bind card click & drag
    stage.querySelectorAll(".job-card").forEach((card) => {
      const jobId = card.dataset.jobId;
      card.addEventListener("click", () => openApplicationDrawer(jobId));
      card.addEventListener("dragstart", (e) => {
        state.draggedJobId = jobId;
        card.classList.add("dragging");
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", jobId);
        }
      });
      card.addEventListener("dragend", () => {
        card.classList.remove("dragging");
        stage.querySelectorAll(".kanban-col.drag-over").forEach((c) => c.classList.remove("drag-over"));
      });
    });

    // Bind column drop targets
    stage.querySelectorAll(".kanban-col").forEach((col) => {
      col.addEventListener("dragover", (e) => {
        e.preventDefault();
        col.classList.add("drag-over");
      });
      col.addEventListener("dragleave", (e) => {
        if (!col.contains(e.relatedTarget)) {
          col.classList.remove("drag-over");
        }
      });
      col.addEventListener("drop", async (e) => {
        e.preventDefault();
        col.classList.remove("drag-over");
        const jobId = e.dataTransfer?.getData("text/plain") || state.draggedJobId;
        const dropStage = col.dataset.dropStage;
        const targetBucket = col.dataset.bucket;
        if (!jobId || !dropStage) return;

        const existing = state.applications.find((x) => x.job_id === jobId);
        if (!existing || bucketForStage(existing.pipeline_stage || existing.status) === targetBucket) return;

        await moveApplicationStage(jobId, dropStage);
      });
    });
  }

  function renderBoardCard(a, idx) {
    const score = Number(a.fit_score) || 0;
    const stage = a.pipeline_stage || a.status || "external_ready";
    const isHighFit = score >= 82;
    const isInterview = ["interview", "assessment", "offer"].includes(stage);
    const isReview = stage === "needs_review";
    const desc = a.job_summary || a.reason || `${a.location || "Remote"} · ${a.work_mode || "Unspecified"}`;

    let statusPill = "";
    if (isInterview) {
      statusPill = `<span class="tag-pill emerald">★ ${esc(stage)}</span>`;
    } else if (isReview) {
      statusPill = `<span class="tag-pill urgent">⚑ Review</span>`;
    } else if (isHighFit) {
      statusPill = `<span class="tag-pill urgent">⚑ High Fit</span>`;
    } else if (a.is_easy_apply) {
      statusPill = `<span class="tag-pill sky">⚡ Easy</span>`;
    }

    const compInit = initials(a.company);
    const regCode = countryCodeFromLocation(a.location);
    const delay = Math.min(idx * 25, 220);

    return `
      <article class="job-card" draggable="true" data-job-id="${esc(a.job_id)}" style="animation-delay:${delay}ms">
        <div class="card-tags-row">
          <div class="tag-group">
            <span class="tag-pill" title="${esc(a.company)}">${esc(a.company || "Company")}</span>
            ${statusPill}
          </div>
        </div>
        <div class="card-title">${esc(a.title || "Untitled Role")}</div>
        <div class="card-desc">${esc(desc)}</div>
        <div class="card-progress-row">
          ${renderFitRing(score, isHighFit || isInterview)}
          <span class="ring-pct">${score}%</span>
        </div>
        <div class="card-footer-row">
          <div class="avatar-stack" title="${esc(a.company)} · ${esc(a.location)}">
            <span class="mini-avatar" style="background:${hashColor(a.company)}">${esc(compInit)}</span>
            <span class="mini-avatar" style="background:${hashColor(regCode + "reg")}">${esc(regCode)}</span>
          </div>
          <div class="card-meta-right">
            ${a.cv_pdf_path ? `<span title="Tailored/Attached CV PDF">📄</span>` : ""}
            <span class="date-chip">${esc(formatShortDate(a.created_date || a.updated_at))}</span>
          </div>
        </div>
      </article>
    `;
  }

  async function moveApplicationStage(jobId, nextStage) {
    try {
      const res = await api(`/api/applications/${encodeURIComponent(jobId)}`, {
        method: "PATCH",
        body: JSON.stringify({ pipeline_stage: nextStage, sync_spreadsheets: false }),
      });
      const idx = state.applications.findIndex((x) => x.job_id === jobId);
      if (idx >= 0 && res.item) {
        state.applications[idx] = res.item;
      }
      toast(`Moved to "${nextStage.replace("_", " ")}"`, "ok");
      renderApplicationsView(false);
      loadOverview();
    } catch (err) {
      toast(`Could not move card: ${err.message}`, "err");
    }
  }

  // ---------------- VIEW 2: GROUPED LIST + HOVER TOOLTIP ----------------
  function renderListView(stage, items) {
    if (!items.length) {
      stage.innerHTML = `<div class="list-shell"><div class="empty-state">No applications match your current search &amp; filters.</div></div>`;
      return;
    }

    const grouped = Object.fromEntries(STAGE_BUCKETS.map((b) => [b.id, []]));
    for (const item of items) {
      grouped[bucketForStage(item.pipeline_stage || item.status)].push(item);
    }

    const sectionsHtml = STAGE_BUCKETS.map((bucket) => {
      const rows = grouped[bucket.id];
      if (!rows.length) return "";
      return `
        <div class="list-group-header">
          <span class="stage-icon" style="color:${bucket.iconColor}">${bucket.icon}</span>
          <span>${esc(bucket.label)}</span>
          <span class="col-count">${rows.length}</span>
        </div>
        ${rows
          .map((a, idx) => {
            const score = Number(a.fit_score) || 0;
            const st = a.pipeline_stage || a.status || "external_ready";
            const isUrgent = score >= 82 || st === "needs_review";
            const pillCls = isUrgent ? "urgent" : STAGE_PILL_COLOR[st] || "";
            const pillLabel =
              st === "needs_review"
                ? "⚑ Review"
                : score >= 82
                ? "⚑ High Fit"
                : a.is_easy_apply
                ? "Easy Apply"
                : "External";
            const delay = Math.min(idx * 18, 180);

            return `
              <div class="list-row" data-job-id="${esc(a.job_id)}" style="animation-delay:${delay}ms">
                <div class="list-role-cell">
                  <div class="role-icon-tile">${esc(initials(a.company))}</div>
                  <div class="list-role-text">
                    <div class="list-role-title">${esc(a.title)}</div>
                    <div class="list-role-company">${esc(a.company)} · ${esc(st.replace("_", " "))}</div>
                  </div>
                </div>
                <div><span class="tag-pill ${pillCls}">${esc(pillLabel)}</span></div>
                <div class="row-gap">
                  ${renderFitRing(score, isUrgent)}
                  <span class="ring-pct">${score}%</span>
                </div>
                <div class="list-role-company" title="${esc(a.location)}">${esc(a.location || "—")}</div>
                <div><span class="date-chip">${esc(formatShortDate(a.created_date || a.updated_at))}</span></div>
              </div>
            `;
          })
          .join("")}
      `;
    }).join("");

    stage.innerHTML = `
      <div class="list-shell">
        <div class="list-header-row">
          <div>Role</div>
          <div>Priority</div>
          <div>Fit Score</div>
          <div>Location</div>
          <div>Date</div>
        </div>
        ${sectionsHtml}
      </div>
    `;

    const appById = new Map(items.map((a) => [a.job_id, a]));
    stage.querySelectorAll(".list-row").forEach((row) => {
      const app = appById.get(row.dataset.jobId);
      row.addEventListener("click", () => {
        hideHoverTooltip();
        openApplicationDrawer(row.dataset.jobId);
      });
      row.addEventListener("mouseenter", (e) => showHoverTooltip(app, e.clientX, e.clientY));
      row.addEventListener("mousemove", (e) => showHoverTooltip(app, e.clientX, e.clientY));
      row.addEventListener("mouseleave", hideHoverTooltip);
    });
  }

  // ---------------- VIEW 3: TIMELINE / GANTT ----------------
  function buildTimelineAxis(items) {
    const parseDate = (s) => {
      if (!s) return null;
      const d = new Date(s.length === 10 ? `${s}T00:00:00` : s);
      return Number.isNaN(d.getTime()) ? null : new Date(d.getFullYear(), d.getMonth(), d.getDate());
    };

    const dates = [];
    for (const a of items) {
      const d1 = parseDate(a.created_date || a.updated_at);
      const d2 = parseDate(a.last_email_at || a.updated_at);
      if (d1) dates.push(d1);
      if (d2) dates.push(d2);
    }

    const today = new Date();
    const todayFloor = new Date(today.getFullYear(), today.getMonth(), today.getDate());
    let maxDate = dates.length ? new Date(Math.max(...dates.map((d) => d.getTime()), todayFloor.getTime())) : todayFloor;
    let minDate = dates.length ? new Date(Math.min(...dates.map((d) => d.getTime()))) : new Date(maxDate.getTime() - 6 * 86400000);

    // Clean 8-day window (6 days back + today + 1 day breathing room on right)
    const endDate = new Date(maxDate.getTime() + 86400000);
    const startDate = new Date(endDate.getTime() - 7 * 86400000);

    const days = [];
    const cur = new Date(startDate.getTime());
    while (cur <= endDate) {
      days.push(new Date(cur.getTime()));
      cur.setDate(cur.getDate() + 1);
    }
    return days;
  }

  function renderTimelineView(stage, items) {
    if (!items.length) {
      stage.innerHTML = `<div class="timeline-shell"><div class="empty-state">No applications match your current search &amp; filters.</div></div>`;
      return;
    }

    const days = buildTimelineAxis(items);
    const numDays = days.length;
    const minTs = days[0].getTime();
    const maxTs = days[numDays - 1].getTime() + 86400000;
    const totalSpan = Math.max(86400000, maxTs - minTs);

    const grouped = Object.fromEntries(STAGE_BUCKETS.map((b) => [b.id, []]));
    for (const item of items) {
      grouped[bucketForStage(item.pipeline_stage || item.status)].push(item);
    }

    const daysHeadHtml = days
      .map((d) => {
        const wk = d.toLocaleDateString("en-US", { weekday: "short" });
        const dm = d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
        return `<div class="tl-day-col">${esc(wk)} ${esc(dm)}</div>`;
      })
      .join("");

    const gridColsStyle = `grid-template-columns: repeat(${numDays}, minmax(0, 1fr))`;
    const gridLinesHtml = `<div class="tl-gridlines" style="${gridColsStyle}">${days.map(() => "<div></div>").join("")}</div>`;

    const bodyHtml = STAGE_BUCKETS.map((bucket) => {
      const rows = grouped[bucket.id];
      if (!rows.length) return "";
      return `
        <div class="tl-group-row">
          <div class="tl-group-title">
            <span class="stage-icon" style="color:${bucket.iconColor}">${bucket.icon}</span>
            <span>${esc(bucket.label)}</span>
            <span class="col-count">${rows.length}</span>
          </div>
          <div></div>
        </div>
        ${rows
          .map((a, idx) => {
            const score = Number(a.fit_score) || 0;
            const st = a.pipeline_stage || a.status || "external_ready";
            const isHighlight = score >= 80 || ["interview", "assessment", "offer"].includes(st);

            const startRaw = a.created_date ? new Date(`${a.created_date}T00:00:00`).getTime() : minTs;
            const endRaw = a.last_email_at
              ? new Date(a.last_email_at).getTime()
              : a.updated_at
              ? new Date(a.updated_at).getTime()
              : startRaw + 86400000;

            const clampedStart = Math.max(minTs, Math.min(maxTs - 86400000 * 2, Number.isNaN(startRaw) ? minTs : startRaw));
            const rawEnd = Math.max(clampedStart + 86400000 * 1.8, Number.isNaN(endRaw) ? clampedStart + 86400000 * 1.8 : endRaw + 86400000 * 1.1);
            const clampedEnd = Math.min(maxTs - 86400000 * 0.15, rawEnd);

            const rawLeft = Math.max(1.5, ((clampedStart - minTs) / totalSpan) * 100);
            const widthPct = Math.max(18, Math.min(36, ((clampedEnd - clampedStart) / totalSpan) * 100));
            const leftPct = Math.min(rawLeft, 97.5 - widthPct);
            const delay = Math.min(idx * 20, 180);

            return `
              <div class="tl-row" data-job-id="${esc(a.job_id)}" style="animation-delay:${delay}ms">
                <div class="tl-row-left">
                  <div class="role-icon-tile">${esc(initials(a.company))}</div>
                  <div class="list-role-text">
                    <div class="list-role-title">${esc(a.title)}</div>
                    <div class="list-role-company">${esc(a.company)}</div>
                  </div>
                </div>
                <div class="tl-track-cell">
                  ${gridLinesHtml}
                  <div class="tl-bar ${isHighlight ? "highlight" : "neutral-bar"}"
                       style="margin-left:${leftPct.toFixed(1)}%; width:${widthPct.toFixed(1)}%;">
                    <div class="tl-bar-fill" style="width:${score}%;"></div>
                    <span class="tl-bar-label">${esc(a.company)} · ${score}%</span>
                  </div>
                </div>
              </div>
            `;
          })
          .join("")}
      `;
    }).join("");

    stage.innerHTML = `
      <div class="timeline-shell">
        <div class="timeline-grid">
          <div class="tl-header">
            <div class="tl-head-left">Role &amp; Company</div>
            <div class="tl-days-head" style="${gridColsStyle}">${daysHeadHtml}</div>
          </div>
          ${bodyHtml}
        </div>
      </div>
    `;

    const appById = new Map(items.map((a) => [a.job_id, a]));
    stage.querySelectorAll(".tl-row").forEach((row) => {
      const app = appById.get(row.dataset.jobId);
      row.addEventListener("click", () => {
        hideHoverTooltip();
        openApplicationDrawer(row.dataset.jobId);
      });
      row.addEventListener("mouseenter", (e) => showHoverTooltip(app, e.clientX, e.clientY));
      row.addEventListener("mousemove", (e) => showHoverTooltip(app, e.clientX, e.clientY));
      row.addEventListener("mouseleave", hideHoverTooltip);
    });
  }

  // ---------------- Application Detail Drawer ----------------
  async function openApplicationDrawer(jobId) {
    state.activeJobId = jobId;
    try {
      const data = await api(`/api/applications/${encodeURIComponent(jobId)}`);
      const a = data.item;
      const packetText = data.packet_text || "";

      const matched = safeParseJson(a.matched_skills_json, []);
      const missing = safeParseJson(a.missing_skills_json, []);
      const answers = safeParseJson(a.answers_json, {});

      const st = a.pipeline_stage || a.status || "external_ready";
      $("#drawer-badges").innerHTML = `
        <span class="tag-pill ${STAGE_PILL_COLOR[st] || ""}">${esc(st.replace("_", " "))}</span>
        <span class="tag-pill ${a.fit_score >= 82 ? "urgent" : "sky"}">Fit ${a.fit_score}/100</span>
        <span class="tag-pill">${a.is_easy_apply ? "Easy Apply" : "External ATS"}</span>
        ${a.cv_mode ? `<span class="tag-pill">CV: ${esc(a.cv_mode)}</span>` : ""}
      `;
      $("#drawer-title").textContent = a.title;
      $("#drawer-subtitle").textContent = `${a.company} · ${a.location} · ${a.work_mode || "Unspecified"} · ${a.salary_info || "Not listed"}`;

      const stageOptions = ALL_STAGES.map(
        (s) => `<option value="${esc(s)}" ${st === s ? "selected" : ""}>${esc(s)}</option>`
      ).join("");

      const pdfUrl = a.cv_pdf_path ? `/api/files/artifact?path=${encodeURIComponent(a.cv_pdf_path)}` : "";
      const shotUrl = a.screenshot_path ? `/api/files/artifact?path=${encodeURIComponent(a.screenshot_path)}` : "";

      $("#drawer-body").innerHTML = `
        <div class="row-gap">
          ${a.url && a.url.startsWith("http") ? `<a class="pill-action sm" href="${esc(a.url)}" target="_blank">Open LinkedIn ↗</a>` : ""}
          ${a.external_apply_url && a.external_apply_url.startsWith("http") ? `<a class="pill-action primary sm" href="${esc(a.external_apply_url)}" target="_blank">Apply on ATS ↗</a>` : ""}
          ${pdfUrl ? `<a class="pill-action sm" href="${pdfUrl}&download=1">Download CV ↓</a>` : ""}
        </div>

        <div class="surface-card">
          <div class="card-head"><h3>Update Stage &amp; Notes</h3></div>
          <div class="form-grid">
            <label class="field">
              <span>Pipeline Stage</span>
              <select id="dr-stage" class="input">${stageOptions}</select>
            </label>
            <label class="field">
              <span>Created Date</span>
              <input class="input" value="${esc(a.created_date || "")}" disabled />
            </label>
            <label class="field full">
              <span>Reason / Notes</span>
              <textarea id="dr-reason" class="textarea" rows="3">${esc(a.reason || "")}</textarea>
            </label>
          </div>
          <div class="row-gap mt-12">
            <button class="pill-action primary sm" id="dr-save">Save Changes</button>
            <button class="pill-action sm" id="dr-save-sync">Save &amp; Sync Sheets</button>
            <button class="pill-action danger sm" id="dr-delete" style="margin-left:auto">Delete Record</button>
          </div>
        </div>

        ${
          a.job_summary
            ? `<div class="surface-card"><div class="card-head"><h3>AI Job Summary</h3></div><p class="muted" style="color:var(--ink-secondary);line-height:1.5">${esc(a.job_summary)}</p></div>`
            : ""
        }

        <div class="surface-card">
          <div class="card-head"><h3>Skill Match</h3></div>
          <div class="field-label">Matched Skills</div>
          <div class="skills-wrap mt-12">
            ${matched.length ? matched.map((s) => `<span class="tag-pill emerald">${esc(s)}</span>`).join("") : `<span class="muted">None recorded</span>`}
          </div>
          <div class="field-label mt-12">Missing / Gaps</div>
          <div class="skills-wrap mt-12">
            ${missing.length ? missing.map((s) => `<span class="tag-pill rose">${esc(s)}</span>`).join("") : `<span class="muted">None</span>`}
          </div>
        </div>

        ${
          Object.keys(answers).length
            ? `<div class="surface-card"><div class="card-head"><h3>Easy Apply Screening Answers</h3></div><pre class="code-log compact">${esc(JSON.stringify(answers, null, 2))}</pre></div>`
            : ""
        }

        ${
          packetText
            ? `<div class="surface-card"><div class="card-head"><h3>External ATS Packet</h3></div><pre class="code-log compact">${esc(packetText)}</pre></div>`
            : ""
        }

        ${
          pdfUrl
            ? `<div class="surface-card"><div class="card-head"><h3>Tailored CV Preview</h3></div><div class="pdf-frame"><iframe src="${pdfUrl}" title="CV Preview"></iframe></div></div>`
            : ""
        }

        ${
          shotUrl
            ? `<div class="surface-card"><div class="card-head"><h3>Submission Audit Screenshot</h3></div><img src="${shotUrl}" alt="Screenshot" style="width:100%;border-radius:10px;border:1px solid var(--border);" /></div>`
            : ""
        }
      `;

      const saveFn = async (syncSheets) => {
        try {
          const res = await api(`/api/applications/${encodeURIComponent(jobId)}`, {
            method: "PATCH",
            body: JSON.stringify({
              pipeline_stage: $("#dr-stage").value,
              reason: $("#dr-reason").value,
              sync_spreadsheets: syncSheets,
            }),
          });
          const idx = state.applications.findIndex((x) => x.job_id === jobId);
          if (idx >= 0 && res.item) state.applications[idx] = res.item;
          toast(syncSheets ? "Saved & synced spreadsheets!" : "Application updated!", "ok");
          renderApplicationsView(false);
          loadOverview();
          closeDrawer();
        } catch (err) {
          toast(`Save failed: ${err.message}`, "err");
        }
      };

      $("#dr-save").addEventListener("click", () => saveFn(false));
      $("#dr-save-sync").addEventListener("click", () => saveFn(true));
      $("#dr-delete").addEventListener("click", async () => {
        try {
          await api(`/api/applications/${encodeURIComponent(jobId)}`, { method: "DELETE" });
          state.applications = state.applications.filter((x) => x.job_id !== jobId);
          toast("Deleted application record.", "ok");
          closeDrawer();
          renderApplicationsView(false);
          loadOverview();
        } catch (err) {
          toast(`Delete failed: ${err.message}`, "err");
        }
      });

      $("#drawer-backdrop").classList.remove("hidden");
      $("#app-drawer").classList.remove("hidden");
    } catch (err) {
      toast(`Failed to open application: ${err.message}`, "err");
    }
  }

  function closeDrawer() {
    $("#drawer-backdrop").classList.add("hidden");
    $("#app-drawer").classList.add("hidden");
    state.activeJobId = null;
  }

  // ---------------- Overview & Sidebar Quota ----------------
  async function loadOverview() {
    try {
      const ov = await api("/api/overview");
      state.overview = ov;
      renderSidebarQuota(ov);
      if (state.tab === "overview") {
        renderOverview(ov);
      }
    } catch {
      // silent during polling
    }
  }

  function renderSidebarQuota(ov) {
    const q = ov.quotas || {};
    const auto = ov.automation || {};
    const easyDone = Number(q.easy_done_today || 0);
    const easyMax = Math.max(1, Number(q.max_easy_apply_per_day || 8));
    const extDone = Number(q.ext_done_today || 0);
    const extMax = Math.max(1, Number(q.max_external_packets_per_day || 10));
    const totalPct = Math.min(100, Math.round(((easyDone + extDone) / (easyMax + extMax)) * 100));

    $("#sidebar-quota-pct").textContent = `${totalPct}%`;
    $("#sidebar-quota-fill").style.width = `${totalPct}%`;
    $("#sidebar-quota-sub").textContent = `${easyDone}/${easyMax} Easy · ${extDone}/${extMax} External`;

    const dot = $("#sidebar-status-dot");
    const txt = $("#sidebar-status-text");
    dot.className = "status-dot";
    if (auto.is_running) {
      dot.classList.add("running");
      txt.textContent = `Running (${auto.running_processes.length} proc)`;
    } else if (auto.is_paused_today) {
      dot.classList.add("paused");
      txt.textContent = "Paused (LinkedIn check)";
    } else if (auto.is_done_today) {
      dot.classList.add("done");
      txt.textContent = "Daily run complete";
    } else {
      txt.textContent = "Ready · Catch-up armed";
    }

    $("#btn-stop-run").classList.toggle("hidden", !auto.is_running);
  }

  function renderOverview(ov) {
    const s = ov.summary || {};
    const q = ov.quotas || {};
    const auto = ov.automation || {};
    const h = ov.health || {};
    const links = ov.links || {};

    const stageCounts = s.stage_counts || {};
    const totalApplied = s.total_applied ?? (stageCounts.applied || 0) + (stageCounts.received || 0);
    const totalInterviews = (s.invitations_or_interviews ?? 0) + (s.assessments ?? 0) + (s.offers ?? 0);
    const kpis = [
      { label: "Evaluated", value: s.total_evaluated ?? 0, sub: `${ov.queries_count || 0} active queries` },
      { label: "Applied", value: totalApplied, sub: `${s.waiting_response ?? 0} awaiting · ${s.response_rate_pct ?? 0}% resp` },
      { label: "External Queue", value: s.external_ready ?? 0, sub: "Ready ATS packets" },
      { label: "Needs Review", value: s.needs_review ?? 0, sub: "Human check" },
      { label: "Interviews", value: totalInterviews, sub: `${s.offers ?? 0} offers · ${s.matched_emails ?? 0} emails` },
      { label: "Rejected / Ignored", value: (s.rejected ?? 0) + (s.ignored ?? 0), sub: `${s.rejected ?? 0} rej · ${s.ignored ?? 0} ign` },
    ];

    $("#kpi-grid").innerHTML = kpis
      .map(
        (k) => `
      <div class="kpi-card">
        <div class="kpi-label">${esc(k.label)}</div>
        <div class="kpi-value">${esc(k.value)}</div>
        <div class="kpi-sub">${esc(k.sub)}</div>
      </div>`
      )
      .join("");

    const easyPct = Math.min(100, Math.round(((q.easy_done_today || 0) / Math.max(1, q.max_easy_apply_per_day || 1)) * 100));
    const extPct = Math.min(100, Math.round(((q.ext_done_today || 0) / Math.max(1, q.max_external_packets_per_day || 1)) * 100));

    $("#quotas-panel").innerHTML = `
      <div class="quota-row">
        <div class="quota-row-head"><span>Easy Apply Today</span><span>${q.easy_done_today || 0} / ${q.max_easy_apply_per_day || 8}</span></div>
        <div class="quota-bar-track"><div class="quota-bar-fill" style="width:${easyPct}%"></div></div>
      </div>
      <div class="quota-row">
        <div class="quota-row-head"><span>External ATS Packets Today</span><span>${q.ext_done_today || 0} / ${q.max_external_packets_per_day || 10}</span></div>
        <div class="quota-bar-track"><div class="quota-bar-fill" style="width:${extPct}%"></div></div>
      </div>
      <p class="muted mt-12">Daily lock stamp: <strong>${esc(auto.daily_done_stamp || "Not stamped today")}</strong>${auto.is_paused_today ? " · Paused on security challenge" : ""}</p>
    `;

    const checks = [
      ["OpenRouter LLM", h.openrouter_ok],
      ["Base CV PDF", h.base_cv_exists],
      ["pdflatex Engine", h.pdflatex_ok],
      ["Google Sheets OAuth", h.google_oauth_ok],
      ["Gmail IMAP/API", h.gmail_imap_ok || h.google_oauth_ok],
      ["Auto-Submit Ready", h.ready_for_auto_submit],
    ];

    $("#health-panel").innerHTML = `
      <div class="health-grid">
        ${checks
          .map(
            ([label, ok]) => `
          <div class="health-chip">
            <span>${esc(label)}</span>
            <span class="tag-pill ${ok ? "emerald" : "rose"}">${ok ? "OK" : "Missing"}</span>
          </div>`
          )
          .join("")}
      </div>
    `;

    $("#tracker-links").innerHTML = `
      ${links.google_sheet_url ? `<a class="pill-action sm" href="${esc(links.google_sheet_url)}" target="_blank">Google Sheet ↗</a>` : ""}
      ${links.excel_path ? `<a class="pill-action sm" href="/api/files/artifact?path=${encodeURIComponent(links.excel_path)}&download=1">Excel ↓</a>` : ""}
    `;
  }

  async function loadOverviewExtras() {
    try {
      const [appsRes, logRes] = await Promise.all([
        api("/api/applications?include_skipped=false&limit=60"),
        api("/api/logs?name=daily-apply&lines=45"),
      ]);
      const queue = (appsRes.items || [])
        .filter((a) => ["external_ready", "needs_review"].includes(a.pipeline_stage))
        .slice(0, 7);

      $("#overview-queue").innerHTML = queue.length
        ? `<div class="queue-stack">${queue
            .map(
              (a) => `
          <div class="queue-item" data-job-id="${esc(a.job_id)}">
            <div>
              <div class="list-role-title">${esc(a.title)} · ${esc(a.company)}</div>
              <div class="list-role-company">${esc(a.location)} · Fit ${a.fit_score}/100</div>
            </div>
            <span class="tag-pill ${STAGE_PILL_COLOR[a.pipeline_stage] || ""}">${esc(a.pipeline_stage.replace("_", " "))}</span>
          </div>`
            )
            .join("")}</div>`
        : `<div class="empty-state">No pending External ATS packets or Needs Review roles.</div>`;

      $$("#overview-queue .queue-item").forEach((el) =>
        el.addEventListener("click", () => openApplicationDrawer(el.dataset.jobId))
      );

      const box = $("#dashboard-log-tail");
      box.textContent = logRes.content || "No daily-apply.log entries yet.";
      box.scrollTop = box.scrollHeight;
    } catch {
      // ignore transient
    }
  }

  // ---------------- Reports & Emails ----------------
  async function loadReports() {
    try {
      const res = await api("/api/reports");
      const items = res.items || [];
      const sel = $("#report-select");
      sel.innerHTML = items.map((r) => `<option value="${esc(r.name)}">${esc(r.name)}</option>`).join("");
      if (items.length) {
        const rep = await api(`/api/reports/${encodeURIComponent(items[0].name)}`);
        $("#report-content").textContent = rep.content;
      } else {
        $("#report-content").textContent = "No markdown reports generated yet.";
      }
    } catch (err) {
      toast(`Failed to load reports: ${err.message}`, "err");
    }
  }

  async function loadEmails() {
    try {
      const res = await api("/api/emails?limit=100");
      const items = res.items || [];
      state.emails = items;
      const badge = $("#nav-badge-emails");
      if (badge) badge.textContent = String(items.length);

      $("#emails-tbody").innerHTML = items.length
        ? items
            .map((e) => {
              const cls =
                e.classification === "rejected"
                  ? "rose"
                  : ["interview_invitation", "offer", "assessment"].includes(e.classification)
                  ? "emerald"
                  : "sky";
              return `
                <tr>
                  <td class="muted">${esc((e.received_at || "").slice(0, 10))}</td>
                  <td><span class="tag-pill ${cls}">${esc(e.classification)}</span></td>
                  <td>
                    <div class="list-role-title">${esc(e.matched_company || e.job_company || "—")}</div>
                    <div class="list-role-company">${esc(e.job_title || e.sender || "")}</div>
                  </td>
                  <td>
                    <div class="list-role-title">${esc(e.subject)}</div>
                    <div class="list-role-company">${esc(e.ai_summary || e.snippet || "")}</div>
                  </td>
                </tr>`;
            })
            .join("")
        : `<tr><td colspan="4" class="empty-state">No synced recruiter emails yet.</td></tr>`;
    } catch (err) {
      toast(`Failed to load emails: ${err.message}`, "err");
    }
  }

  // ---------------- Search & Regions Config ----------------
  async function loadSearchConfig() {
    try {
      const res = await api("/api/config/search");
      state.searchConfig = res.config;
      renderSearchConfig();
    } catch (err) {
      toast(`Failed to load search.yaml: ${err.message}`, "err");
    }
  }

  function renderSearchConfig() {
    const c = state.searchConfig;
    const dl = c.daily_limits || {};
    const sc = c.scoring || {};
    const cv = c.cv_strategy || {};
    const pc = c.pacing || {};
    const br = c.browser || {};
    const fl = c.filters || {};
    const tr = c.tracking || {};

    $("#search-limits-form").innerHTML = `
      <label class="field"><span>Max Easy Apply / Day</span><input id="sc-max-easy" type="number" class="input" value="${esc(dl.max_easy_apply_per_day ?? 8)}" /></label>
      <label class="field"><span>Max External Packets / Day</span><input id="sc-max-ext" type="number" class="input" value="${esc(dl.max_external_packets_per_day ?? 10)}" /></label>
      <label class="field"><span>Max Jobs Inspected / Run</span><input id="sc-max-inspect" type="number" class="input" value="${esc(dl.max_jobs_to_inspect_per_run ?? 60)}" /></label>
      <label class="field"><span>Min Fit Score (Easy Apply)</span><input id="sc-min-easy" type="number" class="input" value="${esc(sc.min_fit_score_easy_apply ?? 76)}" /></label>
      <label class="field"><span>Min Fit Score (External ATS)</span><input id="sc-min-ext" type="number" class="input" value="${esc(sc.min_fit_score_external ?? 78)}" /></label>
    `;

    $("#search-strategy-form").innerHTML = `
      <label class="field">
        <span>CV Strategy Mode</span>
        <select id="sc-cv-mode" class="input">
          <option value="default_for_related" ${cv.mode === "default_for_related" ? "selected" : ""}>default_for_related (Fast + Smart)</option>
          <option value="default_only" ${cv.mode === "default_only" ? "selected" : ""}>default_only (Fastest)</option>
          <option value="always_tailor" ${cv.mode === "always_tailor" ? "selected" : ""}>always_tailor (Custom LaTeX each job)</option>
        </select>
      </label>
      <label class="field"><span>Default CV Min Fit Score</span><input id="sc-cv-min" type="number" class="input" value="${esc(cv.default_cv_min_fit_score ?? 82)}" /></label>
      <label class="field"><span>Min Delay (sec)</span><input id="sc-delay-min" type="number" step="0.5" class="input" value="${esc(pc.min_delay_seconds ?? 4)}" /></label>
      <label class="field"><span>Max Delay (sec)</span><input id="sc-delay-max" type="number" step="0.5" class="input" value="${esc(pc.max_delay_seconds ?? 9)}" /></label>
      <label class="checkbox-tile"><input id="sc-headless" type="checkbox" ${br.headless ? "checked" : ""} /><span>Run Browser Headless</span></label>
      <label class="checkbox-tile"><input id="sc-auto-sync" type="checkbox" ${tr.auto_sync_after_run !== false ? "checked" : ""} /><span>Auto-Sync Excel &amp; Google Sheet</span></label>
    `;

    $("#search-filters-form").innerHTML = `
      <label class="field"><span>Excluded Title Keywords (one per line)</span><textarea id="sc-excl-titles" class="textarea" rows="5">${esc((fl.exclude_title_keywords || []).join("\n"))}</textarea></label>
      <label class="field"><span>Excluded Companies (one per line)</span><textarea id="sc-excl-comp" class="textarea" rows="5">${esc((fl.exclude_companies || []).join("\n"))}</textarea></label>
      <label class="field"><span>Accepted Working Languages (comma-separated)</span><input id="sc-langs" class="input" value="${esc((fl.accepted_languages || []).join(", "))}" /></label>
      <label class="field"><span>Mark Ignored After (days)</span><input id="sc-ignored-days" type="number" class="input" value="${esc(tr.ignored_after_days ?? 14)}" /></label>
    `;

    renderQueriesList();
  }

  function renderQueriesList() {
    const queries = state.searchConfig.queries || [];
    $("#queries-list").innerHTML = queries
      .map(
        (q, idx) => `
      <div class="query-row-card" data-q-idx="${idx}">
        <div class="query-row-head">
          <span class="query-rank">Priority #${idx + 1} · ${esc(q.keywords || "")} @ ${esc(q.location || "")}</span>
          <div class="row-gap">
            <button class="pill-action sm" data-move="${idx}:-1" ${idx === 0 ? "disabled" : ""}>↑ Up</button>
            <button class="pill-action sm" data-move="${idx}:1" ${idx === queries.length - 1 ? "disabled" : ""}>↓ Down</button>
            <button class="pill-action danger sm" data-del-q="${idx}">Remove</button>
          </div>
        </div>
        <div class="query-fields">
          <label class="field"><span>Keywords</span><input class="input" data-qf="keywords" value="${esc(q.keywords || "")}" /></label>
          <label class="field"><span>Location Label</span><input class="input" data-qf="location" value="${esc(q.location || "")}" /></label>
          <label class="field"><span>LinkedIn GeoID</span><input class="input" data-qf="geo_id" value="${esc(q.geo_id || "")}" /></label>
          <label class="field">
            <span>Posted Within</span>
            <select class="input" data-qf="time_posted">
              <option value="r86400" ${q.time_posted === "r86400" ? "selected" : ""}>Past 24h</option>
              <option value="r604800" ${!q.time_posted || q.time_posted === "r604800" ? "selected" : ""}>Past 7 days</option>
              <option value="r2592000" ${q.time_posted === "r2592000" ? "selected" : ""}>Past 30 days</option>
            </select>
          </label>
          <label class="field"><span>Budget</span><input type="number" class="input" data-qf="max_inspect" value="${esc(q.max_inspect ?? 8)}" /></label>
          <label class="field"><span>Pages</span><input type="number" class="input" data-qf="max_pages" value="${esc(q.max_pages ?? 1)}" /></label>
          <label class="checkbox-tile"><input type="checkbox" data-qf="easy_apply_only" ${q.easy_apply_only ? "checked" : ""} /><span>Easy Only</span></label>
        </div>
      </div>`
      )
      .join("");

    $$("#queries-list [data-move]").forEach((btn) =>
      btn.addEventListener("click", () => {
        syncQueriesFromDom();
        const [idxStr, deltaStr] = btn.dataset.move.split(":");
        const i = Number(idxStr);
        const j = i + Number(deltaStr);
        const arr = state.searchConfig.queries;
        if (j >= 0 && j < arr.length) {
          [arr[i], arr[j]] = [arr[j], arr[i]];
          renderQueriesList();
        }
      })
    );
    $$("#queries-list [data-del-q]").forEach((btn) =>
      btn.addEventListener("click", () => {
        syncQueriesFromDom();
        state.searchConfig.queries.splice(Number(btn.dataset.delQ), 1);
        renderQueriesList();
      })
    );
  }

  function syncQueriesFromDom() {
    const cards = $$("#queries-list .query-row-card");
    state.searchConfig.queries = cards.map((card, i) => {
      const prev = state.searchConfig.queries[i] || {};
      const get = (f) => card.querySelector(`[data-qf="${f}"]`);
      return {
        ...prev,
        keywords: get("keywords").value.trim(),
        location: get("location").value.trim(),
        geo_id: get("geo_id").value.trim(),
        time_posted: get("time_posted").value,
        easy_apply_only: get("easy_apply_only").checked,
        max_pages: Number(get("max_pages").value || 1),
        max_inspect: Number(get("max_inspect").value || 8),
      };
    });
  }

  async function saveSearchConfig() {
    syncQueriesFromDom();
    const c = state.searchConfig;
    c.daily_limits = {
      ...(c.daily_limits || {}),
      max_easy_apply_per_day: Number($("#sc-max-easy").value || 8),
      max_external_packets_per_day: Number($("#sc-max-ext").value || 10),
      max_jobs_to_inspect_per_run: Number($("#sc-max-inspect").value || 60),
    };
    c.scoring = {
      ...(c.scoring || {}),
      min_fit_score_easy_apply: Number($("#sc-min-easy").value || 76),
      min_fit_score_external: Number($("#sc-min-ext").value || 78),
    };
    c.cv_strategy = {
      ...(c.cv_strategy || {}),
      mode: $("#sc-cv-mode").value,
      default_cv_min_fit_score: Number($("#sc-cv-min").value || 82),
    };
    c.pacing = {
      ...(c.pacing || {}),
      min_delay_seconds: Number($("#sc-delay-min").value || 4),
      max_delay_seconds: Number($("#sc-delay-max").value || 9),
    };
    c.browser = {
      ...(c.browser || {}),
      headless: $("#sc-headless").checked,
    };
    c.filters = {
      ...(c.filters || {}),
      exclude_title_keywords: $("#sc-excl-titles").value.split("\n").map((s) => s.trim()).filter(Boolean),
      exclude_companies: $("#sc-excl-comp").value.split("\n").map((s) => s.trim()).filter(Boolean),
      accepted_languages: $("#sc-langs").value.split(",").map((s) => s.trim()).filter(Boolean),
    };
    c.tracking = {
      ...(c.tracking || {}),
      auto_sync_after_run: $("#sc-auto-sync").checked,
      ignored_after_days: Number($("#sc-ignored-days").value || 14),
    };

    try {
      const res = await api("/api/config/search", {
        method: "PUT",
        body: JSON.stringify({ config: c }),
      });
      state.searchConfig = res.config;
      toast("Saved config/search.yaml!", "ok");
      loadOverview();
    } catch (err) {
      toast(`Failed to save search.yaml: ${err.message}`, "err");
    }
  }

  async function runGeoLookup() {
    const q = $("#geo-lookup-input").value.trim();
    if (q.length < 2) return toast("Type at least 2 characters to search GeoIDs.", "err");
    try {
      const res = await api(`/api/geo-search?q=${encodeURIComponent(q)}`);
      const items = res.items || [];
      const box = $("#geo-lookup-results");
      if (!items.length) {
        box.innerHTML = `<span class="muted">No GeoID matches found.</span>`;
        return;
      }
      box.innerHTML = items
        .map(
          (g) =>
            `<button class="geo-chip" data-geo-id="${esc(g.id)}" data-geo-name="${esc(g.displayName)}">+ ${esc(g.displayName)} (${esc(g.id)})</button>`
        )
        .join("");
      box.querySelectorAll(".geo-chip").forEach((chip) =>
        chip.addEventListener("click", () => {
          syncQueriesFromDom();
          state.searchConfig.queries.push({
            keywords: "AI Engineer",
            location: chip.dataset.geoName,
            geo_id: chip.dataset.geoId,
            time_posted: "r604800",
            easy_apply_only: false,
            max_pages: 1,
            max_inspect: 6,
          });
          renderQueriesList();
          toast(`Added query for ${chip.dataset.geoName}!`, "ok");
        })
      );
    } catch (err) {
      toast(`Geo lookup error: ${err.message}`, "err");
    }
  }

  // ---------------- Profile, Visa Rules & Base CV ----------------
  async function loadProfileAndCv() {
    try {
      const [profRes, cvRes] = await Promise.all([
        api("/api/config/profile"),
        api("/api/config/base-cv"),
      ]);
      state.profileConfig = profRes.profile;
      renderProfileForm();
      $("#base-cv-tex").value = cvRes.tex || "";
      if (cvRes.pdf_exists) {
        const pdfUrl = `/api/files/artifact?path=${encodeURIComponent(cvRes.pdf_path)}&t=${Date.now()}`;
        $("#base-cv-iframe").src = pdfUrl;
        $("#btn-download-base-cv").href = `${pdfUrl}&download=1`;
      }
    } catch (err) {
      toast(`Failed to load profile/CV: ${err.message}`, "err");
    }
  }

  function renderProfileForm() {
    const p = state.profileConfig || {};
    const id = p.identity || {};
    const lg = p.logistics || {};
    const langs = p.languages || {};
    const yrs = p.experience_years || {};
    const prefs = p.preferences || {};

    $("#profile-identity-form").innerHTML = `
      <label class="field"><span>Full Name</span><input id="pf-name" class="input" value="${esc(id.full_name || "")}" /></label>
      <label class="field"><span>Headline</span><input id="pf-headline" class="input" value="${esc(id.headline || "")}" /></label>
      <label class="field"><span>Email</span><input id="pf-email" class="input" value="${esc(id.email || "")}" /></label>
      <label class="field"><span>Phone</span><input id="pf-phone" class="input" value="${esc(id.phone_number || "")}" /></label>
      <label class="field"><span>Location Display</span><input id="pf-loc" class="input" value="${esc(id.location_display || "")}" /></label>
      <label class="field"><span>LinkedIn URL</span><input id="pf-linkedin" class="input" value="${esc(id.linkedin_url || "")}" /></label>
      <label class="field"><span>GitHub URL</span><input id="pf-github" class="input" value="${esc(id.github_url || "")}" /></label>
      <label class="field"><span>Portfolio / Website</span><input id="pf-website" class="input" value="${esc(id.website_url || "")}" /></label>
      <label class="field"><span>Date of Birth (Optional, DD-MM-YYYY)</span><input id="pf-dob" class="input" placeholder="e.g. 15-05-1998" value="${esc(id.date_of_birth || "")}" /></label>
      <label class="field"><span>Gender (Optional)</span><input id="pf-gender" class="input" placeholder="Male / Female / Prefer not to say" value="${esc(id.gender || "")}" /></label>
    `;

    $("#profile-logistics-form").innerHTML = `
      <label class="field"><span>Citizenship</span><input id="pf-cit" class="input" value="${esc(lg.citizenship || "")}" /></label>
      <label class="field"><span>Expected Salary (EUR)</span><input id="pf-sal" type="number" class="input" value="${esc(lg.expected_annual_salary_eur ?? 45000)}" /></label>
      <label class="field"><span>Minimum Salary (EUR)</span><input id="pf-min-sal" type="number" class="input" value="${esc(lg.min_annual_salary_eur ?? 30000)}" /></label>
      <label class="field"><span>Notice Period (Days)</span><input id="pf-notice" type="number" class="input" value="${esc(lg.notice_period_days ?? 30)}" /></label>
      <label class="checkbox-tile"><input id="pf-auth-it" type="checkbox" ${lg.authorized_to_work_in_italy !== false ? "checked" : ""} /><span>Authorized to work in Italy</span></label>
      <label class="checkbox-tile"><input id="pf-auth-eu" type="checkbox" ${lg.authorized_to_work_in_eu ? "checked" : ""} /><span>Authorized across EU without permit</span></label>
      <label class="checkbox-tile"><input id="pf-spons-it" type="checkbox" ${lg.requires_visa_sponsorship ? "checked" : ""} /><span>Italy requires sponsorship</span></label>
      <label class="checkbox-tile"><input id="pf-spons-eu" type="checkbox" ${lg.non_italy_eu_requires_visa_sponsorship !== false ? "checked" : ""} /><span>Non-Italy EU / CH requires sponsorship</span></label>
      <label class="checkbox-tile"><input id="pf-spons-ca" type="checkbox" ${lg.central_asia_requires_visa_sponsorship ? "checked" : ""} /><span>Central Asia requires sponsorship</span></label>
      <label class="checkbox-tile"><input id="pf-reloc" type="checkbox" ${lg.willing_to_relocate_europe !== false ? "checked" : ""} /><span>Open to relocate across target regions</span></label>
    `;

    $("#profile-langs-form").innerHTML = `
      <label class="field"><span>Languages (Key: Level, one per line)</span><textarea id="pf-langs" class="textarea" rows="5">${esc(
        Object.entries(langs).map(([k, v]) => `${k}: ${v}`).join("\n")
      )}</textarea></label>
      <label class="field"><span>Experience Years (Key: Years, one per line)</span><textarea id="pf-years" class="textarea" rows="5">${esc(
        Object.entries(yrs).map(([k, v]) => `${k}: ${v}`).join("\n")
      )}</textarea></label>
    `;

    $("#profile-prefs-form").innerHTML = `
      <label class="field"><span>Target Roles (one per line)</span><textarea id="pf-roles" class="textarea" rows="4">${esc((prefs.target_roles || []).join("\n"))}</textarea></label>
      <label class="field"><span>Target Regions Priority (one per line)</span><textarea id="pf-regions" class="textarea" rows="4">${esc((prefs.target_regions || []).join("\n"))}</textarea></label>
      <label class="field full"><span>Dealbreakers (one per line)</span><textarea id="pf-deals" class="textarea" rows="3">${esc((prefs.dealbreakers || []).join("\n"))}</textarea></label>
    `;
  }

  async function saveProfileConfig() {
    const p = state.profileConfig;
    p.identity = {
      ...(p.identity || {}),
      full_name: $("#pf-name").value.trim(),
      headline: $("#pf-headline").value.trim(),
      email: $("#pf-email").value.trim(),
      phone_number: $("#pf-phone").value.trim(),
      location_display: $("#pf-loc").value.trim(),
      linkedin_url: $("#pf-linkedin").value.trim(),
      github_url: $("#pf-github").value.trim(),
      website_url: $("#pf-website").value.trim(),
      ...($("#pf-dob").value.trim() ? { date_of_birth: $("#pf-dob").value.trim() } : {}),
      ...($("#pf-gender").value.trim() ? { gender: $("#pf-gender").value.trim() } : {}),
    };
    p.logistics = {
      ...(p.logistics || {}),
      citizenship: $("#pf-cit").value.trim(),
      expected_annual_salary_eur: Number($("#pf-sal").value || 45000),
      min_annual_salary_eur: Number($("#pf-min-sal").value || 30000),
      notice_period_days: Number($("#pf-notice").value || 30),
      authorized_to_work_in_italy: $("#pf-auth-it").checked,
      authorized_to_work_in_eu: $("#pf-auth-eu").checked,
      requires_visa_sponsorship: $("#pf-spons-it").checked,
      non_italy_eu_requires_visa_sponsorship: $("#pf-spons-eu").checked,
      central_asia_requires_visa_sponsorship: $("#pf-spons-ca").checked,
      willing_to_relocate_europe: $("#pf-reloc").checked,
    };

    const parseKv = (text, numeric = false) => {
      const out = {};
      for (const line of text.split("\n")) {
        const idx = line.indexOf(":");
        if (idx > 0) {
          const k = line.slice(0, idx).trim();
          const v = line.slice(idx + 1).trim();
          if (k) out[k] = numeric ? Number(v) || 0 : v;
        }
      }
      return out;
    };
    p.languages = parseKv($("#pf-langs").value, false);
    p.experience_years = parseKv($("#pf-years").value, true);
    p.preferences = {
      ...(p.preferences || {}),
      target_roles: $("#pf-roles").value.split("\n").map((s) => s.trim()).filter(Boolean),
      target_regions: $("#pf-regions").value.split("\n").map((s) => s.trim()).filter(Boolean),
      dealbreakers: $("#pf-deals").value.split("\n").map((s) => s.trim()).filter(Boolean),
    };

    try {
      const res = await api("/api/config/profile", {
        method: "PUT",
        body: JSON.stringify({ profile: p }),
      });
      state.profileConfig = res.profile;
      toast("Saved config/profile.yaml!", "ok");
      loadOverview();
    } catch (err) {
      toast(`Failed to save profile.yaml: ${err.message}`, "err");
    }
  }

  async function uploadCvAndAutofill(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      toast("Please select a PDF file (.pdf)", "err");
      return;
    }
    const btn = $("#btn-upload-cv");
    const statusEl = $("#cv-upload-status");
    btn.disabled = true;
    btn.textContent = "Parsing CV...";
    if (statusEl) statusEl.textContent = `Uploading and parsing ${file.name}...`;

    try {
      const formData = new FormData();
      formData.append("file", file);
      formData.append("auto_fill", "true");
      formData.append("save_profile", "false");

      const res = await fetch("/api/config/upload-cv", { method: "POST", body: formData });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

      state.profileConfig = data.profile;
      renderProfileForm();

      const pdfUrl = `/api/files/artifact?path=${encodeURIComponent(data.pdf_path)}&t=${Date.now()}`;
      $("#base-cv-iframe").src = pdfUrl;
      $("#btn-download-base-cv").href = `${pdfUrl}&download=1`;

      const meta = data.parse_meta || {};
      if (meta.warning) {
        if (statusEl) statusEl.textContent = meta.warning;
        toast(meta.warning, "err");
      } else {
        const msg = `CV saved and parsed (${meta.experience_count || 0} roles, ${meta.skills_count || 0} skills via ${meta.parser_mode}). Review Logistics & Visa Rules, then click "Save profile.yaml".`;
        if (statusEl) statusEl.textContent = msg;
        toast("CV uploaded and profile fields auto-filled! Click Save profile.yaml to confirm.", "ok");
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = `Upload failed: ${err.message}`;
      toast(`CV upload error: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Upload CV PDF & Auto-Fill";
      const inp = $("#cv-upload-input");
      if (inp) inp.value = "";
    }
  }

  async function saveBaseCv() {
    const tex = $("#base-cv-tex").value;
    const btn = $("#btn-save-base-cv");
    btn.disabled = true;
    btn.textContent = "Compiling...";
    try {
      await api("/api/config/base-cv", {
        method: "PUT",
        body: JSON.stringify({ tex, compile_pdf: true }),
      });
      toast("base_cv.tex saved and PDF recompiled!", "ok");
      await loadProfileAndCv();
    } catch (err) {
      toast(`Compile error: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Save & Compile";
    }
  }

  async function runTailor() {
    const company = $("#tailor-company").value.trim();
    const title = $("#tailor-title").value.trim();
    const location = $("#tailor-location").value.trim();
    const jd_text = $("#tailor-jd").value.trim();
    if (!company || !title || jd_text.length < 20) {
      return toast("Enter company, job title, and full job description.", "err");
    }
    const btn = $("#btn-run-tailor");
    btn.disabled = true;
    btn.textContent = "Scoring & Compiling...";
    try {
      const res = await api("/api/actions/tailor", {
        method: "POST",
        body: JSON.stringify({ company, title, location, jd_text }),
      });
      const ev = res.evaluation;
      const comp = res.compiled;
      const pdfUrl = `/api/files/artifact?path=${encodeURIComponent(comp.pdf_path)}`;
      const box = $("#tailor-result");
      box.classList.remove("hidden");
      box.innerHTML = `
        <div class="row-gap">
          <span class="tag-pill ${ev.fit_score >= 76 ? "emerald" : "urgent"}">Fit Score: ${ev.fit_score}/100 (${esc(ev.decision)})</span>
          <span class="tag-pill">Pages: ${comp.page_count} · Fallback: ${comp.used_fallback}</span>
          <a class="pill-action primary sm" href="${pdfUrl}&download=1">Download Tailored PDF ↓</a>
          <a class="pill-action sm" href="${pdfUrl}" target="_blank">Open PDF ↗</a>
        </div>
        <p class="mt-12">${esc(ev.summary)}</p>
        ${comp.cover_note ? `<div class="mt-12"><div class="field-label">Cover Note</div><p>${esc(comp.cover_note)}</p></div>` : ""}
      `;
      toast("Tailored 1-page CV ready!", "ok");
    } catch (err) {
      toast(`Tailor failed: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Score & Compile 1-Page CV";
    }
  }

  // ---------------- Cron & Logs ----------------
  async function loadCron() {
    try {
      const data = await api("/api/cron");
      state.cronData = data;
      const s = data.schedule;
      $("#cron-daemon-status").textContent = data.cron_daemon_active
        ? `Cron daemon active · Daily stamp: ${data.is_done_today ? "Done today ✓" : "Pending"}`
        : "Warning: system cron daemon is not active";

      const days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
      $("#cron-form").innerHTML = `
        <label class="checkbox-tile full"><input id="cr-daily-en" type="checkbox" ${s.daily_enabled ? "checked" : ""} /><span>Enable Daily Auto-Apply (runs once daily when laptop is up)</span></label>
        <label class="field"><span>Earliest Start Hour (0-23)</span><input id="cr-d-hour" type="number" min="0" max="23" class="input" value="${esc(s.daily_start_hour)}" /></label>
        <label class="field"><span>Earliest Start Minute (0-59)</span><input id="cr-d-min" type="number" min="0" max="59" class="input" value="${esc(s.daily_start_minute)}" /></label>
        <label class="field"><span>Check Interval (minutes)</span><input id="cr-d-int" type="number" min="5" max="60" class="input" value="${esc(s.daily_interval_minutes)}" /></label>
        <div></div>
        <label class="checkbox-tile full"><input id="cr-weekly-en" type="checkbox" ${s.weekly_enabled ? "checked" : ""} /><span>Enable Weekly Gmail Sync &amp; Summary</span></label>
        <label class="field"><span>Day of Week</span>
          <select id="cr-w-dow" class="input">${days
            .map((d, i) => `<option value="${i}" ${s.weekly_day_of_week === i ? "selected" : ""}>${d}</option>`)
            .join("")}</select>
        </label>
        <label class="field"><span>Hour (0-23)</span><input id="cr-w-hour" type="number" min="0" max="23" class="input" value="${esc(s.weekly_hour)}" /></label>
        <label class="field"><span>Minute (0-59)</span><input id="cr-w-min" type="number" min="0" max="59" class="input" value="${esc(s.weekly_minute)}" /></label>
      `;
      $("#cron-raw-preview").textContent = s.raw || "(empty crontab)";
    } catch (err) {
      toast(`Failed to load cron: ${err.message}`, "err");
    }
  }

  async function saveCron() {
    try {
      const res = await api("/api/cron", {
        method: "PUT",
        body: JSON.stringify({
          daily_enabled: $("#cr-daily-en").checked,
          daily_start_hour: Number($("#cr-d-hour").value || 9),
          daily_start_minute: Number($("#cr-d-min").value || 30),
          daily_interval_minutes: Number($("#cr-d-int").value || 15),
          weekly_enabled: $("#cr-weekly-en").checked,
          weekly_day_of_week: Number($("#cr-w-dow").value || 0),
          weekly_hour: Number($("#cr-w-hour").value || 19),
          weekly_minute: Number($("#cr-w-min").value || 0),
        }),
      });
      $("#cron-raw-preview").textContent = res.schedule?.raw || "(empty crontab)";
      toast("Crontab updated!", "ok");
    } catch (err) {
      toast(`Failed to save crontab: ${err.message}`, "err");
    }
  }

  async function loadLog() {
    const name = $("#log-name-select").value;
    try {
      const res = await api(`/api/logs?name=${encodeURIComponent(name)}&lines=300`);
      $("#log-meta").textContent = res.exists
        ? `Updated ${res.mtime} · ${(res.size_bytes / 1024).toFixed(1)} KB`
        : "Log file does not exist yet";
      const box = $("#full-log-content");
      box.textContent = res.content || "(empty)";
      box.scrollTop = box.scrollHeight;
    } catch (err) {
      toast(`Failed to load log: ${err.message}`, "err");
    }
  }

  // ---------------- Global Topbar Actions ----------------
  async function triggerRun(autoSubmit, maxApply = null) {
    try {
      const res = await api("/api/actions/run", {
        method: "POST",
        body: JSON.stringify({
          auto_submit: autoSubmit,
          max_apply: maxApply,
          clear_stamp: autoSubmit,
        }),
      });
      toast(`Started ${autoSubmit ? "Auto-Apply" : "Dry Run"} (PID ${res.pid})`, "ok");
      await loadOverview();
    } catch (err) {
      toast(`Failed to start run: ${err.message}`, "err");
    }
  }

  // ---------------- Event Wiring ----------------
  function wireEvents() {
    // Nav tabs
    $$(".nav-item[data-tab]").forEach((b) =>
      b.addEventListener("click", () => setTab(b.dataset.tab))
    );
    $$("[data-goto]").forEach((b) =>
      b.addEventListener("click", () => setTab(b.dataset.goto))
    );

    // Sidebar collapse
    $("#sidebar-collapse-btn").addEventListener("click", () => {
      const collapsed = !$(".app-shell").classList.contains("sidebar-collapsed");
      applySidebarState(collapsed);
    });
    if (localStorage.getItem("job_agent_sidebar_collapsed") === "1") {
      applySidebarState(true);
    }

    // Theme toggle
    $("#theme-toggle-btn").addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme") || "light";
      applyTheme(current === "dark" ? "light" : "dark");
    });
    applyTheme(localStorage.getItem("job_agent_theme") || "light");

    // 3-View Switcher
    $$("#view-switcher .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    window.addEventListener("resize", positionSegmentedIndicator);
    window.addEventListener("scroll", hideHoverTooltip, true);

    // Search & Filter Popover
    $("#app-search").addEventListener("input", (e) => {
      state.filters.q = e.target.value;
      renderApplicationsView(false);
    });

    const popover = $("#filter-popover");
    const filterBtn = $("#btn-filter-popover");
    filterBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = popover.classList.contains("hidden");
      popover.classList.toggle("hidden", !willOpen);
      filterBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    popover.addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", () => {
      if (!popover.classList.contains("hidden")) {
        popover.classList.add("hidden");
        filterBtn.setAttribute("aria-expanded", "false");
      }
    });
    $("#btn-filter-close").addEventListener("click", () => {
      popover.classList.add("hidden");
      filterBtn.setAttribute("aria-expanded", "false");
    });

    $("#filter-easy-only").addEventListener("change", (e) => {
      state.filters.easyOnly = e.target.checked;
      renderApplicationsView(false);
    });
    $("#filter-include-skipped").addEventListener("change", (e) => {
      state.filters.includeSkipped = e.target.checked;
      renderApplicationsView(false);
    });
    $("#filter-min-score").addEventListener("input", (e) => {
      state.filters.minScore = Number(e.target.value || 0);
      $("#filter-score-val").textContent = String(state.filters.minScore);
      renderApplicationsView(false);
    });
    $("#filter-region").addEventListener("change", (e) => {
      state.filters.region = e.target.value;
      renderApplicationsView(false);
    });
    $("#btn-filter-reset").addEventListener("click", () => {
      state.filters = { q: "", easyOnly: false, includeSkipped: false, minScore: 0, region: "all" };
      $("#app-search").value = "";
      $("#filter-easy-only").checked = false;
      $("#filter-include-skipped").checked = false;
      $("#filter-min-score").value = "0";
      $("#filter-score-val").textContent = "0";
      $("#filter-region").value = "all";
      renderApplicationsView(false);
    });

    $("#btn-refresh-apps").addEventListener("click", () => loadApplications());

    // Topbar global actions
    $("#btn-auto-run").addEventListener("click", () => triggerRun(true, null));
    $("#btn-dry-run").addEventListener("click", () => triggerRun(false, 3));
    $("#btn-stop-run").addEventListener("click", async () => {
      try {
        const res = await api("/api/actions/stop", { method: "POST" });
        toast(res.stopped ? "Stopped active run." : res.message, "ok");
        loadOverview();
      } catch (err) {
        toast(`Stop failed: ${err.message}`, "err");
      }
    });
    $("#btn-preflight").addEventListener("click", async () => {
      try {
        const res = await api("/api/actions/check", { method: "POST" });
        openModal("Preflight Check", res.output);
      } catch (err) {
        toast(`Preflight error: ${err.message}`, "err");
      }
    });
    $("#btn-sync").addEventListener("click", async () => {
      const btn = $("#btn-sync");
      btn.disabled = true;
      btn.textContent = "Syncing...";
      try {
        const res = await api("/api/actions/sync", {
          method: "POST",
          body: JSON.stringify({ sheets_only: false }),
        });
        toast("Gmail & Spreadsheets synced!", "ok");
        openModal("Sync Result", res.output);
        loadOverview();
        loadEmails();
      } catch (err) {
        toast(`Sync failed: ${err.message}`, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = "Sync Gmail";
      }
    });
    $("#btn-clear-stamp").addEventListener("click", async () => {
      try {
        await api("/api/actions/stamp/clear", { method: "POST" });
        toast("Cleared today's daily stamp.", "ok");
        loadOverview();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    // Search config
    $("#btn-reload-search").addEventListener("click", () => loadSearchConfig());
    $("#btn-save-search").addEventListener("click", () => saveSearchConfig());
    $("#btn-add-query").addEventListener("click", () => {
      syncQueriesFromDom();
      state.searchConfig.queries.push({
        keywords: "AI Engineer",
        location: "Germany",
        geo_id: "101282230",
        time_posted: "r604800",
        easy_apply_only: false,
        max_pages: 1,
        max_inspect: 6,
      });
      renderQueriesList();
    });
    $("#btn-geo-lookup").addEventListener("click", () => runGeoLookup());

    // Profile & CV
    const cvInput = $("#cv-upload-input");
    const cvDrop = $("#cv-dropzone");
    $("#btn-upload-cv")?.addEventListener("click", () => cvInput?.click());
    $("#btn-dropzone-browse")?.addEventListener("click", () => cvInput?.click());
    cvInput?.addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) uploadCvAndAutofill(f);
    });
    if (cvDrop) {
      ["dragenter", "dragover"].forEach((ev) =>
        cvDrop.addEventListener(ev, (e) => {
          e.preventDefault();
          cvDrop.classList.add("drag-over");
        })
      );
      ["dragleave", "drop"].forEach((ev) =>
        cvDrop.addEventListener(ev, (e) => {
          e.preventDefault();
          cvDrop.classList.remove("drag-over");
        })
      );
      cvDrop.addEventListener("drop", (e) => {
        const f = e.dataTransfer?.files && e.dataTransfer.files[0];
        if (f) uploadCvAndAutofill(f);
      });
    }
    $("#btn-reload-profile").addEventListener("click", () => loadProfileAndCv());
    $("#btn-save-profile").addEventListener("click", () => saveProfileConfig());
    $("#btn-save-base-cv").addEventListener("click", () => saveBaseCv());
    $("#btn-run-tailor").addEventListener("click", () => runTailor());

    // Reports, Emails, Cron & Logs
    $("#report-select").addEventListener("change", async (e) => {
      try {
        const rep = await api(`/api/reports/${encodeURIComponent(e.target.value)}`);
        $("#report-content").textContent = rep.content;
      } catch (err) {
        toast(`Report load error: ${err.message}`, "err");
      }
    });
    $("#btn-refresh-emails").addEventListener("click", () => loadEmails());
    $("#btn-save-cron").addEventListener("click", () => saveCron());
    $("#btn-refresh-log").addEventListener("click", () => loadLog());
    $("#log-name-select").addEventListener("change", () => loadLog());

    // Drawer & Modal
    $("#drawer-close").addEventListener("click", closeDrawer);
    $("#drawer-backdrop").addEventListener("click", closeDrawer);
    $("#modal-close").addEventListener("click", closeModal);
    $("#modal-backdrop").addEventListener("click", (e) => {
      if (e.target === $("#modal-backdrop")) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeDrawer();
        closeModal();
        popover.classList.add("hidden");
      }
    });

    // Polling every 4s
    state.pollTimer = setInterval(() => {
      loadOverview();
      if (state.tab === "overview") loadOverviewExtras();
      if (state.tab === "automation" && $("#log-auto-refresh").checked) loadLog();
    }, 4000);
  }

  async function init() {
    // Sync segmented button initial active state from saved preference
    $$("#view-switcher .seg-btn").forEach((btn) => {
      const active = btn.dataset.view === state.view;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    wireEvents();
    requestAnimationFrame(positionSegmentedIndicator);

    await Promise.all([loadOverview(), loadApplications(), loadEmails()]);
    requestAnimationFrame(positionSegmentedIndicator);
  }

  init();
})();
