/**
 * Main Application Controller
 * Coordinates provider/model discovery, document loading, SSE Korean translation streaming,
 * dual-mode view switching without re-translating, hover tooltips, and toast notifications.
 */

import { initLibrary } from "/js/library.js";
import { createOverlayViewer } from "/js/viewer_overlay.js";
import { createSideBySideViewer } from "/js/viewer_sidebyside.js";

const PREFS_KEY = "pdf2html_ui_prefs_v1";

function loadPrefs() {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function savePrefs(prefs) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // ignore storage quota errors
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const prefs = loadPrefs();

  // DOM References
  const appShell = document.getElementById("app-shell");
  const btnToggleSidebar = document.getElementById("btn-toggle-sidebar");
  const activeDocBadge = document.getElementById("active-doc-badge");
  const activeDocTitle = document.getElementById("active-doc-title");
  const linkOpenSource = document.getElementById("link-open-source");

  const tabSideBySide = document.getElementById("tab-sidebyside");
  const tabOverlay = document.getElementById("tab-overlay");

  const providerSelect = document.getElementById("provider-select");
  const modelSelect = document.getElementById("model-select");
  const providerStatusDot = document.getElementById("provider-status-dot");

  const btnTranslate = document.getElementById("btn-translate");
  const btnRetranslate = document.getElementById("btn-retranslate");
  const btnCancelTranslate = document.getElementById("btn-cancel-translate");
  const chkAutoTranslate = document.getElementById("chk-auto-translate");

  const pageNav = document.getElementById("page-nav");
  const btnPrevPage = document.getElementById("btn-prev-page");
  const btnNextPage = document.getElementById("btn-next-page");
  const inputPageNum = document.getElementById("input-page-num");
  const pageTotalCount = document.getElementById("page-total-count");

  const zoomControls = document.getElementById("zoom-controls");
  const btnZoomOut = document.getElementById("btn-zoom-out");
  const btnZoomIn = document.getElementById("btn-zoom-in");
  const btnZoomFit = document.getElementById("btn-zoom-fit");
  const zoomLabel = document.getElementById("zoom-label");

  const btnFontDec = document.getElementById("btn-font-dec");
  const btnFontInc = document.getElementById("btn-font-inc");

  const syncScrollWrap = document.getElementById("sync-scroll-wrap");
  const chkSyncScroll = document.getElementById("chk-sync-scroll");
  const chkHoverOriginal = document.getElementById("chk-hover-original");

  const btnExportHtml = document.getElementById("btn-export-html");
  const btnPrint = document.getElementById("btn-print");

  const progressBarWrap = document.getElementById("progress-bar-wrap");
  const progressLabel = document.getElementById("progress-label");
  const progressFill = document.getElementById("progress-fill");
  const contextIndicator = document.getElementById("context-indicator");
  const scannedBanner = document.getElementById("scanned-banner");

  const emptyState = document.getElementById("empty-state");
  const sideBySideViewEl = document.getElementById("sidebyside-view");
  const overlayViewEl = document.getElementById("overlay-view");

  const tooltipEl = document.getElementById("original-tooltip");
  const tooltipBodyEl = document.getElementById("original-tooltip-body");
  const toastContainer = document.getElementById("toast-container");

  // Application State
  const state = {
    providers: [],
    activeProviderId: "",
    activeModel: "",
    activeDoc: null, // ExtractedDocument
    translations: {},
    completedPages: new Set(),
    translatingPages: new Set(),
    currentPage: 1,
    viewMode: prefs.viewMode === "overlay" ? "overlay" : "sidebyside",
    zoomPct: 100,
    fontScale: typeof prefs.fontScale === "number" ? prefs.fontScale : 1.0,
    autoTranslate: prefs.autoTranslate !== undefined ? Boolean(prefs.autoTranslate) : true,
    syncScroll: prefs.syncScroll !== undefined ? Boolean(prefs.syncScroll) : true,
    showOriginalOnHover:
      prefs.showOriginalOnHover !== undefined ? Boolean(prefs.showOriginalOnHover) : true,
    eventSource: null,
    isStreaming: false,
    dirtyViews: {
      sidebyside: true,
      overlay: true,
    },
  };

  // Apply persisted checkbox & typography preferences
  chkAutoTranslate.checked = state.autoTranslate;
  chkSyncScroll.checked = state.syncScroll;
  chkHoverOriginal.checked = state.showOriginalOnHover;
  document.documentElement.style.setProperty(
    "--kr-font-scale",
    String(state.fontScale)
  );

  function persistCurrentPrefs() {
    savePrefs({
      viewMode: state.viewMode,
      fontScale: state.fontScale,
      autoTranslate: state.autoTranslate,
      syncScroll: state.syncScroll,
      showOriginalOnHover: state.showOriginalOnHover,
    });
  }

  // Toast Notifications
  function showToast(message, type = "info", durationMs = 3800) {
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    toastContainer.appendChild(toast);
    window.setTimeout(() => {
      toast.remove();
    }, durationMs);
  }

  // Floating Hover Tooltip
  function showOriginalTooltip(event, originalText) {
    if (!state.showOriginalOnHover || !originalText || !originalText.trim()) return;
    tooltipBodyEl.textContent = originalText;
    tooltipEl.classList.remove("hidden");

    const margin = 14;
    const rect = tooltipEl.getBoundingClientRect();
    let left = event.clientX + margin;
    let top = event.clientY + margin;

    if (left + rect.width > window.innerWidth - 10) {
      left = Math.max(10, event.clientX - rect.width - margin);
    }
    if (top + rect.height > window.innerHeight - 10) {
      top = Math.max(10, event.clientY - rect.height - margin);
    }

    tooltipEl.style.left = `${left}px`;
    tooltipEl.style.top = `${top}px`;
  }

  function hideOriginalTooltip() {
    tooltipEl.classList.add("hidden");
  }

  // Initialize Dual-Mode Viewers
  const sbsViewer = createSideBySideViewer({
    onPageVisible: handlePageVisible,
    onShowTooltip: showOriginalTooltip,
    onHideTooltip: hideOriginalTooltip,
  });
  sbsViewer.setSyncScroll(state.syncScroll);

  const overlayViewer = createOverlayViewer({
    onPageVisible: handlePageVisible,
    onShowTooltip: showOriginalTooltip,
    onHideTooltip: hideOriginalTooltip,
  });

  function handlePageVisible(pageNum) {
    if (!state.activeDoc) return;
    state.currentPage = pageNum;
    inputPageNum.value = String(pageNum);
  }

  // Initialize Sidebar Library
  const library = initLibrary({
    onSelectDocument: (docId) => openDocument(docId),
    onDocumentUploaded: (meta) => openDocument(meta.doc_id),
    onDocumentDeleted: (deletedId) => {
      if (state.activeDoc?.metadata?.doc_id === deletedId) {
        clearActiveDocument();
      }
    },
    onNotify: (msg, type) => showToast(msg, type),
  });

  // Provider & Model Helpers
  function getActiveProviderObj() {
    return state.providers.find((p) => p.provider_id === state.activeProviderId) || null;
  }

  function updateProviderStatusIndicator() {
    const p = getActiveProviderObj();
    if (!p) {
      providerStatusDot.className = "status-dot";
      providerStatusDot.title = "";
      return;
    }
    providerStatusDot.className = `status-dot ${p.available ? "online" : "offline"}`;
    providerStatusDot.title = p.status_message;
  }

  function populateModelSelect() {
    const p = getActiveProviderObj();
    modelSelect.textContent = "";
    if (!p) return;

    const models = Array.isArray(p.models) && p.models.length > 0
      ? p.models
      : [p.default_model || "default"];

    for (const m of models) {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = m;
      modelSelect.appendChild(opt);
    }

    const desired =
      p.default_model && models.includes(p.default_model)
        ? p.default_model
        : models[0];
    modelSelect.value = desired;
    state.activeModel = desired;
  }

  async function loadProviders() {
    try {
      const resp = await fetch("/api/providers");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      state.providers = data.providers || [];

      providerSelect.textContent = "";
      for (const p of state.providers) {
        const opt = document.createElement("option");
        opt.value = p.provider_id;
        const mark = p.available ? "✓" : "✕";
        opt.textContent = `${mark} ${p.display_name}`;
        opt.title = p.status_message;
        providerSelect.appendChild(opt);
      }

      const defaultP = state.providers.find(
        (p) => p.provider_id === data.default_provider && p.available
      );
      const firstAvail = state.providers.find((p) => p.available);
      const initial = defaultP || firstAvail || state.providers[0];
      if (initial) {
        state.activeProviderId = initial.provider_id;
        providerSelect.value = initial.provider_id;
        populateModelSelect();
        updateProviderStatusIndicator();
      }
    } catch (err) {
      showToast(`번역기 목록 조회 실패: ${err.message}`, "error");
    }
  }

  // Context Pill & Progress Bar
  function updateContextIndicator(ctx) {
    if (!ctx) {
      contextIndicator.classList.add("hidden");
      contextIndicator.textContent = "";
      return;
    }
    const termCount = ctx.glossary ? Object.keys(ctx.glossary).length : 0;
    const hasSummary = Boolean(ctx.summary && ctx.summary.trim());
    if (!hasSummary && termCount === 0) {
      contextIndicator.classList.add("hidden");
      return;
    }
    contextIndicator.textContent = `문맥 활성 · 용어 ${termCount}개`;
    contextIndicator.title = ctx.summary || "Per-file rolling translation context active";
    contextIndicator.classList.remove("hidden");
  }

  function updateProgressUI(statusText = null) {
    if (!state.activeDoc) {
      progressBarWrap.classList.add("hidden");
      return;
    }
    const total = state.activeDoc.metadata.page_count || 0;
    const completed = state.completedPages.size;
    const pct = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;

    progressBarWrap.classList.remove("hidden");
    progressFill.style.width = `${pct}%`;

    const unit = state.activeDoc.metadata.doc_type === "pdf" ? "페이지" : "섹션";
    if (statusText) {
      progressLabel.textContent = statusText;
    } else if (state.isStreaming) {
      progressLabel.textContent = `한국어 번역 중... (${completed} / ${total} ${unit}, ${pct}%)`;
    } else if (completed >= total && total > 0) {
      progressLabel.textContent = `번역 완료 (${completed} / ${total} ${unit})`;
    } else {
      progressLabel.textContent = `번역 대기 (${completed} / ${total} ${unit} 캐시됨)`;
    }
  }

  function updateToolbarButtons() {
    const hasDoc = Boolean(state.activeDoc);
    btnTranslate.disabled = !hasDoc || state.isStreaming;
    btnRetranslate.disabled = !hasDoc || state.isStreaming;
    btnExportHtml.disabled = !hasDoc;
    btnPrint.disabled = !hasDoc;
    btnCancelTranslate.classList.toggle("hidden", !state.isStreaming);
  }

  // View Mode Switching (zero re-translation!)
  function applyViewModeUI() {
    const isSbs = state.viewMode === "sidebyside";
    tabSideBySide.classList.toggle("active", isSbs);
    tabSideBySide.setAttribute("aria-selected", String(isSbs));
    tabOverlay.classList.toggle("active", !isSbs);
    tabOverlay.setAttribute("aria-selected", String(!isSbs));

    syncScrollWrap.classList.toggle("hidden", !isSbs);

    if (!state.activeDoc) {
      emptyState.classList.remove("hidden");
      sideBySideViewEl.classList.add("hidden");
      overlayViewEl.classList.add("hidden");
      return;
    }

    emptyState.classList.add("hidden");
    sideBySideViewEl.classList.toggle("hidden", !isSbs);
    overlayViewEl.classList.toggle("hidden", isSbs);

    const viewerState = {
      translations: state.translations,
      completedPages: state.completedPages,
      translatingPages: state.translatingPages,
    };

    if (isSbs && state.dirtyViews.sidebyside) {
      sbsViewer.render(state.activeDoc, viewerState);
      state.dirtyViews.sidebyside = false;
    } else if (!isSbs && state.dirtyViews.overlay) {
      overlayViewer.render(state.activeDoc, viewerState);
      state.dirtyViews.overlay = false;
    }
  }

  function notifyActiveViewerPageUpdate(pageNum) {
    const viewerState = {
      translations: state.translations,
      completedPages: state.completedPages,
      translatingPages: state.translatingPages,
    };

    if (state.viewMode === "sidebyside") {
      sbsViewer.updatePage(pageNum, viewerState);
      state.dirtyViews.overlay = true;
    } else {
      overlayViewer.updatePage(pageNum, viewerState);
      state.dirtyViews.sidebyside = true;
    }
  }

  // SSE Stream Lifecycle
  function closeEventSource() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    const pending = Array.from(state.translatingPages);
    state.translatingPages.clear();
    state.isStreaming = false;
    for (const p of pending) {
      notifyActiveViewerPageUpdate(p);
    }
    updateToolbarButtons();
  }

  async function fetchCachedTranslationsForActiveDoc() {
    if (!state.activeDoc) return null;
    const docId = state.activeDoc.metadata.doc_id;
    const params = new URLSearchParams({
      provider: state.activeProviderId,
      model: state.activeModel,
    });
    const resp = await fetch(
      `/api/documents/${encodeURIComponent(docId)}/translations?${params.toString()}`
    );
    if (!resp.ok) return null;
    return resp.json();
  }

  function startTranslationStream({ startPage = 1 } = {}) {
    if (!state.activeDoc) return;
    const providerObj = getActiveProviderObj();
    if (providerObj && !providerObj.available) {
      showToast(
        `${providerObj.display_name} 사용 불가: ${providerObj.status_message}`,
        "warning",
        5000
      );
      return;
    }

    closeEventSource();

    const docId = state.activeDoc.metadata.doc_id;
    const params = new URLSearchParams({
      provider: state.activeProviderId,
      model: state.activeModel,
      start_page: String(Math.max(1, startPage)),
    });
    const url = `/api/documents/${encodeURIComponent(docId)}/translate/stream?${params.toString()}`;

    state.isStreaming = true;
    updateToolbarButtons();
    updateProgressUI("번역 스트림 연결 중...");

    const es = new EventSource(url);
    state.eventSource = es;

    es.addEventListener("progress", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.page_num) {
          state.translatingPages.add(data.page_num);
          notifyActiveViewerPageUpdate(data.page_num);
        }
        const unit = state.activeDoc?.metadata?.doc_type === "pdf" ? "페이지" : "섹션";
        updateProgressUI(
          `${data.page_num}번 ${unit} 번역 중... (${data.completed_count} / ${data.total_pages})`
        );
      } catch {
        // ignore malformed event
      }
    });

    es.addEventListener("page_translated", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.translations && typeof data.translations === "object") {
          Object.assign(state.translations, data.translations);
        }
        if (data.page_num) {
          state.translatingPages.delete(data.page_num);
          state.completedPages.add(data.page_num);
          notifyActiveViewerPageUpdate(data.page_num);
        }
        updateProgressUI();
      } catch {
        // ignore malformed event
      }
    });

    es.addEventListener("error", (ev) => {
      // Custom SSE `event: error` carries ev.data; native transport drop has no ev.data
      if (typeof ev.data === "string" && ev.data.trim()) {
        try {
          const data = JSON.parse(ev.data);
          if (data.page_num) {
            state.translatingPages.delete(data.page_num);
            notifyActiveViewerPageUpdate(data.page_num);
          }
          showToast(`번역 오류: ${data.message}`, "error", 5500);
          if (data.fatal) {
            closeEventSource();
            updateProgressUI(`번역 중단됨: ${data.message}`);
          }
          return;
        } catch {
          // fall through to close on unparseable error
        }
      }

      // Prevent browser EventSource auto-reconnect loop on fatal/unexpected drop
      if (state.eventSource === es) {
        closeEventSource();
        updateProgressUI("번역 연결이 종료되었습니다.");
        showToast("번역 스트림 연결이 중단되었습니다.", "warning");
      }
    });

    es.addEventListener("complete", async (ev) => {
      try {
        const data = JSON.parse(ev.data);
        const unit = state.activeDoc?.metadata?.doc_type === "pdf" ? "페이지" : "섹션";
        closeEventSource();
        updateProgressUI(`번역 완료 (${data.completed_count} / ${data.total_pages} ${unit})`);
        showToast("한국어 번역이 완료되었습니다.", "success");

        // Refresh library badges and per-file context summary pill
        library.refresh();
        const cached = await fetchCachedTranslationsForActiveDoc();
        if (cached?.context) {
          updateContextIndicator(cached.context);
        }
      } catch {
        closeEventSource();
      }
    });
  }

  function clearActiveDocument() {
    closeEventSource();
    hideOriginalTooltip();
    state.activeDoc = null;
    state.translations = {};
    state.completedPages = new Set();
    state.translatingPages = new Set();
    state.dirtyViews = { sidebyside: true, overlay: true };

    activeDocBadge.classList.add("hidden");
    activeDocTitle.textContent = "문서를 선택하거나 업로드하세요";
    linkOpenSource.classList.add("hidden");
    pageNav.classList.add("hidden");
    scannedBanner.classList.add("hidden");
    progressBarWrap.classList.add("hidden");
    updateContextIndicator(null);
    updateToolbarButtons();
    applyViewModeUI();
  }

  async function loadCachedAndMaybeStream() {
    if (!state.activeDoc) return;
    closeEventSource();
    state.translations = {};
    state.completedPages = new Set();
    state.translatingPages = new Set();
    updateContextIndicator(null);

    const cached = await fetchCachedTranslationsForActiveDoc();
    if (cached) {
      state.translations = cached.translations || {};
      state.completedPages = new Set(cached.completed_pages || []);
      updateContextIndicator(cached.context || null);
    }

    state.dirtyViews = { sidebyside: true, overlay: true };
    applyViewModeUI();
    updateToolbarButtons();
    updateProgressUI();

    const total = state.activeDoc.metadata.page_count || 0;
    const providerObj = getActiveProviderObj();
    if (
      state.autoTranslate &&
      total > 0 &&
      state.completedPages.size < total &&
      (!providerObj || providerObj.available)
    ) {
      startTranslationStream({ startPage: 1 });
    }
  }

  async function openDocument(docId) {
    closeEventSource();
    hideOriginalTooltip();

    try {
      const resp = await fetch(`/api/documents/${encodeURIComponent(docId)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const extracted = await resp.json();

      state.activeDoc = extracted;
      state.currentPage = 1;
      library.setActive(docId);

      const meta = extracted.metadata;
      const isPdf = meta.doc_type === "pdf";

      activeDocBadge.textContent = isPdf ? "PDF" : "MD";
      activeDocBadge.className = `type-badge ${meta.doc_type}`;
      activeDocTitle.textContent = meta.filename;
      activeDocTitle.title = meta.filename;

      linkOpenSource.href = `/api/documents/${encodeURIComponent(docId)}/source`;
      linkOpenSource.classList.remove("hidden");

      tabOverlay.textContent = isPdf ? "Layout-Preserving" : "Clean Reader";
      zoomControls.classList.toggle("hidden", !isPdf);

      pageTotalCount.textContent = String(meta.page_count);
      inputPageNum.max = String(Math.max(1, meta.page_count));
      inputPageNum.value = "1";
      pageNav.classList.toggle("hidden", meta.page_count <= 0);

      scannedBanner.classList.toggle("hidden", !meta.has_scanned_pages);

      await loadCachedAndMaybeStream();
    } catch (err) {
      showToast(`문서를 불러올 수 없습니다: ${err.message}`, "error");
    }
  }

  // Toolbar Event Listeners
  btnToggleSidebar.addEventListener("click", () => {
    appShell.classList.toggle("sidebar-collapsed");
  });

  [tabSideBySide, tabOverlay].forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      const mode = tabBtn.dataset.mode;
      if (mode && mode !== state.viewMode) {
        state.viewMode = mode;
        persistCurrentPrefs();
        hideOriginalTooltip();
        applyViewModeUI();
      }
    });
  });

  providerSelect.addEventListener("change", async () => {
    state.activeProviderId = providerSelect.value;
    populateModelSelect();
    updateProviderStatusIndicator();
    if (state.activeDoc) {
      await loadCachedAndMaybeStream();
    }
  });

  modelSelect.addEventListener("change", async () => {
    state.activeModel = modelSelect.value;
    if (state.activeDoc) {
      await loadCachedAndMaybeStream();
    }
  });

  btnTranslate.addEventListener("click", () => {
    startTranslationStream({ startPage: state.currentPage || 1 });
  });

  btnRetranslate.addEventListener("click", async () => {
    if (!state.activeDoc) return;
    closeEventSource();

    const docId = state.activeDoc.metadata.doc_id;
    const params = new URLSearchParams({
      provider: state.activeProviderId,
      model: state.activeModel,
    });
    try {
      const resp = await fetch(
        `/api/documents/${encodeURIComponent(docId)}/translations?${params.toString()}`,
        { method: "DELETE" }
      );
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    } catch (err) {
      showToast(`번역 캐시 삭제 실패: ${err.message}`, "error");
      return;
    }

    state.translations = {};
    state.completedPages = new Set();
    state.translatingPages = new Set();
    updateContextIndicator(null);
    state.dirtyViews = { sidebyside: true, overlay: true };
    applyViewModeUI();
    library.refresh();
    startTranslationStream({ startPage: state.currentPage || 1 });
  });

  btnCancelTranslate.addEventListener("click", () => {
    closeEventSource();
    updateProgressUI("사용자에 의해 번역이 취소되었습니다.");
    showToast("번역을 취소했습니다.", "info");
  });

  chkAutoTranslate.addEventListener("change", () => {
    state.autoTranslate = chkAutoTranslate.checked;
    persistCurrentPrefs();
  });

  chkSyncScroll.addEventListener("change", () => {
    state.syncScroll = chkSyncScroll.checked;
    sbsViewer.setSyncScroll(state.syncScroll);
    persistCurrentPrefs();
  });

  chkHoverOriginal.addEventListener("change", () => {
    state.showOriginalOnHover = chkHoverOriginal.checked;
    if (!state.showOriginalOnHover) hideOriginalTooltip();
    persistCurrentPrefs();
  });

  // Page Navigation
  function jumpToPage(pageNum) {
    if (!state.activeDoc) return;
    const total = state.activeDoc.metadata.page_count;
    const clamped = Math.max(1, Math.min(total, pageNum));
    state.currentPage = clamped;
    inputPageNum.value = String(clamped);
    if (state.viewMode === "sidebyside") {
      sbsViewer.scrollToPage(clamped);
    } else {
      overlayViewer.scrollToPage(clamped);
    }
  }

  btnPrevPage.addEventListener("click", () => jumpToPage(state.currentPage - 1));
  btnNextPage.addEventListener("click", () => jumpToPage(state.currentPage + 1));
  inputPageNum.addEventListener("change", () => {
    const val = Number.parseInt(inputPageNum.value, 10);
    if (Number.isFinite(val)) jumpToPage(val);
  });

  // Zoom Controls
  function applyZoom(pct) {
    state.zoomPct = Math.max(60, Math.min(200, pct));
    zoomLabel.textContent = `${state.zoomPct}%`;
    sbsViewer.setZoom(state.zoomPct);
    overlayViewer.setZoom(state.zoomPct);
  }

  btnZoomOut.addEventListener("click", () => applyZoom(state.zoomPct - 15));
  btnZoomIn.addEventListener("click", () => applyZoom(state.zoomPct + 15));
  btnZoomFit.addEventListener("click", () => {
    if (state.viewMode === "overlay") {
      const fitted = overlayViewer.fitWidth();
      state.zoomPct = fitted;
      zoomLabel.textContent = `${fitted}%`;
      sbsViewer.setZoom(fitted);
    } else {
      applyZoom(100);
    }
  });

  // Font Scale Controls
  function applyFontScale(nextScale) {
    state.fontScale = Math.max(0.8, Math.min(1.5, Number(nextScale.toFixed(2))));
    document.documentElement.style.setProperty(
      "--kr-font-scale",
      String(state.fontScale)
    );
    persistCurrentPrefs();
  }

  btnFontDec.addEventListener("click", () => applyFontScale(state.fontScale - 0.1));
  btnFontInc.addEventListener("click", () => applyFontScale(state.fontScale + 0.1));

  // Export HTML & Print
  btnExportHtml.addEventListener("click", () => {
    if (!state.activeDoc) return;
    const docId = state.activeDoc.metadata.doc_id;
    const params = new URLSearchParams({
      provider: state.activeProviderId,
      model: state.activeModel,
    });
    window.location.href = `/api/documents/${encodeURIComponent(docId)}/export/html?${params.toString()}`;
  });

  btnPrint.addEventListener("click", () => {
    if (!state.activeDoc) return;
    window.print();
  });

  // Initial Boot
  (async () => {
    applyViewModeUI();
    await loadProviders();
    const docs = await library.refresh();
    if (docs.length > 0 && !state.activeDoc) {
      // Leave welcome state clean unless user clicks a document, or user can select immediately
    }
  })();
});
