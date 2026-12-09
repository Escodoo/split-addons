**Database that already has the pipelines** (e.g. Split production): if teams,
stages or fields with the same names already exist, link each one to this
module **before** installing, by creating its external identifier
(Settings → Technical → External Identifiers, module `split_crm_pipelines`).
The module then updates the existing records instead of creating duplicates,
and leads stay where they are.

| Record | Identifier |
|---|---|
| SCOUT EVENTOS team | `team_eventos` |
| Intake team | `team_intake` |
| PI team | `team_pi` |
| Serviços team | already `sales_team.team_sales_department` |
| Stages | `stage_eventos_mapeado`, `stage_eventos_selecionado`, `stage_eventos_em_contato`, `stage_eventos_follow_up`, `stage_intake_abordagem`, `stage_intake_classificacao`, `stage_intake_recusado`, `stage_intake_arquivado`, `stage_servicos_estimativa`, `stage_servicos_planejamento`, `stage_servicos_fechado`, `stage_servicos_stand_by`, `stage_servicos_geladeira`, `stage_pi_escopo`, `stage_pi_investidor`, `stage_pi_planejamento`, `stage_pi_producao` |
| Existing `x_` fields | `field_<model>__<field>`, e.g. `field_crm_lead__x_ano` |

**Uninstalling** removes everything the module created: fields (and the data
stored in them), pipelines, stages and automations. On a live database, only
upgrade it.
