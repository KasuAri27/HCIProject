(() => {
  const tabs = document.querySelectorAll(".tools-tab-btn");
  const fnSection = document.getElementById("function-tool");
  const vocabSection = document.getElementById("vocab-tool");
  const addForm = document.getElementById("vocab-add-form");
  const inputEl = document.getElementById("vocab-input");
  const extractBtn = document.getElementById("vocab-extract-btn");
  const statusEl = document.getElementById("vocab-status");
  const listEl = document.getElementById("vocab-list");
  const deckEl = document.getElementById("vocab-deck");
  const modeBtn = document.getElementById("vocab-mode-btn");
  const filterBtns = document.querySelectorAll("[data-vocab-filter]");
  const navToolLinks = document.querySelectorAll("[data-nav-tool]");

  let allItems = [];
  let filter = "all";
  let deckMode = false;
  let deckIndex = 0;
  let deckRevealed = false;
  let loadedOnce = false;

  function setStatus(text, isError = false) {
    if (!statusEl) return;
    statusEl.textContent = text || "";
    statusEl.classList.toggle("is-error", Boolean(isError));
  }

  function speakWord(word) {
    if (!word) return;
    if (!("speechSynthesis" in window)) {
      setStatus("当前浏览器不支持语音朗读", true);
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(word);
      utter.lang = "en-US";
      utter.rate = 0.92;
      window.speechSynthesis.speak(utter);
    } catch (_err) {
      setStatus("语音朗读不可用", true);
    }
  }

  function filteredItems() {
    if (filter === "todo") return allItems.filter((item) => !item.mastered);
    if (filter === "done") return allItems.filter((item) => item.mastered);
    return allItems;
  }

  async function toggleMastered(item) {
    try {
      const res = await fetch(`/api/vocab/${encodeURIComponent(item.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mastered: !item.mastered }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "更新失败");
      item.mastered = Boolean(data.item?.mastered);
      // 卡片模式下状态变更后可能切到下一张新词，重置翻面态防止直接剧透释义
      deckRevealed = false;
      render();
    } catch (err) {
      setStatus(err.message || "更新失败", true);
    }
  }

  async function removeItem(item) {
    try {
      const res = await fetch(`/api/vocab/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      if (!res.ok) throw new Error("删除失败");
      allItems = allItems.filter((x) => x.id !== item.id);
      if (deckIndex >= filteredItems().length) deckIndex = Math.max(0, filteredItems().length - 1);
      deckRevealed = false;
      render();
    } catch (err) {
      setStatus(err.message || "删除失败", true);
    }
  }

  function buildMetaRow(item) {
    const meta = document.createElement("div");
    meta.className = "vocab-meta";
    if (item.part_of_speech) {
      const pos = document.createElement("span");
      pos.className = "vocab-pos";
      pos.textContent = item.part_of_speech;
      meta.appendChild(pos);
    }
    if (item.phonetic) {
      const ph = document.createElement("span");
      ph.textContent = item.phonetic;
      meta.appendChild(ph);
    }
    const speak = document.createElement("button");
    speak.type = "button";
    speak.className = "vocab-speak";
    speak.textContent = "朗读";
    speak.addEventListener("click", () => speakWord(item.word));
    meta.appendChild(speak);
    return meta;
  }

  function renderDeck(items) {
    if (!deckEl) return;
    deckEl.replaceChildren();
    if (!items.length) {
      deckEl.innerHTML = '<p class="empty">当前筛选下还没有词条，在阅读页划选英文点「入词库」或上方直接输入即可。</p>';
      return;
    }
    deckIndex = Math.max(0, Math.min(deckIndex, items.length - 1));
    const item = items[deckIndex];
    const card = document.createElement("article");
    card.className = "vocab-flashcard";

    const top = document.createElement("div");
    top.className = "vocab-card-top";
    const word = document.createElement("span");
    word.className = "vocab-word";
    word.textContent = item.word;
    const idx = document.createElement("span");
    idx.className = "vocab-meta";
    idx.textContent = `${deckIndex + 1} / ${items.length}`;
    top.append(word, idx);
    card.append(top, buildMetaRow(item));

    if (deckRevealed) {
      if (item.roots) {
        const roots = document.createElement("div");
        roots.className = "vocab-roots";
        roots.textContent = `词根分解：${item.roots}`;
        card.appendChild(roots);
      }
      if (item.meaning) {
        const meaning = document.createElement("div");
        meaning.className = "vocab-meaning";
        meaning.textContent = item.meaning;
        card.appendChild(meaning);
      }
      if (item.example) {
        const ex = document.createElement("p");
        ex.className = "vocab-example";
        ex.textContent = item.example;
        card.appendChild(ex);
      }
      if (item.source_doc_id || item.source_quote) {
        const srcRow = document.createElement("div");
        srcRow.className = "vocab-source";
        const quoteSpan = document.createElement("span");
        quoteSpan.className = "vocab-source-quote";
        quoteSpan.textContent = item.source_quote ? `来源：${item.source_quote}` : "来自阅读资料";
        quoteSpan.title = item.source_quote || "";
        srcRow.appendChild(quoteSpan);
        if (item.source_doc_id) {
          const link = document.createElement("a");
          link.className = "vocab-source-link";
          link.href = `/?doc=${encodeURIComponent(item.source_doc_id)}`;
          link.textContent = "查看原文";
          srcRow.appendChild(link);
        }
        card.appendChild(srcRow);
      }
    }

    const nav = document.createElement("div");
    nav.className = "vocab-flash-nav";
    const prevBtn = document.createElement("button");
    prevBtn.type = "button";
    prevBtn.className = "btn btn-small btn-quiet";
    prevBtn.textContent = "上一个";
    prevBtn.disabled = deckIndex <= 0;
    prevBtn.addEventListener("click", () => { deckIndex -= 1; deckRevealed = false; render(); });

    const revealBtn = document.createElement("button");
    revealBtn.type = "button";
    revealBtn.className = "btn btn-small btn-primary";
    revealBtn.textContent = deckRevealed ? "隐藏释义" : "查看词根与释义";
    revealBtn.addEventListener("click", () => { deckRevealed = !deckRevealed; render(); });

    const masterBtn = document.createElement("button");
    masterBtn.type = "button";
    masterBtn.className = "btn btn-small";
    masterBtn.textContent = item.mastered ? "移回待复习" : "标记已掌握";
    masterBtn.addEventListener("click", () => toggleMastered(item));

    const nextBtn = document.createElement("button");
    nextBtn.type = "button";
    nextBtn.className = "btn btn-small btn-quiet";
    nextBtn.textContent = "下一个";
    nextBtn.disabled = deckIndex >= items.length - 1;
    nextBtn.addEventListener("click", () => { deckIndex += 1; deckRevealed = false; render(); });

    nav.append(prevBtn, revealBtn, masterBtn, nextBtn);
    card.appendChild(nav);
    deckEl.appendChild(card);
  }

  function renderList(items) {
    if (!listEl) return;
    listEl.replaceChildren();
    if (!items.length) {
      const emptyMsg = allItems.length
        ? (filter === "done" ? "还没有标记为「已掌握」的词条。" : "当前筛选下暂无词条。")
        : "词库还是空的。在工作台划选英文点「入词库」，或在上方输入框添加单词。";
      listEl.innerHTML = `<p class="empty">${emptyMsg}</p>`;
      return;
    }
    for (const item of items) {
      const card = document.createElement("article");
      card.className = item.mastered ? "vocab-card is-mastered" : "vocab-card";

      const top = document.createElement("div");
      top.className = "vocab-card-top";
      const word = document.createElement("span");
      word.className = "vocab-word";
      word.textContent = item.word;
      top.appendChild(word);
      card.append(top, buildMetaRow(item));

      if (item.roots) {
        const roots = document.createElement("div");
        roots.className = "vocab-roots";
        roots.textContent = item.roots;
        card.appendChild(roots);
      }
      if (item.meaning) {
        const meaning = document.createElement("div");
        meaning.className = "vocab-meaning";
        meaning.textContent = item.meaning;
        card.appendChild(meaning);
      }
      if (item.example) {
        const ex = document.createElement("p");
        ex.className = "vocab-example";
        ex.textContent = item.example;
        card.appendChild(ex);
      }
      if (item.source_doc_id || item.source_quote) {
        const srcRow = document.createElement("div");
        srcRow.className = "vocab-source";
        const quoteSpan = document.createElement("span");
        quoteSpan.className = "vocab-source-quote";
        quoteSpan.textContent = item.source_quote ? `来源：${item.source_quote}` : "来自阅读资料";
        quoteSpan.title = item.source_quote || "";
        srcRow.appendChild(quoteSpan);
        if (item.source_doc_id) {
          const link = document.createElement("a");
          link.className = "vocab-source-link";
          link.href = `/?doc=${encodeURIComponent(item.source_doc_id)}`;
          link.textContent = "查看原文";
          srcRow.appendChild(link);
        }
        card.appendChild(srcRow);
      }

      const actions = document.createElement("div");
      actions.className = "vocab-actions";
      const masterBtn = document.createElement("button");
      masterBtn.type = "button";
      masterBtn.className = "btn btn-small btn-quiet";
      masterBtn.textContent = item.mastered ? "再复习" : "已掌握";
      masterBtn.addEventListener("click", () => toggleMastered(item));
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-small btn-quiet";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", () => removeItem(item));
      actions.append(masterBtn, delBtn);
      card.appendChild(actions);
      listEl.appendChild(card);
    }
  }

  function render() {
    const items = filteredItems();
    const todoCount = allItems.filter((x) => !x.mastered).length;
    setStatus(`共 ${allItems.length} 词 · 待复习 ${todoCount} 词`);
    if (deckEl) deckEl.hidden = !deckMode;
    if (listEl) listEl.hidden = deckMode;
    if (deckMode) renderDeck(items);
    else renderList(items);
  }

  async function loadVocab() {
    setStatus("正在读取词汇本…");
    try {
      const res = await fetch("/api/vocab");
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "读取词库失败");
      allItems = Array.isArray(data.items) ? data.items : [];
      loadedOnce = true;
      render();
    } catch (err) {
      setStatus(err.message || "读取词库失败", true);
    }
  }

  function switchTool(name, { syncUrl = true } = {}) {
    const isVocab = name === "vocab";
    tabs.forEach((btn) => {
      const active = btn.dataset.toolTab === name;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    navToolLinks.forEach((link) => {
      if (link.dataset.navTool === name) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    if (fnSection) fnSection.hidden = isVocab;
    if (vocabSection) vocabSection.hidden = !isVocab;
    if (syncUrl && window.history?.replaceState) {
      const url = new URL(window.location.href);
      if (isVocab) url.searchParams.set("tab", "vocab");
      else url.searchParams.delete("tab");
      window.history.replaceState(null, "", url.toString());
    }
    if (isVocab && !loadedOnce) loadVocab();
  }

  tabs.forEach((btn) => {
    btn.addEventListener("click", () => switchTool(btn.dataset.toolTab));
  });
  navToolLinks.forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      switchTool(link.dataset.navTool || "function");
    });
  });

  // 卡片背诵快捷键：空格翻面、左右方向键切词
  document.addEventListener("keydown", (event) => {
    if (!deckMode || vocabSection?.hidden) return;
    if (event.target && ["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) return;
    const items = filteredItems();
    if (!items.length) return;
    if (event.code === "Space") {
      event.preventDefault();
      deckRevealed = !deckRevealed;
      render();
    } else if (event.key === "ArrowLeft" && deckIndex > 0) {
      event.preventDefault();
      deckIndex -= 1;
      deckRevealed = false;
      render();
    } else if (event.key === "ArrowRight" && deckIndex < items.length - 1) {
      event.preventDefault();
      deckIndex += 1;
      deckRevealed = false;
      render();
    }
  });

  filterBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      filter = btn.dataset.vocabFilter || "all";
      filterBtns.forEach((b) => b.classList.toggle("is-active", b === btn));
      deckIndex = 0;
      deckRevealed = false;
      render();
    });
  });

  modeBtn?.addEventListener("click", () => {
    deckMode = !deckMode;
    deckRevealed = false;
    modeBtn.setAttribute("aria-pressed", String(deckMode));
    modeBtn.textContent = deckMode ? "列表视图" : "卡片背诵";
    render();
  });

  addForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = (inputEl?.value || "").trim();
    if (!text) {
      setStatus("请先输入英文单词、短语或例句", true);
      inputEl?.focus();
      return;
    }
    if (extractBtn) {
      extractBtn.disabled = true;
      extractBtn.textContent = "解析中…";
    }
    setStatus("AI 正在拆解词根、音标、词性与释义…");
    try {
      const res = await fetch("/api/vocab/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "AI 拆词失败");
      allItems = Array.isArray(data.items) ? data.items : allItems;
      if (inputEl) inputEl.value = "";
      render();
      const addedCount = Array.isArray(data.added) ? data.added.length : 0;
      setStatus(`已添加 ${addedCount} 个词条 · 共 ${allItems.length} 词`);
    } catch (err) {
      setStatus(err.message || "AI 拆词失败", true);
    } finally {
      if (extractBtn) {
        extractBtn.disabled = false;
        extractBtn.textContent = "+ 添加单词";
      }
    }
  });

  if (new URLSearchParams(window.location.search).get("tab") === "vocab") {
    switchTool("vocab", { syncUrl: false });
  }
})();
