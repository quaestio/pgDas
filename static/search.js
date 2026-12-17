(function () {
  var form = document.getElementById("searchForm");
  if (!form) return;
  var status = document.getElementById("searchStatus");
  var box = document.getElementById("searchResults");
  var button = document.getElementById("searchButton");
  var running = 0;

  function el(tag, text, attrs) {
    var node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    return node;
  }

  function show(data) {
    box.textContent = "";
    box.hidden = false;
    var found = data.results.length;
    box.appendChild(el("h2", found + " match" + (found === 1 ? "" : "es") + " for “" + data.term + "” in " + data.searched + " of " + data.total + " database" + (data.total === 1 ? "" : "s")));
    if (data.stopped) box.appendChild(el("p", data.stopped, { "class": "badge warn" }));
    var table = el("table");
    var head = el("thead"), row = el("tr");
    ["DATABASE", "KIND", "NAME", "IN"].forEach(function (name) { row.appendChild(el("th", name)); });
    head.appendChild(row);
    table.appendChild(head);
    var body = el("tbody");
    data.results.forEach(function (m) {
      var tr = el("tr");
      tr.appendChild(el("td", m.database));
      tr.appendChild(el("td", m.kind_label.replace(/s$/, "")));
      var name = el("td"), link = el("a", m.name, { href: m.url });
      name.appendChild(link);
      if (m.detail) name.appendChild(el("span", " " + m.detail, { "class": "muted" }));
      tr.appendChild(name);
      tr.appendChild(el("td", (m.schema || "") + (m.parent ? "." + m.parent : ""), { "class": "muted" }));
      body.appendChild(tr);
    });
    table.appendChild(body);
    if (found) {
      var wrap = el("div", null, { "class": "scroll" });
      wrap.appendChild(table);
      box.appendChild(wrap);
    } else {
      box.appendChild(el("p", "Nothing has that in its name. Try fewer letters, or more kinds.", { "class": "muted" }));
    }
    if (data.skipped.length) {
      var list = el("ul", null, { "class": "muted" });
      data.skipped.forEach(function (s) { list.appendChild(el("li", s.database + ": " + s.reason)); });
      box.appendChild(el("p", "Not searched in full:", { "class": "muted" }));
      box.appendChild(list);
    }
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var term = form.q.value.trim();
    var kinds = Array.prototype.filter.call(form.querySelectorAll("input[name=kinds]"), function (c) { return c.checked; }).map(function (c) { return c.value; });
    if (!kinds.length) { status.textContent = "Tick at least one kind."; return; }
    var mine = ++running;
    button.disabled = true;
    status.textContent = "Searching…";
    var query = new URLSearchParams({ q: term, db: form.db.value, kinds: kinds.join(",") });
    fetch(form.dataset.url + "?" + query.toString(), { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" })
      .then(function (response) { return response.json().then(function (data) { return { ok: response.ok, data: data }; }); })
      .then(function (answer) {
        if (mine !== running) return;
        if (!answer.ok) { status.textContent = answer.data.error || "The search was refused."; return; }
        status.textContent = "";
        show(answer.data);
      })
      .catch(function () { if (mine === running) status.textContent = "The search could not be completed."; })
      .then(function () { if (mine === running) button.disabled = false; });
  });
})();
