/* Sticky Studio 2.0 — Clean 3-Step Studio Controller */

const state = {
  sessionId: null,
  aiAvailable: false,
  sources: [],        // [{ name, w, h, url, is_multi, estimated_count, default_mode }]
  sourceModes: {},    // { [name]: "split" | "single" | "sheet" | "ai" }
  stickers: [],       // [{ id, idx, source, rule, keep_alpha, has_src_box, tuned, tune, include, w, h, url }]
  viewMode: "category", // "category" | "source"
  filter: "all",        // "all" | "unique" | "rect" | "sheet" | "excluded"
  pages: [],
};

const tuneState = {
  id: null,
  tool: "view",       // "view" | "wand" | "restore" | "erase"
  showRaw: false,
  previewUrl: "",
  rawUrl: "",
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
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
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
  return state.sourceModes[src.name] || src.default_mode || (src.is_multi ? "split" : "single");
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
            <option value="split" ${mode === "split" ? "selected" : ""}>Parçalara Ayır</option>
            <option value="single" ${mode === "single" ? "selected" : ""}>Tekil Temizle</option>
            <option value="sheet" ${mode === "sheet" ? "selected" : ""}>Tam Sayfa Kalsın</option>
            ${state.aiAvailable ? `<option value="ai" ${mode === "ai" ? "selected" : ""}>✨ AI ile Ayır</option>` : ""}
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
  showBusy("Stickerlar ayıklanıyor ve arka planları temizleniyor…");
  try {
    const modes = {};
    state.sources.forEach((s) => { modes[s.name] = getSourceMode(s); });
    const data = await apiJson("/api/process", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        source_modes: modes,
        min_area: parseInt($("opt-min-area").value, 10) || 1200,
        bg_tolerance: parseFloat($("opt-bg-tol").value) || 20,
        preserve_alpha: $("opt-preserve-alpha").checked,
        remove_bg: true,
      }),
    });
    state.stickers = data.stickers || [];
    state.pages = [];
    renderStudio();
    renderPages();
    const sbox = $("suspect-box");
    if (data.suspect_sources && data.suspect_sources.length) {
      const names = data.suspect_sources.map((x) => escapeHtml(x.source)).join(", ");
      sbox.innerHTML = `<strong>Kontrol önerilen (${data.suspect_sources.length}):</strong> ${names} — "Sayfaya Göre" görünümünden AI Ayır veya Kutuyla Kes kullanabilirsiniz.`;
      sbox.classList.remove("hidden");
    } else {
      sbox.classList.add("hidden");
    }
    gotoStep(2);
    showStatus(
      `${data.source_count} görselden ${state.stickers.length} hazır sticker oluşturuldu (Unique: ${data.unique_count}, Dörtgen: ${data.rect_count}, Tam Sayfa: ${data.sheet_count}).`,
      "success"
    );
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

/* ── Step 2: Unified Studio Rendering (Zero Scroll Jump!) ────────── */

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
}

function stickerCardHtml(s, cacheTs) {
  return `
    <div class="st-card rule-${s.rule} ${s.include ? "" : "excluded"}" data-id="${escapeHtml(s.id)}">
      <div class="st-img-wrap checker" data-toggle-inc="${escapeHtml(s.id)}" title="${s.include ? "Hariç tutmak için tıklayın" : "Tekrar dahil etmek için tıklayın"}">
        <span class="st-check">${s.include ? "✓" : ""}</span>
        <img src="${s.url}?t=${cacheTs}" alt="${escapeHtml(s.source)}" loading="lazy" />
      </div>
      <div class="st-foot">
        <select class="rule-select ${s.rule}" data-rule-select="${escapeHtml(s.id)}" aria-label="Kategori">
          <option value="unique" ${s.rule === "unique" ? "selected" : ""}>Unique</option>
          <option value="rect" ${s.rule === "rect" ? "selected" : ""}>Dörtgen</option>
          <option value="sheet" ${s.rule === "sheet" ? "selected" : ""}>Tam Sayfa</option>
        </select>
        <button type="button" class="tune-trigger ${s.tuned ? "tuned" : ""}" data-tune-id="${escapeHtml(s.id)}" title="Fırça, Sihirli Değnek, AI ve Slider ile düzenle">
          Düzenle
        </button>
      </div>
    </div>
  `;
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
            ${state.aiAvailable ? `<button type="button" class="btn btn-ghost btn-sm" data-reproc-src="${escapeHtml(src.name)}" data-reproc-mode="ai">✨ AI Ayır</button>` : ""}
            <button type="button" class="btn btn-ghost btn-sm" data-reproc-src="${escapeHtml(src.name)}" data-reproc-mode="split">Yeniden Ayır</button>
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

/* ── Interactive Sticker Editor Modal (Sliders + AI + Wand + Brush) ─ */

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
    view: "Slider veya AI ile kesimi ayarlayın",
    wand: "Silmek istediğiniz arka plan rengine / puantiyeye tıklayın",
    restore: "Yeşil fırça ile kesilen ayağı / kanadı geri boyayın",
    erase: "Kırmızı fırça ile kalan arka plan lekesini silin",
  };
  $("tool-tip-text").textContent = tips[tool] || "";
}

function clearBrushCanvas() {
  const canvas = $("tune-canvas");
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  tuneState.hasBrush = false;
}

function syncBrushCanvasSize() {
  const img = $("tune-img");
  const canvas = $("tune-canvas");
  const w = img.naturalWidth || 320;
  const h = img.naturalHeight || 320;
  if (canvas.width !== w || canvas.height !== h) {
    // Preserve previous brush strokes if resizing slightly
    let prev = null;
    if (tuneState.hasBrush && canvas.width > 0 && canvas.height > 0) {
      prev = document.createElement("canvas");
      prev.width = canvas.width;
      prev.height = canvas.height;
      prev.getContext("2d").drawImage(canvas, 0, 0);
    }
    canvas.width = w;
    canvas.height = h;
    if (prev) {
      canvas.getContext("2d").drawImage(prev, 0, 0, w, h);
    }
  }
}

function readTuneFormValues() {
  return {
    bg_tolerance: parseFloat($("tune-tol").value) || 20,
    edge_adjust: parseInt($("tune-edge").value, 10) || 0,
    min_speck_pct: parseFloat($("tune-speck").value) || 0,
    crop_expand: parseFloat($("tune-crop").value) || 0,
    fill_holes: $("tune-fill-holes").checked,
    raw_mode: $("tune-raw-mode").checked,
    use_ai: $("tune-use-ai").checked,
    wand_ops: tuneState.wandOps,
    brush_overlay_b64: tuneState.hasBrush ? $("tune-canvas").toDataURL("image/png") : null,
  };
}

function updateTuneSliderLabels() {
  const v = readTuneFormValues();
  $("tune-tol-val").textContent = `${Math.round(v.bg_tolerance)}`;
  $("tune-edge-val").textContent = `${v.edge_adjust > 0 ? "+" : ""}${v.edge_adjust} px`;
  $("tune-speck-val").textContent = `${Math.round(v.min_speck_pct)}%`;
  $("tune-crop-val").textContent = `${Math.round(v.crop_expand)}%`;
  $("brush-size-val").textContent = `${$("brush-size").value} px`;
}

function renderTuneImageDisplay() {
  const img = $("tune-img");
  const btn = $("tune-compare-btn");
  if (tuneState.showRaw && tuneState.rawUrl) {
    img.src = tuneState.rawUrl;
    btn.textContent = "Sonucu Gör";
  } else if (tuneState.previewUrl) {
    img.src = tuneState.previewUrl;
    btn.textContent = "Orijinali Gör";
  }
}

async function fetchTunePreview(includeRaw = false) {
  if (!tuneState.id) return;
  const seq = ++tuneState.reqSeq;
  $("tune-loading").classList.remove("hidden");
  try {
    const vals = readTuneFormValues();
    const data = await apiJson("/api/tune-sticker", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        id: tuneState.id,
        ...vals,
        include_raw: includeRaw,
        save: false,
      }),
    });
    if (seq !== tuneState.reqSeq) return;
    tuneState.previewUrl = data.preview_url;
    if (data.raw_url) tuneState.rawUrl = data.raw_url;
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
  tuneState.previewUrl = `${st.url}?t=${Date.now()}`;
  tuneState.rawUrl = "";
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
  $("tune-use-ai").checked = saved.use_ai !== undefined ? saved.use_ai : false;
  $("tune-ai-card").classList.toggle("hidden", !state.aiAvailable);

  $("tune-crop-wrap").classList.toggle("hidden", !st.has_src_box);
  $("tune-modal-title").textContent = `Düzenle · ${st.source}`;
  $("tune-dims").textContent = `${st.w}×${st.h}`;
  $("tune-compare-btn").textContent = "Orijinali Gör";
  $("tune-img").src = tuneState.previewUrl;
  $("tune-stage").className = `tune-stage ${$("tune-checker").checked ? "checker" : ""}`;
  updateTuneSliderLabels();
  $("tune-modal").classList.remove("hidden");

  fetchTunePreview(true);
}

function closeTuneModal() {
  if (tuneState.timer) clearTimeout(tuneState.timer);
  tuneState.id = null;
  $("tune-modal").classList.add("hidden");
}

async function saveTuneModal(reset = false) {
  if (!tuneState.id) return;
  const id = tuneState.id;
  $("tune-loading").classList.remove("hidden");
  $("tune-save").disabled = true;
  try {
    const vals = readTuneFormValues();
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
    }
    // Update card thumbnail IN-PLACE (zero scroll jump!)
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
  const img = $("tune-img");
  const canvas = $("tune-canvas");
  img.addEventListener("load", syncBrushCanvasSize);

  const getRelPoint = (e) => {
    const rect = canvas.getBoundingClientRect();
    const cx = e.clientX !== undefined ? e.clientX : (e.touches && e.touches[0] ? e.touches[0].clientX : 0);
    const cy = e.clientY !== undefined ? e.clientY : (e.touches && e.touches[0] ? e.touches[0].clientY : 0);
    const nx = Math.max(0, Math.min(1, (cx - rect.left) / Math.max(1, rect.width)));
    const ny = Math.max(0, Math.min(1, (cy - rect.top) / Math.max(1, rect.height)));
    return { nx, ny, px: nx * canvas.width, py: ny * canvas.height };
  };

  const paintDot = (px, py) => {
    const ctx = canvas.getContext("2d");
    const r = (parseFloat($("brush-size").value) || 16) * (canvas.width / Math.max(1, canvas.getBoundingClientRect().width));
    ctx.beginPath();
    ctx.arc(px, py, Math.max(2, r * 0.5), 0, Math.PI * 2);
    ctx.fillStyle = tuneState.tool === "restore" ? "rgba(34, 197, 94, 0.72)" : "rgba(239, 68, 68, 0.72)";
    ctx.fill();
    tuneState.hasBrush = true;
  };

  const onDown = (e) => {
    if (tuneState.tool === "view") return;
    e.preventDefault();
    syncBrushCanvasSize();
    const pt = getRelPoint(e);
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
    tuneState.drawing = true;
    paintDot(pt.px, pt.py);
  };

  const onMove = (e) => {
    if (!tuneState.drawing) return;
    e.preventDefault();
    const pt = getRelPoint(e);
    paintDot(pt.px, pt.py);
  };

  const onUp = () => {
    if (!tuneState.drawing) return;
    tuneState.drawing = false;
    fetchTunePreview(false);
  };

  canvas.addEventListener("pointerdown", onDown);
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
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
    state.stickers.forEach((s) => { overrides[s.id] = { include: s.include, rule: s.rule }; });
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
    $("layout-summary").textContent =
      `${st.page_count} sayfa · ${st.total_stickers} öğe (Unique: ${st.unique_count}, Dörtgen: ${st.rect_count}, Tam Sayfa: ${st.sheet_count || 0}) · ${st.page_w_px}×${st.page_h_px} px (${st.dpi} DPI, ${st.bg_mode === "transparent" ? "Şeffaf" : "Beyaz"})`;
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
  $("btn-role-auto").addEventListener("click", () => applyBulkSourceMode((s) => s.default_mode || (s.is_multi ? "split" : "single")));
  $("btn-role-all-split").addEventListener("click", () => applyBulkSourceMode(() => "split"));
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
  $("brush-size").addEventListener("input", updateTuneSliderLabels);
  $("brush-clear").addEventListener("click", () => {
    clearBrushCanvas();
    fetchTunePreview(false);
  });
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

  document.querySelectorAll("[data-crop-close]").forEach((el) => el.addEventListener("click", closeCropModal));

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("tune-modal").classList.contains("hidden")) closeTuneModal();
      if (!$("crop-modal").classList.contains("hidden")) closeCropModal();
      if (!$("modal").classList.contains("hidden")) $("modal").classList.add("hidden");
    }
  });
}

init();
