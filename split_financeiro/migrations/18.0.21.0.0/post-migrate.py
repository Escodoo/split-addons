"""18.0.21.0.0 - Etapa 5 (partes 5.0 e 5.1).

1. Cria os serviços que faltavam e preenche justificativa, contrato e
   serviço nas regras de conciliação conhecidas (só o que estiver vazio).
2. Liga cada linha das contas que vieram do site à sua despesa (linha + mês),
   para o PAGO saber de qual célula é cada pagamento.
"""

import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.split_financeiro.models.account_reconcile_model import (
    preencher_regras_padrao,
)

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    for linha in preencher_regras_padrao(env):
        _logger.info(f"split_financeiro: {linha}")

    Caixa = env["split.despesa.site"].sudo()
    for rec in Caixa.search([("move_id", "!=", False)], order="id"):
        livres = rec.move_id.invoice_line_ids.filtered(
            lambda lin: lin.display_type == "product"
            and lin.price_unit > 0
            and not lin.split_despesa_site_id
        )
        if not livres:
            continue
        # Preferência: a linha do mesmo budget com o valor mais parecido.
        do_budget = livres.filtered(
            lambda lin: str(rec.budget_id.id)  # noqa: B023
            in {
                i
                for chave in (lin.analytic_distribution or {})
                for i in str(chave).split(",")
            }
        )
        candidatas = do_budget or livres
        alvo = min(
            candidatas,
            key=lambda lin: (
                abs((lin.price_unit or 0.0) - (rec.valor_site or 0.0)),
                lin.id,
            ),
        )
        alvo.with_context(split_do_site=True).write({"split_despesa_site_id": rec.id})
