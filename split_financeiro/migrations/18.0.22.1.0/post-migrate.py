"""18.0.22.1.0 - Split BR: a 101900 vira a conta de transferência da empresa
(também nas regras que já usavam a genérica do pacote), as contas de
transferência e mútuo viram técnicas (sem justificativa) e entram as regras
de transferência (mesma empresa) e de mútuo (outras empresas do grupo).
Só completa e corrige o que falta."""

import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.split_financeiro.models.configurar_brasil import (
    DIARIOS_BR,
    extratos_e_regras_br,
)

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
        for linha in extratos_e_regras_br(env, empresa):
            _logger.info(f"split_financeiro ({empresa.name}): {linha}")
