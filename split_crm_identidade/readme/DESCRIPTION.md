Split Studio visual identity on the CRM views opened by the **EVENTOS**,
**INTAKE**, **SERVIÇOS** and **PIs** menu entries (from
`split_crm_pipelines`). The rest of Odoo keeps the standard look. Data and CSS
only, no Python.

| Item | Value |
|---|---|
| Background | `#FFF1E2` |
| Text | `#003F59` |
| Accent (replaces the Odoo purple) | `#A054A0` |
| View title and kanban columns | Rubik Mono One |
| Card name, form title, tabs, sections | Anton |
| Body text | Arvo |

It provides:

- Colors, fonts and the card redesign (`static/src/css/split_crm.css`).
- Kanban, list and form views bound to the CRM pipeline menu entries.
- Kanban card with logo, stars, 🏢/👤 and the next activity bubble.
- Company logo with the contact photo on the lead form.
- Animated GIF on the "✉️ em contato" column header.

Uninstalling removes only the visual layer: pipelines, fields and leads stay.
