const els = {
  refresh: document.querySelector("#refresh"),
  marketTitle: document.querySelector("#marketTitle"),
  mode: document.querySelector("#mode"),
  btcSpot: document.querySelector("#btcSpot"),
  generated: document.querySelector("#generated"),
  recommendations: {
    15: {
      root: document.querySelector("#recommendation15"),
      action: document.querySelector("#recommendationAction15"),
      detail: document.querySelector("#recommendationDetail15"),
    },
    60: {
      root: document.querySelector("#recommendation60"),
      action: document.querySelector("#recommendationAction60"),
      detail: document.querySelector("#recommendationDetail60"),
    },
  },
  modelOutput: {
    15: {
      call: document.querySelector("#modelOutput15Call"),
      event: document.querySelector("#modelOutput15Event"),
      updated: document.querySelector("#modelOutput15Updated"),
      buy: document.querySelector("#modelOutput15Buy"),
      change: document.querySelector("#modelOutput15Change"),
      close: document.querySelector("#modelOutput15Close"),
      plan: document.querySelector("#modelOutput15Plan"),
    },
    60: {
      call: document.querySelector("#modelOutput60Call"),
      event: document.querySelector("#modelOutput60Event"),
      updated: document.querySelector("#modelOutput60Updated"),
      buy: document.querySelector("#modelOutput60Buy"),
      change: document.querySelector("#modelOutput60Change"),
      close: document.querySelector("#modelOutput60Close"),
      plan: document.querySelector("#modelOutput60Plan"),
    },
  },
  databaseButton: document.querySelector("#databaseButton"),
  databasePanel: document.querySelector("#databasePanel"),
  databaseUpdated: document.querySelector("#databaseUpdated"),
  databasePath: document.querySelector("#databasePath"),
  databaseSize: document.querySelector("#databaseSize"),
  databaseRetention: document.querySelector("#databaseRetention"),
  databaseRows: document.querySelector("#databaseRows"),
  databaseTableRows: document.querySelector("#databaseTableRows"),
  performanceUpdated: document.querySelector("#performanceUpdated"),
  perfResolved: document.querySelector("#perfResolved"),
  perfHitRate: document.querySelector("#perfHitRate"),
  perfHitRateScope: document.querySelector("#perfHitRateScope"),
  perfBrier: document.querySelector("#perfBrier"),
  perfPending: document.querySelector("#perfPending"),
  dashboardModeTitle: document.querySelector("#dashboardModeTitle"),
  dashboardModeSubtitle: document.querySelector("#dashboardModeSubtitle"),
  dashboardModeBadge: document.querySelector("#dashboardModeBadge"),
  horizonHitMetrics: document.querySelector(".horizon-hit-metrics"),
  horizonMetric15: document.querySelector("#horizonMetric15"),
  horizonMetric60: document.querySelector("#horizonMetric60"),
  perf15HitRate: document.querySelector("#perf15HitRate"),
  perf15Meta: document.querySelector("#perf15Meta"),
  perf60HitRate: document.querySelector("#perf60HitRate"),
  perf60Meta: document.querySelector("#perf60Meta"),
  perf15: document.querySelector("#perf15"),
  perf60: document.querySelector("#perf60"),
  perfVolQuiet: document.querySelector("#perfVolQuiet"),
  perfVolNormal: document.querySelector("#perfVolNormal"),
  perfVolHigh: document.querySelector("#perfVolHigh"),
  perfBets: document.querySelector("#perfBets"),
  perfWorker: document.querySelector("#perfWorker"),
  paperPnl: document.querySelector("#paperPnl"),
  paperPnlMeta: document.querySelector("#paperPnlMeta"),
  paperPositivePnl: document.querySelector("#paperPositivePnl"),
  paperPositiveMeta: document.querySelector("#paperPositiveMeta"),
  paperTrustedPnl: document.querySelector("#paperTrustedPnl"),
  paperTrustedMeta: document.querySelector("#paperTrustedMeta"),
  paperLedgerPnl: document.querySelector("#paperLedgerPnl"),
  paperLedgerMeta: document.querySelector("#paperLedgerMeta"),
  paperSkippedPnl: document.querySelector("#paperSkippedPnl"),
  paperSkippedMeta: document.querySelector("#paperSkippedMeta"),
  performanceRows: document.querySelector("#performanceRows"),
  dashboardHorizon: document.querySelector("#dashboardHorizon"),
  dashboardVolatility: document.querySelector("#dashboardVolatility"),
  dashboardStatus: document.querySelector("#dashboardStatus"),
  dashboardCall: document.querySelector("#dashboardCall"),
  dashboardDateFrom: document.querySelector("#dashboardDateFrom"),
  dashboardDateTo: document.querySelector("#dashboardDateTo"),
  dashboardTimeFrom: document.querySelector("#dashboardTimeFrom"),
  dashboardTimeTo: document.querySelector("#dashboardTimeTo"),
  dashboardSearch: document.querySelector("#dashboardSearch"),
  dashboardFilterCount: document.querySelector("#dashboardFilterCount"),
  dashboardPrevPage: document.querySelector("#dashboardPrevPage"),
  dashboardNextPage: document.querySelector("#dashboardNextPage"),
  dashboardPageInfo: document.querySelector("#dashboardPageInfo"),
  askForm: document.querySelector("#askForm"),
  askInput: document.querySelector("#askInput"),
  askSubmit: document.querySelector("#askSubmit"),
  askQuestion: document.querySelector("#askQuestion"),
  askUpdated: document.querySelector("#askUpdated"),
  askAnswer: document.querySelector("#askAnswer"),
  askRecommendations: document.querySelector("#askRecommendations"),
  askScope: document.querySelector("#askScope"),
  askMeta: document.querySelector("#askMeta"),
  askRowsCount: document.querySelector("#askRowsCount"),
  askResolved: document.querySelector("#askResolved"),
  askHitRate: document.querySelector("#askHitRate"),
  askBetHitRate: document.querySelector("#askBetHitRate"),
  askRows: document.querySelector("#askRows"),
  ladder60Summary: document.querySelector("#ladder60Summary"),
  ladder60Rows: document.querySelector("#ladder60Rows"),
  ticker: document.querySelector("#ticker"),
  chart: document.querySelector("#chart"),
  readout: document.querySelector("#readout"),
  warning: document.querySelector("#warning"),
  cards: {
    15: {
      direction: document.querySelector("#direction15"),
      yes: document.querySelector("#yes15"),
      no: document.querySelector("#no15"),
      meter: document.querySelector("#meter15"),
      stats: document.querySelector("#stats15"),
      contract: document.querySelector("#contract15"),
      strike: document.querySelector("#strike15"),
      close: document.querySelector("#close15"),
      bet: document.querySelector("#bet15"),
      plan: document.querySelector("#plan15"),
    },
    60: {
      direction: document.querySelector("#direction60"),
      yes: document.querySelector("#yes60"),
      no: document.querySelector("#no60"),
      meter: document.querySelector("#meter60"),
      stats: document.querySelector("#stats60"),
      contract: document.querySelector("#contract60"),
      strike: document.querySelector("#strike60"),
      close: document.querySelector("#close60"),
      bet: document.querySelector("#bet60"),
      plan: document.querySelector("#plan60"),
    },
  },
};
const page = document.body.dataset.page || "prediction";

const fmtPct = new Intl.NumberFormat("en-US", {
  style: "percent",
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const fmtMove = new Intl.NumberFormat("en-US", {
  signDisplay: "always",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const fmtUsd = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 0,
});
const fmtTime = new Intl.DateTimeFormat(undefined, {
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
});
const fmtDateTime = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
});

let latestPayload = null;
let latestSpot = null;
let predictionInFlight = false;
let spotInFlight = false;
let performanceInFlight = false;
let askInFlight = false;
let performanceRowsAll = [];
let dashboardPage = 1;
let dashboardRefreshTimer = null;
let dashboardStatusTimer = null;
let dashboardLastRefreshAt = null;
let dashboardNextRefreshAt = null;
let dashboardRefreshError = "";
let latestPerformancePayload = null;
const MODEL_REFRESH_MS = 30_000;
const SPOT_REFRESH_MS = 1_000;
const PERFORMANCE_REFRESH_MS = 15_000;
const PERFORMANCE_RETRY_MS = 5_000;
const PERFORMANCE_FETCH_TIMEOUT_MS = 12_000;
const DASHBOARD_PAGE_SIZE = 100;

els.refresh?.addEventListener("click", () => {
  if (page === "dashboard") {
    refreshPerformance(true).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
    if (els.databasePanel && !els.databasePanel.hidden) refreshDatabase();
  }
  else if (page === "ask") runAskQuery();
  else refresh(true);
});
els.askForm?.addEventListener("submit", (event) => {
  event.preventDefault();
  runAskQuery();
});
document.querySelectorAll("[data-ask-query]").forEach((button) => {
  button.addEventListener("click", () => {
    if (els.askInput) els.askInput.value = button.dataset.askQuery || "";
    runAskQuery();
  });
});
els.databaseButton?.addEventListener("click", () => {
  if (!els.databasePanel) return;
  els.databasePanel.hidden = !els.databasePanel.hidden;
  els.databaseButton.innerHTML = els.databasePanel.hidden
    ? `<i class="ti ti-database"></i> Database`
    : `<i class="ti ti-database"></i> Hide database`;
  if (!els.databasePanel.hidden) refreshDatabase();
});
[els.dashboardHorizon, els.dashboardVolatility, els.dashboardStatus, els.dashboardCall, els.dashboardDateFrom, els.dashboardDateTo, els.dashboardTimeFrom, els.dashboardTimeTo, els.dashboardSearch].forEach((control) => {
  const handleDashboardFilterChange = () => {
    dashboardPage = 1;
    refreshPerformance(false).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
  };
  control?.addEventListener("input", handleDashboardFilterChange);
  control?.addEventListener("change", handleDashboardFilterChange);
});
els.dashboardPrevPage?.addEventListener("click", () => {
  dashboardPage = Math.max(1, dashboardPage - 1);
  refreshPerformance(false).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
});
els.dashboardNextPage?.addEventListener("click", () => {
  dashboardPage += 1;
  refreshPerformance(false).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
});
if (els.chart) window.addEventListener("resize", drawChart);
if (page === "dashboard") {
  startDashboardAutoRefresh();
} else if (page === "ask") {
  runAskQuery();
} else {
  refresh(false);
  refreshSpot();
  setInterval(() => refresh(false), MODEL_REFRESH_MS);
  setInterval(refreshSpot, SPOT_REFRESH_MS);
}

async function refresh(force = false) {
  if (predictionInFlight) return;
  predictionInFlight = true;
  try {
    setLoading(true);
    els.refresh.disabled = true;
    const response = await fetch(`/api/predict?force=${force ? "1" : "0"}&t=${Date.now()}`, { cache: "no-store" });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || response.statusText);
    latestPayload = payload;
    render(payload);
    if (page === "dashboard") refreshPerformance();
  } catch (error) {
    els.marketTitle.textContent = "Kalshi data unavailable";
    els.readout.innerHTML = `<li>${escapeHtml(error.message)}</li>`;
    els.warning.textContent = "Check the backend logs, Kalshi API availability, or set KALSHI_MARKET_TICKER to a specific BTC market.";
  } finally {
    setLoading(false);
    els.refresh.disabled = false;
    predictionInFlight = false;
  }
}

async function refreshPerformance(refreshRemote = false) {
  if (performanceInFlight) return;
  performanceInFlight = true;
  updateDashboardRefreshLabel();
  let timeoutId = null;
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  try {
    const params = new URLSearchParams({
      refresh: refreshRemote ? "1" : "0",
      page: String(dashboardPage),
      pageSize: String(DASHBOARD_PAGE_SIZE),
      horizon: normalizedDashboardHorizon(),
      volatility: els.dashboardVolatility?.value || "all",
      status: els.dashboardStatus?.value || "all",
      call: els.dashboardCall?.value || "all",
      search: els.dashboardSearch?.value || "",
      t: String(Date.now()),
    });
    const timeFilters = dashboardTimeFilters();
    Object.entries(timeFilters).forEach(([key, value]) => {
      if (value !== "") params.set(key, String(value));
    });
    timeoutId = controller
      ? setTimeout(() => controller.abort(), refreshRemote ? 25_000 : PERFORMANCE_FETCH_TIMEOUT_MS)
      : null;
    const response = await fetch(`/api/performance?${params.toString()}`, {
      cache: "no-store",
      signal: controller?.signal,
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || response.statusText);
    latestPerformancePayload = payload;
    dashboardLastRefreshAt = Date.now();
    dashboardNextRefreshAt = dashboardLastRefreshAt + PERFORMANCE_REFRESH_MS;
    dashboardRefreshError = "";
    renderPerformance(payload);
  } catch (error) {
    dashboardRefreshError = error?.name === "AbortError"
      ? "last refresh timed out; retrying"
      : `last refresh failed: ${error.message}`;
    dashboardNextRefreshAt = Date.now() + PERFORMANCE_RETRY_MS;
    if (els.performanceRows && !performanceRowsAll.length) {
      els.performanceRows.innerHTML = `<tr><td colspan="10">${escapeHtml(dashboardRefreshError)}</td></tr>`;
    }
  } finally {
    if (timeoutId) clearTimeout(timeoutId);
    performanceInFlight = false;
    updateDashboardRefreshLabel();
  }
}

function startDashboardAutoRefresh() {
  refreshPerformance(false).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
  dashboardStatusTimer = setInterval(updateDashboardRefreshLabel, 1_000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      refreshPerformance(false).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
    }
  });
  window.addEventListener("focus", () => {
    refreshPerformance(false).finally(() => scheduleDashboardRefresh(PERFORMANCE_REFRESH_MS));
  });
}

function scheduleDashboardRefresh(delayMs = PERFORMANCE_REFRESH_MS) {
  if (page !== "dashboard") return;
  if (dashboardRefreshTimer) clearTimeout(dashboardRefreshTimer);
  const delay = Math.max(1_000, Number(delayMs || PERFORMANCE_REFRESH_MS));
  dashboardNextRefreshAt = Date.now() + delay;
  updateDashboardRefreshLabel();
  dashboardRefreshTimer = setTimeout(() => {
    refreshPerformance(false).finally(() => {
      scheduleDashboardRefresh(dashboardRefreshError ? PERFORMANCE_RETRY_MS : PERFORMANCE_REFRESH_MS);
    });
  }, delay);
}

function updateDashboardRefreshLabel() {
  if (!els.performanceUpdated) return;
  const payloadUpdated = latestPerformancePayload?.updatedAt
    ? fmtTime.format(new Date(latestPerformancePayload.updatedAt * 1000))
    : "--";
  const refreshed = dashboardLastRefreshAt ? fmtTime.format(new Date(dashboardLastRefreshAt)) : "--";
  const nextSeconds = dashboardNextRefreshAt
    ? Math.max(0, Math.ceil((dashboardNextRefreshAt - Date.now()) / 1000))
    : null;
  const autoText = performanceInFlight
    ? "refreshing now"
    : nextSeconds == null ? "auto refresh on" : `auto in ${nextSeconds}s`;
  const errorText = dashboardRefreshError ? ` · ${dashboardRefreshError}` : "";
  els.performanceUpdated.textContent = `Data ${payloadUpdated} · refreshed ${refreshed} · ${autoText}${errorText}`;
}

async function refreshDatabase() {
  try {
    if (els.databaseTableRows) els.databaseTableRows.innerHTML = `<tr><td colspan="4">Loading database stats...</td></tr>`;
    const response = await fetch(`/api/database?t=${Date.now()}`, { cache: "no-store" });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || response.statusText);
    renderDatabase(payload);
  } catch (error) {
    if (els.databaseTableRows) els.databaseTableRows.innerHTML = `<tr><td colspan="4">${escapeHtml(error.message)}</td></tr>`;
  }
}

async function runAskQuery() {
  if (askInFlight) return;
  const query = (els.askInput?.value || "").trim();
  askInFlight = true;
  try {
    if (els.askSubmit) els.askSubmit.disabled = true;
    if (els.refresh) els.refresh.disabled = true;
    if (els.askAnswer) els.askAnswer.textContent = "Checking current model and recent outcomes...";
    const response = await fetch(`/api/ask?q=${encodeURIComponent(query)}&t=${Date.now()}`, { cache: "no-store" });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || response.statusText);
    renderAsk(payload);
  } catch (error) {
    if (els.askAnswer) els.askAnswer.textContent = error.message;
    if (els.askRows) els.askRows.innerHTML = `<tr><td colspan="6">${escapeHtml(error.message)}</td></tr>`;
  } finally {
    if (els.askSubmit) els.askSubmit.disabled = false;
    if (els.refresh) els.refresh.disabled = false;
    askInFlight = false;
  }
}

async function refreshSpot() {
  if (spotInFlight) return;
  spotInFlight = true;
  try {
    const response = await fetch(`/api/spot?t=${Date.now()}`, { cache: "no-store" });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || response.statusText);
    renderSpot(payload);
  } catch (error) {
    if (!latestPayload) {
      els.btcSpot.textContent = "Live price unavailable";
      els.warning.textContent = error.message;
    }
  } finally {
    spotInFlight = false;
  }
}

function renderAsk(payload) {
  const intent = payload.intent || {};
  const stats = payload.stats || {};
  const rows = payload.rows || [];
  if (els.askQuestion) els.askQuestion.textContent = payload.query || "--";
  if (els.askUpdated) els.askUpdated.textContent = payload.generatedAt ? fmtTime.format(new Date(payload.generatedAt * 1000)) : "--";
  if (els.askAnswer) els.askAnswer.textContent = payload.answer || "No answer was generated.";
  if (els.askScope) {
    els.askScope.textContent = [
      intent.windowLabel || "--",
      intent.horizonMinutes ? `${intent.horizonMinutes} minute` : "all horizons",
    ].join(" · ");
  }
  if (els.askMeta) {
    els.askMeta.textContent = payload.predictionGeneratedAt
      ? `Prediction ${fmtTime.format(new Date(payload.predictionGeneratedAt * 1000))}`
      : "Performance only";
  }
  if (els.askRowsCount) els.askRowsCount.textContent = `${stats.total ?? 0}`;
  if (els.askResolved) els.askResolved.textContent = `${stats.resolved ?? 0}`;
  if (els.askHitRate) els.askHitRate.textContent = stats.hitRatePct || "--";
  if (els.askBetHitRate) els.askBetHitRate.textContent = stats.betHitRatePct || "--";
  renderAskRecommendations(payload.recommendations || []);
  if (!els.askRows) return;
  els.askRows.innerHTML = rows.length
    ? rows.map(renderAskRow).join("")
    : `<tr><td colspan="6">No rows matched this query window.</td></tr>`;
}

function renderAskRecommendations(recommendations) {
  if (!els.askRecommendations) return;
  if (!recommendations.length) {
    els.askRecommendations.innerHTML = "";
    return;
  }
  els.askRecommendations.innerHTML = recommendations.map((item) => `
    <article class="ask-card ${item.action === "BET" ? (item.side === "YES" ? "long" : "short") : "wait"}">
      <div>
        <span>${escapeHtml(item.horizonLabel || "--")} decision</span>
        <strong>${escapeHtml(tradeDecisionLabel(item.decisionLabel, item.action, item.side))}</strong>
      </div>
      <p>${escapeHtml(`${item.firstCall || "--"} · latest ${item.latestCall || "--"} · ${item.strikeLabel || "strike unavailable"}`)}</p>
      <p>${escapeHtml(item.plan || item.reason || "No plan available.")}</p>
    </article>
  `).join("");
}

function renderAskRow(row) {
  const generated = row.generatedAt ? fmtTime.format(new Date(row.generatedAt * 1000)) : "--";
  const close = row.closeTime ? fmtTime.format(new Date(row.closeTime)) : "--";
  const call = `${row.predictedSide || "--"} · YES ${formatMaybePct(row.yesProbability)} / NO ${formatMaybePct(row.noProbability)}`;
  const action = tradeDecisionLabel(row.betDecisionLabel, row.betAction, row.betSide);
  const edge = typeof row.betEdge === "number" ? ` · fee edge ${fmtSignedPercent(row.betEdge)}` : "";
  const result = row.eventResultLabel || (row.correct == null ? "Pending" : row.correct ? "Correct" : "Miss");
  const resultClass = row.correct == null ? "pending" : row.correct ? "correct" : "miss";
  return `
    <tr>
      <td>${escapeHtml(generated)}<small>closes ${escapeHtml(close)}</small></td>
      <td>${escapeHtml(`${row.horizonMinutes || "--"}m`)}</td>
      <td>${escapeHtml(row.strikeLabel || "--")}<small>${escapeHtml(row.ticker || row.eventTicker || "")}</small></td>
      <td>${escapeHtml(call)}</td>
      <td>${escapeHtml(action)}${escapeHtml(edge)}</td>
      <td><span class="${resultClass}">${escapeHtml(result)}</span></td>
    </tr>
  `;
}

function setLoading(isLoading) {
  els.refresh.textContent = isLoading ? "Refreshing..." : "Refresh";
  if (!isLoading) return;
  if (!latestPayload) {
    els.marketTitle.textContent = "Fetching Kalshi BTC markets...";
    els.btcSpot.textContent = "Fetching spot...";
    els.mode.textContent = "Loading model";
    els.generated.textContent = "--";
    renderRecommendation({
      action: "Loading",
      detail: "Building the first official 15m call. New events may sample for about a minute before locking.",
      className: "wait",
    }, 15);
    renderRecommendation({
      action: "Loading",
      detail: "Scanning the 60m strike ladder for executable fee-adjusted value.",
      className: "wait",
    }, 60);
    els.warning.textContent = "Live request in progress...";
  } else {
    els.warning.textContent = "Refreshing live Kalshi and BTC data...";
  }
}

function render(payload) {
  latestSpot = payload.btcPrice || latestSpot;
  els.marketTitle.textContent = payload.market.title || payload.market.ticker;
  els.mode.textContent = payload.mode.replaceAll("-", " ");
  updateSpotDisplay(payload.btcPrice, payload.generatedAt);
  els.generated.textContent = fmtTime.format(new Date(payload.generatedAt * 1000));
  els.ticker.textContent = payload.market.ticker;
  els.warning.textContent = payload.warning;
  const recs = payload.recommendationsByHorizon || {};
  renderRecommendation(recs["15"] || payload.recommendation, 15);
  renderRecommendation(recs["60"] || payload.recommendation, 60);

  for (const forecast of payload.forecasts) {
    renderForecast(forecast);
    renderModelOutput(forecast);
  }

  renderReadout(payload, payload.generatedAt);

  drawChart();
}

function renderSpot(payload) {
  latestSpot = payload.btcPrice || latestSpot;
  updateSpotDisplay(payload.btcPrice, payload.generatedAt);
  const recs = payload.recommendationsByHorizon || {};
  renderRecommendation(recs["15"] || payload.recommendation, 15);
  renderRecommendation(recs["60"] || payload.recommendation, 60);
  if (payload.liveForecasts?.length) renderLiveForecastUpdates(payload.liveForecasts);
  if (latestPayload) latestPayload = { ...latestPayload, btcPrice: payload.btcPrice };
  if (latestPayload) renderReadout(latestPayload, payload.generatedAt, payload.cache);
}

function renderLiveForecastUpdates(forecasts) {
  for (const forecast of forecasts) {
    const horizon = Number(forecast.horizonMinutes || 0);
    const target = els.modelOutput[horizon];
    const outcome = forecast.eventOutcome || {
      yesProbability: forecast.yesProbability,
      noProbability: forecast.noProbability,
      predictedSide: forecast.yesProbability >= forecast.noProbability ? "YES" : "NO",
    };
    const bet = forecast.betSignal || {};
    if (target?.updated) {
      target.updated.textContent = `Live diagnostic: ${eventCallText(outcome)}`;
      target.updated.className = outcome.predictedSide === "NO" ? "down" : "up";
    }
    if (horizon === 60) {
      renderStrikeLadder(forecast);
    }
  }
}

function updateSpotDisplay(spot, generatedAt) {
  if (!spot?.usd) {
    els.btcSpot.textContent = "Unavailable";
    return;
  }
  const tickTime = generatedAt ? fmtTime.format(new Date(generatedAt * 1000)) : "--";
  els.btcSpot.textContent = `${fmtUsd.format(spot.usd)} (${spot.source}, ${tickTime})`;
}

function renderReadout(payload, liveGeneratedAt, liveCache = payload.cache) {
  if (!els.readout) return;
  const inputs = payload.modelInputs || {};
  const learning = payload.learning || {};
  const pastData = payload.pastData || {};
  const priceAction = payload.priceAction || {};
  const btcIndicators = payload.btcIndicators || {};
  const micro = payload.microstructure || {};
  const tradeFlow = micro.tradeFlow || inputs.tradeFlow || {};
  const volumeSpike = micro.volumeSpike || inputs.volumeSpike || {};
  const anomaly = payload.anomalyGuard || inputs.anomalyGuard || {};
  const hourRate = payload.sessionHourRate || inputs.sessionHourRate || {};
  const h15Action = priceAction.horizons?.["15"] || {};
  const h60Action = priceAction.horizons?.["60"] || {};
  const background = payload.background || {};
  const lastOutcome = background.lastOutcomeSyncAt ? fmtTime.format(new Date(background.lastOutcomeSyncAt * 1000)) : "--";
  els.readout.innerHTML = [
    `Decision horizon: ${payload.decisionHorizonMinutes || 15}m earning target; 60m remains visible context.`,
    `Kalshi contracts scanned: ${(inputs.kalshiContractsScanned || 0).toLocaleString()}.`,
    `Historical Kalshi outcomes cached: ${(pastData.storedSamples || pastData.totalSamples || inputs.resolvedBtcOutcomeSamples || 0).toLocaleString()}.`,
    `Local BTC ticks used for price action: ${(priceAction.samples || inputs.priceActionSamples || 0).toLocaleString()}.`,
    `15m price-action move: ${formatSignedMaybePct(h15Action.expectedReturn)} with event sigma ${formatMaybePct(h15Action.sigma)}.`,
    `60m reference move: ${formatSignedMaybePct(h60Action.expectedReturn)} with event sigma ${formatMaybePct(h60Action.sigma)}.`,
    `Binance 1m indicators: ${btcIndicators.available ? `${btcIndicators.samples || 0} candles, RSI ${formatMaybeNumber(btcIndicators.rsi14)}, MACD hist ${formatMaybeNumber(btcIndicators.macdHist)}, 1m ${formatSignedMaybePct(btcIndicators.return1m)}, 5m ${formatSignedMaybePct(btcIndicators.return5m)}` : btcIndicators.reason || "not available"}.`,
    `Resolved BTC outcomes used for prior: ${(pastData.totalSamples || inputs.resolvedBtcOutcomeSamples || 0).toLocaleString()}.`,
    `Avg daily volume: ${fmtUsd.format(inputs.avgDailyVolume || 0)}.`,
    `Market resolution rate: ${(inputs.marketResolutionRate || 0).toFixed(1)}%.`,
    `Implied volatility index: ${(inputs.impliedVolatilityIndex || 0).toFixed(2)}.`,
    `30d YES bias: ${inputs.thirtyDayYesBias || "neutral"}.`,
    `Last Kalshi model sync: ${payload.generatedAt ? fmtTime.format(new Date(payload.generatedAt * 1000)) : "--"}.`,
    `Live BTC tick: ${liveGeneratedAt ? fmtTime.format(new Date(liveGeneratedAt * 1000)) : "--"}.`,
    `BTC price refresh: every ${Math.round(SPOT_REFRESH_MS / 1000)} second.`,
    `Model refresh: every ${Math.round(MODEL_REFRESH_MS / 1000)} seconds.`,
    `ML learning: ${learning.trainedSamples || 0} resolved outcomes, ${learning.pendingSamples || 0} waiting.`,
    `ML calibration: ${learning.brierScore == null ? learning.status || "collecting outcomes" : `Brier ${learning.brierScore}`}.`,
    `Microstructure: trade flow ${tradeFlow.label || "neutral"} (${formatMaybeNumber(tradeFlow.imbalance)}), VWAP ${formatSignedMaybePct((micro.vwapDeviationPct ?? inputs.vwapDeviationPct) == null ? null : (micro.vwapDeviationPct ?? inputs.vwapDeviationPct) / 100)}, Bollinger %B ${formatMaybeNumber(micro.bollingerB ?? inputs.bollingerB)}, volume ${volumeSpike.label || "normal"} x${formatMaybeNumber(volumeSpike.multiplier)}.`,
    `Session-hour prior: YES ${formatMaybePct(hourRate.yesRate)} from ${hourRate.nSamples || 0} resolved events (${hourRate.reliable ? "reliable" : "collecting"}).`,
    `Anomaly guard: ${anomaly.detected ? "active, confidence suppressed" : "clear"}${typeof anomaly.movePct === "number" ? `, 30s move ${fmtPct.format(anomaly.movePct)}` : ""}.`,
    `Background collector: ${background.enabled ? `${background.running ? "running" : "stopped"}, outcome sync ${lastOutcome}` : "disabled"}.`,
    `Spot cache status: ${liveCache || "--"}.`,
  ].map((line) => `<li>${escapeHtml(line)}</li>`).join("");
}

function renderForecast(forecast) {
  const box = els.cards[forecast.horizonMinutes];
  if (!box) return;
  const outcome = forecast.eventOutcome || {
    yesProbability: forecast.yesProbability,
    noProbability: forecast.noProbability,
    predictedSide: forecast.yesProbability >= forecast.noProbability ? "YES" : "NO",
    confidence: "low",
    trainedSamples: 0,
  };
  const firstCallPending = isFirstCallPending(forecast);
  box.direction.textContent = firstCallPending ? firstCallPendingLabel(forecast) : eventCallText(outcome);
  box.direction.className = firstCallPending ? "wait" : outcome.predictedSide === "NO" ? "down" : "up";
  box.yes.textContent = fmtPct.format(outcome.yesProbability);
  box.yes.className = "yes";
  box.no.textContent = fmtPct.format(outcome.noProbability);
  box.no.className = "no";
  const dominant = Math.max(outcome.yesProbability, outcome.noProbability);
  box.meter.style.width = `${Math.round(dominant * 100)}%`;
  box.meter.style.background = outcome.yesProbability >= outcome.noProbability ? "var(--green)" : "var(--red)";
  const signal = outcome.yesProbability >= 0.6 ? "Go long" : outcome.yesProbability <= 0.4 ? "Go short" : "Wait";
  const current = forecast.currentPrice || latestSpot?.usd || latestPayload?.btcPrice?.usd;
  const drift = typeof forecast.priceDriftFromModel === "number" ? ` Live drift ${fmtMove.format(forecast.priceDriftFromModel * 100)}%.` : "";
  const raw = typeof forecast.rawYesProbability === "number" ? ` Raw model YES ${fmtPct.format(forecast.rawYesProbability)}.` : "";
  const lock = forecast.predictionLock || {};
  const pendingLock = forecast.firstPredictionLock || {};
  const lockText = firstCallPending
    ? ` ${firstCallPendingDetail(forecast)}`
    : lock.lockedAt ? ` Single event call locked at ${fmtTime.format(new Date(lock.lockedAt * 1000))}; live BTC ticks do not change this call.` : "";
  const past = forecast.pastData || {};
  const pastText = past.samples ? ` Past Kalshi ${past.seriesTicker || "BTC"} outcomes: ${past.samples}, YES rate ${fmtPct.format(past.yesRate || 0)}, prior weight ${fmtPct.format(past.blendWeight || 0)}.` : "";
  const learning = outcome.trainedSamples ? ` ML trained on ${outcome.trainedSamples} logged outcomes.` : " ML is collecting your logged predictions as events resolve.";
  const contract = forecast.contract || {};
  const bet = forecast.betSignal || {};
  const selectedContract = forecast.selectedContract || contract;
  const projection = forecast.projectedClose || {};
  box.contract.textContent = selectedContract.available ? `${selectedContract.ticker || selectedContract.eventTicker} · ${selectedContract.contractType || "contract"}` : "No active contract found";
  box.strike.textContent = selectedContract.available ? `${selectedContract.strikeLabel || "Strike unavailable"}${selectedContract.closeTime ? ` · closes ${fmtTime.format(new Date(selectedContract.closeTime))}` : ""}` : "Unavailable";
  if (box.close) {
    const closePrice = forecast.projectedClosePrice || projection.price;
    const low = forecast.projectedCloseLow || projection.low;
    const high = forecast.projectedCloseHigh || projection.high;
    box.close.textContent = closePrice ? `${fmtUsd.format(closePrice)}${low && high ? ` · range ${fmtUsd.format(low)}-${fmtUsd.format(high)}` : ""}` : "--";
  }
  const betAction = tradeDecisionLabel(bet.decisionLabel, bet.action, bet.side);
  const betStrike = bet.strikeLabel || forecast.selectedStrikeLabel || "";
  const betEdge = typeof bet.edge === "number" ? `fee edge ${fmtSignedPercent(bet.edge)}` : "";
  const betAsk = typeof bet.ask === "number" ? `ask ${fmtCents(bet.ask)}` : "";
  const betFair = typeof bet.fairPrice === "number" ? `fair ${fmtCents(bet.fairPrice)}` : "";
  const betFee = typeof bet.fee === "number" ? `fee ${fmtCents(bet.fee)}` : "";
  const policyText = tradePolicyText(bet.tradePolicy);
  const ladderSummary = forecast.horizonMinutes === 60
    ? forecast.strikeLadderSummary || summarizeLadderRows(forecast.strikeLadderAroundSpot || forecast.strikeLadderCandidates || [])
    : null;
  const ladderPlanText = ladderSummary && ladderSummary.nearbyCount
    ? `60m ladder below: ${ladderSummary.nearbyCount} nearby $100 calls, ${ladderSummary.trustedBuyCount || 0} trusted BUY, ${ladderSummary.watchOnlyCount || 0} watch-only value.`
    : "";
  box.bet.textContent = [betAction, betStrike, betFair, betAsk, betFee, betEdge].filter(Boolean).join(" · ");
  box.bet.title = bet.reason || "";
  box.bet.className = bet.action === "BET" && bet.side === "YES" ? "bet-yes" : bet.action === "BET" && bet.side === "NO" ? "bet-no" : "bet-wait";
  const plan = bet.tradePlan || {};
  if (box.plan) {
    box.plan.textContent = [
      plan.summary || (bet.action === "BET" ? "Hold to event completion unless the sell threshold appears." : "No trade plan at this price."),
      ladderPlanText,
      policyText,
    ].filter(Boolean).join(" ");
    box.plan.title = plan.summary || "";
    box.plan.className = box.bet.className;
  }
  const finalCall = firstCallPending ? firstCallPendingDetail(forecast) : cleanSentence(bet.reason || signal);
  const planText = plan.summary ? ` Execution: ${plan.summary}` : "";
  const ladderText = ladderPlanText ? ` ${ladderPlanText}` : "";
  const closeText = forecast.projectedClosePrice ? ` Projected close ${fmtUsd.format(forecast.projectedClosePrice)}${forecast.projectedCloseLow && forecast.projectedCloseHigh ? `, range ${fmtUsd.format(forecast.projectedCloseLow)}-${fmtUsd.format(forecast.projectedCloseHigh)}` : ""}.` : "";
  const stabilitySummary = forecast.predictionUpdateStability?.summary || "";
  const changeText = forecast.predictionChange?.summary
    ? ` Prediction change: ${forecast.predictionChange.summary}`
    : stabilitySummary
      ? ` Updated-call stability: ${stabilitySummary}`
      : "";
  const pricing = forecast.contractPricing || {};
  const historicalFeatureModel = forecast.historicalFeatureModel || outcome.historicalFeatureModel || pricing.historicalFeatureModel || {};
  const historicalFeatureMlText = historicalFeatureText(historicalFeatureModel);
  const ci = forecast.confidenceInterval || pricing.confidenceInterval || forecast.professionalPrediction?.confidenceInterval || {};
  const forecastMicro = forecast.microstructure || pricing.microstructure || {};
  const forecastTradeFlow = forecastMicro.tradeFlow || {};
  const forecastVolume = forecastMicro.volumeSpike || {};
  const forecastAnomaly = forecast.anomalyGuard || pricing.anomalyGuard || {};
  const volatilityProfile = forecast.volatilityProfile || pricing.volatilityProfile || {};
  const volatilityText = forecast.volatilityRegime || pricing.volatilityRegime
    ? ` Volatility regime: ${forecast.volatilityRegime || pricing.volatilityRegime}${typeof volatilityProfile.score === "number" ? `, score ${formatMaybeNumber(volatilityProfile.score)}` : ""}.`
    : "";
  const hourRate = forecast.sessionHourRate || pricing.sessionHourRate || {};
  const backfillPrior = forecast.historicalBackfillPrior || pricing.historicalBackfillPrior || {};
  const blend = pricing.blendWeights || outcome.blendWeights || {};
  const blendText = Object.keys(blend).length
    ? ` Blend: strike ${(blend.strike_distance * 100 || 0).toFixed(0)}%, rule ${(blend.rule_baseline * 100 || 0).toFixed(0)}%, backfill ${(blend.historical_backfill * 100 || 0).toFixed(0)}%, local price action ${(blend.local_price_action * 100 || 0).toFixed(0)}%, Kalshi mid ${(blend.kalshi_mid * 100 || 0).toFixed(0)}%, history/ML ${(blend.history_ml * 100 || 0).toFixed(0)}%.`
    : "";
  const actionText = typeof pricing.priceActionProbability === "number"
    ? ` Local price-action YES ${fmtPct.format(pricing.priceActionProbability)} from ${(pricing.priceActionSamples || 0).toLocaleString()} stored BTC ticks; expected move ${formatSignedMaybePct(pricing.priceActionExpectedReturn)}.`
    : "";
  const featureText = typeof pricing.priceDistancePct === "number"
    ? ` Feature signals: target distance ${fmtMove.format(pricing.priceDistancePct)}%, order-book imbalance ${formatMaybeNumber(pricing.orderBookImbalance)}, rule YES ${formatMaybePct(pricing.ruleBasedProbability)}, feature-adjusted YES ${formatMaybePct(pricing.featureAdjustedProbability)}.`
    : "";
  const ciText = ci.reliable
    ? ` Confidence range: YES ${formatMaybePct(ci.low)}-${formatMaybePct(ci.high)}${ci.highUncertainty ? " wide range, wait for clearer signal" : ""}.`
    : " Confidence range: collecting recent model samples.";
  const microText = forecastMicro
    ? ` Microstructure: trade flow ${forecastTradeFlow.label || "neutral"} (${formatMaybeNumber(forecastTradeFlow.imbalance)}), VWAP ${formatSignedMaybePct(forecastMicro.vwapDeviationPct == null ? null : forecastMicro.vwapDeviationPct / 100)}, Bollinger %B ${formatMaybeNumber(forecastMicro.bollingerB)}, volume ${forecastVolume.label || "normal"} x${formatMaybeNumber(forecastVolume.multiplier)}.`
    : "";
  const sessionText = hourRate.nSamples
    ? ` Session-hour prior: YES ${formatMaybePct(hourRate.yesRate)} from ${hourRate.nSamples} resolved events.`
    : "";
  const backfillText = backfillPrior.available
    ? ` Historical backfill prior: YES ${formatMaybePct(backfillPrior.yesRate)} from ${backfillPrior.samples} similar old events (${backfillPrior.source}).`
    : "";
  const anomalyText = forecastAnomaly.detected ? ` Anomaly guard active: ${forecastAnomaly.reason || "confidence suppressed."}` : "";
  const professional = forecast.professionalPrediction || {};
  const professionalConfidence = professional.confidence || {};
  const professionalAction = professional.suggestedAction || {};
  const professionalText = professional.posteriorProbability == null
    ? ""
    : ` Professional AI: posterior YES ${formatMaybePct(professional.posteriorProbability)}, calibrated ${formatMaybePct(professional.calibratedPrediction)}, confidence ${professionalConfidence.label || "--"} ${professionalConfidence.score == null ? "--" : `${professionalConfidence.score}/100`}, action ${professionalAction.action || "--"}.`;
  box.stats.textContent = `${selectedContract.ruleSummary || contract.ruleSummary || "YES/NO is based on the displayed Kalshi rule."} Model ending probability: YES ${fmtPct.format(outcome.yesProbability)} / NO ${fmtPct.format(outcome.noProbability)}.${closeText} Final call: ${finalCall}${planText}${ladderText}${policyText ? ` ${policyText}` : ""} Current BTC ${current ? fmtUsd.format(current) : "n/a"}. Event target ${forecast.targetPrice ? fmtUsd.format(forecast.targetPrice) : "n/a"} (${fmtMove.format(forecast.expectedMove * 100)}%).${volatilityText}${professionalText}${ciText}${featureText}${historicalFeatureMlText}${microText}${sessionText}${backfillText}${anomalyText}${actionText}${blendText}${changeText}${lockText}${drift}${raw}${pastText}${learning}`;
  if (forecast.horizonMinutes === 60) renderStrikeLadder(forecast);
}

function renderModelOutput(forecast) {
  const target = els.modelOutput[forecast.horizonMinutes];
  if (!target?.call) return;
  const outcome = forecast.eventOutcome || {
    yesProbability: forecast.yesProbability,
    noProbability: forecast.noProbability,
    predictedSide: forecast.yesProbability >= forecast.noProbability ? "YES" : "NO",
  };
  const firstCallPending = isFirstCallPending(forecast);
  const contract = forecast.selectedContract || forecast.contract || {};
  const bet = forecast.betSignal || {};
  const policyText = tradePolicyText(bet.tradePolicy);
  const historicalFeatureMlText = historicalFeatureText(forecast.historicalFeatureModel || outcome.historicalFeatureModel || {});
  const projection = forecast.projectedClose || {};
  const closePrice = forecast.projectedClosePrice || projection.price;
  const low = forecast.projectedCloseLow || projection.low;
  const high = forecast.projectedCloseHigh || projection.high;
  const closeText = closePrice
    ? `${fmtUsd.format(closePrice)}${low && high ? ` range ${fmtUsd.format(low)}-${fmtUsd.format(high)}` : ""}`
    : "--";
  const eventText = [
    contract.strikeLabel || "Strike unavailable",
    contract.closeTime ? `closes ${fmtTime.format(new Date(contract.closeTime))}` : "",
    contract.ticker || contract.eventTicker || "",
  ].filter(Boolean).join(" · ");
  const buyText = [
    tradeDecisionLabel(bet.decisionLabel, bet.action, bet.side),
    bet.strikeLabel || forecast.selectedStrikeLabel || "",
    typeof bet.fairPrice === "number" ? `fair ${fmtCents(bet.fairPrice)}` : "",
    typeof bet.ask === "number" ? `ask ${fmtCents(bet.ask)}` : "",
    typeof bet.edge === "number" ? `fee edge ${fmtSignedPercent(bet.edge)}` : "",
    forecast.professionalPrediction?.suggestedAction?.action ? `AI ${forecast.professionalPrediction.suggestedAction.action}` : "",
  ].filter(Boolean).join(" · ");
  target.call.textContent = firstCallPending ? firstCallPendingLabel(forecast) : eventCallText(outcome);
  target.call.className = firstCallPending ? "wait" : outcome.predictedSide === "NO" ? "down" : "up";
  const updatedOutcome = latestOutcomeFromForecast(forecast, outcome);
  if (target.updated) {
    const stability = forecast.predictionUpdateStability || {};
    const stableLabel = stability.status && !["stable", "confirmed_change"].includes(stability.status)
      ? "stable "
      : "";
    target.updated.textContent = `${stableLabel}${eventCallText(updatedOutcome)}`.trim();
    target.updated.className = updatedOutcome.predictedSide === "NO" ? "down" : "up";
    target.updated.title = stability.summary || "";
  }
  target.event.textContent = eventText || "--";
  target.buy.textContent = buyText || "SKIP TRADE";
  target.buy.className = bet.action === "BET" && bet.side === "YES" ? "bet-yes" : bet.action === "BET" && bet.side === "NO" ? "bet-no" : "bet-wait";
  if (target.change) {
    const stability = forecast.firstPredictionStabilization;
    const stabilityText = stability?.enabled && !stability.skipped
      ? ` First call used ${stability.sampleCount} samples over ${Math.round(stability.seconds || 0)}s.`
      : "";
    const changeSummary = forecast.predictionChange?.summary || "No change from first locked call.";
    const updateStabilityText = forecast.predictionUpdateStability?.summary && forecast.predictionUpdateStability.summary !== changeSummary
      ? ` ${forecast.predictionUpdateStability.summary}`
      : "";
    target.change.textContent = `${changeSummary}${stabilityText}${updateStabilityText}`;
  }
  target.close.textContent = closeText;
  target.plan.textContent = [(bet.tradePlan || {}).summary || bet.reason || "--", historicalFeatureMlText, policyText].filter(Boolean).join(" ");
}

function renderStrikeLadder(forecast) {
  const rows = forecast.strikeLadderAroundSpot?.length
    ? forecast.strikeLadderAroundSpot
    : forecast.strikeLadderCandidates?.length
      ? forecast.strikeLadderCandidates
      : forecast.strikeLadder || [];
  const best = forecast.strikeLadderBest || null;
  if (!rows.length) {
    els.ladder60Summary.textContent = "No ladder";
    els.ladder60Rows.innerHTML = `<tr><td colspan="5">No 60m strike ladder is available yet.</td></tr>`;
    return;
  }
  const summary = forecast.strikeLadderSummary || summarizeLadderRows(rows);
  const trustedText = `${summary.trustedBuyCount || 0} trusted BUY`;
  const watchText = `${summary.watchOnlyCount || 0} watch-only value`;
  const bestText = best
    ? `best ${best.candidateLabel || formatAction(best.action, best.side)} ${best.strikeLabel || fmtUsd.format(best.strike || 0)} ${typeof best.edge === "number" ? fmtSignedPercent(best.edge) : ""}`.trim()
    : "";
  els.ladder60Summary.textContent = [
    `${summary.nearbyCount || rows.length} nearby $100 calls`,
    trustedText,
    watchText,
    bestText,
  ].filter(Boolean).join(" · ");
  const sorted = [...rows].sort((a, b) => Number(a.strike || 0) - Number(b.strike || 0));
  els.ladder60Rows.innerHTML = sorted.map(renderLadderRow).join("");
}

function renderLadderRow(row) {
  const action = row.candidateLabel || formatAction(row.action, row.side);
  const status = row.candidateStatus || (row.action === "BET" ? "trusted_buy" : row.valueCandidate ? "watch_only" : "skip");
  const actionClass = status === "trusted_buy" && row.side === "YES"
    ? "correct"
    : status === "trusted_buy" && row.side === "NO"
      ? "miss"
      : status === "watch_only" || status === "wait_for_price"
        ? "pending"
        : "";
  const relation = row.isNearest ? "nearest" : row.isBelowSpot ? "below BTC" : "above BTC";
  const policyText = tradePolicyText(row.tradePolicy);
  const rank = row.candidateRank ? `#${row.candidateRank} ` : "";
  const gateLabel = status === "trusted_buy"
    ? "trusted buy candidate"
    : status === "watch_only"
      ? "watch only, no buy yet"
      : status === "wait_for_price"
        ? "wait for better price"
        : "skip";
  const edgeText = typeof row.edge === "number" ? `fee edge ${fmtSignedPercent(row.edge)}` : "";
  const entryText = row.tradePlan?.entryAlert || "";
  return `
    <tr class="${row.isNearest ? "ladder-nearest" : ""}">
      <td>${escapeHtml(row.strikeLabel || fmtUsd.format(row.strike || 0))}<small>${escapeHtml(relation)}${typeof row.distanceToSpot === "number" ? ` · ${fmtUsd.format(Math.abs(row.distanceToSpot))} away` : ""}</small></td>
      <td>YES ${formatMaybePct(row.yesProbability)} / NO ${formatMaybePct(row.noProbability)}</td>
      <td>${fmtCents(row.yesAsk)}</td>
      <td>${fmtCents(row.noAsk)}</td>
      <td>
        <span class="${actionClass}">${escapeHtml(`${rank}${action}${edgeText ? ` · ${edgeText}` : ""}`)}</span>
        <small>${escapeHtml([gateLabel, entryText, row.tradePlan?.summary || row.reason || "", policyText].filter(Boolean).join(" "))}</small>
      </td>
    </tr>
  `;
}

function summarizeLadderRows(rows) {
  return rows.reduce((summary, row) => {
    summary.nearbyCount += 1;
    if (row.candidateStatus === "trusted_buy" || row.trustedBuy) summary.trustedBuyCount += 1;
    if (row.candidateStatus === "watch_only" || row.valueCandidate) summary.watchOnlyCount += 1;
    if (row.positiveEdgeCandidate || Number(row.edge || 0) > 0) summary.positiveEdgeCount += 1;
    return summary;
  }, {
    nearbyCount: 0,
    trustedBuyCount: 0,
    watchOnlyCount: 0,
    positiveEdgeCount: 0,
  });
}

function renderPerformance(payload) {
  if (!els.performanceRows) return;
  const overallSummary = payload.summary || {};
  const summary = payload.filteredSummary || overallSummary;
  const horizons = payload.byHorizon || [];
  const filteredHorizons = payload.filteredByHorizon || [];
  const volatilityGroups = payload.byVolatility || [];
  const filteredVolatilityGroups = payload.filteredByVolatility || [];
  const background = payload.background || {};
  const h15 = horizons.find((item) => item.horizonMinutes === 15) || {};
  const h60 = horizons.find((item) => item.horizonMinutes === 60) || {};
  const filteredH15 = filteredHorizons.find((item) => item.horizonMinutes === 15) || {};
  const filteredH60 = filteredHorizons.find((item) => item.horizonMinutes === 60) || {};
  const activeFilters = payload.activeFilters || {};
  const selectedHorizon = normalizeHorizonValue(activeFilters.horizon || els.dashboardHorizon?.value || "15");
  const selectedVolatility = activeFilters.volatility || els.dashboardVolatility?.value || "all";
  if (els.dashboardHorizon && els.dashboardHorizon.value !== selectedHorizon) {
    els.dashboardHorizon.value = selectedHorizon;
  }
  const selectedDashboardName = selectedHorizon === "60" ? "60 minute dashboard" : "15 minute dashboard";
  const selectedDashboardShort = selectedHorizon === "60" ? "60m only" : "15m only";
  if (els.dashboardModeTitle) els.dashboardModeTitle.textContent = selectedDashboardName;
  if (els.dashboardModeSubtitle) {
    els.dashboardModeSubtitle.textContent = selectedHorizon === "60"
      ? "Only 60 minute predictions, hit ratio, and rows are shown."
      : "Only 15 minute predictions, hit ratio, and rows are shown.";
  }
  if (els.dashboardModeBadge) els.dashboardModeBadge.textContent = selectedDashboardShort;
  els.horizonHitMetrics?.classList.add("single-horizon");
  if (els.horizonMetric15) els.horizonMetric15.hidden = selectedHorizon !== "15";
  if (els.horizonMetric60) els.horizonMetric60.hidden = selectedHorizon !== "60";
  if (els.perf15) els.perf15.hidden = selectedHorizon !== "15";
  if (els.perf60) els.perf60.hidden = selectedHorizon !== "60";
  const horizonLabel = [
    selectedHorizon === "60" ? "60m dashboard" : "15m dashboard",
    selectedVolatility !== "all" ? `${selectedVolatility} volatility` : "all volatility",
  ].join(" · ");
  els.performanceUpdated.textContent = payload.updatedAt ? fmtTime.format(new Date(payload.updatedAt * 1000)) : "--";
  els.perfResolved.textContent = `${summary.resolved || 0}/${summary.total || 0}`;
  els.perfHitRate.textContent = formatMaybePct(summary.hitRate);
  if (els.perfHitRateScope) els.perfHitRateScope.textContent = horizonLabel;
  els.perfBrier.textContent = summary.brierScore == null ? "--" : Number(summary.brierScore).toFixed(4);
  els.perfPending.textContent = `${summary.pending || 0}`;
  const h15Display = selectedHorizon === "15" ? filteredH15 : {};
  const h60Display = selectedHorizon === "60" ? filteredH60 : {};
  if (els.perf15HitRate) els.perf15HitRate.textContent = formatMaybePct(h15Display.hitRate);
  if (els.perf15Meta) els.perf15Meta.textContent = `${h15Display.resolved || 0} resolved · ${h15Display.correct || 0} correct · Brier ${formatMaybeNumber(h15Display.brierScore)}`;
  if (els.perf60HitRate) els.perf60HitRate.textContent = formatMaybePct(h60Display.hitRate);
  if (els.perf60Meta) els.perf60Meta.textContent = `${h60Display.resolved || 0} resolved · ${h60Display.correct || 0} correct · Brier ${formatMaybeNumber(h60Display.brierScore)}`;
  els.perf15.textContent = `15m: ${h15.resolved || 0} resolved · ${formatMaybePct(h15.hitRate)} hit · Brier ${formatMaybeNumber(h15.brierScore)}`;
  els.perf60.textContent = `1h: ${h60.resolved || 0} resolved · ${formatMaybePct(h60.hitRate)} hit · Brier ${formatMaybeNumber(h60.brierScore)}`;
  renderVolatilityMetric(els.perfVolQuiet, "Quiet vol", volatilityGroups, filteredVolatilityGroups, selectedVolatility, "quiet");
  renderVolatilityMetric(els.perfVolNormal, "Normal vol", volatilityGroups, filteredVolatilityGroups, selectedVolatility, "normal");
  renderVolatilityMetric(els.perfVolHigh, "High vol", volatilityGroups, filteredVolatilityGroups, selectedVolatility, "high");
  els.perfBets.textContent = `BET calls: ${summary.betResolved || 0} resolved · ${formatMaybePct(summary.betHitRate)} hit`;
  renderPaperTradeStats(payload.filteredPaperTrading || payload.paperTrading || {}, payload.paperLedger || {});
  if (els.perfWorker) {
    const lastOutcome = background.lastOutcomeSyncAt ? fmtTime.format(new Date(background.lastOutcomeSyncAt * 1000)) : "--";
    const lastPrediction = background.lastPredictionAt ? fmtTime.format(new Date(background.lastPredictionAt * 1000)) : "--";
    const lastFeature = background.lastFeatureSyncAt ? fmtTime.format(new Date(background.lastFeatureSyncAt * 1000)) : "--";
    const featureResult = background.lastFeatureSyncResult || {};
    const featureText = featureResult.featureRowsWritten != null
      ? ` · features ${lastFeature} (${Number(featureResult.featureRowsWritten || 0).toLocaleString()} rows)`
      : ` · features ${lastFeature}`;
    els.perfWorker.textContent = background.enabled
      ? `Background: ${background.running ? "running" : "stopped"} · outcomes ${lastOutcome} · model ${lastPrediction}${featureText}`
      : "Background: disabled";
  }
  performanceRowsAll = payload.recent || [];
  dashboardPage = payload.pagination?.page || dashboardPage;
  renderPerformancePage(payload);
}

function renderPaperTradeStats(paper = {}, ledger = {}) {
  const all = paper.allPricedCandidates || {};
  const positive = paper.positiveEdgeCandidates || {};
  const trusted = paper.trustedBuys || {};
  const skipped = paper.skippedPositiveEdge || {};
  setPaperMetric(els.paperPnl, els.paperPnlMeta, all, "priced candidates");
  setPaperMetric(els.paperPositivePnl, els.paperPositiveMeta, positive, "positive-edge candidates");
  setPaperMetric(els.paperTrustedPnl, els.paperTrustedMeta, trusted, "trusted BUY calls");
  setLedgerMetric(els.paperLedgerPnl, els.paperLedgerMeta, ledger.modelBuys || {});
  setPaperMetric(els.paperSkippedPnl, els.paperSkippedMeta, skipped, "skipped positive-edge candidates");
}

function setPaperMetric(valueEl, metaEl, bucket = {}, label = "candidates") {
  if (!valueEl && !metaEl) return;
  const count = Number(bucket.count || 0);
  const pnl = Number(bucket.totalPnl || 0);
  if (valueEl) {
    valueEl.textContent = count ? formatSignedDollars(pnl) : "--";
    valueEl.classList.toggle("positive", count > 0 && pnl > 0);
    valueEl.classList.toggle("negative", count > 0 && pnl < 0);
  }
  if (metaEl) {
    const roi = bucket.roiOnCost == null ? "--" : formatMaybePct(bucket.roiOnCost);
    metaEl.textContent = `${count.toLocaleString()} ${label} · ${formatMaybePct(bucket.hitRate)} hit · ROI ${roi}`;
  }
}

function setLedgerMetric(valueEl, metaEl, bucket = {}) {
  if (!valueEl && !metaEl) return;
  const resolved = Number(bucket.resolved || 0);
  const total = Number(bucket.total || 0);
  const pending = Number(bucket.pending || 0);
  const pnl = Number(bucket.totalPnl || 0);
  if (valueEl) {
    valueEl.textContent = resolved ? formatSignedDollars(pnl) : "--";
    valueEl.classList.toggle("positive", resolved > 0 && pnl > 0);
    valueEl.classList.toggle("negative", resolved > 0 && pnl < 0);
  }
  if (metaEl) {
    const roi = bucket.roiOnCost == null ? "--" : formatMaybePct(bucket.roiOnCost);
    metaEl.textContent = `${resolved.toLocaleString()} resolved · ${pending.toLocaleString()} pending · ${total.toLocaleString()} stored · ${formatMaybePct(bucket.hitRate)} hit · ROI ${roi}`;
  }
}

function normalizedDashboardHorizon() {
  return normalizeHorizonValue(els.dashboardHorizon?.value || "15");
}

function normalizeHorizonValue(value) {
  return String(value || "15") === "60" ? "60" : "15";
}

function dashboardTimeFilters() {
  const filters = {
    dateFromTs: "",
    dateToTs: "",
    timeFromMinutes: "",
    timeToMinutes: "",
    tzOffsetMinutes: String(new Date().getTimezoneOffset()),
  };
  const dateFrom = els.dashboardDateFrom?.value || "";
  const dateTo = els.dashboardDateTo?.value || "";
  const timeFrom = els.dashboardTimeFrom?.value || "";
  const timeTo = els.dashboardTimeTo?.value || "";
  if (dateFrom) {
    const start = new Date(`${dateFrom}T00:00:00`);
    if (!Number.isNaN(start.getTime())) filters.dateFromTs = String(Math.floor(start.getTime() / 1000));
  }
  if (dateTo) {
    const end = new Date(`${dateTo}T23:59:59.999`);
    if (!Number.isNaN(end.getTime())) filters.dateToTs = String(Math.floor(end.getTime() / 1000));
  }
  const fromMinutes = parseTimeInputMinutes(timeFrom);
  const toMinutes = parseTimeInputMinutes(timeTo);
  if (fromMinutes != null) filters.timeFromMinutes = String(fromMinutes);
  if (toMinutes != null) filters.timeToMinutes = String(toMinutes);
  return filters;
}

function parseTimeInputMinutes(value) {
  if (!value) return null;
  const [hours, minutes] = value.split(":").map((part) => Number(part));
  if (!Number.isInteger(hours) || !Number.isInteger(minutes)) return null;
  if (hours < 0 || hours > 23 || minutes < 0 || minutes > 59) return null;
  return hours * 60 + minutes;
}

function renderVolatilityMetric(target, label, groups, filteredGroups, selectedVolatility, regime) {
  if (!target) return;
  const source = selectedVolatility === regime ? filteredGroups : groups;
  const item = source.find((entry) => entry.regime === regime) || {};
  target.textContent = `${label}: ${item.resolved || 0} resolved · ${formatMaybePct(item.hitRate)} hit · Brier ${formatMaybeNumber(item.brierScore)}`;
}

function renderDatabase(payload) {
  if (!els.databasePanel) return;
  const tables = payload.tables || {};
  const tableEntries = Object.entries(tables);
  const totalRows = tableEntries.reduce((sum, [, table]) => sum + Number(table.rows || 0), 0);
  els.databaseUpdated.textContent = payload.updatedAt ? fmtDateTime.format(new Date(payload.updatedAt * 1000)) : "--";
  els.databasePath.textContent = payload.path || "--";
  els.databaseSize.textContent = formatBytes(payload.sizeBytes || 0);
  els.databaseRetention.textContent = `${payload.retentionDays || "--"} days`;
  els.databaseRows.textContent = totalRows.toLocaleString();
  if (!els.databaseTableRows) return;
  els.databaseTableRows.innerHTML = tableEntries.length
    ? tableEntries.map(([name, table]) => `
      <tr>
        <td>${escapeHtml(name)}</td>
        <td>${Number(table.rows || 0).toLocaleString()}</td>
        <td>${formatTimestamp(table.oldestTs)}</td>
        <td>${formatTimestamp(table.newestTs)}</td>
      </tr>
    `).join("")
    : `<tr><td colspan="4">No database tables reported.</td></tr>`;
}

function applyPerformanceFilters() {
  dashboardPage = 1;
  refreshPerformance(false);
}

function renderPerformancePage(payload) {
  if (!els.performanceRows) return;
  const rows = performanceRowsAll;
  const pagination = payload.pagination || {};
  const totalRows = Number(pagination.totalRows ?? rows.length);
  const totalPages = Number(pagination.totalPages ?? Math.max(1, Math.ceil(totalRows / DASHBOARD_PAGE_SIZE)));
  if (totalRows <= 0) {
    els.performanceRows.innerHTML = `<tr><td colspan="10">No predictions match the selected filters.</td></tr>`;
    updateDashboardPagination(0, 0);
    return;
  }
  dashboardPage = Math.max(1, Math.min(dashboardPage, totalPages));
  if (els.dashboardFilterCount) {
    const showingStart = Number(pagination.start ?? ((dashboardPage - 1) * DASHBOARD_PAGE_SIZE + 1));
    const showingEnd = Number(pagination.end ?? Math.min(dashboardPage * DASHBOARD_PAGE_SIZE, totalRows));
    const sourceRows = Number(pagination.sourceRows ?? totalRows);
    const timeText = dashboardTimeFilterSummary();
    els.dashboardFilterCount.textContent = `Showing ${showingStart}-${showingEnd} of ${totalRows} filtered rows (${sourceRows} SQLite rows)${timeText ? ` · ${timeText}` : ""}`;
  }
  updateDashboardPagination(totalRows, totalPages);
  els.performanceRows.innerHTML = rows.length
    ? rows.map(renderPerformanceRow).join("")
    : `<tr><td colspan="10">No predictions match the selected filters.</td></tr>`;
}

function dashboardTimeFilterSummary() {
  const parts = [];
  const dateFrom = els.dashboardDateFrom?.value || "";
  const dateTo = els.dashboardDateTo?.value || "";
  const timeFrom = els.dashboardTimeFrom?.value || "";
  const timeTo = els.dashboardTimeTo?.value || "";
  if (dateFrom || dateTo) parts.push(`dates ${dateFrom || "start"} to ${dateTo || "today"}`);
  if (timeFrom || timeTo) parts.push(`time ${timeFrom || "00:00"} to ${timeTo || "23:59"}`);
  return parts.join(" · ");
}

function updateDashboardPagination(filteredRows, totalPages) {
  if (els.dashboardPageInfo) {
    els.dashboardPageInfo.textContent = filteredRows
      ? `Page ${dashboardPage} of ${totalPages} · ${DASHBOARD_PAGE_SIZE} rows per page`
      : `Page 1 · ${DASHBOARD_PAGE_SIZE} rows per page`;
  }
  if (els.dashboardPrevPage) els.dashboardPrevPage.disabled = dashboardPage <= 1 || filteredRows <= 0;
  if (els.dashboardNextPage) els.dashboardNextPage.disabled = dashboardPage >= totalPages || filteredRows <= 0;
}

function renderPerformanceRow(row) {
  const generated = row.generatedAt ? fmtTime.format(new Date(row.generatedAt * 1000)) : "--";
  const closes = row.closeTime ? fmtTime.format(new Date(row.closeTime)) : "--";
  const updated = row.lastUpdatedAt && row.lastUpdatedAt !== row.generatedAt ? `updated ${fmtTime.format(new Date(row.lastUpdatedAt * 1000))}` : "";
  const officialFirstCall = row.isOfficialFirstCall !== false;
  const lockStatus = row.lockedAt ? `locked ${fmtTime.format(new Date(row.lockedAt * 1000))}` : row.firstCallStatus || "";
  const model = officialFirstCall
    ? `${row.predictedSide || "--"} · YES ${formatMaybePct(row.yesProbability)} / NO ${formatMaybePct(row.noProbability)}`
    : "NOT SCORED · waiting for official first call";
  const updatedModel = updatedEventCallFromRow(row);
  const actionLabel = tradeDecisionLabel(row.betDecisionLabel, row.betAction, row.betSide);
  const action = row.betAction ? `${actionLabel}${typeof row.betEdge === "number" ? ` fee edge ${fmtSignedPercent(row.betEdge)}` : ""}` : "--";
  const policyText = tradePolicyText(row.tradePolicy);
  const priceParts = [
    typeof row.betFair === "number" ? `fair ${fmtCents(row.betFair)}` : "",
    typeof row.betAsk === "number" ? `ask ${fmtCents(row.betAsk)}` : "",
    policyText,
  ].filter(Boolean).join(" · ");
  const actual = row.eventResultLabel || (row.correct == null ? "Pending" : `${row.actualLabel} · event ${row.correct ? "correct" : "miss"}`);
  const actualClass = row.correct == null ? "pending" : row.correct ? "correct" : "miss";
  const tradeResult = row.tradeResultLabel || (row.betAction !== "BET"
    ? "Skipped; model said skip trade"
    : row.betCorrect == null ? "Pending" : `${row.betSide} · trade ${row.betCorrect ? "correct" : "miss"}`);
  const paperResult = row.paperResultLabel || "";
  const tradeClass = row.betAction !== "BET" || row.betCorrect == null ? "pending" : row.betCorrect ? "correct" : "miss";
  const eventText = `${row.strikeLabel || "--"} ${row.ticker ? `· ${row.ticker}` : ""}`;
  const projected = row.projectedClosePrice
    ? `Projected close ${fmtUsd.format(row.projectedClosePrice)}${row.projectedCloseLow && row.projectedCloseHigh ? ` (${fmtUsd.format(row.projectedCloseLow)}-${fmtUsd.format(row.projectedCloseHigh)})` : ""}`
    : "";
  const volatility = row.volatilityRegime ? `Volatility ${row.volatilityRegime}${row.volatilityReason ? ` (${row.volatilityReason})` : ""}` : "";
  const change = officialFirstCall
    ? row.lastPredictionChange?.summary
      || row.predictionUpdateStability?.summary
      || (row.predictionChangeCount ? `${row.predictionChangeCount} prediction changes` : "No material change")
    : "Warmup only; excluded from hit rate";
  const details = [
    row.title || "",
    projected,
    volatility,
    row.btcPrice ? `BTC ${fmtUsd.format(row.btcPrice)}` : "",
    row.modelMode ? row.modelMode.replaceAll("-", " ") : "",
    row.kalshiStatus ? `Kalshi ${row.kalshiStatus}` : "",
  ].filter(Boolean).join(" · ");
  return `
    <tr>
      <td>${escapeHtml(generated)}${updated ? `<small>${escapeHtml(updated)}</small>` : ""}</td>
      <td>${escapeHtml(`${row.horizonMinutes || "--"}m`)}<small>closes ${escapeHtml(closes)}</small></td>
      <td>${escapeHtml(eventText)}</td>
      <td>${escapeHtml(model)}${lockStatus ? `<small>${escapeHtml(lockStatus)}</small>` : ""}</td>
      <td>${escapeHtml(updatedModel)}</td>
      <td>${escapeHtml(action)}<small>${escapeHtml(priceParts || "No price")}</small></td>
      <td>${escapeHtml(change)}</td>
      <td><span class="${actualClass}">${escapeHtml(actual)}</span></td>
      <td><span class="${tradeClass}">${escapeHtml(tradeResult)}</span>${paperResult ? `<small>${escapeHtml(paperResult)}</small>` : ""}</td>
      <td>${escapeHtml(details || "--")}</td>
    </tr>
  `;
}

function renderRecommendation(rec, horizon) {
  const target = els.recommendations[horizon];
  if (!target?.root) return;
  if (!rec) return;
  const role = Number(horizon) === 15 ? "primary" : "secondary";
  target.root.className = `recommendation ${role} ${rec.className || "wait"}`;
  target.action.textContent = rec.action || "--";
  target.detail.textContent = rec.detail || "";
}

function drawChart() {
  const canvas = els.chart;
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const box = canvas.getBoundingClientRect();
  canvas.width = Math.max(600, Math.floor(box.width * dpr));
  canvas.height = Math.max(320, Math.floor(box.height * dpr));
  ctx.scale(dpr, dpr);
  const width = canvas.width / dpr;
  const height = canvas.height / dpr;
  ctx.clearRect(0, 0, width, height);

  if (!latestPayload?.forecasts?.length) return;
  const current = latestPayload.forecasts[0].currentYes;
  const targets = latestPayload.forecasts.map((f) => f.predictedYes);
  const values = [current, ...targets, 0.25, 0.75];
  const min = Math.max(0, Math.min(...values) - 0.08);
  const max = Math.min(1, Math.max(...values) + 0.08);
  const pad = { left: 58, right: 24, top: 24, bottom: 36 };
  const y = (value) => pad.top + (1 - (value - min) / (max - min || 1)) * (height - pad.top - pad.bottom);

  ctx.strokeStyle = "#252d36";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let g = 0; g <= 4; g += 1) {
    const gy = pad.top + (g / 4) * (height - pad.top - pad.bottom);
    ctx.moveTo(pad.left, gy);
    ctx.lineTo(width - pad.right, gy);
  }
  ctx.stroke();

  drawLine(ctx, y(current), "Current ending YES", "#6aa7ff", width, pad);
  latestPayload.forecasts.forEach((forecast) => {
    drawLine(ctx, y(forecast.predictedYes), `${forecast.horizonMinutes}m ending YES`, forecast.yesProbability >= forecast.noProbability ? "#22c77e" : "#ff5f73", width, pad);
  });

  ctx.fillStyle = "#8d9aa7";
  ctx.font = "12px Inter, sans-serif";
  ctx.textAlign = "right";
  for (let g = 0; g <= 4; g += 1) {
    const value = max - (g / 4) * (max - min);
    ctx.fillText(fmtPct.format(value), pad.left - 8, y(value) + 4);
  }
}

function drawLine(ctx, targetY, label, color, width, pad) {
  ctx.save();
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.setLineDash([6, 6]);
  ctx.beginPath();
  ctx.moveTo(pad.left, targetY);
  ctx.lineTo(width - pad.right, targetY);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.font = "700 12px Inter, sans-serif";
  ctx.textAlign = "right";
  ctx.fillText(label, width - pad.right - 6, targetY - 8);
  ctx.restore();
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

function fmtCents(value) {
  if (value == null || Number.isNaN(Number(value))) return "--";
  const cents = Number(value || 0) * 100;
  if (cents > 0 && cents < 1) return "<1¢";
  return `${Math.round(cents)}¢`;
}

function fmtSignedPercent(value) {
  let pct = Number(value || 0) * 100;
  if (Math.abs(pct) < 0.05) pct = 0;
  return `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
}

function formatSignedDollars(value) {
  const number = Number(value || 0);
  const abs = Math.abs(number).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${number >= 0 ? "+" : "-"}$${abs}`;
}

function formatAction(action, side) {
  if (action === "BET") return `BUY ${side || ""}`.trim();
  if (action === "VALUE") return "SKIP TRADE";
  if (action === "PASS" || action === "WAIT") return "SKIP TRADE";
  return action || "SKIP TRADE";
}

function tradeDecisionLabel(label, action, side) {
  const clean = String(label || "").trim();
  if (clean.toUpperCase() === "NO BUY") return "SKIP TRADE";
  return clean || formatAction(action, side);
}

function tradePolicyText(policy = {}) {
  if (!policy || typeof policy !== "object" || !Object.keys(policy).length) return "";
  const parts = [];
  if (typeof policy.minRequiredEdge === "number") {
    parts.push(`gate needs ${formatMaybePct(policy.minRequiredEdge)} fee edge`);
  }
  if (typeof policy.minConfidenceMargin === "number") {
    parts.push(`${formatMaybePct(policy.minConfidenceMargin)} model margin`);
  }
  if (typeof policy.tradeHitRate === "number" && Number(policy.tradeSamples || 0) > 0) {
    parts.push(`recent BUY hit ${formatMaybePct(policy.tradeHitRate)} on ${Number(policy.tradeSamples || 0).toLocaleString()}`);
  } else if (typeof policy.eventHitRate === "number" && Number(policy.eventSamples || 0) > 0) {
    parts.push(`event-call hit ${formatMaybePct(policy.eventHitRate)} on ${Number(policy.eventSamples || 0).toLocaleString()}`);
  }
  const trust = policy.modelTrust || {};
  if (trust && Object.keys(trust).length) {
    const trustParts = [
      trust.status ? `trust ${trust.status}` : "",
      trust.source || "",
      Number(trust.samples || 0) ? `${Number(trust.samples || 0).toLocaleString()} samples` : "",
      typeof trust.hitRate === "number" ? `${formatMaybePct(trust.hitRate)} hit` : "",
    ].filter(Boolean);
    if (trustParts.length) parts.push(trustParts.join(" · "));
  }
  const evGate = policy.evGate || {};
  if (evGate && Object.keys(evGate).length) {
    const samples = Number(evGate.samples || 0);
    const minSamples = Number(evGate.minSamples || 0);
    const scope = String(evGate.selectedScope || "price history").replaceAll("_", " ");
    const bucket = evGate.askBucket ? `${evGate.askBucket} ask` : "";
    const sampleText = minSamples ? `${samples.toLocaleString()}/${minSamples.toLocaleString()} samples` : `${samples.toLocaleString()} samples`;
    if (typeof evGate.avgPnl === "number") {
      const hitText = typeof evGate.hitRate === "number" ? `, ${formatMaybePct(evGate.hitRate)} win` : "";
      parts.push(`same-price net ${formatSignedDollars(evGate.avgPnl)} per contract (${scope}${bucket ? `, ${bucket}` : ""}, ${sampleText}${hitText})`);
    } else {
      parts.push(`same-price P&L collecting (${scope}${bucket ? `, ${bucket}` : ""}, ${sampleText})`);
    }
  }
  const featureEv = policy.historicalFeatureEV || {};
  if (featureEv && Object.keys(featureEv).length) {
    const samples = Number(featureEv.samples || 0);
    const edge = featureEv.edge;
    if (featureEv.available && typeof edge === "number") {
      parts.push(`historical ML edge ${formatSignedDollars(edge)} per contract for BUY ${featureEv.side || "--"} (${samples.toLocaleString()} samples)`);
    } else if (featureEv.reason) {
      parts.push(`historical ML ${featureEv.reason}`);
    }
  }
  const blockers = Array.isArray(policy.blockers) ? policy.blockers.filter(Boolean) : [];
  if (blockers.length) parts.push(`blocked: ${blockers.slice(0, 2).join("; ")}`);
  return parts.length ? `Trade gate: ${parts.join("; ")}.` : "";
}

function historicalFeatureText(model = {}) {
  if (!model || typeof model !== "object" || !Object.keys(model).length) return "";
  if (!model.available) {
    return model.reason ? ` Historical ML: ${model.reason}.` : "";
  }
  const validation = model.validation || {};
  const parts = [
    `YES ${formatMaybePct(model.yesProbability)}`,
    Number(model.samples || 0) ? `${Number(model.samples || 0).toLocaleString()} old-event feature rows` : "",
    typeof validation.hitRate === "number" ? `${formatMaybePct(validation.hitRate)} validation hit` : "",
    typeof validation.brierScore === "number" ? `Brier ${validation.brierScore}` : "",
  ].filter(Boolean);
  return parts.length ? ` Historical ML: ${parts.join(" · ")}.` : "";
}

function eventCallText(outcome = {}) {
  return `${outcome.predictedSide || "--"} · YES ${formatMaybePct(outcome.yesProbability)} / NO ${formatMaybePct(outcome.noProbability)}`;
}

function isFirstCallPending(forecast = {}) {
  const lock = forecast.predictionLock || {};
  const pending = forecast.firstPredictionLock || {};
  return Boolean(pending) && pending.locked === false && !lock.lockedAt;
}

function firstCallPendingLabel(forecast = {}) {
  const reason = (forecast.firstPredictionLock || {}).reason || "";
  if (reason === "missed_first_call_window") return "Missed first-call window";
  if (reason === "low_confidence_near_strike") return "No first call yet";
  if (reason === "micro_gap_skip") return "Too close to target";
  return "First call pending";
}

function firstCallPendingDetail(forecast = {}) {
  const pending = forecast.firstPredictionLock || {};
  const reason = pending.reason || "";
  if (reason === "missed_first_call_window") {
    const maxStart = Number(pending.maxStartSeconds || 0);
    return `Missed the ${maxStart ? `${Math.round(maxStart / 60)} minute ` : ""}first-call window. Do not trade this 15m event; it will not count in hit-rate scoring.`;
  }
  if (reason === "low_confidence_near_strike") {
    return "No official first call yet because BTC is too close to the target and confidence is low. Do not trade until a locked call appears early in the event.";
  }
  if (reason === "micro_gap_skip") {
    return "No official first call yet because BTC is almost exactly on the target. Do not trade this unstable setup.";
  }
  return `First official call pending: ${reason || "waiting for a stable setup"}. This warmup sample is not scored.`;
}

function latestOutcomeFromForecast(forecast = {}, fallbackOutcome = {}) {
  const latest = forecast.stableLatestForecast || forecast.latestForecast || {};
  const latestOutcome = latest.eventOutcome || {};
  const change = forecast.predictionChange || {};
  const yes = probabilityOrNull(
    latestOutcome.yesProbability
      ?? latest.yesProbability
      ?? change.currentYesProbability
      ?? fallbackOutcome.yesProbability,
  );
  const explicitNo = probabilityOrNull(
    latestOutcome.noProbability
      ?? latest.noProbability
      ?? (
        latestOutcome.yesProbability == null
        && latest.yesProbability == null
        && change.currentYesProbability == null
          ? fallbackOutcome.noProbability
          : null
      ),
  );
  const no = explicitNo ?? (yes == null ? null : 1 - yes);
  const side = latestOutcome.predictedSide
    || latest.predictedSide
    || change.currentSide
    || fallbackOutcome.predictedSide
    || (yes == null ? "--" : yes >= 0.5 ? "YES" : "NO");
  return {
    predictedSide: side,
    yesProbability: yes,
    noProbability: no,
  };
}

function updatedEventCallFromRow(row = {}) {
  const change = row.lastPredictionChange || {};
  const yes = probabilityOrNull(row.updatedYesProbability ?? change.currentYesProbability ?? row.yesProbability);
  const explicitNo = probabilityOrNull(
    row.updatedNoProbability
      ?? (
        row.updatedYesProbability == null
        && change.currentYesProbability == null
          ? row.noProbability
          : null
      ),
  );
  const no = explicitNo ?? (yes == null ? null : 1 - yes);
  const side = row.updatedPredictedSide
    || change.currentSide
    || row.predictedSide
    || (yes == null ? "--" : yes >= 0.5 ? "YES" : "NO");
  return eventCallText({
    predictedSide: side,
    yesProbability: yes,
    noProbability: no,
  });
}

function probabilityOrNull(value) {
  if (value == null || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function formatMaybePct(value) {
  return value == null ? "--" : fmtPct.format(Number(value));
}

function formatSignedMaybePct(value) {
  if (value == null || Number.isNaN(Number(value))) return "--";
  return fmtSignedPercent(Number(value));
}

function formatMaybeNumber(value) {
  return value == null ? "--" : Number(value).toFixed(4);
}

function formatBytes(value) {
  const bytes = Number(value || 0);
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let size = bytes / 1024;
  let unitIndex = 0;
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024;
    unitIndex += 1;
  }
  return `${size.toFixed(size >= 10 ? 1 : 2)} ${units[unitIndex]}`;
}

function formatTimestamp(value) {
  if (value == null || Number.isNaN(Number(value))) return "--";
  return fmtDateTime.format(new Date(Number(value) * 1000));
}

function cleanSentence(value) {
  const text = String(value || "").trim();
  return text.endsWith(".") ? `${text} ` : `${text}. `;
}
