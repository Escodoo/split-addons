# pylint: disable=consider-merging-classes-inherited
from odoo import fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    split_origem = fields.Selection(
        [("odoo", "Odoo"), ("site", "Site SplitCoin")],
        "Origem",
        default="odoo",
        index=True,
        copy=False,
        help="De onde veio esta conta: lançada no Odoo ou gerada a partir do site.",
    )
    split_conta_prevista_id = fields.Many2one(
        "account.journal",
        "Conta de pagamento prevista",
        copy=False,
        help="Conta bancária escolhida na caixa Despesas do site.",
    )
    split_despesa_site_ids = fields.One2many(
        "split.despesa.site", "move_id", "Despesas do site", readonly=True
    )
