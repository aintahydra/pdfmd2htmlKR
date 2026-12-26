/**
 * Mode 2: Layout-Preserving PDF Overlay & Clean Reader (Markdown)
 * - PDFs: Renders clean_p{NNN}.png with absolutely positioned Korean text & TableCell overlays
 *         at normalized % bboxes, with proportional font scaling + smart Korean auto-fit.
 * - Markdown: Renders a centered, distraction-free single-column Korean article view.
 */

import {
  reconstructTableRows,
  renderBlocksIntoContainer,
} from "/js/viewer_sidebyside.js";

function autoFitBox(el, baseFontPx, maxHeightPx) {
  let fontSize = Math.max(9.5, baseFontPx);
  const floorPx = Math.max(9.0, baseFontPx * 0.72);

  el.style.fontSize = `${fontSize.toFixed(2)}px`;
  el.style.lineHeight = "1.28";

  if (!maxHeightPx || maxHeightPx <= 0) return;

  let guard = 0;
  while (el.scrollHeight > maxHeightPx * 1.1 && fontSize > floorPx && guard < 12) {
    fontSize = Math.max(floorPx, fontSize - 0.75);
    el.style.fontSize = `${fontSize.toFixed(2)}px`;
    el.style.lineHeight = "1.22";
    guard += 1;
  }
}

export function createOverlayViewer({
  onPageVisible,
  onShowTooltip,
  onHideTooltip,
}) {
  const scrollContainer = document.getElementById("overlay-view");
  const contentEl = document.getElementById("overlay-content");

  let activeDoc = null;
  let translations = {};
  let completedPages = new Set();
  let translatingPages = new Set();
  let zoomPct = 100;

  let imgObserver = null;
  let pageObserver = null;
  let resizeObserver = null;

  function disconnectObservers() {
    if (imgObserver) {
      imgObserver.disconnect();
      imgObserver = null;
    }
    if (pageObserver) {
      pageObserver.disconnect();
      pageObserver = null;
    }
    if (resizeObserver) {
      resizeObserver.disconnect();
      resizeObserver = null;
    }
  }

  function applyAutoFitForStage(stageEl, page) {
    const stageHeight = stageEl.clientHeight;
    if (!stageHeight || !page.height) return;
    const scale = stageHeight / page.height;

    for (const el of stageEl.querySelectorAll("[data-orig-font]")) {
      const origFont = Number(el.dataset.origFont) || 11;
      const basePx = origFont * scale;
      const hPct = Number(el.dataset.hPct) || 0;
      const maxH = hPct > 0 ? (hPct / 100) * stageHeight : el.clientHeight;
      autoFitBox(el, basePx, maxH);
    }
  }

  function populatePdfOverlayLayer(layerEl, page) {
    layerEl.textContent = "";

    for (const block of page.blocks) {
      if (block.kind === "image") continue;

      if (block.kind === "table") {
        const hasCellBboxes =
          Array.isArray(block.table_cells) &&
          block.table_cells.length > 0 &&
          block.table_cells.some((c) => c.bbox !== null && c.bbox !== undefined);

        if (hasCellBboxes) {
          for (const cell of block.table_cells) {
            if (!cell.bbox) continue;
            const cellText = translations[cell.id] ?? cell.text ?? "";
            if (!cellText.trim()) continue;

            const cellDiv = document.createElement("div");
            cellDiv.className = "overlay-cell-block";
            cellDiv.dataset.blockId = cell.id;
            cellDiv.dataset.origFont = String(block.style?.font_size || 10);
            cellDiv.dataset.hPct = String(cell.bbox.h_pct);
            cellDiv.style.left = `${cell.bbox.x_pct}%`;
            cellDiv.style.top = `${cell.bbox.y_pct}%`;
            cellDiv.style.width = `${cell.bbox.w_pct}%`;
            cellDiv.style.height = `${cell.bbox.h_pct}%`;
            if (cell.row === 0 && block.table_has_header) {
              cellDiv.style.fontWeight = "700";
            }
            cellDiv.textContent = cellText;

            if (cell.text && onShowTooltip) {
              cellDiv.addEventListener("mouseenter", (ev) =>
                onShowTooltip(ev, cell.text)
              );
              cellDiv.addEventListener("mousemove", (ev) =>
                onShowTooltip(ev, cell.text)
              );
              cellDiv.addEventListener("mouseleave", () =>
                onHideTooltip && onHideTooltip()
              );
            }
            layerEl.appendChild(cellDiv);
          }
        } else if (block.bbox) {
          // Opaque HTML <table> fallback when cell bboxes are unavailable
          const rows = reconstructTableRows(block, translations, true);
          if (rows.length === 0) continue;

          const wrap = document.createElement("div");
          wrap.className = "overlay-table-fallback";
          wrap.dataset.blockId = block.id;
          wrap.style.left = `${block.bbox.x_pct}%`;
          wrap.style.top = `${block.bbox.y_pct}%`;
          wrap.style.width = `${block.bbox.w_pct}%`;
          wrap.style.minHeight = `${block.bbox.h_pct}%`;

          const table = document.createElement("table");
          rows.forEach((row, rIdx) => {
            const tr = document.createElement("tr");
            row.forEach((txt) => {
              const cellTag = rIdx === 0 && block.table_has_header ? "th" : "td";
              const cellEl = document.createElement(cellTag);
              cellEl.textContent = txt;
              tr.appendChild(cellEl);
            });
            table.appendChild(tr);
          });
          wrap.appendChild(table);
          layerEl.appendChild(wrap);
        }
        continue;
      }

      if (!block.bbox) continue;

      const textVal =
        block.kind === "code"
          ? (block.text ?? "")
          : (translations[block.id] ?? block.text ?? "");
      if (!textVal.trim()) continue;

      const box = document.createElement("div");
      box.className = "overlay-text-block";
      if (block.kind === "code") {
        box.classList.add("is-code");
      }
      box.dataset.blockId = block.id;
      box.dataset.origFont = String(block.style?.font_size || 11);
      box.dataset.hPct = String(block.bbox.h_pct);

      box.style.left = `${block.bbox.x_pct}%`;
      box.style.top = `${block.bbox.y_pct}%`;
      box.style.width = `${block.bbox.w_pct}%`;
      box.style.minHeight = `${block.bbox.h_pct}%`;

      if (block.style) {
        if (block.style.is_bold || block.kind === "heading") {
          box.style.fontWeight = "700";
        }
        if (block.style.is_italic) {
          box.style.fontStyle = "italic";
        }
        if (block.style.color_hex) {
          box.style.color = block.style.color_hex;
        }
        if (block.style.align) {
          box.style.textAlign = block.style.align;
        }
      }

      box.textContent = textVal;

      if (block.text && block.kind !== "code" && onShowTooltip) {
        box.addEventListener("mouseenter", (ev) => onShowTooltip(ev, block.text));
        box.addEventListener("mousemove", (ev) => onShowTooltip(ev, block.text));
        box.addEventListener("mouseleave", () => onHideTooltip && onHideTooltip());
      }

      layerEl.appendChild(box);
    }
  }

  function loadStageImage(stage) {
    const img = stage?.querySelector("img.overlay-bg-img");
    if (img && img.dataset.src && !img.getAttribute("src")) {
      img.src = img.dataset.src;
    }
  }

  function renderPdfOverlay(doc) {
    contentEl.textContent = "";
    const targetWidth = Math.round(820 * (zoomPct / 100));

    imgObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const stage = entry.target;
          loadStageImage(stage);
          imgObserver.unobserve(stage);
        }
      },
      { root: scrollContainer, rootMargin: "450px 0px", threshold: 0 }
    );

    pageObserver = new IntersectionObserver(
      (entries) => {
        let bestPage = null;
        let bestRatio = 0;
        for (const entry of entries) {
          if (entry.isIntersecting && entry.intersectionRatio > bestRatio) {
            bestRatio = entry.intersectionRatio;
            bestPage = Number(entry.target.dataset.page);
          }
        }
        if (bestPage && onPageVisible) {
          onPageVisible(bestPage);
        }
      },
      { root: scrollContainer, threshold: [0.2, 0.5, 0.8] }
    );

    resizeObserver = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const stage = entry.target;
        const pageNum = Number(stage.dataset.page);
        const page = activeDoc?.pages.find((p) => p.page_num === pageNum);
        if (page) {
          applyAutoFitForStage(stage, page);
        }
      }
    });

    for (const page of doc.pages) {
      const card = document.createElement("article");
      card.className = "overlay-page-card";
      card.dataset.page = String(page.page_num);
      card.style.width = `${targetWidth}px`;

      const label = document.createElement("div");
      label.className = "page-card-label";

      const leftTxt = document.createElement("span");
      leftTxt.textContent = `Page ${page.page_num}`;

      const badge = document.createElement("span");
      badge.className = "page-status-badge";
      updateBadgeElement(badge, page.page_num, page.is_scanned);

      label.append(leftTxt, badge);
      card.appendChild(label);

      const shimmer = document.createElement("div");
      shimmer.className = "overlay-shimmer-bar";
      if (!translatingPages.has(page.page_num)) {
        shimmer.classList.add("hidden");
      }
      card.appendChild(shimmer);

      const stage = document.createElement("div");
      stage.className = "overlay-stage";
      stage.dataset.page = String(page.page_num);
      if (page.width > 0 && page.height > 0) {
        stage.style.aspectRatio = `${page.width} / ${page.height}`;
      } else {
        stage.style.aspectRatio = "595 / 842";
      }

      const bgImg = document.createElement("img");
      bgImg.className = "overlay-bg-img";
      bgImg.alt = `Clean background page ${page.page_num}`;
      bgImg.loading = "lazy";
      const kind = page.is_scanned ? "orig" : "clean";
      const bgUrl = `/api/documents/${encodeURIComponent(doc.metadata.doc_id)}/pages/${page.page_num}/image?kind=${kind}`;
      bgImg.dataset.src = bgUrl;
      if (page.page_num <= 3) {
        bgImg.src = bgUrl;
      } else {
        imgObserver.observe(stage);
      }
      stage.appendChild(bgImg);

      if (!page.is_scanned) {
        const layer = document.createElement("div");
        layer.className = "overlay-layer";
        populatePdfOverlayLayer(layer, page);
        stage.appendChild(layer);
      }

      card.appendChild(stage);
      contentEl.appendChild(card);
      pageObserver.observe(card);
      resizeObserver.observe(stage);

      window.requestAnimationFrame(() => applyAutoFitForStage(stage, page));
    }
  }

  function updateBadgeElement(badge, pageNum, isScanned) {
    badge.className = "page-status-badge";
    if (isScanned) {
      badge.classList.add("pending");
      badge.textContent = "스캔 페이지";
    } else if (completedPages.has(pageNum)) {
      badge.classList.add("done");
      badge.textContent = "번역 완료";
    } else if (translatingPages.has(pageNum)) {
      badge.classList.add("translating");
      badge.textContent = "번역 중...";
    } else {
      badge.classList.add("pending");
      badge.textContent = "대기 중";
    }
  }

  function renderMarkdownCleanReader(doc) {
    contentEl.textContent = "";
    const article = document.createElement("article");
    article.className = "clean-reader-article korean-prose";

    pageObserver = new IntersectionObserver(
      (entries) => {
        let bestPage = null;
        let bestRatio = 0;
        for (const entry of entries) {
          if (entry.isIntersecting && entry.intersectionRatio > bestRatio) {
            bestRatio = entry.intersectionRatio;
            bestPage = Number(entry.target.dataset.page);
          }
        }
        if (bestPage && onPageVisible) {
          onPageVisible(bestPage);
        }
      },
      { root: scrollContainer, threshold: [0.15, 0.5] }
    );

    for (const page of doc.pages) {
      const sec = document.createElement("section");
      sec.className = "clean-reader-section";
      sec.dataset.page = String(page.page_num);

      const hdr = document.createElement("div");
      hdr.className = "prose-page-header";

      const title = document.createElement("span");
      title.textContent = page.title
        ? `Section ${page.page_num} — ${page.title}`
        : `Section ${page.page_num}`;

      const badge = document.createElement("span");
      updateBadgeElement(badge, page.page_num, false);

      hdr.append(title, badge);
      sec.appendChild(hdr);

      const body = document.createElement("div");
      body.className = "clean-reader-body";
      renderBlocksIntoContainer(body, page.blocks, {
        docId: doc.metadata.doc_id,
        translations,
        useTranslated: true,
        onShowTooltip,
        onHideTooltip,
      });
      sec.appendChild(body);
      article.appendChild(sec);
      pageObserver.observe(sec);
    }

    contentEl.appendChild(article);
  }

  function render(doc, state) {
    disconnectObservers();
    activeDoc = doc;
    translations = state.translations || {};
    completedPages = new Set(state.completedPages || []);
    translatingPages = new Set(state.translatingPages || []);

    if (!doc) {
      contentEl.textContent = "";
      return;
    }

    if (doc.metadata.doc_type === "pdf") {
      renderPdfOverlay(doc);
    } else {
      renderMarkdownCleanReader(doc);
    }
  }

  function updatePage(pageNum, state) {
    if (!activeDoc) return;
    translations = state.translations || translations;
    completedPages = new Set(state.completedPages || []);
    translatingPages = new Set(state.translatingPages || []);

    const page = activeDoc.pages.find((p) => p.page_num === pageNum);
    if (!page) return;

    if (activeDoc.metadata.doc_type === "pdf") {
      const card = contentEl.querySelector(
        `.overlay-page-card[data-page="${pageNum}"]`
      );
      if (!card) return;
      const badge = card.querySelector(".page-status-badge");
      if (badge) updateBadgeElement(badge, pageNum, page.is_scanned);
      const shimmer = card.querySelector(".overlay-shimmer-bar");
      if (shimmer) {
        shimmer.classList.toggle("hidden", !translatingPages.has(pageNum));
      }
      const stage = card.querySelector(".overlay-stage");
      const layer = card.querySelector(".overlay-layer");
      if (layer && stage && !page.is_scanned) {
        populatePdfOverlayLayer(layer, page);
        window.requestAnimationFrame(() => applyAutoFitForStage(stage, page));
      }
    } else {
      const sec = contentEl.querySelector(
        `.clean-reader-section[data-page="${pageNum}"]`
      );
      if (!sec) return;
      const badge = sec.querySelector(".page-status-badge");
      if (badge) updateBadgeElement(badge, pageNum, false);
      const body = sec.querySelector(".clean-reader-body");
      if (body) {
        renderBlocksIntoContainer(body, page.blocks, {
          docId: activeDoc.metadata.doc_id,
          translations,
          useTranslated: true,
          onShowTooltip,
          onHideTooltip,
        });
      }
    }
  }

  function setZoom(newZoomPct) {
    zoomPct = newZoomPct;
    if (!activeDoc || activeDoc.metadata.doc_type !== "pdf") return;
    const targetWidth = `${Math.round(820 * (zoomPct / 100))}px`;
    for (const card of contentEl.querySelectorAll(".overlay-page-card")) {
      card.style.width = targetWidth;
    }
  }

  function fitWidth() {
    if (!activeDoc || activeDoc.metadata.doc_type !== "pdf") return 100;
    const available = Math.max(420, scrollContainer.clientWidth - 64);
    const pct = Math.max(60, Math.min(200, Math.round((available / 820) * 100)));
    setZoom(pct);
    return pct;
  }

  function scrollToPage(pageNum) {
    const target = contentEl.querySelector(`[data-page="${pageNum}"]`);
    if (target) {
      loadStageImage(target.querySelector(".overlay-stage"));
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  return {
    render,
    updatePage,
    setZoom,
    fitWidth,
    scrollToPage,
  };
}
