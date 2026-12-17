// Import a CSV, JSON, JSON Lines or Excel (.xlsx) file into a table (Data tab). CSV and JSON are read in the browser; an Excel sheet is read by
// PGDAS (explorer/xlsx.py) and comes back as cells. Pick the delimiter (CSV), the sheet (Excel), say whether the first row is
// a header, map file columns to table columns and look at the first rows as they will be stored. "Review import" then sends every
// row as an insert to the review popup (static/review.js), which saves them all in one transaction, records them in the audit log
// and can be undone from there (explorer/row_edits.py). At most MAX_ROWS rows per import. Values are shown as text, never as HTML.
(function () {
  if (!window.pgdasReview) return;
  var MAX_ROWS = 5000, MAX_BYTES = 5 * 1024 * 1024, PREVIEW = 5;
  var toastEl = document.getElementById("pgToast"), toastTimer = null;

  function toast(message) {
    if (!toastEl) return;
    toastEl.textContent = message; toastEl.className = "toast"; toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 6000);
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "text") node.textContent = attrs[key]; else if (key === "class") node.className = attrs[key]; else node.setAttribute(key, attrs[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(child); });
    return node;
  }

  // RFC 4180: quoted fields may hold the delimiter, line breaks and "" for a quote.
  function parseCsv(text, delimiter) {
    var rows = [], row = [], field = "", quoted = false, i = 0;
    if (text.charCodeAt(0) === 0xFEFF) text = text.slice(1);
    for (; i < text.length; i++) {
      var ch = text[i];
      if (quoted) {
        if (ch === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else quoted = false; } else field += ch;
      } else if (ch === '"' && field === "") quoted = true;
      else if (ch === delimiter) { row.push(field); field = ""; }
      else if (ch === "\n" || ch === "\r") {
        if (ch === "\r" && text[i + 1] === "\n") i++;
        row.push(field); field = ""; rows.push(row); row = [];
      } else field += ch;
    }
    if (field !== "" || row.length) { row.push(field); rows.push(row); }
    return rows.filter(function (r) { return !(r.length === 1 && r[0] === ""); });      // blank lines
  }

  function guessDelimiter(text) {
    var first = text.split(/\r?\n/, 1)[0], best = ",", most = -1;
    [",", ";", "\t", "|"].forEach(function (d) { var n = first.split(d).length - 1; if (n > most) { most = n; best = d; } });
    return best;
  }

  // JSON: an array of objects (the keys are the column names), an array of arrays, an object holding such an array under rows / data /
  // items / records, a single object, or JSON Lines (one value per line). Nested values are stored as JSON text; null stays NULL.
  function cellOf(value) {
    if (value === null || value === undefined) return null;
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  function parseJson(text) {
    if (text.charCodeAt(0) === 0xFEFF) text = text.slice(1);
    var data;
    try { data = JSON.parse(text); }
    catch (error) {
      var lines = text.split(/\r?\n/).filter(function (line) { return line.trim() !== ""; });
      try { data = lines.map(function (line) { return JSON.parse(line); }); }
      catch (again) { throw new Error("That is not valid JSON (and not JSON Lines either)."); }
    }
    if (data && !Array.isArray(data) && typeof data === "object") {
      var holder = ["rows", "data", "items", "records"].filter(function (key) { return Array.isArray(data[key]); })[0];
      data = holder ? data[holder] : [data];
    }
    if (!Array.isArray(data)) throw new Error("The JSON must be an array of rows.");
    if (!data.length) return {rows: [], objects: false};
    if (data.every(function (item) { return Array.isArray(item); })) return {rows: data.map(function (row) { return row.map(cellOf); }), objects: false};
    if (!data.every(function (item) { return item && typeof item === "object" && !Array.isArray(item); })) throw new Error("Each row must be an object, or each must be an array.");
    var keys = [];
    data.forEach(function (item) { Object.keys(item).forEach(function (key) { if (keys.indexOf(key) < 0) keys.push(key); }); });
    return {rows: [keys].concat(data.map(function (item) { return keys.map(function (key) { return cellOf(item[key]); }); })), objects: true};
  }

  var open = null;       // {root, ctx, rows, columns, kind, text, file, headerForced}

  function close() { if (open) { open.root.remove(); open = null; } }

  function state() {
    var root = open.root, header = root.querySelector("[data-header]").checked;
    var rows = open.rows, head = header && rows.length ? rows[0] : null, data = header ? rows.slice(1) : rows;
    var width = rows.reduce(function (m, r) { return Math.max(m, r.length); }, 0);
    var names = []; for (var i = 0; i < width; i++) names.push(head && head[i] !== undefined && head[i] !== null && head[i] !== "" ? head[i] : "column " + (i + 1));
    return {head: head, data: data, names: names};
  }

  function rebuildMapping(keep) {
    var s = state(), box = open.root.querySelector("[data-map]");
    box.textContent = "";
    open.columns.forEach(function (column) {
      if (column.locked) return;
      var select = el("select", {"data-map-col": column.name}, [el("option", {value: "", text: "— not in the file (use the default) —"})]);
      s.names.forEach(function (name, index) { select.appendChild(el("option", {value: String(index), text: name})); });
      var chosen = keep && keep[column.name] !== undefined ? keep[column.name] : "";
      if (!keep) {
        var plain = function (text) { return text.toLowerCase().replace(/[^a-z0-9]/g, ""); };      // "E-mail", "e mail" and "email" are the same name
        var match = s.names.findIndex(function (n) { return plain(n) === plain(column.name); });
        if (match < 0 && !s.head && s.names.length === open.columns.filter(function (c) { return !c.locked; }).length) match = open.columns.filter(function (c) { return !c.locked; }).indexOf(column);
        chosen = match >= 0 ? String(match) : "";
      }
      select.value = chosen;
      box.appendChild(el("div", {"class": "dlg-row"}, [el("label", {text: column.name + " (" + column.type + ")"}), select]));
    });
  }

  function mapping() {
    var map = {};
    open.root.querySelectorAll("[data-map-col]").forEach(function (s) { if (s.value !== "") map[s.getAttribute("data-map-col")] = parseInt(s.value, 10); });
    return map;
  }

  function inserts() {
    var s = state(), map = mapping(), emptyNull = open.root.querySelector("[data-empty-null]").checked;
    return s.data.map(function (cells) {
      var row = {};
      Object.keys(map).forEach(function (name) {
        var value = cells[map[name]];
        if (value === undefined || value === "") value = emptyNull ? null : "";          // a null cell (JSON null, empty Excel cell) is always NULL
        row[name] = value;
      });
      return row;
    });
  }

  function refresh() {
    var root = open.root, s = state(), line = root.querySelector("[data-problem]"), table = root.querySelector("[data-preview]");
    var problem = "";
    if (open.error) problem = open.error;
    else if (!open.rows.length) problem = "Choose a CSV, JSON or Excel file.";
    else if (!s.data.length) problem = "The file has no data rows.";
    else if (open.cut || s.data.length > MAX_ROWS) problem = "The file has " + (open.cut ? "more than " + MAX_ROWS.toLocaleString() : s.data.length.toLocaleString()) + " rows; import at most " + MAX_ROWS.toLocaleString() + " at a time (split the file).";
    else if (!Object.keys(mapping()).length) problem = "Map at least one table column to a column of the file.";
    line.textContent = problem; line.hidden = !problem;
    root.querySelector("[data-dlg-save]").disabled = !!problem;
    root.querySelector("[data-summary]").textContent = open.rows.length ? s.data.length.toLocaleString() + " row" + (s.data.length === 1 ? "" : "s") + " in the file, " + s.names.length + " column" + (s.names.length === 1 ? "" : "s") + "." : "";
    table.textContent = "";
    if (problem && !s.data.length) return;
    var map = mapping(), names = Object.keys(map), head = el("tr");
    names.forEach(function (n) { head.appendChild(el("th", {text: n})); });
    table.appendChild(el("thead", {}, [head]));
    var body = el("tbody");
    inserts().slice(0, PREVIEW).forEach(function (row) {
      var tr = el("tr");
      names.forEach(function (n) { var td = el("td", {text: row[n] === null ? "NULL" : row[n]}); if (row[n] === null) td.className = "null"; tr.appendChild(td); });
      body.appendChild(tr);
    });
    table.appendChild(body);
  }

  function kindOf(file) {
    var name = (file.name || "").toLowerCase();
    if (/\.xlsx$/.test(name)) return "xlsx";
    if (/\.(json|jsonl|ndjson)$/.test(name)) return "json";
    return "csv";
  }

  // Show only the choices that belong to the kind of file: the delimiter for CSV, the sheet for Excel; JSON with keys fixes the header row.
  function arrange() {
    var root = open.root, header = root.querySelector("[data-header]");
    root.querySelector("[data-row-delimiter]").hidden = open.kind !== "csv";
    root.querySelector("[data-row-sheet]").hidden = open.kind !== "xlsx";
    if (open.objects) header.checked = true;
    header.disabled = !!open.objects;
  }

  function fail(message) { open.rows = []; open.cut = false; open.objects = false; open.error = message; arrange(); rebuildMapping(null); refresh(); }

  function loaded(rows, objects, cut) {
    open.rows = rows; open.objects = objects; open.cut = !!cut; open.error = "";
    arrange(); rebuildMapping(null); refresh();
  }

  function readSheet(file, sheet) {
    var form = new FormData(), token = (document.querySelector("#changeModal input[name=csrfmiddlewaretoken]") || {}).value || "";
    form.append("file", file); form.append("db", open.ctx.db); if (sheet) form.append("sheet", sheet);
    var current = open;
    fetch("/c/" + encodeURIComponent(open.ctx.server) + "/import/parse/", {method: "POST", body: form, credentials: "same-origin",
      headers: {"X-CSRFToken": token, "X-Requested-With": "fetch"}})
      .then(function (response) { return response.json().then(function (data) { return {ok: response.ok, data: data}; }); })
      .then(function (answer) {
        if (open !== current) return;
        if (!answer.ok) { fail(answer.data.error || "That workbook could not be read."); return; }
        var select = open.root.querySelector("[data-sheet]");
        select.textContent = "";
        answer.data.sheets.forEach(function (name) { select.appendChild(el("option", {value: name, text: name})); });
        select.value = answer.data.sheet;
        loaded(answer.data.rows, false, answer.data.cut);
      })
      .catch(function () { if (open === current) fail("That workbook could not be read."); });
  }

  function load(file) {
    if (!file) return;
    if (file.size > MAX_BYTES) { fail("That file is larger than 5 MB. Split it into smaller files."); return; }
    open.kind = kindOf(file); open.file = file;
    if (open.kind === "xlsx") { readSheet(file, ""); return; }
    var reader = new FileReader();
    reader.onload = function () {
      open.text = String(reader.result);
      if (open.kind === "json") {
        try { var parsed = parseJson(open.text); loaded(parsed.rows, parsed.objects, false); }
        catch (error) { fail(error.message); }
        return;
      }
      var delimiter = guessDelimiter(open.text);
      open.root.querySelector("[data-delimiter]").value = delimiter === "\t" ? "tab" : delimiter;
      open.error = ""; open.objects = false; open.cut = false;
      arrange();
      reparse(false);
    };
    reader.readAsText(file);
  }

  function reparse(keepMapping) {
    var chosen = open.root.querySelector("[data-delimiter]").value;
    open.rows = parseCsv(open.text || "", chosen === "tab" ? "\t" : chosen);
    var keep = null;
    if (keepMapping) { keep = {}; var current = mapping(); Object.keys(current).forEach(function (k) { keep[k] = current[k]; }); }
    rebuildMapping(keep);
    refresh();
  }

  function openDialog(ctx) {
    close();
    var delimiter = el("select", {"data-delimiter": ""});
    [[",", "comma ( , )"], [";", "semicolon ( ; )"], ["tab", "tab"], ["|", "pipe ( | )"]].forEach(function (d) { delimiter.appendChild(el("option", {value: d[0], text: d[1]})); });
    var header = el("input", {type: "checkbox", "data-header": ""}); header.checked = true;
    var emptyNull = el("input", {type: "checkbox", "data-empty-null": ""}); emptyNull.checked = true;
    var sheet = el("select", {"data-sheet": ""});
    var file = el("input", {type: "file", accept: ".csv,.tsv,.txt,.json,.jsonl,.ndjson,.xlsx,text/csv,application/json,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "data-file": ""});
    var root = el("div", {"class": "cyber-modal", "data-iodlg": ""}, [el("div", {"class": "cyber-dialog dlg tdlg", role: "dialog", "aria-modal": "true"}, [
      el("div", {"class": "modal-top"}, [el("span", {text: "IMPORT into " + ctx.schema + "." + ctx.table}), el("button", {type: "button", "data-dlg-close": "", "aria-label": "Close", text: "✕"})]),
      el("div", {"class": "dlg-row"}, [el("label", {text: "File"}), file]),
      el("p", {"class": "dlg-hint", text: "CSV, JSON, JSON Lines or Excel (.xlsx): up to 5 MB and 5,000 rows."}),
      el("div", {"class": "dlg-row", "data-row-delimiter": ""}, [el("label", {text: "Delimiter"}), delimiter]),
      el("div", {"class": "dlg-row", "data-row-sheet": "", hidden: "hidden"}, [el("label", {text: "Sheet"}), sheet]),
      el("label", {"class": "dlg-check"}, [header, document.createTextNode(" The first row holds the column names")]),
      el("label", {"class": "dlg-check"}, [emptyNull, document.createTextNode(" Empty cells become NULL (otherwise an empty text)")]),
      el("p", {"class": "dlg-grants-head"}, [el("strong", {text: "Which file column goes into which table column"})]),
      el("div", {"data-map": ""}),
      el("p", {"class": "dlg-hint", "data-summary": ""}),
      el("div", {"class": "scroll"}, [el("table", {"data-preview": ""})]),
      el("p", {"class": "dlg-hint", text: "Nothing is imported yet. “Review import” shows what will be added; all rows are saved together, recorded in the audit log, and can be undone from there."}),
      el("p", {"class": "dlg-problem", "data-problem": "", hidden: "hidden"}),
      el("div", {"class": "dlg-foot"}, [el("button", {type: "button", "class": "btn", "data-dlg-close": "", text: "Close"}),
        el("button", {type: "button", "class": "btn primary", "data-dlg-save": "", disabled: "disabled", text: "Review import…"})]),
    ])]);
    open = {root: root, ctx: ctx, rows: [], columns: ctx.columns, text: "", kind: "csv", file: null, objects: false, cut: false, error: ""};
    document.body.appendChild(root);
    rebuildMapping(null);
    refresh();
    file.addEventListener("change", function () { load(file.files[0]); });
    sheet.addEventListener("change", function () { if (open.file) readSheet(open.file, sheet.value); });
    delimiter.addEventListener("change", function () { reparse(false); });
    header.addEventListener("change", function () { rebuildMapping(null); refresh(); });
    emptyNull.addEventListener("change", refresh);
    root.addEventListener("change", function (event) { if (event.target.hasAttribute("data-map-col")) refresh(); });
    root.addEventListener("click", function (event) {
      if (event.target === root || event.target.closest("[data-dlg-close]")) { close(); return; }
      if (event.target.closest("[data-dlg-save]")) save();
    });
  }

  function save() {
    var current = open, rows = inserts(), button = current.root.querySelector("[data-dlg-save]"), line = current.root.querySelector("[data-problem]");
    button.disabled = true;
    window.pgdasReview.start({
      server: current.ctx.server, db: current.ctx.db,
      rows: {schema: current.ctx.schema, table: current.ctx.table, edits: [], inserts: rows, deletes: []},
      onError: function (text) { line.textContent = text; line.hidden = false; },
      onSuccess: function (result) {
        close();
        toast(result.message || "Imported.");
        document.dispatchEvent(new CustomEvent("pgdas:changed", {detail: {server: current.ctx.server, redraw: true}}));
      },
    }).then(function () { if (open === current) refresh(); });
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-import-csv]");
    if (!button) return;
    var grid = button.closest("[data-grid]"), holder = button.closest("[data-structure]");
    if (!grid || !holder) return;
    var meta = JSON.parse(grid.getAttribute("data-grid")), where = JSON.parse(holder.getAttribute("data-structure"));
    openDialog({server: where.server, db: where.db, schema: meta.schema, table: meta.table, columns: meta.columns});
  });
  document.addEventListener("keydown", function (event) {
    var review = document.getElementById("changeModal");
    if (event.key === "Escape" && open && (!review || review.hidden)) close();
  });
})();
