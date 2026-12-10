# pylint: disable=consider-merging-classes-inherited
"""Ajustes na importação de extratos por planilha (CSV/XLSX) da OCA.

- Descarta as linhas de saldo que alguns bancos trazem no meio dos
  lançamentos (ex.: BB: "Saldo Anterior" e "S A L D O", com valor zero).
- Junta os espaços repetidos da descrição (o BB completa o histórico com
  espaços até a largura da coluna).
"""

import re

from odoo import api, models

RE_ESPACOS = re.compile(r"\s+")


def eh_linha_de_saldo(descricao):
    texto = RE_ESPACOS.sub("", str(descricao or "")).upper()
    return texto.startswith("SALDO")


class AccountStatementImportSheetParser(models.TransientModel):
    _inherit = "account.statement.import.sheet.parser"

    @api.model
    def _parse_rows(self, mapping, currency_code, data, columns):
        linhas = super()._parse_rows(mapping, currency_code, data, columns)
        resultado = []
        for linha in linhas:
            if not linha.get("amount") and eh_linha_de_saldo(linha.get("description")):
                continue
            if linha.get("description"):
                linha["description"] = RE_ESPACOS.sub(" ", linha["description"]).strip()
            resultado.append(linha)
        return resultado
