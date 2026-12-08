# pylint: disable=consider-merging-classes-inherited
"""Projetos e Departamentos (contas analíticas da Split) — fase 1.

Os budgets continuam sendo contas analíticas do plano "Budgets". Este arquivo
acrescenta:

- Listas editáveis (Objeto, Perfil, Classificação, Unidade de negócio,
  Budget geral e Nome do departamento): modelo split.budget.opcao.
- Campos de PROJETO: partes do nome oficial, cliente, status, chances, moeda,
  valor (convertido pela PTAX de venda do BACEN mais recente), datas, perfil,
  margens e classificação.
- Campos de DEPARTAMENTO: nome do departamento + ano, responsável, orçamento
  fixo mês a mês e status automático pelo ano.
- Acessos um a um (split.budget.pessoa / split.budget.acesso): quem não é do
  financeiro só vê e edita os budgets que forem liberados para ela.

As colunas antigas da t_budgets (natureza, situacao, unid_negocio,
budget_geral, empresa, projeto, tipo) continuam existindo e são preenchidas a
partir dos campos novos, para o site não perceber diferença.
"""

import logging
import unicodedata

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

G_TODOS = "split_financeiro.group_split_budgets_todos"
G_INDIVIDUAL = "split_financeiro.group_split_budgets_individual"
# Valores dos projetos e orçamentos: só quem usa Projetos e Departamentos lê
# (os outros usuários internos continuam vendo o nome do budget, que o RH e as
# faturas usam, mas não os números).
GRUPOS_VALORES = f"{G_TODOS},{G_INDIVIDUAL}"

PROJETO = "PROJETO"
DEPARTAMENTO = "DEPARTAMENTO"

TIPOS_OPCAO = [
    ("objeto", "Objeto"),
    ("perfil", "Perfil"),
    ("classificacao", "Classificação"),
    ("unidade", "Unidade de negócio"),
    ("budget_geral", "Budget geral"),
    ("departamento", "Nome do departamento"),
    ("etapa", "Etapa do projeto"),
    ("caixa", "Caixa da parcela"),
]

STATUS = [
    ("SEM STATUS", "SEM STATUS"),
    ("ATIVO", "ATIVO"),
    ("ENCERRADO", "ENCERRADO"),
    ("NA FILA", "NA FILA"),
    ("RECUSADO", "RECUSADO"),
]

CHANCES = [
    ("0", "0%"),
    ("10", "10%"),
    ("50", "50%"),
    ("80", "80%"),
    ("99", "99%"),
    ("100", "100%"),
]
CHANCES_NA_PROJECAO = ("99", "100")

MOEDAS = [("USD", "USD"), ("CAD", "CAD"), ("EUR", "EUR")]

ANOS = [(str(a), str(a)) for a in range(2001, 2100)]

# Campos que só o financeiro (grupo "todos") muda.
CAMPOS_SO_FINANCEIRO = (
    "split_fora_site",
    "split_emails_acesso",
    "split_nome_livre",
    "split_natureza",
    "plan_id",
    "company_id",
    "split_acesso_ids",
)


def _sem_acento(texto):
    texto = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in texto if not unicodedata.combining(c))


def _chave(texto):
    """Comparação tolerante: sem acento, maiúsculo, espaços simples."""
    return " ".join(_sem_acento(texto).upper().split())


def _parte(texto):
    """Parte do nome oficial: sem espaços nas pontas, maiúscula."""
    return (texto or "").strip().upper()


# ----------------------------------------------------------------------
# Listas editáveis
# ----------------------------------------------------------------------
class SplitBudgetOpcao(models.Model):
    _name = "split.budget.opcao"
    _description = "Listas dos projetos e departamentos"
    _order = "tipo, sequence, name"

    tipo = fields.Selection(TIPOS_OPCAO, "Lista", required=True, index=True)
    name = fields.Char("Opção", required=True)
    sequence = fields.Integer("Ordem", default=10)
    active = fields.Boolean("Ativa", default=True)
    pct_custo = fields.Float(
        "% do custo de produção (referência)",
        digits=(5, 4),
        help="Só para Perfil: o % de custo de produção da aba PERFIS. Aparece ao lado "
        "do % calculado no projeto, como referência.",
    )

    _sql_constraints = [
        ("tipo_nome_uniq", "unique(tipo, name)", "Esta opção já existe nesta lista.")
    ]

    @api.constrains("pct_custo")
    def _check_pct(self):
        for opcao in self:
            if not 0 <= opcao.pct_custo <= 1:
                raise ValidationError(_("O % do custo de produção vai de 0% a 100%."))

    def write(self, vals):
        """Renomear uma opção atualiza o texto publicado nos budgets que a usam."""
        res = super().write(vals)
        if "name" in vals:
            budgets = (
                self.env["account.analytic.account"]
                .sudo()
                .with_context(active_test=False)
            )
            for opcao in self:
                campo = {
                    "unidade": "split_unidade_id",
                    "budget_geral": "split_budget_geral_id",
                    "classificacao": "split_classificacao_id",
                    "departamento": "split_depto_id",
                    "objeto": "split_objeto_id",
                }.get(opcao.tipo)
                if campo:
                    budgets.search([(campo, "=", opcao.id)])._split_sincronizar_textos()
        return res


class SplitBudgetOrcamento(models.Model):
    _name = "split.budget.orcamento"
    _description = "Orçamento fixo mensal do departamento"
    _order = "budget_id, mes"

    budget_id = fields.Many2one(
        "account.analytic.account",
        "Departamento",
        required=True,
        ondelete="cascade",
        index=True,
    )
    mes = fields.Date("Mês", required=True, help="Sempre o dia 1º do mês.")
    valor = fields.Float("Orçamento (R$)", digits=(16, 2))
    obs = fields.Char("Observação")

    _sql_constraints = [
        (
            "budget_mes_uniq",
            "unique(budget_id, mes)",
            "Este mês já está no orçamento do departamento.",
        )
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("mes"):
                vals["mes"] = fields.Date.to_date(vals["mes"]).replace(day=1)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get("mes"):
            vals["mes"] = fields.Date.to_date(vals["mes"]).replace(day=1)
        return super().write(vals)


# ----------------------------------------------------------------------
# Budgets
# ----------------------------------------------------------------------
class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    split_natureza = fields.Selection(
        [(PROJETO, "Projeto"), (DEPARTAMENTO, "Departamento")], "Natureza", index=True
    )

    # Comuns
    split_ano = fields.Selection(ANOS, "Ano")
    split_unidade_id = fields.Many2one(
        "split.budget.opcao",
        "Unidade de negócio",
        domain="[('tipo', '=', 'unidade')]",
        ondelete="restrict",
    )
    split_status = fields.Selection(STATUS, "Status", index=True)
    split_nome_livre = fields.Boolean(
        "Nome fora do padrão",
        help="Marcado: o nome não é montado pelas partes (budgets antigos cujo nome "
        "não "
        "segue a regra). Desmarque para o Odoo montar o nome oficial.",
    )
    split_nome_automatico = fields.Boolean(compute="_compute_nome_automatico")

    # Projeto: nome oficial
    split_cliente_aprova = fields.Char("Cliente que aprova")
    split_cliente_paga = fields.Char("Cliente que paga")
    split_sigla = fields.Char("Projeto (sigla)")
    split_objeto_id = fields.Many2one(
        "split.budget.opcao",
        "Objeto",
        domain="[('tipo', '=', 'objeto')]",
        ondelete="restrict",
    )
    split_numero_objeto = fields.Char("Número do objeto")

    # Projeto: dados gerais
    split_chances = fields.Selection(CHANCES, "Chances")
    split_na_projecao = fields.Boolean(
        "Entra na projeção de receita",
        compute="_compute_na_projecao",
        store=True,
        help="Só projetos com 99% ou 100% de chances entram na projeção.",
    )
    split_data_inicio = fields.Date("Data de início")
    split_data_fim = fields.Date("Data de fim")
    split_classificacao_id = fields.Many2one(
        "split.budget.opcao",
        "Classificação",
        domain="[('tipo', '=', 'classificacao')]",
        ondelete="restrict",
    )
    split_budget_geral_id = fields.Many2one(
        "split.budget.opcao",
        "Budget geral (lista)",
        domain="[('tipo', '=', 'budget_geral')]",
        ondelete="restrict",
    )

    # Projeto: valor
    split_moeda = fields.Selection(
        MOEDAS,
        "Moeda estrangeira",
        help="Em branco: o cliente paga em real e o valor em reais é digitado.",
    )
    split_valor_moeda = fields.Float(
        "Valor total na moeda", digits=(16, 2), groups=GRUPOS_VALORES
    )
    split_valor_reais = fields.Float(
        "Valor total em reais",
        digits=(16, 2),
        help="Com moeda estrangeira: valor na moeda × PTAX de venda do BACEN mais "
        "recente "
        "(atualiza sozinho todo dia). Sem moeda: digitado.",
        groups=GRUPOS_VALORES,
    )
    split_cambio_taxa = fields.Float(
        "PTAX usada", digits=(12, 4), readonly=True, groups=GRUPOS_VALORES
    )
    split_cambio_data = fields.Date("Data da PTAX", readonly=True)

    # Projeto: perfil e margens (guardadas como fração: 0,30 = 30%)
    split_perfil_id = fields.Many2one(
        "split.budget.opcao",
        "Perfil",
        domain="[('tipo', '=', 'perfil')]",
        ondelete="restrict",
    )
    split_perfil_pct = fields.Float(
        related="split_perfil_id.pct_custo", string="% do custo de produção do perfil"
    )
    split_mc_pct = fields.Float(
        "% Margem de contribuição", digits=(5, 4), groups=GRUPOS_VALORES
    )
    split_mp_pct = fields.Float(
        "% Margem de produção", digits=(5, 4), groups=GRUPOS_VALORES
    )
    split_cp_pct = fields.Float(
        "% Custo de produção",
        digits=(5, 4),
        compute="_compute_margens",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_mc_valor = fields.Float(
        "Margem de contribuição (R$)",
        digits=(16, 2),
        compute="_compute_margens",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_mp_valor = fields.Float(
        "Margem de produção (R$)",
        digits=(16, 2),
        compute="_compute_margens",
        store=True,
        groups=GRUPOS_VALORES,
    )
    split_cp_valor = fields.Float(
        "Custo de produção = valor total do budget (R$)",
        digits=(16, 2),
        compute="_compute_margens",
        store=True,
        help="Valor total em reais × % do custo de produção. "
        "É o valor total do budget.",
        groups=GRUPOS_VALORES,
    )
    split_perfil_aviso = fields.Char(
        compute="_compute_perfil_aviso", groups=GRUPOS_VALORES
    )

    # Departamento
    split_depto_id = fields.Many2one(
        "split.budget.opcao",
        "Nome do departamento",
        domain="[('tipo', '=', 'departamento')]",
        ondelete="restrict",
    )
    split_responsavel_id = fields.Many2one(
        "res.partner",
        "Responsável atual",
        domain="[('split_cadastro_financeiro', '=', True), "
        "('split_tipo_contato', 'in', ('colaborador', 'socio'))]",
    )
    split_orcamento_ids = fields.One2many(
        "split.budget.orcamento",
        "budget_id",
        "Orçamento fixo por mês",
        groups=GRUPOS_VALORES,
    )
    split_orcamento_total = fields.Float(
        "Orçamento fixo do ano (R$)",
        digits=(16, 2),
        compute="_compute_orcamento_total",
        store=True,
        groups=GRUPOS_VALORES,
    )

    # Textos da planilha RECEITAS (para o de-para de clientes e responsáveis)
    split_cliente_planilha = fields.Char("Cliente na planilha RECEITAS", readonly=True)
    split_responsavel_planilha = fields.Char(
        "Responsável na planilha RECEITAS", readonly=True
    )

    # Acessos (um a um)
    split_acesso_ids = fields.One2many(
        "split.budget.acesso", "budget_id", "Pessoas com acesso", groups=GRUPOS_VALORES
    )

    # ------------------------------------------------------------------
    # Cálculos
    # ------------------------------------------------------------------
    @api.depends("split_chances")
    def _compute_na_projecao(self):
        for conta in self:
            conta.split_na_projecao = conta.split_chances in CHANCES_NA_PROJECAO

    @api.depends("split_mc_pct", "split_mp_pct", "split_valor_reais")
    def _compute_margens(self):
        for conta in self:
            cp = round(1 - (conta.split_mc_pct or 0) - (conta.split_mp_pct or 0), 6)
            total = conta.split_valor_reais or 0
            conta.split_cp_pct = cp
            conta.split_mc_valor = round(total * (conta.split_mc_pct or 0), 2)
            conta.split_mp_valor = round(total * (conta.split_mp_pct or 0), 2)
            conta.split_cp_valor = round(total * cp, 2)

    @api.depends(
        "split_cp_pct", "split_mc_pct", "split_mp_pct", "split_perfil_id.pct_custo"
    )
    def _compute_perfil_aviso(self):
        for conta in self:
            cp = conta.split_cp_pct
            aviso = False
            margens = (conta.split_mc_pct or 0) + (conta.split_mp_pct or 0)
            if (
                conta.split_perfil_id
                and margens
                and abs(cp - conta.split_perfil_id.pct_custo) > 0.00005
            ):
                aviso = _(
                    "O perfil %(perfil)s sugere %(ref)s de custo de produção; o "
                    "projeto está "
                    "com %(cp)s.",
                    perfil=conta.split_perfil_id.name,
                    ref=f"{conta.split_perfil_id.pct_custo * 100:.1f}%".replace(
                        ".", ","
                    ),
                    cp=f"{cp * 100:.1f}%".replace(".", ","),
                )
            conta.split_perfil_aviso = aviso

    @api.depends("split_orcamento_ids.valor")
    def _compute_orcamento_total(self):
        for conta in self:
            conta.split_orcamento_total = sum(conta.split_orcamento_ids.mapped("valor"))

    @api.depends(
        "split_natureza",
        "split_nome_livre",
        "split_ano",
        "split_cliente_aprova",
        "split_cliente_paga",
        "split_sigla",
        "split_objeto_id",
        "split_depto_id",
    )
    def _compute_nome_automatico(self):
        for conta in self:
            conta.split_nome_automatico = bool(
                conta._split_nome_gerado(conta._split_valores_atuais())
            )

    # ------------------------------------------------------------------
    # Nome oficial
    # ------------------------------------------------------------------
    def _split_valores_atuais(self):
        self.ensure_one()
        return {
            "split_natureza": self.split_natureza,
            "split_nome_livre": self.split_nome_livre,
            "split_ano": self.split_ano,
            "split_cliente_aprova": self.split_cliente_aprova,
            "split_cliente_paga": self.split_cliente_paga,
            "split_sigla": self.split_sigla,
            "split_objeto_id": self.split_objeto_id.id,
            "split_numero_objeto": self.split_numero_objeto,
            "split_depto_id": self.split_depto_id.id,
        }

    @api.model
    def _split_nome_gerado(self, valores):
        """Nome oficial pelas partes, ou False se faltar alguma parte.

        Projeto: AA-APROVA_PAGA-SIGLA-OBJETONÚMERO; se quem aprova é quem paga,
        AA-PAGA-SIGLA-OBJETONÚMERO (o número entra nos dois casos).
        Departamento: AA-NOME (ex.: 26-ADM)."""
        if valores.get("split_nome_livre"):
            return False
        ano = valores.get("split_ano")
        if not ano:
            return False
        aa = str(ano)[-2:]
        Opcao = self.env["split.budget.opcao"].sudo()
        if valores.get("split_natureza") == DEPARTAMENTO:
            depto = Opcao.browse(valores.get("split_depto_id") or [])
            return f"{aa}-{_parte(depto.name)}" if depto else False
        if valores.get("split_natureza") != PROJETO:
            return False
        aprova = _parte(valores.get("split_cliente_aprova"))
        paga = _parte(valores.get("split_cliente_paga"))
        sigla = _parte(valores.get("split_sigla"))
        objeto = Opcao.browse(valores.get("split_objeto_id") or [])
        if not (aprova and paga and sigla and objeto):
            return False
        numero = _parte(valores.get("split_numero_objeto"))
        clientes = paga if aprova == paga else f"{aprova}_{paga}"
        return f"{aa}-{clientes}-{sigla}-{_parte(objeto.name)}{numero}"

    @api.onchange(
        "split_natureza",
        "split_nome_livre",
        "split_ano",
        "split_cliente_aprova",
        "split_cliente_paga",
        "split_sigla",
        "split_objeto_id",
        "split_numero_objeto",
        "split_depto_id",
    )
    def _onchange_split_nome(self):
        for conta in self:
            nome = conta._split_nome_gerado(conta._split_valores_atuais())
            if nome:
                conta.name = nome

    @api.onchange("split_moeda", "split_valor_moeda")
    def _onchange_split_valor(self):
        for conta in self:
            if conta.split_moeda:
                taxa, data = conta._split_ptax(conta.split_moeda)
                conta.split_cambio_taxa = taxa
                conta.split_cambio_data = data
                conta.split_valor_reais = round(
                    (conta.split_valor_moeda or 0) * taxa, 2
                )
            else:
                conta.split_valor_moeda = 0
                conta.split_cambio_taxa = 0
                conta.split_cambio_data = False

    @api.onchange("split_ano", "split_natureza")
    def _onchange_split_status_depto(self):
        for conta in self:
            if conta.split_natureza == PROJETO and not conta.split_status:
                conta.split_status = "SEM STATUS"
            if conta.split_natureza == PROJETO and not conta.split_chances:
                conta.split_chances = "0"
            if conta.split_natureza == DEPARTAMENTO and conta.split_ano:
                conta.split_status = conta._split_status_do_ano(conta.split_ano)

    @api.model
    def _split_ptax(self, moeda):
        """PTAX de venda mais recente da moeda (a de hoje ou do último dia útil)."""
        hoje = fields.Date.context_today(self)
        cot = (
            self.env["split.cambio.bacen"]
            .sudo()
            .search(
                [("moeda", "=", moeda), ("data", "<=", hoje), ("venda", ">", 0)],
                order="data desc",
                limit=1,
            )
        )
        return (cot.venda, cot.data) if cot else (0.0, False)

    @api.model
    def _split_status_do_ano(self, ano):
        atual = fields.Date.context_today(self).year
        return "ENCERRADO" if int(ano) < atual else "ATIVO"

    # ------------------------------------------------------------------
    # Validações
    # ------------------------------------------------------------------
    @api.constrains("split_mc_pct", "split_mp_pct")
    def _check_split_margens(self):
        for conta in self:
            for campo in ("split_mc_pct", "split_mp_pct"):
                if not 0 <= (conta[campo] or 0) <= 1:
                    raise ValidationError(_("As margens vão de 0% a 100%."))
            if (conta.split_mc_pct or 0) + (conta.split_mp_pct or 0) > 1.000001:
                raise ValidationError(
                    _(
                        "%s: margem de contribuição + margem de produção passam de "
                        "100%%.",
                        conta.name,
                    )
                )

    @api.constrains("split_data_inicio", "split_data_fim")
    def _check_split_datas(self):
        for conta in self:
            if (
                conta.split_data_inicio
                and conta.split_data_fim
                and conta.split_data_fim < conta.split_data_inicio
            ):
                raise ValidationError(
                    _("%s: a data de fim é antes da data de início.", conta.name)
                )

    @api.constrains("split_moeda", "split_valor_moeda")
    def _check_split_moeda(self):
        for conta in self:
            if conta.split_valor_moeda and not conta.split_moeda:
                raise ValidationError(
                    _("%s: escolha a moeda do valor estrangeiro.", conta.name)
                )

    @api.constrains("name", "split_natureza", "plan_id")
    def _check_split_nome_unico(self):
        """Dois budgets não podem ter o mesmo nome (o site e
        os lançamentos usam o nome).
        """
        for conta in self.filtered(
            lambda c: c.split_natureza in (PROJETO, DEPARTAMENTO)
        ):
            outro = (
                self.sudo()
                .with_context(active_test=False)
                .search(
                    [
                        ("id", "!=", conta.id),
                        ("name", "=ilike", (conta.name or "").strip()),
                        ("plan_id", "=", conta.plan_id.id),
                    ],
                    limit=1,
                )
            )
            if outro:
                raise ValidationError(
                    _(
                        'Já existe um budget chamado "%s". Mude alguma parte do nome '
                        "(por exemplo, o número do objeto).",
                        outro.name,
                    )
                )

    @api.constrains("split_natureza", "split_ano", "split_depto_id")
    def _check_split_depto_unico(self):
        for conta in self.filtered(
            lambda c: c.split_natureza == DEPARTAMENTO
            and c.split_ano
            and c.split_depto_id
        ):
            outro = (
                self.sudo()
                .with_context(active_test=False)
                .search(
                    [
                        ("id", "!=", conta.id),
                        ("split_natureza", "=", DEPARTAMENTO),
                        ("split_ano", "=", conta.split_ano),
                        ("split_depto_id", "=", conta.split_depto_id.id),
                    ],
                    limit=1,
                )
            )
            if outro:
                raise ValidationError(_("Já existe o departamento %s.", outro.name))

    # ------------------------------------------------------------------
    # Criar e gravar
    # ------------------------------------------------------------------
    @api.model
    def _split_plano_budgets(self):
        return (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "=ilike", "Budgets")], limit=1)
        )

    def _split_eh_financeiro(self):
        return self.env.su or self.env.user.has_group(G_TODOS)

    def _split_eh_individual(self):
        return not self._split_eh_financeiro() and self.env.user.has_group(G_INDIVIDUAL)

    @api.model
    def _split_completar_vals(self, vals, conta=None):
        """Monta o nome oficial, o valor em reais e o status a partir das partes."""
        for campo in (
            "split_cliente_aprova",
            "split_cliente_paga",
            "split_sigla",
            "split_numero_objeto",
        ):
            if vals.get(campo):
                vals[campo] = _parte(vals[campo])
        atuais = conta._split_valores_atuais() if conta else {}
        juntos = dict(
            atuais,
            **{
                k: v
                for k, v in vals.items()
                if k
                in (
                    "split_natureza",
                    "split_nome_livre",
                    "split_ano",
                    "split_cliente_aprova",
                    "split_cliente_paga",
                    "split_sigla",
                    "split_objeto_id",
                    "split_numero_objeto",
                    "split_depto_id",
                )
            },
        )
        nome = self._split_nome_gerado(juntos)
        if nome:
            vals["name"] = nome
        natureza = juntos.get("split_natureza")
        ano = juntos.get("split_ano")
        if (
            natureza == DEPARTAMENTO
            and ano
            and ("split_ano" in vals or "split_natureza" in vals or not conta)
        ):
            vals["split_status"] = self._split_status_do_ano(ano)
        # valor em reais
        moeda = (
            vals["split_moeda"]
            if "split_moeda" in vals
            else (conta.split_moeda if conta else False)
        )
        if "split_moeda" in vals or "split_valor_moeda" in vals:
            if moeda:
                valor = (
                    vals["split_valor_moeda"]
                    if "split_valor_moeda" in vals
                    else conta.split_valor_moeda
                )
                taxa, data = self._split_ptax(moeda)
                vals.update(
                    {
                        "split_cambio_taxa": taxa,
                        "split_cambio_data": data,
                        "split_valor_reais": round((valor or 0) * taxa, 2),
                    }
                )
            else:
                vals.update(
                    {
                        "split_valor_moeda": 0,
                        "split_cambio_taxa": 0,
                        "split_cambio_data": False,
                    }
                )
        elif moeda and "split_valor_reais" in vals and conta:
            vals.pop("split_valor_reais")  # com moeda, o valor em reais não é digitado
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        individual = self._split_eh_individual()
        pessoa = (
            self.env["split.budget.pessoa"]
            .sudo()
            .search([("user_id", "=", self.env.uid)], limit=1)
            if individual
            else None
        )
        plano = None
        for vals in vals_list:
            natureza = vals.get("split_natureza")
            if individual:
                if natureza == PROJETO and not (pessoa and pessoa.criar_projetos):
                    raise AccessError(_("Você não tem permissão para criar projetos."))
                if natureza == DEPARTAMENTO and not (
                    pessoa and pessoa.criar_departamentos
                ):
                    raise AccessError(
                        _("Você não tem permissão para criar departamentos.")
                    )
                if natureza not in (PROJETO, DEPARTAMENTO):
                    raise AccessError(
                        _("Escolha se o budget é um projeto ou um departamento.")
                    )
                proibidos = [
                    c
                    for c in CAMPOS_SO_FINANCEIRO
                    if c in vals
                    and c not in ("split_natureza", "plan_id", "company_id")
                ]
                if proibidos:
                    raise AccessError(
                        _(
                            "Só o financeiro preenche: %s.",
                            ", ".join(self._fields[c].string for c in proibidos),
                        )
                    )
            if natureza in (PROJETO, DEPARTAMENTO) and not vals.get("plan_id"):
                plano = plano or self._split_plano_budgets()
                if plano:
                    vals["plan_id"] = plano.id
            if natureza in (PROJETO, DEPARTAMENTO):
                vals.setdefault("company_id", False)
                if natureza == PROJETO:
                    vals.setdefault("split_status", "SEM STATUS")
                    vals.setdefault("split_chances", "0")
            self._split_completar_vals(vals)
        contas = super().create(vals_list)
        contas._split_sincronizar_textos()
        if individual:
            Acesso = self.env["split.budget.acesso"].sudo()
            for conta in contas:
                Acesso.create(
                    {"pessoa_id": pessoa.id, "budget_id": conta.id, "editar": True}
                )
            self.env.registry.clear_cache()
        return contas

    def write(self, vals):
        if self._split_eh_individual():
            proibidos = [c for c in CAMPOS_SO_FINANCEIRO if c in vals]
            if proibidos:
                raise AccessError(
                    _(
                        "Só o financeiro muda: %s.",
                        ", ".join(self._fields[c].string for c in proibidos),
                    )
                )
        campos_nome = {
            "split_natureza",
            "split_nome_livre",
            "split_ano",
            "split_cliente_aprova",
            "split_cliente_paga",
            "split_sigla",
            "split_objeto_id",
            "split_numero_objeto",
            "split_depto_id",
            "split_moeda",
            "split_valor_moeda",
            "split_valor_reais",
        }
        if self.env.context.get("split_sem_calculo") or not (campos_nome & set(vals)):
            res = super().write(vals)
        else:
            res = True
            for conta in self:
                vals_conta = self._split_completar_vals(dict(vals), conta)
                res = super(AccountAnalyticAccount, conta).write(vals_conta) and res
        textos = {
            "split_unidade_id",
            "split_budget_geral_id",
            "split_classificacao_id",
            "split_status",
            "split_depto_id",
            "split_natureza",
            "partner_id",
            "name",
        }
        if textos & set(vals) and not self.env.context.get("split_sem_calculo"):
            self._split_sincronizar_textos()
        return res

    def _split_sincronizar_textos(self):
        """Preenche as colunas antigas da t_budgets a partir dos campos novos."""
        for conta in self.sudo():
            novos = {}
            if conta.split_unidade_id:
                novos["split_unid_negocio"] = conta.split_unidade_id.name
            if conta.split_status:
                novos["split_situacao"] = conta.split_status
            if conta.split_natureza == DEPARTAMENTO and conta.split_depto_id:
                novos["split_budget_geral"] = conta.split_depto_id.name
            elif conta.split_budget_geral_id:
                novos["split_budget_geral"] = conta.split_budget_geral_id.name
            if conta.split_classificacao_id:
                novos["split_tipo"] = conta.split_classificacao_id.name
            if conta.split_natureza == PROJETO and conta.partner_id:
                novos["split_empresa"] = conta.partner_id.name
            novos = {k: v for k, v in novos.items() if conta[k] != v}
            if novos:
                conta.with_context(split_sem_calculo=True).write(novos)

    # ------------------------------------------------------------------
    # Rotinas
    # ------------------------------------------------------------------
    @api.model
    def _split_atualizar_valores(self):
        """Valor em reais dos projetos em moeda estrangeira pela PTAX mais recente
        e status dos departamentos pelo ano. Roda depois da busca da PTAX."""
        contas = self.sudo().with_context(active_test=False)
        for moeda, _rotulo in MOEDAS:
            taxa, data = self._split_ptax(moeda)
            if not taxa:
                continue
            for conta in contas.search([("split_moeda", "=", moeda)]):
                novo = round((conta.split_valor_moeda or 0) * taxa, 2)
                if conta.split_valor_reais != novo or conta.split_cambio_data != data:
                    conta.with_context(split_sem_calculo=True).write(
                        {
                            "split_valor_reais": novo,
                            "split_cambio_taxa": taxa,
                            "split_cambio_data": data,
                        }
                    )
        for conta in contas.search(
            [("split_natureza", "=", DEPARTAMENTO), ("split_ano", "!=", False)]
        ):
            status = self._split_status_do_ano(conta.split_ano)
            if conta.split_status != status:
                conta.with_context(split_sem_calculo=True).write(
                    {"split_status": status}
                )
                conta._split_sincronizar_textos()
        return True

    @api.model
    def _split_criar_deptos_proximo_ano(self):
        """Copia os departamentos do ano corrente para o ano seguinte (ex.: 26-ADM ->
        27-ADM), com a mesma unidade, responsável e planilha em branco."""
        if not self._split_eh_financeiro() and not self.env[
            "split.budget.pessoa"
        ].sudo().search(
            [("user_id", "=", self.env.uid), ("criar_departamentos", "=", True)]
        ):
            raise AccessError(_("Você não tem permissão para criar departamentos."))
        atual = fields.Date.context_today(self).year
        proximo = str(atual + 1)
        contas = self.with_context(active_test=False)
        criados = []
        for dep in contas.sudo().search(
            [
                ("split_natureza", "=", DEPARTAMENTO),
                ("split_ano", "=", str(atual)),
                ("split_depto_id", "!=", False),
            ]
        ):
            if contas.sudo().search_count(
                [
                    ("split_natureza", "=", DEPARTAMENTO),
                    ("split_ano", "=", proximo),
                    ("split_depto_id", "=", dep.split_depto_id.id),
                ]
            ):
                continue
            novo = contas.create(
                {
                    "split_natureza": DEPARTAMENTO,
                    "split_ano": proximo,
                    "split_depto_id": dep.split_depto_id.id,
                    "split_unidade_id": dep.split_unidade_id.id,
                    "split_responsavel_id": dep.split_responsavel_id.id,
                    "split_emails_acesso": dep.split_emails_acesso
                    if self._split_eh_financeiro()
                    else False,
                }
            )
            criados.append(novo.name)
        mensagem = (
            _("Criados: %s.", ", ".join(criados))
            if criados
            else _("Nenhum departamento novo: os de %s já existem.", proximo)
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Departamentos de %s", proximo),
                "message": mensagem,
                "type": "success" if criados else "info",
                "sticky": bool(criados),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_split_criar_deptos_proximo_ano(self):
        return self._split_criar_deptos_proximo_ano()

    def action_split_preencher_meses(self):
        """Cria as 12 linhas do orçamento (com zero) dos meses que faltam."""
        for conta in self:
            if conta.split_natureza != DEPARTAMENTO or not conta.split_ano:
                raise UserError(_("Escolha o ano do departamento primeiro."))
            existentes = set(conta.split_orcamento_ids.mapped("mes"))
            novos = []
            for mes in range(1, 13):
                dia = fields.Date.to_date(f"{conta.split_ano}-{mes:02d}-01")
                if dia not in existentes:
                    novos.append((0, 0, {"mes": dia, "valor": 0}))
            if novos:
                conta.write({"split_orcamento_ids": novos})
        return True


class SplitCambioBacen(models.Model):
    _inherit = "split.cambio.bacen"

    @api.model
    def _cron_atualizar(self):
        res = super()._cron_atualizar()
        self.env["account.analytic.account"]._split_atualizar_valores()
        return res

    def action_atualizar_agora(self):
        res = super().action_atualizar_agora()
        self.env["account.analytic.account"]._split_atualizar_valores()
        return res


# ----------------------------------------------------------------------
# Acessos um a um
# ----------------------------------------------------------------------
VER_TODOS = [
    ("escolhidos", "Só os escolhidos abaixo"),
    ("todos_ver", "Todos: só ver"),
    ("todos_editar", "Todos: ver e editar"),
]


class SplitBudgetPessoa(models.Model):
    _name = "split.budget.pessoa"
    _description = "Acesso de uma pessoa aos projetos e departamentos"
    _order = "name"

    user_id = fields.Many2one(
        "res.users",
        "Pessoa",
        required=True,
        ondelete="cascade",
        index=True,
        domain="[('share', '=', False)]",
    )
    name = fields.Char(related="user_id.name", store=True, string="Nome")
    login = fields.Char(related="user_id.login", string="E-mail")
    projetos = fields.Selection(VER_TODOS, required=True, default="escolhidos")
    departamentos = fields.Selection(VER_TODOS, required=True, default="escolhidos")
    criar_projetos = fields.Boolean("Pode criar projetos")
    criar_departamentos = fields.Boolean("Pode criar departamentos")
    linha_ids = fields.One2many(
        "split.budget.acesso", "pessoa_id", "Budgets liberados um a um"
    )
    aviso = fields.Char(compute="_compute_aviso")

    _sql_constraints = [
        ("user_uniq", "unique(user_id)", "Esta pessoa já está na lista.")
    ]

    @api.depends("user_id")
    def _compute_aviso(self):
        for pessoa in self:
            user = pessoa.user_id.sudo()
            if not user:
                pessoa.aviso = False
            elif user.has_group(G_TODOS):
                pessoa.aviso = _(
                    "Esta pessoa é do financeiro (administração geral) e já vê e edita "
                    "todos os budgets. O que estiver aqui não muda nada para ela."
                )
            elif user.has_group("account.group_account_invoice"):
                pessoa.aviso = _(
                    "Esta pessoa usa o Faturamento: nas faturas e contas ela também só "
                    "verá os budgets liberados aqui."
                )
            else:
                pessoa.aviso = False

    def _split_conferir_quem_mexe(self):
        if not (self.env.su or self.env.user.has_group(G_TODOS)):
            raise AccessError(
                _("Só o financeiro dá acesso aos projetos e departamentos.")
            )

    @api.model_create_multi
    def create(self, vals_list):
        self._split_conferir_quem_mexe()
        pessoas = super().create(vals_list)
        pessoas._split_aplicar()
        return pessoas

    def write(self, vals):
        self._split_conferir_quem_mexe()
        antigos = self.user_id
        res = super().write(vals)
        (antigos - self.user_id)._split_budget_aplicar()
        self._split_aplicar()
        return res

    def unlink(self):
        self._split_conferir_quem_mexe()
        users = self.user_id
        res = super().unlink()
        users._split_budget_aplicar()
        return res

    def _split_aplicar(self):
        self.user_id._split_budget_aplicar()


class SplitBudgetAcesso(models.Model):
    _name = "split.budget.acesso"
    _description = "Budget liberado para uma pessoa"
    _order = "pessoa_id, budget_id"

    pessoa_id = fields.Many2one(
        "split.budget.pessoa", "Pessoa", required=True, ondelete="cascade", index=True
    )
    user_id = fields.Many2one(
        related="pessoa_id.user_id", store=True, index=True, string="Usuário"
    )
    budget_id = fields.Many2one(
        "account.analytic.account",
        "Budget",
        required=True,
        ondelete="cascade",
        index=True,
        domain="[('split_natureza', 'in', ('PROJETO', 'DEPARTAMENTO'))]",
    )
    natureza = fields.Selection(related="budget_id.split_natureza", string="Natureza")
    editar = fields.Boolean("Pode editar")

    _sql_constraints = [
        (
            "pessoa_budget_uniq",
            "unique(pessoa_id, budget_id)",
            "Este budget já está liberado para esta pessoa.",
        )
    ]

    def _split_conferir_quem_mexe(self):
        if not (self.env.su or self.env.user.has_group(G_TODOS)):
            raise AccessError(
                _("Só o financeiro dá acesso aos projetos e departamentos.")
            )

    @api.model_create_multi
    def create(self, vals_list):
        self._split_conferir_quem_mexe()
        linhas = super().create(vals_list)
        self.env.registry.clear_cache()
        return linhas

    def write(self, vals):
        self._split_conferir_quem_mexe()
        res = super().write(vals)
        self.env.registry.clear_cache()
        return res

    def unlink(self):
        self._split_conferir_quem_mexe()
        res = super().unlink()
        self.env.registry.clear_cache()
        return res


class ResUsers(models.Model):
    _inherit = "res.users"

    # Lidos pelas regras de acesso dos budgets (texto com as naturezas liberadas).
    split_bud_ver = fields.Char(readonly=True, copy=False)
    split_bud_editar = fields.Char(readonly=True, copy=False)

    def _split_budget_aplicar(self):
        """Grupo de acesso individual e naturezas liberadas, a partir da lista."""
        grupo = self.env.ref(G_INDIVIDUAL)
        Pessoa = self.env["split.budget.pessoa"].sudo()
        for user in self.sudo():
            pessoa = Pessoa.search([("user_id", "=", user.id)], limit=1)
            ver, editar = [], []
            if pessoa:
                for natureza, escolha in (
                    (PROJETO, pessoa.projetos),
                    (DEPARTAMENTO, pessoa.departamentos),
                ):
                    if escolha in ("todos_ver", "todos_editar"):
                        ver.append(natureza)
                    if escolha == "todos_editar":
                        editar.append(natureza)
            vals = {
                "split_bud_ver": ",".join(ver) or False,
                "split_bud_editar": ",".join(editar) or False,
            }
            if pessoa and grupo not in user.groups_id:
                vals["groups_id"] = [(4, grupo.id)]
            elif not pessoa and grupo in user.groups_id:
                vals["groups_id"] = [(3, grupo.id)]
            user.with_context(split_painel=True).write(vals)
        self.env.registry.clear_cache()


class ResCompany(models.Model):
    _inherit = "res.company"

    split_inscricao_municipal = fields.Char("Inscrição municipal")
