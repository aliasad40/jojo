# UI guide

One look across the panel. Bootstrap 5.3 + Bootstrap Icons 1.13 (vendored), htmx 2.0. `app/static/css/panel.css` implements the classes below; templates only use them.

## Page skeleton

```html
{% extends "base.html" %}
{% block title %}Customers{% endblock %}
{% block content %}
<div class="page-head">
  <div>
    <h1 class="page-title"><i class="bi bi-people"></i> Customers</h1>
    <p class="page-sub">Search by Customer ID, name, CNIC, mobile or username</p>
  </div>
  <div class="page-actions">
    <a class="btn btn-primary" href="..."><i class="bi bi-plus-lg"></i> New customer</a>
  </div>
</div>

<div class="filter-bar">  <!-- a <form>: inputs in one row on desktop, stacked on phone --> </div>

<div class="table-card">
  <table class="table table-hover align-middle mb-0 table-mobile">
    <thead><tr><th>Customer ID</th>...</tr></thead>
    <tbody><tr><td data-label="Customer ID">FSD-0001</td>...</tr></tbody>
  </table>
</div>
{% endblock %}
```

- A filter form with many fields uses `filter-bar filter-grid` and Bootstrap rows (`row g-2` + `col-*`) inside, grouped under small headings.
- `table-mobile`: below 768 px each row becomes a card; every `<td>` needs `data-label`.
- Empty list: `<div class="empty-state"><i class="bi bi-inbox"></i><p>No customers yet.</p><a class="btn btn-primary" ...>Add the first one</a></div>`.
- Sections inside a page: `<div class="panel-card"><div class="panel-card-head">Title <span>actions</span></div><div class="panel-card-body">...</div></div>`.
- KPI tiles: `<div class="kpi"><div class="kpi-icon bg-primary-subtle text-primary"><i class="bi bi-wifi"></i></div><div><div class="kpi-label">Online now</div><div class="kpi-value">12</div></div></div>`.
- Detail key/value lists: `<dl class="kv"><dt>CNIC</dt><dd>35202-1234567-1</dd></dl>`.

## Status badges

`<span class="badge-status status-{{ value }}">{{ label }}</span>`, where value is one of:
`active, draft, suspended, expired, disabled, closed` (service/customer), `unpaid, partial, paid, void` (invoice),
`open, in_progress, resolved` (ticket), `critical, warning` (alert), `high, normal` (priority).

## Forms

- One column on phones, two on wide screens: wrap fields in `<div class="row g-3">` with `col-12 col-md-6`.
- Field partial: `{% include "core/_fields.html" %}` (core) or the app's own `_field.html`; errors under the field in `invalid-feedback d-block`.
- Primary action bottom-right: `<div class="form-actions"><a class="btn btn-light">Cancel</a><button class="btn btn-primary">Save</button></div>`.
- Destructive buttons `btn-outline-danger` with a `confirm()`.

## Icons per menu

Dashboard `bi-speedometer2` · Customers `bi-people` · Packages `bi-box-seam` · Online Users `bi-wifi` · Billing `bi-receipt` · Finance `bi-graph-up-arrow` · Helpdesk `bi-headset` · Compliance `bi-shield-check` · NMS `bi-hdd-network` · Settings `bi-gear` · Users `bi-person-badge` · Audit Log `bi-journal-text`.

## Wording

Short English labels, sentence case ("New customer", not "Add New Customer"). Money as `Rs 1,373.00`. Dates `01-12-2026`, times `14:05` (Asia/Karachi).
