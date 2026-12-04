// PTA Commencement Inspection Report (compliance/inspection_report.html): builds the tables from TABLES, keeps
// the form in `state`, autosaves it to the server; Download PDF saves first. Example values are placeholders only.
(function () {
  "use strict";
  var root = document.getElementById("pta");
  if (!root) return;

  function obj(v) { return v && typeof v === "object" && !Array.isArray(v) ? v : {}; }
  function json(id) { try { return JSON.parse(document.getElementById(id).textContent); } catch (e) { return {}; } }
  // Table layout (columns, sample rows as placeholders): compliance/inspection.py, shared with the PDF.
  var TABLES = json("pta-tables");

  var saved = obj(json("pta-data"));
  var defaults = obj(json("pta-defaults"));
  var state = {fields: obj(saved.fields), tables: obj(saved.tables), checklist: obj(saved.checklist),
    done: obj(saved.done)};
  if (!Object.keys(saved).length) {  // a fresh form starts from Settings (company, district, NOC address)
    state.fields.company = defaults.company || "";
    state.fields.district = defaults.district || "";
    if (defaults.address || defaults.district) state.tables.t1 = [[defaults.address || "", defaults.district || "",
      "", "", "", ""]];
  }

  function blankRow(id) { return TABLES[id].cols.map(function () { return ""; }); }
  function rowsOf(id) {
    var rows = state.tables[id];
    if (!Array.isArray(rows)) rows = state.tables[id] = TABLES[id].rows.map(function () { return blankRow(id); });
    return rows;
  }

  // ------------------------------------------------------------------ autosave
  var status = document.getElementById("pta-status");
  var timer = null, lastSave = Promise.resolve(true);
  function save(keepalive) {
    timer = null;
    lastSave = fetch(root.dataset.saveUrl, {method: "POST", credentials: "same-origin", keepalive: !!keepalive,
      headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf}, body: JSON.stringify(state)})
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (j) { status.textContent = "Saved " + j.saved; return true; })
      .catch(function () {
        status.textContent = "Not saved (logged out or offline?). Your next change retries.";
        return false;
      });
    return lastSave;
  }
  function changed() {
    status.textContent = "Saving…";
    clearTimeout(timer);
    timer = setTimeout(save, 1000);
  }
  window.addEventListener("pagehide", function () { if (timer) { clearTimeout(timer); save(true); } });

  // ------------------------------------------------------------------ tables
  function grow(el) {
    if (!el.offsetParent) return;  // hidden step: sized when it is shown
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
  }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function th(text, rowspan, colspan) {
    var c = el("th", "", text);
    if (rowspan) c.rowSpan = rowspan;
    if (colspan) c.colSpan = colspan;
    return c;
  }

  function renderTable(id) {
    var spec = TABLES[id], box = root.querySelector('[data-table="' + id + '"]');
    var rows = rowsOf(id), table = el("table", "pta-table" + (spec.small ? " pta-small" : ""));
    var head = el("thead"), tr = el("tr"), g = spec.group;
    if (spec.sno) tr.appendChild(th(spec.sno, g && 2));
    spec.cols.forEach(function (col, j) {
      if (g && j === g.at) tr.appendChild(th(g.label, 0, 2));
      else if (!g || j !== g.at + 1) tr.appendChild(th(col, g && 2));
    });
    if (spec.dynamic) tr.appendChild(th("", g && 2)).className = "no-print pta-act";
    head.appendChild(tr);
    if (g) {
      var sub = el("tr");
      sub.appendChild(th(spec.cols[g.at]));
      sub.appendChild(th(spec.cols[g.at + 1]));
      head.appendChild(sub);
    }
    table.appendChild(head);

    var body = el("tbody");
    rows.forEach(function (row, i) {
      var r = el("tr");
      if (spec.sno) r.appendChild(el("td", "pta-sno", String(i + 1)));
      spec.cols.forEach(function (col, j) {
        var td = el("td"), ta = el("textarea");
        ta.rows = 1;
        ta.value = row[j] == null ? "" : String(row[j]);
        ta.placeholder = (spec.rows[i] || [])[j] || "";
        ta.setAttribute("aria-label", col.replace("\n", " ") + ", row " + (i + 1));
        ta.addEventListener("input", function () { row[j] = ta.value; grow(ta); changed(); });
        td.appendChild(ta);
        r.appendChild(td);
      });
      if (spec.dynamic) {
        var act = el("td", "no-print pta-act"), del = el("button", "btn btn-sm btn-link text-danger p-0", "✕");
        del.type = "button";
        del.setAttribute("aria-label", "Remove row " + (i + 1));
        del.addEventListener("click", function () { rows.splice(i, 1); renderTable(id); changed(); });
        act.appendChild(del);
        r.appendChild(act);
      }
      body.appendChild(r);
    });
    table.appendChild(body);

    box.replaceChildren(table);
    if (spec.dynamic) {
      var add = el("button", "btn btn-sm btn-outline-secondary no-print mt-1", "＋ Add row");
      add.type = "button";
      add.addEventListener("click", function () { rows.push(blankRow(id)); renderTable(id); changed(); });
      box.appendChild(add);
    }
    box.querySelectorAll("textarea").forEach(grow);
  }
  Object.keys(TABLES).forEach(renderTable);

  // ------------------------------------------------------------------ inline fields, checklist, done
  root.querySelectorAll("[data-field]").forEach(function (f) {
    var key = f.dataset.field;
    f.value = state.fields[key] == null ? "" : String(state.fields[key]);
    f.addEventListener("input", function () { state.fields[key] = f.value; changed(); });
  });
  root.querySelectorAll("[data-check]").forEach(function (c) {
    var key = c.dataset.check;
    c.checked = state.checklist[key] === true;
    c.addEventListener("change", function () { state.checklist[key] = c.checked; changed(); });
  });
  function paintDone(n) {
    var on = state.done["step" + n] === true, btn = root.querySelector('[data-done="' + n + '"]');
    btn.className = "btn btn-sm " + (on ? "btn-success" : "btn-outline-success");
    btn.textContent = on ? "✓ Done" : "Mark as Done";
    btn.setAttribute("aria-pressed", String(on));
    root.querySelector('[data-step="' + n + '"] .pta-tick').hidden = !on;
  }
  root.querySelectorAll("[data-done]").forEach(function (btn) {
    var n = btn.dataset.done;
    btn.addEventListener("click", function () { state.done["step" + n] = !(state.done["step" + n] === true);
      paintDone(n); changed(); });
    paintDone(n);
  });

  // ------------------------------------------------------------------ stepper and PDF
  var pages = root.querySelectorAll(".pta-page");
  function show(n) {
    pages.forEach(function (p, i) { p.classList.toggle("pta-off", i !== n); });
    root.querySelectorAll("[data-step]").forEach(function (s, i) {
      s.classList.toggle("active", i === n);
      if (i === n) s.setAttribute("aria-current", "step"); else s.removeAttribute("aria-current");
    });
    pages[n].querySelectorAll("textarea").forEach(grow);
  }
  root.querySelectorAll("[data-step]").forEach(function (s, i) {
    s.addEventListener("click", function () { show(i); });
  });
  show(0);

  // The PDF is made from the saved report: finish any pending save first, so it matches the screen.
  document.getElementById("pta-pdf").addEventListener("click", function (e) {
    var href = this.href;
    e.preventDefault();
    if (timer) { clearTimeout(timer); save(); }
    lastSave.then(function (ok) { if (ok) window.location.href = href; });
  });

  // ------------------------------------------------------------------ fill Annex-A/B from the logs
  var fill = document.getElementById("pta-fill"), fillMsg = document.getElementById("pta-fill-msg");
  fill.addEventListener("click", function () {
    if (!window.confirm("Replace the Annex-A and Annex-B rows with 2 connections from the last 24 hours?")) return;
    fill.disabled = true;
    fillMsg.textContent = "Searching the logs…";
    fetch(root.dataset.fillUrl, {method: "POST", credentials: "same-origin",
      headers: {"X-CSRFToken": root.dataset.csrf}})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error); return j; }); })
      .then(function (j) {
        if (!j.annex_a.length) { fillMsg.textContent = "No connection of a known customer in the last 24 hours."; return; }
        state.tables.annexA = j.annex_a;
        state.tables.annexB = j.annex_b;
        renderTable("annexA");
        renderTable("annexB");
        fillMsg.textContent = "Filled " + j.annex_a.length + " line(s) from the logs.";
        changed();
      })
      .catch(function (e) { fillMsg.textContent = "Could not read the logs: " + (e.message || "error"); })
      .finally(function () { fill.disabled = false; });
  });
})();
