// "Import .sql file…" above a Tables list (Super Users): choose a file, Check it (run and rolled back), then Import it.
// "Run script…" in the SQL runner is the same dialog for the text in the box.
// The server does the work (explorer/sql_import.py). Everything it says is shown as text.
(function () {
  "use strict";
  var root = null;
  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "text") node.textContent = attrs[key]; else if (key === "class") node.className = attrs[key]; else node.setAttribute(key, attrs[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(child); });
    return node;
  }
  function close() { if (root) { root.remove(); root = null; } }
  function csrf() { return (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || ""; }

  function open(button) {
    close();
    var typed = button.hasAttribute("data-sql-script"), script = typed ? document.getElementById("sql").value : "";
    var url = button.getAttribute(typed ? "data-sql-script" : "data-sql-import"), db = button.getAttribute("data-db"), imported = false;
    var verb = typed ? "Run" : "Import";
    var file = el("input", {type: "file", accept: ".sql", "aria-label": "SQL file"});
    var note = el("p", {role: "status", text: "Check runs the whole " + (typed ? "script" : "file") + " and then undoes it, so you see whether it works before anything changes." +
      (typed ? " Rows returned by SELECT are not shown." : "")});
    var word = el("input", {type: "text", autocomplete: "off", placeholder: "type IMPORT", "aria-label": "Type IMPORT to confirm"}); word.hidden = true;
    var check = el("button", {type: "button", class: "btn primary", text: "Check"});
    var run = el("button", {type: "button", class: "btn danger", text: verb}); run.hidden = true;
    var cancel = el("button", {type: "button", class: "btn", text: "Close"});
    var removes = 0;
    root = el("div", {class: "cyber-modal"}, [el("div", {class: "cyber-dialog dlg xdlg", role: "dialog", "aria-modal": "true", "aria-label": verb + " SQL"},
      [el("h2", {text: typed ? "Run a script in " + db : "Import a .sql file into " + db})].concat(typed ? [] : [file], [note, word, el("div", {class: "modal-buttons"}, [check, run, cancel])]))]);
    document.body.appendChild(root);

    function reset() { run.hidden = true; word.hidden = true; word.value = ""; }
    function send(step) {
      if (typed ? !script.trim() : !file.files[0]) { note.textContent = typed ? "Write the statements in the SQL box first." : "Choose a .sql file."; return; }
      var data = new FormData(); data.append("db", db);
      if (typed) { data.append("file", new Blob([script]), "script.sql"); data.append("source", "runner"); } else data.append("file", file.files[0]); data.append("step", step); data.append("confirm", word.value);
      check.disabled = run.disabled = true; note.textContent = step === "check" ? "Checking…" : (typed ? "Running…" : "Importing…");
      fetch(url, {method: "POST", credentials: "same-origin", headers: {"X-CSRFToken": csrf(), "X-Requested-With": "fetch"}, body: data})
        .then(function (r) {
          if (r.status === 413) return {ok: false, error: "The web server in front of PGDAS refuses a file this big (client_max_body_size)."};
          return r.json();
        }).then(function (d) {
          if (!d.ok) { note.textContent = d.error || "The import did not work."; return; }
          var kinds = d.kinds.map(function (k) { return k[1] + " × " + k[0]; }).join(", ");
          if (d.imported) {
            imported = true; reset(); check.hidden = true; file.disabled = true;
            note.textContent = (typed ? "Done: " : "Imported ") + d.statements + " statements (" + kinds + "). Refresh the Object Browser to see them.";
          } else {
            removes = d.removes; run.hidden = false; word.hidden = !removes;
            note.textContent = (typed ? "The script works: " : "The file works: ") + d.statements + " statements (" + kinds + "). Nothing has changed yet." +
              (removes ? " " + removes + " of them remove things: type IMPORT, then press " + verb + "." : " Press " + verb + " to run it.");
          }
        }).catch(function () { note.textContent = "The request did not complete."; })
        .then(function () { check.disabled = run.disabled = false; });
    }
    file.addEventListener("change", function () { reset(); note.textContent = "Press Check."; });
    check.addEventListener("click", function () { reset(); send("check"); });
    run.addEventListener("click", function () { send("import"); });
    cancel.addEventListener("click", function () { close(); if (imported && !typed) window.location.reload(); });  // the runner keeps the typed text
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-sql-import], [data-sql-script]");
    if (button) { event.preventDefault(); open(button); }
  });
})();
