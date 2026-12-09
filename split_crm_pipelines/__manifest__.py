# Copyright 2026 Escodoo
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Split CRM Pipelines",
    "summary": "Split pipelines (Events, Intake, Services and IPs) with fields, "
    "views, automations and the CRM to Projects bridge",
    "version": "18.0.1.0.0",
    "category": "Sales/CRM",
    "author": "Split Studio",
    "website": "https://github.com/Escodoo/split-addons",
    "license": "AGPL-3",
    "development_status": "Beta",
    "depends": ["crm", "project", "utm", "mail", "base_automation", "l10n_br_crm"],
    "data": [
        "data/models_fields.xml",
        "data/crm_config.xml",
        "data/actions_automations.xml",
        "views/views.xml",
        "views/menus.xml",
    ],
    "demo": [
        "demo/demo.xml",
    ],
    "installable": True,
}
