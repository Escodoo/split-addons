# pylint: disable=consider-merging-classes-inherited
"""Projetos e Departamentos — fase 2: parcelas e receitas.

- split.budget.parcela: parcelas normais e extras de cada projeto.
- Receita Planejada = valor total do projeto + parcelas extras (em reais, PTAX do dia).
- Receita Efetiva = o que já entrou (valor real) + o que falta (PTAX do dia).
- Parcela pendente cujo mês previsto já passou fica "atrasada" e, na projeção,
  vai andando para o mês corrente até entrar.
- t_receitas_projetos (publicada no BigQuery): por budget e mês, o valor do
  budget (parcela × % custo de produção) e a margem de produção
  (parcela × % margem de produção). Recebidas entram sempre; pendentes só se o
  projeto tem 99% ou 100% de chances.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .budget_projetos import GRUPOS_VALORES, PROJETO

_logger = logging.getLogger(__name__)

SITUACOES = [("pendente", "Pendente"), ("parcial", "Parcial"), ("recebida", "Recebida")]

# Margem de produção padrão da Split
MP_PADRAO = 0.05


def _primeiro_dia(data):
    return data.replace(day=1) if data else False


class SplitBudgetParcela(models.Model):
    _name = "split.budget.parcela"
    _description = "Parcela de um projeto"
    _order = "budget_id, extra, numero, id"

    budget_id = fields.Many2one(
        "account.analytic.account",
        "Projeto",
        required=True,
        ondelete="cascade",
        index=True,
    )
    extra = fields.Boolean("Parcela extra", index=True)
    numero = fields.Integer("Nº", required=True, default=1)
    rotulo = fields.Char("Parcela", compute="_compute_rotulo")
    motivo = fields.Char("Motivo da parcela extra")
    data_prevista = fields.Date("Data prevista")
    moeda = fields.Selection(related="budget_id.split_moeda", string="Moeda")
    valor_moeda = fields.Float("Valor na moeda", digits=(16, 2))
    valor_previsto_reais = fields.Float(
        "Valor em reais",
        digits=(16, 2),
        help="Com moeda estrangeira: valor na moeda × PTAX de venda mais recente "
        "(atualiza sozinho). Em real: digitado.",
    )
    caixa_id = fields.Many2one(
        "split.budget.opcao",
        "Caixa",
        domain="[('tipo', '=', 'caixa')]",
        ondelete="restrict",
    )
    classificacao_id = fields.Many2one(
        "split.budget.opcao",
        "Classificação",
        domain="[('tipo', '=', 'classificacao')]",
        ondelete="restrict",
    )
    situacao = fields.Selection(
        SITUACOES, "Situação", required=True, default="pendente"
    )
    valor_recebido_moeda = fields.Float("Recebido na moeda", digits=(16, 2))
    valor_recebido_reais = fields.Float(
        "Recebido em reais",
        digits=(16, 2),
        help="O que entrou de fato (câmbio de fechamento).",
    )
    data_recebimento = fields.Date("Data do recebimento")
    valor_pendente_reais = fields.Float(
        "Pendente em reais", digits=(16, 2), readonly=True
    )
    atrasada = fields.Boolean(
        readonly=True,
        index=True,
        help="Pendente e o mês previsto já passou.",
    )
    mes_projecao = fields.Date(
        "Mês na projeção",
        readonly=True,
        help="Mês em que o que falta receber entra na projeção: o mês "
        "previsto ou, se atrasada, o mês corrente.",
    )
    invoice = fields.Char(help="Na fase 3 vem sozinha da invoice emitida.")

    _sql_constraints = [
        (
            "budget_numero_uniq",
            "unique(budget_id, extra, numero)",
            "Já existe uma parcela com este número neste projeto.",
        )
    ]

    @api.depends(
        "numero", "extra", "budget_id.split_qtd_parcelas", "budget_id.split_qtd_extras"
    )
    def _compute_rotulo(self):
        for p in self:
            total = (
                p.budget_id.split_qtd_extras
                if p.extra
                else p.budget_id.split_qtd_parcelas
            )
            p.rotulo = f"{p.numero:02d}-{max(total or 0, p.numero):02d}"

    @api.constrains("numero")
    def _check_numero(self):
        for p in self:
            if not 1 <= p.numero <= 100:
                raise ValidationError(_("O número da parcela vai de 1 a 100."))

    @api.constrains("extra", "motivo")
    def _check_motivo(self):
        for p in self:
            if p.extra and not (p.motivo or "").strip():
                raise ValidationError(
                    _("Parcela extra %s: escreva o motivo.", p.rotulo)
                )

    @api.constrains("budget_id")
    def _check_projeto(self):
        for p in self:
            if p.budget_id.split_natureza != PROJETO:
                raise ValidationError(_("Parcelas só existem em projetos."))

    # ------------------------------------------------------------------
    def _split_calculos(self, hoje=None, taxas=None):
        """Valores que dependem da PTAX e da data de hoje."""
        hoje = hoje or fields.Date.context_today(self)
        mes_atual = _primeiro_dia(hoje)
        taxas = taxas if taxas is not None else {}
        Conta = self.env["account.analytic.account"]
        saida = {}
        for p in self:
            moeda = p.budget_id.split_moeda
            if moeda and moeda not in taxas:
                taxas[moeda] = Conta._split_ptax(moeda)[0]
            taxa = taxas.get(moeda) if moeda else 1.0
            previsto = (
                round((p.valor_moeda or 0) * taxa, 2)
                if moeda
                else (p.valor_previsto_reais or 0)
            )
            if p.situacao == "recebida":
                pendente = 0.0
            elif p.situacao == "parcial":
                if moeda:
                    pendente = round(
                        max((p.valor_moeda or 0) - (p.valor_recebido_moeda or 0), 0)
                        * taxa,
                        2,
                    )
                else:
                    pendente = round(
                        max(previsto - (p.valor_recebido_reais or 0), 0), 2
                    )
            else:
                pendente = previsto
            prevista = _primeiro_dia(p.data_prevista)
            atrasada = bool(pendente and prevista and prevista < mes_atual)
            mes = False
            if pendente:
                mes = mes_atual if (atrasada or not prevista) else prevista
            vals = {
                "valor_pendente_reais": pendente,
                "atrasada": atrasada,
                "mes_projecao": mes,
            }
            if moeda:
                vals["valor_previsto_reais"] = previsto
            saida[p.id] = {k: v for k, v in vals.items() if p[k] != v}
        return saida

    def _split_recalcular(self):  # pylint: disable=missing-return
        taxas = {}
        for p in self:
            novos = p._split_calculos(taxas=taxas).get(p.id)
            if novos:
                super(
                    SplitBudgetParcela, p.with_context(split_parcela_calc=True)
                ).write(novos)

    @api.model_create_multi
    def create(self, vals_list):
        parcelas = super().create(vals_list)
        parcelas._split_recalcular()
        return parcelas

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("split_parcela_calc"):
            self._split_recalcular()
        return res

    @api.model
    def _split_atualizar_todas(self):
        """Rotina: PTAX nova e virada de mês."""
        self.sudo().search([])._split_recalcular()

    # ------------------------------------------------------------------
    def _split_bloqueada_importacao(self):
        """Parcela que a importação "Só atualizar as parcelas" não pode mudar.
        Na fase 3.3 (conciliação) passa a valer para as parcelas conciliadas."""
        return False

    def _split_linhas_receita(self):
        """Linhas da t_receitas_projetos desta parcela: (mês, valor em reais,
        situação, data). Data: recebida = data do recebimento (entrada no
        Brasil); pendente/atrasada = data prevista (vencimento)."""
        self.ensure_one()
        linhas = []
        if self.situacao in ("recebida", "parcial") and self.valor_recebido_reais:
            data = self.data_recebimento or self.data_prevista
            linhas.append(
                (_primeiro_dia(data), self.valor_recebido_reais, "recebida", data)
            )
        if self.valor_pendente_reais and self.budget_id.split_na_projecao:
            linhas.append(
                (
                    self.mes_projecao,
                    self.valor_pendente_reais,
                    "atrasada" if self.atrasada else "pendente",
                    self.data_prevista,
                )
            )
        return linhas


class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    split_etapa_id = fields.Many2one(
        "split.budget.opcao",
        "Etapa",
        domain="[('tipo', '=', 'etapa')]",
        ondelete="restrict",
    )
    split_qtd_parcelas = fields.Integer("Quantidade de parcelas", groups=GRUPOS_VALORES)
    split_parcela_ids = fields.One2many(
        "split.budget.parcela",
        "budget_id",
        "Parcelas",
        domain=[("extra", "=", False)],
        context={"default_extra": False},
        groups=GRUPOS_VALORES,
    )
    split_tem_extras = fields.Boolean("Parcelas extras?", groups=GRUPOS_VALORES)
    split_extras_valor_moeda = fields.Float(
        "Total das extras na moeda", digits=(16, 2), groups=GRUPOS_VALORES
    )
    split_extras_valor_reais = fields.Float(
        "Total das extras em reais",
        digits=(16, 2),
        groups=GRUPOS_VALORES,
        help="Com moeda estrangeira: × PTAX de venda mais recente. Em real: digitado.",
    )
    split_qtd_extras = fields.Integer(
        "Quantidade de parcelas extras", groups=GRUPOS_VALORES
    )
    split_extra_ids = fields.One2many(
        "split.budget.parcela",
        "budget_id",
        "Parcelas extras",
        domain=[("extra", "=", True)],
        context={"default_extra": True},
        groups=GRUPOS_VALORES,
    )

    split_receita_planejada = fields.Float(
        "Receita Planejada",
        digits=(16, 2),
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
        help="Valor total do projeto + parcelas extras, em reais (PTAX do dia).",
    )
    split_receita_recebida = fields.Float(
        "Recebido",
        digits=(16, 2),
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_receita_pendente = fields.Float(
        "A receber",
        digits=(16, 2),
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_receita_efetiva = fields.Float(
        "Receita Efetiva",
        digits=(16, 2),
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
        help="O que já entrou (valor real) + o que falta receber (PTAX do dia).",
    )
    split_falta_distribuir = fields.Float(
        "Falta distribuir nas parcelas",
        digits=(16, 2),
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
        help="Valor total − soma das parcelas (na moeda do projeto). Negativo: as "
        "parcelas passam do total.",
    )
    split_extras_falta = fields.Float(
        "Falta distribuir nas extras",
        digits=(16, 2),
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_parcelas_atrasadas = fields.Integer(
        "Parcelas atrasadas",
        compute="_compute_receitas",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_aviso_parcelas = fields.Char(
        compute="_compute_aviso_parcelas", groups=GRUPOS_VALORES
    )

    @api.depends(
        "split_valor_reais",
        "split_valor_moeda",
        "split_moeda",
        "split_tem_extras",
        "split_extras_valor_reais",
        "split_extras_valor_moeda",
        "split_parcela_ids.valor_moeda",
        "split_parcela_ids.valor_previsto_reais",
        "split_parcela_ids.valor_recebido_reais",
        "split_parcela_ids.valor_pendente_reais",
        "split_parcela_ids.atrasada",
        "split_extra_ids.valor_moeda",
        "split_extra_ids.valor_previsto_reais",
        "split_extra_ids.valor_recebido_reais",
        "split_extra_ids.valor_pendente_reais",
        "split_extra_ids.atrasada",
    )
    def _compute_receitas(self):
        for conta in self:
            normais = conta.split_parcela_ids
            extras = (
                conta.split_extra_ids
                if conta.split_tem_extras
                else conta.split_extra_ids.browse()
            )
            todas = normais | extras
            conta.split_receita_planejada = round(
                (conta.split_valor_reais or 0)
                + (
                    (conta.split_extras_valor_reais or 0)
                    if conta.split_tem_extras
                    else 0
                ),
                2,
            )
            conta.split_receita_recebida = round(
                sum(todas.mapped("valor_recebido_reais")), 2
            )
            conta.split_receita_pendente = round(
                sum(todas.mapped("valor_pendente_reais")), 2
            )
            conta.split_receita_efetiva = round(
                conta.split_receita_recebida + conta.split_receita_pendente, 2
            )
            if conta.split_moeda:
                conta.split_falta_distribuir = round(
                    (conta.split_valor_moeda or 0) - sum(normais.mapped("valor_moeda")),
                    2,
                )
                conta.split_extras_falta = (
                    round(
                        (conta.split_extras_valor_moeda or 0)
                        - sum(extras.mapped("valor_moeda")),
                        2,
                    )
                    if conta.split_tem_extras
                    else 0
                )
            else:
                conta.split_falta_distribuir = (
                    round(
                        (conta.split_valor_reais or 0)
                        - sum(normais.mapped("valor_previsto_reais")),
                        2,
                    )
                    if normais
                    else 0
                )
                conta.split_extras_falta = (
                    round(
                        (conta.split_extras_valor_reais or 0)
                        - sum(extras.mapped("valor_previsto_reais")),
                        2,
                    )
                    if conta.split_tem_extras
                    else 0
                )
            if not normais:
                conta.split_falta_distribuir = 0
            for campo in ("split_falta_distribuir", "split_extras_falta"):
                if abs(conta[campo]) < 0.05:  # centavos de arredondamento da planilha
                    conta[campo] = 0
            conta.split_parcelas_atrasadas = len(todas.filtered("atrasada"))

    @api.depends(
        "split_falta_distribuir",
        "split_extras_falta",
        "split_moeda",
        "split_parcelas_atrasadas",
    )
    def _compute_aviso_parcelas(self):
        for conta in self:
            moeda = conta.split_moeda or "R$"
            partes = []
            for valor, rotulo in (
                (conta.split_falta_distribuir, _("nas parcelas")),
                (conta.split_extras_falta, _("nas parcelas extras")),
            ):
                if abs(valor or 0) >= 0.05:  # centavos de arredondamento não contam
                    texto = (
                        f"{abs(valor):,.2f}".replace(",", "X")
                        .replace(".", ",")
                        .replace("X", ".")
                    )
                    partes.append(
                        _(
                            "Falta distribuir %(m)s %(v)s %(r)s",
                            m=moeda,
                            v=texto,
                            r=rotulo,
                        )
                        if valor > 0
                        else _(
                            "As parcelas passam do total em %(m)s %(v)s %(r)s",
                            m=moeda,
                            v=texto,
                            r=rotulo,
                        )
                    )
            if conta.split_parcelas_atrasadas:
                partes.append(
                    _("%s parcela(s) atrasada(s)", conta.split_parcelas_atrasadas)
                )
            conta.split_aviso_parcelas = " · ".join(partes) or False

    # ------------------------------------------------------------------
    @api.onchange("split_tem_extras", "split_extras_valor_moeda", "split_moeda")
    def _onchange_split_extras(self):
        for conta in self:
            if conta.split_moeda and conta.split_tem_extras:
                taxa = conta._split_ptax(conta.split_moeda)[0]
                conta.split_extras_valor_reais = round(
                    (conta.split_extras_valor_moeda or 0) * taxa, 2
                )

    @api.onchange("split_natureza")
    def _onchange_split_mp_padrao(self):
        for conta in self:
            if (
                conta.split_natureza == PROJETO
                and not conta.id
                and not conta.split_mp_pct
            ):
                conta.split_mp_pct = MP_PADRAO

    @api.constrains("split_qtd_parcelas", "split_qtd_extras")
    def _check_split_qtd(self):
        for conta in self:
            for qtd in (conta.split_qtd_parcelas, conta.split_qtd_extras):
                if not 0 <= (qtd or 0) <= 100:
                    raise ValidationError(_("A quantidade de parcelas vai de 1 a 100."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("split_natureza") == PROJETO and "split_mp_pct" not in vals:
                vals["split_mp_pct"] = MP_PADRAO
        contas = super().create(vals_list)
        contas._split_extras_em_reais()
        return contas

    def write(self, vals):
        res = super().write(vals)
        if {"split_moeda", "split_tem_extras", "split_extras_valor_moeda"} & set(vals):
            self._split_extras_em_reais()
        if "split_moeda" in vals:
            self.sudo().split_parcela_ids._split_recalcular()
            self.sudo().split_extra_ids._split_recalcular()
        return res

    def _split_extras_em_reais(self):
        for conta in self.sudo():
            if conta.split_moeda and conta.split_tem_extras:
                taxa = conta._split_ptax(conta.split_moeda)[0]
                novo = round((conta.split_extras_valor_moeda or 0) * taxa, 2)
                if conta.split_extras_valor_reais != novo:
                    conta.with_context(split_sem_calculo=True).write(
                        {"split_extras_valor_reais": novo}
                    )

    @api.model
    def _split_atualizar_valores(self):
        res = super()._split_atualizar_valores()
        self.sudo().with_context(active_test=False).search(
            [("split_tem_extras", "=", True), ("split_moeda", "!=", False)]
        )._split_extras_em_reais()
        self.env["split.budget.parcela"]._split_atualizar_todas()
        return res

    def action_split_criar_parcelas(self):
        """Cria as linhas que faltam até a quantidade de parcelas (e de extras)."""
        Parcela = self.env["split.budget.parcela"]
        for conta in self:
            classif = conta.split_classificacao_id.id
            for extra, qtd in (
                (False, conta.split_qtd_parcelas),
                (True, conta.split_qtd_extras if conta.split_tem_extras else 0),
            ):
                existentes = set(
                    (
                        conta.split_extra_ids if extra else conta.split_parcela_ids
                    ).mapped("numero")
                )
                for numero in range(1, (qtd or 0) + 1):
                    if numero not in existentes:
                        Parcela.create(
                            {
                                "budget_id": conta.id,
                                "extra": extra,
                                "numero": numero,
                                "classificacao_id": classif,
                                "motivo": _("(escreva o motivo)") if extra else False,
                            }
                        )
        return True


class SplitBigqueryConfig(models.Model):
    _inherit = "split.bigquery.config"

    def _split_fontes(self):
        fontes = super()._split_fontes()
        fontes["t_receitas_projetos"] = [
            (self.env["split.budget.parcela"].sudo(), []),
            (
                self.env["account.analytic.account"]
                .sudo()
                .with_context(active_test=False),
                [("split_natureza", "=", PROJETO)],
            ),
        ]
        return fontes

    def _tabelas(self):
        tabelas = super()._tabelas()
        esquema = [
            {"name": "budget", "type": "STRING"},
            {"name": "mes_entrada", "type": "DATE"},
            {"name": "valor_budget_reais", "type": "FLOAT64"},
            {"name": "valor_margem_producao", "type": "FLOAT64"},
            {"name": "invoice_cliente", "type": "STRING"},
            {"name": "parcela", "type": "STRING"},
            {"name": "situacao", "type": "STRING"},
            {"name": "valor_parcela_reais", "type": "FLOAT64"},
            {"name": "data", "type": "DATE"},
        ]
        linhas = []
        for p in self.env["split.budget.parcela"].sudo().search([]):
            conta = p.budget_id
            if not conta.active or conta.split_fora_site:
                continue
            if p.extra and not conta.split_tem_extras:
                continue
            for mes, valor, situacao, data in p._split_linhas_receita():
                linhas.append(
                    {
                        "budget": conta.name,
                        "mes_entrada": fields.Date.to_string(mes) if mes else None,
                        "valor_budget_reais": round(
                            valor * (conta.split_cp_pct or 0), 2
                        ),
                        "valor_margem_producao": round(
                            valor * (conta.split_mp_pct or 0), 2
                        ),
                        "invoice_cliente": p.invoice or "",
                        "parcela": ("extra " if p.extra else "") + p.rotulo,
                        "situacao": situacao,
                        "valor_parcela_reais": round(valor, 2),
                        "data": fields.Date.to_string(data) if data else None,
                    }
                )
        tabelas["t_receitas_projetos"] = (esquema, linhas)
        return tabelas
