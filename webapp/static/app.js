/* Sticky Studio 2.0 — Clean 3-Step Studio Controller */

const state = {
  sessionId: null,
  aiAvailable: false,
  sources: [],        // [{ name, w, h, url, is_multi, estimated_count, default_mode }]
  sourceModes: {},    // { [name]: "split" | "single" | "sheet" | "ai" }
  stickers: [],       // [{ id, idx, source, rule, keep_alpha, has_src_box, tuned, tune, include, w, h, url }]
  viewMode: "source", // Default: "source" (Sayfaya Göre), optional "category"
  filter: "all",        // "all" | "unique" | "rect" | "sheet" | "excluded"
  sizeFilter: "all",    // "all" | "custom" | "unique" | "rect" | "sheet"
  pages: [],
};

const tuneState = {
  id: null,
  tool: "view",       // "view" | "wand" | "restore" | "erase"
  showRaw: false,
  baseImg: null,      // Loaded Image of server cutout (AI/slider/wand)
  rawImg: null,       // Loaded Image of untouched raw RGB crop
  maskCanvas: null,   // Offscreen solid #00ff00 (restore) / #ff0000 (erase) canvas
  compCanvas: null,   // Offscreen compositor canvas
  tempCanvas: null,   // Offscreen helper canvas for masking
  brushHistory: [],   // Undo stack of maskCanvas ImageData snapshots
  lastPt: null,       // Previous stroke point for smooth continuous lines
  hoverPt: null,      // Live pointer position for crisp brush cursor ring
  wandOps: [],
  hasBrush: false,
  drawing: false,
  timer: null,
  reqSeq: 0,
};

const cropState = {
  source: null,
  dragging: false,
  startX: 0,
  startY: 0,
  box: null, // [x0, y0, x1, y1] normalized 0..1
};

const $ = (id) => document.getElementById(id);

function showBusy(text) {
  $("busy-text").textContent = text;
  $("busy").classList.remove("hidden");
}

function hideBusy() {
  $("busy").classList.add("hidden");
}

function showStatus(text, kind = "success") {
  const bar = $("status-bar");
  bar.className = `status-bar ${kind}`;
  $("status-text").textContent = text;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function gotoStep(n) {
  document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
  document.querySelectorAll(".step-pill").forEach((b) => b.classList.remove("active"));
  $(`panel-${n}`).classList.add("active");
  $(`pill-${n}`).classList.add("active");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function apiJson(url, opts = {}) {
  const { timeoutMs = 90000, ...fetchOpts } = opts;
  const ctrl = new AbortController();
  const timer = timeoutMs > 0 ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(fetchOpts.headers || {}) },
      ...fetchOpts,
      signal: ctrl.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw new Error("Sunucu yanıt süresi aşıldı. Lütfen tekrar deneyin.");
    }
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/* ── Theme Toggle (Auto System + Single-Icon Manual Toggle) ──────── */

function getEffectiveTheme() {
  const attr = document.documentElement.dataset.theme;
  if (attr === "light" || attr === "dark") return attr;
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
}

function updateThemeButtonA11y() {
  const btn = $("btn-theme-toggle");
  if (!btn) return;
  const active = getEffectiveTheme();
  const label = active === "dark"
    ? "Koyu tema aktif — Açık temaya geç"
    : "Açık tema aktif — Koyu temaya geç";
  btn.title = label;
  btn.setAttribute("aria-label", label);
}

function initThemeSwitcher() {
  const btn = $("btn-theme-toggle");
  if (!btn) return;
  try {
    const saved = localStorage.getItem("sticky-theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
    } else {
      delete document.documentElement.dataset.theme;
    }
  } catch (e) {}
  updateThemeButtonA11y();
  btn.addEventListener("click", () => {
    const next = getEffectiveTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("sticky-theme", next); } catch (e) {}
    updateThemeButtonA11y();
  });
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq.addEventListener) {
      mq.addEventListener("change", () => {
        if (!document.documentElement.dataset.theme) updateThemeButtonA11y();
      });
    }
  }
}

/* ── Step 1: Sources & Per-Source Mode Selection ─────────────────── */

function getSourceMode(src) {
  const def = src.default_mode || (src.is_multi ? (state.aiAvailable ? "ai" : "split") : "single");
  return state.sourceModes[src.name] || def;
}

function updateSourceSummary() {
  const n = state.sources.length;
  $("source-count-badge").textContent = n;
  $("pill-count-1").textContent = n;
  $("btn-clear-sources").disabled = n === 0;
  $("btn-process").disabled = n === 0;
  $("source-bulk-actions").classList.toggle("hidden", n === 0);

  if (!n) {
    $("source-role-summary").textContent = "";
    return;
  }
  let splitC = 0, sheetC = 0, singleC = 0;
  state.sources.forEach((s) => {
    const m = getSourceMode(s);
    if (m === "sheet") sheetC++;
    else if (m === "single") singleC++;
    else splitC++;
  });
  $("source-role-summary").textContent =
    `${splitC} çoklu ayır · ${singleC} tekil · ${sheetC} tam sayfa`;
}

function renderSources() {
  const grid = $("source-grid");
  updateSourceSummary();

  if (!state.sources.length) {
    grid.innerHTML = `<div class="empty-state">Henüz görsel eklenmedi. Pinterest pano bağlantısı girin veya cihazınızdan görsel yükleyin.</div>`;
    return;
  }

  grid.innerHTML = state.sources.map((s) => {
    const mode = getSourceMode(s);
    const badge = s.is_multi
      ? `<span class="src-badge multi">Çoklu ~${s.estimated_count}</span>`
      : `<span class="src-badge">Tekil</span>`;
    return `
      <div class="src-card mode-${mode}" data-src-name="${escapeHtml(s.name)}">
        <div class="src-img-wrap">
          <img src="${s.url}" alt="${escapeHtml(s.name)}" loading="lazy" />
          ${badge}
          <button class="src-del" data-del="${escapeHtml(s.name)}" title="Kaldır">×</button>
        </div>
        <div class="src-foot">
          <select class="src-mode-select" data-mode-src="${escapeHtml(s.name)}" aria-label="İşlem türü">
            <option value="${state.aiAvailable ? "ai" : "split"}" ${(mode === "ai" || mode === "split") ? "selected" : ""}>${state.aiAvailable ? "✨ Parçalara Ayır (AI)" : "Parçalara Ayır"}</option>
            <option value="single" ${mode === "single" ? "selected" : ""}>${state.aiAvailable ? "Tekil Temizle (AI)" : "Tekil Temizle"}</option>
            <option value="sheet" ${mode === "sheet" ? "selected" : ""}>Tam Sayfa Kalsın</option>
          </select>
          <div class="src-meta" title="${escapeHtml(s.name)}">${s.w}×${s.h} · ${escapeHtml(s.name)}</div>
        </div>
      </div>
    `;
  }).join("");

  grid.querySelectorAll(".src-del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const name = btn.dataset.del;
      try {
        await apiJson("/api/delete-source", {
          method: "POST",
          body: JSON.stringify({ session_id: state.sessionId, name }),
        });
        state.sources = state.sources.filter((x) => x.name !== name);
        delete state.sourceModes[name];
        const card = btn.closest(".src-card");
        if (card) card.remove();
        if (!state.sources.length) renderSources();
        else updateSourceSummary();
      } catch (err) {
        showStatus(err.message, "error");
      }
    });
  });

  grid.querySelectorAll("[data-mode-src]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const name = sel.dataset.modeSrc;
      state.sourceModes[name] = sel.value;
      // Update card class IN-PLACE (0px scroll jump!)
      const card = sel.closest(".src-card");
      if (card) card.className = `src-card mode-${sel.value}`;
      updateSourceSummary();
    });
  });
}

async function analyzeSources() {
  if (!state.sources.length) return;
  try {
    const data = await apiJson("/api/analyze-sources", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        min_area: parseInt($("opt-min-area").value, 10) || 1200,
      }),
    });
    state.sources = data.sources || [];
    state.sources.forEach((s) => {
      if (!state.sourceModes[s.name]) {
        state.sourceModes[s.name] = s.default_mode;
      }
    });
    renderSources();
  } catch (err) {
    renderSources();
  }
}

async function uploadFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f.type.startsWith("image/"));
  if (!files.length) return;
  showBusy(`${files.length} görsel yükleniyor ve analiz ediliyor…`);
  try {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    const res = await fetch(`/api/upload/${state.sessionId}`, { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Yükleme hatası");
    state.sources = data.sources || [];
    await analyzeSources();
    showStatus(`${data.saved} görsel yüklendi ve otomatik sınıflandırıldı.`, "success");
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

async function runProcessAll() {
  if (!state.sources.length) return;
  const totalSources = state.sources.length;
  showBusy(`Stickerlar hazırlanıyor… (0 / ${totalSources} görsel)`);
  try {
    const modes = {};
    state.sources.forEach((s) => { modes[s.name] = getSourceMode(s); });
    const minArea = parseInt($("opt-min-area").value, 10) || 1200;
    const bgTol = parseFloat($("opt-bg-tol").value) || 20;
    const preserveAlpha = $("opt-preserve-alpha").checked;

    await apiJson("/api/process-init", {
      method: "POST",
      timeoutMs: 30000,
      body: JSON.stringify({ session_id: state.sessionId }),
    });

    const allStickers = [];
    const suspectSources = [];
    const names = state.sources.map((s) => s.name);
    const BATCH_SIZE = 2;
    let done = 0;

    for (let i = 0; i < names.length; i += BATCH_SIZE) {
      const batch = names.slice(i, i + BATCH_SIZE);
      showBusy(`Stickerlar hazırlanıyor… (${done} / ${totalSources} görsel · ${allStickers.length} sticker)`);
      const res = await apiJson("/api/process-batch", {
        method: "POST",
        timeoutMs: 65000,
        body: JSON.stringify({
          session_id: state.sessionId,
          sources: batch,
          source_modes: modes,
          min_area: minArea,
          bg_tolerance: bgTol,
          preserve_alpha: preserveAlpha,
          remove_bg: true,
        }),
      });
      if (Array.isArray(res.added)) allStickers.push(...res.added);
      if (Array.isArray(res.suspect_sources)) suspectSources.push(...res.suspect_sources);
      done += batch.length;
      showBusy(`Stickerlar hazırlanıyor… (${done} / ${totalSources} görsel · ${allStickers.length} sticker)`);
    }

    state.stickers = allStickers;
    state.pages = [];
    renderStudio();
    renderPages();
    const sbox = $("suspect-box");
    if (suspectSources.length) {
      const sNames = suspectSources.map((x) => escapeHtml(x.source)).join(", ");
      sbox.innerHTML = `<strong>Kontrol önerilen (${suspectSources.length}):</strong> ${sNames} — "Sayfaya Göre" görünümünden AI Ayır veya Kutuyla Kes kullanabilirsiniz.`;
      sbox.classList.remove("hidden");
    } else {
      sbox.classList.add("hidden");
    }
    const uniqueCount = allStickers.filter((s) => s.rule === "unique").length;
    const rectCount = allStickers.filter((s) => s.rule === "rect").length;
    const sheetCount = allStickers.filter((s) => s.rule === "sheet").length;
    gotoStep(2);
    showStatus(
      `${totalSources} görselden ${allStickers.length} hazır sticker oluşturuldu (Unique: ${uniqueCount}, Dörtgen: ${rectCount}, Tam Sayfa: ${sheetCount}).`,
      "success"
    );
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

/* ── Step 2: Unified Studio Rendering (Zero Scroll Jump!) ────────── */

function getCategoryDefaultSize(rule) {
  if (rule === "rect") {
    return { axis: $("opt-rect-axis").value, cm: parseFloat($("opt-rect-cm").value) || 2.0 };
  }
  if (rule === "sheet") {
    return { axis: $("opt-sheet-axis").value, cm: parseFloat($("opt-sheet-cm").value) || 7.0 };
  }
  return { axis: $("opt-unique-axis").value, cm: parseFloat($("opt-unique-cm").value) || 1.5 };
}

function formatCustomSizeBadge(st) {
  if (!st || !(st.custom_cm > 0)) return "";
  const ax = st.custom_axis || getCategoryDefaultSize(st.rule).axis;
  return `${ax === "width" ? "G" : "Y"} ${Number(st.custom_cm).toFixed(1).replace(/\.0$/, "")} cm`;
}

function updateCustomSizeCountBadge() {
  const cnt = state.stickers.filter((s) => s.include && s.custom_cm > 0).length;
  const b = $("custom-size-count");
  if (b) b.textContent = cnt;
  const btn = $("btn-open-size-overrides");
  if (btn) btn.classList.toggle("has-custom", cnt > 0);
  const mc = $("size-cnt-custom");
  if (mc) mc.textContent = cnt;
}

function updateStudioCounts() {
  let inc = 0, u = 0, r = 0, sh = 0, ex = 0;
  state.stickers.forEach((s) => {
    if (!s.include) { ex++; return; }
    inc++;
    if (s.rule === "rect") r++;
    else if (s.rule === "sheet") sh++;
    else u++;
  });
  $("cnt-all").textContent = inc;
  $("cnt-unique").textContent = u;
  $("cnt-rect").textContent = r;
  $("cnt-sheet").textContent = sh;
  $("cnt-excluded").textContent = ex;
  $("pill-count-2").textContent = inc;
  $("btn-go-step-3").disabled = inc === 0;
  updateCustomSizeCountBadge();
}

function stickerCardHtml(s, cacheTs) {
  const sizeBadge = formatCustomSizeBadge(s);
  return `
    <div class="st-card rule-${s.rule} ${s.include ? "" : "excluded"}" data-id="${escapeHtml(s.id)}">
      <div class="st-img-wrap checker" data-toggle-inc="${escapeHtml(s.id)}" title="${s.include ? "Hariç tutmak için tıklayın" : "Tekrar dahil etmek için tıklayın"}">
        <span class="st-check">${s.include ? "✓" : ""}</span>
        ${sizeBadge ? `<span class="st-size-tag" title="Özel baskı boyutu istisnası">${sizeBadge}</span>` : ""}
        <img src="${s.url}?t=${cacheTs}" alt="${escapeHtml(s.source)}" loading="lazy" />
      </div>
      <div class="st-foot">
        <select class="rule-select ${s.rule}" data-rule-select="${escapeHtml(s.id)}" aria-label="Kategori">
          <option value="unique" ${s.rule === "unique" ? "selected" : ""}>Unique</option>
          <option value="rect" ${s.rule === "rect" ? "selected" : ""}>Dörtgen</option>
          <option value="sheet" ${s.rule === "sheet" ? "selected" : ""}>Tam Sayfa</option>
        </select>
        <button type="button" class="tune-trigger ${s.tuned ? "tuned" : ""}" data-tune-id="${escapeHtml(s.id)}" title="Fırça, Sihirli Değnek, AI, Slider ve Özel Boyut">
          Düzenle
        </button>
      </div>
    </div>
  `;
}

function refreshCardSizeTagInPlace(st) {
  const card = $("studio-container").querySelector(`.st-card[data-id="${CSS.escape(st.id)}"]`);
  if (!card) return;
  const wrap = card.querySelector(".st-img-wrap");
  if (!wrap) return;
  let tag = wrap.querySelector(".st-size-tag");
  const txt = formatCustomSizeBadge(st);
  if (txt) {
    if (!tag) {
      tag = document.createElement("span");
      tag.className = "st-size-tag";
      tag.title = "Özel baskı boyutu istisnası";
      wrap.appendChild(tag);
    }
    tag.textContent = txt;
  } else if (tag) {
    tag.remove();
  }
}

function syncStickerUpdateToServer(id, patch) {
  apiJson("/api/update-sticker", {
    method: "POST",
    body: JSON.stringify({ session_id: state.sessionId, id, ...patch }),
  }).catch(() => {});
}

function bindStudioCardEvents(container) {
  container.querySelectorAll("[data-toggle-inc]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = el.dataset.toggleInc;
      const st = state.stickers.find((x) => x.id === id);
      if (!st) return;
      st.include = !st.include;
      syncStickerUpdateToServer(id, { include: st.include });
      updateStudioCounts();
      const card = el.closest(".st-card");
      if (!card) return;
      card.classList.toggle("excluded", !st.include);
      const chk = card.querySelector(".st-check");
      if (chk) chk.textContent = st.include ? "✓" : "";
      el.title = st.include ? "Hariç tutmak için tıklayın" : "Tekrar dahil etmek için tıklayın";
      // In category filter view, remove card in-place if it no longer matches active filter (0px scroll jump!)
      if (state.viewMode === "category" && state.filter !== "all") {
        const matches =
          (state.filter === "excluded" && !st.include) ||
          (state.filter !== "excluded" && st.include && st.rule === state.filter);
        if (!matches) card.remove();
      }
    });
  });

  container.querySelectorAll("[data-rule-select]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const id = sel.dataset.ruleSelect;
      const st = state.stickers.find((x) => x.id === id);
      if (!st) return;
      st.rule = sel.value;
      st.include = true;
      syncStickerUpdateToServer(id, { rule: st.rule, include: true });
      updateStudioCounts();
      const card = sel.closest(".st-card");
      if (!card) return;
      card.className = `st-card rule-${st.rule}`;
      sel.className = `rule-select ${st.rule}`;
      const chk = card.querySelector(".st-check");
      if (chk) chk.textContent = "✓";
      if (state.viewMode === "category" && state.filter !== "all" && state.filter !== st.rule) {
        card.remove();
      }
    });
  });

  container.querySelectorAll("[data-tune-id]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openTuneModal(btn.dataset.tuneId);
    });
  });
}

function renderStudio() {
  updateStudioCounts();
  const box = $("studio-container");
  $("studio-filter-bar").classList.toggle("hidden", state.viewMode !== "category");

  if (!state.stickers.length) {
    box.innerHTML = `<div class="empty-state">Adım 1'den görselleri ekleyip "Stickerları Hazırla →" düğmesine basın.</div>`;
    return;
  }

  const ts = Date.now();

  if (state.viewMode === "source") {
    // Group pieces by their original source page so users can fix any page in 1 click!
    const grouped = new Map();
    state.sources.forEach((s) => grouped.set(s.name, { src: s, items: [] }));
    state.stickers.forEach((st) => {
      if (!grouped.has(st.source)) {
        grouped.set(st.source, {
          src: { name: st.source, url: `/api/session/${state.sessionId}/file/sources/${st.source}` },
          items: [],
        });
      }
      grouped.get(st.source).items.push(st);
    });

    const html = Array.from(grouped.values()).map(({ src, items }) => `
      <div class="source-group-card" data-group-src="${escapeHtml(src.name)}">
        <div class="source-group-head">
          <div class="sg-left">
            <img class="sg-thumb" src="${src.url}" alt="${escapeHtml(src.name)}" loading="lazy" />
            <div>
              <div class="sg-title">
                <span>${escapeHtml(src.name)}</span>
                <span class="badge">${items.length} parça</span>
              </div>
              <div class="micro-inline">Bu sayfa istediğiniz gibi bölünmediyse tek tıkla yeniden işleyin veya kutuyla kesin.</div>
            </div>
          </div>
          <div class="bar-actions flex-wrap">
            <button type="button" class="btn btn-ghost btn-sm" data-open-crop="${escapeHtml(src.name)}">✂ Kutuyla Kes</button>
            <button type="button" class="btn btn-ghost btn-sm" data-reproc-src="${escapeHtml(src.name)}" data-reproc-mode="${state.aiAvailable ? "ai" : "split"}">${state.aiAvailable ? "✨ Yeniden Ayır (AI)" : "Yeniden Ayır"}</button>
            <button type="button" class="btn btn-ghost btn-sm" data-reproc-src="${escapeHtml(src.name)}" data-reproc-mode="sheet">Tam Sayfa Yap</button>
          </div>
        </div>
        <div class="source-group-body">
          ${items.length ? items.map((s) => stickerCardHtml(s, ts)).join("") : `<div class="empty-state">Bu sayfadan parça yok.</div>`}
        </div>
      </div>
    `).join("");

    box.innerHTML = `<div class="source-group-list">${html}</div>`;
    bindStudioCardEvents(box);

    box.querySelectorAll("[data-open-crop]").forEach((btn) => {
      btn.addEventListener("click", () => openCropModal(btn.dataset.openCrop));
    });
    box.querySelectorAll("[data-reproc-src]").forEach((btn) => {
      btn.addEventListener("click", () => reprocessSingleSource(btn.dataset.reprocSrc, btn.dataset.reprocMode));
    });
    return;
  }

  // Category view
  const list = state.stickers.filter((s) => {
    if (state.filter === "all") return s.include;
    if (state.filter === "excluded") return !s.include;
    return s.include && s.rule === state.filter;
  });

  if (!list.length) {
    box.innerHTML = `<div class="empty-state">Bu kategoride sticker yok.</div>`;
    return;
  }
  box.innerHTML = `<div class="sticker-grid">${list.map((s) => stickerCardHtml(s, ts)).join("")}</div>`;
  bindStudioCardEvents(box);
}

async function reprocessSingleSource(sourceName, mode) {
  const savedY = window.scrollY;
  showBusy(`${sourceName} yeniden işleniyor…`);
  try {
    const data = await apiJson("/api/reprocess-source", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        source: sourceName,
        mode,
        min_area: parseInt($("opt-min-area").value, 10) || 1200,
        bg_tolerance: parseFloat($("opt-bg-tol").value) || 20,
      }),
    });
    state.stickers = data.stickers || [];
    state.sourceModes[sourceName] = mode;
    renderStudio();
    window.scrollTo(0, savedY);
    showStatus(`${sourceName}: ${data.added_count} parça olarak güncellendi.`, "success");
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

/* ── Interactive Sticker Editor Modal (60fps WYSIWYG Brush + AI + Wand) ─ */

function ensureOffscreenCanvases(w, h) {
  if (!tuneState.maskCanvas) tuneState.maskCanvas = document.createElement("canvas");
  if (!tuneState.compCanvas) tuneState.compCanvas = document.createElement("canvas");
  if (!tuneState.tempCanvas) tuneState.tempCanvas = document.createElement("canvas");

  if (tuneState.maskCanvas.width !== w || tuneState.maskCanvas.height !== h) {
    let prev = null;
    if (tuneState.hasBrush && tuneState.maskCanvas.width > 0 && tuneState.maskCanvas.height > 0) {
      prev = document.createElement("canvas");
      prev.width = tuneState.maskCanvas.width;
      prev.height = tuneState.maskCanvas.height;
      prev.getContext("2d").drawImage(tuneState.maskCanvas, 0, 0);
    }
    tuneState.maskCanvas.width = w;
    tuneState.maskCanvas.height = h;
    if (prev) {
      const mctx = tuneState.maskCanvas.getContext("2d");
      mctx.imageSmoothingEnabled = false;
      mctx.drawImage(prev, 0, 0, w, h);
    }
    tuneState.brushHistory = [];
    updateBrushUndoBtn();
  }
  if (tuneState.compCanvas.width !== w || tuneState.compCanvas.height !== h) {
    tuneState.compCanvas.width = w;
    tuneState.compCanvas.height = h;
  }
  if (tuneState.tempCanvas.width !== w || tuneState.tempCanvas.height !== h) {
    tuneState.tempCanvas.width = w;
    tuneState.tempCanvas.height = h;
  }
}

function updateBrushUndoBtn() {
  const btn = $("brush-undo");
  if (btn) btn.disabled = tuneState.brushHistory.length === 0;
}

function clearBrushCanvas() {
  if (tuneState.maskCanvas) {
    tuneState.maskCanvas.getContext("2d").clearRect(0, 0, tuneState.maskCanvas.width, tuneState.maskCanvas.height);
  }
  tuneState.hasBrush = false;
  tuneState.brushHistory = [];
  updateBrushUndoBtn();
  renderTuneCanvas();
}

function pushBrushUndo() {
  if (!tuneState.maskCanvas || !tuneState.maskCanvas.width) return;
  const ctx = tuneState.maskCanvas.getContext("2d");
  tuneState.brushHistory.push(ctx.getImageData(0, 0, tuneState.maskCanvas.width, tuneState.maskCanvas.height));
  if (tuneState.brushHistory.length > 25) tuneState.brushHistory.shift();
  updateBrushUndoBtn();
}

function undoBrushStroke() {
  if (!tuneState.brushHistory.length || !tuneState.maskCanvas) return;
  const snap = tuneState.brushHistory.pop();
  const ctx = tuneState.maskCanvas.getContext("2d");
  ctx.putImageData(snap, 0, 0);
  // Check if any painted pixels remain
  const d = snap.data;
  let any = false;
  for (let i = 3; i < d.length; i += 4) {
    if (d[i] > 10) { any = true; break; }
  }
  tuneState.hasBrush = any;
  updateBrushUndoBtn();
  renderTuneCanvas();
}

function loadImageAsync(url) {
  return new Promise((resolve, reject) => {
    const im = new Image();
    im.onload = () => resolve(im);
    im.onerror = reject;
    im.src = url;
  });
}

function renderTuneCanvas() {
  const canvas = $("tune-canvas");
  if (!canvas) return;
  const base = tuneState.baseImg;
  const raw = tuneState.rawImg;
  if (!base && !raw) return;

  const w = (base && base.naturalWidth) || (raw && raw.naturalWidth) || 320;
  const h = (base && base.naturalHeight) || (raw && raw.naturalHeight) || 320;
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  ensureOffscreenCanvases(w, h);

  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, w, h);

  if (tuneState.showRaw && raw) {
    ctx.drawImage(raw, 0, 0, w, h);
    return;
  }

  // When Restore brush is active, show a 26% ghost of the raw original behind transparency so missing feet/wings are visible!
  if (tuneState.tool === "restore" && raw) {
    ctx.save();
    ctx.globalAlpha = 0.26;
    ctx.drawImage(raw, 0, 0, w, h);
    ctx.restore();
  }

  // Composite real live cutout: baseImg - red erase mask + green restore pixels from rawImg!
  const cctx = tuneState.compCanvas.getContext("2d");
  cctx.clearRect(0, 0, w, h);
  if (base) cctx.drawImage(base, 0, 0, w, h);

  if (tuneState.hasBrush && tuneState.maskCanvas) {
    const mData = tuneState.maskCanvas.getContext("2d").getImageData(0, 0, w, h).data;
    const tctx = tuneState.tempCanvas.getContext("2d");

    // 1. Apply Red Erase strokes directly as real transparency
    const eraseImg = tctx.createImageData(w, h);
    const restoreImg = tctx.createImageData(w, h);
    let hasErase = false;
    let hasRestore = false;
    for (let i = 0; i < mData.length; i += 4) {
      if (mData[i + 3] > 32) {
        if (mData[i] > 130 && mData[i + 1] < 120) {
          eraseImg.data[i + 3] = 255;
          hasErase = true;
        } else if (mData[i + 1] > 130 && mData[i] < 120) {
          restoreImg.data[i + 3] = 255;
          hasRestore = true;
        }
      }
    }

    if (hasErase) {
      tctx.clearRect(0, 0, w, h);
      tctx.putImageData(eraseImg, 0, 0);
      cctx.save();
      cctx.globalCompositeOperation = "destination-out";
      cctx.drawImage(tuneState.tempCanvas, 0, 0);
      cctx.restore();
    }

    if (hasRestore && raw) {
      tctx.clearRect(0, 0, w, h);
      tctx.putImageData(restoreImg, 0, 0);
      tctx.save();
      tctx.globalCompositeOperation = "source-in";
      tctx.drawImage(raw, 0, 0, w, h);
      tctx.restore();
      cctx.drawImage(tuneState.tempCanvas, 0, 0);
    }
  }

  ctx.drawImage(tuneState.compCanvas, 0, 0);

  // Crisp live brush cursor ring so user sees exact brush diameter on canvas
  if ((tuneState.tool === "restore" || tuneState.tool === "erase") && tuneState.hoverPt) {
    const rect = canvas.getBoundingClientRect();
    const scaleX = w / Math.max(1, rect.width);
    const r = ((parseFloat($("brush-size").value) || 18) * 0.5) * scaleX;
    ctx.save();
    ctx.beginPath();
    ctx.arc(tuneState.hoverPt.px, tuneState.hoverPt.py, Math.max(2, r), 0, Math.PI * 2);
    ctx.strokeStyle = tuneState.tool === "restore" ? "#22c55e" : "#ef4444";
    ctx.lineWidth = Math.max(1.5, 2 * scaleX);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(tuneState.hoverPt.px, tuneState.hoverPt.py, Math.max(1, r - scaleX), 0, Math.PI * 2);
    ctx.strokeStyle = "rgba(255,255,255,0.85)";
    ctx.lineWidth = Math.max(1, 1 * scaleX);
    ctx.stroke();
    ctx.restore();
  }
}

function setEditorTool(tool) {
  tuneState.tool = tool;
  document.querySelectorAll(".editor-tools .tool-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tool === tool);
  });
  const canvas = $("tune-canvas");
  canvas.className = "tune-canvas";
  if (tool === "wand") canvas.classList.add("cursor-wand");
  if (tool === "restore" || tool === "erase") canvas.classList.add("cursor-brush");

  const subbar = $("tool-subbar");
  const wandOpts = $("wand-opts");
  const brushOpts = $("brush-opts");
  subbar.classList.toggle("hidden", tool === "view");
  wandOpts.classList.toggle("hidden", tool !== "wand");
  brushOpts.classList.toggle("hidden", tool !== "restore" && tool !== "erase");

  const tips = {
    view: "AI ve sliderlarla kesimi anlık ayarlayın",
    wand: "Silmek istediğiniz arka plan rengine / puantiyeye tıklayın",
    restore: "Hayalet orijinal üstünden boyayın — eksik ayak/kanat anında geri gelir!",
    erase: "Fazla kalan lekelerin üstünden geçerek anında silin",
  };
  $("tool-tip-text").textContent = tips[tool] || "";
  renderTuneCanvas();
}

function readTuneFormValues(includeBrush = false) {
  return {
    bg_tolerance: parseFloat($("tune-tol").value) || 20,
    edge_adjust: parseInt($("tune-edge").value, 10) || 0,
    min_speck_pct: parseFloat($("tune-speck").value) || 0,
    crop_expand: parseFloat($("tune-crop").value) || 0,
    fill_holes: $("tune-fill-holes").checked,
    raw_mode: $("tune-raw-mode").checked,
    use_ai: $("tune-use-ai").checked,
    wand_ops: tuneState.wandOps,
    brush_overlay_b64: (includeBrush && tuneState.hasBrush && tuneState.maskCanvas)
      ? tuneState.maskCanvas.toDataURL("image/png")
      : null,
  };
}

function updateTuneSliderLabels() {
  const v = readTuneFormValues(false);
  $("tune-tol-val").textContent = `${Math.round(v.bg_tolerance)}`;
  $("tune-edge-val").textContent = `${v.edge_adjust > 0 ? "+" : ""}${v.edge_adjust} px`;
  $("tune-speck-val").textContent = `${Math.round(v.min_speck_pct)}%`;
  $("tune-crop-val").textContent = `${Math.round(v.crop_expand)}%`;
  $("brush-size-val").textContent = `${$("brush-size").value} px`;
}

function renderTuneImageDisplay() {
  $("tune-compare-btn").textContent = tuneState.showRaw ? "Sonucu Gör" : "Orijinali Gör";
  renderTuneCanvas();
}

async function fetchTunePreview(includeRaw = false) {
  if (!tuneState.id) return;
  const seq = ++tuneState.reqSeq;
  $("tune-loading").classList.remove("hidden");
  try {
    // Request base cutout WITHOUT brush (we composite brush live at 60fps on client for crisp WYSIWYG!)
    const vals = readTuneFormValues(false);
    const data = await apiJson("/api/tune-sticker", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        id: tuneState.id,
        ...vals,
        include_raw: includeRaw || !tuneState.rawImg,
        save: false,
      }),
    });
    if (seq !== tuneState.reqSeq) return;
    const loads = [loadImageAsync(data.preview_url)];
    if (data.raw_url) loads.push(loadImageAsync(data.raw_url));
    const imgs = await Promise.all(loads);
    if (seq !== tuneState.reqSeq) return;
    tuneState.baseImg = imgs[0];
    if (imgs[1]) tuneState.rawImg = imgs[1];
    $("tune-dims").textContent = `${data.w}×${data.h}`;
    $("tune-crop-wrap").classList.toggle("hidden", !data.has_src_box);
    renderTuneImageDisplay();
  } catch (err) {
    if (seq === tuneState.reqSeq) showStatus(err.message, "error");
  } finally {
    if (seq === tuneState.reqSeq) $("tune-loading").classList.add("hidden");
  }
}

function scheduleTunePreview(includeRaw = false) {
  updateTuneSliderLabels();
  if (tuneState.timer) clearTimeout(tuneState.timer);
  tuneState.timer = setTimeout(() => fetchTunePreview(includeRaw), 90);
}

function openTuneModal(id) {
  const st = state.stickers.find((x) => x.id === id);
  if (!st) return;
  tuneState.id = id;
  tuneState.showRaw = false;
  tuneState.baseImg = null;
  tuneState.rawImg = null;
  tuneState.hoverPt = null;
  const saved = st.tune || {};
  tuneState.wandOps = Array.isArray(saved.wand_ops) ? saved.wand_ops.map((x) => ({ ...x })) : [];
  clearBrushCanvas();
  setEditorTool("view");

  const globalTol = parseFloat($("opt-bg-tol").value) || 20;
  $("tune-tol").value = saved.bg_tolerance !== undefined ? saved.bg_tolerance : globalTol;
  $("tune-edge").value = saved.edge_adjust !== undefined ? saved.edge_adjust : 0;
  $("tune-speck").value = saved.min_speck_pct !== undefined ? saved.min_speck_pct : 20;
  $("tune-crop").value = saved.crop_expand !== undefined ? saved.crop_expand : 0;
  $("tune-fill-holes").checked = saved.fill_holes !== undefined ? saved.fill_holes : true;
  $("tune-raw-mode").checked = saved.raw_mode !== undefined ? saved.raw_mode : false;
  // Default AI ON whenever available!
  $("tune-use-ai").checked = saved.use_ai !== undefined ? saved.use_ai : state.aiAvailable;
  $("tune-ai-card").classList.toggle("hidden", !state.aiAvailable);

  // Per-sticker custom size exception inside Editor modal
  const defSz = getCategoryDefaultSize(st.rule);
  $("tune-custom-axis").value = st.custom_axis || "";
  $("tune-custom-cm").value = st.custom_cm > 0 ? st.custom_cm : "";
  $("tune-custom-cm").placeholder = `${defSz.cm}`;
  $("tune-custom-clear").classList.toggle("hidden", !(st.custom_cm > 0));

  $("tune-crop-wrap").classList.toggle("hidden", !st.has_src_box);
  $("tune-modal-title").textContent = `Düzenle · ${st.source}`;
  $("tune-dims").textContent = `${st.w}×${st.h}`;
  $("tune-compare-btn").textContent = "Orijinali Gör";
  $("tune-stage").className = `tune-stage ${$("tune-checker").checked ? "checker" : ""}`;
  updateTuneSliderLabels();
  $("tune-modal").classList.remove("hidden");

  fetchTunePreview(true);
}

function closeTuneModal() {
  if (tuneState.timer) clearTimeout(tuneState.timer);
  tuneState.id = null;
  tuneState.hoverPt = null;
  $("tune-modal").classList.add("hidden");
}

async function saveTuneModal(reset = false) {
  if (!tuneState.id) return;
  const id = tuneState.id;
  $("tune-loading").classList.remove("hidden");
  $("tune-save").disabled = true;
  try {
    const vals = readTuneFormValues(true);
    const globalTol = parseFloat($("opt-bg-tol").value) || 20;
    const data = await apiJson("/api/tune-sticker", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        id,
        ...(reset ? { bg_tolerance: globalTol, reset: true } : vals),
        save: true,
      }),
    });
    const item = state.stickers.find((x) => x.id === id);
    if (item) {
      item.w = data.w;
      item.h = data.h;
      item.tuned = data.tuned;
      item.tune = data.tune;
      if (reset) {
        item.custom_cm = null;
        item.custom_axis = null;
      } else {
        const rawCm = parseFloat($("tune-custom-cm").value);
        item.custom_cm = Number.isFinite(rawCm) && rawCm > 0 ? rawCm : null;
        item.custom_axis = item.custom_cm ? ($("tune-custom-axis").value || null) : null;
      }
      syncStickerUpdateToServer(id, { custom_cm: item.custom_cm, custom_axis: item.custom_axis });
      refreshCardSizeTagInPlace(item);
      updateCustomSizeCountBadge();
    }
    const card = $("studio-container").querySelector(`.st-card[data-id="${CSS.escape(id)}"]`);
    if (card) {
      const img = card.querySelector("img");
      if (img) img.src = `${data.url}?t=${Date.now()}`;
      const btn = card.querySelector("[data-tune-id]");
      if (btn) btn.classList.toggle("tuned", !!data.tuned);
    }
    closeTuneModal();
    showStatus(reset ? "Sticker varsayılan kesime sıfırlandı." : "Sticker düzenlemesi kaydedildi.", "success");
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    $("tune-loading").classList.add("hidden");
    $("tune-save").disabled = false;
  }
}

function initTuneCanvasEvents() {
  const canvas = $("tune-canvas");

  const getRelPoint = (e) => {
    const rect = canvas.getBoundingClientRect();
    const nx = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)));
    const ny = Math.max(0, Math.min(1, (e.clientY - rect.top) / Math.max(1, rect.height)));
    return { nx, ny, px: nx * canvas.width, py: ny * canvas.height };
  };

  const paintStroke = (fromPt, toPt) => {
    if (!tuneState.maskCanvas || !canvas.width) return;
    const mctx = tuneState.maskCanvas.getContext("2d");
    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / Math.max(1, rect.width);
    const widthPx = Math.max(2, (parseFloat($("brush-size").value) || 18) * scaleX);
    mctx.save();
    mctx.globalCompositeOperation = "source-over";
    // Solid pure green (#00ff00) for Restore, solid pure red (#ff0000) for Erase — zero muddying!
    mctx.strokeStyle = tuneState.tool === "restore" ? "#00ff00" : "#ff0000";
    mctx.fillStyle = mctx.strokeStyle;
    mctx.lineWidth = widthPx;
    mctx.lineCap = "round";
    mctx.lineJoin = "round";
    mctx.beginPath();
    if (fromPt) {
      mctx.moveTo(fromPt.px, fromPt.py);
      mctx.lineTo(toPt.px, toPt.py);
      mctx.stroke();
    } else {
      mctx.arc(toPt.px, toPt.py, widthPx * 0.5, 0, Math.PI * 2);
      mctx.fill();
    }
    mctx.restore();
    tuneState.hasBrush = true;
    renderTuneCanvas();
  };

  canvas.addEventListener("pointerdown", (e) => {
    if (tuneState.tool === "view" || !canvas.width) return;
    e.preventDefault();
    if (canvas.setPointerCapture) {
      try { canvas.setPointerCapture(e.pointerId); } catch (err) {}
    }
    const pt = getRelPoint(e);
    tuneState.hoverPt = pt;
    if (tuneState.tool === "wand") {
      tuneState.wandOps.push({
        x: pt.nx,
        y: pt.ny,
        tol: Math.max(14, parseFloat($("tune-tol").value) || 26),
        mode: $("wand-global").checked ? "global" : "flood",
      });
      fetchTunePreview(false);
      return;
    }
    pushBrushUndo();
    tuneState.drawing = true;
    tuneState.lastPt = pt;
    paintStroke(null, pt);
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!canvas.width) return;
    const pt = getRelPoint(e);
    tuneState.hoverPt = pt;
    if (tuneState.drawing) {
      e.preventDefault();
      paintStroke(tuneState.lastPt, pt);
      tuneState.lastPt = pt;
    } else if (tuneState.tool === "restore" || tuneState.tool === "erase") {
      renderTuneCanvas();
    }
  });

  canvas.addEventListener("pointerleave", () => {
    tuneState.hoverPt = null;
    if (!tuneState.drawing) renderTuneCanvas();
  });

  window.addEventListener("pointerup", () => {
    if (!tuneState.drawing) return;
    tuneState.drawing = false;
    tuneState.lastPt = null;
    renderTuneCanvas();
  });
}

/* ── Manual Box Crop Modal ───────────────────────────────────────── */

function openCropModal(sourceName) {
  cropState.source = sourceName;
  cropState.box = null;
  cropState.dragging = false;
  $("crop-modal-title").textContent = `Manuel Kes · ${sourceName}`;
  $("crop-img").src = `/api/session/${state.sessionId}/file/sources/${sourceName}`;
  $("crop-rect").classList.add("hidden");
  $("crop-add-btn").disabled = true;
  const aiOpt = $("crop-bg-mode").querySelector('option[value="ai"]');
  if (aiOpt) aiOpt.disabled = !state.aiAvailable;
  $("crop-modal").classList.remove("hidden");
}

function closeCropModal() {
  cropState.source = null;
  cropState.dragging = false;
  $("crop-modal").classList.add("hidden");
}

function initCropEvents() {
  const wrap = $("crop-wrap");
  const boxEl = $("crop-rect");

  const relPos = (e) => {
    const r = wrap.getBoundingClientRect();
    const nx = Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width)));
    const ny = Math.max(0, Math.min(1, (e.clientY - r.top) / Math.max(1, r.height)));
    return { nx, ny };
  };

  const updateBoxVisual = (x0, y0, x1, y1) => {
    const lx = Math.min(x0, x1);
    const ly = Math.min(y0, y1);
    const w = Math.abs(x1 - x0);
    const h = Math.abs(y1 - y0);
    boxEl.style.left = `${lx * 100}%`;
    boxEl.style.top = `${ly * 100}%`;
    boxEl.style.width = `${w * 100}%`;
    boxEl.style.height = `${h * 100}%`;
    boxEl.classList.remove("hidden");
  };

  wrap.addEventListener("pointerdown", (e) => {
    if (!cropState.source) return;
    e.preventDefault();
    const p = relPos(e);
    cropState.dragging = true;
    cropState.startX = p.nx;
    cropState.startY = p.ny;
    cropState.box = [p.nx, p.ny, p.nx, p.ny];
    updateBoxVisual(p.nx, p.ny, p.nx, p.ny);
  });

  window.addEventListener("pointermove", (e) => {
    if (!cropState.dragging) return;
    const p = relPos(e);
    cropState.box = [cropState.startX, cropState.startY, p.nx, p.ny];
    updateBoxVisual(cropState.startX, cropState.startY, p.nx, p.ny);
  });

  window.addEventListener("pointerup", () => {
    if (!cropState.dragging) return;
    cropState.dragging = false;
    if (!cropState.box) return;
    const [x0, y0, x1, y1] = cropState.box;
    const valid = Math.abs(x1 - x0) > 0.02 && Math.abs(y1 - y0) > 0.02;
    $("crop-add-btn").disabled = !valid;
    if (!valid) boxEl.classList.add("hidden");
  });

  $("crop-add-btn").addEventListener("click", async () => {
    if (!cropState.source || !cropState.box) return;
    const savedY = window.scrollY;
    showBusy("Seçilen alan sticker olarak kesiliyor…");
    try {
      const data = await apiJson("/api/manual-crop", {
        method: "POST",
        body: JSON.stringify({
          session_id: state.sessionId,
          source: cropState.source,
          box: cropState.box,
          bg_mode: $("crop-bg-mode").value,
          bg_tolerance: parseFloat($("opt-bg-tol").value) || 20,
        }),
      });
      state.stickers = data.stickers || [];
      renderStudio();
      window.scrollTo(0, savedY);
      boxEl.classList.add("hidden");
      $("crop-add-btn").disabled = true;
      showStatus("Yeni sticker eklendi! İsterseniz aynı sayfadan başka bir parça daha çizebilirsiniz.", "success");
    } catch (err) {
      showStatus(err.message, "error");
    } finally {
      hideBusy();
    }
  });
}

/* ── Per-Sticker Size Overrides Modal (Step 3) ───────────────────── */

function renderSizeOverridesModal() {
  updateCustomSizeCountBadge();
  const grid = $("size-overrides-grid");
  const included = state.stickers.filter((s) => s.include);
  const list = included.filter((s) => {
    if (state.sizeFilter === "custom") return s.custom_cm > 0;
    if (state.sizeFilter === "all") return true;
    return s.rule === state.sizeFilter;
  });

  if (!list.length) {
    grid.innerHTML = `<div class="empty-state">Bu filtrede sticker yok.</div>`;
    return;
  }

  const ts = Date.now();
  grid.innerHTML = list.map((s) => {
    const def = getCategoryDefaultSize(s.rule);
    const hasCustom = s.custom_cm > 0;
    const ruleLabel = s.rule === "rect" ? "Dörtgen" : s.rule === "sheet" ? "Tam Sayfa" : "Unique";
    const defText = `Varsayılan: ${def.axis === "width" ? "G" : "Y"} ${def.cm} cm`;
    return `
      <div class="so-card ${hasCustom ? "is-custom" : ""}" data-so-id="${escapeHtml(s.id)}">
        <div class="so-thumb checker">
          <span class="so-rule-tag ${s.rule}">${ruleLabel}</span>
          ${hasCustom ? `<button type="button" class="so-clear" data-so-clear="${escapeHtml(s.id)}" title="Kategori varsayılanına dön">×</button>` : ""}
          <img src="${s.url}?t=${ts}" alt="${escapeHtml(s.source)}" loading="lazy" />
        </div>
        <div class="so-controls">
          <div class="so-row">
            <select data-so-axis="${escapeHtml(s.id)}" aria-label="Özel eksen">
              <option value="" ${!s.custom_axis ? "selected" : ""}>Varsayılan</option>
              <option value="width" ${s.custom_axis === "width" ? "selected" : ""}>Genişlik</option>
              <option value="height" ${s.custom_axis === "height" ? "selected" : ""}>Yükseklik</option>
            </select>
            <div class="unit-input">
              <input type="number" min="0.4" max="40" step="0.1" data-so-cm="${escapeHtml(s.id)}" value="${hasCustom ? s.custom_cm : ""}" placeholder="${def.cm}" />
              <span>cm</span>
            </div>
          </div>
          <div class="so-hint">${hasCustom ? `Özel: ${(s.custom_axis || def.axis) === "width" ? "G" : "Y"} ${s.custom_cm} cm` : defText}</div>
        </div>
      </div>
    `;
  }).join("");

  const updateSoCardUi = (card, st) => {
    const def = getCategoryDefaultSize(st.rule);
    const hasCustom = st.custom_cm > 0;
    card.classList.toggle("is-custom", hasCustom);
    const hint = card.querySelector(".so-hint");
    if (hint) {
      hint.textContent = hasCustom
        ? `Özel: ${(st.custom_axis || def.axis) === "width" ? "G" : "Y"} ${st.custom_cm} cm`
        : `Varsayılan: ${def.axis === "width" ? "G" : "Y"} ${def.cm} cm`;
    }
    const thumb = card.querySelector(".so-thumb");
    let clr = thumb.querySelector(".so-clear");
    if (hasCustom && !clr) {
      clr = document.createElement("button");
      clr.type = "button";
      clr.className = "so-clear";
      clr.title = "Kategori varsayılanına dön";
      clr.textContent = "×";
      clr.addEventListener("click", () => clearOne(card, st));
      thumb.appendChild(clr);
    } else if (!hasCustom && clr) {
      clr.remove();
    }
    refreshCardSizeTagInPlace(st);
    updateCustomSizeCountBadge();
  };

  const clearOne = (card, st) => {
    st.custom_cm = null;
    st.custom_axis = null;
    const inp = card.querySelector("[data-so-cm]");
    const sel = card.querySelector("[data-so-axis]");
    if (inp) inp.value = "";
    if (sel) sel.value = "";
    syncStickerUpdateToServer(st.id, { custom_cm: null, custom_axis: null });
    updateSoCardUi(card, st);
  };

  grid.querySelectorAll("[data-so-cm]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const id = inp.dataset.soCm;
      const st = state.stickers.find((x) => x.id === id);
      if (!st) return;
      const val = parseFloat(inp.value);
      st.custom_cm = Number.isFinite(val) && val > 0 ? val : null;
      if (!st.custom_cm) st.custom_axis = null;
      syncStickerUpdateToServer(id, { custom_cm: st.custom_cm, custom_axis: st.custom_axis });
      updateSoCardUi(inp.closest(".so-card"), st);
    });
  });

  grid.querySelectorAll("[data-so-axis]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const id = sel.dataset.soAxis;
      const st = state.stickers.find((x) => x.id === id);
      if (!st) return;
      st.custom_axis = sel.value || null;
      // If user picked an explicit axis while cm is blank, pre-fill category default cm so override activates cleanly
      if (st.custom_axis && !(st.custom_cm > 0)) {
        const def = getCategoryDefaultSize(st.rule);
        st.custom_cm = def.cm;
        const inp = sel.closest(".so-card").querySelector("[data-so-cm]");
        if (inp) inp.value = def.cm;
      }
      syncStickerUpdateToServer(id, { custom_cm: st.custom_cm, custom_axis: st.custom_axis });
      updateSoCardUi(sel.closest(".so-card"), st);
    });
  });

  grid.querySelectorAll("[data-so-clear]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const st = state.stickers.find((x) => x.id === btn.dataset.soClear);
      if (st) clearOne(btn.closest(".so-card"), st);
    });
  });
}

function openSizeOverridesModal() {
  if (!state.stickers.some((s) => s.include)) {
    return showStatus("Önce Adım 2'de en az bir sticker hazırlayın.", "error");
  }
  renderSizeOverridesModal();
  $("size-modal").classList.remove("hidden");
}

function closeSizeOverridesModal() {
  $("size-modal").classList.add("hidden");
}

/* ── Step 3: Layout & Export ─────────────────────────────────────── */

function renderPages() {
  const grid = $("pages-grid");
  const checker = $("opt-checker").checked;
  $("pill-count-3").textContent = state.pages.length;

  if (!state.pages.length) {
    grid.innerHTML = `<div class="empty-state">Soldaki ölçüleri kontrol edip "Sayfaları Oluştur" düğmesine basın.</div>`;
    $("export-actions").classList.add("hidden");
    return;
  }

  $("export-actions").classList.remove("hidden");
  const t = Date.now();
  grid.innerHTML = state.pages.map((p) => `
    <div class="page-card">
      <div class="page-img-wrap ${checker ? "checker" : ""}" data-zoom="${p.name}">
        <img src="${p.url}?t=${t}" alt="${p.name}" />
      </div>
      <div class="page-foot">
        <div>
          <strong>${p.name}</strong><br />
          <small>${p.count} sticker</small>
        </div>
        <a class="btn btn-ghost btn-sm" href="${p.download_url}" download>PNG</a>
      </div>
    </div>
  `).join("");

  grid.querySelectorAll("[data-zoom]").forEach((el) => {
    el.addEventListener("click", () => {
      const p = state.pages.find((x) => x.name === el.dataset.zoom);
      if (!p) return;
      $("modal-title").textContent = `${p.name} — ${p.count} sticker`;
      $("modal-img").src = `${p.url}?t=${Date.now()}`;
      $("modal-download").href = p.download_url;
      $("modal-stage").className = `modal-stage ${checker ? "checker" : ""}`;
      $("modal").classList.remove("hidden");
    });
  });
}

async function runLayout() {
  showBusy("Stickerlar cm ölçeğinde sayfalara yerleştiriliyor…");
  try {
    const overrides = {};
    state.stickers.forEach((s) => {
      overrides[s.id] = {
        include: s.include,
        rule: s.rule,
        custom_cm: s.custom_cm > 0 ? s.custom_cm : null,
        custom_axis: s.custom_cm > 0 ? (s.custom_axis || null) : null,
      };
    });
    const data = await apiJson("/api/layout", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        paper_w_cm: parseFloat($("opt-paper-w").value) || 21.0,
        paper_h_cm: parseFloat($("opt-paper-h").value) || 29.7,
        dpi: parseInt($("opt-dpi").value, 10) || 300,
        rect_axis: $("opt-rect-axis").value,
        rect_cm: parseFloat($("opt-rect-cm").value) || 2.0,
        unique_axis: $("opt-unique-axis").value,
        unique_cm: parseFloat($("opt-unique-cm").value) || 1.5,
        sheet_axis: $("opt-sheet-axis").value,
        sheet_cm: parseFloat($("opt-sheet-cm").value) || 7.0,
        margin_mm: parseFloat($("opt-margin-mm").value) || 0,
        gap_mm: parseFloat($("opt-gap-mm").value) || 0,
        contour_mm: parseFloat($("opt-contour-mm").value) || 0,
        cutline: $("opt-cutline").checked,
        add_contour_to_rect: $("opt-rect-contour").checked,
        bg_mode: $("opt-bg-mode").value,
        overrides,
      }),
    });
    state.pages = data.pages || [];
    const st = data.stats;
    const customPart = st.custom_sized_count > 0 ? `, ${st.custom_sized_count} özel boyutlu` : "";
    $("layout-summary").textContent =
      `${st.page_count} sayfa · ${st.total_stickers} öğe (Unique: ${st.unique_count}, Dörtgen: ${st.rect_count}, Tam Sayfa: ${st.sheet_count || 0}${customPart}) · ${st.page_w_px}×${st.page_h_px} px (${st.dpi} DPI, ${st.bg_mode === "transparent" ? "Şeffaf" : "Beyaz"})`;
    $("link-zip").href = data.zip_url;
    $("link-pdf").href = data.pdf_url;
    renderPages();
    showStatus(`${st.page_count} baskıya hazır sayfa oluşturuldu.`, "success");
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

/* ── App Bootstrap ───────────────────────────────────────────────── */

async function init() {
  initThemeSwitcher();
  initTuneCanvasEvents();
  initCropEvents();

  try {
    const sess = await apiJson("/api/session", { method: "POST" });
    state.sessionId = sess.session_id;
    state.aiAvailable = !!sess.ai_available;
  } catch (err) {
    showStatus(`Başlatma hatası: ${err.message}`, "error");
  }

  // Stepper & back buttons
  document.querySelectorAll(".step-pill").forEach((b) => {
    b.addEventListener("click", () => gotoStep(Number(b.dataset.step)));
  });
  document.querySelectorAll("[data-goto]").forEach((b) => {
    b.addEventListener("click", () => gotoStep(Number(b.dataset.goto)));
  });
  $("status-close").addEventListener("click", () => $("status-bar").classList.add("hidden"));

  // Step 1: Pinterest fetch & file upload
  $("btn-fetch-pinterest").addEventListener("click", async () => {
    const url = $("pinterest-url").value.trim();
    if (!url) return showStatus("Lütfen bir Pinterest pano bağlantısı girin.", "error");
    showBusy("Panodaki pinler yüksek çözünürlükle indiriliyor ve analiz ediliyor…");
    try {
      const data = await apiJson("/api/fetch-pinterest", {
        method: "POST",
        body: JSON.stringify({
          session_id: state.sessionId,
          url,
          replace: $("fetch-replace").checked,
        }),
      });
      state.sources = data.sources || [];
      if ($("fetch-replace").checked) state.sourceModes = {};
      await analyzeSources();
      showStatus(data.message, data.limited_by_login ? "error" : "success");
    } catch (err) {
      showStatus(err.message, "error");
    } finally {
      hideBusy();
    }
  });

  $("pinterest-url").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("btn-fetch-pinterest").click();
  });

  $("btn-clear-sources").addEventListener("click", async () => {
    await apiJson("/api/clear-sources", {
      method: "POST",
      body: JSON.stringify({ session_id: state.sessionId }),
    });
    state.sources = [];
    state.sourceModes = {};
    state.stickers = [];
    state.pages = [];
    renderSources();
    renderStudio();
    renderPages();
  });

  const applyBulkSourceMode = (fn) => {
    state.sources.forEach((s) => { state.sourceModes[s.name] = fn(s); });
    $("source-grid").querySelectorAll(".src-card").forEach((card) => {
      const name = card.dataset.srcName;
      const mode = state.sourceModes[name] || "split";
      card.className = `src-card mode-${mode}`;
      const sel = card.querySelector("[data-mode-src]");
      if (sel) sel.value = mode;
    });
    updateSourceSummary();
  };
  $("btn-role-auto").addEventListener("click", () => applyBulkSourceMode((s) => s.default_mode || (s.is_multi ? (state.aiAvailable ? "ai" : "split") : "single")));
  $("btn-role-all-split").addEventListener("click", () => applyBulkSourceMode(() => (state.aiAvailable ? "ai" : "split")));
  $("btn-role-all-sheet").addEventListener("click", () => applyBulkSourceMode(() => "sheet"));

  const dz = $("dropzone");
  const fi = $("file-input");
  dz.addEventListener("click", () => fi.click());
  dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") fi.click(); });
  fi.addEventListener("change", () => { uploadFiles(fi.files); fi.value = ""; });
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    uploadFiles(e.dataTransfer.files);
  });

  $("btn-process").addEventListener("click", runProcessAll);

  // Step 2: Studio view switcher, filters, bulk actions
  document.querySelectorAll(".view-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".view-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.viewMode = btn.dataset.view;
      renderStudio();
    });
  });

  document.querySelectorAll(".filter-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".filter-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.filter = chip.dataset.filter;
      renderStudio();
    });
  });

  $("btn-select-all").addEventListener("click", () => {
    state.stickers.forEach((s) => { s.include = true; });
    renderStudio();
  });
  $("btn-reprocess-all").addEventListener("click", runProcessAll);
  $("btn-go-step-3").addEventListener("click", () => gotoStep(3));

  // Step 3: Layout & Export
  $("opt-paper-preset").addEventListener("change", () => {
    const val = $("opt-paper-preset").value;
    if (val === "custom") return;
    const [w, h] = val.split("x");
    $("opt-paper-w").value = w;
    $("opt-paper-h").value = h;
  });
  ["opt-paper-w", "opt-paper-h"].forEach((id) => {
    $(id).addEventListener("input", () => { $("opt-paper-preset").value = "custom"; });
  });
  $("opt-checker").addEventListener("change", renderPages);
  $("btn-layout").addEventListener("click", runLayout);

  // Modals: Zoom, Sticker Editor, Manual Box Crop
  $("modal-close").addEventListener("click", () => $("modal").classList.add("hidden"));
  $("modal").querySelector(".modal-backdrop").addEventListener("click", () => $("modal").classList.add("hidden"));

  document.querySelectorAll("[data-tune-close]").forEach((el) => el.addEventListener("click", closeTuneModal));
  document.querySelectorAll(".editor-tools .tool-btn").forEach((btn) => {
    btn.addEventListener("click", () => setEditorTool(btn.dataset.tool));
  });
  $("wand-undo").addEventListener("click", () => {
    tuneState.wandOps.pop();
    fetchTunePreview(false);
  });
  $("brush-size").addEventListener("input", () => {
    updateTuneSliderLabels();
    renderTuneCanvas();
  });
  $("brush-undo").addEventListener("click", undoBrushStroke);
  $("brush-clear").addEventListener("click", clearBrushCanvas);
  ["tune-tol", "tune-edge", "tune-speck"].forEach((id) => {
    $(id).addEventListener("input", () => scheduleTunePreview(false));
  });
  $("tune-crop").addEventListener("input", () => scheduleTunePreview(true));
  ["tune-fill-holes", "tune-raw-mode", "tune-use-ai"].forEach((id) => {
    $(id).addEventListener("change", () => scheduleTunePreview(false));
  });
  $("tune-compare-btn").addEventListener("click", () => {
    tuneState.showRaw = !tuneState.showRaw;
    renderTuneImageDisplay();
  });
  $("tune-checker").addEventListener("change", () => {
    $("tune-stage").className = `tune-stage ${$("tune-checker").checked ? "checker" : ""}`;
  });
  $("tune-save").addEventListener("click", () => saveTuneModal(false));
  $("tune-reset").addEventListener("click", () => saveTuneModal(true));
  $("tune-custom-cm").addEventListener("input", () => {
    const v = parseFloat($("tune-custom-cm").value);
    $("tune-custom-clear").classList.toggle("hidden", !(Number.isFinite(v) && v > 0));
  });
  $("tune-custom-clear").addEventListener("click", () => {
    $("tune-custom-cm").value = "";
    $("tune-custom-axis").value = "";
    $("tune-custom-clear").classList.add("hidden");
  });

  // Per-sticker Size Overrides Modal (Step 3)
  $("btn-open-size-overrides").addEventListener("click", openSizeOverridesModal);
  document.querySelectorAll("[data-size-close]").forEach((el) => el.addEventListener("click", closeSizeOverridesModal));
  document.querySelectorAll("[data-size-filter]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("[data-size-filter]").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.sizeFilter = chip.dataset.sizeFilter;
      renderSizeOverridesModal();
    });
  });
  $("size-clear-all").addEventListener("click", () => {
    state.stickers.forEach((s) => {
      if (s.custom_cm > 0 || s.custom_axis) {
        s.custom_cm = null;
        s.custom_axis = null;
        syncStickerUpdateToServer(s.id, { custom_cm: null, custom_axis: null });
        refreshCardSizeTagInPlace(s);
      }
    });
    renderSizeOverridesModal();
    showStatus("Tüm özel boyut istisnaları temizlendi; kategori boyutları geçerli.", "success");
  });
  $("size-apply-layout").addEventListener("click", async () => {
    closeSizeOverridesModal();
    await runLayout();
  });

  document.querySelectorAll("[data-crop-close]").forEach((el) => el.addEventListener("click", closeCropModal));

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("tune-modal").classList.contains("hidden")) closeTuneModal();
      if (!$("size-modal").classList.contains("hidden")) closeSizeOverridesModal();
      if (!$("crop-modal").classList.contains("hidden")) closeCropModal();
      if (!$("modal").classList.contains("hidden")) $("modal").classList.add("hidden");
    }
  });
}

init();
