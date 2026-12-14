"use strict";

import * as pdfjsLib from "./vendor/pdfjs/runtime/pdf.min.mjs?v=6.4.299";
import {
  EventBus,
  PDFLinkService,
  PDFViewer,
} from "./vendor/pdfjs/web/pdf_viewer.mjs?v=6.4.299";

pdfjsLib.GlobalWorkerOptions.workerSrc = new URL(
  "./vendor/pdfjs/runtime/pdf.worker.min.mjs?v=6.4.299",
  import.meta.url
).href;

const CMAP_URL = new URL("./vendor/pdfjs/cmaps/", import.meta.url).href;
const STANDARD_FONT_URL = new URL(
  "./vendor/pdfjs/standard_fonts/",
  import.meta.url
).href;
const WASM_URL = new URL("./vendor/pdfjs/wasm/", import.meta.url).href;

let viewer = null;
let eventBus = null;
let linkService = null;
let loadingTask = null;
let currentPdf = null;
let loadToken = 0;
let bound = false;
let viewerEvents = null;
let pageTimer = null;
let fitFrame = null;

const ui = () => ({
  container: document.getElementById("pdf-viewer-container"),
  viewer: document.getElementById("pdf-viewer"),
  loading: document.getElementById("pdf-loading"),
  pageStatus: document.getElementById("pdf-page-status"),
  controls: document.getElementById("pdf-mini-controls"),
  pageInput: document.getElementById("pdf-page-input"),
  pageTotal: document.getElementById("pdf-page-total"),
  zoomOut: document.getElementById("pdf-zoom-out"),
  zoomReset: document.getElementById("pdf-zoom-reset"),
  zoomIn: document.getElementById("pdf-zoom-in"),
});

function updatePageStatus() {
  const el = ui();
  const page = viewer?.currentPageNumber || 1;
  const total = currentPdf?.numPages || 1;
  if (el.pageStatus) el.pageStatus.textContent = `${page} / ${total}`;
  if (el.pageInput && document.activeElement !== el.pageInput) {
    el.pageInput.value = String(page);
    el.pageInput.max = String(total);
  }
  if (el.pageTotal) el.pageTotal.textContent = `/ ${total}`;
}

function updateScaleStatus() {
  const el = ui();
  if (!el.zoomReset) return;
  const pct = Math.round((viewer?.currentScale || 1) * 100);
  el.zoomReset.textContent = `${pct}%`;
}

function fitWidth() {
  if (!viewer || !currentPdf || !ui().container.clientWidth) return;
  viewer.currentScaleValue = "page-width";
  updateScaleStatus();
}

function zoom(factor, origin) {
  if (!viewer || !currentPdf) return;
  const scale = viewer.currentScale || 1;
  const target = Math.max(0.25, Math.min(4, scale * factor));
  viewer.updateScale({ scaleFactor: target / scale, origin, drawingDelay: 100 });
  updateScaleStatus();
}

function bindReader() {
  if (bound) return;
  bound = true;
  const el = ui();
  // 左键保留给文本划选、右键保留给浏览器菜单；使用 Ctrl/Meta + 滚轮缩放。
  el.container.addEventListener("wheel", (event) => {
    if (!(event.ctrlKey || event.metaKey) || !currentPdf) return;
    event.preventDefault();
    zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15, [event.clientX, event.clientY]);
  }, { passive: false });
  el.container.addEventListener("keydown", (event) => {
    if (event.target !== el.container || event.ctrlKey || event.metaKey || event.altKey) return;
    if (["+", "=", "-", "0"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "0") fitWidth();
      else zoom(event.key === "-" ? 1 / 1.15 : 1.15);
    }
  });
  el.zoomIn?.addEventListener("click", () => zoom(1.15));
  el.zoomOut?.addEventListener("click", () => zoom(1 / 1.15));
  el.zoomReset?.addEventListener("click", () => fitWidth());
  const commitPageInput = () => {
    if (!el.pageInput || !currentPdf) return;
    const raw = Number.parseInt(el.pageInput.value, 10);
    if (!goToPage(raw)) updatePageStatus();
  };
  el.pageInput?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      commitPageInput();
      el.pageInput.blur();
    }
  });
  el.pageInput?.addEventListener("change", commitPageInput);
  el.container.addEventListener("scroll", () => {
    if (!currentPdf) return;
    updatePageStatus();
    el.pageStatus.hidden = false;
    clearTimeout(pageTimer);
    pageTimer = setTimeout(() => { el.pageStatus.hidden = true; }, 1100);
  }, { passive: true });
  let lastWidth = 0;
  const observer = new ResizeObserver(() => {
    const width = el.container.getBoundingClientRect().width;
    if (!width || Math.abs(width - lastWidth) < 1) return;
    lastWidth = width;
    cancelAnimationFrame(fitFrame);
    fitFrame = requestAnimationFrame(fitWidth);
  });
  observer.observe(el.container);
}

export async function loadPdf(url) {
  bindReader();
  const el = ui();
  await clearPdf();
  const token = ++loadToken;
  if (!url || !el.container || !el.viewer) return;
  if (el.loading) el.loading.hidden = false;
  try {
    loadingTask = pdfjsLib.getDocument({
      url,
      cMapUrl: CMAP_URL,
      cMapPacked: true,
      standardFontDataUrl: STANDARD_FONT_URL,
      wasmUrl: WASM_URL,
      enableXfa: true,
    });
    const pdf = await loadingTask.promise;
    if (token !== loadToken) {
      pdf.destroy();
      return;
    }
    currentPdf = pdf;
    eventBus = new EventBus();
    linkService = new PDFLinkService({ eventBus });
    viewer = new PDFViewer({
      container: el.container,
      viewer: el.viewer,
      eventBus,
      linkService,
      textLayerMode: 1,
      abortSignal: (viewerEvents = new AbortController()).signal,
    });
    linkService.setViewer(viewer);
    viewer.setDocument(pdf);
    linkService.setDocument(pdf, null);
    eventBus.on("pagechanging", () => {
      if (!viewer) return;
      updatePageStatus();
      window.dispatchEvent(new CustomEvent("learning:pdf-page", { detail: { page: viewer.currentPageNumber } }));
    });
    eventBus.on("pagesinit", () => {
      fitWidth();
      updatePageStatus();
      updateScaleStatus();
      if (el.controls) el.controls.hidden = false;
    });
    eventBus.on("scalechanging", () => {
      updateScaleStatus();
    });
    updatePageStatus();
    updateScaleStatus();
    if (el.controls) el.controls.hidden = false;
  } catch (error) {
    if (token !== loadToken) return;
    if (el.viewer) {
      el.viewer.innerHTML = "";
      const message = document.createElement("div");
      message.className = "pdf-error";
      message.textContent = `PDF 加载失败：${String(error.message || error)}`;
      el.viewer.appendChild(message);
    }
  } finally {
    if (token === loadToken && el.loading) el.loading.hidden = true;
  }
}

export async function clearPdf() {
  loadToken += 1;
  clearTimeout(pageTimer);
  cancelAnimationFrame(fitFrame);
  try {
    if (viewer) viewer.setDocument(null);
  } catch (error) {
    /* 已销毁 */
  }
  viewerEvents?.abort();
  viewerEvents = null;
  try {
    if (loadingTask) await loadingTask.destroy();
  } catch (error) {
    /* 已销毁 */
  }
  viewer = null;
  eventBus = null;
  linkService = null;
  loadingTask = null;
  currentPdf = null;
  const el = ui();
  if (el.viewer) el.viewer.innerHTML = "";
  if (el.pageStatus) el.pageStatus.hidden = true;
  if (el.controls) el.controls.hidden = true;
  updatePageStatus();
  updateScaleStatus();
}

export function goToPage(page) {
  if (!viewer || !currentPdf) return false;
  const number = Number(page);
  if (!Number.isFinite(number) || number < 1 || number > currentPdf.numPages) {
    return false;
  }
  viewer.currentPageNumber = number;
  return true;
}

export function currentPage() {
  return viewer ? viewer.currentPageNumber : 0;
}
