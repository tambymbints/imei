(() => {
  const base = window.IMEI_APP.basePath;
  const $ = (selector, parent = document) => parent.querySelector(selector);
  const $$ = (selector, parent = document) => [...parent.querySelectorAll(selector)];
  const state = { mode: "qwerty", inventoryTimer: null, simTimer: null, inventoryFilter: "all", simFilter: "all", simSort: { key: "iccid", direction: "asc" }, sims: [], inventory: [], pendingSimSwaps: [], selectedSimIds: new Set(), editedSimIds: new Set(), selectedEquipmentSims: new Map(), selectedSimEquipments: new Map(), selectedSwapCards: new Map(), pendingBatchAction: null, iccidImportFile: null, iccidImportCandidates: [], lotItems: [], lotScanBusy: false, simLotItems: [], simLotBusy: false };
  const formatDate = new Intl.DateTimeFormat("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric" });

  function showToast(message, type = "success") {
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    $("#toast-stack").appendChild(toast);
    setTimeout(() => toast.remove(), 3600);
  }

  function updateSimSortHeaders() {
    $$("[data-sim-sort]").forEach((button) => {
      const active = button.dataset.simSort === state.simSort.key;
      const direction = active ? state.simSort.direction : "";
      button.closest("th").setAttribute(
        "aria-sort",
        active ? (direction === "asc" ? "ascending" : "descending") : "none",
      );
      button.querySelector(".sim-sort-indicator").textContent = active
        ? (direction === "asc" ? "↑" : "↓")
        : "↕";
      button.setAttribute(
        "aria-label",
        `Trier par ${button.dataset.simSortLabel}${active ? (direction === "asc" ? " par ordre croissant" : " par ordre décroissant") : ""}`,
      );
    });
  }

  function beep(type = "success") {
    try {
      const context = new (window.AudioContext || window.webkitAudioContext)();
      const oscillator = context.createOscillator();
      const gain = context.createGain();
      oscillator.frequency.value = type === "success" ? 740 : 180;
      oscillator.type = type === "success" ? "sine" : "square";
      gain.gain.setValueAtTime(0.035, context.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, context.currentTime + .14);
      oscillator.connect(gain).connect(context.destination);
      oscillator.start();
      oscillator.stop(context.currentTime + .14);
    } catch (_) {}
  }

  function setStatus(message, type = "") {
    const box = $("#scan-status");
    box.className = `scan-status ${type}`;
    $(".status-symbol", box).textContent = type === "success" ? "✓" : type === "error" ? "!" : "i";
    box.lastElementChild.textContent = message;
  }

  function setLotStatus(message, type = "", liveLabel = "") {
    const box = $("#lot-scan-status");
    box.className = `scan-status ${type}`;
    $(".status-symbol", box).textContent = type === "success" ? "✓" : type === "error" ? "!" : "i";
    box.lastElementChild.textContent = message;
    const panel = $("#lot-live-panel");
    if (!panel) return;
    panel.dataset.state = type || "idle";
    const label = liveLabel || (type === "success" ? "IDENTIFIANT ENREGISTRÉ" : type === "error" ? "SCAN À VÉRIFIER" : "PRÊT À SCANNER");
    $("#lot-live-label").textContent = label;
    $("#lot-live-message").textContent = message;
    $("#lot-live-count").textContent = state.lotItems.length;
  }

  function selectedMode() {
    return $('input[name="keyboard-mode"]:checked')?.value || "qwerty";
  }

  function renderResult(payload) {
    const card = $("#result-card");
    if (payload.found) {
      if (payload.kind === "sim") {
        const sim = payload.sim;
        const equipment = sim.equipment;
        card.className = "card result-card found";
        card.innerHTML = `<div class="result-top"><span class="card-label">RÉSULTAT DU SCAN</span><span class="result-badge">SIM TROUVÉE</span></div>
          <div class="found-result"><div><span class="label">NUMÉRO DE TÉLÉPHONE</span><strong class="sim-value">${escapeHtml(sim.sim_number || "Pas encore attribué")}</strong></div>
          <div><span class="label">GPS ASSOCIÉ</span><strong>${escapeHtml(equipment?.additional_number || (equipment ? "Sans étiquette" : "Aucun GPS lié"))}</strong></div>
          <div><span class="label">ICCID SCANNÉ</span><strong class="imei-value">${escapeHtml(sim.iccid)}</strong></div>
          <div><span class="label">ÉTAT DE LA SIM</span><strong class="imei-value">${escapeHtml(sim.status_label)}</strong></div>
          <div class="found-meta"><span>${equipment ? `IMEI / S/N : ${escapeHtml(equipment.imei)}` : "Cette carte n’est pas associée à un GPS."}</span><span>${equipment ? `Lot : ${escapeHtml(equipment.lot_name)}` : "Aucune association modifiée"}</span></div></div>`;
        setStatus(equipment
          ? `SIM trouvée — associée au GPS ${equipment.additional_number || equipment.imei}`
          : `SIM trouvée — ${sim.status_label}, sans GPS associé`, "success");
        beep("success");
        return;
      }
      const e = payload.equipment;
      card.className = "card result-card found";
      card.innerHTML = `<div class="result-top"><span class="card-label">RÉSULTAT DU SCAN</span><span class="result-badge">ÉQUIPEMENT TROUVÉ</span></div>
        <div class="found-result"><div><span class="label">NUMÉRO D’ÉTIQUETTE</span><strong>${escapeHtml(e.additional_number || "NON ATTRIBUÉ")}</strong></div>
        <div><span class="label">SIM ASSOCIÉE</span><strong class="sim-value">${escapeHtml(e.sim_number || "Sans SIM")}</strong>${e.sim_iccid ? `<small class="iccid-value">ICCID : ${escapeHtml(e.sim_iccid)}</small>` : ""}</div>
        <div><span class="label">IDENTIFIANT SCANNÉ</span><strong class="imei-value">${escapeHtml(e.imei)}</strong></div>
        <div class="found-meta"><span>Lot : ${escapeHtml(e.lot_name)}</span><span>Scans vérifiés : ${e.scan_count}</span></div></div>`;
      setStatus(`Correspondance trouvée — ${e.additional_number || "équipement sans numéro"}`, "success");
      beep("success");
    } else {
      card.className = "card result-card not-found";
      card.innerHTML = `<div class="result-top"><span class="card-label">RÉSULTAT DU SCAN</span><span class="result-badge">${payload.status === "invalid" ? "SCAN INVALIDE" : "NON TROUVÉ"}</span></div>
        <div class="not-found-result"><div><strong>${payload.status === "invalid" ? "Code non reconnu" : payload.kind === "sim" ? "ICCID introuvable" : "Identifiant introuvable"}</strong><span>${escapeHtml(payload.message || "Cet identifiant n’est pas encore enregistré.")}</span></div></div>`;
      setStatus(payload.message || "Identifiant introuvable dans l’inventaire.", "error");
      beep("error");
    }
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[char]));
  }

  async function fetchJson(url, options) {
    const headers = new Headers(options?.headers || {});
    const operator = $("#operator-name")?.value.trim();
    if (operator) headers.set("X-Operator", operator);
    const response = await fetch(url, { ...options, headers });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "La demande n’a pas abouti.");
    return data;
  }

  async function loadSimCatalog() {
    const data = await fetchJson(`${base}/sim`);
    state.sims = data.items;
    return data.items;
  }

  function simOptionLabel(sim) {
    return `${sim.sim_number || "Carte vierge"} · ICCID ${sim.iccid || "inconnu"}`;
  }

  function setInlineError(id, message = "") {
    const element = $(`#${id}`);
    if (!element) return;
    element.textContent = message;
    element.classList.toggle("visible", Boolean(message));
  }

  async function refreshDashboard() {
    const response = await fetch(`${base}/dashboard`);
    const data = await response.json();
    $("#metric-equipment").textContent = data.total_equipment;
    $("#metric-lots").textContent = data.total_lots;
    $("#metric-sims").textContent = data.assigned_sims;
    $("#metric-equipment-without-sim").textContent = data.equipment_without_sim;
    $("#metric-sim-stock").textContent = data.available_sims;
    const stockBreakdown = `${data.available_blank_sims} vierges · ${data.available_swappable_sims} à remplacer · ${data.available_unassigned_active_sims} actives sans GPS`;
    $("#metric-sim-stock-breakdown").textContent = stockBreakdown;
    $("#open-sim-stock").setAttribute("aria-label", `Afficher les ${data.available_sims} SIM en stock : ${stockBreakdown}`);
    $("#metric-sim-no-number").textContent = data.sims_without_number;
    $("#metric-scanned").textContent = data.scanned_equipment;
    $("#metric-sim-total").textContent = data.total_sims;
    $("#latest-scan-label").textContent = data.latest_scan
      ? `dernier : ${data.latest_scan.additional_number || data.latest_scan.imei}`
      : "aucun scan récent";
  }

  async function showPreparedLots() {
    const dialog = $("#lots-dialog");
    const content = $("#lots-dialog-content");
    content.innerHTML = `<p class="history-empty">Chargement des lots…</p>`;
    dialog.showModal();
    try {
      const { lots } = await fetchJson(`${base}/lots`);
      content.innerHTML = lots.length
        ? `<div class="table-wrap"><table class="inventory-table"><thead><tr><th>Lot</th><th>Code de départ</th><th>Équipements</th><th>Dernière réception</th></tr></thead><tbody>${lots.map((lot) => `<tr><td>${escapeHtml(lot.name)}</td><td>${escapeHtml(lot.start_code)}</td><td>${escapeHtml(lot.equipment_count)}</td><td>${escapeHtml(lot.latest_equipment || "—")}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="history-empty">Aucun lot préparé pour le moment.</p>`;
    } catch (error) {
      content.innerHTML = `<p class="history-empty" role="alert">${escapeHtml(error.message)}</p>`;
    }
  }

  async function scan(event) {
    event.preventDefault();
    const input = $("#scan-input");
    const raw = input.value.trim();
    if (!raw) return;
    try {
      const response = await fetch(`${base}/scan`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ raw, mode: state.mode }) });
      const data = await response.json();
      renderResult(data);
      if (data.found && data.kind !== "sim") refreshDashboard().catch(() => {});
    } catch {
      setStatus("Impossible de joindre le serveur. Vérifiez la connexion puis réessayez.", "error");
      beep("error");
    } finally {
      input.select();
    }
  }

  function switchView(view, updateUrl = true) {
    $$(".nav-item").forEach((item) => item.classList.toggle("is-active", item.dataset.view === view));
    $$(".view").forEach((item) => item.classList.toggle("is-visible", item.id === `view-${view}`));
    $("#page-context").textContent = { scanner: "Scanner & vérifier", lot: "Préparer un lot", inventory: "Inventaire", sim: "Gestion SIM", swaps: "Swaps SIM" }[view];
    if (updateUrl) {
      const path = view === "sim" ? "/sim" : view === "swaps" ? "/swaps" : "/";
      if (window.location.pathname !== path) window.history.pushState({}, "", path);
    }
    if (view === "scanner") setTimeout(() => $("#scan-input").focus(), 50);
    if (view === "inventory") loadInventory();
    if (view === "lot") Promise.all([
      loadSimCatalog(),
      fetchJson(`${base}/inventory?limit=500`).then((data) => { state.inventory = data.items; }),
    ]).then(renderLotItems).catch((error) => showToast(error.message, "error"));
    if (view === "sim") {
      loadSimCards();
      setTimeout(() => $("#sim-lot-scan-input").focus(), 50);
    }
    if (view === "swaps") Promise.all([loadSwapQueue(), loadSwapHistory()]);
  }

  async function loadInventory() {
    try {
      const search = $("#inventory-search").value.trim();
      const [data] = await Promise.all([
        fetchJson(`${base}/inventory?search=${encodeURIComponent(search)}&limit=500`),
        loadSimCatalog(),
      ]);
      state.inventory = data.items;
      const availableAssignmentIds = new Set(state.sims
        .filter((sim) => sim.status === "active" && sim.sim_number && !sim.equipment_id)
        .map((sim) => sim.id));
      for (const [equipmentId, simId] of state.selectedEquipmentSims) {
        if (
          !data.items.some((item) => item.id === equipmentId && !item.sim_number) ||
          !availableAssignmentIds.has(simId)
        ) state.selectedEquipmentSims.delete(equipmentId);
      }
      const visibleItems = data.items.filter((item) => {
        if (state.inventoryFilter === "with_sim") return Boolean(item.sim_number);
        if (state.inventoryFilter === "without_sim") return !item.sim_number;
        if (state.inventoryFilter === "scanned") return Boolean(item.last_scan_at);
        return true;
      });
      const body = $("#inventory-body");
      $("#inventory-count").textContent = `${visibleItems.length} équipement${visibleItems.length > 1 ? "s" : ""}`;
      body.innerHTML = visibleItems.map((item) => {
        const current = item.sim_number
          ? state.sims.find((sim) => sim.sim_number && sim.sim_number === item.sim_number)
          : null;
        const validCurrent = current && current.sim_number &&
          (current.status === "active" || current.status === "swappable") &&
          (!current.equipment_id || current.equipment_id === item.id);
        const invalidAssignment = Boolean(item.sim_number && !validCurrent);
        const choices = state.sims.filter((sim) =>
          sim.sim_number &&
          (sim.status === "active" || (sim.id === current?.id && sim.status === "swappable")) &&
          (!sim.equipment_id || sim.equipment_id === item.id) &&
          (sim.id === state.selectedEquipmentSims.get(item.id) ||
            ![...state.selectedEquipmentSims.entries()].some(([otherEquipmentId, selectedSimId]) =>
              otherEquipmentId !== item.id && selectedSimId === sim.id))
        );
        const selectedSimId = state.selectedEquipmentSims.get(item.id) || current?.id;
        const options = [`<option value="" ${!current ? "selected" : ""}>Sans SIM</option>`, ...choices.map((sim) =>
          `<option value="${sim.id}" ${sim.id === selectedSimId ? "selected" : ""}>${escapeHtml(simOptionLabel(sim))}${sim.equipment_id && sim.equipment_id !== item.id ? " — déjà affectée" : ""}</option>`
        )].join("");
        const simControl = invalidAssignment
          ? `<small class="inventory-sim-warning">Association invalide : cette SIM n’est pas une ligne active disponible.</small><button type="button" class="sim-unlink-btn" data-clear-sim-id="${item.id}">Retirer l’association</button>`
          : `<div class="inventory-sim-editor"><select class="inventory-sim-select" data-sim-id="${item.id}" aria-label="SIM associée à ${escapeHtml(item.imei)}">${options}</select><button type="button" class="sim-save-btn inventory-sim-save" data-save-sim-id="${item.id}" aria-label="Lier une SIM à ${escapeHtml(item.imei)}" title="Enregistrer l’association">Lier</button></div>`;
        return `<tr ${!item.sim_number && !invalidAssignment ? 'data-bulk-assignable="true"' : ""}><td>${escapeHtml(item.additional_number || "—")}</td><td>${escapeHtml(item.imei)}</td><td>${simControl}</td><td>${escapeHtml(item.lot_name)}</td><td>${escapeHtml(item.last_scan_at || "Jamais")}</td><td><button class="delete-btn" data-delete-id="${item.id}" title="Supprimer">×</button></td></tr>`;
      }).join("");
      $("#inventory-empty").classList.toggle("visible", visibleItems.length === 0);
      updateInventoryBulkControls();
      setInlineError("inventory-error");
      $$("[data-sim-id]", body).forEach((select) => select.addEventListener("change", () => {
        const equipmentId = Number(select.dataset.simId);
        const simId = Number(select.value);
        if (simId && !state.inventory.find((item) => item.id === equipmentId)?.sim_number) {
          state.selectedEquipmentSims.set(equipmentId, simId);
        } else {
          state.selectedEquipmentSims.delete(equipmentId);
        }
        updateInventoryBulkSimOptions();
        updateInventoryBulkControls();
      }));
      $$("[data-delete-id]", body).forEach((button) => button.addEventListener("click", () => deleteEquipment(button.dataset.deleteId)));
      $$("[data-save-sim-id]", body).forEach((button) => {
        const select = $(`[data-sim-id="${button.dataset.saveSimId}"]`, body);
        button.addEventListener("click", () => saveEquipmentSim(button.dataset.saveSimId, select));
      });
      $$("[data-clear-sim-id]", body).forEach((button) =>
        button.addEventListener("click", () => clearInvalidSimAssignment(button.dataset.clearSimId))
      );
    } catch (error) { setInlineError("inventory-error", error.message); }
  }

  function updateInventoryBulkControls() {
    const count = state.selectedEquipmentSims.size;
    $("#inventory-bulk-toolbar").hidden = count < 2;
    $("#inventory-selected-count").textContent = `${count} paire${count === 1 ? "" : "s"} prête${count === 1 ? "" : "s"}`;
    $("#inventory-bulk-assign").textContent = `Lier les ${count} GPS`;
    $("#inventory-clear-selection").disabled = count === 0;
    $$("[data-save-sim-id]", $("#inventory-body")).forEach((button) => {
      button.hidden = count > 1;
    });
    $(".inventory-card").classList.toggle("is-bulk-mode", count > 1);
  }

  function updateInventoryBulkSimOptions() {
    const selects = $$("[data-sim-id]", $("#inventory-body"));
    for (const select of selects) {
      const equipmentId = Number(select.dataset.simId);
      const selectedSimId = state.selectedEquipmentSims.get(equipmentId);
      const reservedByOthers = new Set(
        [...state.selectedEquipmentSims.entries()]
          .filter(([otherEquipmentId]) => otherEquipmentId !== equipmentId)
          .map(([, simId]) => simId),
      );
      for (const option of select.options) {
        if (!option.value) continue;
        option.disabled = reservedByOthers.has(Number(option.value));
      }
      if (selectedSimId && !select.querySelector(`option[value="${selectedSimId}"]:not(:disabled)`)) {
        state.selectedEquipmentSims.delete(equipmentId);
        select.value = "";
      } else {
        select.value = selectedSimId ? String(selectedSimId) : "";
      }
    }
  }

  function previewBulkAssignments() {
    const assignments = [...state.selectedEquipmentSims].map(([equipmentId, simId]) => {
      const equipment = state.inventory.find((item) => item.id === equipmentId);
      const sim = state.sims.find((item) => item.id === simId);
      if (!equipment || !simId || !sim) {
        throw new Error(`Choisissez une ligne active pour chaque GPS sélectionné (${equipment?.additional_number || equipment?.imei || equipmentId}).`);
      }
      return {
        equipment_id: equipment.id,
        sim_id: sim.id,
        equipment_label: equipment.additional_number || equipment.imei,
        sim_label: simOptionLabel(sim),
      };
    });
    if (new Set(assignments.map((item) => item.sim_id)).size !== assignments.length) {
      throw new Error("Choisissez une SIM différente pour chaque GPS.");
    }
    openBulkPreview(
      "Associer plusieurs GPS et SIM",
      "Vérifiez chaque association. Le serveur contrôlera à nouveau toutes les lignes avant d’enregistrer le lot.",
      ["GPS", "Ligne SIM", "ICCID"],
      assignments.map((item) => [item.equipment_label, item.sim_label, state.sims.find((sim) => sim.id === item.sim_id)?.iccid || "—"]),
      { type: "assign", assignments: assignments.map(({ equipment_id, sim_id }) => ({ equipment_id, sim_id })) },
    );
  }

  function openBulkPreview(title, description, headers, rows, action) {
    $("#bulk-preview-title").textContent = title;
    $("#bulk-preview-content").innerHTML = `<p>${escapeHtml(description)}</p><div class="table-wrap"><table class="inventory-table"><thead><tr>${headers.map((header) => `<th>${escapeHtml(header)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell || "—")}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="history-caption">${rows.length} opération${rows.length === 1 ? "" : "s"} seront enregistrées ensemble. En cas d’erreur, aucune ligne ne sera modifiée.</p>`;
    state.pendingBatchAction = action;
    $("#bulk-preview-dialog").showModal();
  }

  async function submitBulkAction() {
    const action = state.pendingBatchAction;
    if (!action) return;
    const endpoint = {
      assign: `${base}/equipment/sims/bulk`,
      swap: `${base}/sim/swaps/bulk`,
      "sim-update": `${base}/sim/bulk/update`,
    }[action.type];
    const payload = action.type === "assign"
      ? { assignments: action.assignments }
      : action.type === "swap"
        ? { swaps: action.swaps }
        : { updates: action.updates };
    const button = $("#bulk-preview-confirm");
    button.disabled = true;
    try {
      const result = await fetchJson(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      $("#bulk-preview-dialog").close();
      state.pendingBatchAction = null;
      if (action.type === "assign") {
        state.selectedEquipmentSims.clear();
        state.selectedSimEquipments.clear();
        showToast(`${result.updated} association${result.updated === 1 ? "" : "s"} enregistrée${result.updated === 1 ? "" : "s"}${result.unchanged ? `, ${result.unchanged} déjà en place` : ""}.`);
        await Promise.all([loadInventory(), loadSimCards(), refreshDashboard()]);
      } else if (action.type === "swap") {
        state.selectedSimIds.clear();
        state.selectedSwapCards.clear();
        showToast(`${result.created} demande${result.created === 1 ? "" : "s"} de swap préparée${result.created === 1 ? "" : "s"} ; confirmez après validation de l’opérateur.`);
        await Promise.all([loadSimCards(), refreshDashboard()]);
        switchView("swaps");
      } else {
        state.selectedSimIds.clear();
        state.editedSimIds.clear();
        showToast(`${result.updated} fiche${result.updated === 1 ? "" : "s"} SIM enregistrée${result.updated === 1 ? "" : "s"}.`);
        await Promise.all([loadSimCards(), refreshDashboard()]);
      }
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  async function saveEquipmentSim(id, select) {
    try {
      const simId = select.value ? Number(select.value) : null;
      const equipment = state.inventory.find((item) => item.id === Number(id));
      if (simId && equipment?.sim_number && state.sims.find((sim) => sim.id === simId)?.sim_number !== equipment.sim_number &&
          !confirm("Cette modification remplacera la SIM actuellement associée à ce GPS. Continuer ?")) return;
      const data = await fetchJson(`${base}/equipment/${id}/sim`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_id: simId }),
      });
      state.selectedEquipmentSims.delete(Number(id));
      showToast(data.sim_number ? "SIM associée à l’équipement." : "SIM retirée de l’équipement.");
      await Promise.all([loadInventory(), loadSimCards(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function clearInvalidSimAssignment(id) {
    if (!confirm("Retirer l’association SIM invalide de ce GPS ? La fiche SIM ne sera pas supprimée.")) return;
    try {
      await fetchJson(`${base}/equipment/${id}/sim`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_id: null }),
      });
      showToast("Association retirée. Vous pouvez maintenant choisir une ligne active.");
      await Promise.all([loadInventory(), loadSimCards(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function loadSimCards() {
    try {
      const [items, inventory, pendingSwaps] = await Promise.all([
        loadSimCatalog(),
        fetchJson(`${base}/inventory?limit=500`).then((data) => data.items),
        fetchJson(`${base}/sim/swap-requests`).then((data) => data.items),
      ]);
      state.inventory = inventory;
      state.pendingSimSwaps = pendingSwaps;
      const availableEquipmentIds = new Set(inventory.filter((equipment) => !equipment.sim_number).map((equipment) => equipment.id));
      for (const [simId, equipmentId] of state.selectedSimEquipments) {
        const sim = items.find((item) => item.id === simId);
        if (!sim || sim.status !== "active" || !sim.sim_number || sim.equipment_id || !availableEquipmentIds.has(equipmentId)) {
          state.selectedSimEquipments.delete(simId);
        }
      }
      const reservedSimIds = new Set(pendingSwaps.flatMap((swap) => [swap.sim_id, swap.replacement_sim_id]));
      const iccidQuery = ($("#sim-search")?.value || "").trim().toLocaleLowerCase("fr");
      const filtered = items.filter((item) => {
        const matchesView = state.simFilter === "all"
          ? item.status !== "retired"
          : state.simFilter === "registered"
            ? true
            : state.simFilter === "available"
              ? item.status !== "retired" && !item.equipment_id && !reservedSimIds.has(item.id)
                : state.simFilter === "missing_iccid"
                  ? item.status !== "retired" && Boolean(item.sim_number) && !item.iccid
                : item.status === state.simFilter;
        return matchesView &&
          (!iccidQuery || (item.iccid || item.archived_iccid).toLocaleLowerCase("fr").includes(iccidQuery));
      });
      const statusLabels = { active: "Active", swappable: "Ligne à remplacer", blank: "Carte vierge", retired: "Ancienne carte" };
      const collator = new Intl.Collator("fr", { numeric: true, sensitivity: "base" });
      filtered.sort((left, right) => {
        const valueFor = (item) => {
          if (state.simSort.key === "gps") return item.additional_number || item.imei || "";
          if (state.simSort.key === "status") return statusLabels[item.status] || item.status;
          if (state.simSort.key === "sim_number") return item.sim_number || item.archived_sim_number || "";
          if (state.simSort.key === "iccid") return item.iccid || item.archived_iccid || "";
          return item[state.simSort.key] || "";
        };
        const leftValue = valueFor(left);
        const rightValue = valueFor(right);
        if (!leftValue || !rightValue) return leftValue ? -1 : rightValue ? 1 : left.id - right.id;
        const compared = collator.compare(leftValue, rightValue);
        return (state.simSort.direction === "asc" ? compared : -compared) || left.id - right.id;
      });
      updateSimSortHeaders();
      const body = $("#sim-body");
      const reservedReplacementIds = new Set(pendingSwaps.map((swap) => swap.replacement_sim_id));
      const lockedSimIds = new Set(pendingSwaps.flatMap((swap) => [swap.sim_id, swap.replacement_sim_id]));
      lockedSimIds.forEach((id) => state.selectedSimIds.delete(id));
      lockedSimIds.forEach((id) => state.editedSimIds.delete(id));
      items.filter((item) => item.status === "retired").forEach((item) => state.selectedSimIds.delete(item.id));
      items.filter((item) => item.status === "retired").forEach((item) => state.editedSimIds.delete(item.id));
      const availableBlankCards = items.filter((candidate) =>
        candidate.status === "blank" && !reservedReplacementIds.has(candidate.id)
      ).sort((left, right) => collator.compare(left.iccid, right.iccid) || left.id - right.id);
      const availableBlankIds = new Set(availableBlankCards.map((card) => card.id));
      for (const [simId, replacementId] of state.selectedSwapCards) {
        if (
          !items.some((item) => item.id === simId && item.status === "swappable") ||
          !availableBlankIds.has(replacementId)
        ) state.selectedSwapCards.delete(simId);
      }
      const selectableItems = filtered.filter((item) =>
        !lockedSimIds.has(item.id) && item.status !== "retired"
      );
      $("#sim-count-all").textContent = items.filter((item) => item.status !== "retired").length;
      $("#sim-count-registered").textContent = items.length;
      $("#sim-count-available").textContent = items.filter((item) =>
        item.status !== "retired" && !item.equipment_id && !reservedSimIds.has(item.id)
      ).length;
      $("#sim-count-active").textContent = items.filter((item) => item.status === "active").length;
      $("#sim-count-swappable").textContent = items.filter((item) => item.status === "swappable").length;
      $("#sim-count-blank").textContent = items.filter((item) => item.status === "blank").length;
      $("#sim-count-retired").textContent = items.filter((item) => item.status === "retired").length;
      $("#sim-count-missing-iccid").textContent = items.filter((item) =>
        item.status !== "retired" && Boolean(item.sim_number) && !item.iccid
      ).length;
      renderPendingSimSwaps();
      $("#sim-select-visible").checked = selectableItems.length > 0 &&
        selectableItems.every((item) => state.selectedSimIds.has(item.id));
      $("#sim-select-visible").indeterminate = selectableItems.some((item) => state.selectedSimIds.has(item.id)) &&
        !$("#sim-select-visible").checked;
      body.innerHTML = filtered.map((item) => {
        const pendingSwap = pendingSwaps.find((swap) =>
          swap.sim_id === item.id || swap.replacement_sim_id === item.id
        );
        const locked = Boolean(pendingSwap);
        const isReplacementLine = pendingSwap?.sim_id === item.id;
        const isReplacementCard = pendingSwap?.replacement_sim_id === item.id;
        const displayedNumber = item.status === "retired"
          ? item.archived_sim_number || "Numéro inconnu"
          : isReplacementCard ? pendingSwap.sim_number : item.sim_number;
        const displayedIccid = item.status === "retired"
          ? item.archived_iccid || "Inconnu au retrait"
          : isReplacementLine ? pendingSwap.new_iccid : item.iccid;
        const numberPreview = isReplacementCard && !item.sim_number;
        const iccidPreview = isReplacementLine && pendingSwap.new_iccid !== item.iccid;
        const selectedEquipmentId = state.selectedSimEquipments.get(item.id);
        const equipmentOptions = [`<option value="">Choisir un GPS…</option>`, ...inventory
          .filter((equipment) => !equipment.sim_number &&
            (equipment.id === selectedEquipmentId || ![...state.selectedSimEquipments.entries()]
              .some(([otherSimId, otherEquipmentId]) => otherSimId !== item.id && otherEquipmentId === equipment.id)))
          .map((equipment) => `<option value="${equipment.id}" ${equipment.id === selectedEquipmentId ? "selected" : ""}>${escapeHtml(equipment.additional_number || equipment.imei)} · ${escapeHtml(equipment.imei)}</option>`)].join("");
        const statusOptions = [["active", "Active"], ["swappable", "Ligne à remplacer"], ["blank", "Carte vierge"]]
          .map(([value, label]) => `<option value="${value}" ${item.status === value ? "selected" : ""}>${label}</option>`).join("");
        const statusControl = locked
          ? `<span class="sim-status-badge is-pending">En attente opérateur</span>`
          : item.status === "retired"
            ? `<span class="sim-status-badge is-retired">Ancienne carte</span>`
            : `<select class="sim-status-select" data-sim-status-id="${item.id}" aria-label="État de la SIM">${statusOptions}</select>`;
        const selectedReplacementId = state.selectedSwapCards.get(item.id);
        const blanks = availableBlankCards
          .filter((candidate) => candidate.id === selectedReplacementId || ![...state.selectedSwapCards.entries()]
            .some(([otherSimId, replacementId]) => otherSimId !== item.id && replacementId === candidate.id))
          .map((candidate) => `<option value="${candidate.id}" ${candidate.id === selectedReplacementId ? "selected" : ""}>${escapeHtml(candidate.iccid)}</option>`).join("");
        const swapControl = locked
          ? `<span class="sim-pending-label">Aperçu affiché</span>`
          : item.status === "swappable"
          ? availableBlankCards.length
            ? `<div class="sim-inline-swap"><select data-swap-card="${item.id}" aria-label="Carte vierge pour le numéro ${escapeHtml(item.sim_number)}" title="Choisir la carte vierge"><option value="" ${selectedReplacementId ? "" : "selected"}>Choisir une carte vierge…</option>${blanks}</select></div>`
            : `<span class="no-sim">Aucune carte vierge</span>`
          : `<span class="no-sim">Non requis</span>`;
        const gpsControl = item.status === "retired"
          ? `<span class="no-sim">${item.retirement_event_type === "swap_confirmed" ? "Ligne transférée" : "Retirée du stock"}</span>`
          : item.equipment_id
          ? `<span class="sim-assigned" title="${escapeHtml([item.additional_number, item.imei].filter(Boolean).join(" · "))}">${escapeHtml(item.additional_number || item.imei)}</span>${locked ? `<small class="sim-pending-note">Verrouillé</small>` : `<button class="sim-unlink-btn" data-unassign-sim-id="${item.id}" title="Retirer cette SIM du GPS">Retirer</button>`}`
          : item.sim_number && item.status === "active"
            ? `<div class="sim-inline-association"><select data-equipment-for-sim="${item.id}" aria-label="GPS disponible à associer">${equipmentOptions}</select><button class="sim-save-btn" data-assign-sim-id="${item.id}" title="Associer au GPS choisi">Lier</button></div>`
            : `<span class="no-sim">${item.sim_number ? "Ligne non active" : "Ajoutez un numéro"}</span>`;
        return `<tr data-sim-row="${item.id}">
          <td class="sim-select-cell"><input type="checkbox" class="sim-row-checkbox" data-select-sim="${item.id}" aria-label="Sélectionner la SIM ${escapeHtml(item.iccid || item.sim_number || item.id)}" ${state.selectedSimIds.has(item.id) ? "checked" : ""} ${locked || item.status === "retired" ? "disabled title='SIM hors service ou demande opérateur en attente'" : ""} /></td>
          <td><input class="sim-list-input${numberPreview ? " sim-projected-input" : ""}${item.status === "retired" ? " sim-retired-value" : ""}" data-sim-number-id="${item.id}" value="${escapeHtml(displayedNumber)}" placeholder="Sans numéro" aria-label="${item.status === "retired" ? item.retirement_event_type === "swap_confirmed" ? "Ancien numéro transféré" : "Ancien numéro archivé" : numberPreview ? "Aperçu du numéro de téléphone proposé" : "Numéro de téléphone"}" title="${item.status === "retired" ? item.retirement_event_type === "swap_confirmed" ? "Numéro transféré à la nouvelle SIM. Consultez l’historique pour voir l’ancien numéro." : "Ancien numéro archivé dans l’historique, il n’est plus attribué." : numberPreview ? "Aperçu uniquement — sera appliqué après confirmation opérateur. Annuler rétablit la carte vierge." : locked ? "Demande opérateur en attente" : "Numéro de téléphone"}" ${locked || item.status === "retired" ? "disabled" : ""} /></td>
          <td><input class="sim-list-input sim-iccid-input${iccidPreview ? " sim-projected-input" : ""}${item.status === "retired" ? " sim-retired-value" : ""}" data-sim-iccid-id="${item.id}" value="${escapeHtml(displayedIccid)}" placeholder="${item.status === "retired" ? "ICCID inconnu au retrait" : "Sans ICCID"}" aria-label="${item.status === "retired" ? "Ancien ICCID archivé ou inconnu" : iccidPreview ? "Aperçu du nouvel ICCID proposé" : "ICCID"}" title="${item.status === "retired" ? item.archived_iccid ? "ICCID de l’ancienne carte, archivé" : "L’ICCID de l’ancienne carte n’était pas renseigné avant le swap" : iccidPreview ? "Aperçu uniquement — sera appliqué après confirmation opérateur. Annuler conserve l’ancien ICCID." : escapeHtml(item.iccid || "ICCID inconnu")}" ${locked || item.status === "retired" ? "disabled" : item.sim_number && item.iccid ? "readonly title='Utilisez le swap pour remplacer cette carte'" : ""} /></td>
          <td>${statusControl}</td>
          <td><div class="sim-gps-cell">${gpsControl}</div></td>
          <td>${swapControl}</td>
          <td><div class="sim-row-actions">${item.status !== "retired" && !locked ? `<button class="sim-save-btn" data-save-sim-id="${item.id}" title="Enregistrer le numéro, l’ICCID et l’état">Enregistrer</button><button type="button" class="sim-retire-btn" data-retire-sim-id="${item.id}" ${item.equipment_id ? "disabled title='Retirez d’abord la SIM du GPS'" : "title='Mettre la carte hors service'"}>Retirer</button>` : ""}<button type="button" class="sim-history-btn" data-sim-history-id="${item.id}">Historique</button></div></td>
        </tr>`;
      }).join("");
      $("#sim-empty").classList.toggle("visible", filtered.length === 0);
      updateSimBulkControls();
      setInlineError("sim-error");
      $$("[data-select-sim]", body).forEach((checkbox) => checkbox.addEventListener("change", () => {
        const id = Number(checkbox.dataset.selectSim);
        if (checkbox.checked) state.selectedSimIds.add(id);
        else state.selectedSimIds.delete(id);
        updateSimBulkControls();
        updateBulkSwapCardOptions();
        const visibleBoxes = $$("[data-select-sim]", body).filter((input) => !input.disabled);
        $("#sim-select-visible").checked = visibleBoxes.length > 0 && visibleBoxes.every((input) => input.checked);
        $("#sim-select-visible").indeterminate = visibleBoxes.some((input) => input.checked) &&
          !$("#sim-select-visible").checked;
      }));
      $$("[data-save-sim-id]", body).forEach((button) => button.addEventListener("click", () => {
        const row = $(`[data-sim-row="${button.dataset.saveSimId}"]`, body);
        saveSimCard(button.dataset.saveSimId, $(`[data-sim-number-id]`, row).value,
          $(`[data-sim-iccid-id]`, row).value, $(`[data-sim-status-id]`, row).value);
      }));
      $$("[data-sim-number-id], [data-sim-iccid-id]", body).forEach((input) =>
        input.addEventListener("input", () => updateEditedSim(Number(input.closest("[data-sim-row]").dataset.simRow)))
      );
      $$("[data-sim-status-id]", body).forEach((select) =>
        select.addEventListener("change", () => updateEditedSim(Number(select.closest("[data-sim-row]").dataset.simRow)))
      );
      $$("[data-assign-sim-id]", body).forEach((button) => button.addEventListener("click", () => assignSimToEquipment(button.dataset.assignSimId, body)));
      $$("[data-unassign-sim-id]", body).forEach((button) => button.addEventListener("click", () => assignSimToEquipment(button.dataset.unassignSimId, body, true)));
      $$("[data-retire-sim-id]", body).forEach((button) => button.addEventListener("click", () => retireSimCard(button.dataset.retireSimId)));
      $$("[data-sim-history-id]", body).forEach((button) => button.addEventListener("click", () => openSimHistory(button.dataset.simHistoryId)));
      $$("[data-swap-card]", body).forEach((select) => select.addEventListener("change", () => {
        const simId = Number(select.dataset.swapCard);
        if (select.value) state.selectedSwapCards.set(simId, Number(select.value));
        else state.selectedSwapCards.delete(simId);
        updateBulkSwapCardOptions();
        updateSimBulkControls();
      }));
      $$("[data-equipment-for-sim]", body).forEach((select) => select.addEventListener("change", () => {
        const simId = Number(select.dataset.equipmentForSim);
        const equipmentId = Number(select.value);
        if (equipmentId && [...state.selectedSimEquipments.entries()]
          .some(([otherSimId, otherEquipmentId]) => otherSimId !== simId && otherEquipmentId === equipmentId)) {
          select.value = "";
          showToast("Ce GPS est déjà choisi dans une autre ligne.", "error");
          return;
        }
        if (equipmentId) state.selectedSimEquipments.set(simId, equipmentId);
        else state.selectedSimEquipments.delete(simId);
        updateSimAssignmentOptions();
        updateSimBulkControls();
      }));
      updateBulkSwapCardOptions();
      updateSimBulkControls();
    } catch (error) { setInlineError("sim-error", error.message); }
  }

  function updateSimBulkControls() {
    const count = state.selectedSimIds.size;
    const selected = [...state.selectedSimIds].map((id) => state.sims.find((item) => item.id === id));
    const editedCount = state.editedSimIds.size;
    $("#sim-selected-count").textContent = `${count} sélectionnée${count === 1 ? "" : "s"}`;
    $("#sim-bulk-save").hidden = editedCount < 2;
    $("#sim-bulk-save").textContent = `Enregistrer les ${editedCount} SIM`;
    $("#sim-bulk-status").disabled = count === 0;
    $("#sim-bulk-status-button").disabled = count === 0;
    const swapCount = state.selectedSwapCards.size;
    const swapSelectionValid = count > 0 && selected.every((item) => item?.status === "swappable");
    $("#sim-bulk-swap").disabled = swapCount === 0 && !swapSelectionValid;
    $("#sim-bulk-swap").textContent = swapCount
      ? `Préparer ${swapCount} swap${swapCount === 1 ? "" : "s"}`
      : "Préparer les swaps sélectionnés";
    $("#sim-bulk-delete").disabled = count === 0;
    $("#sim-clear-selection").disabled = count === 0 && swapCount === 0;
    const assignmentCount = state.selectedSimEquipments.size;
    $("#sim-assignment-bulk-link").hidden = assignmentCount < 2;
    $("#sim-assignment-bulk-link").textContent = `Lier les ${assignmentCount} GPS`;
    $("#sim-assignment-clear").hidden = assignmentCount === 0;
    $("#sim-assignment-selected-count").textContent = `${assignmentCount} GPS choisi${assignmentCount === 1 ? "" : "s"}`;
    $$("[data-save-sim-id]", $("#sim-body")).forEach((button) => {
      button.hidden = editedCount > 1 || swapCount > 1 ||
        state.selectedSwapCards.has(Number(button.dataset.saveSimId));
    });
    $$("[data-assign-sim-id]", $("#sim-body")).forEach((button) => {
      button.hidden = assignmentCount > 1;
    });
  }

  function updateSimAssignmentOptions() {
    $$("[data-equipment-for-sim]", $("#sim-body")).forEach((select) => {
      const simId = Number(select.dataset.equipmentForSim);
      const selectedEquipmentId = state.selectedSimEquipments.get(simId);
      const reservedEquipmentIds = new Set(
        [...state.selectedSimEquipments.entries()]
          .filter(([otherSimId]) => otherSimId !== simId)
          .map(([, equipmentId]) => equipmentId),
      );
      for (const option of select.options) {
        if (!option.value) continue;
        option.disabled = reservedEquipmentIds.has(Number(option.value));
      }
      select.value = selectedEquipmentId ? String(selectedEquipmentId) : "";
    });
  }

  function previewBulkSimAssignments() {
    const assignments = [...state.selectedSimEquipments].map(([simId, equipmentId]) => {
      const sim = state.sims.find((item) => item.id === simId);
      const equipment = state.inventory.find((item) => item.id === equipmentId);
      if (!sim || sim.status !== "active" || !sim.sim_number || !equipment || equipment.sim_number) {
        throw new Error("Une SIM ou un GPS sélectionné n’est plus disponible. Rechargez la liste avant de continuer.");
      }
      return {
        equipment_id: equipment.id,
        sim_id: sim.id,
        equipment_label: equipment.additional_number || equipment.imei,
        sim_label: sim.sim_number,
        iccid: sim.iccid,
      };
    });
    if (assignments.length < 2 || new Set(assignments.map((item) => item.equipment_id)).size !== assignments.length) {
      throw new Error("Choisissez au moins deux GPS différents, un par ligne SIM.");
    }
    openBulkPreview(
      "Associer plusieurs GPS et SIM",
      "Vérifiez chaque association avant de lier le lot. Une erreur empêchera toutes les associations.",
      ["GPS", "Ligne SIM", "ICCID"],
      assignments.map((item) => [item.equipment_label, item.sim_label, item.iccid]),
      { type: "assign", assignments: assignments.map(({ equipment_id, sim_id }) => ({ equipment_id, sim_id })) },
    );
  }

  function updateEditedSim(simId) {
    const sim = state.sims.find((item) => item.id === simId);
    const row = $(`[data-sim-row="${simId}"]`, $("#sim-body"));
    if (!sim || !row) return;
    const changed = $(`[data-sim-number-id]`, row).value.trim() !== (sim.sim_number || "") ||
      $(`[data-sim-iccid-id]`, row).value.trim() !== (sim.iccid || "") ||
      $(`[data-sim-status-id]`, row).value !== sim.status;
    if (changed) state.editedSimIds.add(simId);
    else state.editedSimIds.delete(simId);
    updateSimBulkControls();
  }

  function updateBulkSwapCardOptions() {
    const selects = $$("[data-swap-card]", $("#sim-body"));
    for (const select of selects) {
      const simId = Number(select.dataset.swapCard);
      const selectedId = state.selectedSwapCards.get(simId);
      const reservedByOthers = new Set(
        [...state.selectedSwapCards.entries()]
          .filter(([otherSimId]) => otherSimId !== simId)
          .map(([, replacementId]) => replacementId),
      );
      for (const option of select.options) {
        if (!option.value) continue;
        option.disabled = reservedByOthers.has(Number(option.value));
      }
      if (selectedId && !select.querySelector(`option[value="${selectedId}"]:not(:disabled)`)) {
        state.selectedSwapCards.delete(simId);
        select.value = "";
      } else {
        select.value = selectedId ? String(selectedId) : "";
      }
    }
  }

  function previewBulkSimSave() {
    const updates = [...state.editedSimIds].map((id) => {
      const sim = state.sims.find((item) => item.id === id);
      const row = $(`[data-sim-row="${id}"]`, $("#sim-body"));
      if (!sim || !row) {
        throw new Error("Une SIM sélectionnée n’est plus visible. Effacez la sélection et recommencez.");
      }
      return {
        sim_id: id,
        sim_number: $(`[data-sim-number-id="${id}"]`, row).value.trim(),
        iccid: $(`[data-sim-iccid-id="${id}"]`, row).value.trim(),
        status: $(`[data-sim-status-id="${id}"]`, row).value,
        old_sim_number: sim.sim_number || "",
        old_iccid: sim.iccid || "",
        old_status: sim.status,
        sim_label: sim.sim_number || sim.iccid || `SIM ${id}`,
        equipment_label: sim.additional_number || sim.imei || "Non associée",
      };
    });
    const changed = updates.filter((item) =>
      item.sim_number !== item.old_sim_number ||
      item.iccid !== item.old_iccid ||
      item.status !== item.old_status
    );
    if (!changed.length) {
      showToast("Aucune modification à enregistrer.", "error");
      return;
    }
    openBulkPreview(
      `Enregistrer ${updates.length} fiches SIM`,
      "Vérifiez les numéros, ICCID et états. Tout le lot sera contrôlé avant enregistrement ; une erreur empêchera toute modification.",
      ["Ligne", "ICCID", "État", "GPS"],
      updates.map((item) => [
        item.sim_number || item.old_sim_number || "Sans numéro",
        item.iccid || "Sans ICCID",
        { active: "Active", swappable: "À remplacer", blank: "Carte vierge" }[item.status] || item.status,
        item.equipment_label,
      ]),
      {
        type: "sim-update",
        updates: updates.map(({ sim_id, sim_number, iccid, status }) => ({ sim_id, sim_number, iccid, status })),
      },
    );
  }

  function previewBulkSwaps() {
    const simIds = state.selectedSwapCards.size
      ? [...state.selectedSwapCards.keys()]
      : [...state.selectedSimIds];
    const selected = simIds.map((id) => state.sims.find((item) => item.id === id));
    if (!selected.length || selected.some((item) => !item || item.status !== "swappable")) {
      throw new Error("Sélectionnez uniquement des lignes marquées « À remplacer ».");
    }
    const swaps = selected.map((line) => {
      const replacementId = state.selectedSwapCards.get(line.id);
      const replacement = state.sims.find((item) => item.id === replacementId);
      if (!replacement || replacement.status !== "blank" || !replacement.iccid) {
        throw new Error(`Choisissez une carte vierge pour la ligne ${line.sim_number}.`);
      }
      return {
        sim_id: line.id,
        replacement_sim_id: replacement.id,
        line_label: line.sim_number,
        old_iccid: line.iccid || "ICCID non renseigné",
        new_iccid: replacement.iccid,
      };
    });
    if (new Set(swaps.map((item) => item.replacement_sim_id)).size !== swaps.length) {
      throw new Error("Chaque ligne doit utiliser une carte vierge différente.");
    }
    openBulkPreview(
      "Préparer plusieurs swaps",
      "Ces demandes seront préparées pour l’opérateur, sans confirmer les swaps. Les associations actuelles resteront inchangées en attendant la confirmation opérateur.",
      ["Ligne à remplacer", "Ancien ICCID", "Nouvel ICCID"],
      swaps.map((item) => [item.line_label, item.old_iccid, item.new_iccid]),
      { type: "swap", swaps: swaps.map(({ sim_id, replacement_sim_id }) => ({ sim_id, replacement_sim_id })) },
    );
  }

  async function applyBulkSimStatus() {
    const simIds = [...state.selectedSimIds];
    const status = $("#sim-bulk-status").value;
    if (!simIds.length) return;
    const statusLabel = { active: "Active", swappable: "Ligne à remplacer", blank: "Carte vierge" }[status];
    if (!confirm(`Appliquer l’état « ${statusLabel} » à ${simIds.length} SIM sélectionnée${simIds.length === 1 ? "" : "s"} ?`)) return;
    try {
      const result = await fetchJson(`${base}/sim/bulk/status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_ids: simIds, status }),
      });
      state.selectedSimIds.clear();
      showToast(`État modifié pour ${result.updated} SIM.`);
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  async function deleteSelectedSimCards() {
    const simIds = [...state.selectedSimIds];
    if (!simIds.length) return;
    if (!confirm(`Supprimer définitivement ${simIds.length} SIM sélectionnée${simIds.length === 1 ? "" : "s"} ? Cette action est irréversible.`)) return;
    try {
      const result = await fetchJson(`${base}/sim/bulk/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_ids: simIds }),
      });
      state.selectedSimIds.clear();
      showToast(`${result.deleted} SIM supprimée${result.deleted === 1 ? "" : "s"}.`);
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  async function saveSimCard(id, simNumber, iccid, status) {
    try {
      await fetchJson(`${base}/sim/${id}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_number: simNumber, iccid, status }),
      });
      state.editedSimIds.delete(Number(id));
      showToast("SIM mise à jour.");
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function retireSimCard(id) {
    const sim = state.sims.find((item) => item.id === Number(id));
    if (!sim) return;
    if (!confirm(`Mettre cette carte hors service ?\n\nICCID : ${sim.iccid || "inconnu"}\nNuméro : ${sim.sim_number || "aucun"}\n\nLa SIM sera conservée dans l’historique et ne pourra plus être réactivée.`)) return;
    try {
      await fetchJson(`${base}/sim/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_number: sim.sim_number, iccid: sim.iccid, status: "retired" }),
      });
      showToast("SIM mise hors service. Son historique est conservé.");
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function openSimHistory(id) {
    const sim = state.sims.find((item) => item.id === Number(id));
    const dialog = $("#sim-history-dialog");
    const content = $("#sim-history-content");
    $("#sim-history-title").textContent = `Historique · ${sim?.iccid || sim?.archived_iccid || sim?.sim_number || sim?.archived_sim_number || `SIM ${id}`}`;
    content.innerHTML = `<p class="history-empty">Chargement de l’historique…</p>`;
    dialog.showModal();
    try {
      const data = await fetchJson(`${base}/sim/${id}/history`);
      const eventLabels = {
        created: "SIM enregistrée",
        updated: "Fiche mise à jour",
        status_changed: "État modifié",
        gps_assigned: "SIM associée au GPS",
        gps_removed: "SIM retirée du GPS",
        swap_prepared: "Swap préparé",
        swap_cancelled: "Swap annulé",
        swap_confirmed: "Swap confirmé",
        retired: "SIM mise hors service",
        card_swapped: "Carte remplacée",
      };
      const statusLabels = { active: "Active", swappable: "À remplacer", blank: "Vierge", retired: "Hors service" };
      content.innerHTML = data.items.length ? data.items.map((item) => {
        const changes = [];
        if (item.previous_sim_number !== item.sim_number &&
            (item.previous_sim_number || item.sim_number)) {
          changes.push(`Numéro : ${item.previous_sim_number || "aucun"} → ${item.sim_number || "aucun"}`);
        }
        if (item.old_iccid !== item.new_iccid && (item.old_iccid || item.new_iccid)) {
          changes.push(`ICCID : ${item.old_iccid || "aucun"} → ${item.new_iccid || "aucun"}`);
        }
        if (item.old_status !== item.new_status && (item.old_status || item.new_status)) {
          changes.push(`État : ${statusLabels[item.old_status] || item.old_status || "—"} → ${statusLabels[item.new_status] || item.new_status || "—"}`);
        }
        if (item.equipment_label || item.equipment_imei) {
          changes.push(`GPS : ${item.equipment_label || "sans étiquette"} · ${item.equipment_imei || ""}`);
        }
        if (item.details) changes.push(item.details);
        return `<article class="sim-history-entry">
          <div class="sim-history-entry-heading"><strong>${escapeHtml(eventLabels[item.event_type] || item.event_type)}</strong><time>${escapeHtml(item.created_at)}</time></div>
          <p>${changes.map(escapeHtml).join("<br>") || "Opération enregistrée"}</p>
          <small>Par ${escapeHtml(item.actor || "Opérateur local")}</small>
        </article>`;
      }).join("") : `<p class="history-empty">Aucune opération enregistrée pour cette SIM.</p>`;
    } catch (error) {
      content.innerHTML = `<p class="history-empty">${escapeHtml(error.message)}</p>`;
    }
  }

  async function assignSimToEquipment(simId, body, remove = false) {
    const select = $(`[data-equipment-for-sim="${simId}"]`, body);
    const equipmentId = !remove && select.value ? Number(select.value) : null;
    const sim = state.sims.find((item) => item.id === Number(simId));
    const target = state.inventory.find((item) => item.id === equipmentId);
    if (!equipmentId && !remove) return;
    if (remove && sim?.equipment_id &&
        !confirm(`Retirer la SIM ${sim.sim_number} du GPS ${sim.additional_number || sim.imei} ?`)) return;
    if (equipmentId && target?.sim_number && target.sim_number !== sim?.sim_number) {
      showToast("Ce GPS a déjà une SIM. Retirez-la d’abord avant d’en associer une autre.", "error");
      return;
    }
    const requestId = equipmentId || sim?.equipment_id;
    if (!requestId) return;
    try {
      await fetchJson(`${base}/equipment/${requestId}/sim`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_id: equipmentId ? Number(simId) : null }),
      });
      showToast(equipmentId ? "SIM associée au GPS." : "SIM retirée du GPS.");
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function loadSwapQueue() {
    try {
      const data = await fetchJson(`${base}/sim/swap-requests`);
      state.pendingSimSwaps = data.items;
      renderPendingSimSwaps();
    } catch (error) {
      $("#pending-sim-swaps").innerHTML = `<p class="history-empty">${escapeHtml(error.message)}</p>`;
      showToast(error.message, "error");
    }
  }

  function renderPendingSimSwaps() {
    const requests = state.pendingSimSwaps;
    const format = $("#sim-swap-export-format").value;
    const lines = requests.map((item) => format === "phone-iccid"
      ? `${item.sim_number}\t${item.new_iccid}`
      : `${item.new_iccid}\t${item.sim_number}`);
    $("#sim-swap-export").value = lines.join("\n");
    $("#copy-sim-swap-export").disabled = requests.length === 0;
    $("#sim-swap-pending-count").textContent = `${requests.length} en attente`;
    $("#pending-sim-swaps").innerHTML = requests.length
      ? requests.map((item) => `<div class="pending-swap-row" data-pending-swap="${item.id}">
          <strong>${escapeHtml(item.sim_number)}</strong>
          <span>Nouvel ICCID : ${escapeHtml(item.new_iccid)}</span>
          <small>Ancien ICCID : ${escapeHtml(item.old_iccid || "inconnu")} · préparé le ${escapeHtml(item.created_at)}</small>
          <div class="pending-swap-actions">
            <button type="button" class="sim-save-btn" data-confirm-sim-swap="${item.id}">Validée par l’opérateur</button>
            <button type="button" class="sim-delete-btn" data-cancel-sim-swap="${item.id}">Annuler</button>
          </div>
        </div>`).join("")
      : `<p class="history-empty">Aucune paire en attente. Préparez un remplacement depuis une ligne « À remplacer ».</p>`;
    $$("[data-confirm-sim-swap]", $("#pending-sim-swaps")).forEach((button) =>
      button.addEventListener("click", () => confirmSimSwap(button.dataset.confirmSimSwap))
    );
    $$("[data-cancel-sim-swap]", $("#pending-sim-swaps")).forEach((button) =>
      button.addEventListener("click", () => cancelSimSwap(button.dataset.cancelSimSwap))
    );
  }

  async function copyPendingSimPairs() {
    const output = $("#sim-swap-export");
    if (!output.value) return;
    try {
      await navigator.clipboard.writeText(output.value);
      showToast("Paires copiées. Envoyez-les à l’opérateur.");
    } catch (error) {
      output.focus();
      output.select();
      showToast("Copie automatique impossible. Le texte est sélectionné : copiez-le manuellement.", "error");
    }
  }

  async function confirmSimSwap(id) {
    const request = state.pendingSimSwaps.find((item) => item.id === Number(id));
    if (!request) return;
    if (!confirm(`Confirmer que l’opérateur a validé cette attribution ?\n\nTéléphone : ${request.sim_number}\nICCID : ${request.new_iccid}\n\nLa nouvelle SIM remplacera alors l’ancienne dans l’inventaire.`)) return;
    try {
      await fetchJson(`${base}/sim/swap-requests/${id}/confirm`, { method: "POST" });
      showToast("Attribution confirmée. La nouvelle SIM est maintenant active.");
      await Promise.all([loadSimCards(), loadSwapHistory(), loadInventory(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function cancelSimSwap(id) {
    if (!confirm("Annuler cette demande opérateur ? La ligne et la carte vierge resteront inchangées.")) return;
    try {
      await fetchJson(`${base}/sim/swap-requests/${id}`, { method: "DELETE" });
      showToast("Demande annulée. La carte vierge est de nouveau disponible.");
      await Promise.all([loadSwapQueue(), loadSimCards()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  async function loadSwapHistory() {
    try {
      const data = await fetchJson(`${base}/sim/swaps`);
      $("#swap-history-count").textContent = `${data.count} swap${data.count === 1 ? "" : "s"}`;
      $("#swap-history").innerHTML = data.items.length ? data.items.map((item) =>
        `<div class="swap-history-row"><strong>${escapeHtml(item.sim_number)}</strong><span>ICCID ${escapeHtml(item.old_iccid || "non renseigné")} → ${escapeHtml(item.new_iccid)}</span><time>${escapeHtml(item.created_at)}</time></div>`
      ).join("") : `<p class="history-empty">Aucun remplacement enregistré.</p>`;
    } catch (error) { $("#swap-history").innerHTML = `<p class="history-empty">${escapeHtml(error.message)}</p>`; }
  }

  function renderIccidImportPreview(data) {
    const result = $("#sim-iccid-import-result");
    const summary = data.summary;
    state.iccidImportCandidates = data.candidates || [];
    result.innerHTML = `<p><strong>${summary.to_complete} ICCID à compléter</strong> · ${summary.already_correct} déjà corrects · ${summary.conflicts} conflit(s) · ${summary.duplicates} doublon(s) dans le CSV · ${summary.invalid_rows} ligne(s) invalide(s) · ${summary.csv_numbers_not_found} numéro(s) absent(s) de l’application.</p>
      <p>${summary.app_numbers_without_csv_match} SIM avec numéro et sans ICCID n’ont pas de correspondance dans le fichier.</p>
      ${state.iccidImportCandidates.length ? `<div class="table-wrap"><table class="inventory-table"><thead><tr><th>Numéro SIM</th><th>ICCID à ajouter</th><th>GPS</th><th>Ligne CSV</th></tr></thead><tbody>${state.iccidImportCandidates.map((item) => `<tr><td>${escapeHtml(item.phone)}</td><td>${escapeHtml(item.iccid)}</td><td>${escapeHtml(item.equipment || "—")}</td><td>${item.line}</td></tr>`).join("")}</tbody></table></div>` : `<p>Aucune correspondance à compléter.</p>`}
      ${data.invalid_rows?.length ? `<p>${data.invalid_rows.length} première(s) ligne(s) invalide(s) seront ignorées : ${data.invalid_rows.map((item) => `ligne ${item.line}`).join(", ")}.</p>` : ""}`;
    result.hidden = false;
    $("#sim-iccid-import-apply").hidden = state.iccidImportCandidates.length === 0;
    $("#sim-iccid-import-apply").textContent = `Compléter les ${state.iccidImportCandidates.length} ICCID`;
  }

  async function previewIccidImport(event) {
    event.preventDefault();
    const file = $("#sim-iccid-import-file").files[0];
    const feedback = $("#sim-iccid-import-feedback");
    if (!file) {
      feedback.className = "form-feedback error";
      feedback.textContent = "Choisissez un fichier CSV avant de lancer l’analyse.";
      return;
    }
    state.iccidImportFile = file;
    $("#sim-iccid-import-preview").disabled = true;
    $("#sim-iccid-import-apply").hidden = true;
    feedback.className = "form-feedback";
    feedback.textContent = "Analyse du fichier et recherche des SIM sans ICCID…";
    try {
      const formData = new FormData();
      formData.set("file", file);
      const data = await fetchJson(`${base}/sim/import-iccid/preview`, { method: "POST", body: formData });
      renderIccidImportPreview(data);
      feedback.textContent = "Vérifiez les correspondances avant de compléter les fiches.";
    } catch (error) {
      state.iccidImportCandidates = [];
      $("#sim-iccid-import-result").hidden = true;
      feedback.className = "form-feedback error";
      feedback.textContent = error.message;
    } finally {
      $("#sim-iccid-import-preview").disabled = false;
    }
  }

  async function applyIccidImport() {
    if (!state.iccidImportFile || !state.iccidImportCandidates.length) return;
    const count = state.iccidImportCandidates.length;
    if (!confirm(`Compléter l’ICCID de ${count} SIM sans remplacer les ICCID déjà renseignés ?`)) return;
    const feedback = $("#sim-iccid-import-feedback");
    const button = $("#sim-iccid-import-apply");
    const formData = new FormData();
    formData.set("file", state.iccidImportFile);
    formData.set("expected_candidates", JSON.stringify(
      state.iccidImportCandidates.map(({ sim_id, iccid }) => ({ sim_id, iccid }))
    ));
    button.disabled = true;
    feedback.className = "form-feedback";
    feedback.textContent = "Complétion des fiches SIM…";
    try {
      const result = await fetchJson(`${base}/sim/import-iccid/apply`, { method: "POST", body: formData });
      feedback.className = "form-feedback success";
      feedback.textContent = `${result.updated} ICCID ajouté${result.updated === 1 ? "" : "s"}. Les valeurs existantes n’ont pas été remplacées.`;
      state.iccidImportCandidates = [];
      $("#sim-iccid-import-apply").hidden = true;
      state.editedSimIds.clear();
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) {
      feedback.className = "form-feedback error";
      feedback.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function createSimCard(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const button = $("#create-sim-button");
    const feedback = $("#sim-create-feedback");
    const simNumber = form.elements.sim_number.value.trim();
    const iccid = form.elements.iccid.value.trim();
    const status = !simNumber && iccid ? "blank" : form.elements.status.value;
    button.disabled = true;
    feedback.className = "form-feedback";
    feedback.textContent = "Enregistrement…";
    try {
      await fetchJson(`${base}/sim`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sim_number: simNumber, iccid, status }),
      });
      form.reset();
      feedback.className = "form-feedback success";
      feedback.textContent = "SIM enregistrée.";
      await Promise.all([loadSimCards(), refreshDashboard()]);
    } catch (error) {
      feedback.className = "form-feedback error";
      feedback.textContent = error.message;
    } finally { button.disabled = false; }
  }

  function setSimLotStatus(message, type = "", label = "") {
    const box = $("#sim-lot-status");
    box.className = `scan-status ${type}`;
    $(".status-symbol", box).textContent = type === "success" ? "✓" : type === "error" ? "!" : "i";
    box.lastElementChild.textContent = message;
    const panel = $("#sim-lot-live-panel");
    panel.dataset.state = type || "idle";
    $("#sim-lot-live-label").textContent = label || (type === "success" ? "SIM AJOUTÉE" : type === "error" ? "SCAN À VÉRIFIER" : "PRÊT À SCANNER");
    $("#sim-lot-live-message").textContent = message;
    $("#sim-lot-count").textContent = state.simLotItems.length;
  }

  function renderSimLotItems() {
    const body = $("#sim-lot-body");
    body.innerHTML = state.simLotItems.map((iccid, index) => `<tr>
      <td class="lot-index">${index + 1}</td>
      <td class="lot-imei">${escapeHtml(iccid)}</td>
      <td><button type="button" class="lot-remove-button" data-remove-sim-iccid="${escapeHtml(iccid)}" title="Retirer cet ICCID" aria-label="Retirer ${escapeHtml(iccid)}">×</button></td>
    </tr>`).join("");
    $("#sim-lot-empty").classList.toggle("visible", state.simLotItems.length === 0);
    $("#sim-lot-items-count").textContent = `${state.simLotItems.length} SIM scannée${state.simLotItems.length === 1 ? "" : "s"}`;
    $("#sim-lot-count").textContent = state.simLotItems.length;
    $("#save-sim-lot-button").disabled = state.simLotItems.length === 0 || state.simLotBusy;
    $$("[data-remove-sim-iccid]", body).forEach((button) => button.addEventListener("click", () => {
      state.simLotItems = state.simLotItems.filter((iccid) => iccid !== button.dataset.removeSimIccid);
      renderSimLotItems();
      $("#sim-lot-scan-input").focus();
      setSimLotStatus("SIM retirée du lot. Le champ est prêt pour le prochain scan.");
    }));
  }

  function scanSimIccid(event) {
    event.preventDefault();
    const input = $("#sim-lot-scan-input");
    const iccid = input.value.trim();
    if (!iccid || state.simLotBusy) return;
    if (!/^\d+$/.test(iccid)) {
      setSimLotStatus("ICCID invalide : seuls les chiffres sont acceptés.", "error");
      input.select();
      beep("error");
      return;
    }
    if (state.simLotItems.includes(iccid)) {
      setSimLotStatus(`Doublon détecté : ${iccid} est déjà dans ce lot.`, "error", "DOUBLON DANS LE LOT");
      input.select();
      beep("error");
      return;
    }
    state.simLotItems.push(iccid);
    renderSimLotItems();
    setSimLotStatus(`${iccid} ajouté. Scanne la prochaine carte.`, "success");
    input.value = "";
    beep("success");
  }

  async function createSimCardsBulk(event) {
    event.preventDefault();
    if (event.submitter?.id !== "save-sim-lot-button") {
      scanSimIccid(event);
      return;
    }
    if (!state.simLotItems.length || state.simLotBusy) return;
    state.simLotBusy = true;
    renderSimLotItems();
    const feedback = $("#sim-bulk-feedback");
    feedback.className = "form-feedback";
    feedback.textContent = "Enregistrement du lot de SIM…";
    try {
      const response = await fetch(`${base}/sim/bulk`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ iccids: state.simLotItems.join("\n") }),
      });
      const data = await response.json();
      if (!response.ok) {
        feedback.className = "form-feedback error";
        feedback.textContent = data.error || "Impossible d’enregistrer ces ICCID.";
        beep("error");
        return;
      }
      feedback.className = "form-feedback success";
      feedback.textContent = `${data.created} SIM enregistrée${data.created === 1 ? "" : "s"}${data.duplicates ? ` · ${data.duplicates} déjà présente${data.duplicates === 1 ? "" : "s"}` : ""}.`;
      state.simLotItems = [];
      renderSimLotItems();
      setSimLotStatus("Lot enregistré. Le champ est prêt pour un nouveau lot.", "success", "LOT ENREGISTRÉ");
      showToast("Lot de SIM enregistré.");
      loadSimCards();
      refreshDashboard();
    } catch (_) {
      feedback.className = "form-feedback error";
      feedback.textContent = "Le serveur est momentanément indisponible. Réessayez l’enregistrement.";
      beep("error");
    } finally {
      state.simLotBusy = false;
      renderSimLotItems();
      $("#sim-lot-scan-input").focus();
    }
  }

  async function deleteEquipment(id) {
    if (!confirm("Supprimer cet équipement de l’inventaire ?")) return;
    try {
      await fetchJson(`${base}/equipment/${id}`, { method: "DELETE" });
      showToast("Équipement supprimé.");
      await Promise.all([loadInventory(), loadSimCards(), refreshDashboard()]);
    } catch (error) { showToast(error.message, "error"); }
  }

  function updateLotPreview() {
    const form = $("#lot-form");
    const start = form.start_code.value.trim().toUpperCase() || "GREY0600";
    const count = state.lotItems.length;
    const simCount = state.lotItems.filter((item) => item.sim.trim()).length;
    $("#imei-count").textContent = `${count} équipement${count > 1 ? "s" : ""} scanné${count > 1 ? "s" : ""}`;
    $("#lot-live-count").textContent = count;
    $("#preview-first").textContent = start;
    $("#preview-last").textContent = incrementCode(start, Math.max(0, count - 1));
    $("#preview-copy").textContent = count ? `${count} équipement${count > 1 ? "s" : ""} recevront une numérotation séquentielle · ${simCount} SIM associée${simCount > 1 ? "s" : ""}.` : "Scannez des équipements pour voir la plage qui sera attribuée.";
    $("#create-lot-button").disabled = count === 0;
  }

  function incrementCode(code, offset) {
    const match = code.match(/(\d+)(?!.*\d)/);
    if (!match) return code;
    const number = String(Number(match[1]) + offset).padStart(match[1].length, "0");
    return code.slice(0, match.index) + number + code.slice(match.index + match[1].length);
  }

  function sortLotItems() {
    return [...state.lotItems].sort((a, b) => a.imei.localeCompare(b.imei));
  }

  function renderLotItems() {
    const body = $("#lot-items-body");
    const items = sortLotItems();
    const start = $("#lot-form").start_code.value.trim().toUpperCase() || "GREY0600";
      body.innerHTML = items.map((item, index) => {
        const usedInLot = new Set(state.lotItems.filter((candidate) => candidate !== item).map((candidate) => candidate.sim));
        const choices = state.sims.filter((sim) => sim.status === "active" && sim.sim_number &&
          (!sim.equipment_id || sim.equipment_id === item.equipmentId) &&
          (!usedInLot.has(sim.sim_number) || sim.sim_number === item.sim));
        const options = [`<option value="">Sans SIM</option>`, ...choices.map((sim) =>
          `<option value="${escapeHtml(sim.sim_number)}" ${sim.sim_number === item.sim ? "selected" : ""}>${escapeHtml(simOptionLabel(sim))}</option>`
        )].join("");
        return `<tr class="${item.simError ? "has-error" : ""}">
      <td class="lot-index">${index + 1}</td>
      <td class="lot-label">${escapeHtml(incrementCode(start, index))}</td>
      <td class="lot-imei">${escapeHtml(item.imei)}</td>
      <td><select class="lot-sim-input" data-imei="${escapeHtml(item.imei)}" aria-label="SIM associée à ${escapeHtml(item.imei)}">${options}</select></td>
      <td><button type="button" class="lot-remove-button" data-remove-imei="${escapeHtml(item.imei)}" title="Retirer cet IMEI" aria-label="Retirer ${escapeHtml(item.imei)}">×</button></td>
    </tr>`;
      }).join("");
    $("#lot-items-empty").classList.toggle("visible", items.length === 0);
    $$(".lot-sim-input", body).forEach((input) => input.addEventListener("input", () => {
      const item = state.lotItems.find((candidate) => candidate.imei === input.dataset.imei);
      if (!item) return;
      item.sim = input.value.trim();
      validateLotSims();
    }));
    $$("[data-remove-imei]", body).forEach((button) => button.addEventListener("click", () => {
      state.lotItems = state.lotItems.filter((item) => item.imei !== button.dataset.removeImei);
      renderLotItems();
      updateLotPreview();
      $("#lot-imei-input").focus();
      setLotStatus("Équipement retiré du lot. Le champ est prêt pour le prochain scan.");
    }));
    updateLotPreview();
  }

  function validateLotSims() {
    const seen = new Map();
    const duplicates = new Set();
    state.lotItems.forEach((item) => {
      item.simError = false;
      const sim = item.sim.trim();
      if (!sim) return;
      if (seen.has(sim)) {
        duplicates.add(sim);
        item.simError = true;
        seen.get(sim).simError = true;
      } else {
        seen.set(sim, item);
      }
    });
    $$(".lot-sim-input").forEach((input) => {
      const item = state.lotItems.find((candidate) => candidate.imei === input.dataset.imei);
      input.classList.toggle("input-error", Boolean(item?.simError));
      input.setAttribute("aria-invalid", item?.simError ? "true" : "false");
    });
    return [...duplicates];
  }

  async function scanLotImei(event) {
    event.preventDefault();
    const input = $("#lot-imei-input");
    const raw = input.value.trim();
    if (!raw || state.lotScanBusy) return;
    state.lotScanBusy = true;
    input.disabled = true;
    try {
      const response = await fetch(`${base}/lots/scan`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ raw, mode: state.mode }) });
      const data = await response.json();
      if (!response.ok) {
        const label = data.status === "existing" ? "DÉJÀ EN INVENTAIRE" : data.status === "invalid" ? "SCAN INVALIDE" : "SCAN REFUSÉ";
        setLotStatus(data.message || data.error || "Scan refusé.", "error", label);
        showToast(data.message || data.error || "Scan refusé.", "error");
        beep("error");
        input.select();
        return;
      }
      if (state.lotItems.some((item) => item.imei === data.imei)) {
        setLotStatus(`Doublon détecté : ${data.imei} est déjà dans ce lot.`, "error", "DOUBLON DANS LE LOT");
        showToast("Cet identifiant est déjà scanné dans le lot.", "error");
        beep("error");
        input.select();
        return;
      }
      state.lotItems.push({ imei: data.imei, sim: "", equipmentId: null });
      renderLotItems();
      setLotStatus(`${data.imei} enregistré. Scannez le prochain équipement.`, "success", "IDENTIFIANT ENREGISTRÉ");
      beep("success");
      input.value = "";
    } catch (_) {
      setLotStatus("Le serveur est momentanément indisponible. Réessayez le scan.", "error", "SERVEUR INDISPONIBLE");
      beep("error");
    } finally {
      state.lotScanBusy = false;
      input.disabled = false;
      input.focus();
    }
  }

  async function submitLot(event) {
    event.preventDefault();
    const form = event.target;
    const feedback = $("#lot-feedback");
    if (!state.lotItems.length) {
      feedback.className = "form-feedback error";
      feedback.textContent = "Scannez au moins un équipement avant de créer le lot.";
      $("#lot-imei-input").focus();
      return;
    }
    const simDuplicates = validateLotSims();
    if (simDuplicates.length) {
      feedback.className = "form-feedback error";
      feedback.textContent = `SIM en doublon dans le lot : ${simDuplicates.slice(0, 2).join(", ")}.`;
      beep("error");
      return;
    }
    feedback.className = "form-feedback";
    feedback.textContent = "Création du lot…";
    const payload = {
      name: form.name.value,
      start_code: form.start_code.value,
      mode: state.mode,
      items: sortLotItems().map(({ imei, sim }) => ({ imei, sim: sim.trim() })),
    };
    const response = await fetch(`${base}/lots`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await response.json();
    if (!response.ok) {
      feedback.className = "form-feedback error";
      feedback.textContent = data.error || "Impossible de créer le lot.";
      beep("error");
      return;
    }
    feedback.className = "form-feedback success";
    feedback.textContent = `Lot créé : ${data.count} équipement${data.count > 1 ? "s" : ""}, ${data.sim_count} SIM associée${data.sim_count > 1 ? "s" : ""}.`;
    showToast("Lot créé et numéroté avec succès.");
    beep("success");
    form.reset();
    form.start_code.value = "GREY0600";
    state.lotItems = [];
    renderLotItems();
    updateLotPreview();
    refreshDashboard().catch(() => {});
  }

  $$(".nav-item, [data-view]").forEach((button) => button.addEventListener("click", () => switchView(button.dataset.view)));
  window.addEventListener("popstate", () => switchView(
    window.location.pathname === "/sim" ? "sim" : window.location.pathname === "/swaps" ? "swaps" : "scanner",
    false,
  ));
  $$('input[name="keyboard-mode"]').forEach((radio) => radio.addEventListener("change", (event) => { state.mode = event.target.value; setStatus(state.mode === "qwerty" ? "Mode QWERTY actif — mapping scanner activé." : "Mode AZERTY actif — lecture directe.", ""); $("#scan-input").focus(); }));
  $("#scan-form").addEventListener("submit", scan);
  $("#clear-scan").addEventListener("click", () => { $("#scan-input").value = ""; $("#scan-input").focus(); setStatus("Scannez un IMEI, un S/N ou un ICCID pour afficher son association."); });
  $("#lot-form").addEventListener("submit", (event) => {
    if (event.submitter?.id === "create-lot-button") submitLot(event);
    else scanLotImei(event);
  });
  $("#clear-lot-scan").addEventListener("click", () => { $("#lot-imei-input").value = ""; $("#lot-imei-input").focus(); setLotStatus("Le champ est prêt pour le prochain scan."); });
  $("#lot-form").start_code.addEventListener("input", () => { renderLotItems(); updateLotPreview(); });
  $("#inventory-search").addEventListener("input", () => {
    state.selectedEquipmentSims.clear();
    clearTimeout(state.inventoryTimer);
    state.inventoryTimer = setTimeout(loadInventory, 220);
  });
  $("#sim-bulk-form").addEventListener("submit", createSimCardsBulk);
  $("#sim-create-form").addEventListener("submit", createSimCard);
  $("#sim-iccid-import-form").addEventListener("submit", previewIccidImport);
  $("#sim-iccid-import-file").addEventListener("change", () => {
    state.iccidImportFile = null;
    state.iccidImportCandidates = [];
    $("#sim-iccid-import-result").hidden = true;
    $("#sim-iccid-import-apply").hidden = true;
    $("#sim-iccid-import-feedback").textContent = "";
    $("#sim-iccid-import-feedback").className = "form-feedback";
  });
  $("#sim-iccid-import-apply").addEventListener("click", applyIccidImport);
  $("#sim-search").addEventListener("input", () => {
    state.selectedSimIds.clear();
    state.editedSimIds.clear();
    clearTimeout(state.simTimer);
    state.simTimer = setTimeout(loadSimCards, 180);
  });
  $$(".sim-filter").forEach((button) => button.addEventListener("click", () => {
    state.simFilter = button.dataset.simFilter;
    state.selectedSimIds.clear();
    state.editedSimIds.clear();
    $$(".sim-filter").forEach((item) => item.classList.toggle("is-active", item === button));
    loadSimCards();
  }));
  $$(".dashboard-action").forEach((button) => button.addEventListener("click", () => {
    const action = button.dataset.dashboardAction;
    if (action === "lots") {
      showPreparedLots();
      return;
    }
    if (["equipment", "assigned", "without-sim", "scanned"].includes(action)) {
      state.inventoryFilter = {
        equipment: "all",
        assigned: "with_sim",
        "without-sim": "without_sim",
        scanned: "scanned",
      }[action];
      $("#inventory-search").value = "";
      $$(".inventory-filter").forEach((item) =>
        item.classList.toggle("is-active", item.dataset.inventoryFilter === state.inventoryFilter)
      );
      switchView("inventory");
      return;
    }
    state.simFilter = {
      "sim-stock": "available",
      "sim-no-number": "blank",
      "sim-total": "registered",
    }[action] || "available";
    $("#sim-search").value = "";
    $$(".sim-filter").forEach((item) => item.classList.toggle("is-active", item.dataset.simFilter === state.simFilter));
    switchView("sim");
  }));
  $$(".inventory-filter").forEach((button) => button.addEventListener("click", () => {
    state.inventoryFilter = button.dataset.inventoryFilter;
    state.selectedEquipmentSims.clear();
    $$(".inventory-filter").forEach((item) => item.classList.toggle("is-active", item === button));
    loadInventory();
  }));
  $("#inventory-bulk-assign").addEventListener("click", () => {
    try { previewBulkAssignments(); } catch (error) { showToast(error.message, "error"); }
  });
  $("#inventory-clear-selection").addEventListener("click", () => {
    state.selectedEquipmentSims.clear();
    loadInventory();
  });
  $$("[data-sim-sort]").forEach((button) => button.addEventListener("click", () => {
    const key = button.dataset.simSort;
    state.simSort = {
      key,
      direction: state.simSort.key === key && state.simSort.direction === "asc" ? "desc" : "asc",
    };
    loadSimCards();
  }));
  $("#sim-swap-export-format").addEventListener("change", renderPendingSimSwaps);
  $("#copy-sim-swap-export").addEventListener("click", copyPendingSimPairs);
  $("#sim-select-visible").addEventListener("change", () => {
    $$("[data-select-sim]").forEach((checkbox) => {
      if (checkbox.disabled) return;
      const id = Number(checkbox.dataset.selectSim);
      checkbox.checked = $("#sim-select-visible").checked;
      if (checkbox.checked) state.selectedSimIds.add(id);
      else state.selectedSimIds.delete(id);
    });
    updateSimBulkControls();
    updateBulkSwapCardOptions();
  });
  $("#sim-bulk-status-button").addEventListener("click", applyBulkSimStatus);
  $("#sim-bulk-save").addEventListener("click", () => {
    try { previewBulkSimSave(); } catch (error) { showToast(error.message, "error"); }
  });
  $("#sim-assignment-bulk-link").addEventListener("click", () => {
    try { previewBulkSimAssignments(); } catch (error) { showToast(error.message, "error"); }
  });
  $("#sim-assignment-clear").addEventListener("click", () => {
    state.selectedSimEquipments.clear();
    loadSimCards();
  });
  $("#sim-bulk-swap").addEventListener("click", () => {
    try { previewBulkSwaps(); } catch (error) { showToast(error.message, "error"); }
  });
  $("#bulk-preview-confirm").addEventListener("click", submitBulkAction);
  $$("[data-bulk-preview-close]").forEach((button) => button.addEventListener("click", () => {
    state.pendingBatchAction = null;
    $("#bulk-preview-dialog").close();
  }));
  $("#bulk-preview-dialog").addEventListener("click", (event) => {
    if (event.target === $("#bulk-preview-dialog")) {
      state.pendingBatchAction = null;
      $("#bulk-preview-dialog").close();
    }
  });
  $("#sim-bulk-delete").addEventListener("click", deleteSelectedSimCards);
  $("#sim-clear-selection").addEventListener("click", () => {
    state.selectedSimIds.clear();
    state.selectedSwapCards.clear();
    $("#sim-select-visible").checked = false;
    $("#sim-select-visible").indeterminate = false;
    loadSimCards();
  });
  const operatorInput = $("#operator-name");
  operatorInput.value = localStorage.getItem("imei-manager-operator") || "";
  operatorInput.addEventListener("input", () => localStorage.setItem("imei-manager-operator", operatorInput.value));
  $(".sim-history-close").addEventListener("click", () => $("#sim-history-dialog").close());
  $(".lots-dialog-close").addEventListener("click", () => $("#lots-dialog").close());
  $("#lots-dialog").addEventListener("click", (event) => {
    if (event.target === $("#lots-dialog")) $("#lots-dialog").close();
  });
  $("#sim-history-dialog").addEventListener("click", (event) => {
    if (event.target === $("#sim-history-dialog")) $("#sim-history-dialog").close();
  });
  updateSimSortHeaders();
  $("#clear-sim-lot-scan").addEventListener("click", () => {
    $("#sim-lot-scan-input").value = "";
    $("#sim-lot-scan-input").focus();
    setSimLotStatus("Le champ est prêt pour le prochain scan.");
  });
  document.addEventListener("keydown", (event) => { if (event.target.matches("input, textarea, select")) return; if (event.key === "1") switchView("scanner"); if (event.key === "2") switchView("lot"); if (event.key === "3") switchView("inventory"); if (event.key === "4") switchView("sim"); if (event.key === "5") switchView("swaps"); if (event.key === "/") { event.preventDefault(); $("#inventory-search").focus(); } });
  $("#current-date").textContent = formatDate.format(new Date());
  if (window.location.pathname === "/sim") switchView("sim", false);
  else if (window.location.pathname === "/swaps") switchView("swaps", false);
  renderLotItems();
  updateLotPreview();
  refreshDashboard().catch(() => {});
})();