"""18.0.22.0.0 - extratos CSV da Split BR (BB, Inter, Mercado Pago) e regra
do Rende Fácil. Liga os modelos aos diários e cria a regra na empresa que
tem os diários do BB (só completa o que falta)."""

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
