const state = {
  sessionId: null,
  sources: [],
  detectedSheets: [],      // [{ name, w, h, estimated_count, url }]
  extractSheetSet: new Set(), // source names user wants to SPLIT (unchecked => Tam Sayfa 'sheet')
  splitItems: [],
  splitOverrides: {}, // { [id]: { include: bool, rule: "rect"|"unique"|"sheet" } }
  cleanedStickers: [],
  cleanOverrides: {}, // { [id]: { include: bool, rule: "rect"|"unique"|"sheet" } }
  tuneOverrides: {},  // { [id]: { bg_tolerance, edge_adjust, min_speck_pct, fill_holes, raw_mode, crop_expand } }
  filter: "split",
  pages: [],
};

const tuneState = {
  id: null,
  showRaw: false,
  previewUrl: "",
  rawUrl: "",
  timer: null,
  reqSeq: 0,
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
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function renderSources() {
  const grid = $("source-grid");
  $("source-count-badge").textContent = state.sources.length;
  $("btn-clear-sources").disabled = state.sources.length === 0;
  $("btn-go-step-2").disabled = state.sources.length === 0;

  if (!state.sources.length) {
    grid.innerHTML = `<div class="empty-state">Henüz görsel eklenmedi. Bir Pinterest pano bağlantısı girin veya bilgisayarınızdan görsel yükleyin.</div>`;
    return;
  }

  grid.innerHTML = state.sources.map((s) => `
    <div class="src-card">
      <img src="${s.url}" alt="${escapeHtml(s.name)}" loading="lazy" />
      <button class="src-del" data-del="${escapeHtml(s.name)}" title="Kaldır">×</button>
      <div class="src-meta" title="${escapeHtml(s.name)}">${s.w}×${s.h} · ${escapeHtml(s.name)}</div>
    </div>
  `).join("");

  grid.querySelectorAll(".src-del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const name = btn.dataset.del;
      try {
        const res = await apiJson("/api/delete-source", {
          method: "POST",
          body: JSON.stringify({ session_id: state.sessionId, name }),
        });
        state.sources = res.sources;
        if (!state.sources.length) {
          renderSources();
          return;
        }
        const card = btn.closest(".src-card");
        if (card) card.remove();
        $("source-count-badge").textContent = state.sources.length;
        $("btn-clear-sources").disabled = false;
        $("btn-go-step-2").disabled = false;
      } catch (err) {
        showStatus(err.message, "error");
      }
    });
  });
}

function effectiveSplit(st) {
  const ov = state.splitOverrides[st.id] || {};
  return {
    ...st,
    include: ov.include !== undefined ? ov.include : st.include,
    rule: ov.rule || st.rule,
  };
}

function updateDetectedSheetsHint() {
  const cnt = state.detectedSheets.length;
  $("detected-sheet-count").textContent = cnt;
  if (!cnt) {
    $("sheet-select-hint").innerHTML = "Çoklu sticker sayfası tespit edilmedi; tüm görseller tekil olarak sınıflandırılabilir.";
    return;
  }
  const extractCnt = state.detectedSheets.filter((s) => state.extractSheetSet.has(s.name)).length;
  const keepCnt = cnt - extractCnt;
  $("sheet-select-hint").innerHTML =
    `<strong>${extractCnt}</strong> sayfa parçalara ayrılacak, <strong>${keepCnt}</strong> sayfa <strong>Tam Sayfa</strong> kalacak. Değiştirmek için kartlara tıklayın.`;
}

function renderDetectedSheets() {
  const grid = $("detected-sheets-grid");
  const prevScroll = grid.scrollTop;
  const cnt = state.detectedSheets.length;
  updateDetectedSheetsHint();

  if (!cnt) {
    grid.innerHTML = `<div class="empty-state compact">Çoklu sticker sayfası bulunmadı. "Seçime Göre Ayır →" ile devam edebilirsiniz.</div>`;
    return;
  }

  grid.innerHTML = state.detectedSheets.map((s) => {
    const willExtract = state.extractSheetSet.has(s.name);
    return `
      <div class="ds-card ${willExtract ? "" : "keep-sheet"}" data-sheet="${escapeHtml(s.name)}" title="Tıklayarak Ayıkla / Tam Sayfa değiştirin">
        <div class="ds-img-wrap">
          <img src="${s.url}" alt="${escapeHtml(s.name)}" loading="lazy" />
          <span class="ds-count-tag">~${s.estimated_count} parça</span>
        </div>
        <div class="ds-foot">${willExtract ? "✓ Ayıkla (Parçalara Böl)" : "Tam Sayfa Kalsın"}</div>
      </div>
    `;
  }).join("");

  grid.querySelectorAll(".ds-card").forEach((card) => {
    card.addEventListener("click", () => {
      const name = card.dataset.sheet;
      const nowExtract = !state.extractSheetSet.has(name);
      if (nowExtract) state.extractSheetSet.add(name);
      else state.extractSheetSet.delete(name);
      // Update card in-place so scroll position NEVER resets!
      card.classList.toggle("keep-sheet", !nowExtract);
      const foot = card.querySelector(".ds-foot");
      if (foot) foot.textContent = nowExtract ? "✓ Ayıkla (Parçalara Böl)" : "Tam Sayfa Kalsın";
      updateDetectedSheetsHint();
    });
  });

  grid.scrollTop = prevScroll;
}

async function runDetectSheets() {
  showBusy("Çoklu sticker sayfaları tespit ediliyor…");
  try {
    const data = await apiJson("/api/detect-sheets", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        min_area: parseInt($("opt-min-area").value, 10) || 1200,
      }),
    });
    state.detectedSheets = data.sheets || [];
    state.extractSheetSet = new Set(state.detectedSheets.map((s) => s.name));
    renderDetectedSheets();
    if (!state.detectedSheets.length) {
      await runSplit();
    } else {
      showStatus(
        `${state.detectedSheets.length} çoklu sticker sayfası tespit edildi. Ayıklamak istemediklerinizi "Tam Sayfa Kalsın" yapıp "Seçime Göre Ayır →" deyin.`,
        "success"
      );
    }
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

function updateSplitCounts() {
  let inc = 0, u = 0, r = 0, sh = 0, ex = 0;
  state.splitItems.forEach((raw) => {
    const s = effectiveSplit(raw);
    if (!s.include) { ex++; return; }
    inc++;
    if (s.rule === "rect") r++;
    else if (s.rule === "sheet") sh++;
    else u++;
  });
  $("cnt-all").textContent = state.splitItems.length;
  $("cnt-unique").textContent = u;
  $("cnt-rect").textContent = r;
  $("cnt-sheet").textContent = sh;
  $("cnt-excluded").textContent = ex;
  $("pill-count-2").textContent = inc;
  $("btn-go-step-3").disabled = inc === 0;
}

function stickerCardHtml(s) {
  return `
    <div class="st-card rule-${s.rule} ${s.include ? "" : "excluded"}" data-id="${s.id}">
      <div class="st-img-wrap checker" data-toggle-inc="${s.id}" title="${s.include ? "Hariç tutmak için tıklayın" : "Tekrar dahil etmek için tıklayın"}">
        <span class="st-check">${s.include ? "✓" : ""}</span>
        <img src="${s.url}" alt="${escapeHtml(s.source)}" loading="lazy" />
      </div>
      <div class="st-foot">
        <select class="rule-select ${s.rule}" data-rule-select="${s.id}" aria-label="Kategori">
          <option value="unique" ${s.rule === "unique" ? "selected" : ""}>Unique</option>
          <option value="rect" ${s.rule === "rect" ? "selected" : ""}>Dörtgen</option>
          <option value="sheet" ${s.rule === "sheet" ? "selected" : ""}>Tam Sayfa</option>
        </select>
        <span class="st-dims">${s.w}×${s.h}</span>
      </div>
    </div>
  `;
}

function updateGroupBadges() {
  const box = $("sticker-review-container");
  const groups = {
    "unique-group": "Unique sticker yok.",
    "rect-group": "Dörtgen sticker yok.",
    "sheet-group": "Tam Sayfa öğe yok.",
    "excluded-group": "Hariç tutulan öğe yok.",
  };
  Object.entries(groups).forEach(([cls, emptyMsg]) => {
    const grp = box.querySelector(`.${cls}`);
    if (!grp) return;
    const body = grp.querySelector(".review-group-body");
    const cards = body ? body.querySelectorAll(".st-card") : [];
    const badge = grp.querySelector(".review-group-title .badge");
    if (badge) badge.textContent = cards.length;
    if (body) {
      const existingEmpty = body.querySelector(".empty-state");
      if (cards.length === 0 && !existingEmpty) {
        body.innerHTML = `<div class="empty-state compact">${emptyMsg}</div>`;
      } else if (cards.length > 0 && existingEmpty) {
        existingEmpty.remove();
      }
    }
  });
}

function applySplitCardChangeInPlace(card, updated) {
  const box = $("sticker-review-container");
  updateSplitCounts();

  // Update card visuals in place
  card.className = `st-card rule-${updated.rule} ${updated.include ? "" : "excluded"}`;
  const wrap = card.querySelector("[data-toggle-inc]");
  if (wrap) {
    wrap.title = updated.include ? "Hariç tutmak için tıklayın" : "Tekrar dahil etmek için tıklayın";
  }
  const chk = card.querySelector(".st-check");
  if (chk) chk.textContent = updated.include ? "✓" : "";
  const sel = card.querySelector("[data-rule-select]");
  if (sel) {
    sel.className = `rule-select ${updated.rule}`;
    sel.value = updated.rule;
  }

  if (state.filter === "split") {
    const targetCls = !updated.include
      ? "excluded-group"
      : updated.rule === "rect"
      ? "rect-group"
      : updated.rule === "sheet"
      ? "sheet-group"
      : "unique-group";
    const targetBody = box.querySelector(`.${targetCls} .review-group-body`);
    if (!targetBody) {
      // Target optional group (sheet-group / excluded-group) doesn't exist yet; re-render while preserving scroll
      renderSplitItems();
      return;
    }
    const oldBody = card.closest(".review-group-body");
    if (oldBody !== targetBody) {
      const savedOldTop = oldBody ? oldBody.scrollTop : 0;
      const savedTargetTop = targetBody.scrollTop;
      const savedWinY = window.scrollY;
      targetBody.appendChild(card);
      if (oldBody) oldBody.scrollTop = savedOldTop;
      targetBody.scrollTop = savedTargetTop;
      window.scrollTo(0, savedWinY);
    }
    updateGroupBadges();
    return;
  }

  // Single-category filter tab: if item no longer matches the active filter, remove card in place
  const matches =
    (state.filter === "excluded" && !updated.include) ||
    (state.filter !== "excluded" && updated.include && updated.rule === state.filter);
  if (!matches) {
    const savedWinY = window.scrollY;
    card.remove();
    const grid = box.querySelector(".sticker-grid");
    if (grid && !grid.querySelector(".st-card")) {
      box.innerHTML = `<div class="empty-state">Bu grupta sticker yok.</div>`;
    }
    window.scrollTo(0, savedWinY);
  }
}

function bindSplitCardEvents(container) {
  container.querySelectorAll("[data-toggle-inc]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = el.dataset.toggleInc;
      const raw = state.splitItems.find((x) => x.id === id);
      if (!raw) return;
      const cur = effectiveSplit(raw);
      state.splitOverrides[id] = { include: !cur.include, rule: cur.rule };
      const card = el.closest(".st-card");
      if (card) applySplitCardChangeInPlace(card, effectiveSplit(raw));
      else renderSplitItems();
    });
  });

  container.querySelectorAll("[data-rule-select]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const id = sel.dataset.ruleSelect;
      const raw = state.splitItems.find((x) => x.id === id);
      if (!raw) return;
      state.splitOverrides[id] = { include: true, rule: sel.value };
      const card = sel.closest(".st-card");
      if (card) applySplitCardChangeInPlace(card, effectiveSplit(raw));
      else renderSplitItems();
    });
  });
}

function renderSplitItems() {
  updateSplitCounts();
  const box = $("sticker-review-container");

  // Save current scroll positions of window and every category box BEFORE updating DOM
  const savedWinY = window.scrollY;
  const savedScrolls = {};
  ["unique-group", "rect-group", "sheet-group", "excluded-group"].forEach((cls) => {
    const el = box.querySelector(`.${cls} .review-group-body`);
    if (el) savedScrolls[cls] = el.scrollTop;
  });

  if (!state.splitItems.length) {
    box.innerHTML = `<div class="empty-state">Yukarıdan çoklu sayfaları seçip "Seçime Göre Ayır →" düğmesine basın.</div>`;
    return;
  }

  const all = state.splitItems.map(effectiveSplit);
  const uniques = all.filter((s) => s.include && s.rule === "unique");
  const rects = all.filter((s) => s.include && s.rule === "rect");
  const sheets = all.filter((s) => s.include && s.rule === "sheet");
  const excluded = all.filter((s) => !s.include);

  if (state.filter === "split") {
    let html = `
      <div class="review-split">
        <div class="review-group unique-group">
          <div class="review-group-head">
            <div>
              <div class="review-group-title"><span class="dot unique"></span> Unique (Özel Şekilli) <span class="badge">${uniques.length}</span></div>
              <div class="review-group-sub">Adım 3'te arka planı temizlenir</div>
            </div>
          </div>
          <div class="review-group-body">
            ${uniques.length ? uniques.map(stickerCardHtml).join("") : `<div class="empty-state compact">Unique sticker yok.</div>`}
          </div>
        </div>

        <div class="review-group rect-group">
          <div class="review-group-head">
            <div>
              <div class="review-group-title"><span class="dot rect"></span> Dörtgen (Kare / Dikdörtgen) <span class="badge">${rects.length}</span></div>
              <div class="review-group-sub">Adım 3'te içi korunur</div>
            </div>
          </div>
          <div class="review-group-body">
            ${rects.length ? rects.map(stickerCardHtml).join("") : `<div class="empty-state compact">Dörtgen sticker yok.</div>`}
          </div>
        </div>
      </div>
    `;
    if (sheets.length) {
      html += `
        <div class="review-group sheet-group">
          <div class="review-group-head">
            <div>
              <div class="review-group-title"><span class="dot sheet"></span> Tam Sayfa (Ayıklanmayan) <span class="badge">${sheets.length}</span></div>
              <div class="review-group-sub">Bütün olarak korunur · Adım 4'te ayrı cm boyutu verilir</div>
            </div>
          </div>
          <div class="review-group-body">
            ${sheets.map(stickerCardHtml).join("")}
          </div>
        </div>
      `;
    }
    if (excluded.length) {
      html += `
        <div class="review-group excluded-group">
          <div class="review-group-head">
            <div class="review-group-title">Hariç Tutulanlar <span class="badge">${excluded.length}</span></div>
            <div class="review-group-sub">Geri eklemek için görsele tıklayın</div>
          </div>
          <div class="review-group-body">
            ${excluded.map(stickerCardHtml).join("")}
          </div>
        </div>
      `;
    }
    box.innerHTML = html;
    bindSplitCardEvents(box);
    // Restore exact scroll positions synchronously and after layout frame
    const restoreScrolls = () => {
      Object.entries(savedScrolls).forEach(([cls, top]) => {
        const el = box.querySelector(`.${cls} .review-group-body`);
        if (el) el.scrollTop = top;
      });
      window.scrollTo(0, savedWinY);
    };
    restoreScrolls();
    requestAnimationFrame(restoreScrolls);
    return;
  }

  const list =
    state.filter === "unique" ? uniques :
    state.filter === "rect" ? rects :
    state.filter === "sheet" ? sheets : excluded;
  if (!list.length) {
    box.innerHTML = `<div class="empty-state">Bu grupta sticker yok.</div>`;
    return;
  }
  box.innerHTML = `<div class="sticker-grid">${list.map(stickerCardHtml).join("")}</div>`;
  bindSplitCardEvents(box);
  window.scrollTo(0, savedWinY);
  requestAnimationFrame(() => window.scrollTo(0, savedWinY));
}

function effectiveCleaned(st) {
  const ov = state.cleanOverrides[st.id] || {};
  return {
    ...st,
    include: ov.include !== undefined ? ov.include : st.include,
    rule: ov.rule || st.rule,
  };
}

function updateCleanedCounts() {
  const incCount = state.cleanedStickers.map(effectiveCleaned).filter((s) => s.include).length;
  $("cleaned-count-badge").textContent = incCount;
  $("pill-count-3").textContent = incCount;
  $("btn-go-step-4").disabled = incCount === 0;
}

function renderCleaned() {
  const grid = $("cleaned-grid");
  const all = state.cleanedStickers.map(effectiveCleaned);
  updateCleanedCounts();

  if (!all.length) {
    grid.innerHTML = `<div class="empty-state">Arka planları temizlemek için "Arka Planları Temizle" düğmesine basın.</div>`;
    return;
  }

  const t = Date.now();
  grid.innerHTML = all.map((s) => `
    <div class="st-card rule-${s.rule} ${s.include ? "" : "excluded"}" data-id="${s.id}">
      <div class="st-img-wrap checker" data-clean-inc="${s.id}" title="${s.include ? "Hariç tutmak için tıklayın" : "Tekrar dahil etmek için tıklayın"}">
        <span class="st-check">${s.include ? "✓" : ""}</span>
        <img src="${s.url}?t=${t}" alt="${escapeHtml(s.source)}" loading="lazy" />
      </div>
      <div class="st-foot">
        <span class="rule-btn ${s.rule}" style="cursor:default">${s.rule === "rect" ? "Dörtgen" : s.rule === "sheet" ? "Tam Sayfa" : "Unique"}</span>
        <button type="button" class="tune-trigger ${s.tuned ? "tuned" : ""}" data-tune-id="${s.id}" title="Kenar ve arka plan ince ayarı">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/>
            <line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/>
            <line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/>
            <line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>
          </svg>
          Ayar
        </button>
      </div>
    </div>
  `).join("");

  grid.querySelectorAll("[data-clean-inc]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = el.dataset.cleanInc;
      const cur = effectiveCleaned(state.cleanedStickers.find((x) => x.id === id));
      const nextInc = !cur.include;
      state.cleanOverrides[id] = { include: nextInc, rule: cur.rule };
      // Update in-place — zero flicker, zero scroll jump!
      const card = el.closest(".st-card");
      if (card) {
        card.classList.toggle("excluded", !nextInc);
        const chk = card.querySelector(".st-check");
        if (chk) chk.textContent = nextInc ? "✓" : "";
      }
      updateCleanedCounts();
    });
  });

  grid.querySelectorAll("[data-tune-id]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openTuneModal(btn.dataset.tuneId);
    });
  });
}

function readTuneFormValues() {
  return {
    bg_tolerance: parseFloat($("tune-tol").value) || 20,
    edge_adjust: parseInt($("tune-edge").value, 10) || 0,
    min_speck_pct: parseFloat($("tune-speck").value) || 0,
    crop_expand: parseFloat($("tune-crop").value) || 0,
    fill_holes: $("tune-fill-holes").checked,
    raw_mode: $("tune-raw-mode").checked,
  };
}

function updateTuneSliderLabels() {
  const v = readTuneFormValues();
  $("tune-tol-val").textContent = `${Math.round(v.bg_tolerance)}`;
  $("tune-edge-val").textContent = `${v.edge_adjust > 0 ? "+" : ""}${v.edge_adjust} px`;
  $("tune-speck-val").textContent = `${Math.round(v.min_speck_pct)}%`;
  $("tune-crop-val").textContent = `${Math.round(v.crop_expand)}%`;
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
  const st = state.cleanedStickers.find((x) => x.id === id);
  if (!st) return;
  tuneState.id = id;
  tuneState.showRaw = false;
  tuneState.previewUrl = `${st.url}?t=${Date.now()}`;
  tuneState.rawUrl = "";

  const saved = state.tuneOverrides[id] || st.tune || {};
  const globalTol = parseFloat($("opt-bg-tol").value) || 20;
  $("tune-tol").value = saved.bg_tolerance !== undefined ? saved.bg_tolerance : globalTol;
  $("tune-edge").value = saved.edge_adjust !== undefined ? saved.edge_adjust : 0;
  $("tune-speck").value = saved.min_speck_pct !== undefined ? saved.min_speck_pct : 20;
  $("tune-crop").value = saved.crop_expand !== undefined ? saved.crop_expand : 0;
  $("tune-fill-holes").checked = saved.fill_holes !== undefined ? saved.fill_holes : true;
  $("tune-raw-mode").checked = saved.raw_mode !== undefined ? saved.raw_mode : false;

  $("tune-crop-wrap").classList.toggle("hidden", !st.has_src_box);
  $("tune-modal-title").textContent = `İnce Ayar · ${st.source}`;
  $("tune-dims").textContent = `${st.w}×${st.h}`;
  $("tune-compare-btn").textContent = "Orijinali Gör";
  $("tune-img").src = tuneState.previewUrl;
  $("tune-stage").className = `tune-stage ${$("tune-checker").checked ? "checker" : ""}`;
  updateTuneSliderLabels();
  $("tune-modal").classList.remove("hidden");

  // Load initial interactive preview + original reference image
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
    if (reset) {
      delete state.tuneOverrides[id];
    } else {
      state.tuneOverrides[id] = data.tune;
    }
    const item = state.cleanedStickers.find((x) => x.id === id);
    if (item) {
      item.w = data.w;
      item.h = data.h;
      item.tuned = data.tuned;
      item.tune = data.tune;
    }
    // Update the card thumbnail IN-PLACE (zero scroll jump!)
    const card = $("cleaned-grid").querySelector(`.st-card[data-id="${CSS.escape(id)}"]`);
    if (card) {
      const img = card.querySelector("img");
      if (img) img.src = `${data.url}?t=${Date.now()}`;
      const btn = card.querySelector("[data-tune-id]");
      if (btn) btn.classList.toggle("tuned", !!data.tuned);
    }
    closeTuneModal();
    showStatus(reset ? "Sticker varsayılan kesime sıfırlandı." : "Sticker ince ayarı kaydedildi.", "success");
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    $("tune-loading").classList.add("hidden");
    $("tune-save").disabled = false;
  }
}

function renderPages() {
  const grid = $("pages-grid");
  const checker = $("opt-checker").checked;
  $("pill-count-4").textContent = state.pages.length;

  if (!state.pages.length) {
    grid.innerHTML = `<div class="empty-state">Soldaki ölçüleri kontrol edip "Sayfaları Oluştur" düğmesine basın.</div>`;
    $("export-actions").classList.add("hidden");
    return;
  }

  $("export-actions").classList.remove("hidden");
  grid.innerHTML = state.pages.map((p) => `
    <div class="page-card">
      <div class="page-img-wrap ${checker ? "checker" : ""}" data-zoom="${p.name}">
        <img src="${p.url}?t=${Date.now()}" alt="${p.name}" />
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

async function uploadFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f.type.startsWith("image/"));
  if (!files.length) return;
  showBusy(`${files.length} görsel yükleniyor…`);
  try {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    const res = await fetch(`/api/upload/${state.sessionId}`, { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Yükleme hatası");
    state.sources = data.sources;
    renderSources();
    showStatus(data.message, "success");
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

async function runSplit() {
  showBusy("Seçilen çoklu sayfalar ayrılıyor ve 3 kategoriye sınıflandırılıyor…");
  try {
    const sheetSources = state.detectedSheets
      .filter((s) => !state.extractSheetSet.has(s.name))
      .map((s) => s.name);
    const data = await apiJson("/api/split", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        split_multi: true,
        min_area: parseInt($("opt-min-area").value, 10) || 1200,
        sheet_sources: sheetSources,
      }),
    });
    state.splitItems = data.items;
    state.splitOverrides = {};
    state.cleanedStickers = [];
    state.cleanOverrides = {};
    state.tuneOverrides = {};
    state.pages = [];
    renderSplitItems();
    renderCleaned();
    renderPages();

    const sbox = $("suspect-box");
    if (data.suspect_sources && data.suspect_sources.length) {
      const names = data.suspect_sources.map((x) => escapeHtml(x.source)).join(", ");
      sbox.innerHTML = `<strong>Kontrol önerilen (${data.suspect_sources.length}):</strong> ${names}`;
      sbox.classList.remove("hidden");
    } else {
      sbox.classList.add("hidden");
    }
    showStatus(
      `${data.source_count} görselden ${data.items.length} öğe hazırlandı (Unique: ${data.unique_count}, Dörtgen: ${data.rect_count}, Tam Sayfa: ${data.sheet_count || 0}). Kontrol edip onaylayın.`,
      "success"
    );
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

async function runClean() {
  showBusy("Onaylanan sınıflandırmaya göre arka planlar temizleniyor…");
  try {
    const data = await apiJson("/api/clean", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        overrides: state.splitOverrides,
        tune_overrides: state.tuneOverrides,
        remove_bg: $("opt-remove-bg").checked,
        preserve_alpha: $("opt-preserve-alpha").checked,
        bg_tolerance: parseFloat($("opt-bg-tol").value) || 20,
      }),
    });
    state.cleanedStickers = data.stickers;
    state.cleanOverrides = {};
    state.pages = [];
    renderCleaned();
    renderPages();
    showStatus(
      `${data.stickers.length} stickerın arka planı temizlendi (Unique: ${data.unique_count}, Dörtgen: ${data.rect_count}).`,
      "success"
    );
  } catch (err) {
    showStatus(err.message, "error");
  } finally {
    hideBusy();
  }
}

async function runLayout() {
  showBusy("Stickerlar cm ölçeğinde sayfalara yerleştiriliyor…");
  try {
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
        overrides: state.cleanOverrides,
      }),
    });
    state.pages = data.pages;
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
    const onChange = () => {
      if (!document.documentElement.dataset.theme) {
        updateThemeButtonA11y();
      }
    };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
  }
}

async function init() {
  initThemeSwitcher();
  try {
    const sess = await apiJson("/api/session", { method: "POST" });
    state.sessionId = sess.session_id;
  } catch (err) {
    showStatus(`Başlatma hatası: ${err.message}`, "error");
  }

  // Step navigation
  document.querySelectorAll(".step-pill").forEach((b) => {
    b.addEventListener("click", () => gotoStep(Number(b.dataset.step)));
  });
  document.querySelectorAll("[data-goto]").forEach((b) => {
    b.addEventListener("click", () => gotoStep(Number(b.dataset.goto)));
  });
  $("status-close").addEventListener("click", () => $("status-bar").classList.add("hidden"));

  // Step 1 actions
  $("btn-fetch-pinterest").addEventListener("click", async () => {
    const url = $("pinterest-url").value.trim();
    if (!url) return showStatus("Lütfen bir Pinterest pano bağlantısı girin.", "error");
    showBusy("Panodaki bütün pinler yüksek çözünürlükle indiriliyor…");
    try {
      const data = await apiJson("/api/fetch-pinterest", {
        method: "POST",
        body: JSON.stringify({
          session_id: state.sessionId,
          url,
          replace: $("fetch-replace").checked,
        }),
      });
      state.sources = data.sources;
      renderSources();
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
    state.detectedSheets = [];
    state.extractSheetSet.clear();
    state.splitItems = [];
    state.splitOverrides = {};
    state.cleanedStickers = [];
    state.cleanOverrides = {};
    state.tuneOverrides = {};
    state.pages = [];
    renderSources();
    renderDetectedSheets();
    renderSplitItems();
    renderCleaned();
    renderPages();
  });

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

  $("btn-go-step-2").addEventListener("click", async () => {
    gotoStep(2);
    if (!state.detectedSheets.length && !state.splitItems.length) {
      await runDetectSheets();
    }
  });

  // Step 2 actions (2A: Select multi-sheets, 2B: Review 3 categories)
  $("btn-rescan-sheets").addEventListener("click", runDetectSheets);
  $("btn-sheets-all-extract").addEventListener("click", () => {
    state.extractSheetSet = new Set(state.detectedSheets.map((s) => s.name));
    $("detected-sheets-grid").querySelectorAll(".ds-card").forEach((card) => {
      card.classList.remove("keep-sheet");
      const foot = card.querySelector(".ds-foot");
      if (foot) foot.textContent = "✓ Ayıkla (Parçalara Böl)";
    });
    updateDetectedSheetsHint();
  });
  $("btn-sheets-all-keep").addEventListener("click", () => {
    state.extractSheetSet.clear();
    $("detected-sheets-grid").querySelectorAll(".ds-card").forEach((card) => {
      card.classList.add("keep-sheet");
      const foot = card.querySelector(".ds-foot");
      if (foot) foot.textContent = "Tam Sayfa Kalsın";
    });
    updateDetectedSheetsHint();
  });
  $("btn-split").addEventListener("click", runSplit);
  $("btn-select-all").addEventListener("click", () => {
    state.splitItems.forEach((s) => {
      const cur = effectiveSplit(s);
      state.splitOverrides[s.id] = { include: true, rule: cur.rule };
    });
    renderSplitItems();
  });
  document.querySelectorAll(".filter-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".filter-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.filter = chip.dataset.filter;
      renderSplitItems();
    });
  });
  $("btn-go-step-3").addEventListener("click", async () => {
    gotoStep(3);
    await runClean();
  });

  // Step 3 actions (Clean backgrounds)
  $("btn-clean").addEventListener("click", runClean);
  $("btn-go-step-4").addEventListener("click", () => gotoStep(4));

  // Step 4 actions (Layout & Export)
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

  // Modal close
  $("modal-close").addEventListener("click", () => $("modal").classList.add("hidden"));
  $("modal").querySelector(".modal-backdrop").addEventListener("click", () => $("modal").classList.add("hidden"));

  // Per-sticker Fine-Tune Modal events
  document.querySelectorAll("[data-tune-close]").forEach((el) => {
    el.addEventListener("click", closeTuneModal);
  });
  ["tune-tol", "tune-edge", "tune-speck"].forEach((id) => {
    $(id).addEventListener("input", () => scheduleTunePreview(false));
  });
  $("tune-crop").addEventListener("input", () => scheduleTunePreview(true));
  ["tune-fill-holes", "tune-raw-mode"].forEach((id) => {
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
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("tune-modal").classList.contains("hidden")) closeTuneModal();
      if (!$("modal").classList.contains("hidden")) $("modal").classList.add("hidden");
    }
  });
}

init();
