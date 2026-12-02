// PTA Commencement Inspection Report (compliance/inspection_report.html): builds the tables from TABLES, keeps
// the form in `state`, autosaves it to the server and prints every page. Example values are placeholders only.
(function () {
  "use strict";
  var root = document.getElementById("pta");
  if (!root) return;

  var S = "S.No";
  var TABLES = {
    t1: {dynamic: true, cols: ["Address", "District", "Tehsil", "Union Council", "Latitude", "Longitude"], rows: [
      ["Office No. 123, 1st Floor, Sample Plaza, Kohinoor City, Jaranwala Road, Faisalabad", "Faisalabad",
        "Faisalabad City", "UC-162 (Chak No. 74 JB Thikriwala)", "31.412000° N", "73.113500° E"]]},
    t2: {sno: S, dynamic: true, cols: ["District", "Tehsil", "Union Council", "Name of Area"], rows: [
      ["Faisalabad", "Faisalabad City", "UC-162", "Chak No. 74 JB Thikriwala"],
      ["Faisalabad", "Faisalabad City", "UC-163", "Chak No. 78 JB Jowadi"]]},
    t3: {sno: S, dynamic: true, cols: ["Name of Upstream Provider", "License Type of Upstream Provider",
      "Bandwidth Capacity (Mbps)"], rows: [["Pakistan Telecommunication Company Limited (PTCL)", "Integrated", "10"]]},
    t4: {sno: S, dynamic: true, cols: ["Type of Network", "Mode",
      "Name of Licensee from whom Transport Network is acquired",
      "Type of Licensee from whom Transport Network is acquired", "Length of OFC (Km)"],
      rows: [["Transport Network", "Acquired from Licensee", "PTCL", "LDI", "5 Km"]]},
    t5: {sno: S, dynamic: true, cols: ["Type of Network", "Mode",
      "Name of Licensee from whom last mile Infra is acquired",
      "Type of License from whom last mile Infra is acquired", "Length of OFC (Km)"],
      rows: [["Last Mile Infrastructure", "Acquired from Licensee", "PTCL", "Integrated", "7 Km"]]},
    t7: {sno: "Sr.No", dynamic: true, cols: ["Location of Link A", "Coordinates of Link A", "Location of Link B",
      "Coordinates of Link B", "Frequency", "Bandwidth", "Link Registered with FAB"], rows: [
      ["NOC, Kohinoor City", "31.412000° N, 73.113500° E", "Rooftop PoP, Madina Town", "31.426800° N, 73.091500° E",
        "5800 MHz", "40 MHz", "Yes"]]},
    t8: {sno: S, dynamic: true, cols: ["Equipment Name", "Type of Equipment", "Manufacturer", "Function",
      "Type Approval Status of Terminal Equipment"], rows: [
      ["BRAS – (Model)", "Network Equipment", "Huawei / Cisco / Juniper etc",
        "Session termination, IP assignment and bandwidth control", "Not Applicable"],
      ["AAA / RADIUS Server – (Model)", "Network Equipment", "Huawei / Cisco / Juniper / Dell etc",
        "Subscriber authentication, authorization, accounting and IP log storage", "Not Applicable"],
      ["Switch – (Model)", "Network Equipment", "Huawei / Cisco / Juniper etc", "Core switching at NOC",
        "Not Applicable"],
      ["P2P Radio – (Model)", "Network Equipment", "Huawei / Ubiquiti etc",
        "Wireless point-to-point link (NOC to Madina Town PoP)", "Not Applicable"],
      ["ONT – (Model)", "Terminal Equipment", "Huawei", "Customer-premises GPON terminal with Wi-Fi", "Approved"]]},
    t9: {sno: S, dynamic: true, group: {at: 2, label: "In case of Own BRAS / AAA Server"},
      cols: ["Type of Equipment", "Own / Upstream Provider", "Coordinates are required.",
        "Testing is performed to ensure record / store IP Logs & Subscriber Antecedents as per Annex-A and Annex-B.",
        "Name of Upstream Service Provider who has extended BRAS / AAA Server", "License Type of Service Provider"],
      rows: [["AAA Server", "Own", "31.412000° N, 73.113500° E", "Yes", "Not Applicable", "Not Applicable"],
        ["BRAS", "Own", "31.412000° N, 73.113500° E", "Yes", "Not Applicable", "Not Applicable"]]},
    t10: {sno: S, dynamic: true, cols: ["IP Pool", "CIDR (e.g /24)", "Own / Leased / Upstream IP are being utilized",
      "Name of Upstream Service Provider", "License Type of Service Provider"],
      rows: [["203.0.113.0", "/27", "Upstream IP are being utilized", "PTCL", "Integrated License"]]},
    t11: {dynamic: true, cols: ["Internet Package (Mbps)", "Upload Throughput (Mbps)", "Download Throughput (Mbps)"],
      rows: [["20", "19.4", "19.7"]]},
    t12: {cols: ["Type of Complaint Management System\nOnline / Manual", "Details"], rows: [["Online",
      "Online – web-based ticketing system (support.xyz.com.pk) with 24/7 helpline 041-XXXXXXX and WhatsApp; a " +
      "ticket number is sent to the customer by SMS and resolution time is tracked."]]},
    t13: {dynamic: true, cols: ["Power Arrangement", "Type", "Details (If Any)"], rows: [
      ["Main", "Commercial Power", "FESCO three-phase commercial connection"],
      ["Backup", "UPS", "2 × 3 kVA online UPS, approx. 2 hours backup"],
      ["Backup", "Genset", "15 kVA diesel generator with automatic transfer switch (ATS)"],
      ["Backup", "Solar", "5 kW hybrid solar system with battery bank"]]},
    annexA: {dynamic: true, small: true, cols: ["Private IP", "Private Port", "Public IP", "Public Port", "Dest IP",
      "Dest Port", "Protocol /App", "Session Start Time", "Session End Time", "Subscriber/ User ID", "CNIC/ID",
      "Address", "Phone No."], rows: [
      ["10.10.1.25", "51234", "203.0.113.10", "40001", "142.250.181.14", "443", "TCP / HTTPS", "15-10-2026 11:02:15",
        "15-10-2026 11:07:40", "xyz.fsd.0001", "33100-1234567-1", "House XX, Street YY, Kohinoor City, Faisalabad",
        "0300-1234567"],
      ["10.10.1.26", "49820", "203.0.113.11", "40102", "104.18.32.47", "80", "TCP / HTTP", "15-10-2026 11:10:05",
        "15-10-2026 11:25:31", "xyz.fsd.0002", "33100-7654321-2", "Shop #X, Main Bazar, Madina Town, Faisalabad",
        "0321-7654321"]]},
    annexB: {dynamic: true, small: true, cols: ["Customer ID", "Name", "Mobile", "Alternate Contact", "Email", "CNIC",
      "NTN", "Address", "Area", "City", "Latitude", "Longitude", "Type"], rows: [
      ["FSD-0001", "Mr. YY", "0300-1234567", "0333-1112223", "yyy@example.com", "33100-1234567-1", "Not Applicable",
        "House 12, Street 4", "Kohinoor City", "Faisalabad", "31.413500", "73.115000", "Residential"],
      ["FSD-0002", "ABC Traders", "0321-7654321", "041-2233445", "info@example.com", "33100-7654321-2", "1234567-8",
        "Shop 3, Main Bazar", "Madina Town", "Faisalabad", "31.427000", "73.092000", "Corporate"]]}
  };

  function obj(v) { return v && typeof v === "object" && !Array.isArray(v) ? v : {}; }
  function json(id) { try { return JSON.parse(document.getElementById(id).textContent); } catch (e) { return {}; } }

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
  var timer = null;
  function save(keepalive) {
    timer = null;
    return fetch(root.dataset.saveUrl, {method: "POST", credentials: "same-origin", keepalive: !!keepalive,
      headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf}, body: JSON.stringify(state)})
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (j) { status.textContent = "Saved " + j.saved; })
      .catch(function () { status.textContent = "Not saved (logged out or offline?). Your next change retries."; });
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

  // ------------------------------------------------------------------ stepper and print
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
  // Every page prints, so size every textarea first (hidden steps have no height yet).
  window.addEventListener("beforeprint", function () {
    pages.forEach(function (p) { p.classList.add("pta-printing"); });
    root.querySelectorAll(".pta-page textarea").forEach(grow);
  });
  window.addEventListener("afterprint", function () {
    pages.forEach(function (p) { p.classList.remove("pta-printing"); });
  });
  document.getElementById("pta-print").addEventListener("click", function () { window.print(); });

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
