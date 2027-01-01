/* Funkcje AI. Bez włączonej konfiguracji elementy zostają ukryte. */

let aiStatus = { enabled: false };
let aiCardTeryt = null;
let aiHistory = [];

function renderAiMarkdown(text) {
  if (window.RadarMarkdown?.renderAiMarkdown) return window.RadarMarkdown.renderAiMarkdown(text);
  return escapeHtml(text);
}

function renderAiInline(text) {
  if (window.RadarMarkdown?.renderAiInline) return window.RadarMarkdown.renderAiInline(text);
  return escapeHtml(text);
}

async function loadAiStatus() {
  try {
    const response = await fetch("/api/ai/status", { credentials: "same-origin" });
    if (!response.ok) return;
    aiStatus = await response.json();
  } catch {
    aiStatus = { enabled: false };
  }
  const search = document.getElementById("ai-search-form");
  const listingBtn = document.getElementById("listing-ai-btn");
  if (search) search.hidden = !aiStatus.enabled;
  if (listingBtn) listingBtn.hidden = !aiStatus.enabled;
  if (aiStatus.enabled) {
    window.RadarVoice?.attachDictation(document.getElementById("ai-search-query"), "Podyktuj pytanie");
    window.RadarVoice?.attachDictation(document.querySelector("#listing-form textarea[name='text']"), "Podyktuj pytanie");
  }
  bindAiCard(window.currentReport || null);
}

function bindAiCard(report) {
  const summaryEl = document.getElementById("ai-summary");
  const chatEl = document.getElementById("ai-chat");
  if (!summaryEl || !chatEl) return;
  if (!aiStatus.enabled || !report || !report.teryt) {
    summaryEl.hidden = true;
    chatEl.hidden = true;
    return;
  }
  if (aiCardTeryt !== report.teryt) aiHistory = [];
  aiCardTeryt = report.teryt;
  summaryEl.hidden = false;
  chatEl.hidden = false;
  if (report.ai_summary) {
    summaryEl.innerHTML = `<h3>Podsumowanie</h3><div class="ai-md">${renderAiMarkdown(report.ai_summary)}</div>`;
    window.RadarVoice?.attachListen(summaryEl, () => report.ai_summary || "");
  } else {
    summaryEl.innerHTML = `<h3>Podsumowanie</h3><button type="button" class="filterbtn" id="ai-summary-btn">Podsumuj prostym językiem</button><p id="ai-summary-status" class="note" hidden></p>`;
    document.getElementById("ai-summary-btn")?.addEventListener("click", () => requestAiSummary(report.teryt));
  }
  chatEl.innerHTML = `
    <h3>Zapytaj o działkę</h3>
    <p class="note">Odpowiedź korzysta tylko z danych tej karty i nie zastępuje dokumentów z gminy.</p>
    <div class="ai-hints">
      <button type="button" data-ai-hint="Czy na tej działce widać przeszkody dla podziału?">Przeszkody dla podziału</button>
      <button type="button" data-ai-hint="Co karta mówi o planie i strefach?">Plan i strefy</button>
      <button type="button" data-ai-hint="Jak cena z RCN wygląda przy tej działce?">Cena z RCN</button>
    </div>
    <div id="ai-chat-log" class="ai-chat-log" aria-live="polite"></div>
    <form id="ai-chat-form">
      <label class="field">Pytanie
        <input id="ai-chat-input" maxlength="2000" placeholder="Pytanie o dane tej działki" />
      </label>
      <button type="submit" class="filterbtn accent">Zapytaj</button>
    </form>
    <p id="ai-chat-status" class="note" hidden></p>`;
  window.RadarVoice?.attachDictation(document.getElementById("ai-chat-input"), "Podyktuj pytanie");
  chatEl.querySelectorAll("[data-ai-hint]").forEach((button) => {
    button.addEventListener("click", () => {
      const input = document.getElementById("ai-chat-input");
      if (input) input.value = button.getAttribute("data-ai-hint") || "";
      document.getElementById("ai-chat-form")?.requestSubmit();
    });
  });
  document.getElementById("ai-chat-form")?.addEventListener("submit", sendAiQuestion);
}

async function requestAiSummary(teryt) {
  const summaryEl = document.getElementById("ai-summary");
  const status = document.getElementById("ai-summary-status");
  if (status) {
    status.hidden = false;
    status.textContent = "Trwa przygotowanie podsumowania.";
  }
  try {
    const response = await fetch("/api/ai/summary", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ teryt }),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || "Podsumowanie jest teraz niedostępne.");
    if (summaryEl) {
      summaryEl.innerHTML = `<h3>Podsumowanie</h3><div class="ai-md">${renderAiMarkdown(body.summary || "")}</div>`;
      window.RadarVoice?.attachListen(summaryEl, () => body.summary || "");
    }
  } catch (error) {
    if (status) status.textContent = error.message;
  }
}

async function sendAiQuestion(event) {
  event.preventDefault();
  const input = document.getElementById("ai-chat-input");
  const log = document.getElementById("ai-chat-log");
  const status = document.getElementById("ai-chat-status");
  const question = (input && input.value.trim()) || "";
  if (!question || !aiCardTeryt || !log) return;
  const userLine = document.createElement("p");
  userLine.innerHTML = `<b>Pytanie.</b> ${escapeHtml(question)}`;
  log.appendChild(userLine);
  const answer = document.createElement("div");
  answer.className = "ai-chat-answer";
  answer.innerHTML = "<p><b>Odpowiedź.</b></p>";
  log.appendChild(answer);
  if (input) input.value = "";
  try {
    const response = await fetch("/api/ai/chat", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ teryt: aiCardTeryt, message: question, history: aiHistory.slice(-6) }),
    });
    if (!response.ok || !response.body) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || "Nie udało się uzyskać odpowiedzi.");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let text = "";
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";
      for (const part of parts) {
        const line = part.replace(/^data:\s*/, "");
        if (!line) continue;
        const payload = JSON.parse(line);
        if (payload.error) throw new Error(payload.error);
        if (payload.delta) {
          text += payload.delta;
          answer.innerHTML = `<p><b>Odpowiedź.</b></p><div class="ai-md">${renderAiMarkdown(text)}</div>`;
        }
      }
    }
    aiHistory.push({ role: "user", content: question.slice(0, 800) });
    if (text) aiHistory.push({ role: "assistant", content: text.slice(0, 800) });
    aiHistory = aiHistory.slice(-6);
    if (text) window.RadarVoice?.attachListen(answer, () => text);
    if (status) status.hidden = true;
  } catch (error) {
    if (status) {
      status.hidden = false;
      status.textContent = error.message;
    }
  }
}

function applyRecognizedFilters(filters) {
  const form = document.getElementById("filters");
  if (!form || !filters) return;
  const setValue = (name, value) => {
    const field = form.elements.namedItem(name);
    if (field && "value" in field) field.value = value == null ? "" : String(value);
  };
  setValue("min_area", filters.min_area);
  setValue("max_area", filters.max_area);
  setValue("max_price_m2", filters.max_price_m2);
  setValue("min_neighbors", filters.min_neighbors);
  setValue("commune", filters.commune);
  setValue("county", filters.county);
  setValue("radius_km", filters.radius_km);
  ["only_no_mpzp", "exclude_soil_1_3", "require_road", "near_forest", "require_power"].forEach((name) => {
    const field = form.elements.namedItem(name);
    if (field && "checked" in field) field.checked = Boolean(filters[name]);
  });
}

document.getElementById("ai-search-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = document.getElementById("ai-search-query")?.value.trim() || "";
  const status = document.getElementById("ai-search-status");
  const notes = document.getElementById("ai-search-notes");
  if (!query) return;
  if (status) {
    status.hidden = false;
    status.textContent = "Trwa rozpoznawanie filtrów.";
  }
  try {
    const response = await fetch("/api/ai/search", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query }),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || "Nie udało się rozpoznać filtrów.");
    applyRecognizedFilters(body.filters || {});
    if (notes) {
      const items = (body.filters && body.filters.notes) || [];
      notes.hidden = items.length === 0;
      notes.innerHTML = items.map((item) => `<li>${renderAiInline(item)}</li>`).join("");
    }
    if (status) status.textContent = "Rozpoznane filtry można poprawić przed filtrowaniem listy.";
  } catch (error) {
    if (status) status.textContent = error.message;
  }
});

document.getElementById("listing-ai-btn")?.addEventListener("click", async () => {
  const form = document.getElementById("listing-form");
  const result = document.getElementById("listing-ai-result");
  if (!form || !result) return;
  result.hidden = false;
  result.textContent = "Trwa odczyt ogłoszenia.";
  try {
    const response = await fetch("/api/ai/listing", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: form.url.value.trim() || null,
        text: form.text.value.trim() || null,
      }),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || "Nie udało się odczytać ogłoszenia.");
    if (body.need_text) {
      result.textContent = body.message;
      return;
    }
    const extracted = body.extracted || {};
    const spoken = [
      body.message || body.assessment || "",
      extracted.location_text ? `Lokalizacja: ${extracted.location_text}` : "Lokalizacja: brak danych",
      extracted.teryt ? `TERYT: ${extracted.teryt}` : "TERYT: brak danych",
      extracted.area_m2 ? `Powierzchnia: ${extracted.area_m2} m²` : "Powierzchnia: brak danych",
      extracted.price_pln ? `Cena: ${extracted.price_pln} zł` : "Cena: brak danych",
    ].join(" ");
    const facts = [
      extracted.location_text ? `Lokalizacja: ${extracted.location_text}` : "Lokalizacja: brak danych",
      extracted.teryt ? `TERYT: ${extracted.teryt}` : "TERYT: brak danych",
      extracted.area_m2 ? `Powierzchnia: ${extracted.area_m2} m²` : "Powierzchnia: brak danych",
      extracted.price_pln ? `Cena: ${extracted.price_pln} zł` : "Cena: brak danych",
    ];
    result.innerHTML = `<div class="ai-md">${renderAiMarkdown(body.message || body.assessment || "")}</div><p>${facts.map((item) => escapeHtml(item)).join("<br>")}</p>`;
    window.RadarVoice?.attachListen(result, () => spoken);
  } catch (error) {
    result.textContent = error.message;
  }
});

loadAiStatus();
