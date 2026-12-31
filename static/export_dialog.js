// The Export popup: choose one or several tables of a schema, the format and its options, then save a file or look at it as text.
// Opened by any button with data-export-open (the address of explorer.views.export_tables). Server values are shown as text only.
(function () {
  "use strict";
  var VIEW_LIMIT = 500000, root = null;

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "text") node.textContent = attrs[key]; else if (key === "class") node.className = attrs[key]; else node.setAttribute(key, attrs[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(typeof child === "string" ? document.createTextNode(child) : child); });
    return node;
  }
  function select(name, choices) {
    var node = el("select", {name: name});
    choices.forEach(function (c) { node.appendChild(el("option", {value: c[0], text: c[1]})); });
    return node;
  }
  function check(name, label, on) {
    var box = el("input", {type: "checkbox", name: name, value: "1"}); box.checked = on;
    return el("label", {class: "xrow"}, [box, label]);
  }
  function row(label, control) { return el("label", {class: "xrow"}, [el("span", {text: label}), control]); }
  function group(title, children) { return el("fieldset", {}, [el("legend", {text: title})].concat(children)); }
  function csrf() { return (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || ""; }
  function close() { if (root) { root.remove(); root = null; document.removeEventListener("keydown", onKey); } }
  function onKey(event) { if (event.key === "Escape") close(); }

  function open(button) {
    close();
    var url = button.getAttribute("data-export-open"), db = button.getAttribute("data-db"), schema = button.getAttribute("data-schema");
    var chosen = button.getAttribute("data-table");
    var tables = el("select", {name: "table", multiple: "", "aria-label": "Tables"});
    var all = el("button", {type: "button", class: "btn", text: "Select all"}), none = el("button", {type: "button", class: "btn", text: "Unselect all"});
    var format = select("format", [["csv", "CSV"], ["json", "JSON"], ["sql", "SQL"]]);
    var csvBox = group("CSV options", [
      row("Columns separated with", select("separator", [["comma", "comma ( , )"], ["semicolon", "semicolon ( ; )"], ["tab", "tab"], ["pipe", "pipe ( | )"]])),
      row("Write NULL as", el("input", {type: "text", name: "null", maxlength: "20", placeholder: "(empty)"})),
      check("header", "Put column names in the first row", true),
      check("safe", "Stop spreadsheets running values as formulas (adds ' before = + - @ text)", true)]);
    var sqlBox = group("SQL options", [row("Include", select("contents", [["both", "structure and data"], ["data", "data only"], ["structure", "structure only"]]))]);
    var toFile = el("input", {type: "radio", name: "output", value: "file"}), toText = el("input", {type: "radio", name: "output", value: "text"});
    toFile.checked = true;
    var filename = el("input", {type: "text", name: "filename", maxlength: "100", placeholder: "table or database name"});
    var compression = select("compression", [["none", "none"], ["zip", "ZIP"], ["gzip", "gzip"]]);
    var fileRows = el("div", {}, [row("File name", filename), row("Compression", compression)]);
    var note = el("p", {class: "muted", role: "status"});
    var text = el("textarea", {readonly: "", "aria-label": "Exported text"}); text.hidden = true;
    var go = el("button", {type: "submit", class: "btn primary", text: "Export"}), cancel = el("button", {type: "button", class: "btn", text: "Close"});
    var form = el("form", {}, [
      group("Tables in " + schema, [el("div", {class: "xrow"}, [all, none]), tables]),
      group("Format", [row("Export as", format)]), csvBox, sqlBox,
      group("Output", [el("label", {class: "xrow"}, [toFile, "Save to a file"]), fileRows, el("label", {class: "xrow"}, [toText, "View as text"])]),
      note, text, el("div", {class: "modal-buttons"}, [go, cancel])]);
    root = el("div", {class: "cyber-modal"}, [el("div", {class: "cyber-dialog dlg xdlg", role: "dialog", "aria-modal": "true", "aria-label": "Export"}, [el("h2", {text: "Export from " + db}), form])]);
    document.body.appendChild(root);
    document.addEventListener("keydown", onKey);

    function picked() { return Array.prototype.filter.call(tables.options, function (o) { return o.selected; }).map(function (o) { return o.value; }); }
    function refresh() {
      csvBox.hidden = format.value !== "csv"; sqlBox.hidden = format.value !== "sql";
      fileRows.hidden = toText.checked; if (toFile.checked) text.hidden = true;
      var several = picked().length > 1 && format.value !== "sql";
      note.textContent = several && toFile.checked ? "Several tables: you get one ZIP with a " + format.value.toUpperCase() + " file for each." : "";
      go.disabled = !picked().length || (toText.checked && several);
      if (toText.checked && several) note.textContent = "To view as text, choose one table (or SQL), or save to a file.";
    }
    form.addEventListener("change", refresh);
    all.addEventListener("click", function () { Array.prototype.forEach.call(tables.options, function (o) { o.selected = true; }); refresh(); });
    none.addEventListener("click", function () { Array.prototype.forEach.call(tables.options, function (o) { o.selected = false; }); refresh(); });
    cancel.addEventListener("click", close);
    root.addEventListener("click", function (event) { if (event.target === root) close(); });
    refresh();

    fetch(url + "?db=" + encodeURIComponent(db) + "&schema=" + encodeURIComponent(schema), {credentials: "same-origin", headers: {"X-Requested-With": "fetch"}})
      .then(function (r) { return r.json(); }).then(function (d) {
        if (!d.tables) { note.textContent = d.error || "Could not list the tables."; return; }
        d.tables.forEach(function (t) {
          var option = el("option", {value: t.name, text: t.kind === "table" ? t.name : t.name + "  (" + t.kind + ")"});
          option.selected = t.name === chosen; tables.appendChild(option);
        });
        refresh();
        if (!note.textContent) note.textContent = "Up to " + d.limit.toLocaleString() + " rows per table.";
      }).catch(function () { note.textContent = "Could not list the tables."; });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var data = new FormData(form), view = toText.checked;
      data.append("db", db); data.append("schema", schema);
      if (view) data.set("compression", "none");
      go.disabled = true; note.textContent = "Exporting…"; text.hidden = true;
      fetch(url, {method: "POST", credentials: "same-origin", headers: {"X-CSRFToken": csrf(), "X-Requested-With": "fetch"}, body: data}).then(function (r) {
        if (!r.ok) return r.json().then(function (a) { throw new Error(a.error || "The export did not work."); });
        var cut = r.headers.get("X-PGDAS-Cut"), limit = r.headers.get("X-PGDAS-Limit");
        var named = /filename="?([^";]+)"?/.exec(r.headers.get("Content-Disposition") || "");
        var encoded = /filename\*=utf-8''([^;]+)/i.exec(r.headers.get("Content-Disposition") || "");
        var name = encoded ? decodeURIComponent(encoded[1]) : named ? named[1] : "export";
        var warning = cut ? " Only the first " + Number(limit).toLocaleString() + " rows were exported of: " + decodeURIComponent(cut) + "." : "";
        return r.blob().then(function (blob) {
          if (view) {
            return blob.slice(0, VIEW_LIMIT).text().then(function (shown) {
              text.value = shown; text.hidden = false;
              note.textContent = (blob.size > VIEW_LIMIT ? "Showing the beginning only; save to a file to get it all." : "") + warning;
            });
          }
          var link = el("a", {href: URL.createObjectURL(blob), download: name});
          document.body.appendChild(link); link.click(); link.remove();
          setTimeout(function () { URL.revokeObjectURL(link.href); }, 60000);
          note.textContent = "Saved " + name + "." + warning;
        });
      }).catch(function (error) { note.textContent = error.message || "The export did not work."; }).then(function () { go.disabled = false; });
    });
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-export-open]");
    if (button) { event.preventDefault(); open(button); }
  });
})();
