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

## Themes

Five themes, picked per user from the top-bar account menu (POST to `core:set_theme`); staff without a choice get `SiteSettings.default_theme`. `base.html` renders `<html data-theme="{{ theme }}">` (plus `data-bs-theme="dark"` for midnight).

| Key | Look | Sidebar | Primary (text on it) |
|---|---|---|---|
| `ocean` (default) | corporate blue | `#0F172A` | `#2563EB` (white) |
| `plum` | Odoo 17 style, light sidebar, teal `#017E84` accents | `#FFFFFF` | `#714B67` (white) |
| `midnight` | full dark | `#0B1120` | `#22C55E` (`#0F172A`) |
| `emerald` | green | `#064E3B` | `#047857` (white) |
| `sunset` | warm orange | `#1C1917` | `#C2410C` (white) |

Rules:
- Every colour in `panel.css` is an `--ip-*` variable; a theme is one `[data-theme="key"]` block that redefines them. Bootstrap's `--bs-primary`, links, `btn-primary`, focus ring, nav pills, pagination, checkboxes and dropdowns are mapped to these variables, so use Bootstrap classes (`btn-primary`, `text-primary`, `bg-primary-subtle`) and never hard-code a hex colour in a template.
- Text colours are checked for WCAG AA (4.5:1) on their background. `#059669` and `#EA580C` fail with white text, so emerald and sunset use `#047857` and `#C2410C` for solid fills.
- Status badges use the `--ip-st-*` variables; midnight has its own dark set so every status stays readable.
- Print is always light, whatever the screen theme.
- Adding a theme: add the key to `core.models.THEMES`, a `[data-theme="key"]` block (override only what differs from ocean), a `--ip-sw-key` swatch and a `.sw-key` rule.

## Branding

After login the sidebar (and phone top bar) shows only the company logo; without a logo it shows a rounded badge with `short_code` (up to 3 letters), labelled with the company name for screen readers. The login and locked pages show logo + company name.

Pages may add to `<head>` with `{% block extra_head %}`. Right-to-left content (e.g. Urdu) goes in an element with `dir="rtl"`; list padding and icon gaps mirror automatically.
