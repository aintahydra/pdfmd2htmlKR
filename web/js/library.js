/**
 * Document Library Sidebar Module
 * Handles drag-and-drop / file-picker uploads (.pdf, .md) and document list management.
 */

function formatFileSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatTranslationBadge(key) {
  const parts = String(key).split("__");
  if (parts.length >= 2) {
    const provider = parts[0];
    const model = parts.slice(1).join("__");
    return model === "default" ? provider : `${provider}:${model}`;
  }
  return key;
}

export function initLibrary({
  onSelectDocument,
  onDocumentUploaded,
  onDocumentDeleted,
  onNotify,
}) {
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("file-input");
  const uploadStatus = document.getElementById("upload-status");
  const docListEl = document.getElementById("doc-list");
  const docCountBadge = document.getElementById("doc-count-badge");
  const refreshBtn = document.getElementById("btn-refresh-docs");
  const emptyUploadBtn = document.getElementById("btn-empty-upload");

  let documents = [];
  let activeDocId = null;
  let isUploading = false;

  function openFilePicker() {
    if (!isUploading) {
      fileInput.value = "";
      fileInput.click();
    }
  }

  function setUploadMessage(msg) {
    if (!msg) {
      uploadStatus.textContent = "";
      uploadStatus.classList.add("hidden");
    } else {
      uploadStatus.textContent = msg;
      uploadStatus.classList.remove("hidden");
    }
  }

  function renderList() {
    docListEl.textContent = "";
    docCountBadge.textContent = String(documents.length);

    if (documents.length === 0) {
      const empty = document.createElement("li");
      empty.className = "doc-empty-note";
      empty.textContent = "업로드된 문서가 없습니다. pdfs/ 또는 markdown/ 폴더에 파일을 넣거나 위에서 업로드하세요.";
      docListEl.appendChild(empty);
      return;
    }

    for (const doc of documents) {
      const li = document.createElement("li");
      li.className = "doc-card";
      if (doc.doc_id === activeDocId) {
        li.classList.add("active");
      }
      li.dataset.docId = doc.doc_id;

      // Top row: badge + filename + delete button
      const top = document.createElement("div");
      top.className = "doc-card-top";

      const badge = document.createElement("span");
      badge.className = `type-badge ${doc.doc_type}`;
      badge.textContent = doc.doc_type === "pdf" ? "PDF" : "MD";

      const name = document.createElement("span");
      name.className = "doc-card-name";
      name.textContent = doc.filename;
      name.title = doc.filename;

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "doc-delete-btn";
      delBtn.textContent = "×";
      delBtn.title = "문서 및 번역 캐시 삭제";
      delBtn.setAttribute("aria-label", `Delete ${doc.filename}`);
      delBtn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        await handleDelete(doc);
      });

      top.append(badge, name, delBtn);
      li.appendChild(top);

      // Meta row: pages/sections, file size, scanned flag
      const meta = document.createElement("div");
      meta.className = "doc-card-meta";

      const unitLabel = doc.doc_type === "pdf" ? "p" : "sec";
      const pageSpan = document.createElement("span");
      pageSpan.textContent = `${doc.page_count}${unitLabel}`;

      const sizeSpan = document.createElement("span");
      sizeSpan.textContent = formatFileSize(doc.file_size);

      meta.append(pageSpan, sizeSpan);

      if (doc.has_scanned_pages) {
        const scanTag = document.createElement("span");
        scanTag.className = "scan-tag";
        scanTag.textContent = "Scanned";
        meta.appendChild(scanTag);
      }

      li.appendChild(meta);

      // Cached translation badges
      if (Array.isArray(doc.available_translations) && doc.available_translations.length > 0) {
        const trRow = document.createElement("div");
        trRow.className = "doc-card-translations";
        for (const key of doc.available_translations.slice(0, 4)) {
          const b = document.createElement("span");
          b.className = "tr-badge";
          b.textContent = formatTranslationBadge(key);
          trRow.appendChild(b);
        }
        li.appendChild(trRow);
      }

      li.addEventListener("click", () => {
        setActive(doc.doc_id);
        onSelectDocument(doc.doc_id);
      });

      docListEl.appendChild(li);
    }
  }

  async function refresh() {
    try {
      const resp = await fetch("/api/documents");
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      documents = await resp.json();
      renderList();
      return documents;
    } catch (err) {
      onNotify(`문서 목록 불러오기 실패: ${err.message}`, "error");
      return [];
    }
  }

  async function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    if (files.length === 0 || isUploading) return;

    isUploading = true;
    let lastUploaded = null;

    try {
      for (let i = 0; i < files.length; i += 1) {
        const file = files[i];
        setUploadMessage(`업로드 중 (${i + 1}/${files.length}): ${file.name}`);

        const formData = new FormData();
        formData.append("file", file);

        const resp = await fetch("/api/documents", {
          method: "POST",
          body: formData,
        });

        if (!resp.ok) {
          let detail = `HTTP ${resp.status}`;
          try {
            const errJson = await resp.json();
            if (errJson?.detail) detail = errJson.detail;
          } catch {
            // ignore non-json error body
          }
          onNotify(`업로드 실패 (${file.name}): ${detail}`, "error");
          continue;
        }

        const meta = await resp.json();
        lastUploaded = meta;
        onNotify(`업로드 완료: ${meta.filename}`, "success");
      }
    } catch (err) {
      onNotify(`업로드 중 오류 발생: ${err.message}`, "error");
    } finally {
      isUploading = false;
      setUploadMessage("");
    }

    await refresh();
    if (lastUploaded) {
      setActive(lastUploaded.doc_id);
      onDocumentUploaded(lastUploaded);
    }
  }

  async function handleDelete(doc) {
    const ok = window.confirm(
      `"${doc.filename}" 파일과 번역 캐시를 모두 삭제하시겠습니까?`
    );
    if (!ok) return;

    try {
      const resp = await fetch(`/api/documents/${encodeURIComponent(doc.doc_id)}`, {
        method: "DELETE",
      });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      onNotify(`삭제 완료: ${doc.filename}`, "info");
      if (activeDocId === doc.doc_id) {
        activeDocId = null;
      }
      await refresh();
      onDocumentDeleted(doc.doc_id);
    } catch (err) {
      onNotify(`삭제 실패: ${err.message}`, "error");
    }
  }

  function setActive(docId) {
    activeDocId = docId;
    for (const card of docListEl.querySelectorAll(".doc-card")) {
      card.classList.toggle("active", card.dataset.docId === docId);
    }
  }

  // Event bindings
  dropzone.addEventListener("click", openFilePicker);
  dropzone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      openFilePicker();
    }
  });

  if (emptyUploadBtn) {
    emptyUploadBtn.addEventListener("click", openFilePicker);
  }

  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files.length > 0) {
      handleFiles(fileInput.files);
    }
  });

  ["dragenter", "dragover"].forEach((evName) => {
    dropzone.addEventListener(evName, (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      dropzone.classList.add("drag-over");
    });
  });

  ["dragleave", "drop"].forEach((evName) => {
    dropzone.addEventListener(evName, (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      dropzone.classList.remove("drag-over");
    });
  });

  dropzone.addEventListener("drop", (ev) => {
    const dt = ev.dataTransfer;
    if (dt?.files?.length) {
      handleFiles(dt.files);
    }
  });

  refreshBtn.addEventListener("click", () => {
    refresh();
  });

  return {
    refresh,
    setActive,
    openFilePicker,
    getDocuments: () => documents,
  };
}
