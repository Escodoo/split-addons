# pylint: disable=consider-merging-classes-inherited
import re

from odoo import api, fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    split_sheet_mapping_id = fields.Many2one(
        "account.statement.import.sheet.mapping",
        "Modelo de extrato padrão",
        help="Modelo que já vem escolhido ao importar extratos neste banco.",
    )
    split_prefixo = fields.Char(
        "Prefixo do extrato",
        help="Usado para numerar as linhas do extrato: PREFIXO / ano-mês / linha. "
        "Ex.: BOA-3026, INTER-1234, BB-2009-5. Em branco, usa o código curto.",
    )
    split_observacao = fields.Char(
        "Observação (Split)",
        help="Anotação livre, ex.: conta principal de uma aplicação ou projeto "
        "incentivado da conta.",
    )
    split_desjardins_folio = fields.Char(
        "Folio Desjardins",
        help="Número do folio que aparece no extrato em PDF (ex.: 100655).",
    )
    split_desjardins_secao = fields.Selection(
        [
            ("PCA", "Conta corrente (PCA)"),
            ("TS1", "Investimento (TS 1)"),
            ("SHR", "Cota de sócio (SHR)"),
        ],
        "Seção do extrato Desjardins",
        help="Qual parte do PDF da Desjardins vem para este diário.",
    )
    split_budget_financeiro = fields.Char(
        "Budget de rendimentos, IR e IOF",
        help="Budget que recebe o rendimento, o IR e o IOF dos extratos de aplicação. "
        "Escreva só o nome (ex.: ADM, GAMES): o Odoo põe o ano da linha (26-ADM "
        "para 2026). Budget de projeto com ano fixo vai inteiro "
        "(ex.: 24-SPLIT_RUTH-ATS-FILME).",
    )
    split_extrato_decrescente = fields.Boolean(
        "Extrato vem do mais novo para o mais antigo",
        help="Marque para bancos como a Wise, cujo arquivo traz as linhas mais novas "
        "primeiro. Serve para numerar as linhas do mês em ordem crescente.",
    )

    def _split_budget_do_ano(self, data):
        """Budget de rendimentos, IR e IOF para a data da linha, ou vazio."""
        self.ensure_one()
        base = (self.split_budget_financeiro or "").strip()
        if not base:
            return self.env["account.analytic.account"]
        nome = base if re.match(r"^\d{2}-", base) else f"{data.year % 100:02d}-{base}"
        return (
            self.env["account.analytic.account"]
            .sudo()
            .with_context(active_test=False)
            .search([("name", "=ilike", nome)], limit=1)
        )

    def write(self, vals):
        res = super().write(vals)
        # Mudou o prefixo (ou a ordem do arquivo): renumera as linhas do extrato.
        if {"split_prefixo", "split_extrato_decrescente"} & set(vals):
            self.env["account.bank.statement.line"].search(
                [("journal_id", "in", self.ids)]
            )._split_numerar()
        return res


class AccountStatementImport(models.TransientModel):
    _inherit = "account.statement.import"

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        journal_id = self.env.context.get("journal_id")
        if (
            journal_id
            and "sheet_mapping_id" in self._fields
            and not res.get("sheet_mapping_id")
        ):
            journal = self.env["account.journal"].browse(journal_id)
            if journal.split_sheet_mapping_id:
                res["sheet_mapping_id"] = journal.split_sheet_mapping_id.id
        return res
