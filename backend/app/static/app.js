const statusEl = document.getElementById("status");
const statusTextEl = document.getElementById("status-text");
const statusProgressEl = document.getElementById("status-progress");
const statusProgressBarEl = document.getElementById("status-progress-bar");
const cardEl = document.getElementById("card");
const listEl = document.getElementById("parcel-list");
const queryEl = document.getElementById("query");
const searchBtn = document.getElementById("search-btn");
const searchClearBtn = document.getElementById("search-clear");
const emptyEl = document.getElementById("empty");
const emptyDismissBtn = document.getElementById("empty-dismiss");
const SEARCH_HINT_KEY = "radar-gruntow-search-hint-dismissed";
const DEVICE_ID_KEY = "rg_device_id";
const PARCEL_FETCH_ERROR = "Nie udało się pobrać danych działki. Warto spróbować ponownie za chwilę.";
const GENERIC_FETCH_ERROR = "Nie udało się pobrać danych. Warto spróbować ponownie za chwilę.";

const money = new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 0 });
const rateFmt = new Intl.NumberFormat("pl-PL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const areaFmt = new Intl.NumberFormat("pl-PL", { maximumFractionDigits: 0 });
const pctFmt = new Intl.NumberFormat("pl-PL", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
let offerToken = 0;

const map = new maplibregl.Map({
  container: "map",
  style: {
    version: 8,
    sources: {
      osm: {
        type: "raster",
        tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
        tileSize: 256,
        attribution: "© OpenStreetMap",
      },
    },
    layers: [{ id: "osm", type: "raster", source: "osm" }],
  },
  center: [20.98, 52.12],
  zoom: 8,
});
map.addControl(new maplibregl.NavigationControl(), "top-left");

const overlayState = {
  gmina: null,
  layers: {},
  opacity: 0.62,
};
let layerContextToken = 0;
let flipPreviewTimer = 0;
let layerMoveTimer = 0;
let parcelZoneCount = 0;
let parcelFetchController = null;
let parcelFetchSeq = 0;
let parcelSearchBusy = false;
let regionsPayload = null;
let progressTimer = 0;
let progressHideTimer = 0;
let progressValue = 0;

map.on("load", () => {
  map.addSource("parcel", { type: "geojson", data: emptyCollection() });
  map.addSource("parcel-zones", { type: "geojson", data: emptyCollection() });
  map.addLayer({
    id: "parcel-fill",
    type: "fill",
    source: "parcel",
    paint: { "fill-color": "#f0b4a8", "fill-opacity": 0.35 },
  });
  addParcelZoneLayers();
  map.addLayer({
    id: "parcel-line",
    type: "line",
    source: "parcel",
    paint: { "line-color": "#1e293b", "line-width": 2.8 },
  });
  bindLayerSwitcher();
  refreshMapLayers();
  loadList();
  loadSavedOpportunityThreshold().finally(() => {
    const listingThreshold = document.getElementById("listing-min-discount");
    if (listingThreshold && !opportunityThresholdChosen) listingThreshold.value = String(opportunityThreshold);
    loadTenders();
    loadListings();
    loadPlanChanges();
    loadPlanWatchSettings();
  });
});

map.on("moveend", () => {
  clearTimeout(layerMoveTimer);
  layerMoveTimer = setTimeout(() => refreshMapLayers(), 400);
});

map.on("click", (event) => {
  revealMobileMap();
  runAnalyze({ lon: event.lngLat.lng, lat: event.lngLat.lat });
});

document.getElementById("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  revealMobileMap();
  runAnalyze({ query: queryEl.value.trim() });
});

function searchHintDismissed() {
  try {
    return localStorage.getItem(SEARCH_HINT_KEY) === "1";
  } catch {
    return false;
  }
}

function persistSearchHintDismissed() {
  try {
    localStorage.setItem(SEARCH_HINT_KEY, "1");
  } catch {
    /* localStorage może być niedostępne */
  }
}

function hideSearchHint(persist) {
  if (emptyEl) emptyEl.hidden = true;
  if (persist) persistSearchHintDismissed();
}

function showSearchHintIfNeeded() {
  if (!emptyEl) return;
  emptyEl.hidden = searchHintDismissed();
}

if (emptyDismissBtn) {
  emptyDismissBtn.addEventListener("click", () => hideSearchHint(true));
}
showSearchHintIfNeeded();

queryEl.addEventListener("input", syncSearchClear);
searchClearBtn.addEventListener("click", clearSearch);
syncSearchClear();

document.getElementById("filters").addEventListener("submit", (event) => {
  event.preventDefault();
  loadList();
  closeFiltersSheet();
});

document.getElementById("subscribe-form").addEventListener("submit", submitSubscriber);
const subscriberTokenKey = "radar-gruntow-token";
let currentAccount = null;
bindAuthPanel();
syncDeviceId().then(() => refreshAuth()).then(() => refreshSubscription()).then(() => handlePaymentReturn()).then(() => showActivationResult());
bindNewsletterPanel();
bindListingsPanel();
bindMarketPanel();
bindPlansPanel();
loadMarketWatch();
bindPlanChangesPanel();
loadRegions();

function parcelQueryUrl(path, teryt) {
  return path + "?teryt=" + encodeURIComponent(teryt);
}

function looksLikeHtml(text) {
  const sample = String(text || "").trim().slice(0, 240).toLowerCase();
  return sample.startsWith("<!doctype") || sample.startsWith("<html") || sample.startsWith("<");
}

function safeUiMessage(message, fallback) {
  const text = String(message || "").trim();
  if (
    !text
    || looksLikeHtml(text)
    || /unexpected token|is not valid json|_ssl\.c|handshake operation|traceback|httpsconnection|timed out/i.test(text)
  ) {
    return fallback;
  }
  return text;
}

async function readApiJson(response, fallbackMessage) {
  const fallback = fallbackMessage || GENERIC_FETCH_ERROR;
  const contentType = String(response.headers.get("content-type") || "").toLowerCase();
  let text = "";
  try {
    text = await response.text();
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    throw new Error(fallback);
  }
  if (looksLikeHtml(text) || (text && contentType && !contentType.includes("json") && !contentType.includes("javascript"))) {
    throw new Error(fallback);
  }
  let payload = {};
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      throw new Error(fallback);
    }
  }
  if (!response.ok) {
    const detail = payload && payload.detail;
    const message = typeof detail === "string" ? safeUiMessage(detail, fallback) : fallback;
    throw new Error(message);
  }
  return payload;
}

function abortParcelFetch() {
  if (parcelFetchController) {
    parcelFetchController.abort();
    parcelFetchController = null;
  }
}

function beginParcelFetch() {
  abortParcelFetch();
  parcelFetchController = new AbortController();
  parcelFetchSeq += 1;
  parcelSearchBusy = true;
  syncSearchClear();
  return { controller: parcelFetchController, seq: parcelFetchSeq };
}

function finishParcelFetch(seq) {
  if (seq !== parcelFetchSeq) return false;
  parcelFetchController = null;
  parcelSearchBusy = false;
  syncSearchClear();
  return true;
}

function syncSearchClear() {
  const hasText = Boolean(queryEl.value.trim());
  const visible = hasText || parcelSearchBusy;
  searchClearBtn.hidden = !visible;
  searchClearBtn.setAttribute(
    "aria-label",
    parcelSearchBusy ? "Anuluj wyszukiwanie" : "Wyczyść wyszukiwanie",
  );
}

function clearSearch() {
  abortParcelFetch();
  parcelFetchSeq += 1;
  parcelSearchBusy = false;
  queryEl.value = "";
  stopParcelProgress(true);
  setBusy(false, "");
  hideCard();
  syncSearchClear();
  queryEl.focus();
}

function setProgress(value) {
  progressValue = Math.max(0, Math.min(100, value));
  if (statusProgressBarEl) statusProgressBarEl.style.width = progressValue + "%";
}

function startParcelProgress() {
  clearTimeout(progressHideTimer);
  clearInterval(progressTimer);
  statusEl.classList.add("loading");
  statusProgressEl.hidden = false;
  setProgress(8);
  progressTimer = setInterval(() => {
    if (progressValue >= 90) return;
    const step = Math.max(0.6, (90 - progressValue) * 0.08);
    setProgress(Math.min(90, progressValue + step));
  }, 220);
}

function stopParcelProgress(immediate) {
  clearInterval(progressTimer);
  progressTimer = 0;
  statusEl.classList.remove("loading");
  if (immediate) {
    clearTimeout(progressHideTimer);
    statusProgressEl.hidden = true;
    setProgress(0);
    return;
  }
  setProgress(100);
  clearTimeout(progressHideTimer);
  progressHideTimer = setTimeout(() => {
    statusProgressEl.hidden = true;
    setProgress(0);
  }, 220);
}

async function runAnalyze(body) {
  const { controller, seq } = beginParcelFetch();
  setBusy(true, "Trwa pobieranie danych", false, { progress: true });
  hideCard();
  try {
    const response = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      credentials: "same-origin",
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    const payload = await readApiJson(response, PARCEL_FETCH_ERROR);
    if (seq !== parcelFetchSeq) return;
    if (payload.candidates) {
      showCandidates(payload.candidates);
      stopParcelProgress(false);
      setBusy(false, "Jest więcej niż jedna działka o tym numerze. Wybierz właściwą.");
      finishParcelFetch(seq);
      return;
    }
    showReport(payload);
    stopParcelProgress(false);
    setBusy(false, `Zapisano ${payload.teryt}.`);
    finishParcelFetch(seq);
    loadList(payload.teryt);
    refreshMapLayers(payload.teryt);
  } catch (error) {
    if ((error && error.name === "AbortError") || seq !== parcelFetchSeq) return;
    stopParcelProgress(true);
    setBusy(false, safeUiMessage(error.message, PARCEL_FETCH_ERROR), true);
    finishParcelFetch(seq);
  }
}

function showCandidates(candidates) {
  revealMobileMap();
  cardEl.hidden = false;
  hideSearchHint(true);
  cardEl.scrollTop = 0;
  cardEl.innerHTML = `<h2>Wybierz działkę</h2><div class="candidates"></div>`;
  parcelSheetMeta = { name: "Wybierz działkę", figure: `${candidates.length} poz.` };
  mountParcelSheet();
  const box = cardEl.querySelector(".candidates");
  candidates.forEach((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.innerHTML = `<strong>${escapeHtml(item.teryt)}</strong><br>${escapeHtml(item.precinct || "")}, ${escapeHtml(item.commune || "")}, nr ${escapeHtml(item.parcel_number || "")}`;
    button.addEventListener("click", () => {
      queryEl.value = item.teryt;
      revealMobileMap();
      runAnalyze({ query: item.teryt });
    });
    box.appendChild(button);
  });
}

function parcelFitPadding() {
  if (isMobileLayout()) {
    const cardOpen = cardEl && !cardEl.hidden;
    const collapsed = cardOpen && cardEl.classList.contains("is-collapsed");
    let bottom = 36;
    if (cardOpen && collapsed) bottom = 88;
    else if (cardOpen) bottom = Math.round(Math.min(window.innerHeight * 0.42, 280));
    return { top: 56, bottom, left: 28, right: 28 };
  }
  const cardOpen = cardEl && !cardEl.hidden;
  const collapsed = cardOpen && parcelSheetCollapsed;
  const right = cardOpen ? (collapsed ? 80 : 430) : 48;
  return { top: 48, bottom: 56, left: 64, right };
}

function showReport(report) {
  revealMobileMap();
  cardEl.hidden = false;
  hideSearchHint(true);
  cardEl.scrollTop = 0;
  if (report.teryt) queryEl.value = report.teryt;
  cardEl.innerHTML = renderCard(report);
  window.currentReport = report;
  if (typeof bindAiCard === "function") bindAiCard(report);
  parcelSheetMeta = parcelSheetSummaryFromReport(report);
  mountParcelSheet();
  bindOffer(report);
  bindPlanWatch(report);
  bindParcelPdf(report);
  loadParcelPlanContext(report);
  if (report.geojson && map.getSource("parcel")) {
    map.getSource("parcel").setData(report.geojson);
    const bounds = bbox(report.geojson);
    if (bounds) {
      map.fitBounds(bounds, { padding: parcelFitPadding(), maxZoom: 17, duration: 700 });
    }
  }
  showParcelZones(report);
}

function renderCard(report) {
  const area = report.area || {};
  const shape = report.shape || {};
  const soil = report.soil || {};
  const road = report.road || {};
  const neighbors = report.neighbors || {};
  const utilities = report.utilities || {};
  const valuation = report.valuation || {};
  const ewid = area.ewid_m2 != null ? `${areaFmt.format(area.ewid_m2)}\u00a0m²` : "brak danych";
  const geom = area.geom_m2 != null ? `${areaFmt.format(area.geom_m2)}\u00a0m²` : "brak danych";
  const place = [report.commune, report.county, report.voivodeship].filter(Boolean).join(", ");
  return `
    <p class="kicker">TERYT ${escapeHtml(report.teryt || "")}</p>
    <h2>${escapeHtml(report.parcel_number || "działka")} · ${escapeHtml(report.precinct || "")}</h2>
    <p class="place">${escapeHtml(place)}</p>
    <div class="watch-row">
      <button type="button" class="filterbtn" id="watch-parcel-btn">Obserwuj</button>
      <button type="button" class="filterbtn" id="watch-gmina-btn">Obserwuj gminę</button>
    </div>
    <p id="watch-parcel-status" class="note" hidden></p>
    <div id="parcel-plan-context"></div>
    <div id="ai-summary" class="ai-summary" hidden></div>
    ${renderVerdict(report.verdict)}
    <div class="metrics">
      <div class="metric"><b>${ewid}</b><span>powierzchnia ewidencyjna</span></div>
      <div class="metric"><b>${geom}</b><span>powierzchnia z geometrii</span></div>
      <div class="metric"><b>${shape.min_width_m != null ? shape.min_width_m + " m" : "brak danych"}</b><span>węższy bok prostokąta</span></div>
      <div class="metric"><b>${shape.compactness != null ? String(shape.compactness).replace(".", ",") : "brak danych"}</b><span>${escapeHtml(shape.compactness_label || "zwartość kształtu")}</span></div>
    </div>
    <div class="chips">
      ${chipBool(road.direct_public_road_access, "styk z drogą", "brak styku z drogą", true)}
      ${chipCount(neighbors.count)}
      ${chipSoil(soil)}
      ${chipMpzp(report.mpzp)}
      ${chipPlan(report.plan_ogolny)}
      ${chipBool(report.flood && report.flood.value, "strefa powodzi", "poza próbką powodzi", false)}
      ${chipNatura(report.natura)}
      ${chipBool(report.kowr && report.kowr.value, "w zasobie KOWR", "poza zasobem KOWR", false)}
    </div>
    ${zoningSummary(report.zoning)}
    ${valuationHero(valuation, report)}
    ${offerBlock(report)}
    ${renderFlip(report.flip)}
    ${renderSubdivision(report.subdivision)}
    <p class="geolink"><a class="link" href="${escapeAttr(report.geoportal_url)}" target="_blank" rel="noreferrer">Otwórz w Geoportalu</a></p>
    ${section("Kształt", `<p>${escapeHtml(sentence(shape.width_label || ""))}</p><p class="note">Zwarty kwadrat ma wskaźnik około 0,785. Wąski pas spada poniżej 0,25. Szerokość to krótszy bok najmniejszego obróconego prostokąta, nie pomiar frontu w terenie.</p>`)}
    ${section("Gleba (EGiB przez KIEG)", soilBlock(soil, area))}
    ${section("Planowanie", planBlock(report))}
    ${zoningBlock(report.zoning)}
    ${section("Droga i sąsiedztwo", roadBlock(road, neighbors))}
    ${surroundingsSection(report.surroundings)}
    ${section("Uzbrojenie terenu", utilitiesBlock(utilities))}
    ${section("Powódź i przyroda", `<p>${escapeHtml((report.flood && report.flood.note) || "brak danych")}</p><p>${escapeHtml((report.natura && report.natura.note) || "brak danych")}</p><p>${escapeHtml((report.kowr && report.kowr.note) || "")}</p>`)}
    ${valuationDetails(valuation, report)}
    ${section("Skąd są te dane", sourcesBlock(report.sources || []))}
    <div id="ai-chat" class="ai-chat" hidden></div>
    ${reportPdfBlock(report)}
  `;
}

function reportPdfBlock(report) {
  if (!report || !report.teryt) return "";
  return `<div class="plan-actions">
    <button type="button" class="filterbtn" id="parcel-pdf-btn">Pobierz raport PDF — 39 zł</button>
    <p class="note">Plan Pro zawiera raporty PDF bez dodatkowej opłaty. Po płatności raport zostaje na koncie.</p>
    <p id="parcel-pdf-status" class="note" hidden></p>
  </div>`;
}

function utilitiesBlock(utilities) {
  const gesut = utilities.gesut || {};
  const networks = gesut.networks || {};
  const labels = {
    crosses: "przecina działkę",
    boundary: "wzdłuż granicy, do 5 m",
    nearby: "w pobliżu, do 100 m",
    none: "nie znaleziono w promieniu 100 m",
    unavailable: "dane niedostępne",
  };
  if (!gesut.available) {
    return `<p>${escapeHtml(utilities.power_note || gesut.note || "Uzbrojenie terenu: brak danych.")}</p>
      <p class="note">Źródło zapasowe: OpenStreetMap. ${escapeHtml(gesut.disclaimer || utilities.note || "")}</p>`;
  }
  const missing = [];
  const rows = Object.keys(networks).map((key) => {
    const item = networks[key] || {};
    if (item.status === "none") {
      missing.push(item.label || key);
      return "";
    }
    const dist = item.distance_m != null ? `${item.distance_m}\u00a0m` : "—";
    const attr = item.attributes && (item.attributes.summary || item.attributes.label) ? (item.attributes.summary || item.attributes.label) : "brak atrybutu";
    return `<tr><td>${escapeHtml(item.label || key)}</td><td>${escapeHtml(labels[item.status] || item.status || "")}</td><td>${escapeHtml(dist)}</td><td>${escapeHtml(attr)}</td></tr>`;
  }).join("");
  return `<p>${escapeHtml(utilities.power_note || "")}</p>
    <div class="table-wrap"><table><thead><tr><th>Sieć</th><th>Położenie</th><th>Odległość</th><th>Atrybut</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${missing.length ? `<p>Nie znaleziono: ${escapeHtml(missing.join(", "))}.</p>` : ""}
    <p class="note">Źródło: ${escapeHtml(gesut.source || "KIUT / GESUT")}. ${escapeHtml(gesut.disclaimer || "")}</p>`;
}

function soilBlock(soil, area) {
  if (!soil.raw && soil.has_protected_soil_1_3 == null) {
    return "<p>brak danych o klasie bonitacyjnej.</p>";
  }
  const protectedText = soil.has_protected_soil_1_3 == null
    ? "brak danych"
    : soil.has_protected_soil_1_3 ? "tak — jest klasa I, II albo III" : "nie widać klas I–III w oznaczeniu konturu";
  return `<p>Kontur: <strong>${escapeHtml(String(soil.raw || "brak danych").replace(/,\s*/g, ", "))}</strong></p>
    <p>Klasy: ${escapeHtml((soil.classes || []).join(", ") || "brak danych")}</p>
    <p>Grunty chronione I–III: <strong>${protectedText}</strong></p>
    <p class="note">Grupa rejestrowa: ${escapeHtml(area.registry_group || "brak danych")}. Powierzchnia ewidencyjna bywa zaokrąglona do ara i może różnić się od geometrii.</p>`;
}

function planBlock(report) {
  const mpzp = report.mpzp || {};
  const plan = report.plan_ogolny || {};
  const zoning = report.zoning || {};
  const mpzpValue = mpzp.has_mpzp == null ? "brak danych" : mpzp.has_mpzp ? `jest obiekt${mpzp.symbol ? " (" + mpzp.symbol + ")" : ""}` : "nie znaleziono wektorowego MPZP";
  const ouz = plan.in_ouz == null
    ? "nie sprawdzono"
    : plan.in_ouz
      ? (zoning.ouz_m2 != null
        ? `tak — ${areaFmt.format(zoning.ouz_m2)}\u00a0m² działki jest w obszarze uzupełnienia zabudowy`
        : "tak — działka przecina obszar uzupełnienia zabudowy")
      : "działka jest poza obszarem uzupełnienia zabudowy";
  const planState = plan.in_ouz == null && !(plan.zones && plan.zones.length)
    ? "nie sprawdzono"
    : (plan.symbol ? `strefy: ${plan.symbol}` : "jest strefa planu ogólnego");
  return `<p>MPZP: <strong>${escapeHtml(mpzpValue)}</strong></p><p class="note">${escapeHtml(mpzp.note || "")}</p>
    <p>Plan ogólny: <strong>${escapeHtml(planState)}</strong></p>
    <p>Obszar uzupełnienia zabudowy: <strong>${escapeHtml(ouz)}</strong>${plan.symbol ? " · " + escapeHtml(plan.symbol) : ""}</p>
    <p class="note">${escapeHtml(plan.note || "")} Aplikacja nie twierdzi, że działka dostanie warunki zabudowy.</p>`;
}

function zoningSummary(zoning) {
  const item = zoning || {};
  if (!item.available) {
    return `<p class="note">Podział stref: brak danych. ${escapeHtml(item.note || "Gminny WFS planu nie odpowiedział.")}</p>`;
  }
  if (!item.split) {
    return `<p class="note">${escapeHtml(item.note || "Plan nie pokazuje mieszanego przeznaczenia na tej działce.")}</p>`;
  }
  return `<div class="metrics zoning-metrics" id="zoning-summary">
      <div class="metric zone-tile zone-building"><b>${areaFmt.format(item.building_m2)}\u00a0m²</b><span>${zoneDot("building")}strefa budowlana</span></div>
      <div class="metric zone-tile zone-farm"><b>${areaFmt.format(item.agricultural_m2)}\u00a0m²</b><span>${zoneDot("farm")}strefa rolna / niebudowlana</span></div>
      <div class="metric zone-tile zone-road"><b>${areaFmt.format(item.road_m2)}\u00a0m²</b><span>${zoneDot("road")}droga</span></div>
      <div class="metric zone-tile zone-ouz"><b>${areaFmt.format(item.ouz_m2 || 0)}\u00a0m²</b><span>${zoneDot("ouz")}OUZ${item.ouz_pct != null ? " · " + pctFmt.format(item.ouz_pct) + "%" : ""}</span></div>
    </div>`;
}

function zoningBlock(zoning) {
  const item = zoning || {};
  if (!item.available) {
    return section("Podział stref na działce", `<p>brak danych</p><p class="note">${escapeHtml(item.note || "Nie pobrano gminnego WFS planu ogólnego ani MPZP. Strefy nie są podstawiane z głowy.")}</p>`);
  }
  const rows = (item.zones || []).map((zone) => {
    const kind = zoneKindFromClass(zone.class);
    const klass = kind === "building" ? "zone-building" : kind === "road" ? "zone-road" : kind === "ouz" ? "zone-ouz" : kind === "farm" ? "zone-farm" : "";
    return `<tr>
      <td class="${klass}">${zoneDot(kind)}${escapeHtml(zone.code || zone.symbol || "strefa")}</td>
      <td>${escapeHtml(zone.description || zone.class_label || "")}</td>
      <td>${zone.area_m2 != null ? areaFmt.format(zone.area_m2) : ""}</td>
      <td>${zone.pct != null ? pctFmt.format(zone.pct) + "%" : ""}</td>
    </tr>`;
  }).join("");
  const pog = (item.pog_zones || []).map((zone) => `${zone.code || zone.symbol} (${areaFmt.format(zone.area_m2)}\u00a0m²)`).join(", ");
  const mpzp = (item.mpzp_zones || []).map((zone) => `${zone.code} (${areaFmt.format(zone.area_m2)}\u00a0m²)`).join(", ");
  return section("Podział stref na działce", `
    <div class="offer-rows">
      ${offerRow("Strefa budowlana", item.building_m2 != null ? `${areaFmt.format(item.building_m2)}\u00a0m²` : "brak danych", "building")}
      ${offerRow("Strefa rolna / niebudowlana", item.agricultural_m2 != null ? `${areaFmt.format(item.agricultural_m2)}\u00a0m²` : "brak danych", "farm")}
      ${offerRow("Droga", item.road_m2 != null ? `${areaFmt.format(item.road_m2)}\u00a0m²` : "brak danych", "road")}
      ${offerRow("OUZ", item.ouz_m2 != null ? `${areaFmt.format(item.ouz_m2)}\u00a0m² (${pctFmt.format(item.ouz_pct || 0)}%)` : "brak danych", "ouz")}
    </div>
    <p class="note">POG: ${escapeHtml(pog || "brak strefy w WFS")}. MPZP: ${escapeHtml(mpzp || "brak wektora na działce")}.</p>
    <div class="table-wrap"><table class="zone-table">
      <thead><tr><th>Kod</th><th>Opis</th><th>m²</th><th>%</th></tr></thead>
      <tbody>${rows || "<tr><td colspan='4'>brak przecięcia</td></tr>"}</tbody>
    </table></div>
    <p class="note">${escapeHtml(item.note || "")}</p>
  `);
}

function roadBlock(road, neighbors) {
  const dist = road.dist_to_public_road_m != null ? `${road.dist_to_public_road_m}\u00a0m` : "brak danych";
  const name = road.nearest_public_road
    ? `${road.nearest_public_road.name || "bez nazwy"} (${road.nearest_public_road.highway || "droga"})`
    : "brak osi w pobranym otoczeniu";
  const other = road.nearest_other_way
    ? `Inna oś OSM (${road.nearest_other_way.highway || "nieznana"}): ${road.nearest_other_way.distance_m} m.`
    : "";
  const count = neighbors.count == null ? "brak danych" : String(neighbors.count);
  return `<p>Odległość do osi drogi publicznej wg OSM: <strong>${dist}</strong></p>
    <p>Najbliższa: ${escapeHtml(name)}</p>
    <p>${escapeHtml(other)}</p>
    <p class="note">${escapeHtml(road.note || "")}</p>
    <p>Budynki w 100 m: <strong>${count}</strong></p>
    <p class="note">${escapeHtml(neighbors.note || "")}</p>`;
}

function offerBlock(report) {
  const valuation = report.valuation || {};
  const ready = Boolean(valuation.ready && valuation.median_per_m2 != null);
  const hint = ready
    ? `Porównanie z medianą RCN ${rateFmt.format(valuation.median_per_m2)}\u00a0zł/m². Okazja to cena za\u00a0m² co najmniej 30% poniżej tej mediany.`
    : "Porównanie zostanie włączone dopiero przy co najmniej 3 porównywalnych transakcjach. Bez tego rabat nie jest liczony.";
  return `
    <section class="section offer" id="offer">
      <h3>Cena ofertowa</h3>
      <p class="note">${escapeHtml(hint)} Cenę z oferty można wpisać tutaj albo ocenić ogłoszenie w panelu „Ogłoszenia prywatne i alerty”. Portale komercyjne nie są skanowane w tle.</p>
      <form id="offer-form" class="offer-form">
        <label class="field">Cena w zł
          <input name="asking_price_pln" inputmode="decimal" required placeholder="np. 80000" maxlength="18" />
        </label>
        <label class="field">Koszty do odjęcia, zł
          <input name="extra_costs_pln" inputmode="decimal" placeholder="puste = 0" maxlength="18" />
        </label>
        ${mixedRateFields(report)}
        <p class="note">Geodeta, droga, notariusz i odrolnienie. Puste pole to zero: te koszty nie są odejmowane. Wpisana kwota jest założeniem z tego formularza, nie wyceną prac.</p>
        <button type="submit" class="offerbtn">Porównaj z medianą RCN</button>
      </form>
      <div id="offer-result" aria-live="polite"></div>
    </section>`;
}

function bindOffer(report) {
  const form = document.getElementById("offer-form");
  if (!form || !report.teryt) return;
  form.addEventListener("submit", (event) => submitOffer(event, report.teryt));
  form.addEventListener("input", () => scheduleFlipPreview(report.teryt));
  loadOffer(report.teryt);
}

function mixedRateFields(report) {
  const zoning = report.zoning || {};
  if (!zoning.available || !zoning.split) return "";
  const zoneRcn = report.zone_rcn || {};
    const buildingHint = zoneRcn.building && zoneRcn.building.ready
    ? `RCN budowlane: ${rateFmt.format(zoneRcn.building.median_per_m2)}\u00a0zł/m² (${zoneRcn.building.n} ${plural(zoneRcn.building.n, "transakcja", "transakcje", "transakcji")})`
    : "RCN budowlane: brak 5 porównywalnych transakcji";
  const farmHint = zoneRcn.agricultural && zoneRcn.agricultural.ready
    ? `RCN rolne: ${rateFmt.format(zoneRcn.agricultural.median_per_m2)}\u00a0zł/m² (${zoneRcn.agricultural.n} ${plural(zoneRcn.agricultural.n, "transakcja", "transakcje", "transakcji")})`
    : "RCN rolne: brak 5 porównywalnych transakcji";
  return `
        <label class="field zone-field zone-building">${zoneDot("building")}Stawka części budowlanej,\u00a0zł/m²
          <input name="building_rate_per_m2" inputmode="decimal" placeholder="puste = RCN, jeśli jest" maxlength="12" />
        </label>
        <p class="note">${escapeHtml(buildingHint)}. Puste pole zostawia medianę RCN. Wpisana stawka jest założeniem użytkownika.</p>
        <label class="field zone-field zone-farm">${zoneDot("farm")}Stawka części rolnej,\u00a0zł/m²
          <input name="agricultural_rate_per_m2" inputmode="decimal" placeholder="puste = RCN, jeśli jest" maxlength="12" />
        </label>
        <p class="note">${escapeHtml(farmHint)}. Bez mediany i bez wpisu wartość tej części nie jest liczona.</p>`;
}

function scheduleFlipPreview(teryt) {
  clearTimeout(flipPreviewTimer);
  flipPreviewTimer = setTimeout(() => previewFlip(teryt), 250);
}

async function previewFlip(teryt) {
  const form = document.getElementById("offer-form");
  if (!form) return;
  const data = new FormData(form);
  const askingRaw = String(data.get("asking_price_pln") || "").trim();
  const costsRaw = String(data.get("extra_costs_pln") || "").trim();
  const buildingRaw = String(data.get("building_rate_per_m2") || "").trim();
  const farmRaw = String(data.get("agricultural_rate_per_m2") || "").trim();
  const body = {
    teryt,
    extra_costs_pln: costsRaw === "" ? 0 : parsePlNumber(costsRaw) || 0,
  };
  if (askingRaw) body.asking_price_pln = parsePlNumber(askingRaw);
  if (buildingRaw) body.building_rate_per_m2 = parsePlNumber(buildingRaw);
  if (farmRaw) body.agricultural_rate_per_m2 = parsePlNumber(farmRaw);
  try {
    const response = await fetch("/api/flip-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const payload = await readApiJson(response, GENERIC_FETCH_ERROR);
    const flip = document.getElementById("flip");
    if (flip && payload.flip) flip.outerHTML = renderFlip(payload.flip);
  } catch {
    /* Karta zostaje przy ostatnim rachunku. */
  }
}

async function submitOffer(event, teryt) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  const result = document.getElementById("offer-result");
  const data = new FormData(form);
  const asking = parsePlNumber(data.get("asking_price_pln"));
  const costsRaw = String(data.get("extra_costs_pln") || "").trim();
  const costs = costsRaw === "" ? 0 : parsePlNumber(costsRaw);
  const buildingRaw = String(data.get("building_rate_per_m2") || "").trim();
  const farmRaw = String(data.get("agricultural_rate_per_m2") || "").trim();
  const buildingRate = buildingRaw === "" ? null : parsePlNumber(buildingRaw);
  const farmRate = farmRaw === "" ? null : parsePlNumber(farmRaw);
  if (asking == null || asking <= 0) {
    result.innerHTML = `<p class="offer-flag wait">Podaj cenę ofertową większą od zera.</p>`;
    return;
  }
  if (costs == null || costs < 0) {
    result.innerHTML = `<p class="offer-flag wait">Koszty podaj jako liczbę zero albo większą. Puste pole znaczy, że nie są odejmowane.</p>`;
    return;
  }
  if ((buildingRaw && (buildingRate == null || buildingRate <= 0)) || (farmRaw && (farmRate == null || farmRate <= 0))) {
    result.innerHTML = `<p class="offer-flag wait">Stawkę za\u00a0m² podaj jako liczbę większą od zera albo zostaw puste pole.</p>`;
    return;
  }
  button.disabled = true;
  try {
    const payloadBody = { teryt, asking_price_pln: asking, extra_costs_pln: costs };
    if (buildingRate) payloadBody.building_rate_per_m2 = buildingRate;
    if (farmRate) payloadBody.agricultural_rate_per_m2 = farmRate;
    const response = await fetch("/api/asking-price", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payloadBody),
    });
    const payload = await readApiJson(response, "Nie udało się zapisać ceny ofertowej. Warto spróbować ponownie za chwilę.");
    applyDeal(payload);
  } catch (error) {
    result.innerHTML = `<p class="offer-flag wait">${escapeHtml(safeUiMessage(error.message, "Nie udało się zapisać ceny ofertowej. Warto spróbować ponownie za chwilę."))}</p>`;
  } finally {
    button.disabled = false;
  }
}

async function loadOffer(teryt) {
  const token = ++offerToken;
  try {
    const response = await fetch(parcelQueryUrl("/api/asking-price", teryt));
    if (token !== offerToken) return;
    const payload = await readApiJson(response, PARCEL_FETCH_ERROR);
    if (token !== offerToken || !payload.item) return;
    const input = document.querySelector("#offer-form input[name=asking_price_pln]");
    const result = document.getElementById("offer-result");
    if (input && payload.item.asking_price_pln != null) {
      input.value = String(payload.item.asking_price_pln).replace(".", ",");
    }
    const costsInput = document.querySelector("#offer-form input[name=extra_costs_pln]");
    if (costsInput && payload.item.extra_costs_pln) {
      costsInput.value = String(payload.item.extra_costs_pln).replace(".", ",");
    }
    applyDeal(payload.item);
  } catch {
    /* Karta zostaje, nawet gdy zapisanej ceny nie da się dociągnąć. */
  }
}

function applyDeal(item) {
  const result = document.getElementById("offer-result");
  if (result) result.innerHTML = renderOfferResult(item);
  const verdict = document.getElementById("verdict");
  if (verdict && item.verdict) verdict.outerHTML = renderVerdict(item.verdict);
  const flip = document.getElementById("flip");
  if (flip && item.flip) flip.outerHTML = renderFlip(item.flip);
}

function renderVerdict(verdict) {
  if (!verdict || !verdict.label) {
    return `<div class="verdict sprawdz" id="verdict"><b>Wymaga sprawdzenia</b><p>Nie ma jeszcze werdyktu dla tej karty.</p></div>`;
  }
  const kind = verdict.code === "nadaje_sie" ? "nadaje" : verdict.code === "odpusc" ? "odpusc" : "sprawdz";
  return `<div class="verdict ${kind}" id="verdict"><b>${escapeHtml(verdict.label)}</b><p>${escapeHtml(verdict.reason || "")}</p></div>`;
}

function renderSubdivision(subdivision) {
  const item = subdivision || {};
  const plots = item.status === "ok" && item.plots != null ? String(item.plots) : "brak szacunku";
  const share = item.road_share_pct != null ? `${pctFmt.format(item.road_share_pct)}%` : "brak wyliczenia";
  const road = item.road_area_m2 != null ? `${areaFmt.format(item.road_area_m2)}\u00a0m²` : "brak wyliczenia";
  const assumptions = (item.assumptions || []).map((line) => `<li>${escapeHtml(line)}</li>`).join("");
  const mixed = item.scope === "strefa_budowlana";
  return `
    <section class="section" id="subdivision">
      <h3>Symulator podziału</h3>
      <div class="offer-rows">
        ${offerRow("Docelowa działka", "1000–1200\u00a0m², liczba od 1100\u00a0m²")}
        ${mixed ? offerRow("Zakres podziału", "tylko strefa budowlana", "building") : ""}
        ${mixed && item.building_area_m2 != null ? offerRow("Część budowlana", `${areaFmt.format(item.building_area_m2)}\u00a0m²`, "building") : ""}
        ${mixed && item.agricultural_area_m2 != null ? offerRow("Część rolna / niebudowlana", `${areaFmt.format(item.agricultural_area_m2)}\u00a0m²`, "farm") : ""}
        ${mixed && item.zoning_road_m2 != null ? offerRow("Pas drogowy ze stref", `${areaFmt.format(item.zoning_road_m2)}\u00a0m²`, "road") : ""}
        ${offerRow("Szerokość drogi", "6,5 m (przedział 5–8 m)")}
        ${offerRow("Powierzchnia drogi", road)}
        ${offerRow("Udział drogi", share)}
        ${offerRow("Liczba działek", plots)}
      </div>
      <p>${escapeHtml(item.note || "Brak geometrii do szacunku podziału.")}</p>
      ${assumptions ? `<ul class="assumptions">${assumptions}</ul>` : ""}
    </section>`;
}

function renderFlip(flip) {
  const item = flip || {};
  const rows = [];
  if (item.purchase_pln != null) rows.push(offerRow("Cena zakupu", formatMoney(item.purchase_pln)));
  if (item.mixed) {
    (item.parts || []).forEach((part) => {
      const rate = part.rate_per_m2 != null ? `${rateFmt.format(part.rate_per_m2)}\u00a0zł/m²` : "brak stawki";
      const source = part.rate_source === "user" ? "wpis użytkownika" : part.rate_source === "rcn" ? "RCN" : (part.rate_label || "");
      const value = part.value_pln != null ? formatMoney(part.value_pln) : "brak wyliczenia";
      rows.push(offerRow(part.label, `${value} · ${rate}${source ? " · " + source : ""}`, zoneKindFromLabel(part.label)));
    });
  }
  if (item.gross_value_pln != null) rows.push(offerRow(item.mixed ? "Wartość łączna" : "Wartość wydzielonych działek", formatMoney(item.gross_value_pln)));
  rows.push(offerRow("Koszty założone", formatMoney(item.costs_pln || 0)));
  if (item.ready) {
    rows.push(offerRow("Marża", formatMoney(item.margin_pln)));
    rows.push(offerRow("Marża procentowa", formatSignedPercent(item.margin_pct)));
  }
  const flag = item.ready
    ? ""
    : `<p class="offer-flag wait">${escapeHtml(item.reason || "Marża nie jest liczona.")}</p>`;
  return `
    <section class="section" id="flip">
      <h3>Rachunek flipa</h3>
      <div class="offer-rows">${rows.join("")}</div>
      ${flag}
      ${item.basis ? `<p class="note">${escapeHtml(item.basis)}</p>` : ""}
      ${item.layout_note ? `<p class="note">${escapeHtml(item.layout_note)}</p>` : ""}
      <p class="note">${escapeHtml(item.costs_note || "")}</p>
      <p class="note">${escapeHtml(item.disclaimer || "To orientacja, a nie operat szacunkowy.")}</p>
    </section>`;
}

function formatSignedPercent(value) {
  if (value == null) return "brak danych";
  const text = pctFmt.format(Math.abs(value));
  if (value < 0) return `−${text}%`;
  return `${text}%`;
}

function renderOfferResult(item) {
  const rows = [offerRow("Cena ofertowa", formatMoney(item.asking_price_pln))];
  if (item.asking_per_m2 != null) {
    rows.push(offerRow("Cena ofertowa za\u00a0m²", `${rateFmt.format(item.asking_per_m2)}\u00a0zł/m²`));
  }
  if (item.comparable) {
    rows.push(offerRow("Mediana RCN", `${rateFmt.format(item.rcn_median_per_m2)}\u00a0zł/m²`));
    rows.push(offerRow("Rabat", formatDiscount(item.discount_pct)));
  }
  return `<div class="offer-rows">${rows.join("")}</div>${offerFlag(item)}<p class="note">To orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.</p>`;
}

function offerRow(label, value, zoneKind) {
  const kind = zoneKind || null;
  const mark = kind ? zoneDot(kind) : "";
  const rowClass = kind ? `offer-row zone-row zone-${kind}` : "offer-row";
  return `<div class="${rowClass}"><span>${mark}${escapeHtml(label)}</span><b>${escapeHtml(value)}</b></div>`;
}

function zoneDot(kind) {
  if (!kind) return "";
  return `<i class="zone-dot ${escapeAttr(kind)}" aria-hidden="true"></i>`;
}

function zoneKindFromClass(kind) {
  if (kind === "building") return "building";
  if (kind === "road") return "road";
  if (kind === "ouz") return "ouz";
  if (kind === "agricultural" || kind === "non_building" || kind === "farm") return "farm";
  return null;
}

function zoneKindFromLabel(label) {
  const text = String(label || "").toLocaleLowerCase("pl");
  if (!text) return null;
  if (text.includes("ouz")) return "ouz";
  if (text.includes("drog")) return "road";
  if (text.includes("roln") || text.includes("niebudowl")) return "farm";
  if (text.includes("budowlan")) return "building";
  return null;
}

function offerFlag(item) {
  if (!item.comparable || item.meets_threshold == null) {
    return `<p class="offer-flag wait">${escapeHtml(item.reason || "Brak porównania z medianą RCN.")}</p>`;
  }
  const threshold = pctFmt.format(item.threshold_pct ?? 30);
  if (item.meets_threshold) {
    return `<p class="offer-flag yes">Spełnia próg: cena za\u00a0m² jest co najmniej ${threshold}% poniżej mediany RCN.</p>`;
  }
  return `<p class="offer-flag no">Nie spełnia progu ${threshold}% poniżej mediany RCN.</p>`;
}

function formatDiscount(value) {
  if (value == null) return "brak danych";
  if (value < 0) return `${pctFmt.format(Math.abs(value))}% powyżej mediany`;
  return `${pctFmt.format(value)}% poniżej mediany`;
}

function formatMoney(value) {
  if (value == null) return "brak danych";
  const rounded = Math.round(Number(value) * 100) / 100;
  if (Math.abs(rounded - Math.round(rounded)) < 0.001) return `${money.format(rounded)} zł`;
  return `${rateFmt.format(rounded)} zł`;
}

function parsePlNumber(value) {
  const raw = String(value ?? "").trim().replace(/\s/g, "").replace(",", ".");
  if (!raw) return null;
  const number = Number(raw);
  return Number.isFinite(number) ? number : null;
}

function errorDetail(payload) {
  if (!payload) return "Nie udało się zapisać.";
  if (typeof payload.detail === "string") return payload.detail;
  return "Sprawdź wpisane dane.";
}

async function submitSubscriber(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  const data = new FormData(form);
  const email = String(data.get("email") || "").trim();
  const area = String(data.get("area") || "").trim();
  const rawThreshold = String(data.get("discount_threshold_pct") || "").trim();
  const threshold = rawThreshold === "" ? 30 : parsePlNumber(rawThreshold);
  const filters = currentListFilters();
  if (threshold == null || threshold < 0 || threshold > 100) {
    showSubscribe("Podaj próg rabatu od 0 do 100.", true);
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch("/api/subscribers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        email: currentAccount && currentAccount.email ? currentAccount.email : email,
        discount_threshold_pct: threshold,
        area: area || null,
        filters: Object.keys(filters).length ? filters : null,
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(errorDetail(payload));
    if (payload.access_token) localStorage.setItem(subscriberTokenKey, payload.access_token);
    showSubscribe(payload.message || "Adres został zapisany.", false);
    if (payload.plan) renderPlan(payload.plan);
    else if (payload.trial) renderTrial(payload.trial);
    if (payload.telegram) renderTelegram(payload.telegram);
  } catch (error) {
    showSubscribe(error.message || "Nie udało się zapisać adresu.", true);
  } finally {
    button.disabled = false;
  }
}

function authHeaders() {
  const headers = { "Content-Type": "application/json" };
  const token = localStorage.getItem(subscriberTokenKey);
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

function bindAuthPanel() {
  const modal = document.getElementById("auth-modal");
  const loginOpen = document.getElementById("login-open");
  const registerOpen = document.getElementById("register-open");
  const closeBtn = document.getElementById("auth-close");
  const logoutBtn = document.getElementById("logout-btn");
  if (loginOpen) loginOpen.addEventListener("click", () => openAuthModal("login"));
  if (registerOpen) registerOpen.addEventListener("click", () => openAuthModal("register"));
  if (closeBtn) closeBtn.addEventListener("click", closeAuthModal);
  if (logoutBtn) logoutBtn.addEventListener("click", logoutAccount);
  if (modal) {
    modal.addEventListener("click", (event) => {
      if (event.target === modal) closeAuthModal();
    });
  }
  const tabLogin = document.getElementById("auth-tab-login");
  const tabRegister = document.getElementById("auth-tab-register");
  const forgotOpen = document.getElementById("forgot-open");
  if (tabLogin) tabLogin.addEventListener("click", () => showAuthView("login"));
  if (tabRegister) tabRegister.addEventListener("click", () => showAuthView("register"));
  if (forgotOpen) forgotOpen.addEventListener("click", () => showAuthView("forgot"));
  const loginForm = document.getElementById("login-form");
  const registerForm = document.getElementById("register-form");
  const forgotForm = document.getElementById("forgot-form");
  const resetForm = document.getElementById("reset-form");
  if (loginForm) loginForm.addEventListener("submit", submitLogin);
  if (registerForm) registerForm.addEventListener("submit", submitRegister);
  if (forgotForm) forgotForm.addEventListener("submit", submitForgot);
  if (resetForm) resetForm.addEventListener("submit", submitReset);
  const params = new URLSearchParams(window.location.search);
  const resetToken = params.get("reset_token");
  if (resetToken) {
    const tokenField = document.getElementById("reset-token");
    if (tokenField) tokenField.value = resetToken;
    openAuthModal("reset");
  }
}

function openAuthModal(view, leadText) {
  const modal = document.getElementById("auth-modal");
  if (!modal) return;
  showAuthView(view || "login");
  if (leadText) {
    const lead = document.getElementById("auth-lead");
    if (lead) lead.textContent = leadText;
  }
  modal.hidden = false;
}

function closeAuthModal() {
  const modal = document.getElementById("auth-modal");
  if (modal) modal.hidden = true;
}

function showAuthView(view) {
  const title = document.getElementById("auth-title");
  const lead = document.getElementById("auth-lead");
  const loginForm = document.getElementById("login-form");
  const registerForm = document.getElementById("register-form");
  const forgotForm = document.getElementById("forgot-form");
  const resetForm = document.getElementById("reset-form");
  const tabLogin = document.getElementById("auth-tab-login");
  const tabRegister = document.getElementById("auth-tab-register");
  const tabs = document.querySelector(".auth-tabs");
  if (loginForm) loginForm.hidden = view !== "login";
  if (registerForm) registerForm.hidden = view !== "register";
  if (forgotForm) forgotForm.hidden = view !== "forgot";
  if (resetForm) resetForm.hidden = view !== "reset";
  if (tabs) tabs.hidden = view === "forgot" || view === "reset";
  if (tabLogin) tabLogin.classList.toggle("active", view === "login");
  if (tabRegister) tabRegister.classList.toggle("active", view === "register");
  if (view === "register") {
    if (title) title.textContent = "Załóż konto";
    if (lead) lead.textContent = "Po rejestracji konto działa na planie Darmowy. Link aktywacyjny zostanie wysłany na podany adres.";
  } else if (view === "forgot") {
    if (title) title.textContent = "Zmiana hasła";
    if (lead) lead.textContent = "Jeśli konto istnieje, link do zmiany hasła zostanie wysłany.";
  } else if (view === "reset") {
    if (title) title.textContent = "Nowe hasło";
    if (lead) lead.textContent = "Link jest ważny przez 60 minut i działa tylko raz.";
  } else {
    if (title) title.textContent = "Logowanie";
    if (lead) lead.textContent = "Konto łączy trial, alerty i Telegram z adresem e-mail.";
  }
  showAuthStatus("", false, true);
}

function showAuthStatus(message, isError, hide) {
  const status = document.getElementById("auth-status");
  if (!status) return;
  status.hidden = Boolean(hide) || !message;
  status.textContent = message || "";
  status.classList.toggle("ok", !isError);
  status.classList.toggle("err", Boolean(isError));
}

async function refreshAuth() {
  try {
    const response = await fetch("/api/auth/me", { credentials: "same-origin" });
    if (!response.ok) {
      currentAccount = null;
      renderAuthState();
      return;
    }
    const payload = await response.json();
    currentAccount = payload.user || null;
    if (payload.subscription && payload.subscription.plan) {
      currentAccount.plan = payload.subscription.plan;
    }
    renderAuthState();
    renderVerifyBanner();
    applyAccountToSubscribeForm();
    await loadBillingConfig();
    if (payload.subscription) {
      if (payload.subscription.plan) renderPlan(payload.subscription.plan);
      if (payload.subscription.telegram) renderTelegram(payload.subscription.telegram);
    }
    loadPlanWatchSettings();
    renderNewsletterPanel(payload.newsletter);
  } catch {
    currentAccount = null;
    renderAuthState();
    renderNewsletterPanel(null);
  }
}

function bindNewsletterPanel() {
  const accept = document.getElementById("newsletter-invite-accept");
  const dismiss = document.getElementById("newsletter-invite-dismiss");
  const toggle = document.getElementById("newsletter-opt-in");
  if (accept) accept.addEventListener("click", () => saveNewsletterPref(true));
  if (dismiss) dismiss.addEventListener("click", dismissNewsletterInvite);
  if (toggle) toggle.addEventListener("change", () => saveNewsletterPref(toggle.checked));
}

function renderNewsletterPanel(prefs) {
  const form = document.getElementById("newsletter-form");
  const invite = document.getElementById("newsletter-invite");
  const inviteText = document.getElementById("newsletter-invite-text");
  const toggle = document.getElementById("newsletter-opt-in");
  const loggedIn = Boolean(currentAccount && currentAccount.email);
  if (form) form.hidden = !loggedIn;
  if (!loggedIn || !prefs) {
    if (invite) invite.hidden = true;
    return;
  }
  if (toggle) toggle.checked = Boolean(prefs.opt_in);
  if (invite) invite.hidden = !prefs.show_invite;
  if (inviteText) inviteText.textContent = prefs.invite_text || "";
}

async function saveNewsletterPref(optIn) {
  const status = document.getElementById("newsletter-status");
  try {
    const response = await fetch("/api/newsletter", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ opt_in: Boolean(optIn) }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(payload));
    renderNewsletterPanel(payload);
    if (status) {
      status.hidden = false;
      status.textContent = payload.opt_in
        ? "Zapis na newsletter został włączony."
        : "Zapis na newsletter został wyłączony.";
    }
  } catch (error) {
    if (status) {
      status.hidden = false;
      status.textContent = error.message || "Nie udało się zapisać ustawienia newslettera.";
    }
  }
}

async function dismissNewsletterInvite() {
  try {
    const response = await fetch("/api/newsletter/invite/dismiss", {
      method: "POST",
      credentials: "same-origin",
    });
    const payload = await response.json().catch(() => ({}));
    if (response.ok) renderNewsletterPanel(payload);
  } catch {
    const invite = document.getElementById("newsletter-invite");
    if (invite) invite.hidden = true;
  }
}

async function syncDeviceId() {
  const headers = {};
  const stored = localStorage.getItem(DEVICE_ID_KEY);
  if (stored) headers["X-Device-Id"] = stored;
  try {
    const response = await fetch("/api/auth/device", { credentials: "same-origin", headers });
    if (!response.ok) return;
    const payload = await response.json();
    if (payload.device_id) localStorage.setItem(DEVICE_ID_KEY, payload.device_id);
  } catch {
    /* Identyfikator zostanie ustawiony przy kolejnej próbie. */
  }
}

function renderVerifyBanner() {
  const banner = document.getElementById("verify-banner");
  if (!banner) return;
  const pending = Boolean(currentAccount && currentAccount.email && currentAccount.email_verified === false);
  if (!pending) {
    banner.hidden = true;
    banner.innerHTML = "";
    return;
  }
  banner.hidden = false;
  banner.className = "payment-banner wait";
  banner.innerHTML = `<p>Adres e-mail nie został jeszcze potwierdzony. Konto działa na planie Darmowy. Okres próbny rozpocznie się po użyciu linku aktywacyjnego.</p>
    <button type="button" id="resend-verification">Wyślij link ponownie</button>`;
  const button = document.getElementById("resend-verification");
  if (button) button.addEventListener("click", resendVerification);
}

async function resendVerification() {
  const banner = document.getElementById("verify-banner");
  try {
    const response = await fetch("/api/auth/resend-verification", {
      method: "POST",
      credentials: "same-origin",
    });
    const payload = await response.json().catch(() => ({}));
    if (!banner) return;
    banner.hidden = false;
    banner.className = response.ok ? "payment-banner yes" : "payment-banner no";
    banner.innerHTML = `<p>${escapeHtml(payload.message || payload.detail || "Link aktywacyjny został wysłany.")}</p>`;
  } catch {
    if (!banner) return;
    banner.hidden = false;
    banner.className = "payment-banner no";
    banner.innerHTML = "<p>Link aktywacyjny nie został wysłany. Warto spróbować ponownie za chwilę.</p>";
  }
}

function showActivationResult() {
  const params = new URLSearchParams(window.location.search);
  const state = params.get("aktywacja");
  if (!state) return;
  const banner = document.getElementById("verify-banner") || document.getElementById("payment-banner");
  if (!banner) return;
  const messages = {
    ok: "Adres e-mail został potwierdzony. Uruchomiono 7-dniowy okres próbny.",
    wykorzystany: "Adres e-mail został potwierdzony. Okres próbny był już wykorzystany. Konto pozostaje na planie Darmowy.",
    tymczasowa: "Adres e-mail został potwierdzony. Konto pozostaje na planie Darmowy. Dla adresów z tymczasową pocztą okres próbny nie jest uruchamiany.",
    juz: "Adres e-mail jest już potwierdzony.",
    blad: "Link aktywacyjny jest nieprawidłowy albo wygasł.",
  };
  const cookie = document.cookie.split(";").map((item) => item.trim()).find((item) => item.startsWith("rg_activation="));
  const code = cookie ? decodeURIComponent(cookie.split("=").slice(1).join("=")) : state;
  banner.hidden = false;
  banner.className = code === "ok" || code === "juz" ? "payment-banner yes" : "payment-banner wait";
  banner.innerHTML = `<p>${escapeHtml(messages[code] || messages[state] || messages.blad)}</p>`;
  params.delete("aktywacja");
  const next = params.toString();
  window.history.replaceState({}, "", next ? `${window.location.pathname}?${next}` : window.location.pathname);
}

function renderAuthState() {
  const controls = document.getElementById("auth-controls");
  const userBox = document.getElementById("auth-user");
  const emailEl = document.getElementById("auth-email");
  const badge = document.getElementById("auth-plan-badge");
  const loggedIn = Boolean(currentAccount && currentAccount.email);
  if (controls) controls.hidden = loggedIn;
  if (userBox) userBox.hidden = !loggedIn;
  if (emailEl) emailEl.textContent = loggedIn ? currentAccount.email : "";
  if (badge) {
    const plan = currentAccount && currentAccount.plan;
    badge.textContent = plan ? (plan.short_name || plan.plan_name || "Konto") : "Konto";
  }
}

function applyAccountToSubscribeForm() {
  const form = document.getElementById("subscribe-form");
  if (!form || !currentAccount || !currentAccount.email) return;
  const emailInput = form.querySelector('input[name="email"]');
  if (emailInput) {
    emailInput.value = currentAccount.email;
    emailInput.readOnly = true;
  }
}

async function submitLogin(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  await postAuth("/api/auth/login", {
    email: String(data.get("email") || "").trim(),
    password: String(data.get("password") || ""),
  }, "Zalogowano.");
}

async function submitRegister(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  if (!form.querySelector('input[name="accepted_terms"]').checked) {
    showAuthStatus("Do założenia konta wymagana jest akceptacja Regulaminu i Polityki prywatności.", true);
    return;
  }
  await postAuth("/api/auth/register", {
    email: String(data.get("email") || "").trim(),
    password: String(data.get("password") || ""),
    accepted_terms: true,
    newsletter_opt_in: Boolean(form.querySelector('input[name="newsletter_opt_in"]') && form.querySelector('input[name="newsletter_opt_in"]').checked),
    device_id: localStorage.getItem(DEVICE_ID_KEY) || "",
  }, "Konto zostało utworzone. Link aktywacyjny został wysłany.");
}

async function submitForgot(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  const data = new FormData(form);
  button.disabled = true;
  try {
    const response = await fetch("/api/auth/forgot-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ email: String(data.get("email") || "").trim() }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(payload));
    showAuthStatus(payload.message || "Jeśli konto z tym adresem istnieje, link do zmiany hasła został wysłany.", false);
  } catch (error) {
    showAuthStatus(error.message || "Nie udało się wysłać linku.", true);
  } finally {
    button.disabled = false;
  }
}

async function submitReset(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  const data = new FormData(form);
  button.disabled = true;
  try {
    const response = await fetch("/api/auth/reset-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({
        token: String(data.get("token") || ""),
        password: String(data.get("password") || ""),
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(payload));
    showAuthStatus(payload.message || "Hasło zostało zmienione. Zaloguj się ponownie.", false);
    showAuthView("login");
    showAuthStatus(payload.message || "Hasło zostało zmienione. Zaloguj się ponownie.", false);
  } catch (error) {
    showAuthStatus(error.message || "Nie udało się zmienić hasła.", true);
  } finally {
    button.disabled = false;
  }
}

async function postAuth(url, body, fallback) {
  const form = url.indexOf("register") >= 0
    ? document.getElementById("register-form")
    : document.getElementById("login-form");
  const button = form ? form.querySelector("button[type=submit]") : null;
  if (button) button.disabled = true;
  try {
    const headers = { "Content-Type": "application/json" };
    const deviceId = localStorage.getItem(DEVICE_ID_KEY);
    if (deviceId) headers["X-Device-Id"] = deviceId;
    const response = await fetch(url, {
      method: "POST",
      headers,
      credentials: "same-origin",
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(payload));
    showAuthStatus(payload.message || fallback, false);
    await refreshAuth();
    await refreshSubscription();
    if (url.indexOf("register") < 0) closeAuthModal();
  } catch (error) {
    showAuthStatus(error.message || "Nie udało się zapisać.", true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function logoutAccount() {
  try {
    await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
  } catch {
    /* Stan konta zostanie odświeżony przy kolejnym wejściu. */
  }
  currentAccount = null;
  const form = document.getElementById("subscribe-form");
  const emailInput = form ? form.querySelector('input[name="email"]') : null;
  if (emailInput) {
    emailInput.readOnly = false;
    emailInput.value = "";
  }
  renderAuthState();
  renderNewsletterPanel(null);
  billingConfig = billingConfig ? { ...billingConfig, billing_status: null, payments: [], invoices: [], eligible_for_first_month_promo: true } : null;
  refreshSubscription();
  loadBillingConfig();
}

async function refreshSubscription() {
  const telegramPanel = document.getElementById("telegram-panel");
  let configured = false;
  try {
    const status = await fetch("/api/telegram");
    if (status.ok) {
      const body = await status.json();
      configured = Boolean(body.configured);
      if (!configured) {
        telegramPanel.innerHTML = `<p class="trial-flag wait">Telegram nie jest jeszcze podłączony.</p>`;
      }
    }
  } catch {
    telegramPanel.innerHTML = `<p class="trial-flag wait">Telegram nie jest jeszcze podłączony.</p>`;
  }
  const token = localStorage.getItem(subscriberTokenKey);
  if (!token && !currentAccount) {
    document.getElementById("trial-panel").hidden = true;
    document.getElementById("plan-panel").hidden = true;
    if (configured) {
      telegramPanel.innerHTML = `<p class="note">Zapisz adres, a potem zostanie pokazany jednorazowy kod. Otworzysz nim bota i naciśniesz Start.</p>`;
    }
    return;
  }
  try {
    const response = await fetch("/api/subscription", { headers: authHeaders(), credentials: "same-origin" });
    const payload = await response.json().catch(() => ({}));
    if (response.status === 401) {
      localStorage.removeItem(subscriberTokenKey);
      document.getElementById("trial-panel").hidden = true;
      document.getElementById("plan-panel").hidden = true;
      if (!configured) {
        telegramPanel.innerHTML = `<p class="trial-flag wait">Telegram nie jest jeszcze podłączony.</p>`;
      }
      return;
    }
    if (!response.ok) return;
    await loadBillingConfig();
    if (payload.plan) renderPlan(payload.plan);
    else renderTrial(payload.trial);
    renderTelegram(payload.telegram);
  } catch {
    /* Zostaw ostatni komunikat. Zapis ceny i karta działki działają dalej. */
  }
}

function renderTrial(trial) {
  const panel = document.getElementById("trial-panel");
  if (!trial || !trial.message) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const kind = trial.active ? "yes" : "no";
  panel.innerHTML = `<p class="trial-flag ${kind}">${escapeHtml(trial.message)}</p>`;
}

function renderPlan(plan) {
  const panel = document.getElementById("plan-panel");
  const trialPanel = document.getElementById("trial-panel");
  if (!plan || !plan.message) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  trialPanel.hidden = true;
  const kind = plan.plan_code === "free" ? "wait" : plan.active ? "yes" : "no";
  const promo = plan.promo_available
    ? "Promocja Inwestor: pierwsze 30 dni za 49 zł jeszcze przysługuje."
    : "Promocja Inwestor za 49 zł została już wykorzystana.";
  const nextAmount = plan.next_charge_pln == null ? "—" : `${plan.next_charge_pln} zł`;
  const nextWhen = plan.next_charge_at ? formatPlanDate(plan.next_charge_at) : "po wyborze planu w cenniku";
  const billing = billingConfig || {};
  const payDisabled = billing.paynow_enabled === false;
  const statusLabel = billingStatusLabel(billing, plan);
  const history = renderPaymentHistory(billing.payments || []);
  const invoices = renderInvoices(billing.invoices || []);
  const reports = renderReports(billing.reports || []);
  const ents = plan.entitlements || {};
  const limitNote = ents.parcel_analyses_monthly_limit
    ? `Wykorzystane analizy w tym miesiącu: limit ${ents.parcel_analyses_monthly_limit}.`
    : "Analizy działek bez limitu miesięcznego.";
  panel.innerHTML = `
    <h3>Aktualny abonament</h3>
    <p class="trial-flag ${kind}">${escapeHtml(statusLabel)}</p>
    <p class="note">${escapeHtml(plan.message)}</p>
    <div class="plan-meta">
      <div><span>Plan</span><b>${escapeHtml(plan.plan_name || "")}</b></div>
      <div><span>Status</span><b>${escapeHtml(statusLabel)}</b></div>
      <div><span>Pozostało</span><b>${escapeHtml(String(plan.days_remaining ?? 0))} dni</b></div>
      <div><span>Kolejna płatność</span><b>${escapeHtml(nextAmount)} · ${escapeHtml(nextWhen)}</b></div>
      <div><span>Promocja Inwestor</span><b>${plan.promo_available ? "przysługuje" : "wykorzystana"}</b></div>
    </div>
    <p class="note">${escapeHtml(promo)}</p>
    <p class="note">${escapeHtml(limitNote)} Płatność nie odnawia się automatycznie.</p>
    <div class="plan-actions">
      <button type="button" class="filterbtn accent" id="plan-pay-btn"${payDisabled ? " disabled" : ""}>Wybierz plan w cenniku</button>
      <p class="note pay-subtitle">${payDisabled
        ? "Płatności online Paynow są w trakcie aktywacji."
        : "Paynow (mBank): BLIK, szybki przelew, karta, Apple Pay, Google Pay."}</p>
    </div>
    ${ents.team ? `<p class="note lock-cta">Zespół do 3 użytkowników: zaproszenia wkrótce.</p>` : ""}
    ${history}
    ${invoices}
    ${reports}`;
  const payBtn = document.getElementById("plan-pay-btn");
  if (payBtn) payBtn.addEventListener("click", () => openPlansModal());
}

function billingStatusLabel(billing, plan) {
  const status = billing && billing.billing_status;
  if (status === "active" && billing.paid_until) {
    return `aktywny dostęp do ${formatPlanDate(billing.paid_until)}`;
  }
  if (plan && plan.plan_code === "free") return "plan Darmowy";
  if (status === "expired" && plan && plan.plan_code === "free") return "plan Darmowy";
  if (status === "trial" || (plan && plan.plan_code === "trial" && plan.active)) {
    return "7-dniowy okres próbny";
  }
  if (plan && (plan.paid_active || plan.trial_active)) return "aktywny dostęp";
  if (plan && plan.plan_code === "comp") return "dostęp przyznany";
  return "plan Darmowy";
}

function renderReports(reports) {
  if (!reports || !reports.length) return "";
  const rows = reports.map((item) => {
    const when = item.created_at ? formatPlanDate(item.created_at) : "";
    return `<li>${escapeHtml(when)} · ${escapeHtml(item.teryt || "")} · <a class="link" href="/api/reports/${encodeURIComponent(item.id)}">pobierz PDF</a></li>`;
  }).join("");
  return `<div class="payment-history"><h3>Raporty PDF</h3><ul>${rows}</ul></div>`;
}

function renderInvoices(invoices) {
  if (!invoices || !invoices.length) return "";
  const rows = invoices.map((item) => {
    const when = item.date ? formatPlanDate(item.date) : "";
    const number = item.number || "w przygotowaniu";
    const amount = item.amount_pln == null ? "" : `${item.amount_pln} zł`;
    const pdf = item.pdf_url
      ? ` · <a class="link" href="${escapeHtml(item.pdf_url)}">pobierz PDF</a>`
      : "";
    const mail = item.status === "sent"
      ? " · Faktura została wysłana na adres e-mail"
      : "";
    return `<li>${escapeHtml(number)} · ${escapeHtml(when)} · ${escapeHtml(amount)}${pdf}${escapeHtml(mail)}</li>`;
  }).join("");
  return `<div class="payment-history"><h3>Faktury</h3><ul>${rows}</ul></div>`;
}

function renderPaymentHistory(payments) {
  if (!payments || !payments.length) return "";
  const rows = payments.map((item) => {
    const when = item.date ? formatPlanDate(item.date) : "";
    return `<li>${escapeHtml(when)} · ${escapeHtml(String(item.amount_pln))} zł · ${escapeHtml(paymentStatusLabel(item.status))}</li>`;
  }).join("");
  return `<div class="payment-history"><h3>Historia płatności</h3><ul>${rows}</ul></div>`;
}

function paymentStatusLabel(status) {
  const map = {
    NEW: "nowa",
    PENDING: "oczekuje",
    CONFIRMED: "potwierdzona",
    REJECTED: "odrzucona",
    ERROR: "błąd",
    EXPIRED: "wygasła",
    ABANDONED: "porzucona",
  };
  return map[status] || status || "";
}

function formatPlanDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleDateString("pl-PL");
}

async function loadBillingConfig() {
  try {
    const response = await fetch("/api/billing/config", { credentials: "same-origin" });
    if (!response.ok) return;
    billingConfig = await response.json();
    updatePlansPayButton();
  } catch {
    /* Cennik płatności pojawi się przy kolejnym odświeżeniu. */
  }
}

function updatePlansPayButton() {
  const note = document.getElementById("plans-pay-note");
  const enabled = Boolean(billingConfig && billingConfig.paynow_enabled);
  if (note) {
    note.textContent = enabled
      ? "Paynow (mBank): BLIK, szybki przelew, karta, Apple Pay, Google Pay. Każdy okres jest opłacany osobno."
      : "Płatności online Paynow są w trakcie aktywacji.";
  }
}

function invoicePayload() {
  const company = Boolean(document.getElementById("invoice-company") && document.getElementById("invoice-company").checked);
  return {
    company,
    name: (document.getElementById("invoice-name") || {}).value || "",
    company_name: (document.getElementById("invoice-company-name") || {}).value || "",
    nip: (document.getElementById("invoice-nip") || {}).value || "",
    address: (document.getElementById("invoice-address") || {}).value || "",
  };
}

async function startCheckout(button, productCode, teryt) {
  if (!currentAccount) {
    closePlansModal();
    openAuthModal("login", "Aby opłacić dostęp, należy się zalogować lub założyć konto.");
    return;
  }
  if (!billingConfig || !billingConfig.paynow_enabled) {
    showSubscribe("Płatności online Paynow są w trakcie aktywacji.", true);
    return;
  }
  if (button) button.disabled = true;
  try {
    const response = await fetch("/api/billing/checkout", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        product_code: productCode || undefined,
        teryt: teryt || undefined,
        invoice: invoicePayload(),
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (response.status === 401) {
      openAuthModal("login", "Aby opłacić dostęp, należy się zalogować lub założyć konto.");
      return;
    }
    if (!response.ok) throw new Error(errorDetail(payload) || "Nie udało się uruchomić płatności.");
    if (!payload.redirect_url) throw new Error("Nie udało się uruchomić płatności.");
    window.location.href = payload.redirect_url;
  } catch (error) {
    showSubscribe(error.message || "Nie udało się uruchomić płatności.", true);
    if (button) button.disabled = false;
  }
}

async function bindParcelPdf(report) {
  const button = document.getElementById("parcel-pdf-btn");
  const status = document.getElementById("parcel-pdf-status");
  if (!button || !report || !report.teryt) return;
  const ents = (billingConfig && billingConfig.entitlements) || {};
  if (ents.pdf_reports_unlimited) {
    button.textContent = "Pobierz raport PDF";
  }
  button.addEventListener("click", async () => {
    if (!currentAccount) {
      openAuthModal("login", "Aby pobrać raport PDF, należy się zalogować.");
      return;
    }
    button.disabled = true;
    try {
      if (ents.pdf_reports_unlimited) {
        const response = await fetch("/api/reports/pdf", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ teryt: report.teryt }),
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(errorDetail(payload) || "Nie udało się przygotować raportu PDF.");
        if (payload.report && payload.report.id) {
          window.location.href = `/api/reports/${payload.report.id}`;
        }
        return;
      }
      openPlansModal();
      await startCheckout(button, "report_pdf", report.teryt);
    } catch (error) {
      if (status) {
        status.hidden = false;
        status.textContent = error.message || "Nie udało się przygotować raportu PDF.";
      }
    } finally {
      button.disabled = false;
    }
  });
}

function showPaymentBanner(message, kind) {
  const banner = document.getElementById("payment-banner");
  if (!banner) return;
  banner.hidden = false;
  banner.className = `payment-banner ${kind || "wait"}`;
  banner.innerHTML = `<span>${escapeHtml(message)}</span><button type="button" id="payment-banner-close">Zamknij</button>`;
  const closeBtn = document.getElementById("payment-banner-close");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      banner.hidden = true;
    });
  }
}

async function handlePaymentReturn() {
  const params = new URLSearchParams(window.location.search);
  if (params.get("payment") !== "return") return;
  const orderId = params.get("order");
  const clean = () => {
    const url = new URL(window.location.href);
    url.searchParams.delete("payment");
    url.searchParams.delete("order");
    window.history.replaceState({}, "", url.pathname + url.search + url.hash);
  };
  if (!orderId) {
    clean();
    return;
  }
  if (!currentAccount) {
    showPaymentBanner("Aby sprawdzić status płatności, należy się zalogować.", "wait");
    clean();
    return;
  }
  let lastStatus = "";
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await fetch(`/api/billing/orders/${encodeURIComponent(orderId)}`, {
        credentials: "same-origin",
      });
      const payload = await response.json().catch(() => ({}));
      if (response.ok) {
        lastStatus = payload.status || "";
        if (lastStatus === "CONFIRMED") {
          showPaymentBanner(
            payload.product_code === "report_pdf"
              ? "Płatność została potwierdzona. Raport PDF jest dostępny na koncie."
              : "Płatność została potwierdzona. Dostęp został przedłużony.",
            "yes",
          );
          await loadBillingConfig();
          await refreshSubscription();
          clean();
          return;
        }
        if (lastStatus === "REJECTED" || lastStatus === "ERROR" || lastStatus === "EXPIRED" || lastStatus === "ABANDONED") {
          showPaymentBanner("Płatność nie została potwierdzona. Dostęp nie został przedłużony.", "no");
          clean();
          return;
        }
      }
    } catch {
      /* Kolejna próba sprawdzi status jeszcze raz. */
    }
    await new Promise((resolve) => setTimeout(resolve, 1200));
  }
  showPaymentBanner(
    lastStatus === "PENDING" || lastStatus === "NEW"
      ? "Płatność oczekuje na potwierdzenie. Status zostanie odświeżony po zaksięgowaniu."
      : "Status płatności nie został jeszcze potwierdzony.",
    "wait",
  );
  clean();
}

let plansCatalog = null;
let billingConfig = null;
let plansPeriod = "month";

function bindPlansPanel() {
  const modal = document.getElementById("plans-modal");
  const openers = [document.getElementById("plans-open"), document.getElementById("plans-open-panel")];
  const closeBtn = document.getElementById("plans-close");
  if (!modal) return;
  openers.forEach((button) => {
    if (button) button.addEventListener("click", () => openPlansModal());
  });
  if (closeBtn) closeBtn.addEventListener("click", closePlansModal);
  modal.addEventListener("click", (event) => {
    if (event.target === modal) closePlansModal();
  });
  const company = document.getElementById("invoice-company");
  if (company) {
    company.addEventListener("change", () => {
      const on = company.checked;
      const nameWrap = document.getElementById("invoice-name-wrap");
      const companyWrap = document.getElementById("invoice-company-wrap");
      const nipWrap = document.getElementById("invoice-nip-wrap");
      if (nameWrap) nameWrap.hidden = on;
      if (companyWrap) companyWrap.hidden = !on;
      if (nipWrap) nipWrap.hidden = !on;
    });
  }
  document.querySelectorAll("#plan-period-toggle [data-period]").forEach((button) => {
    button.addEventListener("click", () => {
      plansPeriod = button.getAttribute("data-period") || "month";
      document.querySelectorAll("#plan-period-toggle [data-period]").forEach((item) => {
        item.classList.toggle("active", item === button);
      });
      if (plansCatalog) renderPlansCatalog(plansCatalog);
    });
  });
}

async function loadPlansCatalog() {
  try {
    const response = await fetch("/api/plans");
    if (!response.ok) return;
    plansCatalog = await response.json();
    renderPlansCatalog(plansCatalog);
  } catch {
    /* Cennik pojawi się przy kolejnym otwarciu, gdy API odpowie. */
  }
}

function renderPlansCatalog(catalog) {
  const cards = document.getElementById("plans-cards");
  const note = document.getElementById("plans-test-note");
  if (!cards || !catalog) return;
  if (note && catalog.payments_note) note.textContent = catalog.payments_note;
  const promoEligible = !billingConfig || billingConfig.eligible_for_inwestor_promo !== false;
  cards.innerHTML = (catalog.items || []).map((item) => {
    const featured = item.highlight ? " featured" : "";
    const year = plansPeriod === "year" && item.price_year_pln;
    const promoMonth = item.code === "inwestor" && promoEligible && plansPeriod === "month";
    const priceValue = year ? item.price_year_pln : (promoMonth ? 49 : item.price_pln);
    const price = priceValue === 0 ? "0 zł" : `${priceValue} zł`;
    const period = item.code === "free" ? "" : year ? "/ rok" : "/ 30 dni";
    const was = promoMonth ? `<span class="was">99 zł</span>` : "";
    const badge = item.highlight_label
      ? `<span class="plan-badge">${escapeHtml(item.highlight_label)}</span>`
      : "";
    const promo = promoMonth
      ? `<span class="plan-badge">pierwsze 30 dni, potem 99 zł</span>`
      : "";
    const features = (item.features || []).map((line) => `<li>${escapeHtml(line)}</li>`).join("");
    let buy = "";
    if (item.code === "start") {
      buy = `<button type="button" class="filterbtn accent plan-buy" data-product="${year ? "start_year" : "start_month"}">Opłać Start — ${priceValue} zł</button>`;
    } else if (item.code === "inwestor") {
      const code = year ? "inwestor_year" : (promoEligible ? "inwestor_promo" : "inwestor_month");
      const amount = year ? item.price_year_pln : (promoEligible ? 49 : item.price_pln);
      buy = `<button type="button" class="filterbtn accent plan-buy" data-product="${code}">Opłać Inwestor — ${amount} zł</button>`;
    } else if (item.code === "pro") {
      buy = `<button type="button" class="filterbtn accent plan-buy" data-product="${year ? "pro_year" : "pro_month"}">Opłać Pro — ${priceValue} zł</button>`;
    }
    return `
      <article class="plan-card${featured}">
        <span class="step">${escapeHtml(item.name)}</span>
        <h3>${escapeHtml(item.short_name || item.name)}</h3>
        <div class="plan-price">${was}<span class="now">${escapeHtml(price)} ${escapeHtml(period)}</span>${badge}${badge && promo ? " " : ""}${promo}</div>
        <p class="note">${escapeHtml(item.summary || "")}</p>
        <ul>${features}</ul>
        ${buy}
      </article>`;
  }).join("") + `
      <article class="plan-card">
        <span class="step">Jednorazowo</span>
        <h3>Raport PDF działki</h3>
        <div class="plan-price"><span class="now">39 zł</span></div>
        <p class="note">Raport z karty działki dla dowolnego planu, także Darmowy i Start. Plan Pro zawiera raporty bez dodatkowej opłaty.</p>
        <p><a href="/przykladowy-raport">Zobacz przykładowy raport</a></p>
      </article>`;
  cards.querySelectorAll("[data-product]").forEach((button) => {
    button.addEventListener("click", () => startCheckout(button, button.getAttribute("data-product")));
  });
}

function openPlansModal() {
  const modal = document.getElementById("plans-modal");
  if (!modal) return;
  if (!plansCatalog) loadPlansCatalog();
  else renderPlansCatalog(plansCatalog);
  modal.hidden = false;
}

function closePlansModal() {
  const modal = document.getElementById("plans-modal");
  if (modal) modal.hidden = true;
}

function renderTelegram(telegram) {
  const panel = document.getElementById("telegram-panel");
  if (!telegram || !telegram.configured) {
    panel.innerHTML = `<p class="trial-flag wait">Telegram nie jest jeszcze podłączony.</p>`;
    return;
  }
  if (telegram.linked) {
    const account = telegram.account_label
      ? `Powiązane konto Telegram: ${telegram.account_label}`
      : (telegram.message || "Telegram jest powiązany z tym zapisem.");
    panel.innerHTML = `
      <p class="trial-flag yes">${escapeHtml(account)}</p>
      <p class="note">Wiadomość o okazji pójdzie tylko przy planie z alertami (trial, Start, Inwestor albo Pro) i tylko raz dla tej samej ceny.</p>
      <button type="button" id="telegram-test" class="filterbtn">Wyślij wiadomość testową</button>
      <button type="button" id="telegram-unlink" class="filterbtn">Odłącz Telegram</button>
      <p id="telegram-action-status" class="note" hidden></p>`;
    document.getElementById("telegram-test").addEventListener("click", sendTelegramTest);
    document.getElementById("telegram-unlink").addEventListener("click", unlinkTelegram);
    return;
  }
  panel.innerHTML = `
    <p class="note">Powiąż Telegram: otwórz bota i naciśnij Start. Jednorazowy kod połączy ten czat z zapisem.</p>
    <button type="button" id="telegram-link" class="filterbtn accent">Pokaż kod powiązania</button>
    <div id="telegram-link-result"></div>`;
  document.getElementById("telegram-link").addEventListener("click", requestTelegramLink);
}

async function requestTelegramLink() {
  const button = document.getElementById("telegram-link");
  const result = document.getElementById("telegram-link-result");
  button.disabled = true;
  try {
    const response = await fetch("/api/telegram/link", { method: "POST", headers: authHeaders(), credentials: "same-origin" });
    const payload = await response.json();
    if (!response.ok) throw new Error(errorDetail(payload));
    if (!payload.configured) {
      result.innerHTML = `<p class="trial-flag wait">Telegram nie jest jeszcze podłączony.</p>`;
      return;
    }
    const link = payload.deep_link
      ? `<p><a href="${escapeAttr(payload.deep_link)}" target="_blank" rel="noopener">Otwórz bota i naciśnij Start</a></p>`
      : "";
    result.innerHTML = `
      ${link}
      <p class="trial-flag wait">Kod jednorazowy: <strong>${escapeHtml(payload.code)}</strong></p>
      <p class="note">${escapeHtml(payload.instruction || "")}</p>`;
  } catch (error) {
    result.innerHTML = `<p class="trial-flag no">${escapeHtml(error.message || "Nie udało się przygotować kodu.")}</p>`;
  } finally {
    button.disabled = false;
  }
}

function telegramActionStatus(message, isError) {
  const status = document.getElementById("telegram-action-status");
  if (!status) return;
  status.hidden = false;
  status.textContent = message;
  status.classList.toggle("ok", !isError);
  status.classList.toggle("err", Boolean(isError));
}

async function sendTelegramTest() {
  const button = document.getElementById("telegram-test");
  if (button) button.disabled = true;
  try {
    const response = await fetch("/api/telegram/test", { method: "POST", headers: authHeaders(), credentials: "same-origin" });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(payload) || "Nie udało się wysłać wiadomości testowej.");
    telegramActionStatus(payload.message || "Wiadomość testowa została wysłana na powiązany czat.", false);
  } catch (error) {
    telegramActionStatus(error.message || "Nie udało się wysłać wiadomości testowej.", true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function unlinkTelegram() {
  if (!window.confirm("Odłączyć Telegram od tego zapisu? Alerty na ten czat przestaną przychodzić.")) return;
  const button = document.getElementById("telegram-unlink");
  if (button) button.disabled = true;
  try {
    const response = await fetch("/api/telegram/unlink", { method: "POST", headers: authHeaders(), credentials: "same-origin" });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(payload) || "Nie udało się odłączyć Telegrama.");
    await refreshSubscription();
  } catch (error) {
    telegramActionStatus(error.message || "Nie udało się odłączyć Telegrama.", true);
    if (button) button.disabled = false;
  }
}

function showSubscribe(message, isError) {
  const status = document.getElementById("subscribe-status");
  status.hidden = false;
  status.textContent = message;
  status.classList.toggle("ok", !isError);
  status.classList.toggle("err", Boolean(isError));
}

function currentListFilters() {
  const filters = {};
  const form = new FormData(document.getElementById("filters"));
  for (const [key, value] of form.entries()) {
    if (value === "on") filters[key] = true;
    else if (String(value).trim() !== "") {
      const number = parsePlNumber(value);
      if (number != null) filters[key] = number;
    }
  }
  return filters;
}

function valuationHero(valuation, report) {
  const headline = report && report.headline;
  if (headline && headline.mode === "two_methods") {
    return `<div class="estimate">
      <small>Szacowana wartość</small>
      <strong>ok. ${headline.low_tys}–${headline.high_tys} tys. zł</strong>
      <div class="range">${escapeHtml(currentHeadlineNote(headline.note || ""))}</div>
    </div>`;
  }
  if (headline && headline.mode === "single") {
    return `<div class="estimate">
      <small>Szacowana wartość</small>
      <strong>${money.format(headline.value_median)} zł</strong>
      <div class="range">widełki ${money.format(headline.value_low)}–${money.format(headline.value_high)} zł${headline.sparse ? " · dane rzadkie" : ""}</div>
    </div>`;
  }
  const zone = report && report.zone_rcn && report.zone_rcn.estimate;
  if (zone && zone.value_median != null) {
    return `<div class="estimate">
      <small>Szacowana wartość (wg przeznaczenia terenu)</small>
      <strong>${money.format(zone.value_median)} zł</strong>
      <div class="range">widełki ${money.format(zone.value_low)}–${money.format(zone.value_high)} zł · kontrola całej działki ${valuation && valuation.value_median != null ? money.format(valuation.value_median) + " zł" : "brak danych"}</div>
    </div>`;
  }
  if (valuation && valuation.ready) {
    return `<div class="estimate">
      <small>Orientacja z RCN · ${valuation.n ?? 0} ${plural(valuation.n ?? 0, "transakcja", "transakcje", "transakcji")}</small>
      <strong>${money.format(valuation.value_median)} zł</strong>
      <div class="range">mediana ${rateFmt.format(valuation.median_per_m2)}\u00a0zł/m² · widełki ${money.format(valuation.value_low)}–${money.format(valuation.value_high)} zł</div>
    </div>`;
  }
  const deals = (valuation && valuation.deals) || [];
  const heading = deals.length ? "<strong>brak widełek</strong>" : "";
  const note = (valuation && valuation.empty_note) || "brak danych o cenach transakcyjnych.";
  return `<div class="estimate is-empty"><small>Orientacja z RCN</small>${heading}<p>${escapeHtml(note)}</p></div>`;
}

function valuationDetails(valuation, report) {
  const deals = (valuation && valuation.deals) || [];
  if (!valuation || (deals.length === 0 && !valuation.ready)) return "";
  const zone = report && report.zone_rcn && report.zone_rcn.estimate;
  const zoneGap = zone && valuation && valuation.value_median
    ? Math.abs(zone.value_median - valuation.value_median) / valuation.value_median
    : 0;
  const headline = report && report.headline;
  const zoneBand = headline && headline.mode === "two_methods"
    ? `<p>Szacowana wartość: ok. ${headline.low_tys}–${headline.high_tys} tys. zł. ${escapeHtml(currentHeadlineNote(headline.note || ""))}</p>${valuation.p25_per_m2 != null ? `<p>Połowa transakcji w okolicy mieściła się w przedziale ${rateFmt.format(valuation.p25_per_m2)}–${rateFmt.format(valuation.p75_per_m2)}\u00a0zł/m².</p>` : ""}`
    : zone
    ? `<p>Szacowana wartość (wg przeznaczenia terenu): ${money.format(zone.value_median)} zł. Widełki tej wyceny: ${money.format(zone.value_low)}–${money.format(zone.value_high)} zł.</p>`
    : "";
  const rows = deals.slice(0, 12).map((deal) => `<tr>
      <td>${escapeHtml(deal.date || "")}</td>
      <td>${deal.price != null ? money.format(deal.price) : ""}</td>
      <td>${deal.area_m2 != null ? areaFmt.format(deal.area_m2) : ""}</td>
      <td>${deal.price_per_m2 != null ? rateFmt.format(deal.price_per_m2) : ""}</td>
      <td>${deal.distance_m != null ? deal.distance_m : ""}</td>
      <td>${deal.in_median ? "tak" : escapeHtml(deal.reject_reason || "nie")}</td>
    </tr>`).join("");
  const band = "";
  return section("Cena — szacunek z RCN", `
      ${zoneBand}
      ${band}
      <p class="note">${escapeHtml(valuation.disclaimer || "")} Podstawa: ${escapeHtml(valuation.basis || "")}. ${escapeHtml(valuation.area_source || "")}. Promień ${valuation.radius_m || "?"} m, okno ${valuation.months || "?"} mies. Transakcje porównawcze: ${valuation.n ?? 0}.</p>
      ${valuation.spread_note ? `<p>${escapeHtml(valuation.spread_note)}</p>` : ""}
      <p class="note">Tabela pokazuje do 12 najbliższych rekordów. Mediana jest z ${valuation.n ?? 0} transakcji i nie musi wyjść z samych wierszy na ekranie.</p>
      <div class="table-wrap"><table>
        <thead><tr><th>Data</th><th>Cena zł</th><th>m²</th><th>zł/m²</th><th>m</th><th>W medianie</th></tr></thead>
        <tbody>${rows || "<tr><td colspan='6'>brak transakcji w promieniu</td></tr>"}</tbody>
      </table></div>
    `);
}

function sentence(text) {
  const value = String(text || "");
  if (!value) return "";
  return value.charAt(0).toLocaleUpperCase("pl") + value.slice(1);
}

function plural(count, one, few, many) {
  const n10 = count % 10;
  const n100 = count % 100;
  if (count === 1) return one;
  if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return few;
  return many;
}

function sourcesBlock(sources) {
  return sources.map((source) => `<p><strong>${escapeHtml(source.name)}</strong> — ${escapeHtml(sourceStatusLabel(source.status))}<br><span class="note">${escapeHtml(source.detail || "")}</span></p>`).join("");
}

function sourceStatusLabel(status) {
  if (status === "partial" || status === "częściowy") return "częściowy";
  if (status === "ok" || status === "pobrano") return "pobrano";
  if (status === "error" || status === "niedostępne") return "niedostępne";
  return status || "brak danych";
}

function section(title, html) {
  return `<section class="section"><h3>${title}</h3>${html}</section>`;
}

function currentHeadlineNote(note) {
  return String(note || "").replaceAll("po średniej stawce z okolicy", "po typowej (środkowej) stawce z okolicy");
}

function surroundingsLabel(kind) {
  const labels = {
    expressway: "Wjazd na drogę ekspresową",
    national_road: "Droga krajowa",
    regional_road: "Droga wojewódzka",
    bus_stop: "Przystanek autobusowy",
    rail: "Kolej",
    shop: "Sklep",
    school: "Szkoła",
    kindergarten: "Przedszkole",
    clinic: "Przychodnia",
    pharmacy: "Apteka",
    settlement: "Zabudowa",
    town: "Miasto",
    forest: "Las",
    water: "Woda",
    park: "Teren zielony",
  };
  return labels[kind] || "Obiekt";
}

function formatSurroundingsDistance(item) {
  if (!item) return "brak danych";
  if (item.adjacent) return "przylega do działki";
  if (item.distance_label) return item.distance_label;
  const metres = Number(item.distance_m);
  if (!Number.isFinite(metres)) return "brak danych";
  if (Math.round(metres) <= 0) return "0\u00a0m";
  if (metres >= 1000) {
    const km = (metres / 1000).toFixed(1).replace(".", ",").replace(",0", "");
    return `${km}\u00a0km`;
  }
  return `${Math.round(metres).toLocaleString("pl-PL")}\u00a0m`;
}

function surroundingsSection(data) {
  if (!data) return "";
  if (!data.available) {
    return `<details class="section"><summary>Położenie i okolica</summary><p>${escapeHtml(data.note || "Danych o okolicy nie pobrano.")}</p></details>`;
  }
  const rows = (data.items || []).map((item) => {
    const distance = formatSurroundingsDistance(item);
    const drive = item.drive_min ? `, ok. ${item.drive_min} min jazdy` : "";
    const walk = !item.drive_min && item.walk_min ? `, ok. ${item.walk_min} min pieszo` : "";
    const label = item.label || surroundingsLabel(item.kind);
    return `<p>${escapeHtml(label)}: ${escapeHtml(item.name || "obiekt")}, ${escapeHtml(distance + drive + walk)}</p>`;
  }).join("");
  const heritage = (data.heritage || []).map((item) => `<li>${escapeHtml(item.name)} — ${escapeHtml(formatSurroundingsDistance(item))}</li>`).join("");
  return `<details class="section"><summary>Położenie i okolica</summary>
    <p class="note">${escapeHtml(data.note || "Odległości są w linii prostej od obrysu działki.")}</p>
    ${rows}
    ${heritage ? `<p>Zabytki i obiekty w promieniu 3 km:</p><ul>${heritage}</ul>` : ""}
    ${data.character ? `<p>${escapeHtml(data.character)}</p>` : ""}
    <p class="note">Źródło: OpenStreetMap contributors, ODbL.</p>
  </details>`;
}

function chipNatura(natura) {
  if (!natura || natura.value == null) return `<span class="chip unknown">Natura 2000: nie sprawdzono</span>`;
  return chipBool(natura.value, "Natura 2000", "poza Natura 2000", false);
}

function chipBool(value, yes, no, goodWhenTrue) {
  if (value == null) return `<span class="chip unknown">${yes}: brak danych</span>`;
  const good = goodWhenTrue ? Boolean(value) : !value;
  return `<span class="chip ${good ? "good" : "bad"}">${value ? yes : no}</span>`;
}

function chipCount(count) {
  if (count == null) return `<span class="chip unknown">budynki w 100 m: brak danych</span>`;
  return `<span class="chip">${count} ${plural(count, "budynek", "budynki", "budynków")} w 100 m</span>`;
}

function chipSoil(soil) {
  if (!soil || soil.has_protected_soil_1_3 == null) return `<span class="chip unknown">gleba: brak danych</span>`;
  return `<span class="chip ${soil.has_protected_soil_1_3 ? "bad" : "good"}">${soil.has_protected_soil_1_3 ? "klasa I–III" : "bez klas I–III"}</span>`;
}

function chipMpzp(mpzp) {
  if (!mpzp || mpzp.has_mpzp == null) return `<span class="chip unknown">MPZP: brak danych</span>`;
  return `<span class="chip warn">${mpzp.has_mpzp ? "jest MPZP" : "brak wektorowego MPZP"}</span>`;
}

function chipPlan(plan) {
  if (!plan || plan.in_ouz == null) return `<span class="chip unknown">OUZ: nie sprawdzono</span>`;
  return `<span class="chip ${plan.in_ouz ? "good" : "warn"}">${plan.in_ouz ? "w OUZ" : "poza OUZ"}</span>`;
}

function setBusy(busy, message, isError, options) {
  const progress = Boolean(options && options.progress);
  if (progress) startParcelProgress();
  else if (!busy) stopParcelProgress(!message || Boolean(isError));
  statusTextEl.textContent = message || "";
  statusEl.hidden = !message;
  statusEl.classList.toggle("error", Boolean(isError));
  statusEl.classList.toggle("quiet", Boolean(message) && !busy && !isError);
  if (busy && !progress) statusProgressEl.hidden = true;
}

function hideCard() {
  cardEl.hidden = true;
  unmountParcelSheet();
  showSearchHintIfNeeded();
  clearParcelZones();
  resizeMapSoon();
}

async function loadList(activeTeryt) {
  if (activeTeryt === undefined) {
    activeTeryt = document.querySelector("#parcel-list button.row.active")?.dataset.teryt;
  }
  const params = new URLSearchParams();
  const form = new FormData(document.getElementById("filters"));
  for (const [key, value] of form.entries()) {
    if (value === "on") params.set(key, "true");
    else if (String(value).trim() !== "") params.set(key, String(value).trim());
  }
  const countEl = document.getElementById("saved-count");
  listEl.innerHTML = "";
  let payload;
  try {
    const response = await fetch("/api/parcels?" + params.toString());
    payload = await readApiJson(response, "Nie udało się odczytać listy.");
  } catch (error) {
    countEl.textContent = "0";
    listEl.innerHTML = `<li class="note">${escapeHtml(safeUiMessage(error.message, "Nie udało się odczytać listy."))}</li>`;
    return;
  }
  countEl.textContent = String(payload.items.length);
  if (!payload.items.length) {
    listEl.innerHTML = `<li class="note">Brak zapisanych działek dla tego filtra.</li>`;
    return;
  }
  payload.items.forEach((item) => {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "row" + (item.teryt === activeTeryt ? " active" : "");
    button.dataset.teryt = item.teryt;
    const price = item.rcn_median_per_m2 != null
      ? `<span class="price">${rateFmt.format(item.rcn_median_per_m2)}\u00a0zł/m²</span>`
      : `<span class="price muted">bez mediany RCN</span>`;
    const area = item.area_m2 != null ? `${areaFmt.format(item.area_m2)}\u00a0m²` : "brak powierzchni";
    button.innerHTML = `<strong>${escapeHtml(item.precinct || item.teryt)} ${escapeHtml(item.parcel_number || "")}</strong><span class="meta">${escapeHtml(item.commune || "")} · ${area}</span>${price}`;
    button.addEventListener("click", () => {
      revealMobileMap();
      openSaved(item.teryt);
    });
    li.appendChild(button);
    listEl.appendChild(li);
  });
}

async function openSaved(teryt) {
  const { controller, seq } = beginParcelFetch();
  setBusy(true, "Trwa pobieranie danych", false, { progress: true });
  try {
    const response = await fetch(parcelQueryUrl("/api/parcel", teryt), { signal: controller.signal });
    const payload = await readApiJson(response, PARCEL_FETCH_ERROR);
    if (seq !== parcelFetchSeq) return;
    showReport(payload);
    stopParcelProgress(false);
    setBusy(false, payload.teryt);
    finishParcelFetch(seq);
    document.querySelectorAll(".parcel-list button.row").forEach((button) => {
      button.classList.toggle("active", button.dataset.teryt === teryt);
    });
  } catch (error) {
    if ((error && error.name === "AbortError") || seq !== parcelFetchSeq) return;
    stopParcelProgress(true);
    setBusy(false, safeUiMessage(error.message, PARCEL_FETCH_ERROR), true);
    finishParcelFetch(seq);
  }
}

let tenderPayload = null;
let tenderShowOutside = false;
let tenderOnlyOpportunities = false;
let opportunityThreshold = 30;
let opportunityThresholdChosen = false;

async function loadSavedOpportunityThreshold() {
  try {
    const response = await fetch("/api/subscription", { headers: authHeaders(), credentials: "same-origin" });
    if (!response.ok) return;
    const payload = await response.json();
    if (!opportunityThresholdChosen && payload.discount_threshold_pct != null) {
      opportunityThreshold = Number(payload.discount_threshold_pct);
    }
  } catch {
    /* Bez zapisanego progu zostaje 30%. */
  }
}

async function loadTenders() {
  const box = document.getElementById("tenders");
  const params = new URLSearchParams();
  if (tenderShowOutside) params.set("scope", "all");
  if (tenderOnlyOpportunities) params.set("only_opportunities", "1");
  params.set("min_discount", String(opportunityThreshold));
  const query = params.toString() ? `?${params}` : "";
  try {
    const response = await fetch(`/api/tenders${query}`, { headers: authHeaders(), credentials: "same-origin" });
    tenderPayload = await readApiJson(response, "Nie udało się odczytać listy przetargów.");
  } catch {
    box.innerHTML = `<h2>Przetargi</h2><p class="note">Nie udało się odczytać listy przetargów.</p>`;
    return;
  }
  renderTenders();
}

function renderTenders() {
  const box = document.getElementById("tenders");
  const payload = tenderPayload || {};
  const powiatFilter = (document.getElementById("tender-powiat") || {}).value || "";
  const gminaFilter = (document.getElementById("tender-gmina") || {}).value || "";
  const kindFilter = (document.getElementById("tender-kind") || {}).value || "";
  const sortFilter = (document.getElementById("tender-sort") || {}).value || "deadline";
  const items = (payload.items || [])
    .filter((item) => !powiatFilter || (item.powiat || item.county || "") === powiatFilter)
    .filter((item) => !gminaFilter || (item.gmina || "") === gminaFilter)
    .filter((item) => !kindFilter || (item.kind || "") === kindFilter)
    .slice()
    .sort((a, b) => {
      if (sortFilter === "discount") {
        const left = a.discount_pct == null ? -Infinity : Number(a.discount_pct);
        const right = b.discount_pct == null ? -Infinity : Number(b.discount_pct);
        return right - left;
      }
      return String(a.deadline || "9999").localeCompare(String(b.deadline || "9999"));
    });
  const powiaty = [...new Set((payload.items || []).map((item) => item.powiat || item.county).filter(Boolean))].sort();
  const gminy = [...new Set((payload.items || []).map((item) => item.gmina).filter(Boolean))].sort();
  const refreshed = payload.refreshed_at ? payload.refreshed_at.replace("T", " ").replace("+00:00", " UTC") : "brak odświeżenia";
  const sourceLine = `Aktywne źródła: ${payload.sources_ok ?? 0} z ${payload.sources_total ?? (payload.sources || []).length}. Ostatnie odświeżenie: ${refreshed}.`;
  const cards = items.map((item) => {
    const price = item.price_total != null ? formatMoney(item.price_total) : "brak ceny w ogłoszeniu";
    const area = item.area_m2 != null ? `${areaFmt.format(item.area_m2)}\u00a0m²` : "brak powierzchni w ogłoszeniu";
    const deadline = item.deadline || "brak terminu w ogłoszeniu";
    const place = [item.gmina, item.powiat || item.county].filter(Boolean).join(", ") || "obszar niepodany w źródle";
    const kind = item.kind || "przetarg";
    const teryt = item.teryt ? `<span class="meta">TERYT ${escapeHtml(item.teryt)}</span>` : "";
    const analyze = item.teryt
      ? `<button type="button" class="filterbtn" data-tender-teryt="${escapeAttr(item.teryt)}">Prześwietl działkę</button>`
      : "";
    const perM2 = item.price_per_m2 != null ? `${rateFmt.format(item.price_per_m2)}\u00a0zł/m²` : "";
    const rcnLine = item.rcn_median_per_m2 != null && item.discount_pct != null
      ? `${perM2} · mediana RCN ${rateFmt.format(item.rcn_median_per_m2)}\u00a0zł/m² · ${pctFmt.format(item.discount_pct)}% względem mediany · ${item.rcn_basis_label || ""}`
      : `${perM2 ? `${perM2} · ` : ""}Brak danych do porównania z RCN`;
    const thresholdLabel = pctFmt.format(item.opportunity_threshold_pct ?? opportunityThreshold);
    const badge = item.is_opportunity ? `<span class="chip opportunity">Okazja ≥ ${thresholdLabel}%</span>` : "";
    return `<article class="tender">
      <span class="chip tender-kind">${escapeHtml(kind)}</span>
      ${badge}
      <a href="${escapeAttr(item.url)}" target="_blank" rel="noreferrer">${escapeHtml(item.title)}</a>
      <p class="note">${escapeHtml(item.source_name || "źródło publiczne")} · ${escapeHtml(place)} · ${escapeHtml(price)} · ${escapeHtml(area)} · ${escapeHtml(deadline)}</p>
      <p class="note">${escapeHtml(rcnLine)}</p>
      ${item.enrichment_note ? `<p class="note">${escapeHtml(item.enrichment_note)}</p>` : ""}
      ${teryt}
      ${analyze}
    </article>`;
  }).join("");
  const links = (payload.links || []).map((link) => `<a href="${escapeAttr(link.url)}" target="_blank" rel="noreferrer">${escapeHtml(link.title)}</a><span class="note">${escapeHtml(link.note || "")}</span>`).join("");
  const empty = cards ? "" : `<p class="note">Brak wczytanych pozycji dla tego filtra. To puste miejsce, nie lista przykładowa.</p>`;
  const okazjeLock = payload.okazje_locked
    ? `<p class="note lock-cta">${escapeHtml(payload.okazje_lock_message || "Oznaczenia okazji RCN są dostępne od planu Start.")} <button type="button" class="filterbtn" id="tender-upgrade">Zobacz cennik</button></p>`
    : "";
  box.innerHTML = `<h2>Przetargi</h2>
    ${okazjeLock}
    <p class="note">${escapeHtml(payload.message || "")}</p>
    <p class="note">${escapeHtml(sourceLine)}</p>
    <p class="note">W przetargu i licytacji cena wywoławcza może wzrosnąć w toku licytacji. Porównanie z RCN jest orientacją, nie operatem szacunkowym.</p>
    <form class="tender-filters" id="tender-filters">
      <label class="field">Powiat
        <select id="tender-powiat"><option value="">Wszystkie</option>${powiaty.map((name) => `<option value="${escapeAttr(name)}"${name === powiatFilter ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select>
      </label>
      <label class="field">Gmina
        <select id="tender-gmina"><option value="">Wszystkie</option>${gminy.map((name) => `<option value="${escapeAttr(name)}"${name === gminaFilter ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select>
      </label>
      <label class="field">Rodzaj
        <select id="tender-kind">
          <option value="">Wszystkie</option>
          <option value="przetarg"${kindFilter === "przetarg" ? " selected" : ""}>przetarg</option>
          <option value="wykaz"${kindFilter === "wykaz" ? " selected" : ""}>wykaz</option>
          <option value="licytacja komornicza"${kindFilter === "licytacja komornicza" ? " selected" : ""}>licytacja komornicza</option>
        </select>
      </label>
      <label class="field">Sortowanie
        <select id="tender-sort">
          <option value="deadline"${sortFilter === "deadline" ? " selected" : ""}>Termin</option>
          <option value="discount"${sortFilter === "discount" ? " selected" : ""}>Rabat względem mediany</option>
        </select>
      </label>
      <label class="field tender-scope">
        <input type="checkbox" id="tender-scope-all"${tenderShowOutside ? " checked" : ""}>
        Pokaż także poza obszarem
      </label>
      <label class="field tender-scope"${payload.okazje_locked ? " hidden" : ""}>
        <input type="checkbox" id="tender-opportunities"${tenderOnlyOpportunities ? " checked" : ""}>
        Tylko okazje: cena co najmniej
        <input id="tender-min-discount" type="number" min="0" max="100" step="1" value="${escapeAttr(String(opportunityThreshold))}">
        % poniżej mediany RCN
      </label>
    </form>
    ${cards || empty}
    <details class="tender-links"><summary>Publiczne źródła i linki</summary>${links}</details>`;
  const upgrade = document.getElementById("tender-upgrade");
  if (upgrade) upgrade.addEventListener("click", () => openPlansModal());
  const form = document.getElementById("tender-filters");
  if (form) {
    form.addEventListener("change", (event) => {
      if (event.target && event.target.id === "tender-scope-all") {
        tenderShowOutside = Boolean(event.target.checked);
        loadTenders();
        return;
      }
      if (event.target && event.target.id === "tender-opportunities") {
        tenderOnlyOpportunities = Boolean(event.target.checked);
        loadTenders();
        return;
      }
      if (event.target && event.target.id === "tender-min-discount") {
        const next = Number(event.target.value);
        if (Number.isFinite(next)) {
          opportunityThreshold = Math.min(100, Math.max(0, next));
          opportunityThresholdChosen = true;
          loadTenders();
        }
        return;
      }
      renderTenders();
    });
  }
  box.querySelectorAll("[data-tender-teryt]").forEach((button) => {
    button.addEventListener("click", () => {
      const teryt = button.getAttribute("data-tender-teryt");
      if (!teryt) return;
      queryEl.value = teryt;
      revealMobileMap();
      runAnalyze({ query: teryt });
    });
  });
}

function emptyCollection() {
  return { type: "FeatureCollection", features: [] };
}

function bbox(feature) {
  const coords = [];
  if (feature && feature.type === "FeatureCollection") {
    (feature.features || []).forEach((item) => walk(item.geometry && item.geometry.coordinates, coords));
  } else {
    walk(feature && feature.geometry && feature.geometry.coordinates, coords);
  }
  if (!coords.length) return null;
  let minLon = 180, minLat = 90, maxLon = -180, maxLat = -90;
  coords.forEach(([lon, lat]) => {
    minLon = Math.min(minLon, lon);
    minLat = Math.min(minLat, lat);
    maxLon = Math.max(maxLon, lon);
    maxLat = Math.max(maxLat, lat);
  });
  return [[minLon, minLat], [maxLon, maxLat]];
}

function walk(node, acc) {
  if (!node) return;
  if (typeof node[0] === "number") acc.push(node);
  else node.forEach((child) => walk(child, acc));
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
}

function escapeAttr(value) {
  return escapeHtml(value);
}

function bindLayerSwitcher() {
  const panel = document.getElementById("layer-switcher");
  const toggle = document.getElementById("layer-toggle");
  const opacity = document.getElementById("planning-opacity");
  if (!panel || !toggle) return;
  panel.classList.add("is-collapsed");
  syncLayerToggleLabel();
  toggle.addEventListener("click", (event) => {
    event.stopPropagation();
    panel.classList.toggle("is-collapsed");
    syncLayerToggleLabel();
  });
  document.addEventListener("click", (event) => {
    if (panel.classList.contains("is-collapsed")) return;
    if (panel.contains(event.target)) return;
    panel.classList.add("is-collapsed");
    syncLayerToggleLabel();
  });
  panel.querySelectorAll("input[data-layer]").forEach((input) => {
    input.addEventListener("change", () => applyLayerVisibility());
  });
  if (opacity) {
    opacity.addEventListener("input", () => {
      overlayState.opacity = Number(opacity.value) / 100;
      applyPlanningOpacity();
    });
  }
  const zoneToggle = document.getElementById("zone-split-toggle");
  if (zoneToggle) {
    zoneToggle.addEventListener("change", () => applyZoneOverlayVisibility());
  }
}

async function refreshMapLayers(teryt) {
  const token = ++layerContextToken;
  const center = map.getCenter();
  const params = new URLSearchParams();
  if (teryt) params.set("teryt", teryt);
  else {
    params.set("lon", String(center.lng));
    params.set("lat", String(center.lat));
  }
  try {
    const response = await fetch("/api/map/layers?" + params.toString());
    const payload = await readApiJson(response, GENERIC_FETCH_ERROR);
    if (token !== layerContextToken) return;
    overlayState.gmina = payload.gmina_teryt || overlayState.gmina;
    overlayState.layers = {};
    (payload.layers || []).forEach((layer) => {
      overlayState.layers[layer.id] = layer;
    });
    const note = document.getElementById("layer-note");
    if (note) {
      const gmina = payload.gmina_teryt ? `Gmina ${payload.gmina_teryt}. ` : "";
      note.textContent = gmina + (payload.note || "");
    }
    syncOverlaySources();
  } catch {
    /* Mapa OSM zostaje, nawet gdy warstwy się nie wczytają. */
  }
}

function overlayTileUrl(layer) {
  const gmina = overlayState.gmina ? `?gmina=${encodeURIComponent(overlayState.gmina)}` : "";
  return `/api/map/tiles/${layer.id}/{z}/{x}/{y}.png${gmina}`;
}

function syncOverlaySources() {
  if (!map.isStyleLoaded()) return;
  ["pog", "mpzp", "egib", "adresy"].forEach((id) => {
    const layer = overlayState.layers[id];
    if (!layer) return;
    const sourceId = "ov-" + id;
    const layerId = "ov-layer-" + id;
    const tiles = [overlayTileUrl(layer)];
    if (map.getSource(sourceId)) {
      const source = map.getSource(sourceId);
      if (source && typeof source.setTiles === "function") source.setTiles(tiles);
    } else {
      map.addSource(sourceId, {
        type: "raster",
        tiles,
        tileSize: 256,
        minzoom: layer.minzoom || 0,
        maxzoom: 20,
      });
      const before = map.getLayer("parcel-fill") ? "parcel-fill" : undefined;
      map.addLayer({
        id: layerId,
        type: "raster",
        source: sourceId,
        paint: {
          "raster-opacity": layer.planning ? overlayState.opacity : (layer.opacity || 1),
          "raster-fade-duration": 0,
        },
      }, before);
    }
  });
  applyLayerVisibility();
  applyPlanningOpacity();
}

function applyLayerVisibility() {
  document.querySelectorAll("#layer-switcher input[data-layer]").forEach((input) => {
    const layerId = "ov-layer-" + input.dataset.layer;
    if (!map.getLayer(layerId)) return;
    map.setLayoutProperty(layerId, "visibility", input.checked ? "visible" : "none");
  });
}

function applyPlanningOpacity() {
  ["pog", "mpzp"].forEach((id) => {
    const layerId = "ov-layer-" + id;
    if (map.getLayer(layerId)) {
      map.setPaintProperty(layerId, "raster-opacity", overlayState.opacity);
    }
  });
}

const ZONE_LAYER_IDS = [
  "zone-building-fill",
  "zone-farm-fill",
  "zone-road-fill",
  "zone-building-line",
  "zone-road-line",
  "zone-ouz-fill",
  "zone-ouz-line",
];

function addParcelZoneLayers() {
  const fill = (id, klass, color, opacity) => {
    map.addLayer({
      id,
      type: "fill",
      source: "parcel-zones",
      filter: ["==", ["get", "class"], klass],
      paint: { "fill-color": color, "fill-opacity": opacity },
    });
  };
  fill("zone-building-fill", "building", "#d97736", 0.53);
  fill("zone-farm-fill", "non_building", "#f2d64b", 0.48);
  fill("zone-road-fill", "road", "#64748b", 0.55);
  map.addLayer({
    id: "zone-building-line",
    type: "line",
    source: "parcel-zones",
    filter: ["==", ["get", "class"], "building"],
    paint: { "line-color": "#c96f32", "line-width": 1.2, "line-opacity": 0.85 },
  });
  map.addLayer({
    id: "zone-road-line",
    type: "line",
    source: "parcel-zones",
    filter: ["==", ["get", "class"], "road"],
    paint: { "line-color": "#475569", "line-width": 1.4, "line-opacity": 0.9 },
  });
  map.addLayer({
    id: "zone-ouz-fill",
    type: "fill",
    source: "parcel-zones",
    filter: ["==", ["get", "class"], "ouz"],
    paint: { "fill-color": "#2563eb", "fill-opacity": 0.12 },
  });
  map.addLayer({
    id: "zone-ouz-line",
    type: "line",
    source: "parcel-zones",
    filter: ["==", ["get", "class"], "ouz"],
    paint: {
      "line-color": "#2563eb",
      "line-width": 2.2,
      "line-dasharray": [2.2, 1.6],
    },
  });
}

function zoneOverlayEnabled() {
  const toggle = document.getElementById("zone-split-toggle");
  return !toggle || toggle.checked;
}

function zoneCollectionFromReport(report) {
  const collection = (report && (report.zone_geojson || (report.zoning && report.zoning.zone_geojson))) || emptyCollection();
  if (!collection || collection.type !== "FeatureCollection" || !Array.isArray(collection.features)) {
    return emptyCollection();
  }
  return collection;
}

function showParcelZones(report) {
  const source = map.getSource("parcel-zones");
  if (!source) return;
  const collection = zoneCollectionFromReport(report);
  parcelZoneCount = collection.features.length;
  source.setData(collection);
  applyZoneOverlayVisibility();
}

function clearParcelZones() {
  const source = map.getSource("parcel-zones");
  parcelZoneCount = 0;
  if (source) source.setData(emptyCollection());
  applyZoneOverlayVisibility();
}

function applyZoneOverlayVisibility() {
  if (!map.isStyleLoaded()) return;
  const visible = zoneOverlayEnabled() ? "visible" : "none";
  ZONE_LAYER_IDS.forEach((id) => {
    if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", visible);
  });
  if (map.getLayer("parcel-fill")) {
    const hideFill = zoneOverlayEnabled() && parcelZoneCount > 0;
    map.setPaintProperty("parcel-fill", "fill-opacity", hideFill ? 0 : 0.35);
  }
}

let currentListing = null;

function bindListingsPanel() {
  const openBtn = document.getElementById("listings-open");
  const closeBtn = document.getElementById("listings-close");
  const drawer = document.getElementById("listings-drawer");
  const form = document.getElementById("listing-form");
  const privateFilter = document.getElementById("filter-private");
  const opportunityFilter = document.getElementById("filter-opportunities");
  if (!openBtn || !drawer || !form) return;
  openBtn.addEventListener("click", () => {
    drawer.hidden = false;
    loadListings();
    loadInboundMailbox();
  });
  bindInboundMailbox();
  closeBtn.addEventListener("click", () => {
    drawer.hidden = true;
  });
  form.addEventListener("submit", evaluateListing);
  privateFilter.addEventListener("change", loadListings);
  opportunityFilter.addEventListener("change", loadListings);
  const listingThreshold = document.getElementById("listing-min-discount");
  if (listingThreshold) {
    listingThreshold.addEventListener("change", () => {
      const next = Number(listingThreshold.value);
      if (Number.isFinite(next)) {
        opportunityThreshold = Math.min(100, Math.max(0, next));
        opportunityThresholdChosen = true;
      }
      loadListings();
    });
  }
}

function setListingStatus(message, kind) {
  const el = document.getElementById("listing-status");
  if (!el) return;
  el.hidden = !message;
  el.textContent = message || "";
  el.classList.toggle("ok", kind === "ok");
  el.classList.toggle("err", kind === "err");
}

async function evaluateListing(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = document.getElementById("listing-eval-btn");
  const payload = {
    url: form.url.value.trim() || null,
    text: form.text.value.trim() || null,
  };
  if (!payload.url && !payload.text) {
    setListingStatus("Wklej link albo treść ogłoszenia lub alertu.", "err");
    return;
  }
  button.disabled = true;
  setListingStatus("Trwa odczytywanie ogłoszenia. Przy linku strona jest pobierana tylko raz.", null);
  try {
    const response = await fetch("/api/listings/evaluate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await readApiJson(response, "Nie udało się ocenić ogłoszenia. Warto spróbować ponownie za chwilę.");
    const items = body.items || (body.item ? [body.item] : []);
    if (!items.length) {
      throw new Error("Nie znaleziono danych ogłoszenia w wklejonym tekście.");
    }
    currentListing = items[0];
    renderListingReview(currentListing, items.length);
    const extra = items.length > 1
      ? ` Alert zawiera ${items.length} ${plural(items.length, "ofertę", "oferty", "ofert")}. Pokazywana jest pierwsza; pozostałe możesz ocenić po kolei, wklejając je osobno albo zapisując z alertu.`
      : "";
    setListingStatus((body.fetch_note || "Ogłoszenie zostało odczytane. Sprawdź liczby przed zapisem.") + extra, "ok");
  } catch (error) {
    currentListing = null;
    document.getElementById("listing-review").hidden = true;
    setListingStatus(error.message, "err");
  } finally {
    button.disabled = false;
  }
}

function renderListingReview(item, totalCount) {
  const box = document.getElementById("listing-review");
  box.hidden = false;
  const badgeClass = item.seller_type === "prywatne" ? "private" : item.seller_type === "biuro" ? "agency" : "unknown";
  const price = item.price_pln != null ? formatMoney(item.price_pln) : "brak ceny w tekście";
  const area = item.area_m2 != null ? `${areaFmt.format(item.area_m2)}\u00a0m²` : "brak powierzchni w tekście";
  const rate = item.price_per_m2 != null ? `${rateFmt.format(item.price_per_m2)}\u00a0zł/m²` : "brak\u00a0zł/m²";
  const rcn = item.rcn_median_per_m2 != null ? `${rateFmt.format(item.rcn_median_per_m2)}\u00a0zł/m²` : "brak danych";
  const discount = item.discount_pct != null ? `${pctFmt.format(item.discount_pct)}%` : "brak porównania";
  let flagClass = "wait";
  let flagText = item.rcn_note || "Brak porównania z RCN.";
  if (item.comparable && item.is_opportunity) {
    flagClass = "yes";
    flagText = `Okazja: cena jest co najmniej ${pctFmt.format(item.threshold_pct ?? opportunityThreshold)}% poniżej mediany RCN. ${item.rcn_note || ""}`;
  } else if (item.comparable) {
    flagClass = "no";
    flagText = `Cena nie spełnia progu ${pctFmt.format(item.threshold_pct ?? opportunityThreshold)}% poniżej mediany RCN. ${item.rcn_note || ""}`;
  }
  const extra = totalCount > 1 ? `<p class="note">W alercie jest ${totalCount} ${plural(totalCount, "oferta", "oferty", "ofert")}.</p>` : "";
  box.innerHTML = `
    <div class="chips">
      <span class="chip ${badgeClass}">${escapeHtml(item.seller_badge || "Do potwierdzenia")}</span>
      ${item.is_opportunity ? `<span class="chip opportunity">okazja ≥${pctFmt.format(item.opportunity_threshold_pct ?? opportunityThreshold)}%</span>` : ""}
    </div>
    <h3>${escapeHtml(item.title || "Ogłoszenie bez tytułu")}</h3>
    <p class="seller-reason">${escapeHtml(item.seller_explanation || "")}</p>
    ${extra}
    <div class="listing-metrics">
      <div class="metric"><b>${escapeHtml(price)}</b><span>cena</span></div>
      <div class="metric"><b>${escapeHtml(area)}</b><span>powierzchnia</span></div>
      <div class="metric"><b>${escapeHtml(rate)}</b><span>stawka z ogłoszenia</span></div>
      <div class="metric"><b>${escapeHtml(rcn)}</b><span>mediana RCN</span></div>
    </div>
    <div class="offer-row"><span>Lokalizacja</span><b>${escapeHtml(item.location_text || "brak w tekście")}</b></div>
    <div class="offer-row"><span>TERYT</span><b>${escapeHtml(item.teryt || "brak w tekście")}</b></div>
    <div class="offer-row"><span>Rabat względem RCN</span><b>${escapeHtml(discount)}</b></div>
    <p class="offer-flag ${flagClass}">${escapeHtml(flagText)}</p>
    <form id="listing-review-form" class="listing-review-form">
      <label class="field">Cena w zł<input name="price_pln" inputmode="decimal" value="${item.price_pln != null ? escapeAttr(String(item.price_pln)) : ""}" /></label>
      <label class="field">Powierzchnia\u00a0m²<input name="area_m2" inputmode="decimal" value="${item.area_m2 != null ? escapeAttr(String(item.area_m2)) : ""}" /></label>
      <label class="field">Lokalizacja<input name="location_text" maxlength="300" value="${escapeAttr(item.location_text || "")}" /></label>
      <label class="field">TERYT działki<input name="teryt" maxlength="80" value="${escapeAttr(item.teryt || "")}" placeholder="np. 140605_5.0041.26" /></label>
      <button type="submit" class="filterbtn">Przelicz po poprawkach</button>
    </form>
    <div class="listing-actions">
      <button type="button" class="offerbtn" id="listing-save-btn">Zapisz ogłoszenie</button>
      <button type="button" class="filterbtn accent" id="listing-apply-btn">Prześwietl działkę i zapisz cenę ofertową</button>
    </div>
  `;
  document.getElementById("listing-review-form").addEventListener("submit", recomputeListing);
  document.getElementById("listing-save-btn").addEventListener("click", saveCurrentListing);
  document.getElementById("listing-apply-btn").addEventListener("click", applyCurrentListing);
}

async function recomputeListing(event) {
  event.preventDefault();
  if (!currentListing) return;
  const form = event.currentTarget;
  const payload = {
    text: currentListing.raw_excerpt || currentListing.title || "ogłoszenie",
    url: currentListing.source_url,
    title: currentListing.title,
    price_pln: optionalNumber(form.price_pln.value),
    area_m2: optionalNumber(form.area_m2.value),
    location_text: form.location_text.value.trim() || null,
    teryt: form.teryt.value.trim() || null,
  };
  setListingStatus("Trwa przeliczanie poprawionych liczb.", null);
  try {
    const response = await fetch("/api/listings/evaluate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await readApiJson(response, "Nie udało się przeliczyć ogłoszenia. Warto spróbować ponownie za chwilę.");
    currentListing = { ...currentListing, ...(body.item || {}) };
    renderListingReview(currentListing, 1);
    setListingStatus("Porównanie zostało zaktualizowane po poprawkach.", "ok");
  } catch (error) {
    setListingStatus(error.message, "err");
  }
}

async function saveCurrentListing() {
  if (!currentListing) return;
  const payload = listingSavePayload(currentListing);
  setListingStatus("Trwa zapisywanie ogłoszenia.", null);
  try {
    const response = await fetch("/api/listings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await readApiJson(response, "Nie udało się zapisać ogłoszenia. Warto spróbować ponownie za chwilę.");
    currentListing = { ...currentListing, ...body };
    setListingStatus("Ogłoszenie jest na liście zapisanych.", "ok");
    loadListings();
  } catch (error) {
    setListingStatus(error.message, "err");
  }
}

async function applyCurrentListing() {
  if (!currentListing) return;
  const teryt = (currentListing.teryt || "").trim();
  const price = currentListing.price_pln;
  if (!teryt) {
    setListingStatus("Wpisz TERYT działki, żeby ją prześwietlić i zapisać cenę ofertową.", "err");
    return;
  }
  if (price == null || Number(price) <= 0) {
    setListingStatus("Brak ceny ofertowej, więc nie jest zapisywana przy działce.", "err");
    return;
  }
  const { controller, seq } = beginParcelFetch();
  setListingStatus("Trwa pobieranie danych", null);
  setBusy(true, "Trwa pobieranie danych", false, { progress: true });
  try {
    const response = await fetch("/api/listings/apply-parcel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        teryt,
        asking_price_pln: Number(price),
        listing_id: currentListing.id || null,
      }),
      signal: controller.signal,
    });
    const body = await readApiJson(response, PARCEL_FETCH_ERROR);
    if (seq !== parcelFetchSeq) return;
    if (body.candidates) {
      showCandidates(body.candidates);
      stopParcelProgress(false);
      setBusy(false, "Jest więcej niż jedna działka o tym numerze. Wybierz właściwą.");
      setListingStatus("Jest więcej niż jedna działka o tym numerze. Wybierz właściwą na karcie.", "err");
      finishParcelFetch(seq);
      return;
    }
    if (body.report) {
      revealMobileMap();
      showReport(body.report);
      loadList(body.report.teryt);
    } else {
      finishParcelFetch(seq);
      revealMobileMap();
      await openSaved(teryt);
      document.getElementById("listings-drawer").hidden = true;
      return;
    }
    document.getElementById("listings-drawer").hidden = true;
    stopParcelProgress(false);
    setBusy(false, `Zapisano cenę ofertową dla ${teryt}.`);
    finishParcelFetch(seq);
  } catch (error) {
    if ((error && error.name === "AbortError") || seq !== parcelFetchSeq) return;
    stopParcelProgress(true);
    setBusy(false, safeUiMessage(error.message, PARCEL_FETCH_ERROR), true);
    setListingStatus(safeUiMessage(error.message, PARCEL_FETCH_ERROR), "err");
    finishParcelFetch(seq);
  }
}

async function loadListings() {
  const list = document.getElementById("listing-list");
  const countEl = document.getElementById("listing-count");
  if (!list || !countEl) return;
  const params = new URLSearchParams();
  params.set("only_private", document.getElementById("filter-private").checked ? "true" : "false");
  params.set("only_opportunities", document.getElementById("filter-opportunities").checked ? "true" : "false");
  const listingThreshold = document.getElementById("listing-min-discount");
  if (listingThreshold && listingThreshold.value !== "") params.set("min_discount", listingThreshold.value);
  try {
    const response = await fetch("/api/listings?" + params.toString());
    const payload = await readApiJson(response, "Nie udało się odczytać listy ogłoszeń.");
    const items = payload.items || [];
    countEl.textContent = String(items.length);
    if (!items.length) {
      list.innerHTML = `<li class="note">Brak zapisanych ogłoszeń dla tego filtra.</li>`;
      return;
    }
    list.innerHTML = "";
    items.forEach((item) => {
      const li = document.createElement("li");
      li.className = "listing-item";
      const badgeClass = item.seller_type === "prywatne" ? "private" : item.seller_type === "biuro" ? "agency" : "unknown";
      const price = item.price_pln != null ? formatMoney(item.price_pln) : "brak ceny";
      const rate = item.price_per_m2 != null ? `${rateFmt.format(item.price_per_m2)}\u00a0zł/m²` : "brak\u00a0zł/m²";
      const discount = item.discount_pct != null ? ` · rabat ${pctFmt.format(item.discount_pct)}%` : "";
      li.innerHTML = `
        <div class="chips">
          <span class="chip ${badgeClass}">${escapeHtml(item.seller_badge || "Do potwierdzenia")}</span>
          ${item.is_opportunity ? `<span class="chip opportunity">okazja ≥${pctFmt.format(item.opportunity_threshold_pct ?? opportunityThreshold)}%</span>` : ""}
        </div>
        <strong>${escapeHtml(item.title || "Ogłoszenie bez tytułu")}</strong>
        <span class="meta">${escapeHtml(item.source_label || "wklejone ręcznie")}${item.portal ? " · " + escapeHtml(item.portal) : ""} · ${escapeHtml(item.location_text || "brak lokalizacji")}${item.teryt ? " · TERYT " + escapeHtml(item.teryt) : ""}</span>
        <span class="price">${escapeHtml(price)} · ${escapeHtml(rate)}${escapeHtml(discount)}</span>
        <div class="listing-item-actions">
          ${item.teryt ? `<button type="button" data-apply="${item.id}">Prześwietl działkę</button>` : ""}
          <button type="button" class="danger" data-delete="${item.id}">Usuń</button>
        </div>
      `;
      const applyBtn = li.querySelector("[data-apply]");
      if (applyBtn) {
        applyBtn.addEventListener("click", () => {
          currentListing = item;
          applyCurrentListing();
        });
      }
      li.querySelector("[data-delete]").addEventListener("click", () => deleteListing(item.id));
      list.appendChild(li);
    });
  } catch (error) {
    countEl.textContent = "0";
    list.innerHTML = `<li class="note">${escapeHtml(error.message || "Nie udało się odczytać listy ogłoszeń.")}</li>`;
  }
}

async function deleteListing(listingId) {
  try {
    const response = await fetch("/api/listings/" + encodeURIComponent(listingId), { method: "DELETE" });
    await readApiJson(response, "Nie udało się usunąć ogłoszenia. Warto spróbować ponownie za chwilę.");
    loadListings();
  } catch (error) {
    setListingStatus(error.message, "err");
  }
}

function setInboundStatus(message, kind) {
  const el = document.getElementById("inbound-status");
  if (!el) return;
  el.hidden = !message;
  el.textContent = message || "";
  el.classList.toggle("ok", kind === "ok");
  el.classList.toggle("err", kind === "err");
}

function bindInboundMailbox() {
  const copyBtn = document.getElementById("inbound-copy");
  const regenBtn = document.getElementById("inbound-regenerate");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const addressEl = document.getElementById("inbound-address");
      const value = addressEl ? addressEl.textContent.replace(/\s+/g, "").trim() : "";
      if (!value) return;
      try {
        await navigator.clipboard.writeText(value);
        setInboundStatus("Adres odbiorczy został skopiowany.", "ok");
      } catch (error) {
        setInboundStatus("Adres jest widoczny powyżej. Można go skopiować ręcznie.", "ok");
      }
    });
  }
  if (regenBtn) {
    regenBtn.addEventListener("click", regenerateInboundMailbox);
  }
}

async function loadInboundMailbox() {
  const gate = document.getElementById("inbound-gate");
  const body = document.getElementById("inbound-mailbox-body");
  if (!gate || !body) return;
  try {
    const response = await fetch("/api/inbound/mailbox");
    if (response.status === 401 || response.status === 403) {
      gate.hidden = false;
      body.hidden = true;
      gate.textContent = "Adres do przekazywania alertów pojawia się po zalogowaniu, przy aktywnym trialu albo abonamencie.";
      return;
    }
    const payload = await readApiJson(response, "Nie udało się odczytać adresu odbiorczego.");
    gate.hidden = true;
    body.hidden = false;
    renderInboundMailbox(payload);
  } catch (error) {
    gate.hidden = false;
    body.hidden = true;
    gate.textContent = error.message || "Nie udało się odczytać adresu odbiorczego.";
  }
}

async function regenerateInboundMailbox() {
  setInboundStatus("Trwa generowanie nowego adresu odbiorczego.", null);
  try {
    const response = await fetch("/api/inbound/mailbox/regenerate", { method: "POST" });
    const payload = await readApiJson(response, "Nie udało się wygenerować nowego adresu.");
    renderInboundMailbox(payload);
    setInboundStatus(payload.message || "Wygenerowano nowy adres odbiorczy.", "ok");
  } catch (error) {
    setInboundStatus(error.message, "err");
  }
}

function renderInboundMailbox(payload) {
  const addressEl = document.getElementById("inbound-address");
  if (addressEl) {
    const address = payload.address || "";
    const at = address.indexOf("@");
    addressEl.replaceChildren();
    if (at > 0) {
      addressEl.append(address.slice(0, at + 1), document.createElement("wbr"), address.slice(at + 1));
    } else {
      addressEl.textContent = address;
    }
  }
  const box = document.getElementById("inbound-confirmations");
  const items = payload.confirmations || [];
  if (box) {
    if (!items.length) {
      box.hidden = true;
      box.innerHTML = "";
    } else {
      box.hidden = false;
      box.innerHTML = items.map((item) => {
        const code = item.confirmation_code
          ? `<p>Kod potwierdzenia: <strong>${escapeHtml(item.confirmation_code)}</strong></p>`
          : "";
        const link = item.confirmation_url
          ? `<p><a href="${escapeAttr(item.confirmation_url)}" target="_blank" rel="noreferrer">Otwórz link potwierdzenia przekazywania</a></p>`
          : "";
        return `<div>
          <strong>Potwierdzenie przekazywania${item.provider ? " · " + escapeHtml(item.provider) : ""}</strong>
          ${code}${link}
          <button type="button" class="filterbtn" data-dismiss-confirmation="${item.id}">Oznacz jako potwierdzone</button>
        </div>`;
      }).join("");
      box.querySelectorAll("[data-dismiss-confirmation]").forEach((button) => {
        button.addEventListener("click", () => dismissInboundConfirmation(button.getAttribute("data-dismiss-confirmation")));
      });
    }
  }
  const help = document.getElementById("inbound-instructions");
  if (help) {
    help.innerHTML = (payload.instructions || []).map((item) => (
      `<p><strong>${escapeHtml(item.portal)}</strong> — ${escapeHtml(item.steps)}</p>`
    )).join("");
  }
}

async function dismissInboundConfirmation(confirmationId) {
  try {
    const response = await fetch("/api/inbound/confirmations/" + encodeURIComponent(confirmationId) + "/dismiss", {
      method: "POST",
    });
    await readApiJson(response, "Nie udało się oznaczyć potwierdzenia.");
    loadInboundMailbox();
  } catch (error) {
    setInboundStatus(error.message, "err");
  }
}

function bindMarketPanel() {
  const openBtn = document.getElementById("market-open");
  const closeBtn = document.getElementById("market-close");
  const drawer = document.getElementById("market-drawer");
  const filters = document.getElementById("market-filters");
  const watchForm = document.getElementById("market-watch-form");
  if (!openBtn || !drawer) return;
  openBtn.addEventListener("click", () => {
    drawer.hidden = false;
    loadMarketListings();
    loadMarketWatch();
  });
  if (closeBtn) closeBtn.addEventListener("click", () => { drawer.hidden = true; });
  if (filters) filters.addEventListener("submit", (event) => {
    event.preventDefault();
    loadMarketListings();
  });
  if (watchForm) watchForm.addEventListener("submit", saveMarketWatch);
  const params = new URLSearchParams(window.location.search);
  const listingId = params.get("ogloszenie");
  const teryt = params.get("teryt") || params.get("q") || params.get("query");
  if (teryt && queryEl) {
    queryEl.value = teryt;
    runAnalyze({ query: teryt });
  }
  if (listingId) {
    drawer.hidden = false;
    loadMarketListings().then(() => highlightMarketListing(listingId));
  }
}

function setMarketStatus(message, kind) {
  const el = document.getElementById("market-status");
  if (!el) return;
  el.hidden = !message;
  el.textContent = message || "";
  el.classList.toggle("ok", kind === "ok");
  el.classList.toggle("err", kind === "err");
}

function marketQuery() {
  const params = new URLSearchParams();
  const gmina = (document.getElementById("market-filter-gmina") || {}).value || "";
  const powiat = (document.getElementById("market-filter-powiat") || {}).value || "";
  const minPrice = (document.getElementById("market-filter-min-price") || {}).value || "";
  const maxPrice = (document.getElementById("market-filter-max-price") || {}).value || "";
  const minArea = (document.getElementById("market-filter-min-area") || {}).value || "";
  const maxArea = (document.getElementById("market-filter-max-area") || {}).value || "";
  if (gmina.trim()) params.set("gmina", gmina.trim());
  if (powiat.trim()) params.set("powiat", powiat.trim());
  if (minPrice.trim()) params.set("min_price", minPrice.trim().replace(",", "."));
  if (maxPrice.trim()) params.set("max_price", maxPrice.trim().replace(",", "."));
  if (minArea.trim()) params.set("min_area", minArea.trim().replace(",", "."));
  if (maxArea.trim()) params.set("max_area", maxArea.trim().replace(",", "."));
  params.set("only_opportunities", document.getElementById("market-filter-opportunities").checked ? "true" : "false");
  params.set("watch_only", document.getElementById("market-filter-watch").checked ? "true" : "false");
  return params;
}

async function loadMarketListings() {
  const list = document.getElementById("market-list");
  const countEl = document.getElementById("market-count");
  const gate = document.getElementById("market-gate");
  const sourcesEl = document.getElementById("market-sources");
  if (!list || !countEl) return;
  try {
    const response = await fetch("/api/market/listings?" + marketQuery().toString(), {
      headers: authHeaders(),
      credentials: "same-origin",
    });
    const payload = await response.json().catch(() => ({}));
    if (response.status === 401 || response.status === 403) {
      if (gate) {
        gate.hidden = false;
        gate.textContent = "Ogłoszenia z rynku są dostępne od planu Start albo w trakcie trialu.";
      }
      const filters = document.getElementById("market-filters");
      if (filters) filters.hidden = true;
      const head = document.getElementById("market-list-head");
      if (head) head.hidden = true;
      const limitNote = document.getElementById("market-limit");
      if (limitNote) limitNote.hidden = true;
      list.innerHTML = "";
      countEl.textContent = "0";
      return;
    }
    if (!response.ok) throw new Error(payload.detail || "Nie udało się odczytać ogłoszeń z rynku.");
    if (gate) gate.hidden = true;
    const filters = document.getElementById("market-filters");
    if (filters) filters.hidden = false;
    const head = document.getElementById("market-list-head");
    if (head) head.hidden = false;
    const items = payload.items || [];
    countEl.textContent = String(items.length);
    const limitNote = document.getElementById("market-limit");
    if (limitNote) limitNote.hidden = items.length < 200;
    const enabled = (payload.sources || []).filter((item) => item.enabled).map((item) => item.name);
    if (sourcesEl) {
      sourcesEl.textContent = enabled.length
        ? "Włączone źródła: " + enabled.join("; ") + ". Pozostałe portale zostają wyłączone, a link z nich można wkleić ręcznie."
        : "Brak włączonych źródeł automatycznego skanu.";
    }
    if (!items.length) {
      list.innerHTML = `<li class="note">Brak ogłoszeń dla tego filtra. Skan w tle uzupełnia listę co kilka godzin.</li>`;
      return;
    }
    list.innerHTML = "";
    items.forEach((item) => {
      const li = document.createElement("li");
      li.className = "listing-item market-item";
      li.id = "market-item-" + item.id;
      const price = item.price_pln != null ? formatMoney(item.price_pln) : "brak ceny";
      const rate = item.price_per_m2 != null ? `${rateFmt.format(item.price_per_m2)}\u00a0zł/m²` : "brak\u00a0zł/m²";
      const discount = item.discount_pct != null ? ` · rabat ${pctFmt.format(item.discount_pct)}%` : "";
      const note = item.rcn_note || "";
      li.innerHTML = `
        <div class="chips">
          ${item.is_opportunity ? `<span class="chip opportunity">okazja ≥${pctFmt.format(item.opportunity_threshold_pct ?? opportunityThreshold)}%</span>` : ""}
        </div>
        <strong>${escapeHtml(item.title || "Ogłoszenie bez tytułu")}</strong>
        <span class="meta">${escapeHtml(item.location_text || item.gmina || "brak lokalizacji")}${item.listed_at ? " · " + escapeHtml(item.listed_at) : ""}</span>
        <span class="price">${escapeHtml(price)} · ${escapeHtml(rate)}${escapeHtml(discount)}</span>
        <span class="meta">${escapeHtml(note)}</span>
        <div class="listing-item-actions">
          ${item.source_url ? `<a href="${escapeAttr(item.source_url)}" target="_blank" rel="noreferrer">Źródło ogłoszenia</a>` : ""}
          ${item.teryt ? `<button type="button" data-market-teryt="${escapeAttr(item.teryt)}">Prześwietl działkę</button>` : ""}
        </div>
      `;
      const analyze = li.querySelector("[data-market-teryt]");
      if (analyze) {
        analyze.addEventListener("click", () => {
          queryEl.value = item.teryt;
          document.getElementById("market-drawer").hidden = true;
          document.getElementById("search-form").requestSubmit();
        });
      }
      list.appendChild(li);
    });
  } catch (error) {
    countEl.textContent = "0";
    list.innerHTML = `<li class="note">${escapeHtml(error.message || "Nie udało się odczytać ogłoszeń z rynku.")}</li>`;
  }
}

function highlightMarketListing(listingId) {
  const node = document.getElementById("market-item-" + listingId);
  if (node) node.scrollIntoView({ block: "center" });
}

async function loadMarketWatch() {
  const form = document.getElementById("market-watch-form");
  if (!form) return;
  try {
    const response = await fetch("/api/market/watch", { headers: authHeaders(), credentials: "same-origin" });
    if (!response.ok) return;
    const payload = await response.json();
    const watch = payload.watch || {};
    document.getElementById("market-auto-alerts").checked = watch.auto_alerts !== false;
    const tenderToggle = document.getElementById("market-tender-alerts");
    if (tenderToggle) tenderToggle.checked = watch.tender_alerts !== false;
    document.getElementById("market-areas").value = (watch.areas || []).join(", ");
    document.getElementById("market-min-price").value = watch.min_price_pln ?? "";
    document.getElementById("market-max-price").value = watch.max_price_pln ?? "";
    document.getElementById("market-min-area").value = watch.min_area_m2 ?? "";
    document.getElementById("market-max-area").value = watch.max_area_m2 ?? "";
  } catch {
    /* Ustawienia obserwacji zostają przy wartościach formularza. */
  }
}

async function saveMarketWatch(event) {
  event.preventDefault();
  const status = document.getElementById("market-watch-status");
  const areas = String(document.getElementById("market-areas").value || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  const payload = {
    auto_alerts: document.getElementById("market-auto-alerts").checked,
    tender_alerts: document.getElementById("market-tender-alerts")
      ? document.getElementById("market-tender-alerts").checked
      : true,
    areas,
    min_price_pln: optionalNumber(document.getElementById("market-min-price").value),
    max_price_pln: optionalNumber(document.getElementById("market-max-price").value),
    min_area_m2: optionalNumber(document.getElementById("market-min-area").value),
    max_area_m2: optionalNumber(document.getElementById("market-max-area").value),
  };
  try {
    const response = await fetch("/api/market/watch", {
      method: "PUT",
      headers: authHeaders(),
      credentials: "same-origin",
      body: JSON.stringify(payload),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || "Nie udało się zapisać obserwacji rynku.");
    if (status) {
      status.hidden = false;
      status.textContent = body.message || "Ustawienia obserwacji ogłoszeń z rynku zostały zapisane.";
    }
  } catch (error) {
    if (status) {
      status.hidden = false;
      status.textContent = error.message;
    }
  }
}

function listingSavePayload(item) {
  return {
    source_url: item.source_url || null,
    title: item.title || null,
    location_text: item.location_text || null,
    teryt: item.teryt || null,
    price_pln: item.price_pln,
    area_m2: item.area_m2,
    seller_type: item.seller_type || null,
    seller_signals: item.seller_signals || null,
    raw_excerpt: item.raw_excerpt || null,
    gmina: item.gmina || null,
    powiat: item.powiat || null,
  };
}

let planEventsPayload = null;
let planGminy = [];

function bindPlanChangesPanel() {
  const openBtn = document.getElementById("plan-changes-open");
  const closeBtn = document.getElementById("plan-changes-close");
  const drawer = document.getElementById("plan-changes-drawer");
  if (openBtn && drawer) {
    openBtn.addEventListener("click", () => {
      drawer.hidden = false;
      loadPlanChanges();
    });
  }
  if (closeBtn && drawer) {
    closeBtn.addEventListener("click", () => {
      drawer.hidden = true;
    });
  }
  ["plan-filter-county", "plan-filter-gmina", "plan-filter-kind", "plan-filter-type"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("change", () => {
      if (id === "plan-filter-county") fillGminaSelects();
      renderPlanTimeline();
    });
  });
  const form = document.getElementById("plan-watch-gmina-form");
  if (form) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const select = document.getElementById("plan-watch-gmina");
      const teryt = select ? select.value : "";
      await savePlanWatch({ kind: "gmina", gmina_teryt: teryt }, "plan-watch-status");
    });
  }
}

async function loadPlanGminy() {
  if (planGminy.length) return planGminy;
  try {
    const response = await fetch("/api/plan-gminy");
    const payload = await readApiJson(response, "Nie udało się odczytać listy gmin.");
    planGminy = payload.items || [];
    if (payload.regions) regionsPayload = payload.regions;
  } catch {
    planGminy = [];
  }
  fillGminaSelects();
  return planGminy;
}

function planGminaOptionLabel(item) {
  const label = item.label || item.name;
  if (item.county && !String(label).includes(item.county)) return `${label} · ${item.county}`;
  return label;
}

function fillGminaSelects() {
  fillRegionPickers();
  const county = (document.getElementById("plan-filter-county") || {}).value || "";
  const watchPowiat = (document.getElementById("plan-watch-powiat") || {}).value || "";
  const watchSearch = ((document.getElementById("plan-watch-gmina-search") || {}).value || "").trim().toLowerCase();
  const filterSearch = ((document.getElementById("plan-filter-gmina-search") || {}).value || "").trim().toLowerCase();
  const watchOptions = planGminy
    .filter((item) => !watchPowiat || item.county === watchPowiat)
    .filter((item) => !watchSearch || `${item.name} ${item.label || ""}`.toLowerCase().includes(watchSearch))
    .map((item) => `<option value="${escapeAttr(item.teryt)}">${escapeHtml(planGminaOptionLabel(item))}</option>`)
    .join("");
  const filterOptions = planGminy
    .filter((item) => !county || item.county === county)
    .filter((item) => !filterSearch || `${item.name} ${item.label || ""}`.toLowerCase().includes(filterSearch))
    .map((item) => `<option value="${escapeAttr(item.teryt)}">${escapeHtml(planGminaOptionLabel(item))}</option>`)
    .join("");
  const watch = document.getElementById("plan-watch-gmina");
  if (watch) {
    const previous = watch.value;
    watch.innerHTML = `<option value="">wybierz gminę</option>${watchOptions}`;
    if ([...watch.options].some((option) => option.value === previous)) watch.value = previous;
  }
  const filter = document.getElementById("plan-filter-gmina");
  if (filter) {
    const previous = filter.value;
    filter.innerHTML = `<option value="">wszystkie</option>${filterOptions}`;
    if ([...filter.options].some((option) => option.value === previous)) filter.value = previous;
  }
}

async function loadPlanChanges() {
  await loadPlanGminy();
  const box = document.getElementById("plan-changes");
  const status = document.getElementById("plan-changes-status");
  try {
    const response = await fetch("/api/plan-events");
    planEventsPayload = await readApiJson(response, "Nie udało się odczytać zmian planów.");
  } catch (error) {
    if (box) box.innerHTML = `<h2>Zmiany planów</h2><p class="note">${escapeHtml(error.message)}</p>`;
    if (status) status.textContent = error.message;
    return;
  }
  renderPlanSidebar();
  renderPlanTimeline();
}

function renderPlanSidebar() {
  const box = document.getElementById("plan-changes");
  if (!box) return;
  const items = ((planEventsPayload && planEventsPayload.items) || []).slice(0, 6);
  const rows = items.map((item) => planEventHtml(item, false)).join("") || "<p class=\"note\">Na osi czasu nie ma jeszcze zdarzeń. Pierwszy udany odczyt zapisuje stan rejestrów.</p>";
  box.innerHTML = `<h2>Zmiany planów</h2>
    <p class="note">MPZP i plan ogólny z rejestrów oraz BIP. Pełna oś czasu jest w panelu Zmiany planów.</p>
    ${rows}
    <button type="button" class="filterbtn" id="plan-changes-more">Otwórz oś czasu</button>`;
  const more = document.getElementById("plan-changes-more");
  if (more) {
    more.addEventListener("click", () => {
      const drawer = document.getElementById("plan-changes-drawer");
      if (drawer) drawer.hidden = false;
      renderPlanTimeline();
    });
  }
}

function renderPlanTimeline() {
  const list = document.getElementById("plan-changes-timeline");
  const status = document.getElementById("plan-changes-status");
  if (!list) return;
  const county = (document.getElementById("plan-filter-county") || {}).value || "";
  const gmina = (document.getElementById("plan-filter-gmina") || {}).value || "";
  const kind = (document.getElementById("plan-filter-kind") || {}).value || "";
  const stage = (document.getElementById("plan-filter-type") || {}).value || "";
  const items = ((planEventsPayload && planEventsPayload.items) || [])
    .filter((item) => !county || item.county === county)
    .filter((item) => !gmina || item.gmina_teryt === gmina)
    .filter((item) => !kind || item.plan_kind === kind)
    .filter((item) => !stage || item.event_type === stage);
  list.innerHTML = items.map((item) => `<li>${planEventHtml(item, true)}</li>`).join("")
    || "<li class=\"note\">Brak zdarzeń dla wybranych filtrów.</li>";
  if (status) {
    const errors = ((planEventsPayload && planEventsPayload.sources) || []).filter((item) => item.last_error);
    status.textContent = errors.length
      ? `Część źródeł nie odpowiedziała (${errors.length}). Poprzedni udany odczyt zostaje na osi czasu.`
      : `${items.length} zdarzeń na osi czasu.`;
  }
}

function planEventHtml(item, detailed) {
  const changed = (item.impacts || []).some((impact) => impact.przeznaczenie_changed);
  const deadline = item.deadline ? `Termin uwag / wniosków: ${escapeHtml(item.deadline)}` : "Termin uwag nie został odczytany z ogłoszenia.";
  const link = item.source_url
    ? `<a class="link" href="${escapeAttr(item.source_url)}" target="_blank" rel="noreferrer">Źródło</a>`
    : "";
  const impacts = detailed
    ? (item.impacts || []).map((impact) => {
        const flag = impact.przeznaczenie_changed ? `<span class="plan-flag">zmiana przeznaczenia</span>` : "";
        return `<p>${flag} ${escapeHtml(impact.teryt)}: ${escapeHtml(impact.old_zone || "brak danych")} → ${escapeHtml(impact.new_zone || "brak danych")}</p>`;
      }).join("")
    : "";
  return `<article class="plan-event${changed ? " changed" : ""}">
    ${changed ? `<span class="plan-flag">zmiana przeznaczenia</span>` : ""}
    <h3>${escapeHtml(item.commune || item.gmina_teryt || "")} · ${escapeHtml(item.plan_kind_label || item.plan_kind || "")}</h3>
    <p>${escapeHtml(item.event_type_label || item.event_type || "")}</p>
    <p>${escapeHtml(item.title || "")}</p>
    <p class="note">${deadline}</p>
    ${impacts}
    ${link}
  </article>`;
}

async function loadPlanWatchSettings() {
  await loadPlanGminy();
  const list = document.getElementById("plan-watch-list");
  if (!list) return;
  try {
    const response = await fetch("/api/plan-watches", { headers: authHeaders(), credentials: "same-origin" });
    if (response.status === 401) {
      list.innerHTML = "<li class=\"note\">Obserwacje zapisuje się po zalogowaniu albo zapisie adresu.</li>";
      return;
    }
    const payload = await readApiJson(response, "Nie udało się odczytać obserwacji.");
    const items = payload.items || [];
    list.innerHTML = items.map((item) => {
      const label = item.kind === "parcel"
        ? `Działka ${item.teryt}`
        : `Gmina ${item.commune || item.gmina_teryt}`;
      return `<li><span>${escapeHtml(label)}</span><button type="button" class="auth-link" data-watch-id="${item.id}">Usuń</button></li>`;
    }).join("") || "<li class=\"note\">Nie obserwuje się jeszcze żadnej gminy ani działki.</li>";
    list.querySelectorAll("[data-watch-id]").forEach((button) => {
      button.addEventListener("click", () => removePlanWatch(button.getAttribute("data-watch-id")));
    });
  } catch (error) {
    list.innerHTML = `<li class="note">${escapeHtml(error.message)}</li>`;
  }
}

async function savePlanWatch(body, statusId) {
  const status = document.getElementById(statusId || "plan-watch-status") || document.getElementById("watch-parcel-status");
  try {
    const response = await fetch("/api/plan-watches", {
      method: "POST",
      headers: authHeaders(),
      credentials: "same-origin",
      body: JSON.stringify(body),
    });
    const payload = await readApiJson(response, "Nie udało się zapisać obserwacji.");
    if (status) {
      status.hidden = false;
      status.textContent = payload.message || "Obserwacja została zapisana.";
    }
    await loadPlanWatchSettings();
  } catch (error) {
    if (status) {
      status.hidden = false;
      status.textContent = error.message;
    }
  }
}

async function removePlanWatch(watchId) {
  try {
    const response = await fetch("/api/plan-watches/" + encodeURIComponent(watchId), {
      method: "DELETE",
      headers: authHeaders(),
      credentials: "same-origin",
    });
    await readApiJson(response, "Nie udało się usunąć obserwacji.");
    await loadPlanWatchSettings();
  } catch (error) {
    const status = document.getElementById("plan-watch-status");
    if (status) {
      status.hidden = false;
      status.textContent = error.message;
    }
  }
}

function bindPlanWatch(report) {
  const parcelBtn = document.getElementById("watch-parcel-btn");
  const gminaBtn = document.getElementById("watch-gmina-btn");
  if (parcelBtn) {
    parcelBtn.addEventListener("click", () => {
      savePlanWatch({
        kind: "parcel",
        teryt: report.teryt,
        commune: report.commune,
        county: report.county,
      }, "watch-parcel-status");
    });
  }
  if (gminaBtn) {
    gminaBtn.addEventListener("click", () => {
      savePlanWatch({
        kind: "gmina",
        teryt: report.teryt,
        commune: report.commune,
        county: report.county,
      }, "watch-parcel-status");
    });
  }
}

async function loadParcelPlanContext(report) {
  const box = document.getElementById("parcel-plan-context");
  if (!box || !report.teryt) return;
  try {
    const response = await fetch("/api/plan-events/parcel?teryt=" + encodeURIComponent(report.teryt));
    const payload = await readApiJson(response, "Nie udało się odczytać procedur planu dla tej gminy.");
    const pending = payload.pending || [];
    const change = payload.latest_change;
    const flag = change
      ? `<p class="plan-flag">zmiana przeznaczenia: ${escapeHtml(change.old_zone || "brak danych")} → ${escapeHtml(change.new_zone || "brak danych")}</p>`
      : "";
    const rows = pending.slice(0, 5).map((item) => {
      const deadline = item.deadline ? ` · termin ${escapeHtml(item.deadline)}` : "";
      return `<p>${escapeHtml(item.plan_kind_label || item.plan_kind || "")}: ${escapeHtml(item.event_type_label || item.event_type || "")}${deadline}<br><span class="note">${escapeHtml(item.title || "")}</span></p>`;
    }).join("") || "<p class=\"note\">Dla tej gminy nie widać teraz otwartej procedury planu w odczytanych źródłach.</p>";
    box.innerHTML = `${flag}<div class="section"><h3>Procedury planu w gminie</h3>${rows}</div>`;
  } catch (error) {
    box.innerHTML = `<p class="note">${escapeHtml(error.message)}</p>`;
  }
}

function isMobileLayout() {
  return window.matchMedia("(max-width: 768px)").matches;
}

let mobileTab = "mapa";
let mobileNavReturnTab = "mapa";

function revealMobileMap() {
  if (!isMobileLayout()) return;
  setMobileTab("mapa");
}

function syncLayerToggleLabel() {
  const panel = document.getElementById("layer-switcher");
  const toggle = document.getElementById("layer-toggle");
  if (!panel || !toggle) return;
  const collapsed = panel.classList.contains("is-collapsed");
  toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
  toggle.setAttribute("aria-controls", "layer-switcher-body");
  toggle.textContent = collapsed ? "Warstwy" : "Ukryj";
  toggle.setAttribute("aria-label", collapsed ? "Pokaż warstwy mapy" : "Ukryj warstwy mapy");
}

const PARCEL_SHEET_KEY = "radar-gruntow-parcel-sheet";
let parcelSheetCollapsed = false;
let parcelSheetMeta = { name: "Działka", figure: "" };
let parcelSheetSwipe = null;
let parcelSheetDidSwipe = false;
let parcelSheetResizeTimer = 0;

try {
  parcelSheetCollapsed = sessionStorage.getItem(PARCEL_SHEET_KEY) === "collapsed";
} catch (error) {
  parcelSheetCollapsed = false;
}

function parcelSheetSummaryFromReport(report) {
  if (!report) return { name: "Działka", figure: "" };
  const number = report.parcel_number || "";
  const precinct = report.precinct || "";
  const name = [number, precinct].filter(Boolean).join(" · ") || report.teryt || "Działka";
  const valuation = report.valuation || {};
  const area = report.area || {};
  let figure = "";
  if (valuation.ready && valuation.median_per_m2 != null) {
    figure = `${rateFmt.format(valuation.median_per_m2)}\u00a0zł/m²`;
  } else if (area.ewid_m2 != null) {
    figure = `${areaFmt.format(area.ewid_m2)}\u00a0m²`;
  } else if (area.geom_m2 != null) {
    figure = `${areaFmt.format(area.geom_m2)}\u00a0m²`;
  }
  return { name, figure };
}

function resizeMapSoon() {
  requestAnimationFrame(() => {
    map.resize();
  });
}

function rememberParcelSheetState() {
  try {
    sessionStorage.setItem(PARCEL_SHEET_KEY, parcelSheetCollapsed ? "collapsed" : "expanded");
  } catch (error) {
    /* sessionStorage może być niedostępne */
  }
}

function parcelSheetToggleLabel() {
  return parcelSheetCollapsed ? "Rozwiń panel działki" : "Zwiń panel działki";
}

function parcelCardOpen() {
  return Boolean(cardEl && !cardEl.hidden);
}

function syncParcelSheetUi() {
  if (!cardEl) return;
  const sheetOpen = parcelCardOpen();
  const collapsed = sheetOpen && parcelSheetCollapsed;
  cardEl.classList.toggle("is-sheet", sheetOpen);
  cardEl.classList.toggle("is-collapsed", collapsed);
  document.body.classList.toggle("parcel-sheet-open", sheetOpen && isMobileLayout());
  document.body.classList.toggle("parcel-sheet-collapsed", collapsed && isMobileLayout());
  const label = parcelSheetToggleLabel();
  const expanded = collapsed ? "false" : "true";
  cardEl.querySelectorAll(".parcel-sheet-toggle, .parcel-sheet-handle").forEach((button) => {
    button.setAttribute("aria-expanded", expanded);
    button.setAttribute("aria-controls", "parcel-sheet-body");
    button.setAttribute("aria-label", label);
  });
  const nameEl = cardEl.querySelector(".parcel-sheet-name");
  const figureEl = cardEl.querySelector(".parcel-sheet-figure");
  if (nameEl) nameEl.textContent = parcelSheetMeta.name || "Działka";
  if (figureEl) figureEl.textContent = parcelSheetMeta.figure || "";
}

function setParcelSheetCollapsed(collapsed) {
  parcelSheetCollapsed = Boolean(collapsed);
  rememberParcelSheetState();
  syncParcelSheetUi();
  resizeMapSoon();
  clearTimeout(parcelSheetResizeTimer);
  parcelSheetResizeTimer = setTimeout(() => map.resize(), 300);
}

function toggleParcelSheet() {
  if (!cardEl || cardEl.hidden) return;
  if (parcelSheetDidSwipe) {
    parcelSheetDidSwipe = false;
    return;
  }
  setParcelSheetCollapsed(!parcelSheetCollapsed);
}

function bindParcelSheetSwipe(node) {
  if (!node || node.dataset.swipeBound === "1") return;
  node.dataset.swipeBound = "1";
  node.addEventListener("pointerdown", (event) => {
    if (!isMobileLayout() || event.button) return;
    parcelSheetDidSwipe = false;
    parcelSheetSwipe = { id: event.pointerId, y: event.clientY, x: event.clientX };
    if (node.setPointerCapture) node.setPointerCapture(event.pointerId);
  });
  node.addEventListener("pointerup", (event) => {
    if (!parcelSheetSwipe || parcelSheetSwipe.id !== event.pointerId) return;
    const dy = event.clientY - parcelSheetSwipe.y;
    const dx = event.clientX - parcelSheetSwipe.x;
    parcelSheetSwipe = null;
    if (Math.abs(dy) < 36 || Math.abs(dy) <= Math.abs(dx)) return;
    parcelSheetDidSwipe = true;
    setParcelSheetCollapsed(dy > 0);
  });
  node.addEventListener("pointercancel", () => {
    parcelSheetSwipe = null;
  });
}

function unmountParcelSheet() {
  if (!cardEl) return;
  const body = cardEl.querySelector(":scope > .parcel-sheet-body");
  cardEl.querySelector(":scope > .parcel-sheet-handle")?.remove();
  cardEl.querySelector(":scope > .parcel-sheet-bar")?.remove();
  if (body) {
    while (body.firstChild) cardEl.insertBefore(body.firstChild, body);
    body.remove();
  }
  cardEl.classList.remove("is-sheet", "is-collapsed");
  document.body.classList.remove("parcel-sheet-open", "parcel-sheet-collapsed");
}

function mountParcelSheet() {
  if (!cardEl || cardEl.hidden) return;
  let body = cardEl.querySelector(":scope > .parcel-sheet-body");
  if (!body) {
    body = document.createElement("div");
    body.className = "parcel-sheet-body";
    body.id = "parcel-sheet-body";
    while (cardEl.firstChild) body.appendChild(cardEl.firstChild);
    cardEl.appendChild(body);
  }
  if (!cardEl.querySelector(":scope > .parcel-sheet-handle")) {
    const handle = document.createElement("button");
    handle.type = "button";
    handle.className = "parcel-sheet-handle";
    handle.innerHTML = "<span aria-hidden=\"true\"></span>";
    handle.addEventListener("click", toggleParcelSheet);
    bindParcelSheetSwipe(handle);
    cardEl.insertBefore(handle, body);
  }
  if (!cardEl.querySelector(":scope > .parcel-sheet-bar")) {
    const bar = document.createElement("div");
    bar.className = "parcel-sheet-bar";
    bar.innerHTML = `
      <button type="button" class="parcel-sheet-toggle">
        <span class="parcel-sheet-copy">
          <strong class="parcel-sheet-name"></strong>
          <span class="parcel-sheet-figure"></span>
        </span>
        <span class="parcel-sheet-chevron" aria-hidden="true"></span>
      </button>
      <button type="button" class="parcel-sheet-close" aria-label="Zamknij panel działki">×</button>
    `;
    const toggle = bar.querySelector(".parcel-sheet-toggle");
    const close = bar.querySelector(".parcel-sheet-close");
    toggle.addEventListener("click", toggleParcelSheet);
    close.addEventListener("click", () => hideCard());
    cardEl.insertBefore(bar, body);
  }
  syncParcelSheetUi();
  resizeMapSoon();
}

function syncMobileHeaderHeight() {
  const top = document.querySelector(".top");
  if (!top) return;
  document.documentElement.style.setProperty("--mobile-header-h", `${top.offsetHeight}px`);
}

function setMobileTab(tab) {
  if (tab === "menu") {
    openMobileNav();
    return;
  }
  mobileTab = tab === "dzialki" ? "dzialki" : "mapa";
  document.body.classList.toggle("mobile-tab-mapa", mobileTab === "mapa");
  document.body.classList.toggle("mobile-tab-dzialki", mobileTab === "dzialki");
  document.querySelectorAll(".mobile-tab").forEach((button) => {
    const current = button.getAttribute("data-mobile-tab") === mobileTab;
    if (button.getAttribute("data-mobile-tab") === "menu") {
      button.classList.remove("is-active");
      button.removeAttribute("aria-current");
      return;
    }
    button.classList.toggle("is-active", current);
    if (current) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  closeMobileNav(false);
  if (mobileTab === "mapa") {
    requestAnimationFrame(() => {
      map.resize();
    });
  }
}

function openMobileNav() {
  if (!isMobileLayout()) return;
  mobileNavReturnTab = mobileTab;
  document.body.classList.add("mobile-nav-open");
  const backdrop = document.getElementById("nav-backdrop");
  const toggle = document.getElementById("nav-toggle");
  const menuTab = document.querySelector('.mobile-tab[data-mobile-tab="menu"]');
  if (backdrop) backdrop.hidden = false;
  if (toggle) {
    toggle.setAttribute("aria-expanded", "true");
    toggle.setAttribute("aria-label", "Zamknij menu");
  }
  if (menuTab) {
    menuTab.classList.add("is-active");
    menuTab.setAttribute("aria-expanded", "true");
  }
  const nav = document.getElementById("site-nav");
  const first = nav && nav.querySelector("button, a");
  if (first) first.focus();
}

function closeMobileNav(restoreFocus) {
  const wasOpen = document.body.classList.contains("mobile-nav-open");
  document.body.classList.remove("mobile-nav-open");
  const backdrop = document.getElementById("nav-backdrop");
  const toggle = document.getElementById("nav-toggle");
  const menuTab = document.querySelector('.mobile-tab[data-mobile-tab="menu"]');
  if (backdrop) backdrop.hidden = true;
  if (toggle) {
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "Otwórz menu");
  }
  if (menuTab) {
    menuTab.classList.remove("is-active");
    menuTab.setAttribute("aria-expanded", "false");
  }
  if (wasOpen && restoreFocus && toggle && isMobileLayout()) toggle.focus();
}

function countActiveFilters() {
  const form = document.getElementById("filters");
  if (!form) return 0;
  let count = 0;
  ["min_area", "max_area", "max_price_m2", "min_neighbors"].forEach((name) => {
    const field = form.elements[name];
    if (field && String(field.value || "").trim() !== "") count += 1;
  });
  ["only_no_mpzp", "exclude_soil_1_3", "require_road"].forEach((name) => {
    const field = form.elements[name];
    if (field && field.checked) count += 1;
  });
  return count;
}

function syncFilterCount() {
  const badge = document.getElementById("filters-count");
  if (!badge) return;
  const count = countActiveFilters();
  badge.textContent = String(count);
  badge.hidden = count === 0;
  const openBtn = document.getElementById("filters-open");
  if (openBtn) {
    openBtn.setAttribute("aria-label", count ? `Filtry, aktywne: ${count}` : "Filtry");
  }
}

function openFiltersSheet() {
  document.body.classList.add("filters-sheet-open");
  const backdrop = document.getElementById("filters-backdrop");
  const openBtn = document.getElementById("filters-open");
  const sheet = document.getElementById("filters-sheet");
  if (backdrop) backdrop.hidden = !isMobileLayout();
  if (openBtn) openBtn.setAttribute("aria-expanded", "true");
  if (sheet) {
    sheet.setAttribute("role", isMobileLayout() ? "dialog" : "region");
    if (isMobileLayout()) sheet.setAttribute("aria-modal", "true");
    else sheet.removeAttribute("aria-modal");
    sheet.setAttribute("aria-labelledby", "filters-sheet-title");
  }
  const first = document.querySelector("#filters input");
  if (first) first.focus();
}

function closeFiltersSheet() {
  const wasOpen = document.body.classList.contains("filters-sheet-open");
  document.body.classList.remove("filters-sheet-open");
  const backdrop = document.getElementById("filters-backdrop");
  const openBtn = document.getElementById("filters-open");
  const sheet = document.getElementById("filters-sheet");
  if (backdrop) backdrop.hidden = true;
  if (openBtn) openBtn.setAttribute("aria-expanded", "false");
  if (sheet) {
    sheet.removeAttribute("role");
    sheet.removeAttribute("aria-modal");
    sheet.removeAttribute("aria-labelledby");
  }
  syncFilterCount();
  if (wasOpen && openBtn) openBtn.focus();
}

function setSideMoreOpen(open) {
  document.body.classList.toggle("side-more-open", Boolean(open));
  const toggle = document.getElementById("side-more-toggle");
  if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
}

function bindMobileLayout() {
  document.body.classList.add("mobile-tab-mapa");
  const navToggle = document.getElementById("nav-toggle");
  const backdrop = document.getElementById("nav-backdrop");
  const filtersOpen = document.getElementById("filters-open");
  const filtersClose = document.getElementById("filters-close");
  const filtersApply = document.getElementById("filters-apply");
  const filtersBackdrop = document.getElementById("filters-backdrop");
  const filtersForm = document.getElementById("filters");
  const sideMoreToggle = document.getElementById("side-more-toggle");
  const accountOpen = document.getElementById("account-panel-open");
  if (navToggle) {
    navToggle.addEventListener("click", () => {
      if (document.body.classList.contains("mobile-nav-open")) closeMobileNav(true);
      else openMobileNav();
    });
  }
  if (backdrop) backdrop.addEventListener("click", () => closeMobileNav(true));
  document.querySelectorAll(".mobile-tab").forEach((button) => {
    button.addEventListener("click", () => {
      const tab = button.getAttribute("data-mobile-tab");
      if (tab === "menu") {
        if (document.body.classList.contains("mobile-nav-open")) closeMobileNav(true);
        else openMobileNav();
        return;
      }
      setMobileTab(tab);
    });
  });
  if (filtersOpen) {
    filtersOpen.addEventListener("click", () => {
      if (document.body.classList.contains("filters-sheet-open")) closeFiltersSheet();
      else openFiltersSheet();
    });
  }
  if (filtersClose) filtersClose.addEventListener("click", closeFiltersSheet);
  if (filtersBackdrop) filtersBackdrop.addEventListener("click", closeFiltersSheet);
  if (filtersApply) {
    filtersApply.addEventListener("click", () => {
      loadList();
      closeFiltersSheet();
    });
  }
  if (filtersForm) {
    filtersForm.addEventListener("input", syncFilterCount);
    filtersForm.addEventListener("change", syncFilterCount);
  }
  if (sideMoreToggle) {
    sideMoreToggle.addEventListener("click", () => {
      setSideMoreOpen(!document.body.classList.contains("side-more-open"));
    });
  }
  if (accountOpen) {
    accountOpen.addEventListener("click", () => {
      if (!isMobileLayout()) {
        setDesktopSidebarCollapsed(false);
        setDesktopSideTab("konto");
        return;
      }
      closeMobileNav(false);
      setMobileTab("dzialki");
      setSideMoreOpen(true);
      const subscribe = document.getElementById("subscribe");
      if (subscribe) subscribe.scrollIntoView({ block: "start" });
    });
  }
  document.querySelectorAll("#site-nav .listings-open, #site-nav .auth-link, #site-nav a").forEach((node) => {
    node.addEventListener("click", () => {
      if (node.id === "account-panel-open") return;
      closeMobileNav(false);
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (document.body.classList.contains("filters-sheet-open")) {
      closeFiltersSheet();
      return;
    }
    if (document.body.classList.contains("desktop-menu-open")) {
      closeDesktopMenu(true);
      return;
    }
    if (document.body.classList.contains("mobile-nav-open")) closeMobileNav(true);
  });
  window.addEventListener("resize", () => {
    syncMobileHeaderHeight();
    if (!isMobileLayout()) {
      closeMobileNav(false);
      document.body.classList.remove("mobile-tab-dzialki");
      document.body.classList.add("mobile-tab-mapa");
      syncLayerToggleLabel();
      applyDesktopSidebar();
      if (cardEl && !cardEl.hidden) mountParcelSheet();
      map.resize();
    } else {
      closeDesktopMenu(false);
      document.body.classList.remove("desktop-side-collapsed", "desktop-side-konto", "desktop-menu-open");
      syncLayerToggleLabel();
      if (cardEl && !cardEl.hidden) mountParcelSheet();
      map.resize();
    }
  });
  syncFilterCount();
  syncMobileHeaderHeight();
  if (isMobileLayout()) setMobileTab("mapa");
}

const DESKTOP_SIDEBAR_KEY = "radar-gruntow-desktop-sidebar";
let desktopSideTab = "dzialki";
let desktopSidebarCollapsed = false;

try {
  desktopSidebarCollapsed = localStorage.getItem(DESKTOP_SIDEBAR_KEY) === "collapsed";
} catch (error) {
  desktopSidebarCollapsed = false;
}

function rememberDesktopSidebar() {
  try {
    localStorage.setItem(DESKTOP_SIDEBAR_KEY, desktopSidebarCollapsed ? "collapsed" : "expanded");
  } catch (error) {
    /* localStorage może być niedostępne */
  }
}

function applyDesktopSidebar() {
  const collapsed = !isMobileLayout() && desktopSidebarCollapsed;
  document.body.classList.toggle("desktop-side-collapsed", collapsed);
  document.body.classList.toggle("desktop-side-konto", !isMobileLayout() && desktopSideTab === "konto");
  const collapseBtn = document.getElementById("side-collapse");
  const expandBtn = document.getElementById("side-expand");
  const rail = document.getElementById("side-rail");
  if (collapseBtn) {
    collapseBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
    collapseBtn.setAttribute("aria-label", "Zwiń panel boczny");
  }
  if (expandBtn) {
    expandBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
    expandBtn.setAttribute("aria-label", "Rozwiń panel boczny");
  }
  if (rail) rail.hidden = !collapsed;
  const dzialkiTab = document.getElementById("side-tab-dzialki");
  const kontoTab = document.getElementById("side-tab-konto");
  if (dzialkiTab) dzialkiTab.setAttribute("aria-selected", desktopSideTab === "dzialki" ? "true" : "false");
  if (kontoTab) kontoTab.setAttribute("aria-selected", desktopSideTab === "konto" ? "true" : "false");
}

function setDesktopSidebarCollapsed(collapsed) {
  desktopSidebarCollapsed = Boolean(collapsed);
  rememberDesktopSidebar();
  applyDesktopSidebar();
  resizeMapSoon();
  setTimeout(() => map.resize(), 220);
}

function setDesktopSideTab(tab) {
  desktopSideTab = tab === "konto" ? "konto" : "dzialki";
  applyDesktopSidebar();
}

function openDesktopMenu() {
  if (isMobileLayout()) return;
  document.body.classList.add("desktop-menu-open");
  const panel = document.getElementById("desktop-menu-panel");
  const toggle = document.getElementById("desktop-menu-open");
  if (panel) panel.hidden = false;
  if (toggle) toggle.setAttribute("aria-expanded", "true");
  const first = panel && panel.querySelector("button, a");
  if (first) first.focus();
}

function closeDesktopMenu(restoreFocus) {
  const wasOpen = document.body.classList.contains("desktop-menu-open");
  document.body.classList.remove("desktop-menu-open");
  const panel = document.getElementById("desktop-menu-panel");
  const toggle = document.getElementById("desktop-menu-open");
  if (panel) panel.hidden = true;
  if (toggle) toggle.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus && toggle && !isMobileLayout()) toggle.focus();
}

function bindDesktopLayout() {
  const collapseBtn = document.getElementById("side-collapse");
  const expandBtn = document.getElementById("side-expand");
  const menuToggle = document.getElementById("desktop-menu-open");
  const menuPanel = document.getElementById("desktop-menu-panel");
  if (collapseBtn) collapseBtn.addEventListener("click", () => setDesktopSidebarCollapsed(true));
  if (expandBtn) expandBtn.addEventListener("click", () => setDesktopSidebarCollapsed(false));
  document.querySelectorAll(".side-tab").forEach((button) => {
    button.addEventListener("click", () => {
      setDesktopSideTab(button.id === "side-tab-konto" ? "konto" : "dzialki");
    });
  });
  document.querySelectorAll(".side-rail-btn").forEach((button) => {
    button.addEventListener("click", () => {
      setDesktopSidebarCollapsed(false);
      setDesktopSideTab(button.getAttribute("data-side-tab"));
    });
  });
  if (menuToggle) {
    menuToggle.addEventListener("click", (event) => {
      event.stopPropagation();
      if (document.body.classList.contains("desktop-menu-open")) closeDesktopMenu(true);
      else openDesktopMenu();
    });
  }
  if (menuPanel) {
    menuPanel.querySelectorAll("[data-proxy]").forEach((item) => {
      item.addEventListener("click", () => {
        const target = document.getElementById(item.getAttribute("data-proxy"));
        closeDesktopMenu(false);
        if (target) target.click();
      });
    });
    menuPanel.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => closeDesktopMenu(false));
    });
  }
  document.addEventListener("click", (event) => {
    if (!document.body.classList.contains("desktop-menu-open")) return;
    const menu = document.querySelector(".desktop-menu");
    if (menu && menu.contains(event.target)) return;
    closeDesktopMenu(false);
  });
  applyDesktopSidebar();
}

bindMobileLayout();
bindDesktopLayout();

function optionalNumber(value) {
  const text = String(value || "").trim().replace(",", ".");
  if (!text) return null;
  const number = Number(text);
  return Number.isFinite(number) ? number : null;
}

async function loadRegions() {
  if (regionsPayload) {
    fillRegionPickers();
    return regionsPayload;
  }
  try {
    const response = await fetch("/api/regions");
    regionsPayload = await readApiJson(response, "Nie udało się odczytać listy powiatów i gmin.");
  } catch {
    regionsPayload = { powiaty: [] };
  }
  fillRegionPickers();
  return regionsPayload;
}

function fillRegionPickers() {
  const powiaty = (regionsPayload && regionsPayload.powiaty) || [];
  fillPowiatSelect(document.getElementById("subscribe-powiat"), "całe województwo mazowieckie", powiaty);
  fillPowiatSelect(document.getElementById("market-powiat"), "wybierz powiat", powiaty);
  fillPowiatSelect(document.getElementById("market-filter-powiat"), "wszystkie", powiaty);
  fillPowiatSelect(document.getElementById("plan-watch-powiat"), "wybierz powiat", powiaty);
  fillPowiatSelect(document.getElementById("plan-filter-county"), "wszystkie", powiaty);
  fillNamedGminaSelect("subscribe-gmina", "subscribe-powiat", "subscribe-gmina-search", "wszystkie gminy powiatu");
  fillNamedGminaSelect("market-gmina", "market-powiat", "market-gmina-search", "cały powiat");
  fillNamedGminaSelect("market-filter-gmina", "market-filter-powiat", "market-filter-gmina-search", "wszystkie");
  syncSubscribeArea();
}

function fillPowiatSelect(select, emptyLabel, powiaty) {
  if (!select) return;
  const previous = select.value;
  const options = powiaty
    .map((item) => `<option value="${escapeAttr(item.name)}">${escapeHtml(item.label || item.name)}</option>`)
    .join("");
  select.innerHTML = `<option value="">${escapeHtml(emptyLabel)}</option>${options}`;
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
}

function fillNamedGminaSelect(selectId, powiatId, searchId, emptyLabel) {
  const select = document.getElementById(selectId);
  if (!select) return;
  const powiat = (document.getElementById(powiatId) || {}).value || "";
  const search = ((document.getElementById(searchId) || {}).value || "").trim().toLowerCase();
  const previous = select.value;
  const gminy = [];
  for (const item of (regionsPayload && regionsPayload.powiaty) || []) {
    if (powiat && item.name !== powiat) continue;
    for (const gmina of item.gminy || []) gminy.push(gmina);
  }
  const options = gminy
    .filter((item) => !search || `${item.name} ${item.label || ""}`.toLowerCase().includes(search))
    .map((item) => `<option value="${escapeAttr(item.name)}">${escapeHtml(item.label || item.name)}</option>`)
    .join("");
  select.innerHTML = `<option value="">${escapeHtml(emptyLabel)}</option>${options}`;
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
}

function syncSubscribeArea() {
  const hidden = document.getElementById("subscribe-area");
  if (!hidden) return;
  const gmina = (document.getElementById("subscribe-gmina") || {}).value || "";
  const powiat = (document.getElementById("subscribe-powiat") || {}).value || "";
  hidden.value = gmina || (powiat ? `powiat ${powiat}` : "");
}

function bindRegionPickers() {
  const pairs = [
    ["subscribe-powiat", "subscribe-gmina-search", fillRegionPickers],
    ["subscribe-gmina", null, syncSubscribeArea],
    ["market-powiat", "market-gmina-search", fillRegionPickers],
    ["market-filter-powiat", "market-filter-gmina-search", fillRegionPickers],
    ["plan-watch-powiat", "plan-watch-gmina-search", fillGminaSelects],
    ["plan-filter-county", "plan-filter-gmina-search", fillGminaSelects],
  ];
  pairs.forEach(([selectId, searchId, handler]) => {
    const select = document.getElementById(selectId);
    if (select) select.addEventListener("change", handler);
    const search = searchId ? document.getElementById(searchId) : null;
    if (search) search.addEventListener("input", handler);
  });
  const addBtn = document.getElementById("market-area-add");
  if (addBtn) {
    addBtn.addEventListener("click", () => {
      const field = document.getElementById("market-areas");
      if (!field) return;
      const gmina = (document.getElementById("market-gmina") || {}).value || "";
      const powiat = (document.getElementById("market-powiat") || {}).value || "";
      const label = gmina || (powiat ? `powiat ${powiat}` : "");
      if (!label) return;
      const current = String(field.value || "")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean);
      if (!current.some((item) => item.toLowerCase() === label.toLowerCase())) current.push(label);
      field.value = current.join(", ");
    });
  }
}

bindRegionPickers();

function detailText(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item.msg || item.detail || JSON.stringify(item)).join(" ");
  }
  return String(detail);
}

loadPlansCatalog();
loadBillingConfig();
if (new URLSearchParams(window.location.search).get("cennik") === "1") {
  openPlansModal();
}
