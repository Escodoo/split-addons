# Copyright 2026 Escodoo
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Split CRM Identidade",
    "summary": "Split colors, fonts, kanban card and GIF on the CRM pipeline views",
    "version": "18.0.1.0.0",
    "category": "Sales/CRM",
    "author": "Split Studio",
    "website": "https://github.com/Escodoo/split-addons",
    "license": "AGPL-3",
    "development_status": "Beta",
    "depends": ["crm", "split_crm_pipelines"],
    "data": [
        "data/fields.xml",
        "views/split_crm_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "split_crm_identidade/static/src/css/split_crm.css",
            "split_crm_identidade/static/src/xml/split_kanban_header.xml",
        ],
    },
    "installable": True,
}
