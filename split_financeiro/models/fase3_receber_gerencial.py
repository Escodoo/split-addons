# pylint: disable=consider-merging-classes-inherited
"""18.0.37.2.0 — Pagamentos das contas e "a receber" gerencial das invoices da SplitBR.

1) Datas de pagamento: deixam de ser digitadas. Nas contas com lançamento
   (invoices da SplitUS/SplitCA, contas a pagar de todas as empresas) vêm da
   conciliação — uma data por pagamento.

2) Invoice da SplitBR para cliente de fora (não empresa do grupo):
   conta a receber GERENCIAL (não contábil). O cliente paga em dólar e o
   dinheiro fica parado no banco até o câmbio; só quando cai em reais (e é
   ligado à invoice em "Recebimentos na SplitBR") a Split recebeu de fato.
   - Pagamentos do cliente: à mão (data e valor), um por pagamento.
   - Recebido em reais: pelos Recebimentos na SplitBR, que agora aceitam
     pagar só parte de uma invoice (o resto fica em aberto).
   - "O residual é taxa": marca a invoice como quitada mesmo com saldo.
   - Moeda: vem do projeto da parcela (a invoice da SplitBR nasce em real).
   Invoice da SplitBR para SplitUS/SplitCA (do envio): só documento interno,
   nunca "a receber" (quem deve é o cliente final, para a SplitUS/SplitCA).

3) Parcelas: lista com valor, invoices e situação; parcela 100% recebida
   não entra em invoice nova.
"""

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError

SITUACOES_GERENCIAIS = [
    ("aberto", "Em aberto"),
    ("pago_cliente", "Paga pelo cliente (aguardando câmbio)"),
    ("parcial", "Recebida em parte"),
    ("quitado", "Quitada"),
    ("interno", "Interna (empresa do grupo)"),
]
NOMES_SITUACAO_PARCELA = {
    "pendente": "Não recebida",
    "parcial": "Recebida em parte",
    "recebida": "Recebida",
}


def _valor_br(valor):
    texto = f"{valor or 0:,.2f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


class SplitInvoicePagamentoCliente(models.Model):
    _name = "split.invoice.pagamento.cliente"
    _description = "Pagamento do cliente (invoice da SplitBR)"
    _order = "data, id"

    move_id = fields.Many2one(
        "account.move", "Invoice", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="move_id.company_id", store=True)
    currency_id = fields.Many2one(related="move_id.currency_id")
    data = fields.Date("Data em que o cliente pagou", required=True)
    valor = fields.Monetary("Valor pago (na moeda da invoice)", required=True)
    observacao = fields.Char("Observação")


class SplitRecebimentoBrPago(models.Model):
    _name = "split.recebimento.br.pago"
    _description = "Quanto o recebimento paga de cada invoice"

    recebimento_id = fields.Many2one(
        "split.recebimento.br", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="recebimento_id.company_id", store=True)
    estado = fields.Selection(
        related="recebimento_id.state", store=True, string="Situação do recebimento"
    )
    data = fields.Date(
        related="recebimento_id.data", store=True, string="Data em reais"
    )
    invoice_id = fields.Many2one(
        "account.move", "Invoice", required=True, ondelete="cascade", index=True
    )
    currency_id = fields.Many2one(related="invoice_id.currency_id")
    total_invoice = fields.Monetary(
        related="invoice_id.amount_untaxed", string="Total da invoice"
    )
    valor_moeda = fields.Monetary(
        "Paga desta invoice",
        required=True,
        help="Parte da invoice que este dinheiro paga. O que faltar fica em aberto.",
    )


class SplitRecebimentoBr(models.Model):
    _inherit = "split.recebimento.br"

    invoice_ids = fields.Many2many(
        domain="[('company_id', '=', company_id), ('journal_id.split_documento', '=', "
        "'invoice'), "
        "('split_numero_comercial', '!=', False), ('state', '=', 'draft'), "
        "('split_saldo_gerencial', '>', 0)]"
    )
    pago_ids = fields.One2many(
        "split.recebimento.br.pago", "recebimento_id", "Quanto paga de cada invoice"
    )

    @api.depends(
        "invoice_ids",
        "entrada_ids",
        "conversao_saida_ids",
        "conversao_entrada_ids",
        "pago_ids.valor_moeda",
        "pago_ids.invoice_id",
    )
    def _compute_valores(self):  # pylint: disable=missing-return
        super()._compute_valores()
        for r in self:
            pagos = r.pago_ids.filtered(lambda p: p.invoice_id in r.invoice_ids)  # noqa: B023
            if not pagos:
                continue
            r.total_moeda = round(sum(pagos.mapped("valor_moeda")), 2)
            if not r.entrou_moeda:
                r.taxa = (
                    round(r.entrou_reais / r.total_moeda, 6) if r.total_moeda else 0.0
                )

    def _split_pagos_desejados(self):
        """Uma linha por invoice escolhida; nova invoice entra com o saldo em aberto."""
        self.ensure_one()
        comandos = []
        atuais = {p.invoice_id.id: p for p in self.pago_ids}
        for p in self.pago_ids:
            if p.invoice_id not in self.invoice_ids:
                comandos.append(
                    Command.delete(p.id)
                    if p.id and isinstance(p.id, int)
                    else Command.unlink(p.id)
                )
        for inv in self.invoice_ids:
            if inv.id not in atuais and inv._origin.id not in atuais:
                comandos.append(
                    Command.create(
                        {
                            "invoice_id": inv._origin.id or inv.id,
                            "valor_moeda": inv.split_saldo_gerencial
                            or inv.amount_untaxed,
                        }
                    )
                )
        return comandos

    @api.onchange("invoice_ids")
    def _onchange_split_pagos(self):
        comandos = self._split_pagos_desejados()
        if comandos:
            self.pago_ids = comandos

    def _split_conferir_pagos(self):
        self.ensure_one()
        comandos = self._split_pagos_desejados()
        if comandos:
            self.write({"pago_ids": comandos})
        for p in self.pago_ids:
            if p.valor_moeda <= 0:
                raise UserError(
                    _(
                        "Invoice %s: o valor pago tem de ser maior que zero.",
                        p.invoice_id.split_numero_documento(),
                    )
                )
            saldo = p.invoice_id.split_saldo_gerencial
            if round(p.valor_moeda - saldo, 2) > 0.01:
                raise UserError(
                    _(
                        "Invoice %(n)s: o valor pago (%(v)s) passa do saldo em aberto "
                        "(%(s)s).",
                        n=p.invoice_id.split_numero_documento(),
                        v=_valor_br(p.valor_moeda),
                        s=_valor_br(saldo),
                    )
                )

    def action_calcular(self):
        for r in self:
            r._split_checar_editavel()
            if r.invoice_ids:
                r._split_conferir_pagos()
        res = super().action_calcular()
        for r in self:
            if not r.invoice_ids:
                continue
            fracao = {
                p.invoice_id.id: (
                    p.valor_moeda / p.invoice_id.amount_untaxed
                    if p.invoice_id.amount_untaxed
                    else 0.0
                )
                for p in r.pago_ids
            }
            pesos = [
                (
                    lin,
                    round(
                        lin.valor_moeda
                        * fracao.get(lin.origem_linha_id.move_id.id, 1.0),
                        2,
                    ),
                )
                for lin in r.linha_ids
            ]
            soma = sum(peso for _l, peso in pesos)
            acumulado = 0.0
            for i, (linha, peso) in enumerate(pesos):
                if i == len(pesos) - 1:
                    reais = round(r.total_reais - acumulado, 2)
                else:
                    reais = round(r.total_reais * peso / soma, 2) if soma else 0.0
                    acumulado += reais
                linha.write({"valor_moeda": peso, "valor_reais": reais})
        return res

    def action_confirmar(self):
        for r in self:
            if r.invoice_ids:
                r._split_conferir_pagos()
        return super().action_confirmar()

    @api.model
    def _split_migrar_pagos(self):
        """Atualização 37.2: recebimentos feitos antes pagavam a invoice inteira."""
        for r in self.sudo().search(
            [("pago_ids", "=", False), ("invoice_ids", "!=", False)]
        ):
            r.pago_ids = [
                Command.create(
                    {"invoice_id": inv.id, "valor_moeda": inv.amount_untaxed}
                )
                for inv in r.invoice_ids
            ]
        return True


class AccountMove(models.Model):
    _inherit = "account.move"

    split_datas_pagamento = fields.Char(
        "Datas de pagamento",
        compute="_compute_split_datas_pagamento",
        help="Vêm da conciliação (uma data por pagamento). Invoice da SplitBR: data em "
        "que o cliente "
        "pagou (à mão, na aba Pagamentos) e data em que caiu em reais.",
    )
    split_pagamento_cliente_ids = fields.One2many(
        "split.invoice.pagamento.cliente",
        "move_id",
        "Pagamentos do cliente",
        copy=False,
    )
    split_recebimento_pago_ids = fields.One2many(
        "split.recebimento.br.pago",
        "invoice_id",
        "Recebido em reais",
        readonly=True,
        copy=False,
    )
    split_residual_taxa = fields.Boolean(
        "O residual é taxa",
        copy=False,
        help="Marque quando o cliente pagou menos por causa de tarifa: a invoice fica "
        "quitada.",
    )
    split_pago_cliente = fields.Monetary(
        "Pago pelo cliente", compute="_compute_split_gerencial", store=True
    )
    split_recebido_moeda = fields.Monetary(
        "Recebido em reais (na moeda)", compute="_compute_split_gerencial", store=True
    )
    split_recebido_reais = fields.Float(
        "Recebido em reais (R$)",
        digits=(16, 2),
        compute="_compute_split_gerencial",
        store=True,
    )
    split_saldo_gerencial = fields.Monetary(
        "Saldo a receber", compute="_compute_split_gerencial", store=True
    )
    split_situacao_gerencial = fields.Selection(
        SITUACOES_GERENCIAIS,
        "Situação (gerencial)",
        compute="_compute_split_gerencial",
        store=True,
    )
    split_moeda_parcelas = fields.Many2one(
        "res.currency", compute="_compute_split_moeda_parcelas"
    )

    # --- a receber gerencial (invoice da SplitBR) -----------------------
    @api.depends(
        "journal_id",
        "state",
        "amount_untaxed",
        "split_intercompany",
        "split_residual_taxa",
        "split_numero_comercial",
        "split_pagamento_cliente_ids.valor",
        "split_recebimento_pago_ids.valor_moeda",
        "split_recebimento_pago_ids.estado",
        "split_recebimento_pago_ids.recebimento_id.total_reais",
    )
    def _compute_split_gerencial(self):
        for move in self:
            vazio = {
                "split_pago_cliente": 0.0,
                "split_recebido_moeda": 0.0,
                "split_recebido_reais": 0.0,
                "split_saldo_gerencial": 0.0,
                "split_situacao_gerencial": False,
            }
            if (
                not move.journal_id
                or not move.journal_id._split_sem_lancamento()
                or move.state == "cancel"
                or move.move_type not in ("out_invoice", "out_refund")
                or not move.split_numero_comercial
            ):
                move.update(vazio)
                continue
            pagos = move.split_recebimento_pago_ids.filtered(
                lambda p: p.estado == "feito"
            )
            recebido = round(sum(pagos.mapped("valor_moeda")), 2)
            reais = 0.0
            for p in pagos:
                r = p.recebimento_id
                reais += (
                    round(r.total_reais * p.valor_moeda / r.total_moeda, 2)
                    if r.total_moeda
                    else 0.0
                )
            pago_cliente = round(
                sum(move.split_pagamento_cliente_ids.mapped("valor")), 2
            )
            saldo = round(move.amount_untaxed - recebido, 2)
            if recebido and move.split_residual_taxa:
                saldo = 0.0
            if move.split_intercompany:
                situacao = "interno"
            elif saldo <= 0.005:
                situacao, saldo = "quitado", 0.0
            elif recebido:
                situacao = "parcial"
            elif pago_cliente:
                situacao = "pago_cliente"
            else:
                situacao = "aberto"
            move.update(
                {
                    "split_pago_cliente": pago_cliente,
                    "split_recebido_moeda": recebido,
                    "split_recebido_reais": round(reais, 2),
                    "split_saldo_gerencial": max(saldo, 0.0),
                    "split_situacao_gerencial": situacao,
                }
            )

    def _compute_split_datas_pagamento(self):
        for move in self:
            if move.journal_id and move.journal_id._split_sem_lancamento():
                cliente = sorted(move.split_pagamento_cliente_ids.mapped("data"))
                reais = sorted(
                    {
                        p.data
                        for p in move.split_recebimento_pago_ids
                        if p.estado == "feito" and p.data
                    }
                )
                partes = []
                if cliente:
                    partes.append(
                        _(
                            "cliente: %s",
                            ", ".join(d.strftime("%d/%m/%Y") for d in cliente),
                        )
                    )
                if reais:
                    partes.append(
                        _(
                            "em reais: %s",
                            ", ".join(d.strftime("%d/%m/%Y") for d in reais),
                        )
                    )
                move.split_datas_pagamento = " · ".join(partes) or False
                continue
            datas = []
            widget = (
                move.invoice_payments_widget
                if move.is_invoice(include_receipts=True)
                else False
            )
            for item in (
                (widget or {}).get("content", []) if isinstance(widget, dict) else []
            ):
                data = item.get("date")
                if data:
                    data = fields.Date.to_date(data)
                    if data not in datas:
                        datas.append(data)
            move.split_datas_pagamento = (
                ", ".join(d.strftime("%d/%m/%Y") for d in sorted(datas)) or False
            )

    # --- moeda da invoice da SplitBR = moeda do projeto ------------------
    @api.depends("invoice_line_ids.split_parcela_id")
    def _compute_split_moeda_parcelas(self):
        for move in self:
            moedas = {
                p.moeda or "BRL" for p in move.invoice_line_ids.split_parcela_id.sudo()
            }
            moeda = False
            if len(moedas) == 1:
                moeda = self.env["res.currency"].search(
                    [("name", "=", moedas.pop())], limit=1
                )
            move.split_moeda_parcelas = moeda

    @api.onchange("split_moeda_parcelas")
    def _onchange_split_moeda_parcelas(self):
        if (
            self.split_moeda_parcelas
            and self.state == "draft"
            and self.journal_id
            and self.journal_id._split_sem_lancamento()
            and self.currency_id != self.split_moeda_parcelas
        ):
            self.currency_id = self.split_moeda_parcelas


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    @api.constrains("split_parcela_id")
    def _check_split_parcela_recebida(self):
        for linha in self:
            parcela = linha.split_parcela_id
            if (
                parcela
                and parcela.situacao == "recebida"
                and linha.move_id.journal_id.split_documento == "invoice"
                and linha.move_id.state != "cancel"
            ):
                raise ValidationError(
                    _(
                        "A parcela %s já foi 100%% recebida: não dá para ligá-la a "
                        "uma invoice nova.",
                        parcela.with_context(split_parcela_detalhe=False).display_name,
                    )
                )


class SplitBudgetParcela(models.Model):
    _inherit = "split.budget.parcela"

    def _split_linhas_lancadas(self):
        """Também as invoices da SplitBR para cliente (sem lançamento, já numeradas).
        As da SplitBR para SplitUS/SplitCA (do envio) não contam: o valor já está na
        invoice da SplitUS/SplitCA."""
        linhas = super()._split_linhas_lancadas()
        if not self.id:
            return linhas
        br = (
            self.env["account.move.line"]
            .sudo()
            .search(
                [
                    ("split_parcela_id", "=", self.id),
                    ("display_type", "=", "product"),
                    ("move_id.state", "=", "draft"),
                    ("move_id.split_numero_comercial", "!=", False),
                    ("move_id.split_intercompany", "=", False),
                    ("move_id.journal_id.split_documento", "=", "invoice"),
                    ("move_id.move_type", "in", ("out_invoice", "out_refund")),
                ]
            )
        )
        return linhas | br

    def _split_invoices_texto(self):
        self.ensure_one()
        nomes = []
        for linha in self._split_linhas_lancadas():
            move = linha.move_id
            if move.journal_id.split_documento != "invoice":
                continue
            nome = (
                move.split_numero_documento()
                if hasattr(move, "split_numero_documento")
                else move.name
            )
            if nome and nome not in nomes:
                nomes.append(nome)
        return ", ".join(nomes)

    @api.depends_context("split_parcela_detalhe")
    @api.depends(
        "budget_id.name",
        "numero",
        "extra",
        "data_prevista",
        "valor_moeda",
        "situacao",
        "budget_id.split_qtd_parcelas",
        "budget_id.split_qtd_extras",
    )
    def _compute_display_name(self):
        super()._compute_display_name()
        if not self.env.context.get("split_parcela_detalhe"):
            return
        for p in self:
            if not p.id:
                continue
            ps = p.sudo()
            moeda = ps.moeda or "BRL"
            valor = ps.valor_moeda if ps.moeda else (ps.valor_previsto_reais or 0.0)
            partes = [p.display_name, f"{moeda} {_valor_br(valor)}"]
            invoices = ps._split_invoices_texto()
            partes.append(_("Invoice %s", invoices) if invoices else _("sem invoice"))
            partes.append(NOMES_SITUACAO_PARCELA.get(ps.situacao, ps.situacao or ""))
            p.display_name = " · ".join(x for x in partes if x)
