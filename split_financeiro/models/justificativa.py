from odoo import fields, models


class SplitJustificativa(models.Model):
    _name = "split.justificativa"
    _description = "Justificativa"
    _order = "name"

    name = fields.Char("Justificativa", required=True, index=True)
    active = fields.Boolean("Ativa", default=True)

    # Colunas da t_justificativas usadas pelo site.
    split_budget_geral = fields.Char("Budget geral")
    split_natureza = fields.Char("Natureza")

    _sql_constraints = [
        ("name_uniq", "unique(name)", "Essa justificativa já existe."),
    ]
