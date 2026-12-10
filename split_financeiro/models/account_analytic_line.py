# pylint: disable=consider-merging-classes-inherited
from odoo import api, fields, models

MOEDAS = ("USD", "CAD", "EUR", "BRL")


class AccountAnalyticLine(models.Model):
    """Base do relatório de saídas e entradas: uma linha por budget."""

    _inherit = "account.analytic.line"

    # --- do lançamento -------------------------------------------------
    split_justificativa_id = fields.Many2one(
        "split.justificativa",
        "Justificativa",
        related="move_line_id.split_justificativa_id",
        store=True,
        index=True,
    )
    split_parcela = fields.Char(
        "Parcela", related="move_line_id.split_parcela", store=True
    )
    split_contrato = fields.Selection(
        related="move_line_id.split_contrato", string="Contrato", store=True
    )
    split_servicos = fields.Char("Serviços", compute="_compute_split_servicos")

    def _compute_split_servicos(self):
        for linha in self:
            linha.split_servicos = (
                " | ".join(linha.sudo().move_line_id.split_servico_ids.mapped("name"))
                or False
            )

    # Antigos (mostravam o diário da própria conta, ex. "Compras", e só
    # enchiam a linha do extrato quando o lançamento era do próprio banco).
    # Ficam escondidos; substituídos pelos campos "split_pag_*" abaixo.
    split_conta_bancaria_id = fields.Many2one(
        "account.journal",
        "Conta bancária (antigo)",
        related="move_line_id.journal_id",
        store=True,
    )
    split_documento_id = fields.Many2one(
        "account.move", "Lançamento", related="move_line_id.move_id", store=True
    )
    split_extrato_linha = fields.Char(
        "Linha do extrato (antigo)",
        related="move_line_id.move_id.statement_line_id.split_seq_mes",
        store=True,
    )
    split_rotulo = fields.Char(
        "Rótulo (banco) (antigo)",
        related="move_line_id.move_id.statement_line_id.payment_ref",
        store=True,
    )
    split_situacao = fields.Selection(
        related="move_line_id.parent_state", string="Situação", store=True
    )
    split_tipo_documento = fields.Selection(
        related="move_line_id.split_tipo_documento",
        string="Tipo de documento",
        store=True,
    )
    split_numero_documento = fields.Char(
        related="move_line_id.split_numero_documento",
        string="Nº do documento",
        store=True,
    )
    split_data_emissao = fields.Date(
        related="move_line_id.move_id.invoice_date",
        string="Data de emissão",
        store=True,
    )
    split_data_vencimento = fields.Date(
        related="move_line_id.move_id.invoice_date_due",
        string="Data de vencimento",
        store=True,
    )
    split_data_competencia = fields.Date(
        related="move_line_id.move_id.date", string="Data de competência", store=True
    )

    # --- pagamento (vem da conciliação do extrato) ---------------------
    # Lançamento feito direto no banco: a própria linha do extrato.
    # Conta a pagar/receber: as linhas do extrato conciliadas com ela.
    split_pag_data = fields.Date(
        "Data de pagamento (extrato)",
        compute="_compute_split_pagamento",
        store=True,
        help="Data da linha do extrato que pagou. Com vários pagamentos, a mais "
        "recente.",
    )
    split_pag_conta_id = fields.Many2one(
        "account.journal",
        "Banco",
        compute="_compute_split_pagamento",
        store=True,
        help="Banco que pagou. Com vários pagamentos, o do mais recente.",
    )
    split_pag_extrato = fields.Char(
        "Linha do extrato",
        compute="_compute_split_pagamento_texto",
        help="Todas as linhas do extrato que pagaram, da mais antiga para a mais "
        "recente.",
    )
    split_pag_rotulo = fields.Char(
        "Rótulo (banco)", compute="_compute_split_pagamento_texto"
    )

    def _split_pagamentos(self):
        """Lista (linha do extrato ou nada, banco, data) dos pagamentos, do mais antigo
        para o mais recente."""
        self.ensure_one()
        move = self.sudo().move_line_id.move_id
        if not move:
            return []
        bancos = ("bank", "cash", "credit")
        if move.statement_line_id:
            st = move.statement_line_id
            return [(st, move.journal_id, st.date or move.date)]
        if move.journal_id.type in bancos:
            return [(False, move.journal_id, move.date)]
        abertas = move.line_ids.filtered(
            lambda lin: lin.account_id.account_type
            in ("liability_payable", "asset_receivable")
        )
        contrapartes = (
            abertas.matched_debit_ids.debit_move_id
            | abertas.matched_credit_ids.credit_move_id
        ) - abertas
        pagamentos, vistos = [], set()
        for c in contrapartes.sorted(lambda lin: (lin.date, lin.id)):
            m = c.move_id
            if m.id in vistos:
                continue
            vistos.add(m.id)
            if m.statement_line_id:
                pagamentos.append(
                    (
                        m.statement_line_id,
                        m.journal_id,
                        m.statement_line_id.date or m.date,
                    )
                )
            elif m.journal_id.type in bancos:
                # Pagamento lançado no banco sem linha de extrato.
                pagamentos.append((False, m.journal_id, m.date))
            # Diferença de câmbio e outros ajustes automáticos ficam de fora.
        return pagamentos

    # --- budget: coluna do plano Budgets --------------------------------
    @api.model
    def _split_coluna_budget(self):
        """Coluna onde fica o budget. Só o plano principal do Odoo usa
        account_id; os outros têm coluna própria (x_planN_id)."""
        plano = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "=ilike", "Budgets")], limit=1)
        )
        if not plano:
            return None
        coluna = (plano.root_id or plano)._column_name()
        return coluna if coluna in self._fields else None

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        """Telas do Saídas e entradas: "account_id" vira a coluna do plano Budgets."""
        arch, view = super()._get_view(view_id, view_type, **options)
        if view and (view.name or "").startswith("account.analytic.line.split"):
            coluna = self._split_coluna_budget()
            if coluna and coluna != "account_id":
                for node in arch.xpath("//field[@name='account_id']"):
                    node.set("name", coluna)
                for node in arch.xpath("//filter[@context]"):
                    contexto = node.get("context")
                    if "'account_id'" in contexto:
                        node.set(
                            "context", contexto.replace("'account_id'", f"'{coluna}'")
                        )
        return arch, view

    def _split_pagamentos_detalhados(self):
        """Cada pagamento desta linha: (linha do extrato ou False, banco, data,
        fração, lançamento do pagamento). A fração é a parte do total que esse
        pagamento quitou (1 quando o lançamento foi feito direto no banco)."""
        self.ensure_one()
        move = self.sudo().move_line_id.move_id
        if not move:
            return []
        bancos = ("bank", "cash", "credit")
        if move.statement_line_id:
            st = move.statement_line_id
            return [(st, move.journal_id, st.date or move.date, 1.0, move)]
        if move.journal_id.type in bancos:
            return [(False, move.journal_id, move.date, 1.0, move)]
        abertas = move.line_ids.filtered(
            lambda lin: lin.account_id.account_type
            in ("liability_payable", "asset_receivable")
        )
        total = abs(sum(abertas.mapped("balance")))
        if not total:
            return []
        por_movimento = {}
        for linha in abertas:
            partes = [(p.debit_move_id, p.amount) for p in linha.matched_debit_ids]
            partes += [(p.credit_move_id, p.amount) for p in linha.matched_credit_ids]
            for contraparte, valor in partes:
                if contraparte in abertas:
                    continue
                m = contraparte.move_id
                if m.statement_line_id:
                    dados = (
                        m.statement_line_id,
                        m.journal_id,
                        m.statement_line_id.date or m.date,
                    )
                elif m.journal_id.type in bancos:
                    dados = (False, m.journal_id, m.date)  # pagamento lançado à mão
                else:
                    continue  # diferença de câmbio e outros ajustes automáticos
                anterior = por_movimento.get(m.id)
                por_movimento[m.id] = (
                    *dados,
                    (anterior[3] if anterior else 0.0) + abs(valor) / total,
                    m,
                )
        return sorted(por_movimento.values(), key=lambda p: (p[2], p[1].id))

    @api.depends(
        "move_line_id.move_id.statement_line_id.date",
        "move_line_id.move_id.journal_id",
        "move_line_id.move_id.payment_state",
        "move_line_id.move_id.line_ids.matched_debit_ids",
        "move_line_id.move_id.line_ids.matched_credit_ids",
        "move_line_id.move_id.line_ids.matched_debit_ids.debit_move_id.date",
        "move_line_id.move_id.line_ids.matched_credit_ids.credit_move_id.date",
    )
    def _compute_split_pagamento(self):
        for linha in self:
            pagamentos = linha._split_pagamentos()
            if pagamentos:
                _st, banco, data = pagamentos[-1]
                linha.split_pag_data = data
                linha.split_pag_conta_id = banco
            else:
                linha.split_pag_data = False
                linha.split_pag_conta_id = False

    def _compute_split_pagamento_texto(self):
        # Sem guardar: a numeração das linhas do extrato muda quando entram
        # linhas novas no mês, então é calculada na hora de mostrar.
        for linha in self:
            extratos = [st for st, _b, _d in linha._split_pagamentos() if st]
            linha.split_pag_extrato = (
                " · ".join(st.split_seq_mes for st in extratos if st.split_seq_mes)
                or False
            )
            linha.split_pag_rotulo = (
                " · ".join(st.payment_ref for st in extratos if st.payment_ref) or False
            )

    # --- do cadastro ---------------------------------------------------
    split_tipo_contato = fields.Selection(
        related="partner_id.split_tipo_contato", string="Tipo de contato", store=True
    )
    split_razao_social = fields.Char(
        related="partner_id.split_razao_social", string="Razão social", store=True
    )
    split_cpf_cnpj = fields.Char(
        related="partner_id.split_cpf_cnpj", string="CPF/CNPJ", store=True
    )
    split_cpf_vinculado = fields.Char(
        related="partner_id.split_cpf_vinculado", string="CPF vinculado", store=True
    )
    split_mei = fields.Selection(
        related="partner_id.split_receita_simei", string="MEI", store=True
    )

    # --- câmbio gerencial ----------------------------------------------
    split_cambio_taxa = fields.Float(
        "Câmbio gerencial",
        digits=(12, 6),
        aggregator=False,
        related="move_line_id.split_cambio_taxa",
        store=True,
    )
    split_cambio_origem = fields.Selection(
        related="move_line_id.split_cambio_origem",
        string="Origem do câmbio",
        store=True,
    )
    split_veio_br = fields.Selection(
        [("sim", "Sim"), ("nao", "Não")],
        "Veio para o BR?",
        compute="_compute_split_veio_br",
        store=True,
    )

    @api.depends("split_cambio_origem")
    def _compute_split_veio_br(self):
        for linha in self:
            linha.split_veio_br = (
                "sim" if linha.split_cambio_origem == "fechamento" else "nao"
            )

    # --- valores por moeda ---------------------------------------------
    split_pago_usd = fields.Float(
        "Valor pago USD", digits=(16, 2), compute="_compute_split_valores", store=True
    )
    split_pago_cad = fields.Float(
        "Valor pago CAD", digits=(16, 2), compute="_compute_split_valores", store=True
    )
    split_pago_eur = fields.Float(
        "Valor pago EUR", digits=(16, 2), compute="_compute_split_valores", store=True
    )
    split_pago_brl = fields.Float(
        "Valor pago BRL", digits=(16, 2), compute="_compute_split_valores", store=True
    )

    split_doc_usd = fields.Float(
        "Valor doc USD", digits=(16, 2), compute="_compute_split_valores", store=True
    )
    split_doc_cad = fields.Float(
        "Valor doc CAD", digits=(16, 2), compute="_compute_split_valores", store=True
    )
    split_doc_eur = fields.Float(
        "Valor doc EUR", digits=(16, 2), compute="_compute_split_valores", store=True
    )
    split_doc_brl = fields.Float(
        "Valor doc BRL", digits=(16, 2), compute="_compute_split_valores", store=True
    )

    split_extrato_usd = fields.Float(
        "Valor da linha USD",
        digits=(16, 2),
        compute="_compute_split_valores",
        store=True,
    )
    split_extrato_cad = fields.Float(
        "Valor da linha CAD",
        digits=(16, 2),
        compute="_compute_split_valores",
        store=True,
    )
    split_extrato_eur = fields.Float(
        "Valor da linha EUR",
        digits=(16, 2),
        compute="_compute_split_valores",
        store=True,
    )
    split_extrato_brl = fields.Float(
        "Valor da linha BRL",
        digits=(16, 2),
        compute="_compute_split_valores",
        store=True,
    )

    # Mantido para compatibilidade: é o mesmo que "Valor pago BRL".
    split_valor_brl = fields.Float(
        "Valor em BRL", digits=(16, 2), compute="_compute_split_valores", store=True
    )

    @api.depends(
        "amount",
        "move_line_id.balance",
        "move_line_id.amount_currency",
        "move_line_id.currency_id",
        "move_line_id.split_valor_brl",
        "move_line_id.split_cambio_taxa",
        "move_line_id.split_valor_documento",
        "move_line_id.split_moeda_documento_id",
        "move_line_id.move_id.statement_line_id.amount",
        "move_line_id.move_id.statement_line_id.split_valor_empresa",
        "move_line_id.move_id.statement_line_id.split_valor_brl",
    )
    def _compute_split_valores(self):
        for linha in self:
            valores = dict.fromkeys(
                [
                    f"{grupo}_{m}"
                    for grupo in ("pago", "doc", "extrato")
                    for m in MOEDAS
                ],
                0.0,
            )
            movimento = linha.move_line_id
            base = -(movimento.balance or 0.0) if movimento else 0.0
            proporcao = (linha.amount / base) if base else 0.0

            if movimento:
                empresa = movimento.company_id.currency_id.name
                transacao = (
                    movimento.currency_id or movimento.company_id.currency_id
                ).name
                # Valor pago: na moeda da empresa e, se diferente, na da transação.
                if empresa in MOEDAS:
                    valores[f"pago_{empresa}"] = round(linha.amount, 2)
                if transacao in MOEDAS and transacao != empresa:
                    valores[f"pago_{transacao}"] = round(
                        -(movimento.amount_currency or 0.0) * proporcao, 2
                    )
                valores["pago_BRL"] = round(
                    (movimento.split_valor_brl or 0.0) * proporcao, 2
                )

                # Valor do documento (informado na conciliação).
                doc = movimento.split_valor_documento or 0.0
                if doc:
                    moeda_doc = movimento.split_moeda_documento_id.name or transacao
                    if moeda_doc in MOEDAS:
                        valores[f"doc_{moeda_doc}"] = round(doc, 2)
                    if moeda_doc != "BRL" and movimento.split_cambio_taxa:
                        valores["doc_BRL"] = round(doc * movimento.split_cambio_taxa, 2)

                # Valor da linha inteira do extrato.
                extrato = movimento.move_id.statement_line_id
                if extrato:
                    moeda_extrato = (
                        extrato.currency_id or extrato.company_id.currency_id
                    ).name
                    if moeda_extrato in MOEDAS:
                        valores[f"extrato_{moeda_extrato}"] = round(extrato.amount, 2)
                    if empresa in MOEDAS and empresa != moeda_extrato:
                        valores[f"extrato_{empresa}"] = round(
                            extrato.split_valor_empresa or 0.0, 2
                        )
                    valores["extrato_BRL"] = round(extrato.split_valor_brl or 0.0, 2)

            for chave, valor in valores.items():
                grupo, moeda = chave.split("_")
                linha[f"split_{grupo}_{moeda.lower()}"] = valor
            linha.split_valor_brl = valores["pago_BRL"]
