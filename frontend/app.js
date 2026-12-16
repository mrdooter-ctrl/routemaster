"use strict";

(() => {
  const DEFAULT_API_BASE = "http://localhost:7071/api";
  const queryApi = new URLSearchParams(window.location.search).get("api");
  let savedApiBase = "";
  try {
    savedApiBase = window.localStorage.getItem("routemaster-api-base") || "";
  } catch (_error) {
    savedApiBase = "";
  }
  let API_BASE = String(savedApiBase || window.SLEEPY_TOKEN_API_BASE || queryApi || DEFAULT_API_BASE)
    .trim()
    .replace(/\/+$/, "");
  const TIERS = [
    { id: "rule_engine", label: "Rule engine", provider: "rules" },
    { id: "fast_cloud", label: "Fast cloud", provider: "azure-openai" },
    { id: "overflow_free", label: "Overflow free", provider: "groq-free" },
    { id: "frontier_cloud", label: "Frontier cloud", provider: "azure-openai" },
    { id: "local_fallback", label: "Local fallback", provider: "ollama-local" },
  ];
  const FAILURE_MARKERS = {
    force_429: "force_429",
    force_400: "force_400",
  };

  const $ = (selector) => document.querySelector(selector);
  const elements = {
    apiEndpoint: $("#apiEndpoint"),
    connection: $("#connectionStatus"),
    connectionText: $("#connectionText"),
    routeForm: $("#routeForm"),
    prompt: $("#prompt"),
    complexity: $("#complexity"),
    maxTokens: $("#maxTokens"),
    runButton: $("#runButton"),
    refreshButton: $("#refreshButton"),
    resultTitle: $("#resultTitle"),
    resultBadge: $("#resultBadge"),
    resultModel: $("#resultModel"),
    resultOutput: $("#resultOutput"),
    resultMeta: $("#resultMeta"),
    routeMap: $("#routeMap"),
    routeCaption: $("#routeCaption"),
    tasksRouted: $("#tasksRouted"),
    actualSpend: $("#actualSpend"),
    baselineSpend: $("#baselineSpend"),
    savedSpend: $("#savedSpend"),
    savingsPct: $("#savingsPct"),
    openCircuits: $("#openCircuits"),
    circuitList: $("#circuitList"),
    tripButton: $("#tripButton"),
    resetButton: $("#resetButton"),
    simulate429Button: $("#simulate429Button"),
    simulate400Button: $("#simulate400Button"),
    recentActivity: $("#recentActivity"),
    decisionJson: $("#decisionJson"),
    updatedAt: $("#updatedAt"),
    toast: $("#toast"),
  };

  let toastTimer;
  let requestInProgress = false;

  function apiUrl(endpoint) {
    return `${API_BASE}/${endpoint}`;
  }

  function updateApiBase() {
    API_BASE = String(elements.apiEndpoint.value || DEFAULT_API_BASE).trim().replace(/\/+$/, "");
    if (!API_BASE) API_BASE = DEFAULT_API_BASE;
    elements.apiEndpoint.value = API_BASE;
    try {
      window.localStorage.setItem("routemaster-api-base", API_BASE);
    } catch (_error) {
      showToast("API base updated for this tab; browser storage is unavailable.", true);
    }
    loadTelemetry();
  }

  async function apiRequest(endpoint, options = {}) {
    const response = await fetch(apiUrl(endpoint), {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    let payload;
    try {
      payload = await response.json();
    } catch (_error) {
      payload = {};
    }
    if (!response.ok) {
      throw new Error(payload.error || `Request failed (${response.status})`);
    }
    return payload;
  }

  function setConnection(online, message) {
    elements.connection.classList.toggle("is-online", online);
    elements.connection.classList.toggle("is-offline", !online);
    elements.connectionText.textContent = message || (online ? "API connected" : "API unavailable");
  }

  function showToast(message, isError = false) {
    window.clearTimeout(toastTimer);
    elements.toast.textContent = message;
    elements.toast.classList.toggle("is-error", isError);
    elements.toast.classList.add("is-visible");
    toastTimer = window.setTimeout(() => elements.toast.classList.remove("is-visible"), 3200);
  }

  function money(value) {
    const amount = Number(value) || 0;
    return `$${amount.toFixed(amount > 0 && amount < 0.001 ? 6 : 4)}`;
  }

  function tierLabel(tierId) {
    return TIERS.find((tier) => tier.id === tierId)?.label || tierId || "—";
  }

  function updateStats(finops, circuits) {
    if (finops) {
      elements.tasksRouted.textContent = Number(finops.total_tasks || 0).toLocaleString();
      elements.actualSpend.textContent = money(finops.actual_cost_usd);
      elements.baselineSpend.textContent = money(finops.baseline_frontier_cost_usd);
      elements.savedSpend.textContent = money(finops.saved_usd);
      elements.savingsPct.textContent = `${Number(finops.savings_pct || 0).toLocaleString()}%`;
    }
    if (circuits) {
      const openCount = Object.values(circuits).filter((state) => state.open).length;
      elements.openCircuits.textContent = String(openCount);
    }
  }

  function renderCircuits(circuits = {}) {
    const availableTiers = TIERS.filter((tier) => Object.hasOwn(circuits, tier.id));
    elements.circuitList.replaceChildren();
    if (!availableTiers.length) {
      elements.circuitList.innerHTML = '<div class="empty-state">No circuit data available.</div>';
      return;
    }

    availableTiers.forEach((tier) => {
      const state = circuits[tier.id] || {};
      const row = document.createElement("div");
      row.className = "circuit-row";
      const name = document.createElement("span");
      name.className = "circuit-tier";
      name.textContent = tier.label;
      const status = document.createElement("span");
      status.className = "circuit-state";
      if (state.auth_blocked) {
        status.classList.add("is-auth");
        status.textContent = "AUTH_BLOCKED";
      } else if (state.open) {
        status.classList.add("is-open");
        status.textContent = "OPEN";
      } else {
        status.textContent = "CLOSED";
      }
      row.append(name, status);
      elements.circuitList.append(row);
    });
  }

  function renderRecent(decisions = []) {
    elements.recentActivity.replaceChildren();
    if (!decisions.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 7;
      cell.className = "empty-state";
      cell.textContent = "No routed tasks yet.";
      row.append(cell);
      elements.recentActivity.append(row);
      return;
    }

    decisions.slice().reverse().slice(0, 8).forEach((decision) => {
      const row = document.createElement("tr");
      const values = [
        decision.task_id || "—",
        tierLabel(decision.selected_tier),
        `${decision.provider || "—"} / ${decision.model || "—"}`,
        String(decision.fallback_hops ?? 0),
        `${decision.latency_ms ?? 0} ms`,
        decision.status || "—",
        money(decision.estimated_cost_usd),
      ];
      values.forEach((value, index) => {
        const cell = document.createElement("td");
        cell.textContent = value;
        if (index === 5) {
          cell.className = "table-status";
          if (decision.status === "FAILED" || decision.status === "AUTH_REQUIRED") cell.classList.add("is-bad");
          if (decision.status === "CIRCUIT_OPEN") cell.classList.add("is-open");
        }
        row.append(cell);
      });
      elements.recentActivity.append(row);
    });
  }

  async function loadTelemetry() {
    try {
      const payload = await apiRequest("telemetry", { method: "GET" });
      updateStats(payload.finops, payload.circuits);
      renderCircuits(payload.circuits);
      renderRecent(payload.recent_decisions);
      elements.updatedAt.textContent = `Updated ${new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" }).format(new Date())}`;
      setConnection(true);
      return payload;
    } catch (error) {
      setConnection(false);
      elements.updatedAt.textContent = `Telemetry unavailable · ${error.message}`;
      return null;
    }
  }

  function candidateOrder(complexity) {
    if (complexity === "high") return ["frontier_cloud", "overflow_free", "fast_cloud", "local_fallback"];
    if (complexity === "medium") return ["fast_cloud", "overflow_free", "frontier_cloud", "local_fallback"];
    return TIERS.map((tier) => tier.id);
  }

  function renderRoute(decision, complexity) {
    const order = candidateOrder(complexity);
    const errors = decision.metadata?.errors_before_success || decision.metadata?.errors || [];
    const selectedIndex = decision.status === "DONE" ? order.indexOf(decision.selected_tier) : -1;
    elements.routeMap.replaceChildren();
    elements.routeCaption.textContent = `${order.length} candidate tiers · ${String(complexity).toUpperCase()} complexity`;

    order.forEach((id, index) => {
      const tier = TIERS.find((item) => item.id === id);
      const error = errors.find((item) => String(item).startsWith(`${id}:`));
      let stateText = "Standby";
      let stateClass = "is-muted";
      if (decision.status === "DONE" && id === decision.selected_tier) {
        stateText = "Selected · response received";
        stateClass = "is-current";
      } else if (error) {
        const detail = String(error).slice(id.length + 1).trim();
        if (detail.includes("429")) {
          stateText = "429 · failover";
          stateClass = "is-fallback";
        } else if (detail.includes("CIRCUIT_OPEN") || detail.includes("AUTH_REQUIRED")) {
          stateText = detail.includes("AUTH_REQUIRED") ? "Auth blocked" : "Circuit open";
          stateClass = "is-error";
        } else {
          stateText = "Provider error · failover";
          stateClass = "is-fallback";
        }
      } else if (decision.status === "FAILED" && decision.selected_tier === id && decision.metadata?.error) {
        stateText = decision.metadata.error.includes("HTTP 400") ? "400 · fail-fast" : "Request blocked";
        stateClass = "is-error";
      } else if (selectedIndex >= 0 && index < selectedIndex) {
        stateText = "Skipped";
        stateClass = "is-muted";
      } else if (selectedIndex >= 0 && index > selectedIndex) {
        stateText = "Not needed";
        stateClass = "is-muted";
      }

      const card = document.createElement("div");
      card.className = `tier-card ${stateClass}`;
      const name = document.createElement("span");
      name.className = "tier-name";
      name.textContent = tier.label;
      const provider = document.createElement("span");
      provider.className = "tier-provider";
      provider.textContent = tier.provider;
      const state = document.createElement("span");
      state.className = "tier-state";
      state.textContent = stateText;
      card.append(name, provider, state);
      elements.routeMap.append(card);
    });
  }

  function renderDecision(decision, complexity) {
    const isDone = decision.status === "DONE";
    const badgeClass = isDone ? "is-done" : decision.status === "CIRCUIT_OPEN" ? "is-open" : "is-failed";
    elements.resultTitle.textContent = isDone ? "Task completed" : "Task not completed";
    elements.resultBadge.textContent = decision.status || "UNKNOWN";
    elements.resultBadge.className = `badge ${badgeClass}`;
    elements.resultModel.textContent = isDone ? `${decision.provider} / ${decision.model}` : `${tierLabel(decision.selected_tier)} · ${decision.provider || "no provider"}`;
    elements.resultOutput.textContent = decision.output || decision.metadata?.error || decision.metadata?.errors?.join(" · ") || "The router did not return an output.";
    elements.resultOutput.classList.toggle("result-placeholder", false);

    const chips = [
      `fallback hops: ${decision.fallback_hops ?? 0}`,
      `tokens: ${decision.tokens_in || 0} in / ${decision.tokens_out || 0} out`,
      `latency: ${decision.latency_ms || 0} ms`,
      `cost: ${money(decision.estimated_cost_usd)}`,
    ];
    elements.resultMeta.replaceChildren();
    chips.forEach((label) => {
      const chip = document.createElement("span");
      chip.className = "meta-chip";
      chip.textContent = label;
      elements.resultMeta.append(chip);
    });
    elements.decisionJson.textContent = JSON.stringify(decision, null, 2);
    renderRoute(decision, complexity);
  }

  function makeTaskId() {
    return window.crypto?.randomUUID ? window.crypto.randomUUID() : `task-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
  }

  async function submitTask(event, marker = "") {
    event?.preventDefault();
    if (requestInProgress) return;
    const prompt = elements.prompt.value.trim();
    const maxTokens = Number(elements.maxTokens.value);
    if (!prompt) {
      showToast("Enter a prompt before routing a task.", true);
      elements.prompt.focus();
      return;
    }
    if (!Number.isInteger(maxTokens) || maxTokens < 1 || maxTokens > 8192) {
      showToast("Maximum output tokens must be between 1 and 8192.", true);
      elements.maxTokens.focus();
      return;
    }

    const taskId = makeTaskId();
    const taskPrompt = marker ? `${prompt}\n\n${marker}` : prompt;
    const complexity = elements.complexity.value;
    requestInProgress = true;
    elements.runButton.disabled = true;
    elements.simulate429Button.disabled = true;
    elements.simulate400Button.disabled = true;
    elements.runButton.innerHTML = '<span class="icon" aria-hidden="true">…</span> Routing task';
    try {
      const payload = await apiRequest("route", {
        method: "POST",
        body: JSON.stringify({
          task_id: taskId,
          idempotency_key: taskId,
          prompt: taskPrompt,
          complexity,
          max_tokens: maxTokens,
        }),
      });
      renderDecision(payload.decision, complexity);
      if (payload.finops) updateStats(payload.finops, null);
      setConnection(true);
      await loadTelemetry();
      showToast(payload.decision?.status === "DONE" ? "Task routed successfully." : `Router returned ${payload.decision?.status || "a result"}.`, payload.decision?.status !== "DONE");
    } catch (error) {
      setConnection(false);
      elements.resultTitle.textContent = "Could not reach the router";
      elements.resultBadge.textContent = "API ERROR";
      elements.resultBadge.className = "badge is-failed";
      elements.resultModel.textContent = API_BASE || "same-origin API";
      elements.resultOutput.textContent = error.message;
      elements.resultOutput.classList.remove("result-placeholder");
      showToast(error.message, true);
    } finally {
      requestInProgress = false;
      elements.runButton.disabled = false;
      elements.simulate429Button.disabled = false;
      elements.simulate400Button.disabled = false;
      elements.runButton.innerHTML = '<span aria-hidden="true">▶</span> Route task';
    }
  }

  async function setCircuit(action, tier) {
    elements.tripButton.disabled = true;
    elements.resetButton.disabled = true;
    try {
      const payload = await apiRequest("simulate-outage", {
        method: "POST",
        body: JSON.stringify({ action, tier }),
      });
      renderCircuits(payload.circuits);
      updateStats(null, payload.circuits);
      await loadTelemetry();
      showToast(action === "trip" ? `${tierLabel(tier)} circuit tripped.` : tier === "all" ? "All circuits reset." : `${tierLabel(tier)} circuit reset.`);
    } catch (error) {
      setConnection(false);
      showToast(error.message, true);
    } finally {
      elements.tripButton.disabled = false;
      elements.resetButton.disabled = false;
    }
  }

  elements.apiEndpoint.value = API_BASE;
  elements.apiEndpoint.addEventListener("change", updateApiBase);
  elements.routeForm.addEventListener("submit", submitTask);
  elements.refreshButton.addEventListener("click", loadTelemetry);
  elements.tripButton.addEventListener("click", () => setCircuit("trip", "fast_cloud"));
  elements.resetButton.addEventListener("click", () => setCircuit("reset", "all"));
  elements.simulate429Button.addEventListener("click", (event) => submitTask(event, FAILURE_MARKERS.force_429));
  elements.simulate400Button.addEventListener("click", (event) => submitTask(event, FAILURE_MARKERS.force_400));

  renderRoute({ status: "READY", metadata: {} }, elements.complexity.value);
  loadTelemetry();
  window.setInterval(() => {
    if (!document.hidden) loadTelemetry();
  }, 15000);
})();