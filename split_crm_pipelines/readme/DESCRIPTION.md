Split Studio commercial flow in the CRM, as a data-only module (no Python).
The visual identity lives in `split_crm_identidade`, which depends on this
module.

| Block | Content |
|---|---|
| Pipelines | 🎫 SCOUT EVENTOS, 👀 Intake, 🎨 Serviços and 🔶 PI, each with its stages and requirement texts |
| Activities | 29 activity types, with icon, deadline and suggested next activity |
| Master data | "Evento" medium, scout sources, tags and "Evento: …" lost reasons |
| Fields | Official project name, Projects bridge, 🔎 SCOUT tab, Proposals, contact acronym |
| Models | `x_split_proposta` (lead proposals) and `x_split_parcela` (project installments) |
| Views | Compact lead form, INTAKE quick create, SCOUT tab, Project tab, "Fechar trabalho" pop-up, "Mudar status" button, project form |
| Automations | "Fechar trabalho" creates the project (and blocks when data is missing), lead ↔ project sync, acronym renames projects |
| Menu | EVENTOS, INTAKE, SERVIÇOS, PIs and OPORTUNIDADES entries in CRM, plus 3 saved filters for EVENTOS |

No record relies on hardcoded ids. Views use the pipeline code set on the
team (`x_split_pipeline`: eventos, intake, servicos, pi) and the automation
uses the stage flagged "Cria projeto ao entrar".

Demo data (fictitious): 3 companies, a "🎫 EVENTO DEMO 2026" campaign, leads
in each pipeline and a closed Serviços lead that becomes a project with 2
installments through the automation.
