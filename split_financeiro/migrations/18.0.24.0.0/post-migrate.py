"""18.0.24.0.0 - e-mail de solicitação de nota (Equipe Folha): dados da Split
Studio que aparecem na caixa do tomador (só preenche o que estiver vazio)."""

import logging
import re

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

DADOS = {
    "11717663000148": {
        "split_endereco_nota": "Rua Wanderley 947, Perdizes, São Paulo-SP, 05011-001",
        "split_inscricao_municipal": "40554643",
        "split_telefone_nota": "(11) 3862-5868",
    },
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    for empresa in env["res.company"].sudo().search([]):
        dados = DADOS.get(re.sub(r"\D", "", empresa.vat or ""))
        if not dados:
            continue
        vazios = {k: v for k, v in dados.items() if not empresa[k]}
        if vazios:
            empresa.write(vazios)
            _logger.info(
                f"split_financeiro: dados da solicitação de nota preenchidos em "
                f"{empresa.name}."
            )
