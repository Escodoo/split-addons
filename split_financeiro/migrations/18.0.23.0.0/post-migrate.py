"""18.0.23.0.0 - extratos BB em PDF (Rende Fácil, CDB/RDB, Fundos) e fatura do
cartão em xlsx: regras das etiquetas, regra do pagamento de fatura na conta
corrente, contas que dispensam contrato e serviço (440100, 113500, 660200) e
budget de rendimentos, IR e IOF de cada diário. Só completa o que falta."""

import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.split_financeiro.models.configurar_brasil import DIARIOS_BR
from odoo.addons.split_financeiro.models.extrato_bb import regras_extratos_bb

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    codigos = [d[1] for d in DIARIOS_BR]
    empresas = (
        env["account.journal"]
        .sudo()
        .with_context(active_test=False)
        .search([("code", "in", codigos), ("type", "=", "bank")])
        .mapped("company_id")
    )
    for empresa in empresas.filtered(lambda e: e.currency_id.name == "BRL"):
        for linha in regras_extratos_bb(env, empresa):
            _logger.info(f"split_financeiro ({empresa.name}): {linha}")
