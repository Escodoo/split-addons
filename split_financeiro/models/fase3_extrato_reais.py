# pylint: disable=consider-merging-classes-inherited
"""Fase 3.2 — Extrato em reais das contas bancárias da SplitUS e da SplitCA.

Gerencial (não gera lançamento). Cada linha do extrato do banco é convertida
pela PTAX de venda do BACEN do dia (fim de semana e feriado: a do último dia
útil anterior). No último dia de cada mês, a linha "Diferença cambial" acerta o
saldo em reais com o saldo na moeda × PTAX desse dia.

Começa em 01/01/2027: antes disso não há extrato em reais. O saldo inicial é o
saldo na moeda no dia anterior ao período × PTAX desse dia.
"""

import calendar
from datetime import date, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

INICIO_EXTRATO_REAIS = date(2027, 1, 1)
MOEDAS_EXTRATO = ("USD", "CAD", "EUR")
TIPOS_LINHA = [
    ("saldo_inicial", "Saldo inicial"),
    ("movimento", "Movimento"),
    ("diferenca", "Diferença cambial"),
]


def _fim_do_mes(dia):
    return dia.replace(day=calendar.monthrange(dia.year, dia.month)[1])


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def _split_moeda_extrato(self):
        self.ensure_one()
        return (self.currency_id or self.company_id.currency_id).name or ""

    def _split_tem_extrato_reais(self):
        """Conta bancária da SplitUS/SplitCA (empresa fora do
        Brasil) em moeda estrangeira.
        """
        self.ensure_one()
        return (
            self.type == "bank"
            and self.company_id.currency_id.name != "BRL"
            and self._split_moeda_extrato() in MOEDAS_EXTRATO
        )

    def _split_extrato_reais(self, data_ini=None, data_fim=None):
        """Linhas do extrato em reais (lista de dicionários, em ordem).

        Lê o extrato com os direitos de quem pede: quem não vê o banco não vê o
        extrato."""
        self.ensure_one()
        if not self._split_tem_extrato_reais():
            raise UserError(
                _(
                    "%s não é conta bancária da SplitUS ou da SplitCA em moeda "
                    "estrangeira.",
                    self.display_name,
                )
            )
        moeda = self._split_moeda_extrato()
        hoje = fields.Date.context_today(self)
        inicio = max(data_ini or INICIO_EXTRATO_REAIS, INICIO_EXTRATO_REAIS)
        fim = min(data_fim or hoje, hoje)
        if fim < inicio:
            raise UserError(_("O extrato em reais começa em 01/01/2027."))
        Ptax = self.env["split.cambio.bacen"].sudo()

        guardadas = {}

        def ptax(dia):
            if dia in guardadas:
                return guardadas[dia]
            taxa = guardadas[dia] = Ptax.taxa(moeda, dia)
            if not taxa:
                raise UserError(
                    _(
                        "Falta a PTAX de %(m)s de %(d)s. Atualize o câmbio do BACEN.",
                        m=moeda,
                        d=dia.strftime("%d/%m/%Y"),
                    )
                )
            return taxa

        Linha = self.env["account.bank.statement.line"]
        base = [("journal_id", "=", self.id), ("move_id.state", "=", "posted")]
        anterior = Linha._read_group(base + [("date", "<", inicio)], [], ["amount:sum"])
        saldo_moeda = round((anterior[0][0] if anterior else 0.0) or 0.0, 2)
        vespera = inicio - timedelta(days=1)
        taxa = ptax(vespera)
        saldo_reais = round(saldo_moeda * taxa, 2)
        saida = [
            {
                "tipo": "saldo_inicial",
                "data": vespera,
                "descricao": _("Saldo inicial"),
                "parceiro": "",
                "valor_moeda": 0.0,
                "ptax": taxa,
                "valor_reais": 0.0,
                "saldo_moeda": saldo_moeda,
                "saldo_reais": saldo_reais,
                "linha_id": False,
            }
        ]

        movimentos = Linha.search(
            base + [("date", ">=", inicio), ("date", "<=", fim)], order="date, id"
        )
        por_mes = {}
        for mov in movimentos:
            por_mes.setdefault((mov.date.year, mov.date.month), []).append(mov)

        mes = inicio.replace(day=1)
        while mes <= fim:
            for mov in por_mes.get((mes.year, mes.month), []):
                taxa = ptax(mov.date)
                valor_reais = round(mov.amount * taxa, 2)
                saldo_moeda = round(saldo_moeda + mov.amount, 2)
                saldo_reais = round(saldo_reais + valor_reais, 2)
                saida.append(
                    {
                        "tipo": "movimento",
                        "data": mov.date,
                        "descricao": mov.payment_ref or mov.move_id.ref or "",
                        "parceiro": mov.partner_id.name or "",
                        "valor_moeda": round(mov.amount, 2),
                        "ptax": taxa,
                        "valor_reais": valor_reais,
                        "saldo_moeda": saldo_moeda,
                        "saldo_reais": saldo_reais,
                        "linha_id": mov.id,
                    }
                )
            ultimo = _fim_do_mes(mes)
            if ultimo <= fim:
                taxa = ptax(ultimo)
                alvo = round(saldo_moeda * taxa, 2)
                diferenca = round(alvo - saldo_reais, 2)
                saldo_reais = alvo
                saida.append(
                    {
                        "tipo": "diferenca",
                        "data": ultimo,
                        "descricao": _(
                            "Diferença cambial de %s", ultimo.strftime("%m/%Y")
                        ),
                        "parceiro": "",
                        "valor_moeda": 0.0,
                        "ptax": taxa,
                        "valor_reais": diferenca,
                        "saldo_moeda": saldo_moeda,
                        "saldo_reais": saldo_reais,
                        "linha_id": False,
                    }
                )
            mes = ultimo + timedelta(days=1)
        return saida

    def action_split_extrato_reais(self):
        self.ensure_one()
        assistente = self.env["split.extrato.reais"].create({"journal_id": self.id})
        assistente.action_gerar()
        return assistente._split_abrir()


class SplitExtratoReais(models.TransientModel):
    _name = "split.extrato.reais"
    _description = "Extrato em reais (SplitUS/SplitCA)"

    journal_id = fields.Many2one(
        "account.journal",
        "Conta bancária",
        required=True,
        domain="[('type', '=', 'bank'), ('company_id.currency_id.name', 'in', ('USD', "
        "'CAD'))]",
    )
    company_id = fields.Many2one(related="journal_id.company_id")
    moeda = fields.Char(readonly=True)
    data_ini = fields.Date("De", required=True, default=INICIO_EXTRATO_REAIS)
    data_fim = fields.Date("Até", required=True, default=fields.Date.context_today)
    linha_ids = fields.One2many(
        "split.extrato.reais.linha", "extrato_id", "Linhas", readonly=True
    )
    saldo_moeda = fields.Float("Saldo na moeda", digits=(16, 2), readonly=True)
    saldo_reais = fields.Float("Saldo em reais", digits=(16, 2), readonly=True)
    total_diferenca = fields.Float(
        "Diferença cambial no período", digits=(16, 2), readonly=True
    )

    @api.onchange("data_ini")
    def _onchange_data_ini(self):
        if self.data_ini and self.data_ini < INICIO_EXTRATO_REAIS:
            self.data_ini = INICIO_EXTRATO_REAIS
            return {
                "warning": {
                    "title": _("Extrato em reais"),
                    "message": _("O extrato em reais começa em 01/01/2027."),
                }
            }

    def action_gerar(self):
        self.ensure_one()
        linhas = self.journal_id._split_extrato_reais(self.data_ini, self.data_fim)
        self.linha_ids.unlink()
        self.write(
            {
                "moeda": self.journal_id._split_moeda_extrato(),
                "data_ini": max(self.data_ini, INICIO_EXTRATO_REAIS),
                "saldo_moeda": linhas[-1]["saldo_moeda"],
                "saldo_reais": linhas[-1]["saldo_reais"],
                "total_diferenca": round(
                    sum(
                        lin["valor_reais"]
                        for lin in linhas
                        if lin["tipo"] == "diferenca"
                    ),
                    2,
                ),
                "linha_ids": [
                    (0, 0, {**lin, "sequencia": i}) for i, lin in enumerate(linhas)
                ],
            }
        )
        return self._split_abrir()

    def _split_abrir(self):
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
            "name": _("Extrato em reais"),
        }

    def action_pdf(self):
        self.ensure_one()
        if not self.linha_ids:
            self.action_gerar()
        return self.env.ref(
            "split_financeiro.split_report_extrato_reais"
        ).report_action(self)

    def split_nome_arquivo(self):
        self.ensure_one()
        return (
            f"Extrato em reais - {self.journal_id.company_id.name} - "
            f"{self.journal_id.name} - "
            f"{self.data_ini:%Y-%m-%d} a {self.data_fim:%Y-%m-%d}"
        )


class SplitExtratoReaisLinha(models.TransientModel):
    _name = "split.extrato.reais.linha"
    _description = "Linha do extrato em reais"
    _order = "sequencia"

    extrato_id = fields.Many2one(
        "split.extrato.reais", required=True, ondelete="cascade"
    )
    sequencia = fields.Integer()
    tipo = fields.Selection(TIPOS_LINHA)
    data = fields.Date()
    descricao = fields.Char("Descrição")
    parceiro = fields.Char("Cadastro")
    valor_moeda = fields.Float("Valor na moeda", digits=(16, 2))
    ptax = fields.Float("PTAX venda", digits=(12, 4))
    valor_reais = fields.Float("Valor em reais", digits=(16, 2))
    saldo_moeda = fields.Float("Saldo na moeda", digits=(16, 2))
    saldo_reais = fields.Float("Saldo em reais", digits=(16, 2))
    linha_id = fields.Many2one("account.bank.statement.line", "Linha do extrato")
