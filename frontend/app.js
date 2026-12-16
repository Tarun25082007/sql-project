(() => {
  "use strict";

  const state = {
    health: null,
    registered: [],
    unattached: [],
    schemas: [],
    dbName: "",
    tableName: "",
    branchId: "main",
    schema: null,
    branches: [],
    pendingDeletePk: null,
    editingPk: null,
    activeConflict: null,
  };

  let requestEpoch = 0;
  let activeViewController = null;
  let ttController = null;
  let timelineController = null;

  const els = {
    healthPill: document.getElementById("health-pill"),
    livePolite: document.getElementById("live-polite"),
    liveAssertive: document.getElementById("live-assertive"),
    liveAssertiveText: document.getElementById("live-assertive-text"),
    btnDismissBanner: document.getElementById("btn-dismiss-banner"),
    contextForm: document.getElementById("context-form"),
    selectDb: document.getElementById("select-db"),
    selectTable: document.getElementById("select-table"),
    selectBranch: document.getElementById("select-branch"),
    inputActor: document.getElementById("input-actor"),
    btnRefreshAll: document.getElementById("btn-refresh-all"),
    btnOpenCreate: document.getElementById("btn-open-create"),
    btnOpenAttach: document.getElementById("btn-open-attach"),
    btnAddRow: document.getElementById("btn-add-row"),
    editorSourceLabel: document.getElementById("editor-source-label"),
    editorTable: document.getElementById("editor-table"),
    editorTruncationNotice: document.getElementById("editor-truncation-notice"),
    ttForm: document.getElementById("timetravel-form"),
    ttTimestamp: document.getElementById("tt-timestamp"),
    btnTtRun: document.getElementById("btn-tt-run"),
    btnTtNow: document.getElementById("btn-tt-now"),
    ttChips: document.getElementById("tt-chips"),
    ttTable: document.getElementById("tt-table"),
    branchCapNote: document.getElementById("branch-cap-note"),
    branchesTable: document.getElementById("branches-table"),
    createBranchForm: document.getElementById("create-branch-form"),
    createBranchSubmit: document.querySelector('#create-branch-form button[type="submit"]'),
    newBranchId: document.getElementById("new-branch-id"),
    newBranchErr: document.getElementById("new-branch-err"),
    newBranchParent: document.getElementById("new-branch-parent"),
    diffMergeForm: document.getElementById("diff-merge-form"),
    diffSource: document.getElementById("diff-source"),
    diffTarget: document.getElementById("diff-target"),
    btnRunDiff: document.getElementById("btn-run-diff"),
    btnRunMerge: document.getElementById("btn-run-merge"),
    diffOutput: document.getElementById("diff-output"),
    conflictsTable: document.getElementById("conflicts-table"),
    btnVerifyChain: document.getElementById("btn-verify-chain"),
    verifyResultBox: document.getElementById("verify-result-box"),
    ledgerTable: document.getElementById("ledger-table"),
    rowDialog: document.getElementById("row-dialog"),
    rowDialogTitle: document.getElementById("row-dialog-title"),
    rowDialogForm: document.getElementById("row-dialog-form"),
    rowDialogFields: document.getElementById("row-dialog-fields"),
    rowDialogError: document.getElementById("row-dialog-error"),
    rowDialogClose: document.getElementById("row-dialog-close"),
    rowDialogCancel: document.getElementById("row-dialog-cancel"),
    rowDialogSubmit: document.getElementById("row-dialog-submit"),
    deleteDialog: document.getElementById("delete-dialog"),
    deleteDialogMsg: document.getElementById("delete-dialog-msg"),
    createDialog: document.getElementById("create-dialog"),
    createDialogForm: document.getElementById("create-dialog-form"),
    createDbName: document.getElementById("create-db-name"),
    existingSchemas: document.getElementById("existing-schemas"),
    createTableName: document.getElementById("create-table-name"),
    createPkCol: document.getElementById("create-pk-col"),
    createPkType: document.getElementById("create-pk-type"),
    createColsList: document.getElementById("create-cols-list"),
    btnAddCol: document.getElementById("btn-add-col"),
    createAutoAttach: document.getElementById("create-auto-attach"),
    createDialogError: document.getElementById("create-dialog-error"),
    createDialogClose: document.getElementById("create-dialog-close"),
    createDialogCancel: document.getElementById("create-dialog-cancel"),
    btnCreateDbOnly: document.getElementById("btn-create-db-only"),
    createDialogSubmit: document.getElementById("create-dialog-submit"),
    attachDialog: document.getElementById("attach-dialog"),
    attachDialogForm: document.getElementById("attach-dialog-form"),
    attachCandidate: document.getElementById("attach-candidate"),
    attachCustomDb: document.getElementById("attach-custom-db"),
    attachCustomTable: document.getElementById("attach-custom-table"),
    attachDialogError: document.getElementById("attach-dialog-error"),
    attachDialogClose: document.getElementById("attach-dialog-close"),
    attachDialogCancel: document.getElementById("attach-dialog-cancel"),
    attachDialogSubmit: document.getElementById("attach-dialog-submit"),
    timelineDialog: document.getElementById("timeline-dialog"),
    timelineSubtitle: document.getElementById("timeline-subtitle"),
    timelineTable: document.getElementById("timeline-table"),
    timelineDialogClose: document.getElementById("timeline-dialog-close"),
    conflictDialog: document.getElementById("conflict-dialog"),
    conflictDialogSubtitle: document.getElementById("conflict-dialog-subtitle"),
    conflictSnapBase: document.getElementById("conflict-snap-base"),
    conflictSnapSource: document.getElementById("conflict-snap-source"),
    conflictSnapTarget: document.getElementById("conflict-snap-target"),
    conflictManualWrap: document.getElementById("conflict-manual-wrap"),
    conflictManualJson: document.getElementById("conflict-manual-json"),
    conflictDialogForm: document.getElementById("conflict-dialog-form"),
    conflictDialogError: document.getElementById("conflict-dialog-error"),
    conflictDialogClose: document.getElementById("conflict-dialog-close"),
    conflictDialogCancel: document.getElementById("conflict-dialog-cancel"),
    conflictDialogSubmit: document.getElementById("conflict-dialog-submit"),
  };

  function isAbortError(err) {
    return Boolean(err && err.name === "AbortError");
  }

  function startViewEpoch() {
    requestEpoch += 1;
    if (activeViewController) {
      activeViewController.abort();
    }
    activeViewController = new AbortController();
    return { epoch: requestEpoch, signal: activeViewController.signal };
  }

  function setBusyRegion(el, busy) {
    if (!el) return;
    if (busy) el.setAttribute("aria-busy", "true");
    else el.removeAttribute("aria-busy");
  }

  async function withBusy(buttonEl, asyncFn) {
    if (buttonEl && buttonEl.disabled) return undefined;
    if (buttonEl) {
      buttonEl.disabled = true;
      buttonEl.setAttribute("aria-busy", "true");
    }
    try {
      return await asyncFn();
    } finally {
      if (buttonEl) {
        buttonEl.disabled = false;
        buttonEl.removeAttribute("aria-busy");
      }
    }
  }

  function announce(message, kind = "polite") {
    if (kind === "error" || kind === "ok") {
      els.liveAssertiveText.textContent = message;
      els.liveAssertive.dataset.kind = kind === "ok" ? "ok" : "error";
      els.liveAssertive.hidden = false;
    } else {
      els.livePolite.textContent = message;
    }
  }

  function clearBanner() {
    els.liveAssertive.hidden = true;
    els.liveAssertiveText.textContent = "";
  }

  async function api(url, options = {}) {
    const { headers: optHeaders, ...restOptions } = options;
    const res = await fetch(url, {
      ...restOptions,
      headers: { "Content-Type": "application/json", ...(optHeaders || {}) },
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(payload.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  function escapeText(value) {
    if (value === null || value === undefined) return "NULL";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  function formatJsonCell(value) {
    if (value === null || value === undefined) return "—";
    if (typeof value === "object") return JSON.stringify(value, null, 2);
    const str = String(value).trim();
    if (str.startsWith("{") || str.startsWith("[")) {
      try {
        return JSON.stringify(JSON.parse(str), null, 2);
      } catch {
        return str;
      }
    }
    return str;
  }

  function createCell(tag, text, className = "", label = "") {
    const el = document.createElement(tag);
    if (tag === "th") el.scope = "row";
    if (className) el.className = className;
    if (label) el.dataset.label = label;
    el.textContent = text;
    return el;
  }

  function createBadgeCell(text, label = "", prefix = "status") {
    const td = document.createElement("td");
    if (label) td.dataset.label = label;
    const span = document.createElement("span");
    const safe = String(text || "").replace(/[^a-zA-Z0-9_-]/g, "_");
    span.className = `${prefix}-badge ${prefix}-${safe}`;
    span.textContent = text;
    td.appendChild(span);
    return td;
  }

  // Fallback for browsers without native <dialog closedby="any">
  function setupLightDismissFallback() {
    if ("closedBy" in HTMLDialogElement.prototype) return;
    const isOutside = (ev, dlg) => {
      const r = dlg.getBoundingClientRect();
      return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
    };
    for (const dlg of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dlg.addEventListener("pointerdown", (ev) => {
        pressedOutside = isOutside(ev, dlg);
      });
      dlg.addEventListener("pointerup", (ev) => {
        if (pressedOutside && isOutside(ev, dlg)) dlg.close();
      });
    }
  }

  // Tabs (accessible pattern with hidden="until-found" + arrow navigation)
  function setupTabs() {
    const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
    const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));

    function activateTab(selectedTab, moveFocus = false) {
      for (const tab of tabs) {
        const isSelected = tab === selectedTab;
        tab.setAttribute("aria-selected", String(isSelected));
        tab.tabIndex = isSelected ? 0 : -1;
        const panel = document.getElementById(tab.dataset.panel);
        if (panel) {
          if (isSelected) {
            panel.hidden = false;
          } else {
            panel.hidden = "until-found";
          }
        }
      }
      if (moveFocus) {
        selectedTab.focus();
        selectedTab.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }

    for (const panel of panels) {
      panel.addEventListener("beforematch", () => {
        const tab = tabs.find((t) => t.dataset.panel === panel.id);
        if (tab) activateTab(tab, false);
      });
    }

    for (let i = 0; i < tabs.length; i += 1) {
      tabs[i].addEventListener("click", () => activateTab(tabs[i], false));
      tabs[i].addEventListener("keydown", (ev) => {
        let nextIdx = -1;
        if (ev.key === "ArrowRight") nextIdx = (i + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (i - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx >= 0) {
          ev.preventDefault();
          activateTab(tabs[nextIdx], true);
        }
      });
    }
  }

  function getActiveBranchMeta() {
    return state.branches.find((b) => b.branch_id === state.branchId) || null;
  }

  function updateEditorWriteControls() {
    const hasTable = Boolean(state.dbName && state.tableName && state.registered.length > 0);
    const branchMeta = getActiveBranchMeta();
    const isMain = state.branchId === "main";
    const isBranchActive = isMain || (branchMeta ? branchMeta.status === "ACTIVE" : true);
    const hasBranchWriteSp = isMain || Boolean(state.health?.capabilities?.branch_record_change);
    const canWrite = hasTable && isBranchActive && hasBranchWriteSp;
    els.btnAddRow.disabled = !canWrite;
    return { canWrite, isBranchActive, hasBranchWriteSp, branchStatus: branchMeta?.status || "ACTIVE" };
  }

  function renderEmptyWorkspace() {
    state.schema = null;
    state.branches = [];
    els.selectTable.innerHTML = "";
    els.selectBranch.innerHTML = "";
    els.newBranchParent.innerHTML = "";
    els.diffSource.innerHTML = "";
    els.diffTarget.innerHTML = "";
    els.editorSourceLabel.textContent =
      "No attached tables found. Click 'Attach Table' to register a MySQL base table in temporal.";
    els.editorTruncationNotice.hidden = true;
    els.editorTruncationNotice.textContent = "";
    els.editorTable.querySelector("thead").innerHTML = "";
    els.editorTable.querySelector("tbody").innerHTML =
      '<tr><td class="muted">Attach a table to inspect and edit rows.</td></tr>';
    els.ttTable.querySelector("thead").innerHTML = "";
    els.ttTable.querySelector("tbody").innerHTML =
      '<tr><td class="muted">Attach a table to run time-travel queries.</td></tr>';
    els.ttChips.innerHTML = "";
    els.branchesTable.querySelector("tbody").innerHTML =
      '<tr><td colspan="6" class="muted">No database selected.</td></tr>';
    els.conflictsTable.querySelector("tbody").innerHTML =
      '<tr><td colspan="6" class="muted">No merge conflicts recorded.</td></tr>';
    els.ledgerTable.querySelector("tbody").innerHTML =
      '<tr><td colspan="10" class="muted">No ledger entries yet.</td></tr>';
    delete els.verifyResultBox.dataset.status;
    els.verifyResultBox.innerHTML = '<p class="muted">Attach a table to verify its database hash chain.</p>';
    updateEditorWriteControls();
  }

  async function loadHealth(signal = undefined) {
    try {
      const h = await api("/api/health", { signal });
      state.health = h;
      els.healthPill.dataset.state = "ok";
      els.healthPill.textContent = `MySQL ${h.mysql_version} • ${h.installed_procedures.length} SPs`;

      const caps = h.capabilities || {};
      const farhanReady = Boolean(caps.branch_create && caps.branch_diff && caps.branch_merge);
      els.branchCapNote.textContent = farhanReady
        ? `Branching & merge SPs active (${caps.branch_create}, ${caps.branch_diff}, ${caps.branch_merge}).`
        : "Core temporal SPs active (01–03). Create/Diff/Merge procedures activate automatically once 04_branches.sql and 05_merge.sql are loaded.";
      return true;
    } catch (err) {
      if (isAbortError(err)) throw err;
      els.healthPill.dataset.state = "err";
      els.healthPill.textContent = "Database disconnected";
      announce(`Health check failed: ${err.message}`, "error");
      return false;
    }
  }

  async function loadDatabases(signal = undefined) {
    const data = await api("/api/databases", { signal });
    state.registered = data.registered || [];
    state.unattached = data.unattached || [];
    state.schemas = data.schemas || [];

    const dbNames = [...new Set(state.registered.map((r) => r.db_name))];
    els.selectDb.innerHTML = "";
    for (const db of dbNames) {
      const opt = document.createElement("option");
      opt.value = db;
      opt.textContent = db;
      els.selectDb.appendChild(opt);
    }

    if (!dbNames.includes(state.dbName)) {
      state.dbName = dbNames.includes("rx_audit_db") ? "rx_audit_db" : (dbNames[0] || "");
    }
    els.selectDb.value = state.dbName;
    populateTableSelect();
    populateAttachCandidates();
  }

  function populateTableSelect() {
    const tables = state.registered.filter((r) => r.db_name === state.dbName).map((r) => r.table_name);
    els.selectTable.innerHTML = "";
    for (const tbl of tables) {
      const opt = document.createElement("option");
      opt.value = tbl;
      opt.textContent = tbl;
      els.selectTable.appendChild(opt);
    }
    if (!tables.includes(state.tableName)) {
      state.tableName = tables.includes("prescriptions") ? "prescriptions" : (tables[0] || "");
    }
    els.selectTable.value = state.tableName;
  }

  function populateAttachCandidates() {
    els.attachCandidate.innerHTML = "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = state.unattached.length
      ? "-- Select an unattached base table --"
      : "-- No unattached tables found (enter manually below) --";
    els.attachCandidate.appendChild(placeholder);

    for (const item of state.unattached) {
      const opt = document.createElement("option");
      opt.value = `${item.db_name}.${item.table_name}`;
      opt.textContent = `${item.db_name}.${item.table_name}`;
      els.attachCandidate.appendChild(opt);
    }

    els.existingSchemas.innerHTML = "";
    for (const schemaName of state.schemas) {
      const opt = document.createElement("option");
      opt.value = schemaName;
      els.existingSchemas.appendChild(opt);
    }
  }

  async function loadBranches(signal = undefined, epoch = requestEpoch) {
    if (!state.dbName) return;
    const data = await api(`/api/branches?db=${encodeURIComponent(state.dbName)}`, { signal });
    if (epoch !== requestEpoch) return;
    state.branches = data.branches || [];

    const prevDiffSource = els.diffSource.value;
    const prevDiffTarget = els.diffTarget.value;
    const selectTargets = [els.selectBranch, els.newBranchParent, els.diffSource, els.diffTarget];
    for (const sel of selectTargets) {
      const prev = sel.value;
      sel.innerHTML = "";
      for (const b of state.branches) {
        const opt = document.createElement("option");
        opt.value = b.branch_id;
        opt.textContent = `${b.branch_id} (${b.status})`;
        sel.appendChild(opt);
      }
      if (state.branches.some((b) => b.branch_id === prev)) {
        sel.value = prev;
      }
    }

    if (!state.branches.some((b) => b.branch_id === state.branchId)) {
      state.branchId = "main";
    }
    els.selectBranch.value = state.branchId;
    if (!state.branches.some((b) => b.branch_id === prevDiffSource) && state.branches.length > 1) {
      const nonMain = state.branches.find((b) => b.branch_id !== "main");
      if (nonMain) els.diffSource.value = nonMain.branch_id;
    }
    if (!state.branches.some((b) => b.branch_id === prevDiffTarget)) {
      els.diffTarget.value = "main";
    }

    const tbody = els.branchesTable.querySelector("tbody");
    tbody.innerHTML = "";
    const canClose = Boolean(state.health?.capabilities?.branch_close);
    for (const b of state.branches) {
      const tr = document.createElement("tr");
      tr.appendChild(createCell("th", b.branch_id, "mono", "Branch"));
      tr.appendChild(createCell("td", b.parent_branch_id || "—", "mono", "Parent"));
      tr.appendChild(createCell("td", b.base_timestamp, "mono", "Base Timestamp"));
      tr.appendChild(createBadgeCell(b.status, "Status"));
      tr.appendChild(createCell("td", b.created_by || "—", "", "Created By"));

      const tdAct = document.createElement("td");
      tdAct.dataset.label = "Action";
      if (canClose && b.branch_id !== "main" && b.status === "ACTIVE") {
        const closeBtn = document.createElement("button");
        closeBtn.type = "button";
        closeBtn.className = "btn btn-secondary btn-sm";
        closeBtn.textContent = "Close";
        closeBtn.setAttribute("aria-label", `Close branch ${b.branch_id}`);
        closeBtn.addEventListener("click", () => withBusy(closeBtn, () => closeBranch(b.branch_id)));
        tdAct.appendChild(closeBtn);
      } else {
        tdAct.textContent = "—";
      }
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }
    updateEditorWriteControls();
  }

  async function closeBranch(branchId) {
    try {
      clearBanner();
      await api("/api/branches/close", {
        method: "POST",
        body: JSON.stringify({ db_name: state.dbName, branch_id: branchId }),
      });
      if (state.branchId === branchId) state.branchId = "main";
      await refreshAll();
      announce(`Branch '${branchId}' marked CLOSED.`, "ok");
    } catch (err) {
      announce(err.message, "error");
    }
  }

  async function loadEditorRows(signal = undefined, epoch = requestEpoch) {
    if (!state.dbName || !state.tableName) return;
    const editorRegion = els.editorTable.closest(".table-wrapper");
    setBusyRegion(editorRegion, true);
    els.editorSourceLabel.textContent = `Loading ${state.dbName}.${state.tableName} (${state.branchId})...`;
    try {
      const [schemaRes, rowsRes] = await Promise.all([
        api(`/api/schema?db=${encodeURIComponent(state.dbName)}&table=${encodeURIComponent(state.tableName)}`, { signal }),
        api(
          `/api/rows?db=${encodeURIComponent(state.dbName)}&table=${encodeURIComponent(state.tableName)}&branch=${encodeURIComponent(state.branchId)}`,
          { signal }
        ),
      ]);
      if (epoch !== requestEpoch) return;

      state.schema = schemaRes;
      const pkCol = schemaRes.pk_column;
      const cols = schemaRes.columns.map((c) => c.name);
      const isLive = rowsRes.source === "live_table";
      const { canWrite, isBranchActive, hasBranchWriteSp, branchStatus } = updateEditorWriteControls();

      if (isLive) {
        els.editorSourceLabel.textContent = `Viewing live MySQL table ${state.dbName}.${state.tableName} (branch: main)`;
      } else if (!isBranchActive) {
        els.editorSourceLabel.textContent = `Viewing branch '${state.branchId}' (${branchStatus} — read-only) on ${state.dbName}.${state.tableName}`;
      } else if (!hasBranchWriteSp) {
        els.editorSourceLabel.textContent = `Viewing branch '${state.branchId}' (read-only: sp_branch_write unavailable) on ${state.dbName}.${state.tableName}`;
      } else {
        els.editorSourceLabel.textContent = `Viewing isolated branch '${state.branchId}' on ${state.dbName}.${state.tableName} (changes stored in ledger)`;
      }

      if (rowsRes.truncated) {
        els.editorTruncationNotice.textContent = `Showing first ${rowsRes.limit || 250} rows (additional rows exist in ${state.dbName}.${state.tableName}).`;
        els.editorTruncationNotice.hidden = false;
      } else {
        els.editorTruncationNotice.hidden = true;
        els.editorTruncationNotice.textContent = "";
      }

      const thead = els.editorTable.querySelector("thead");
      const tbody = els.editorTable.querySelector("tbody");
      thead.innerHTML = "";
      tbody.innerHTML = "";

      const headRow = document.createElement("tr");
      for (const c of cols) {
        const th = document.createElement("th");
        th.scope = "col";
        th.textContent = c === pkCol ? `${c} (PK)` : c;
        headRow.appendChild(th);
      }
      const actTh = document.createElement("th");
      actTh.scope = "col";
      actTh.textContent = "Actions";
      headRow.appendChild(actTh);
      thead.appendChild(headRow);

      const rows = rowsRes.rows || [];
      if (!rows.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = cols.length + 1;
        td.className = "muted";
        td.textContent = "No active rows found for this table/branch.";
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      for (const row of rows) {
        const record = row;
        const pkVal = row[pkCol];
        const tr = document.createElement("tr");

        for (let idx = 0; idx < cols.length; idx += 1) {
          const colName = cols[idx];
          const cellTag = idx === 0 ? "th" : "td";
          tr.appendChild(createCell(cellTag, escapeText(record[colName]), colName === pkCol ? "mono" : "", colName));
        }

        const actionTd = document.createElement("td");
        actionTd.dataset.label = "Actions";
        const wrap = document.createElement("div");
        wrap.className = "row-actions";

        const timelineBtn = document.createElement("button");
        timelineBtn.type = "button";
        timelineBtn.className = "btn btn-secondary btn-sm";
        timelineBtn.textContent = "History";
        timelineBtn.setAttribute("aria-label", `View valid-time history for ${pkCol} ${pkVal}`);
        timelineBtn.addEventListener("click", () => {
          openTimelineModal(pkVal).catch((err) => {
            if (!isAbortError(err)) announce(err.message, "error");
          });
        });
        wrap.appendChild(timelineBtn);

        if (canWrite) {
          const editBtn = document.createElement("button");
          editBtn.type = "button";
          editBtn.className = "btn btn-secondary btn-sm";
          editBtn.textContent = "Edit";
          editBtn.setAttribute("aria-label", `Edit row ${pkCol} ${pkVal}`);
          editBtn.addEventListener("click", () => openRowModal("edit", pkVal, record));
          wrap.appendChild(editBtn);

          const delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "btn btn-danger btn-sm";
          delBtn.textContent = "Delete";
          delBtn.setAttribute("aria-label", `Delete row ${pkCol} ${pkVal}`);
          delBtn.addEventListener("click", () => openDeleteModal(pkVal));
          wrap.appendChild(delBtn);
        }

        actionTd.appendChild(wrap);
        tr.appendChild(actionTd);
        tbody.appendChild(tr);
      }
    } finally {
      setBusyRegion(editorRegion, false);
    }
  }

  function runStandaloneTimeTravel(tsValue) {
    if (ttController) ttController.abort();
    ttController = new AbortController();
    return runTimeTravel(tsValue, ttController.signal, requestEpoch);
  }

  async function runTimeTravel(tsValue, signal = undefined, epoch = requestEpoch) {
    if (!state.dbName || !state.tableName) return;
    clearBanner();
    const ttRegion = els.ttTable.closest(".table-wrapper");
    setBusyRegion(ttRegion, true);
    try {
      const tsParam = tsValue ? `&ts=${encodeURIComponent(tsValue)}` : "";
      const data = await api(
        `/api/time-travel?db=${encodeURIComponent(state.dbName)}&table=${encodeURIComponent(state.tableName)}&branch=${encodeURIComponent(state.branchId)}${tsParam}`,
        { signal }
      );
      if (epoch !== requestEpoch) return;

      const thead = els.ttTable.querySelector("thead");
      const tbody = els.ttTable.querySelector("tbody");
      thead.innerHTML = "";
      tbody.innerHTML = "";

      const rows = data.rows || [];
      const tableCols = (data.columns || []).map((c) => c.name);
      const metaCols = ["_branch", "_op", "_actor", "_valid_from"];
      const cols = tableCols.length ? [...tableCols, ...metaCols] : (rows[0] ? Object.keys(rows[0]) : metaCols);
      const pkCol = data.pk_column || tableCols[0] || "";
      const hr = document.createElement("tr");
      for (const c of cols) {
        const th = document.createElement("th");
        th.scope = "col";
        th.textContent = c === pkCol ? `${c} (PK)` : c;
        hr.appendChild(th);
      }
      thead.appendChild(hr);

      if (!rows.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = cols.length;
        td.className = "muted";
        td.textContent = "No rows existed at this point in time.";
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      for (const r of rows) {
        const tr = document.createElement("tr");
        for (let idx = 0; idx < cols.length; idx += 1) {
          const colName = cols[idx];
          const tag = idx === 0 ? "th" : "td";
          if (colName === "_op") {
            const opTd = document.createElement("td");
            opTd.dataset.label = "_op";
            const badge = document.createElement("span");
            badge.className = `op-badge op-${r._op}`;
            badge.textContent = r._op || "";
            opTd.appendChild(badge);
            tr.appendChild(opTd);
          } else {
            const isMono = colName === pkCol || colName === "_branch" || colName === "_valid_from";
            tr.appendChild(createCell(tag, escapeText(r[colName]), isMono ? "mono" : "", colName));
          }
        }
        tbody.appendChild(tr);
      }
      announce(`Time-travel returned ${rows.length} rows.`);
    } finally {
      setBusyRegion(ttRegion, false);
    }
  }

  async function loadLedgerAndChips(signal = undefined, epoch = requestEpoch) {
    if (!state.dbName) return;
    const data = await api(
      `/api/ledger?db=${encodeURIComponent(state.dbName)}&table=${encodeURIComponent(state.tableName)}&limit=40`,
      { signal }
    );
    if (epoch !== requestEpoch) return;
    const entries = data.entries || [];

    // Populate quick timestamp chips for Time-Travel Picker
    els.ttChips.innerHTML = "";
    const uniqueTs = [];
    for (const e of entries) {
      if (e.valid_from && !uniqueTs.includes(e.valid_from)) {
        uniqueTs.push(e.valid_from);
      }
      if (uniqueTs.length >= 6) break;
    }
    for (const ts of uniqueTs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip-btn";
      btn.textContent = ts;
      btn.addEventListener("click", () => {
        els.ttTimestamp.value = ts;
        runStandaloneTimeTravel(ts).catch((err) => {
          if (!isAbortError(err)) announce(err.message, "error");
        });
      });
      els.ttChips.appendChild(btn);
    }

    // Populate Audit Ledger table
    const tbody = els.ledgerTable.querySelector("tbody");
    tbody.innerHTML = "";
    for (const e of entries) {
      const tr = document.createElement("tr");
      tr.appendChild(createCell("th", String(e.ledger_id), "mono", "Ledger ID"));
      tr.appendChild(createCell("td", e.table_name, "mono", "Table"));
      tr.appendChild(createCell("td", e.entity_pk, "mono", "PK"));
      tr.appendChild(createCell("td", e.branch_id, "mono", "Branch"));

      const opTd = document.createElement("td");
      opTd.dataset.label = "Op";
      const badge = document.createElement("span");
      badge.className = `op-badge op-${e.op_type}`;
      badge.textContent = e.op_type;
      opTd.appendChild(badge);
      tr.appendChild(opTd);

      tr.appendChild(createCell("td", e.acted_by, "", "Actor"));
      tr.appendChild(createCell("td", e.valid_from, "mono", "Valid From"));

      const prevHash = String(e.prev_row_hash || "");
      const prevCell = createCell("td", prevHash ? `${prevHash.slice(0, 12)}…` : "—", "mono", "Prev Hash");
      if (prevHash) prevCell.title = prevHash;
      tr.appendChild(prevCell);

      const rowHash = String(e.row_hash || "");
      const rowCell = createCell("td", rowHash ? `${rowHash.slice(0, 12)}…` : "—", "mono", "Row Hash");
      if (rowHash) rowCell.title = rowHash;
      tr.appendChild(rowCell);

      tr.appendChild(createCell("td", formatJsonCell(e.row_data), "mono json-cell", "Row Data"));
      tbody.appendChild(tr);
    }
  }

  async function verifyChain(signal = undefined, epoch = requestEpoch) {
    if (!state.dbName) return;
    delete els.verifyResultBox.dataset.status;
    els.verifyResultBox.textContent = `Verifying ${state.dbName} hash chain...`;
    const res = await api(`/api/verify-chain?db=${encodeURIComponent(state.dbName)}`, { signal });
    if (epoch !== requestEpoch) return;
    els.verifyResultBox.dataset.status = res.chain_status || "VALID";
    els.verifyResultBox.innerHTML = "";

    const title = document.createElement("strong");
    title.textContent = `Chain Status: ${res.chain_status} (${res.rows_checked} rows checked)`;
    const detail = document.createElement("p");
    detail.className = "muted";
    detail.textContent = `${res.details}${res.first_corrupted_ledger_id ? ` (first corrupted ledger_id=${res.first_corrupted_ledger_id})` : ""}`;

    els.verifyResultBox.appendChild(title);
    els.verifyResultBox.appendChild(detail);
    announce(`Audit chain for ${state.dbName}: ${res.chain_status}`);
  }

  async function loadConflicts(signal = undefined, epoch = requestEpoch) {
    if (!state.dbName) return;
    const data = await api(`/api/conflicts?db=${encodeURIComponent(state.dbName)}`, { signal });
    if (epoch !== requestEpoch) return;
    const rows = data.conflicts || [];
    const tbody = els.conflictsTable.querySelector("tbody");
    tbody.innerHTML = "";

    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "muted";
      td.textContent = "No merge conflicts recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const c of rows) {
      const tr = document.createElement("tr");
      tr.appendChild(createCell("th", String(c.conflict_id), "mono", "ID"));
      tr.appendChild(createCell("td", c.table_name, "mono", "Table"));
      tr.appendChild(createCell("td", c.entity_pk, "mono", "PK"));
      tr.appendChild(createCell("td", `${c.source_branch} → ${c.target_branch}`, "mono", "Source → Target"));
      tr.appendChild(createBadgeCell(c.status, "Status"));

      const tdAct = document.createElement("td");
      tdAct.dataset.label = "Action";
      if (c.status === "OPEN") {
        const inspectBtn = document.createElement("button");
        inspectBtn.type = "button";
        inspectBtn.className = "btn btn-secondary btn-sm";
        inspectBtn.textContent = "Inspect / Resolve";
        inspectBtn.addEventListener("click", () => openConflictModal(c));
        tdAct.appendChild(inspectBtn);
      } else {
        tdAct.textContent = c.resolution_choice || "RESOLVED";
      }
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }
  }

  function openConflictModal(conflict) {
    state.activeConflict = conflict;
    els.conflictDialogSubtitle.textContent =
      `Conflict #${conflict.conflict_id} • ${conflict.db_name}.${conflict.table_name} (PK=${conflict.entity_pk}) • ${conflict.source_branch} → ${conflict.target_branch}`;
    const fmtSnap = (snap) => (snap === null || snap === undefined ? "— (row absent)" : JSON.stringify(snap, null, 2));
    els.conflictSnapBase.textContent = fmtSnap(conflict.base_snapshot);
    els.conflictSnapSource.textContent = fmtSnap(conflict.source_snapshot);
    els.conflictSnapTarget.textContent = fmtSnap(conflict.target_snapshot);
    const seedManual = conflict.source_snapshot || conflict.target_snapshot || conflict.base_snapshot || {};
    els.conflictManualJson.value = JSON.stringify(seedManual, null, 2);
    els.conflictManualJson.dataset.dirty = "0";
    const firstRadio = els.conflictDialogForm.querySelector('input[name="resolution_choice"][value="SOURCE"]');
    if (firstRadio) firstRadio.checked = true;
    els.conflictManualWrap.hidden = true;
    els.conflictDialogError.hidden = true;
    els.conflictDialog.showModal();
  }

  async function resolveConflict(conflictId, choice, manualSnapshot = null) {
    await api("/api/conflicts/resolve", {
      method: "POST",
      body: JSON.stringify({
        conflict_id: conflictId,
        resolution_choice: choice,
        manual_snapshot: manualSnapshot,
        actor: els.inputActor.value.trim(),
      }),
    });
    await refreshAll();
    announce(`Conflict #${conflictId} resolved with ${choice}. Re-run Merge Branches to finalize.`, "ok");
  }

  // Modals
  function openRowModal(mode, pkVal = null, record = {}) {
    if (!state.schema) return;
    state.editingPk = mode === "edit" ? pkVal : null;
    els.rowDialogTitle.textContent = mode === "edit"
      ? `Edit ${state.tableName} (${state.schema.pk_column}=${pkVal})`
      : `Insert into ${state.dbName}.${state.tableName}`;
    els.rowDialogFields.innerHTML = "";
    els.rowDialogError.hidden = true;

    let firstInput = null;
    for (const col of state.schema.columns) {
      if (mode === "insert" && col.auto_increment) continue;
      if (mode === "edit" && col.is_primary_key) continue;

      const wrap = document.createElement("div");
      wrap.className = "field";
      const id = `modal-col-${col.name}`;
      const label = document.createElement("label");
      label.htmlFor = id;
      label.textContent = `${col.name} (${col.column_type})${col.nullable || col.default_generated ? "" : " *"}`;

      const dtype = String(col.data_type || "").toLowerCase();
      let control;
      if (dtype === "enum" && Array.isArray(col.enum_values) && col.enum_values.length > 0) {
        control = document.createElement("select");
        if (col.nullable) {
          const emptyOpt = document.createElement("option");
          emptyOpt.value = "";
          emptyOpt.textContent = "-- NULL --";
          control.appendChild(emptyOpt);
        }
        for (const ev of col.enum_values) {
          const opt = document.createElement("option");
          opt.value = ev;
          opt.textContent = ev;
          control.appendChild(opt);
        }
      } else if (["text", "mediumtext", "longtext", "json"].includes(dtype)) {
        control = document.createElement("textarea");
        control.rows = dtype === "json" ? 4 : 3;
        if (dtype === "json") {
          control.className = "mono";
          control.spellcheck = false;
          control.placeholder = '{"key": "value"}';
        }
      } else {
        control = document.createElement("input");
        if (dtype === "date") {
          control.type = "date";
        } else if (["datetime", "timestamp"].includes(dtype)) {
          control.type = "text";
          control.placeholder = "YYYY-MM-DD HH:MM:SS";
          control.autocorrect = "off";
          control.autocapitalize = "none";
          control.spellcheck = false;
        } else if (["int", "bigint", "smallint", "tinyint", "mediumint"].includes(dtype)) {
          control.type = "number";
          control.step = "1";
          control.inputMode = "numeric";
        } else if (["decimal", "numeric", "float", "double"].includes(dtype)) {
          control.type = "number";
          control.step = "any";
          control.inputMode = "decimal";
        } else {
          control.type = "text";
        }
      }

      control.id = id;
      control.name = col.name;
      control.dataset.dataType = dtype;
      control.dataset.defaultGenerated = col.default_generated ? "1" : "0";

      if (!col.nullable && !col.default_generated) {
        control.required = true;
      }
      control.setAttribute("aria-invalid", "false");

      if (mode === "edit" && record[col.name] !== undefined && record[col.name] !== null) {
        const rawVal = record[col.name];
        if (dtype === "json") {
          control.value = typeof rawVal === "object" ? JSON.stringify(rawVal, null, 2) : formatJsonCell(rawVal);
        } else if (dtype === "date" && typeof rawVal === "string" && rawVal.length > 10) {
          control.value = rawVal.slice(0, 10);
        } else {
          control.value = String(rawVal);
        }
      } else if (mode === "insert" && col.default !== null && !col.default_generated) {
        control.value = String(col.default);
      }

      control.addEventListener(clearErrorEvent, () => {
        control.setAttribute("aria-invalid", "false");
        control.setCustomValidity("");
      });

      if (!firstInput) firstInput = control;
      wrap.appendChild(label);
      wrap.appendChild(control);
      els.rowDialogFields.appendChild(wrap);
    }

    els.rowDialog.showModal();
    if (firstInput) firstInput.focus();
  }

  function openDeleteModal(pkVal) {
    state.pendingDeletePk = pkVal;
    els.deleteDialogMsg.textContent = `Delete row ${state.schema.pk_column}=${pkVal} from ${state.dbName}.${state.tableName}? The full snapshot stays preserved in ledger.`;
    els.deleteDialog.showModal();
  }

  async function openTimelineModal(pkVal) {
    if (timelineController) timelineController.abort();
    timelineController = new AbortController();
    const { signal } = timelineController;
    els.timelineSubtitle.textContent = `${state.dbName}.${state.tableName} • ${state.schema.pk_column}=${pkVal} • branch=${state.branchId}`;
    const data = await api(
      `/api/timeline?db=${encodeURIComponent(state.dbName)}&table=${encodeURIComponent(state.tableName)}&pk=${encodeURIComponent(pkVal)}&branch=${encodeURIComponent(state.branchId)}`,
      { signal }
    );
    const tbody = els.timelineTable.querySelector("tbody");
    tbody.innerHTML = "";
    const intervals = data.intervals || [];
    if (!intervals.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "muted";
      td.textContent = `No writes recorded directly on branch '${state.branchId}' for this record yet.`;
      tr.appendChild(td);
      tbody.appendChild(tr);
    }
    for (const iv of intervals) {
      const tr = document.createElement("tr");
      tr.appendChild(createCell("th", String(iv.ledger_id), "mono", "Ledger ID"));
      const opTd = document.createElement("td");
      opTd.dataset.label = "Op";
      const badge = document.createElement("span");
      badge.className = `op-badge op-${iv.op_type}`;
      badge.textContent = iv.op_type;
      opTd.appendChild(badge);
      tr.appendChild(opTd);
      tr.appendChild(createCell("td", iv.acted_by, "", "Actor"));
      tr.appendChild(createCell("td", iv.valid_from, "mono", "Valid From"));
      tr.appendChild(createCell("td", iv.valid_to, "mono", "Valid To"));
      tr.appendChild(createCell("td", formatJsonCell(iv.row_data), "mono json-cell", "Row Data"));
      tbody.appendChild(tr);
    }
    els.timelineDialog.showModal();
  }

  async function refreshAll() {
    const { epoch, signal } = startViewEpoch();
    clearBanner();
    const healthy = await loadHealth(signal);
    if (!healthy || epoch !== requestEpoch) return;
    await loadDatabases(signal);
    if (epoch !== requestEpoch) return;

    if (!state.registered.length || !state.dbName || !state.tableName) {
      renderEmptyWorkspace();
      return;
    }

    await loadBranches(signal, epoch);
    if (epoch !== requestEpoch) return;
    await Promise.all([
      loadEditorRows(signal, epoch),
      loadLedgerAndChips(signal, epoch),
      verifyChain(signal, epoch),
      loadConflicts(signal, epoch),
      runTimeTravel(els.ttTimestamp.value.trim(), signal, epoch),
    ]);
  }

  // Event wiring
  els.btnDismissBanner.addEventListener("click", clearBanner);

  els.contextForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    refreshAll().catch((err) => {
      if (!isAbortError(err)) announce(err.message, "error");
    });
  });

  els.diffMergeForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
  });

  function resetDiffPlaceholder() {
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = "Select source and target branches to inspect diff or execute a 3-way merge.";
    els.diffOutput.replaceChildren(p);
  }

  els.selectDb.addEventListener("change", async () => {
    state.dbName = els.selectDb.value;
    state.branchId = "main";
    els.ttTimestamp.value = "";
    resetDiffPlaceholder();
    populateTableSelect();
    try {
      await refreshAll();
    } catch (err) {
      if (!isAbortError(err)) announce(err.message, "error");
    }
  });

  els.selectTable.addEventListener("change", async () => {
    state.tableName = els.selectTable.value;
    els.ttTimestamp.value = "";
    resetDiffPlaceholder();
    const { epoch, signal } = startViewEpoch();
    try {
      await Promise.all([
        loadEditorRows(signal, epoch),
        loadLedgerAndChips(signal, epoch),
        runTimeTravel("", signal, epoch),
      ]);
    } catch (err) {
      if (!isAbortError(err)) announce(err.message, "error");
    }
  });

  els.selectBranch.addEventListener("change", async () => {
    state.branchId = els.selectBranch.value;
    const { epoch, signal } = startViewEpoch();
    try {
      await Promise.all([
        loadEditorRows(signal, epoch),
        runTimeTravel(els.ttTimestamp.value.trim(), signal, epoch),
      ]);
    } catch (err) {
      if (!isAbortError(err)) announce(err.message, "error");
    }
  });

  els.btnRefreshAll.addEventListener("click", () => {
    withBusy(els.btnRefreshAll, () => refreshAll()).catch((err) => {
      if (!isAbortError(err)) announce(err.message, "error");
    });
  });

  els.btnAddRow.addEventListener("click", () => openRowModal("insert"));
  els.rowDialogClose.addEventListener("click", () => els.rowDialog.close("cancel"));
  els.rowDialogCancel.addEventListener("click", () => els.rowDialog.close("cancel"));
  els.rowDialog.addEventListener("close", () => {
    els.rowDialog.returnValue = "";
  });

  els.rowDialogForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    els.rowDialogError.hidden = true;
    const controls = Array.from(els.rowDialogFields.querySelectorAll("input, select, textarea"));
    const firstBad = controls.find((inp) => !inp.checkValidity());
    if (firstBad) {
      firstBad.setAttribute("aria-invalid", "true");
      els.rowDialogError.textContent = `Please fill required field: ${firstBad.name}`;
      els.rowDialogError.hidden = false;
      firstBad.focus();
      return;
    }

    const rowData = {};
    for (const inp of controls) {
      const isInsert = state.editingPk === null;
      if (isInsert && inp.dataset.defaultGenerated === "1" && inp.value.trim() === "") {
        continue;
      }
      if (inp.dataset.dataType === "json") {
        const trimmed = inp.value.trim();
        if (trimmed === "") {
          rowData[inp.name] = "";
        } else {
          try {
            rowData[inp.name] = JSON.parse(trimmed);
          } catch (parseErr) {
            inp.setAttribute("aria-invalid", "true");
            els.rowDialogError.textContent = `Invalid JSON for ${inp.name}: ${parseErr.message}`;
            els.rowDialogError.hidden = false;
            inp.focus();
            return;
          }
        }
      } else if (inp.type === "number" && inp.value !== "") {
        if (["decimal", "numeric", "bigint"].includes(inp.dataset.dataType)) {
          rowData[inp.name] = inp.value;
        } else {
          const num = Number(inp.value);
          rowData[inp.name] = Number.isFinite(num) ? num : inp.value;
        }
      } else {
        rowData[inp.name] = inp.value;
      }
    }

    await withBusy(els.rowDialogSubmit, async () => {
      try {
        if (state.editingPk !== null) {
          await api("/api/rows", {
            method: "PUT",
            body: JSON.stringify({
              db_name: state.dbName,
              table_name: state.tableName,
              branch_id: state.branchId,
              actor: els.inputActor.value.trim(),
              pk_value: state.editingPk,
              data: rowData,
            }),
          });
        } else {
          await api("/api/rows", {
            method: "POST",
            body: JSON.stringify({
              db_name: state.dbName,
              table_name: state.tableName,
              branch_id: state.branchId,
              actor: els.inputActor.value.trim(),
              data: rowData,
            }),
          });
        }
        els.rowDialog.close("saved");
        await refreshAll();
        announce("Row saved and hashed into ledger.", "ok");
      } catch (err) {
        if (!isAbortError(err)) {
          els.rowDialogError.textContent = err.message;
          els.rowDialogError.hidden = false;
        }
      }
    });
  });

  els.deleteDialog.addEventListener("close", async () => {
    const choice = els.deleteDialog.returnValue;
    els.deleteDialog.returnValue = "";
    if (choice !== "confirm" || state.pendingDeletePk === null) {
      state.pendingDeletePk = null;
      return;
    }
    const pkVal = state.pendingDeletePk;
    state.pendingDeletePk = null;
    try {
      await api("/api/rows", {
        method: "DELETE",
        body: JSON.stringify({
          db_name: state.dbName,
          table_name: state.tableName,
          branch_id: state.branchId,
          actor: els.inputActor.value.trim(),
          pk_value: pkVal,
        }),
      });
      await refreshAll();
      announce(`Deleted row ${pkVal}; snapshot retained in ledger.`, "ok");
    } catch (err) {
      if (!isAbortError(err)) announce(err.message, "error");
    }
  });

  els.ttForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    withBusy(els.btnTtRun, () => runStandaloneTimeTravel(els.ttTimestamp.value.trim())).catch((err) => {
      if (!isAbortError(err)) announce(err.message, "error");
    });
  });

  els.btnTtNow.addEventListener("click", () => {
    els.ttTimestamp.value = "";
    withBusy(els.btnTtNow, () => runStandaloneTimeTravel("")).catch((err) => {
      if (!isAbortError(err)) announce(err.message, "error");
    });
  });

  els.btnVerifyChain.addEventListener("click", () => {
    withBusy(els.btnVerifyChain, () => verifyChain()).catch((err) => {
      if (!isAbortError(err)) announce(err.message, "error");
    });
  });

  // Create Database / Table Modal
  const CREATE_COL_TYPES = [
    "VARCHAR(120)",
    "VARCHAR(64)",
    "VARCHAR(255)",
    "INT",
    "BIGINT",
    "DECIMAL(10,2)",
    "DATE",
    "DATETIME",
    "TEXT",
    "BOOLEAN",
    "JSON",
  ];

  function syncCreateColRemoveButtons() {
    const rows = els.createColsList.querySelectorAll(".col-builder-row");
    const onlyOne = rows.length <= 1;
    for (const r of rows) {
      const btn = r.querySelector(".col-remove-btn");
      if (btn) btn.disabled = onlyOne;
    }
  }

  function addCreateColumnRow(name = "", type = "VARCHAR(120)", nullable = false) {
    const row = document.createElement("div");
    row.className = "col-builder-row";

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "col-name-input";
    nameInput.placeholder = "column_name";
    nameInput.value = name;
    nameInput.autocomplete = "off";
    nameInput.spellcheck = false;
    nameInput.setAttribute("aria-label", "Column name");
    nameInput.addEventListener("input", () => nameInput.removeAttribute("aria-invalid"));

    const typeSelect = document.createElement("select");
    typeSelect.className = "col-type-select";
    typeSelect.setAttribute("aria-label", "Column data type");
    for (const t of CREATE_COL_TYPES) {
      const opt = document.createElement("option");
      opt.value = t;
      opt.textContent = t;
      if (t === type) opt.selected = true;
      typeSelect.appendChild(opt);
    }

    const nullLabel = document.createElement("label");
    nullLabel.className = "inline-check";
    const nullCb = document.createElement("input");
    nullCb.type = "checkbox";
    nullCb.className = "col-null-check";
    nullCb.checked = nullable;
    nullCb.setAttribute("aria-label", "Allow NULL");
    const nullSpan = document.createElement("span");
    nullSpan.textContent = "Null";
    nullLabel.appendChild(nullCb);
    nullLabel.appendChild(nullSpan);

    const rmBtn = document.createElement("button");
    rmBtn.type = "button";
    rmBtn.className = "btn btn-danger btn-sm col-remove-btn";
    rmBtn.textContent = "Remove";
    rmBtn.setAttribute("aria-label", "Remove column");
    rmBtn.addEventListener("click", () => {
      if (els.createColsList.children.length > 1) {
        row.remove();
        syncCreateColRemoveButtons();
      }
    });

    row.appendChild(nameInput);
    row.appendChild(typeSelect);
    row.appendChild(nullLabel);
    row.appendChild(rmBtn);
    els.createColsList.appendChild(row);
    syncCreateColRemoveButtons();
  }

  function resetCreateDialog() {
    els.createDialogForm.reset();
    els.createDialogError.hidden = true;
    els.createDbName.removeAttribute("aria-invalid");
    els.createTableName.removeAttribute("aria-invalid");
    els.createPkCol.removeAttribute("aria-invalid");
    els.createColsList.innerHTML = "";
    addCreateColumnRow("", "VARCHAR(120)", false);
  }

  for (const inp of [els.createDbName, els.createTableName, els.createPkCol]) {
    inp.addEventListener("input", () => inp.removeAttribute("aria-invalid"));
  }

  els.btnOpenCreate.addEventListener("click", () => {
    resetCreateDialog();
    els.createDialog.showModal();
    els.createDbName.focus();
  });
  els.createDialogClose.addEventListener("click", () => els.createDialog.close());
  els.createDialogCancel.addEventListener("click", () => els.createDialog.close());
  els.createDialog.addEventListener("close", () => {
    els.createDialog.returnValue = "";
  });
  els.btnAddCol.addEventListener("click", () => addCreateColumnRow());

  els.btnCreateDbOnly.addEventListener("click", async () => {
    els.createDialogError.hidden = true;
    const dbName = els.createDbName.value.trim();
    if (!dbName) {
      els.createDbName.setAttribute("aria-invalid", "true");
      els.createDialogError.textContent = "Database name is required.";
      els.createDialogError.hidden = false;
      els.createDbName.focus();
      return;
    }
    await withBusy(els.btnCreateDbOnly, async () => {
      try {
        const res = await api("/api/databases", {
          method: "POST",
          body: JSON.stringify({ db_name: dbName }),
        });
        const createdDb = res.db_name || dbName;
        els.createDialog.close();
        await refreshAll();
        announce(`Database '${createdDb}' is ready. Use '+ New DB / Table' to add and attach tables in it.`, "ok");
      } catch (err) {
        if (!isAbortError(err)) {
          els.createDialogError.textContent = err.message;
          els.createDialogError.hidden = false;
        }
      }
    });
  });

  els.createDialogForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    els.createDialogError.hidden = true;
    const dbName = els.createDbName.value.trim();
    const tableName = els.createTableName.value.trim();
    const pkColumn = els.createPkCol.value.trim() || "id";
    const pkType = els.createPkType.value;
    const autoAttach = els.createAutoAttach.checked;

    if (!dbName) {
      els.createDbName.setAttribute("aria-invalid", "true");
      els.createDialogError.textContent = "Database name is required.";
      els.createDialogError.hidden = false;
      els.createDbName.focus();
      return;
    }
    if (!tableName) {
      els.createTableName.setAttribute("aria-invalid", "true");
      els.createDialogError.textContent = "Table name is required (or click 'Create DB Only').";
      els.createDialogError.hidden = false;
      els.createTableName.focus();
      return;
    }

    const columns = [];
    for (const row of els.createColsList.querySelectorAll(".col-builder-row")) {
      const colInput = row.querySelector(".col-name-input");
      const colName = colInput.value.trim();
      const colType = row.querySelector(".col-type-select").value;
      const nullable = row.querySelector(".col-null-check").checked;
      if (!colName) {
        colInput.setAttribute("aria-invalid", "true");
        colInput.focus();
        els.createDialogError.textContent = "Fill in every column name or remove unused column rows.";
        els.createDialogError.hidden = false;
        return;
      }
      columns.push({ name: colName, type: colType, nullable });
    }
    if (!columns.length) {
      els.createDialogError.textContent = "Add at least one column name.";
      els.createDialogError.hidden = false;
      return;
    }

    await withBusy(els.createDialogSubmit, async () => {
      try {
        const res = await api("/api/tables", {
          method: "POST",
          body: JSON.stringify({
            db_name: dbName,
            table_name: tableName,
            pk_column: pkColumn,
            pk_type: pkType,
            auto_attach: autoAttach,
            columns,
          }),
        });
        const actualDb = res.db_name || dbName;
        const actualTable = res.table_name || tableName;
        if (autoAttach) {
          state.dbName = actualDb;
          state.tableName = actualTable;
          state.branchId = "main";
        }
        els.createDialog.close();
        await refreshAll();
        announce(
          autoAttach
            ? `Created and attached ${actualDb}.${actualTable}.`
            : `Created ${actualDb}.${actualTable} (use Attach Table to enable history).`,
          "ok"
        );
      } catch (err) {
        if (!isAbortError(err)) {
          els.createDialogError.textContent = err.message;
          els.createDialogError.hidden = false;
        }
      }
    });
  });

  // Attach Table Modal
  for (const inp of [els.attachCustomDb, els.attachCustomTable]) {
    inp.addEventListener("input", () => inp.removeAttribute("aria-invalid"));
  }
  els.btnOpenAttach.addEventListener("click", () => {
    els.attachDialogForm.reset();
    els.attachCustomDb.removeAttribute("aria-invalid");
    els.attachCustomTable.removeAttribute("aria-invalid");
    els.attachDialogError.hidden = true;
    els.attachDialog.showModal();
    els.attachCandidate.focus();
  });
  els.attachDialogClose.addEventListener("click", () => els.attachDialog.close());
  els.attachDialogCancel.addEventListener("click", () => els.attachDialog.close());
  els.attachDialog.addEventListener("close", () => {
    els.attachDialog.returnValue = "";
  });
  els.attachCandidate.addEventListener("change", () => {
    const val = els.attachCandidate.value;
    if (val.includes(".")) {
      const [d, t] = val.split(".", 2);
      els.attachCustomDb.value = d;
      els.attachCustomTable.value = t;
      els.attachCustomDb.removeAttribute("aria-invalid");
      els.attachCustomTable.removeAttribute("aria-invalid");
    }
  });
  els.attachDialogForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    els.attachDialogError.hidden = true;
    const dbName = els.attachCustomDb.value.trim();
    const tableName = els.attachCustomTable.value.trim();
    if (!dbName || !tableName) {
      if (!dbName) {
        els.attachCustomDb.setAttribute("aria-invalid", "true");
        els.attachCustomDb.focus();
      } else {
        els.attachCustomTable.setAttribute("aria-invalid", "true");
        els.attachCustomTable.focus();
      }
      els.attachDialogError.textContent = "Database name and table name are required.";
      els.attachDialogError.hidden = false;
      return;
    }
    await withBusy(els.attachDialogSubmit, async () => {
      try {
        const res = await api("/api/attach", {
          method: "POST",
          body: JSON.stringify({ db_name: dbName, table_name: tableName }),
        });
        state.dbName = res.db_name || dbName;
        state.tableName = res.table_name || tableName;
        state.branchId = "main";
        els.attachDialog.close();
        await refreshAll();
        announce(`Attached audit triggers to ${state.dbName}.${state.tableName}.`, "ok");
      } catch (err) {
        if (!isAbortError(err)) {
          els.attachDialogError.textContent = err.message;
          els.attachDialogError.hidden = false;
        }
      }
    });
  });

  els.timelineDialogClose.addEventListener("click", () => els.timelineDialog.close());
  els.timelineDialog.addEventListener("close", () => {
    els.timelineDialog.returnValue = "";
  });

  // Conflict Inspector & Resolution Modal
  els.conflictDialogClose.addEventListener("click", () => els.conflictDialog.close());
  els.conflictDialogCancel.addEventListener("click", () => els.conflictDialog.close());
  els.conflictDialog.addEventListener("close", () => {
    els.conflictDialog.returnValue = "";
    state.activeConflict = null;
  });
  els.conflictManualJson.addEventListener("input", () => {
    els.conflictManualJson.dataset.dirty = "1";
  });
  for (const radio of els.conflictDialogForm.querySelectorAll('input[name="resolution_choice"]')) {
    radio.addEventListener("change", () => {
      els.conflictManualWrap.hidden = radio.value !== "MANUAL" || !radio.checked;
      els.conflictDialogError.hidden = true;
      if (radio.checked && state.activeConflict && els.conflictManualJson.dataset.dirty !== "1") {
        if (radio.value === "SOURCE") {
          const snap = state.activeConflict.source_snapshot || state.activeConflict.base_snapshot || {};
          els.conflictManualJson.value = JSON.stringify(snap, null, 2);
        } else if (radio.value === "TARGET") {
          const snap = state.activeConflict.target_snapshot || state.activeConflict.base_snapshot || {};
          els.conflictManualJson.value = JSON.stringify(snap, null, 2);
        }
      }
    });
  }
  els.conflictDialogForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!state.activeConflict) return;
    els.conflictDialogError.hidden = true;
    const selected = els.conflictDialogForm.querySelector('input[name="resolution_choice"]:checked');
    const choice = selected ? selected.value : "SOURCE";
    let manualObj = null;
    if (choice === "MANUAL") {
      try {
        manualObj = JSON.parse(els.conflictManualJson.value);
        if (!manualObj || typeof manualObj !== "object" || Array.isArray(manualObj)) {
          throw new Error("Manual snapshot must be a JSON object.");
        }
      } catch (parseErr) {
        els.conflictDialogError.textContent = `Invalid JSON: ${parseErr.message}`;
        els.conflictDialogError.hidden = false;
        els.conflictManualJson.focus();
        return;
      }
    }
    const cid = state.activeConflict.conflict_id;
    await withBusy(els.conflictDialogSubmit, async () => {
      try {
        await resolveConflict(cid, choice, manualObj);
        els.conflictDialog.close("resolved");
      } catch (err) {
        if (!isAbortError(err)) {
          els.conflictDialogError.textContent = err.message;
          els.conflictDialogError.hidden = false;
          announce(err.message, "error");
        }
      }
    });
  });

  function syncNewBranchError(show) {
    els.newBranchErr.hidden = !show;
    els.newBranchId.setAttribute("aria-invalid", show ? "true" : "false");
    if (show) {
      els.newBranchId.setAttribute("aria-describedby", "new-branch-err");
    } else {
      els.newBranchId.removeAttribute("aria-describedby");
    }
  }

  // Branch Create / Diff / Merge wiring (calls Farhan's SPs)
  els.newBranchId.addEventListener("blur", () => {
    syncNewBranchError(!els.newBranchId.checkValidity());
  });
  els.newBranchId.addEventListener("input", () => {
    syncNewBranchError(false);
  });

  els.createBranchForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!els.newBranchId.checkValidity()) {
      syncNewBranchError(true);
      els.newBranchId.focus();
      return;
    }
    await withBusy(els.createBranchSubmit, async () => {
      try {
        await api("/api/branches", {
          method: "POST",
          body: JSON.stringify({
            db_name: state.dbName,
            branch_id: els.newBranchId.value.trim(),
            parent_branch_id: els.newBranchParent.value || "main",
            created_by: els.inputActor.value.trim() || "web_user",
          }),
        });
        els.createBranchForm.reset();
        syncNewBranchError(false);
        await refreshAll();
        announce("Branch created via stored procedure.", "ok");
      } catch (err) {
        if (!isAbortError(err)) announce(err.message, "error");
      }
    });
  });

  els.btnRunDiff.addEventListener("click", () => {
    const srcBranch = els.diffSource.value;
    const tgtBranch = els.diffTarget.value;
    if (!srcBranch || srcBranch === tgtBranch) {
      const p = document.createElement("p");
      p.className = "field-error";
      p.textContent = "Select two different branches to compare.";
      els.diffOutput.replaceChildren(p);
      return;
    }
    withBusy(els.btnRunDiff, async () => {
      try {
        const res = await api(
          `/api/diff?db=${encodeURIComponent(state.dbName)}&table=${encodeURIComponent(state.tableName)}&source=${encodeURIComponent(els.diffSource.value)}&target=${encodeURIComponent(els.diffTarget.value)}`
        );
        const diffRows = res.rows || [];
        if (!diffRows.length) {
          const p = document.createElement("p");
          p.className = "muted";
          p.textContent = "No differences detected between source and target branches.";
          els.diffOutput.replaceChildren(p);
          return;
        }

        const wrap = document.createElement("div");
        wrap.className = "table-wrapper compact";
        wrap.tabIndex = 0;
        wrap.setAttribute("role", "region");
        wrap.setAttribute("aria-label", "3-way branch diff results");

        const tbl = document.createElement("table");
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        for (const h of ["PK", "Status", "Base Snapshot", "Source Snapshot", "Target Snapshot"]) {
          const th = document.createElement("th");
          th.scope = "col";
          th.textContent = h;
          hr.appendChild(th);
        }
        thead.appendChild(hr);
        tbl.appendChild(thead);

        const tbody = document.createElement("tbody");
        for (const r of diffRows) {
          const tr = document.createElement("tr");
          tr.appendChild(createCell("th", escapeText(r.entity_pk), "mono", "PK"));
          tr.appendChild(createBadgeCell(escapeText(r.diff_status), "Status"));
          tr.appendChild(createCell("td", formatJsonCell(r.base_snapshot), "mono json-cell", "Base Snapshot"));
          tr.appendChild(createCell("td", formatJsonCell(r.source_snapshot), "mono json-cell", "Source Snapshot"));
          tr.appendChild(createCell("td", formatJsonCell(r.target_snapshot), "mono json-cell", "Target Snapshot"));
          tbody.appendChild(tr);
        }
        tbl.appendChild(tbody);
        wrap.appendChild(tbl);
        const frag = document.createDocumentFragment();
        const firstRow = diffRows[0];
        if (firstRow && (firstRow.ancestor_branch || firstRow.base_timestamp)) {
          const meta = document.createElement("p");
          meta.className = "diff-meta";
          meta.textContent = `Ancestor: ${firstRow.ancestor_branch || "—"} • Base cutover: ${firstRow.base_timestamp || "—"} • ${diffRows.length} change(s)`;
          frag.appendChild(meta);
        }
        frag.appendChild(wrap);
        els.diffOutput.replaceChildren(frag);
      } catch (err) {
        if (!isAbortError(err)) {
          els.diffOutput.textContent = err.message;
          announce(err.message, "error");
        }
      }
    });
  });

  els.btnRunMerge.addEventListener("click", () => {
    const srcBranch = els.diffSource.value;
    const tgtBranch = els.diffTarget.value;
    if (!srcBranch || srcBranch === tgtBranch) {
      const p = document.createElement("p");
      p.className = "field-error";
      p.textContent = "Select two different branches to merge.";
      els.diffOutput.replaceChildren(p);
      return;
    }
    withBusy(els.btnRunMerge, async () => {
      try {
        const res = await api("/api/merge", {
          method: "POST",
          body: JSON.stringify({
            db_name: state.dbName,
            table_name: state.tableName,
            source_branch: srcBranch,
            target_branch: tgtBranch,
            actor: els.inputActor.value.trim() || "web_user",
          }),
        });
        const summary = res.results?.[0]?.[0] || {};
        const statusText = summary.merge_status || "DONE";
        const box = document.createElement("div");
        const strong = document.createElement("strong");
        strong.textContent = `Merge Status: ${statusText}`;
        const info = document.createElement("p");
        info.className = "muted";
        info.textContent = `rows_merged=${summary.rows_merged ?? 0}, conflict_count=${summary.conflict_count ?? 0}, base_timestamp=${summary.base_timestamp ?? "—"}`;
        box.appendChild(strong);
        box.appendChild(info);
        els.diffOutput.replaceChildren(box);
        await refreshAll();
        if (statusText === "CONFLICT") {
          announce(`Merge stopped with ${summary.conflict_count} conflict(s). Inspect and resolve below.`, "error");
        } else {
          announce(`Merged ${srcBranch} into ${tgtBranch}.`, "ok");
        }
      } catch (err) {
        if (!isAbortError(err)) {
          els.diffOutput.textContent = err.message;
          announce(err.message, "error");
        }
      }
    });
  });

  // Boot
  setupLightDismissFallback();
  setupTabs();
  refreshAll().catch((err) => announce(`Startup error: ${err.message}`, "error"));
})();
