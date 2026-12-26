/**
 * Mode 1: Side-by-Side Viewer
 * - Left pane: Lazy-loaded original PDF pages + SVG bbox overlays, OR original structured Markdown HTML.
 * - Right pane: Structured Korean HTML rendered strictly via safe DOM builders (textContent only).
 * - Supports bidirectional block hover/click sync, synchronized scrolling, and shimmer skeletons.
 */

const SVG_NS = "http://www.w3.org/2000/svg";

export function resolveSafeAssetUrl(docId, imagePath) {
  if (!imagePath) return null;
  const raw = String(imagePath).trim();
  if (!raw) return null;
  if (/^https?:\/\//i.test(raw)) return raw;
  if (raw.includes(":") && !raw.startsWith("/")) return null;
  const basename = raw.split("/").pop();
  if (!basename || basename === "." || basename === "..") return null;
  return `/api/documents/${encodeURIComponent(docId)}/assets/${encodeURIComponent(basename)}`;
}

export function reconstructTableRows(block, translations, useTranslated) {
  const map = useTranslated && translations ? translations : {};

  if (Array.isArray(block.table_rows) && block.table_rows.length > 0) {
    const rows = block.table_rows.map((r) => [...r]);
    if (Array.isArray(block.table_cells) && block.table_cells.length > 0) {
      for (const cell of block.table_cells) {
        if (rows[cell.row] && cell.col >= 0 && cell.col < rows[cell.row].length) {
          rows[cell.row][cell.col] = useTranslated
            ? (map[cell.id] ?? cell.text ?? "")
            : (cell.text ?? "");
        }
      }
    } else if (useTranslated) {
      for (let r = 0; r < rows.length; r += 1) {
        for (let c = 0; c < rows[r].length; c += 1) {
          const cid = `${block.id}_r${r}_c${c}`;
          if (map[cid] !== undefined) {
            rows[r][c] = map[cid];
          }
        }
      }
    }
    return rows;
  }

  if (Array.isArray(block.table_cells) && block.table_cells.length > 0) {
    let maxR = 0;
    let maxC = 0;
    for (const c of block.table_cells) {
      if (c.row > maxR) maxR = c.row;
      if (c.col > maxC) maxC = c.col;
    }
    const grid = Array.from({ length: maxR + 1 }, () =>
      Array.from({ length: maxC + 1 }, () => "")
    );
    for (const cell of block.table_cells) {
      grid[cell.row][cell.col] = useTranslated
        ? (map[cell.id] ?? cell.text ?? "")
        : (cell.text ?? "");
    }
    return grid;
  }

  return [];
}

function appendMultilineText(el, text) {
  const lines = String(text ?? "").split("\n");
  lines.forEach((line, idx) => {
    if (idx > 0) {
      el.appendChild(document.createElement("br"));
    }
    el.appendChild(document.createTextNode(line));
  });
}

function createSkeletonElement() {
  const wrap = document.createElement("div");
  wrap.className = "page-skeleton";
  const widths = ["short", "full", "medium", "full", "short"];
  for (const w of widths) {
    const line = document.createElement("div");
    line.className = `skeleton-line ${w}`;
    wrap.appendChild(line);
  }
  return wrap;
}

/**
 * Safely render an array of ContentBlocks into `container` using DOM APIs only.
 */
export function renderBlocksIntoContainer(
  container,
  blocks,
  {
    docId,
    translations = {},
    useTranslated = true,
    onHoverBlock = null,
    onLeaveBlock = null,
    onClickBlock = null,
    onShowTooltip = null,
    onHideTooltip = null,
  }
) {
  container.textContent = "";
  let listBuffer = [];

  function attachBlockEvents(el, block) {
    el.dataset.blockId = block.id;
    el.classList.add("doc-block");

    if (onHoverBlock) {
      el.addEventListener("mouseenter", () => onHoverBlock(block.id));
    }
    if (onLeaveBlock) {
      el.addEventListener("mouseleave", () => onLeaveBlock(block.id));
    }
    if (onClickBlock) {
      el.addEventListener("click", () => onClickBlock(block.id));
    }
    if (useTranslated && onShowTooltip && block.text && block.kind !== "code") {
      el.addEventListener("mouseenter", (ev) => onShowTooltip(ev, block.text));
      el.addEventListener("mousemove", (ev) => onShowTooltip(ev, block.text));
      el.addEventListener("mouseleave", () => onHideTooltip && onHideTooltip());
    }
  }

  function flushList() {
    if (listBuffer.length === 0) return;
    const ul = document.createElement("ul");
    ul.className = "doc-list";
    for (const item of listBuffer) {
      const li = document.createElement("li");
      const text = useTranslated
        ? (translations[item.id] ?? item.text ?? "")
        : (item.text ?? "");
      appendMultilineText(li, text);
      if (item.list_depth > 0) {
        li.style.marginLeft = `${Math.min(item.list_depth, 4) * 1.25}rem`;
      }
      attachBlockEvents(li, item);
      ul.appendChild(li);
    }
    container.appendChild(ul);
    listBuffer = [];
  }

  for (const block of blocks) {
    if (block.kind === "list_item") {
      listBuffer.push(block);
      continue;
    }
    flushList();

    if (block.kind === "table") {
      const rows = reconstructTableRows(block, translations, useTranslated);
      if (rows.length === 0) continue;

      const wrap = document.createElement("div");
      wrap.className = "doc-table-wrap";
      const table = document.createElement("table");
      table.className = "doc-table";

      let bodyStart = 0;
      if (block.table_has_header && rows.length >= 1) {
        const thead = document.createElement("thead");
        const tr = document.createElement("tr");
        for (const cellText of rows[0]) {
          const th = document.createElement("th");
          appendMultilineText(th, cellText);
          tr.appendChild(th);
        }
        thead.appendChild(tr);
        table.appendChild(thead);
        bodyStart = 1;
      }

      if (bodyStart < rows.length) {
        const tbody = document.createElement("tbody");
        for (let r = bodyStart; r < rows.length; r += 1) {
          const tr = document.createElement("tr");
          for (const cellText of rows[r]) {
            const td = document.createElement("td");
            appendMultilineText(td, cellText);
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
      }

      wrap.appendChild(table);
      attachBlockEvents(wrap, block);
      container.appendChild(wrap);
      continue;
    }

    if (block.kind === "image") {
      const fig = document.createElement("figure");
      fig.className = "doc-figure";
      const src = resolveSafeAssetUrl(docId, block.image_path);
      const captionText = useTranslated
        ? (translations[block.id] ?? block.text ?? "")
        : (block.text ?? "");

      if (src) {
        const img = document.createElement("img");
        img.src = src;
        img.alt = captionText || "Figure";
        img.loading = "lazy";
        fig.appendChild(img);
      }
      if (captionText) {
        const cap = document.createElement("figcaption");
        cap.textContent = captionText;
        fig.appendChild(cap);
      }
      attachBlockEvents(fig, block);
      container.appendChild(fig);
      continue;
    }

    if (block.kind === "code") {
      const pre = document.createElement("pre");
      pre.className = "doc-code";
      const code = document.createElement("code");
      code.textContent = block.text ?? "";
      pre.appendChild(code);
      attachBlockEvents(pre, block);
      container.appendChild(pre);
      continue;
    }

    const text = useTranslated
      ? (translations[block.id] ?? block.text ?? "")
      : (block.text ?? "");

    if (block.kind === "heading") {
      const lvl = Math.max(1, Math.min(6, block.heading_level || 2));
      const h = document.createElement(`h${lvl}`);
      h.className = "doc-heading";
      appendMultilineText(h, text);
      attachBlockEvents(h, block);
      container.appendChild(h);
      continue;
    }

    if (block.kind === "blockquote") {
      const bq = document.createElement("blockquote");
      bq.className = "doc-quote";
      appendMultilineText(bq, text);
      attachBlockEvents(bq, block);
      container.appendChild(bq);
      continue;
    }

    const p = document.createElement("p");
    p.className = "doc-paragraph";
    appendMultilineText(p, text);
    attachBlockEvents(p, block);
    container.appendChild(p);
  }

  flushList();
}

export function createSideBySideViewer({
  onPageVisible,
  onShowTooltip,
  onHideTooltip,
}) {
  const leftTitleEl = document.getElementById("sbs-left-title");
  const leftContent = document.getElementById("sbs-left-content");
  const rightContent = document.getElementById("sbs-right-content");

  let activeDoc = null;
  let translations = {};
  let completedPages = new Set();
  let translatingPages = new Set();
  let zoomPct = 100;
  let syncScrollEnabled = true;
  let isSyncingScroll = false;

  let imgObserver = null;
  let pageObserver = null;

  function disconnectObservers() {
    if (imgObserver) {
      imgObserver.disconnect();
      imgObserver = null;
    }
    if (pageObserver) {
      pageObserver.disconnect();
      pageObserver = null;
    }
  }

  function setHighlight(blockId, active) {
    if (!blockId) return;
    const selector = `[data-block-id="${CSS.escape(blockId)}"]`;
    for (const el of leftContent.querySelectorAll(selector)) {
      el.classList.toggle("is-highlighted", active);
    }
    for (const el of rightContent.querySelectorAll(selector)) {
      el.classList.toggle("is-highlighted", active);
    }
  }

  function scrollCounterpartIntoView(blockId, sourcePane) {
    const targetPane = sourcePane === "left" ? rightContent : leftContent;
    const selector = `[data-block-id="${CSS.escape(blockId)}"]`;
    const target = targetPane.querySelector(selector);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  // Synchronized proportional scroll between left and right panes
  function bindSyncScroll(sourceEl, targetEl) {
    sourceEl.addEventListener("scroll", () => {
      if (!syncScrollEnabled || isSyncingScroll) return;
      const srcMax = sourceEl.scrollHeight - sourceEl.clientHeight;
      const tgtMax = targetEl.scrollHeight - targetEl.clientHeight;
      if (srcMax <= 0 || tgtMax <= 0) return;

      isSyncingScroll = true;
      const ratio = sourceEl.scrollTop / srcMax;
      targetEl.scrollTop = ratio * tgtMax;
      window.requestAnimationFrame(() => {
        isSyncingScroll = false;
      });
    });
  }

  bindSyncScroll(leftContent, rightContent);
  bindSyncScroll(rightContent, leftContent);

  function loadStageImage(stage) {
    const img = stage?.querySelector("img.pdf-page-img");
    if (img && img.dataset.src && !img.getAttribute("src")) {
      img.src = img.dataset.src;
    }
  }

  function renderLeftPane(doc) {
    leftContent.textContent = "";
    const isPdf = doc.metadata.doc_type === "pdf";
    leftTitleEl.textContent = isPdf
      ? "원본 PDF 페이지 (Original)"
      : "원본 Markdown (Original)";

    imgObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const stage = entry.target;
          loadStageImage(stage);
          imgObserver.unobserve(stage);
        }
      },
      { root: leftContent, rootMargin: "450px 0px", threshold: 0 }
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
      { root: leftContent, threshold: [0.2, 0.5, 0.8] }
    );

    for (const page of doc.pages) {
      if (isPdf) {
        const card = document.createElement("article");
        card.className = "pdf-page-card";
        card.dataset.page = String(page.page_num);
        card.style.maxWidth = `${Math.round(760 * (zoomPct / 100))}px`;

        const label = document.createElement("div");
        label.className = "page-card-label";
        const leftTxt = document.createElement("span");
        leftTxt.textContent = `Page ${page.page_num}`;
        label.appendChild(leftTxt);
        if (page.is_scanned) {
          const tag = document.createElement("span");
          tag.className = "scan-tag";
          tag.textContent = "Scanned";
          label.appendChild(tag);
        }
        card.appendChild(label);

        const stage = document.createElement("div");
        stage.className = "pdf-page-stage";
        if (page.width > 0 && page.height > 0) {
          stage.style.aspectRatio = `${page.width} / ${page.height}`;
        } else {
          stage.style.aspectRatio = "595 / 842";
        }

        const img = document.createElement("img");
        img.className = "pdf-page-img";
        img.alt = `Original page ${page.page_num}`;
        img.loading = "lazy";
        const imgUrl = `/api/documents/${encodeURIComponent(doc.metadata.doc_id)}/pages/${page.page_num}/image?kind=orig`;
        img.dataset.src = imgUrl;
        // Eagerly load the first 3 pages so initial viewport never depends on observer timing
        if (page.page_num <= 3) {
          img.src = imgUrl;
        } else {
          imgObserver.observe(stage);
        }
        stage.appendChild(img);

        // Transparent interactive SVG bounding box overlay
        const svg = document.createElementNS(SVG_NS, "svg");
        svg.setAttribute("class", "pdf-bbox-svg");
        svg.setAttribute("viewBox", "0 0 100 100");
        svg.setAttribute("preserveAspectRatio", "none");

        for (const block of page.blocks) {
          if (!block.bbox) continue;
          const rect = document.createElementNS(SVG_NS, "rect");
          rect.setAttribute("class", "bbox-rect");
          rect.setAttribute("x", String(block.bbox.x_pct));
          rect.setAttribute("y", String(block.bbox.y_pct));
          rect.setAttribute("width", String(block.bbox.w_pct));
          rect.setAttribute("height", String(block.bbox.h_pct));
          rect.dataset.blockId = block.id;

          rect.addEventListener("mouseenter", () => setHighlight(block.id, true));
          rect.addEventListener("mouseleave", () => setHighlight(block.id, false));
          rect.addEventListener("click", () =>
            scrollCounterpartIntoView(block.id, "left")
          );
          svg.appendChild(rect);
        }

        stage.appendChild(svg);
        card.appendChild(stage);
        leftContent.appendChild(card);
        pageObserver.observe(card);
      } else {
        // Markdown original section card
        const card = document.createElement("article");
        card.className = "prose-page-card";
        card.dataset.page = String(page.page_num);

        const hdr = document.createElement("div");
        hdr.className = "prose-page-header";
        const secLabel = document.createElement("span");
        secLabel.textContent = page.title
          ? `Section ${page.page_num} — ${page.title}`
          : `Section ${page.page_num}`;
        hdr.appendChild(secLabel);
        card.appendChild(hdr);

        const body = document.createElement("div");
        renderBlocksIntoContainer(body, page.blocks, {
          docId: doc.metadata.doc_id,
          useTranslated: false,
          onHoverBlock: (id) => setHighlight(id, true),
          onLeaveBlock: (id) => setHighlight(id, false),
          onClickBlock: (id) => scrollCounterpartIntoView(id, "left"),
        });
        card.appendChild(body);
        leftContent.appendChild(card);
        pageObserver.observe(card);
      }
    }
  }

  function renderRightPageCard(page) {
    const existing = rightContent.querySelector(
      `.prose-page-card[data-page="${page.page_num}"]`
    );
    const card = existing || document.createElement("article");
    card.className = "prose-page-card";
    card.dataset.page = String(page.page_num);
    card.textContent = "";

    const isDone = completedPages.has(page.page_num);
    const isTranslating = translatingPages.has(page.page_num);

    const hdr = document.createElement("div");
    hdr.className = "prose-page-header";

    const label = document.createElement("span");
    const prefix = activeDoc.metadata.doc_type === "pdf" ? "Page" : "Section";
    label.textContent = page.title
      ? `${prefix} ${page.page_num} — ${page.title}`
      : `${prefix} ${page.page_num}`;

    const badge = document.createElement("span");
    badge.className = "page-status-badge";
    if (isDone) {
      badge.classList.add("done");
      badge.textContent = "번역 완료";
    } else if (isTranslating) {
      badge.classList.add("translating");
      badge.textContent = "번역 중...";
    } else {
      badge.classList.add("pending");
      badge.textContent = "대기 중";
    }

    hdr.append(label, badge);
    card.appendChild(hdr);

    if (page.is_scanned) {
      const note = document.createElement("div");
      note.className = "scanned-page-note";
      note.textContent =
        "이 페이지는 스캔된 이미지 페이지로 추출 가능한 텍스트가 없습니다.";
      card.appendChild(note);
    } else if (!isDone && isTranslating) {
      card.appendChild(createSkeletonElement());
    } else {
      const body = document.createElement("div");
      renderBlocksIntoContainer(body, page.blocks, {
        docId: activeDoc.metadata.doc_id,
        translations,
        useTranslated: true,
        onHoverBlock: (id) => setHighlight(id, true),
        onLeaveBlock: (id) => setHighlight(id, false),
        onClickBlock: (id) => scrollCounterpartIntoView(id, "right"),
        onShowTooltip,
        onHideTooltip,
      });
      card.appendChild(body);
    }

    if (!existing) {
      rightContent.appendChild(card);
    }
  }

  function render(doc, state) {
    disconnectObservers();
    activeDoc = doc;
    translations = state.translations || {};
    completedPages = new Set(state.completedPages || []);
    translatingPages = new Set(state.translatingPages || []);

    if (!doc) {
      leftContent.textContent = "";
      rightContent.textContent = "";
      return;
    }

    renderLeftPane(doc);
    rightContent.textContent = "";
    for (const page of doc.pages) {
      renderRightPageCard(page);
    }
  }

  function updatePage(pageNum, state) {
    if (!activeDoc) return;
    translations = state.translations || translations;
    completedPages = new Set(state.completedPages || []);
    translatingPages = new Set(state.translatingPages || []);

    const page = activeDoc.pages.find((p) => p.page_num === pageNum);
    if (page) {
      renderRightPageCard(page);
    }
  }

  function setZoom(newZoomPct) {
    zoomPct = newZoomPct;
    const maxW = `${Math.round(760 * (zoomPct / 100))}px`;
    for (const card of leftContent.querySelectorAll(".pdf-page-card")) {
      card.style.maxWidth = maxW;
    }
  }

  function setSyncScroll(enabled) {
    syncScrollEnabled = Boolean(enabled);
  }

  function scrollToPage(pageNum) {
    const leftCard = leftContent.querySelector(`[data-page="${pageNum}"]`);
    const rightCard = rightContent.querySelector(`[data-page="${pageNum}"]`);
    if (leftCard) {
      loadStageImage(leftCard.querySelector(".pdf-page-stage"));
      leftCard.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (rightCard) rightCard.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  return {
    render,
    updatePage,
    setZoom,
    setSyncScroll,
    scrollToPage,
  };
}
