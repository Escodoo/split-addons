# pylint: disable=consider-merging-classes-inherited
"""Fase 3.3 — Recebimento na SplitBR (fechamento de câmbio + NF e recibo).

Liga o dinheiro que entrou na SplitBR ao que ele paga e gera a NF e o recibo,
já conciliados com a entrada:

- Invoices (sem lançamento) da SplitBR em moeda estrangeira — as que nasceram
  do envio da SplitUS/SplitCA (tomador = SplitUS/SplitCA) ou as emitidas a um
  cliente do exterior. Dinheiro que chegou:
    * em reais (BOA → BB 2009-5 com câmbio fechado pelo banco; Wise da
      SplitUS/SplitCA já convertido): câmbio = reais ÷ moeda das invoices;
      NF + recibo = os reais que entraram.
    * em moeda (Wise USD da Studio): câmbio = reais ÷ moeda das conversões
      escolhidas (média ponderada); NF + recibo = moeda que entrou × câmbio;
      a diferença para o valor da entrada no dia vai para Ganho/Perda Cambial.
- Sem invoice (cliente do Brasil): você escolhe as parcelas e os valores.

Divisão NF/recibo: a do cliente final (Sanrio, por exemplo). Tomador do grupo:
budget IGNORAR e conta a receber 112300.
"""

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from .fase3_conciliacao import _digitos

ESTADOS = [("rascunho", "Rascunho"), ("feito", "Feito"), ("desfeito", "Desfeito")]


class SplitRecebimentoBr(models.Model):
    _name = "split.recebimento.br"
    _description = "Recebimento na SplitBR"
    _order = "data desc, id desc"

    name = fields.Char("Recebimento", compute="_compute_name", store=True)
    company_id = fields.Many2one(
        "res.company",
        "Empresa",
        required=True,
        default=lambda self: self.env.company,
        domain="[('currency_id.name', '=', 'BRL')]",
    )
    state = fields.Selection(
        ESTADOS, "Situação", default="rascunho", required=True, readonly=True
    )
    data = fields.Date(
        "Data da NF e do recibo",
        help="Competência dos documentos. Em branco: a data em que os reais entraram "
        "(a entrada em reais ou a conversão).",
    )
    invoice_ids = fields.Many2many(
        "account.move",
        "split_recebimento_br_invoice_rel",
        "recebimento_id",
        "move_id",
        "Invoices da SplitBR",
        domain="[('company_id', '=', company_id), ('journal_id.split_documento', '=', "
        "'invoice'), "
        "('split_numero_comercial', '!=', False), ('state', '=', 'draft'), "
        "('split_recebimento_id', '=', False)]",
        help="Invoices sem lançamento que este dinheiro paga (as do envio da "
        "SplitUS/SplitCA ou "
        "as emitidas a clientes do exterior). Sem invoice: cliente do Brasil.",
    )
    tomador_id = fields.Many2one(
        "res.partner",
        "Tomador da NF e do recibo",
        domain="[('split_cadastro_financeiro', '=', True), "
        "('split_cadastro_interno', '=', False)]",
    )
    cliente_final_id = fields.Many2one(
        "res.partner", "Cliente final", help="De quem vem a divisão entre NF e recibo."
    )
    pct_nf = fields.Float("% em NF", digits=(5, 2))
    numero_nf = fields.Char(
        "Nº da NF na prefeitura", help="Até a fase 3.4, a NF é emitida na prefeitura."
    )
    conta_receita_id = fields.Many2one(
        "account.account",
        "Conta de receita",
        domain="[('company_ids', 'in', company_id), ('account_type', '=', 'income')]",
    )

    entrada_ids = fields.Many2many(
        "account.bank.statement.line",
        "split_recebimento_br_entrada_rel",
        "recebimento_id",
        "st_id",
        "Entradas do dinheiro",
        domain="[('company_id', '=', company_id), ('amount', '>', 0), "
        "('is_reconciled', '=', False)]",
        help="Onde o dinheiro entrou na SplitBR (em reais ou na Wise USD da Studio).",
    )
    moeda_entradas = fields.Char("Moeda das entradas", compute="_compute_valores")
    conversao_saida_ids = fields.Many2many(
        "account.bank.statement.line",
        "split_recebimento_br_conv_saida_rel",
        "recebimento_id",
        "st_id",
        "Conversão: saída em moeda",
        domain="[('company_id', '=', company_id), ('amount', '<', 0), "
        "('journal_id.currency_id', '!=', False)]",
    )
    conversao_entrada_ids = fields.Many2many(
        "account.bank.statement.line",
        "split_recebimento_br_conv_entrada_rel",
        "recebimento_id",
        "st_id",
        "Conversão: entrada em reais",
        domain="[('company_id', '=', company_id), ('amount', '>', 0), "
        "('journal_id.currency_id', '=', False)]",
    )

    total_moeda = fields.Float(
        "Total das invoices (moeda)", digits=(16, 2), compute="_compute_valores"
    )
    moeda_invoices = fields.Char("Moeda das invoices", compute="_compute_valores")
    entrou_moeda = fields.Float(
        "Entrou na moeda", digits=(16, 2), compute="_compute_valores"
    )
    entrou_reais = fields.Float(
        "Entrou em reais", digits=(16, 2), compute="_compute_valores"
    )
    taxa = fields.Float(
        "Câmbio de fechamento", digits=(12, 6), compute="_compute_valores"
    )
    total_reais = fields.Float(
        "Total da NF + recibo (R$)", digits=(16, 2), compute="_compute_valores"
    )

    linha_ids = fields.One2many(
        "split.recebimento.br.linha", "recebimento_id", "Parcelas"
    )
    soma_linhas = fields.Float(
        "Soma das parcelas (R$)", digits=(16, 2), compute="_compute_soma"
    )
    nf_id = fields.Many2one("account.move", "NF", readonly=True, copy=False)
    recibo_id = fields.Many2one("account.move", "Recibo", readonly=True, copy=False)
    variacao = fields.Float(
        "Ganho (+) / perda (−) cambial", digits=(16, 2), readonly=True, copy=False
    )

    @api.depends("data", "tomador_id")
    def _compute_name(self):
        for r in self:
            r.name = f"{r.tomador_id.name or _('Recebimento')} — {r.data or ''}"

    @api.depends(
        "invoice_ids", "entrada_ids", "conversao_saida_ids", "conversao_entrada_ids"
    )
    def _compute_valores(self):
        for r in self:
            r.total_moeda = round(sum(r.invoice_ids.mapped("amount_untaxed")), 2)
            r.moeda_invoices = ", ".join(
                sorted(set(r.invoice_ids.mapped("currency_id.name")))
            )
            moedas = {
                (
                    st.foreign_currency_id
                    or st.journal_id.currency_id
                    or st.company_id.currency_id
                ).name
                for st in r.entrada_ids
            }
            r.moeda_entradas = ", ".join(sorted(moedas))
            soma = round(
                sum(
                    r.entrada_ids.mapped(
                        lambda st: st.amount_currency
                        if st.foreign_currency_id
                        else st.amount
                    )
                ),
                2,
            )
            if moedas == {"BRL"} or not moedas:
                r.entrou_moeda = 0.0
                r.entrou_reais = soma
                r.taxa = round(soma / r.total_moeda, 6) if r.total_moeda else 0.0
                r.total_reais = soma
            else:
                r.entrou_moeda = soma
                saida = abs(sum(r.conversao_saida_ids.mapped("amount")))
                reais = sum(r.conversao_entrada_ids.mapped("amount"))
                r.taxa = round(reais / saida, 6) if saida else 0.0
                r.entrou_reais = 0.0
                r.total_reais = round(soma * r.taxa, 2)

    @api.depends("linha_ids.valor_reais")
    def _compute_soma(self):
        for r in self:
            r.soma_linhas = round(sum(r.linha_ids.mapped("valor_reais")), 2)

    @api.onchange("invoice_ids")
    def _onchange_invoice_ids(self):
        if not self.invoice_ids:
            return
        primeira = self.invoice_ids[0]
        self.tomador_id = primeira.partner_id.commercial_partner_id
        envio = primeira.split_envio_origem_id
        cliente = (
            envio.invoice_id.partner_id.commercial_partner_id
            if envio
            else self.tomador_id
        )
        self.cliente_final_id = cliente

    @api.onchange("cliente_final_id")
    def _onchange_cliente_final(self):
        if self.cliente_final_id:
            self.pct_nf = round(
                self.cliente_final_id._split_parte_documento("nfse") * 100, 2
            )

    @api.onchange("entrada_ids", "conversao_entrada_ids")
    def _onchange_data(self):
        datas = (self.conversao_entrada_ids or self.entrada_ids).mapped("date")
        if datas:
            self.data = max(datas)

    def _split_data_documentos(self):
        self.ensure_one()
        if not self.data:
            self._onchange_data()
        if not self.data:
            raise UserError(_("Informe a data da NF e do recibo."))
        return self.data

    # ------------------------------------------------------------------
    def _split_grupo(self):
        return (
            self.tomador_id.commercial_partner_id
            in self.env["res.company"]._split_parceiros_do_grupo()
        )

    def _split_conta_padrao(self):
        self.ensure_one()
        codigo = "400200" if (self.invoice_ids or self._split_grupo()) else "400100"
        return self.env["account.move"]._split_conta(self.company_id, codigo)

    def action_calcular(self):
        """Monta as parcelas a partir das invoices (rateio do total em reais)."""
        for r in self:
            r._split_checar_editavel()
            if not r.invoice_ids:
                raise UserError(
                    _("Sem invoice (cliente do Brasil): adicione as parcelas à mão.")
                )
            if len(set(r.invoice_ids.mapped("currency_id"))) > 1:
                raise UserError(_("As invoices precisam estar na mesma moeda."))
            if len(set(r.invoice_ids.mapped("partner_id.commercial_partner_id"))) > 1:
                raise UserError(_("As invoices precisam ter o mesmo tomador."))
            r._onchange_invoice_ids()
            if not r.pct_nf and r.cliente_final_id:
                r._onchange_cliente_final()
            if not r.conta_receita_id:
                r.conta_receita_id = r._split_conta_padrao()
            if not r.entrada_ids:
                raise UserError(_("Escolha as entradas do dinheiro."))
            if r.entrou_moeda and not r.taxa:
                raise UserError(
                    _(
                        "O dinheiro entrou em moeda estrangeira: escolha a conversão "
                        "(saída em moeda e entrada em reais) para o câmbio de "
                        "fechamento."
                    )
                )
            linhas = r.invoice_ids.mapped("invoice_line_ids").filtered(
                lambda lin: lin.display_type == "product"
            )
            total = sum(linhas.mapped("price_subtotal"))
            if not total:
                raise UserError(_("As invoices estão sem valor."))
            vals, acumulado = [], 0.0
            for i, linha in enumerate(linhas):
                if i == len(linhas) - 1:
                    reais = round(r.total_reais - acumulado, 2)
                else:
                    reais = round(r.total_reais * linha.price_subtotal / total, 2)
                    acumulado += reais
                vals.append(
                    {
                        "parcela_id": linha.split_parcela_id.id,
                        "descricao": linha.split_servico or linha.name,
                        "justificativa_id": linha.split_justificativa_id.id,
                        "origem_linha_id": linha.id,
                        "valor_moeda": linha.price_subtotal,
                        "valor_reais": reais,
                    }
                )
            r.linha_ids = [Command.clear()] + [Command.create(v) for v in vals]
        return True

    def _split_checar_editavel(self):
        if self.state != "rascunho":
            raise UserError(_("Este recebimento já foi feito."))

    def action_confirmar(self):
        self.ensure_one()
        self._split_checar_editavel()
        empresa = self.company_id
        if empresa not in self.env.user.company_ids:
            raise UserError(_("Você não tem acesso a %s.", empresa.name))
        if _digitos(empresa.vat) == "17811379000112":
            raise UserError(_("A Split Criações foi baixada e não emite documentos."))
        if not self.tomador_id:
            raise UserError(_("Escolha o tomador da NF e do recibo."))
        if not self.linha_ids:
            raise UserError(
                _('Sem parcelas. Use "Calcular" (com invoices) ou adicione à mão.')
            )
        if not self.entrada_ids:
            raise UserError(_("Escolha as entradas do dinheiro."))
        if len({st.journal_id.currency_id for st in self.entrada_ids}) > 1:
            raise UserError(_("As entradas precisam estar na mesma moeda."))
        if self.entrou_moeda and not self.taxa:
            raise UserError(_("Falta a conversão para o câmbio de fechamento."))
        falta = self.linha_ids.filtered(lambda lin: not lin.justificativa_id)
        if falta:
            raise UserError(_("Preencha a justificativa de todas as parcelas."))
        self._split_data_documentos()
        conta = self.conta_receita_id or self._split_conta_padrao()
        if not conta:
            raise UserError(_("Escolha a conta de receita."))
        Move = (
            self.env["account.move"]
            .sudo()
            .with_company(empresa)
            .with_context(allowed_company_ids=[empresa.id], split_recibo_retro_ok=True)
        )
        Diario = self.env["account.journal"].sudo()
        grupo = self._split_grupo()
        ignorar = (
            self.env["account.move"]._split_distribuicao_ignorar() if grupo else False
        )
        fracao_nf = (self.pct_nf or 0.0) / 100.0
        documentos = self.env["account.move"]
        for tipo in ("nfse", "recibo"):
            diario = Diario.search(
                [("company_id", "=", empresa.id), ("split_documento", "=", tipo)],
                limit=1,
            )
            linhas = []
            for lin in self.linha_ids:
                nf = round(lin.valor_reais * fracao_nf, 2)
                valor = nf if tipo == "nfse" else round(lin.valor_reais - nf, 2)
                if round(valor, 2) <= 0:
                    continue
                if not diario:
                    raise UserError(
                        _(
                            "%(e)s não tem diário de %(t)s.",
                            e=empresa.name,
                            t="NFS-e" if tipo == "nfse" else "Recibos",
                        )
                    )
                proporcao = valor / lin.valor_reais if lin.valor_reais else 0.0
                distribuicao = ignorar or (
                    {str(lin.parcela_id.budget_id.id): 100} if lin.parcela_id else False
                )
                linhas.append(
                    Command.create(
                        {
                            "name": lin.descricao
                            or (
                                lin.parcela_id.display_name
                                if lin.parcela_id
                                else conta.name
                            ),
                            "account_id": conta.id,
                            "quantity": 1,
                            "price_unit": valor,
                            "tax_ids": [Command.clear()],
                            "split_parcela_id": lin.parcela_id.id,
                            "split_parcela": lin.parcela_id.rotulo or False,
                            "split_justificativa_id": lin.justificativa_id.id,
                            "analytic_distribution": distribuicao,
                            "split_valor_moeda": round(lin.valor_moeda * proporcao, 2)
                            if (lin.valor_moeda and not grupo)
                            else 0.0,
                        }
                    )
                )
            if not linhas:
                continue
            doc = Move.create(
                {
                    "move_type": "out_invoice",
                    "company_id": empresa.id,
                    "journal_id": diario.id,
                    "partner_id": self.tomador_id.id,
                    "currency_id": empresa.currency_id.id,
                    "invoice_date": self.data,
                    "date": self.data,
                    "ref": (
                        f"NF {self.numero_nf}"
                        if tipo == "nfse" and self.numero_nf
                        else ", ".join(
                            self.invoice_ids.mapped("split_numero_comercial")
                        )
                        or False
                    ),
                    "invoice_line_ids": linhas,
                }
            )
            doc.action_post()
            documentos |= doc
            if tipo == "nfse":
                self.nf_id = doc
            else:
                self.recibo_id = doc
        variacao = self._split_conciliar(documentos)
        self.invoice_ids.sudo().write({"split_recebimento_id": self.id})
        self.write({"state": "feito", "variacao": variacao})
        return True

    def _split_conciliar(self, documentos):
        """Liga as entradas aos documentos (edita a linha do extrato como a tela
        da OCA faz). Entrada em moeda: a diferença vai para Ganho/Perda Cambial."""
        empresa = self.company_id
        alvos = documentos.mapped("line_ids").filtered(
            lambda lin: lin.account_id.account_type == "asset_receivable"
            and not lin.reconciled
        )
        moeda_estrangeira = bool(self.entrou_moeda)
        variacao_total = 0.0
        for st in self.entrada_ids.sudo().sorted(lambda s: (s.date, s.id)):
            _liq, suspensa, outras = st._seek_for_lines()
            if outras or not suspensa:
                raise UserError(_("A entrada de %s já está conciliada.", st.date))
            valor_livro = -sum(suspensa.mapped("balance"))  # reais no Odoo (positivo)
            if moeda_estrangeira:
                moeda_valor = (
                    st.amount_currency if st.foreign_currency_id else st.amount
                )
                a_quitar = round(moeda_valor * self.taxa, 2)
            else:
                a_quitar = round(valor_livro, 2)
            novas, pares = [], []
            restante = a_quitar
            for alvo in alvos:
                if restante <= 0.005:
                    break
                if alvo.amount_residual <= 0.005:
                    continue
                valor = round(min(alvo.amount_residual, restante), 2)
                novas.append(
                    {
                        "account_id": alvo.account_id.id,
                        "partner_id": alvo.partner_id.id,
                        "name": alvo.move_id.name,
                        "balance": -valor,
                        "amount_currency": -valor,
                        "currency_id": empresa.currency_id.id,
                    }
                )
                pares.append(alvo)
                restante = round(restante - valor, 2)
            quitado = round(a_quitar - restante, 2)
            if moeda_estrangeira:
                # O que sobrou da conversão volta para a suspensa; a diferença
                # entre o valor do dia (livro) e o fechamento é variação cambial.
                proporcao = quitado / a_quitar if a_quitar else 0.0
                livro_usado = round(valor_livro * proporcao, 2)
                diferenca = round(quitado - livro_usado, 2)
                if diferenca:
                    conta = (
                        empresa.expense_currency_exchange_account_id
                        if diferenca > 0
                        else empresa.income_currency_exchange_account_id
                    )
                    novas.append(
                        {
                            "account_id": conta.id,
                            "name": _("Variação cambial (fechamento)"),
                            "balance": diferenca,
                            "amount_currency": diferenca,
                            "currency_id": empresa.currency_id.id,
                        }
                    )
                    variacao_total -= diferenca
                sobra_livro = round(valor_livro - livro_usado, 2)
            else:
                sobra_livro = round(valor_livro - quitado, 2)
            if sobra_livro > 0.005:
                fator = sobra_livro / valor_livro
                novas.append(
                    {
                        "account_id": suspensa[0].account_id.id,
                        "name": suspensa[0].name,
                        "balance": -sobra_livro,
                        "amount_currency": round(
                            sum(suspensa.mapped("amount_currency")) * fator, 2
                        ),
                        "currency_id": suspensa[0].currency_id.id,
                    }
                )
            move = st.move_id
            Linha = (
                self.env["account.move.line"]
                .sudo()
                .with_context(
                    check_move_validity=False,
                    skip_sync_invoice=True,
                    skip_invoice_sync=True,
                )
            )
            with move._check_balanced({"records": move, "self": move}):
                move.sudo().with_context(
                    skip_account_move_synchronization=True,
                    force_delete=True,
                    skip_invoice_sync=True,
                    skip_readonly_check=True,
                ).write({"line_ids": [Command.delete(lin.id) for lin in suspensa]})
                criadas = [
                    Linha.create(
                        dict(
                            v,
                            move_id=move.id,
                            partner_id=v.get("partner_id") or st.partner_id.id or False,
                        )
                    )
                    for v in novas
                ]
            for nova, alvo in zip(criadas, pares, strict=False):
                (nova + alvo).reconcile()
            if self.tomador_id and not st.partner_id:
                st.sudo().partner_id = self.tomador_id
        return round(variacao_total, 2)

    def action_desfazer(self):
        if not self.env.user.has_group("account.group_account_manager"):
            raise UserError(
                _("Só quem administra a contabilidade pode desfazer um recebimento.")
            )
        for r in self.sudo():
            if r.state != "feito":
                continue
            for st in r.entrada_ids:
                if st.is_reconciled or st.move_id.line_ids.filtered(
                    lambda lin: lin.account_id.account_type == "asset_receivable"
                ):
                    st.unreconcile_bank_line()
            for doc in r.nf_id | r.recibo_id:
                if doc.state == "posted":
                    doc.button_draft()
                if doc.state == "draft":
                    doc.button_cancel()
            r.invoice_ids.write({"split_recebimento_id": False})
            r.state = "desfeito"
        return True


class SplitRecebimentoBrLinha(models.Model):
    _name = "split.recebimento.br.linha"
    _description = "Parcela do recebimento na SplitBR"

    recebimento_id = fields.Many2one(
        "split.recebimento.br", required=True, ondelete="cascade"
    )
    company_id = fields.Many2one(related="recebimento_id.company_id")
    parcela_id = fields.Many2one("split.budget.parcela", "Parcela")
    descricao = fields.Char("Descrição")
    justificativa_id = fields.Many2one("split.justificativa", "Justificativa")
    origem_linha_id = fields.Many2one(
        "account.move.line", "Linha da invoice", readonly=True
    )
    valor_moeda = fields.Float("Valor na moeda", digits=(16, 2), readonly=True)
    valor_reais = fields.Float("Valor em reais", digits=(16, 2))


class AccountMove(models.Model):
    _inherit = "account.move"

    split_recebimento_id = fields.Many2one(
        "split.recebimento.br", "Recebimento na SplitBR", copy=False, readonly=True
    )
