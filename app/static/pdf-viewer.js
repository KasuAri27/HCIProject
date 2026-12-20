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
  zoomInput: document.getElementById("pdf-zoom-input"),
  zoomReset: document.getElementById("pdf-zoom-reset"),
  zoomIn: document.getElementById("pdf-zoom-in"),
  askPage: document.getElementById("pdf-ask-page"),
  askRegion: document.getElementById("pdf-ask-region"),
});

let regionMode = false;
let regionBoxEl = null;

function setRegionMode(active) {
  regionMode = Boolean(active);
  const el = ui();
  if (el.askRegion) {
    el.askRegion.setAttribute("aria-pressed", String(regionMode));
    el.askRegion.classList.toggle("is-active", regionMode);
  }
  if (el.container) {
    el.container.classList.toggle("is-region-select", regionMode);
  }
  if (!regionMode && regionBoxEl) {
    regionBoxEl.remove();
    regionBoxEl = null;
  }
}

/**
 * 截取指定 PDF 页的完整画面；如传入框选归一化坐标 boxRatio，
 * 会在完整页面上绘制醒目红框，保证 AI 同时看到整页上下文与用户指代的区域。
 */
export function capturePageImage(pageNumber, boxRatio = null) {
  const el = ui();
  if (!el.viewer || !currentPdf) return "";
  const pageNum = Number(pageNumber) || viewer?.currentPageNumber || 1;
  const pageEl =
    el.viewer.querySelector(`.page[data-page-number="${pageNum}"]`) ||
    el.viewer.querySelector(".page");
  const srcCanvas = pageEl?.querySelector("canvas");
  if (!srcCanvas || !srcCanvas.width || !srcCanvas.height) return "";

  const maxSide = 1440;
  const scale = Math.min(1, maxSide / Math.max(srcCanvas.width, srcCanvas.height));
  const outW = Math.max(1, Math.round(srcCanvas.width * scale));
  const outH = Math.max(1, Math.round(srcCanvas.height * scale));
  const offscreen = document.createElement("canvas");
  offscreen.width = outW;
  offscreen.height = outH;
  const ctx = offscreen.getContext("2d");
  if (!ctx) return "";
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, outW, outH);
  ctx.drawImage(srcCanvas, 0, 0, outW, outH);

  if (boxRatio && boxRatio.w > 0.01 && boxRatio.h > 0.01) {
    const rx = Math.round(boxRatio.x * outW);
    const ry = Math.round(boxRatio.y * outH);
    const rw = Math.round(boxRatio.w * outW);
    const rh = Math.round(boxRatio.h * outH);
    ctx.save();
    ctx.fillStyle = "rgba(239, 68, 68, 0.14)";
    ctx.fillRect(rx, ry, rw, rh);
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = Math.max(3, Math.round(Math.min(outW, outH) * 0.0045));
    ctx.strokeRect(rx, ry, rw, rh);
    ctx.restore();
  }
  return offscreen.toDataURL("image/jpeg", 0.85);
}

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
  if (!el.zoomInput || document.activeElement === el.zoomInput) return;
  const pct = Math.round((viewer?.currentScale || 1) * 100);
  el.zoomInput.value = `${pct}%`;
}

function setScalePercent(percent) {
  if (!viewer || !currentPdf) return false;
  const num = Number(percent);
  if (!Number.isFinite(num)) return false;
  const clamped = Math.max(25, Math.min(400, Math.round(num)));
  viewer.currentScale = clamped / 100;
  updateScaleStatus();
  return true;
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
  const commitZoomInput = () => {
    if (!el.zoomInput || !currentPdf) return;
    const raw = String(el.zoomInput.value || "").replace(/%/g, "").trim();
    const parsed = Number.parseFloat(raw);
    if (!Number.isFinite(parsed) || !setScalePercent(parsed)) {
      const pct = Math.round((viewer?.currentScale || 1) * 100);
      el.zoomInput.value = `${pct}%`;
    } else {
      const pct = Math.round((viewer?.currentScale || 1) * 100);
      el.zoomInput.value = `${pct}%`;
    }
  };
  el.zoomInput?.addEventListener("focus", () => el.zoomInput.select());
  el.zoomInput?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      commitZoomInput();
      el.zoomInput.blur();
    }
  });
  el.zoomInput?.addEventListener("change", commitZoomInput);
  el.askPage?.addEventListener("click", () => {
    const page = viewer?.currentPageNumber || 1;
    const imageDataUrl = capturePageImage(page);
    if (!imageDataUrl) return;
    setRegionMode(false);
    window.dispatchEvent(new CustomEvent("learning:pdf-capture", { detail: { page, imageDataUrl, mode: "page" } }));
  });
  el.askRegion?.addEventListener("click", () => setRegionMode(!regionMode));

  // 单次框选模式：在某页上拖出红框后，导出带红框标记的完整该页画面给 AI。
  let dragState = null;
  el.container.addEventListener("pointerdown", (event) => {
    if (!regionMode || event.button !== 0) return;
    const pageEl = event.target.closest(".page");
    if (!pageEl) return;
    event.preventDefault();
    const rect = pageEl.getBoundingClientRect();
    dragState = {
      pageEl,
      page: Number(pageEl.dataset.pageNumber) || viewer?.currentPageNumber || 1,
      rect,
      startX: event.clientX,
      startY: event.clientY,
    };
    if (regionBoxEl) regionBoxEl.remove();
    regionBoxEl = document.createElement("div");
    regionBoxEl.className = "pdf-region-box";
    pageEl.appendChild(regionBoxEl);
    el.container.setPointerCapture(event.pointerId);
  });
  el.container.addEventListener("pointermove", (event) => {
    if (!dragState || !regionBoxEl) return;
    const { rect, startX, startY } = dragState;
    const x1 = Math.max(0, Math.min(rect.width, startX - rect.left));
    const y1 = Math.max(0, Math.min(rect.height, startY - rect.top));
    const x2 = Math.max(0, Math.min(rect.width, event.clientX - rect.left));
    const y2 = Math.max(0, Math.min(rect.height, event.clientY - rect.top));
    regionBoxEl.style.left = `${Math.min(x1, x2)}px`;
    regionBoxEl.style.top = `${Math.min(y1, y2)}px`;
    regionBoxEl.style.width = `${Math.abs(x2 - x1)}px`;
    regionBoxEl.style.height = `${Math.abs(y2 - y1)}px`;
  });
  el.container.addEventListener("pointerup", (event) => {
    if (!dragState) return;
    const state = dragState;
    dragState = null;
    const { rect, startX, startY, page } = state;
    const x1 = Math.max(0, Math.min(rect.width, startX - rect.left));
    const y1 = Math.max(0, Math.min(rect.height, startY - rect.top));
    const x2 = Math.max(0, Math.min(rect.width, event.clientX - rect.left));
    const y2 = Math.max(0, Math.min(rect.height, event.clientY - rect.top));
    const w = Math.abs(x2 - x1);
    const h = Math.abs(y2 - y1);
    setRegionMode(false);
    // 拖拽太小则视为取消，大于 16px 则导出带红框的完整页截图。
    if (w < 16 || h < 16 || !rect.width || !rect.height) return;
    const regionRect = {
      x: Math.min(x1, x2) / rect.width,
      y: Math.min(y1, y2) / rect.height,
      w: w / rect.width,
      h: h / rect.height,
    };
    const imageDataUrl = capturePageImage(page, regionRect);
    if (imageDataUrl) {
      const anchorRect = {
        left: rect.left + Math.min(x1, x2),
        top: rect.top + Math.min(y1, y2),
        right: rect.left + Math.max(x1, x2),
        bottom: rect.top + Math.max(y1, y2),
      };
      window.dispatchEvent(new CustomEvent("learning:pdf-capture", { detail: { page, imageDataUrl, mode: "region", anchorRect, regionRect } }));
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && regionMode) setRegionMode(false);
  });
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
      window.dispatchEvent(new CustomEvent("learning:pdf-rendered"));
    });
    eventBus.on("pagerendered", () => {
      window.dispatchEvent(new CustomEvent("learning:pdf-rendered"));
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
