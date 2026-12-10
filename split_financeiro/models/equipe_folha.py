# pylint: disable=consider-merging-classes-inherited
"""Equipe Folha: a folha de PJ/RPA (contratos de cor) no Odoo.

Nasce quando o financeiro gera o mês na caixa Despesas do site: cada despesa
de contrato de cor vira uma linha aqui, em vez de conta a pagar direta.

Fluxo: Aguardando liberação → Liberado (Cleber) → E-mail enviado → NF recebida → Pago.
- O Cleber congela o mês para conferir: o que o site mandar nesse meio-tempo
  espera numa fila e só entra ao descongelar.
- Mudança do site depois de liberada volta a linha para "Aguardando liberação"
  (e pede reenvio do e-mail, se ele já tinha ido). Depois de NF recebida ou pago,
  nada muda: a diferença aparece no PAGO x PLANEJADO.
- Conta bancária define o pagador (fixo); o tomador vem igual e pode ser trocado.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

CORES = {
    "black",
    "black-navy",
    "blue",
    "green",
    "navy",
    "orange",
    "pink",
    "purple",
    "yellow",
}

STATUS = [
    ("aguardando", "Aguardando liberação"),
    ("liberado", "Liberado"),
    ("email", "E-mail enviado"),
    ("nf", "NF recebida"),
    ("pago", "Pago"),
    ("cancelado", "Cancelada pelo produtor"),
]


def _limpo(texto):
    return " ".join(str(texto or "").split()).strip().rstrip(".").strip()


def servico_em_ingles(servico, ingles):
    """ "Animação | Roteiro" -> "Animation | Script", serviço por serviço.
    Serviço sem nome em inglês continua em português."""
    partes = [p.strip() for p in str(servico or "").split("|") if p.strip()]
    return " | ".join((ingles or {}).get(p.lower(), p) for p in partes)


def descricao_nota(servico, contrato, justificativa, infos, budget, ingles=None):
    """Texto da nota (rubrica), pelas regras combinadas com o financeiro.
    `infos` e' o "Extra para NF" da linha do site (campo infos_incentivados).
    `ingles`: {serviço em minúsculas: nome em inglês}. Só o serviço vai em
    inglês, e só nos projetos internacionais; o resto da frase fica em português.
    O site (aba PLANEJADO) usa as mesmas regras."""
    natureza = (budget.split_natureza or "").strip().upper() if budget else ""
    tipo = (budget.split_tipo or "").strip().lower().replace("ç", "c") if budget else ""
    if natureza != "DEPARTAMENTO" and tipo == "servico internacional" and ingles:
        servico = servico_em_ingles(servico, ingles)
    servico, justificativa, infos = (
        _limpo(servico),
        _limpo(justificativa),
        _limpo(infos),
    )
    contrato = (contrato or "").strip().lower().replace("ã", "a")
    projeto = _limpo(budget.split_projeto) if budget else ""
    reembolso = contrato == "reembolso"

    def junta(*partes):
        partes = [p for p in partes if p]
        return ". ".join(partes) + ("." if partes else "")

    if contrato == "splitcoin":
        return junta(
            f"Prestação de serviços e cessão de direitos de {servico} para a Split",
            justificativa,
        )
    if natureza != "DEPARTAMENTO" and tipo in (
        "servico nacional",
        "servico internacional",
    ):
        if reembolso:
            return junta(
                f"Reembolso de {servico} referente ao projeto {projeto}",
                justificativa,
                infos,
            )
        return junta(
            f"Prestação de serviços e cessão de direitos de {servico} para o projeto "
            f"{projeto}",
            justificativa,
            infos,
        )
    if natureza != "DEPARTAMENTO" and tipo in ("incentivado", "gerenciamento"):
        if reembolso:
            return junta(f"Reembolso de {servico}", infos)
        return junta(f"Prestação de serviços e cessão de direitos de {servico}", infos)
    # Departamento (e qualquer tipo novo)
    if reembolso:
        return junta(f"Reembolso de {servico}", justificativa, infos)
    return junta(
        f"Prestação de serviços e cessão de direitos de {servico} para a Split",
        justificativa,
        infos,
    )


class ResPartner(models.Model):
    _inherit = "res.partner"

    split_sem_email_folha = fields.Boolean(
        "Sem solicitação de nota por e-mail",
        help="Está na Equipe Folha, mas não recebe o e-mail de solicitação de nota "
        "(sigilo).",
    )


class SplitFolhaMes(models.Model):
    _name = "split.folha.mes"
    _description = "Equipe Folha - mês"
    _order = "data_mes desc"

    name = fields.Char("Mês", required=True, index=True)
    data_mes = fields.Date("Início do mês")
    congelada = fields.Boolean("Congelada (em conferência)", readonly=True)
    congelada_por = fields.Many2one("res.users", "Congelada por", readonly=True)
    congelada_em = fields.Datetime("Congelada em", readonly=True)
    na_fila = fields.Integer("Mudanças na fila", compute="_compute_na_fila")

    _sql_constraints = [
        ("mes_uniq", "unique(name)", "Esse mês já existe na Equipe Folha.")
    ]

    def _compute_na_fila(self):
        Linha = self.env["split.folha.linha"]
        for m in self:
            m.na_fila = Linha.search_count(
                [
                    "|",
                    ("na_fila", "=", True),
                    ("mudanca_na_fila", "=", True),
                    ("mes_id", "=", m.id),
                ]
            )

    def _split_checar_cleber(self):
        if not (
            self.env.user.has_group("split_financeiro.group_folha_liberar")
            or self.env.user.has_group("base.group_system")
        ):
            raise UserError(
                _("Só o diretor de produção (ou um master) congela e libera a folha.")
            )

    def action_congelar(self):
        self._split_checar_cleber()
        self.write(
            {
                "congelada": True,
                "congelada_por": self.env.user.id,
                "congelada_em": fields.Datetime.now(),
            }
        )

    def action_descongelar(self):
        self._split_checar_cleber()
        self.write({"congelada": False})
        for mes in self:
            linhas = self.env["split.folha.linha"].search([("mes_id", "=", mes.id)])
            linhas.filtered("na_fila").write({"na_fila": False})
            for linha in linhas.filtered("mudanca_na_fila"):
                linha._split_aplicar_do_site()


class SplitFolhaLinha(models.Model):
    _name = "split.folha.linha"
    _description = "Equipe Folha - linha"
    _inherit = ["mail.thread"]
    _order = "data_mes desc, budget, nome"

    caixa_id = fields.Many2one(
        "split.despesa.site", "Despesa do site", ondelete="set null", index=True
    )
    id_despesa = fields.Char("Id da despesa", index=True, readonly=True)
    mes_id = fields.Many2one(
        "split.folha.mes",
        "Mês da folha",
        required=True,
        index=True,
        ondelete="restrict",
    )
    mes = fields.Char(related="mes_id.name", store=True, string="Mês")
    data_mes = fields.Date(related="mes_id.data_mes", store=True)
    budget_id = fields.Many2one("account.analytic.account", "Budget", readonly=True)
    budget = fields.Char("Budget (site)", readonly=True)
    projeto = fields.Char(related="budget_id.split_projeto", string="Projeto")
    partner_id = fields.Many2one("res.partner", "Cadastro", readonly=True, index=True)
    nome = fields.Char(readonly=True)
    creditos = fields.Char(related="partner_id.split_nome_creditos", string="Créditos")
    razao_social = fields.Char(
        related="partner_id.split_razao_social", string="Razão social"
    )
    cnpj_prestador = fields.Char(
        related="partner_id.split_cpf_cnpj", string="CNPJ/CPF do prestador"
    )
    email = fields.Char(compute="_compute_email", string="E-mail")
    dados_bancarios = fields.Char(compute="_compute_banco", string="Dados bancários")
    servico = fields.Char("Serviço", readonly=True)
    contrato = fields.Char(readonly=True)
    justificativa_id = fields.Many2one(
        "split.justificativa", "Justificativa", readonly=True
    )
    infos_incentivados = fields.Char(
        "Extra para NF",
        readonly=True,
        help="Texto extra que vai no fim da descrição da nota (antes: Infos "
        "incentivados).",
    )
    rubrica = fields.Text(
        "Descrição da nota (rubrica)", compute="_compute_rubrica", store=True
    )
    codigo_tributacao = fields.Char("Código de tributação", compute="_compute_codigo")
    valor_bruto = fields.Float(
        "Valor bruto (BRL)", digits=(16, 2), readonly=True, tracking=True
    )
    valor_liberado = fields.Float(
        "Valor liberado",
        digits=(16, 2),
        readonly=True,
        help="Valor no momento da liberação do Cleber.",
    )
    valor_liquido = fields.Float(
        "Valor líquido",
        digits=(16, 2),
        readonly=True,
        help="Bruto menos as retenções da nota (vem do XML).",
    )
    retencoes = fields.Char(
        "Retenções", readonly=True, help="Ex.: ISS 2%: R$ 60,00 · IRRF 1,5%: R$ 45,00"
    )
    journal_id = fields.Many2one(
        "account.journal",
        "Conta bancária",
        tracking=True,
        domain="[('type', 'in', ('bank', 'cash', 'credit'))]",
    )
    pagador_id = fields.Many2one(
        related="journal_id.company_id", store=True, string="Pagador"
    )
    tomador_id = fields.Many2one(
        "res.company",
        "Tomador",
        compute="_compute_tomador",
        store=True,
        readonly=False,
        tracking=True,
    )
    cnpj_tomador = fields.Char(related="tomador_id.vat", string="CNPJ do tomador")
    tomador_diferente = fields.Boolean(
        "Tomador ≠ pagador", compute="_compute_tomador_diferente", store=True
    )
    status = fields.Selection(STATUS, default="aguardando", tracking=True, index=True)
    alterado_depois = fields.Boolean("Alterado desde a liberação", readonly=True)
    reenviar_email = fields.Boolean("Reenviar e-mail", readonly=True)
    na_fila = fields.Boolean("Na fila (mês congelado)", readonly=True, index=True)
    mudanca_na_fila = fields.Boolean(readonly=True)
    oculta = fields.Boolean("Cancelada e já vista", readonly=True, index=True)
    move_id = fields.Many2one(
        "account.move", "Conta a pagar", readonly=True, copy=False
    )
    nf_numero = fields.Char("Nº NF")
    nf_emissao = fields.Date("Emissão da NF")
    nf_competencia = fields.Date("Competência da NF")
    data_pagamento = fields.Date(
        "Data de pagamento", compute="_compute_pagamento", store=True
    )
    obs = fields.Char("Obs.")

    @api.depends(
        "partner_id.split_email_profissional",
        "partner_id.split_email_pessoal",
        "partner_id.email",
    )
    def _compute_email(self):
        for lin in self:
            p = lin.partner_id
            lin.email = (
                p.split_email_profissional or p.split_email_pessoal or p.email or ""
            )

    def _compute_banco(self):
        for lin in self:
            conta = lin.partner_id.bank_ids[:1]
            lin.dados_bancarios = conta.acc_number if conta else ""

    @api.depends(
        "servico",
        "contrato",
        "justificativa_id",
        "infos_incentivados",
        "budget_id",
        "budget_id.split_natureza",
        "budget_id.split_tipo",
        "budget_id.split_projeto",
    )
    def _compute_rubrica(self):
        ingles = self.env["split.funcao.tributacao"]._split_mapa_ingles()
        for lin in self:
            lin.rubrica = descricao_nota(
                lin.servico,
                lin.contrato,
                lin.justificativa_id.name,
                lin.infos_incentivados,
                lin.budget_id,
                ingles,
            )

    def _compute_codigo(self):
        Funcao = self.env["split.funcao.tributacao"].sudo()
        for lin in self:
            primeiro = (lin.servico or "").split("|")[0].strip()
            f = (
                Funcao.search([("name", "=ilike", primeiro)], limit=1)
                if primeiro
                else Funcao
            )
            lin.codigo_tributacao = f.codigo or ""

    @api.depends("journal_id")
    def _compute_tomador(self):
        # Ao escolher a conta bancária, o tomador vem igual ao pagador; depois
        # pode ser trocado à mão (trocar a conta de novo reinicia o tomador).
        for lin in self:
            if lin.journal_id:
                lin.tomador_id = lin.journal_id.company_id

    @api.depends("tomador_id", "pagador_id")
    def _compute_tomador_diferente(self):
        for lin in self:
            lin.tomador_diferente = bool(
                lin.tomador_id and lin.pagador_id and lin.tomador_id != lin.pagador_id
            )

    @api.depends("move_id.payment_state", "move_id.line_ids.matched_debit_ids")
    def _compute_pagamento(self):
        for lin in self:
            move = lin.move_id
            datas = (
                move.line_ids.filtered(
                    lambda x: x.account_id.account_type == "liability_payable"
                ).matched_debit_ids.debit_move_id.mapped("date")
                if move
                else []
            )
            lin.data_pagamento = max(datas) if datas else False

    @api.model
    def _split_atualizar_pagos(self):
        """Chamado pelo cron: conta paga (parcial ou total) põe a linha em Pago."""
        linhas = self.search(
            [("move_id", "!=", False), ("status", "not in", ("pago", "cancelado"))]
        )
        for lin in linhas:
            if lin.move_id.payment_state in ("paid", "in_payment", "partial"):
                lin.status = "pago"

    # --- criação a partir da caixa ----------------------------------------
    @api.model
    def _split_de_caixa(self, rec):
        """Cria (ou devolve) a linha da folha de uma despesa de contrato de cor."""
        existente = self.search([("id_despesa", "=", rec.id_despesa)], limit=1)
        if existente:
            return existente
        mes = self.env["split.folha.mes"].search(
            [("name", "=", rec.mes)], limit=1
        ) or self.env["split.folha.mes"].create(
            {"name": rec.mes, "data_mes": rec.data_mes}
        )
        return self.create(
            dict(
                self._split_valores_da_caixa(rec),
                caixa_id=rec.id,
                id_despesa=rec.id_despesa,
                mes_id=mes.id,
                na_fila=mes.congelada,
            )
        )

    @api.model
    def _split_valores_da_caixa(self, rec):
        return {
            "budget_id": rec.budget_id.id,
            "budget": rec.budget,
            "partner_id": rec.partner_id.id,
            "nome": rec.nome_site,
            "servico": rec.servico,
            "contrato": rec.contrato,
            "justificativa_id": rec.justificativa_id.id,
            "infos_incentivados": rec.infos_incentivados,
            "valor_bruto": rec.valor_site,
            "journal_id": rec.journal_id.id or False,
        }

    def _split_do_site(self):
        """A despesa mudou no site. Com o mês congelado, espera na fila."""
        for lin in self:
            if lin.mes_id.congelada:
                lin.mudanca_na_fila = True
            else:
                lin._split_aplicar_do_site()

    def _split_aplicar_do_site(self):
        for lin in self:
            lin.mudanca_na_fila = False
            rec = lin.caixa_id
            if not rec or lin.status in ("nf", "pago", "cancelado"):
                continue
            novos = self._split_valores_da_caixa(rec)
            novos.pop("journal_id")
            mudou = any(
                (lin[c].id if hasattr(lin[c], "id") else lin[c]) != v
                for c, v in novos.items()
            )
            if not mudou:
                continue
            extra = {}
            if lin.status in ("liberado", "email"):
                extra = {
                    "status": "aguardando",
                    "alterado_depois": True,
                    "reenviar_email": lin.status == "email" or lin.reenviar_email,
                }
            lin.write(dict(novos, **extra))
            lin.message_post(
                body="A despesa mudou no site."
                + (" Volta para aguardando liberação." if extra else "")
            )

    def _split_removida_no_site(self):
        for lin in self:
            if lin.status in ("nf", "pago"):
                lin.message_post(
                    body=_(
                        "A despesa foi removida no site depois da nota ou do "
                        "pagamento."
                    )
                )
                continue
            email_foi = lin.status == "email" or lin.reenviar_email
            lin.write({"status": "cancelado"})
            lin.message_post(
                body="Cancelada pelo produtor (removida no site)."
                + (
                    " O e-mail já tinha sido enviado: avise a pessoa para não emitir a "
                    "nota."
                    if email_foi
                    else ""
                )
            )

    # --- ações ---------------------------------------------------------------
    def action_liberar(self):
        self.env["split.folha.mes"]._split_checar_cleber()
        for lin in self.filtered(lambda x: x.status == "aguardando" and not x.na_fila):
            lin.write(
                {
                    "status": "liberado",
                    "valor_liberado": lin.valor_bruto,
                    "alterado_depois": False,
                }
            )

    def action_voltar_aguardando(self):
        self.env["split.folha.mes"]._split_checar_cleber()
        self.filtered(lambda x: x.status == "liberado").write({"status": "aguardando"})

    def action_ciencia_cancelada(self):
        """O Cleber viu a linha cancelada pelo produtor: some da folha."""
        self.env["split.folha.mes"]._split_checar_cleber()
        self.filtered(lambda x: x.status == "cancelado").write({"oculta": True})

    def action_criar_conta(self):
        """Enquanto o importador de XML não existe: gera a conta a pagar direto."""
        problemas, geradas = [], 0
        for lin in self:
            if lin.move_id and lin.move_id.state != "cancel":
                continue
            if lin.status not in ("liberado", "email", "nf"):
                problemas.append(f"- {lin.nome} ({lin.budget}): ainda não liberada")
                continue
            if not lin.journal_id:
                problemas.append(f"- {lin.nome} ({lin.budget}): falta a conta bancária")
                continue
            if lin.tomador_diferente:
                problemas.append(
                    f"- {lin.nome} ({lin.budget}): tomador diferente do pagador "
                    f"(retida)"
                )
                continue
            nota = self.env["split.nfse"].search(
                [("linha_ids", "in", lin.id), ("move_id", "=", False)], limit=1
            )
            if nota:
                nota.action_criar_conta()
                if nota.move_id:
                    geradas += 1
                continue
            rec = lin.caixa_id
            if not rec:
                problemas.append(
                    f"- {lin.nome} ({lin.budget}): despesa do site não encontrada"
                )
                continue
            rec.with_context(split_do_site=True).write(
                {"journal_id": lin.journal_id.id}
            )
            if not rec.account_id:
                problemas.append(
                    f"- {lin.nome} ({lin.budget}): falta a categoria na caixa Despesas "
                    f"do site"
                )
                continue
            move = rec._split_criar_conta()
            lin.write({"move_id": move.id})
            geradas += 1
        mensagem = f"{geradas} conta(s) a pagar criada(s) em rascunho."
        if problemas:
            mensagem += "\n\nNão criadas:\n" + "\n".join(problemas[:30])
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Equipe Folha",
                "message": mensagem,
                "type": "warning" if problemas else "success",
                "sticky": bool(problemas),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }
