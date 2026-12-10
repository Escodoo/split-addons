# pylint: disable=consider-merging-classes-inherited
"""Despesas do site SplitCoin dentro do Odoo (fase 2b).

Caminho de ida (site -> Odoo), a cada minuto:
  - o Odoo lê no Supabase as despesas novas ou alteradas e mantém uma
    "caixa de entrada" (split.despesa.site), uma linha por mês de despesa;
  - o financeiro escolhe, em lote, a conta bancária (que define a empresa)
    e a categoria, e gera as contas a pagar em rascunho.

Caminho de volta (Odoo -> site):
  - a situação de cada conta (rascunho, em aberto, baixado parcial,
    baixado) e a categoria vão para o Supabase; baixa parcial ou total
    liga o cadeado no site;
  - justificativa, contrato e serviço vêm do site e não mudam no Odoo.

Conta já lançada nunca é alterada pelo site: só recebe um aviso.
"""

import logging
import re
from datetime import date, datetime, timedelta

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .account_move import contrato_do_site, sem_acento

_logger = logging.getLogger(__name__)

MESES = [
    "jan",
    "fev",
    "mar",
    "abr",
    "mai",
    "jun",
    "jul",
    "ago",
    "set",
    "out",
    "nov",
    "dez",
]
RE_MES = re.compile(r"^(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)\.(\d{4})$")
TIPOS_SEM_CATEGORIA = (
    "asset_receivable",
    "liability_payable",
    "asset_cash",
    "liability_credit_card",
    "off_balance",
)
CAMPOS_SITE = (
    "id_despesa,id_linha,budget,mes,valor,valor_produtor,tipo_selecao,key_cadastro,"
    "nome_completo,servico,id_servico,contrato,justificativa,id_justificativa,data_atualizacao,origem,"
    "data_vencimento,pendente,infos_incentivados"
)
# Contratos de cor vencem no dia 10 do mês do valor (o site já manda a data;
# isto só cobre células antigas, de antes do vencimento existir no site).
CORES_FOLHA = {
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
CONTRATOS_DIA_10 = {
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


def brl_texto(v):
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def texto_vencimentos(env, id_despesa, ajuste=None):
    """'10/01/2026 (R$ 111,00) | 15/01/2026 (R$ 250,00)': todas as contas
    do Odoo que estão naquela célula do site, com o vencimento de cada uma.
    ajuste = {id do envio: valor} para usar um valor que ainda vai ser gravado."""
    ajuste = ajuste or {}
    itens = []
    caixa = (
        env["split.despesa.site"]
        .sudo()
        .search([("id_despesa", "=", id_despesa)], limit=1)
    )
    if (
        caixa.move_id
        and caixa.move_id.state != "cancel"
        and caixa.move_id.invoice_date_due
    ):
        itens.append((caixa.move_id.invoice_date_due, caixa.valor_site))
    for envio in (
        env["split.envio.site"].sudo().search([("id_despesa", "=", id_despesa)])
    ):
        valor = ajuste.get(envio.id, envio.valor_enviado)
        move = envio.move_line_id.move_id
        if valor > 0.005 and move.invoice_date_due:
            itens.append((move.invoice_date_due, valor))
    itens.sort(key=lambda i: i[0])
    return " | ".join(f"{d.strftime('%d/%m/%Y')} ({brl_texto(v)})" for d, v in itens)


# A caixa olha só a parte do produtor: o que o Odoo somou à célula não entra.
# Contrato splitcoin não vem para o Odoo.
FILTROS_SITE = {
    "mes": "neq.",
    "valor_produtor": "gt.0",
    "tipo_selecao": "neq.departamento",
    "or": "(contrato.is.null,contrato.neq.splitcoin)",
}
SITUACAO_NO_SITE = {
    "sem_conta": None,
    "rascunho": "rascunho",
    "aberto": "em aberto",
    "parcial": "baixado parcial",
    "pago": "baixado",
}


def data_do_mes(rotulo):
    m = RE_MES.match((rotulo or "").strip().lower())
    return date(int(m.group(2)), MESES.index(m.group(1)) + 1, 1) if m else False


def para_int(valor):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return 0


# =====================================================================
# Conversa com o Supabase (API REST, com a chave do projeto)
# =====================================================================
class SupabaseCliente:
    def __init__(self, url, chave):
        self.base = url.rstrip("/") + "/rest/v1"
        self.cab = {
            "apikey": chave,
            "Authorization": f"Bearer {chave}",
            "Content-Type": "application/json",
        }

    def ler(self, tabela, colunas, filtros=None):
        linhas, inicio, passo = [], 0, 1000
        while True:
            parametros = {"select": colunas, "order": "id_despesa", **(filtros or {})}
            cab = dict(self.cab, Range=f"{inicio}-{inicio + passo - 1}")
            r = requests.get(
                f"{self.base}/{tabela}", params=parametros, headers=cab, timeout=60
            )
            if r.status_code >= 400:
                raise UserError(f"Supabase: {r.text[:300]}")
            lote = r.json()
            linhas += lote
            if len(lote) < passo:
                return linhas
            inicio += passo

    def inserir(self, tabela, linhas):
        cab = dict(self.cab, Prefer="return=minimal")
        r = requests.post(f"{self.base}/{tabela}", json=linhas, headers=cab, timeout=60)
        if r.status_code >= 400:
            raise UserError(f"Supabase: {r.text[:300]}")

    def apagar(self, tabela, filtros):
        cab = dict(self.cab, Prefer="return=minimal")
        r = requests.delete(
            f"{self.base}/{tabela}", params=filtros, headers=cab, timeout=60
        )
        if r.status_code >= 400:
            raise UserError(f"Supabase: {r.text[:300]}")

    def alterar(self, tabela, filtros, valores):
        cab = dict(self.cab, Prefer="return=minimal")
        r = requests.patch(
            f"{self.base}/{tabela}",
            params=filtros,
            json=valores,
            headers=cab,
            timeout=60,
        )
        if r.status_code >= 400:
            raise UserError(f"Supabase: {r.text[:300]}")


# =====================================================================
# Caixa de entrada
# =====================================================================
class SplitDespesaSite(models.Model):
    _name = "split.despesa.site"
    _description = "Despesa do site"
    _inherit = ["mail.thread"]
    _order = "data_mes desc, budget, nome_site, id"
    _rec_name = "descricao"

    # --- vindo do site (somente leitura) ------------------------------
    id_despesa = fields.Char(
        "Id da despesa", required=True, index=True, readonly=True, copy=False
    )
    id_linha = fields.Char("Id da linha", index=True, readonly=True)
    budget = fields.Char(readonly=True, index=True)
    budget_id = fields.Many2one(
        "account.analytic.account", "Budget no Odoo", readonly=True
    )
    mes = fields.Char("Mês", readonly=True)
    data_mes = fields.Date("Competência", readonly=True, index=True)
    valor_site = fields.Float("Valor no site (BRL)", digits=(16, 2), readonly=True)
    partner_id = fields.Many2one("res.partner", "Cadastro", readonly=True, index=True)
    nome_site = fields.Char("Nome no site", readonly=True)
    servico = fields.Char("Serviço", readonly=True)
    vinculado_odoo = fields.Boolean(
        "Vinculada a pagamento do Odoo",
        readonly=True,
        copy=False,
        help="No site, esta célula foi ligada a um pagamento lançado direto no Odoo "
        "(aba ODOO). Não gera conta a pagar: seria pagar duas vezes.",
    )
    servico_ids = fields.Many2many(
        "split.funcao.tributacao",
        "split_despesa_servico_rel",
        "despesa_id",
        "servico_id",
        string="Serviços (Odoo)",
        readonly=True,
        help="Os serviços do site encontrados na lista Split → Serviços.",
    )
    contrato = fields.Char(readonly=True)
    data_vencimento = fields.Date(
        "Vencimento no site",
        readonly=True,
        help="Escolhido pelo produtor no site (contrato de cor: dia 10).",
    )
    data_site = fields.Char("Alterada no site em", readonly=True)
    removida_no_site = fields.Boolean("Removida no site", readonly=True, tracking=True)
    infos_incentivados = fields.Char(
        "Extra para NF",
        readonly=True,
        help="Texto extra que vai no fim da descrição da nota (antes: Infos "
        "incentivados).",
    )
    na_folha = fields.Boolean(
        "Na Equipe Folha",
        readonly=True,
        copy=False,
        help="Contrato de cor: a despesa foi para a Equipe Folha.",
    )
    pendente = fields.Boolean(
        "Linha incompleta no site",
        readonly=True,
        help="Falta nome, serviço, justificativa ou contrato na linha do site "
        '(contrato "não informado" conta como faltando, e o serviço precisa '
        "estar na lista Split → Serviços). Não gera conta a pagar até ser completada.",
    )
    congelada = fields.Boolean(
        "Já paga (congelada)",
        readonly=True,
        copy=False,
        help="A conta já teve pagamento (parcial ou total). A partir daí, nada que "
        "o site mude altera esta conta, nem se ela voltar para provisório.",
    )
    descricao = fields.Char("Descrição", compute="_compute_descricao", store=True)

    # --- decidido pelo financeiro --------------------------------------
    justificativa_id = fields.Many2one(
        "split.justificativa", "Justificativa", tracking=True
    )
    journal_id = fields.Many2one(
        "account.journal",
        "Conta bancária",
        tracking=True,
        domain="[('type', 'in', ('bank', 'cash', 'credit'))]",
        help="Conta que vai pagar. A empresa vem junto com ela.",
    )
    company_id = fields.Many2one(
        related="journal_id.company_id", store=True, string="Empresa"
    )
    cambio_data = fields.Date(
        "Data do câmbio",
        tracking=True,
        help="Para empresas fora do Brasil: PTAX venda (BACEN) desta data. "
        "Em branco, usa a do dia em que a conta é gerada ou atualizada.",
    )
    cambio_fixo = fields.Float(
        "Câmbio fixo",
        digits=(12, 6),
        tracking=True,
        help="Preencha só se não quiser o BACEN. Ex.: 5,1414 (reais por dólar).",
    )
    moeda_empresa = fields.Many2one(
        related="company_id.currency_id", string="Moeda da empresa"
    )
    valor_previsto = fields.Monetary(
        "Valor previsto",
        currency_field="moeda_empresa",
        compute="_compute_valor_previsto",
        help="Quanto a conta vai ter na moeda da empresa, com o câmbio escolhido. "
        "Aparece antes mesmo de gerar a conta.",
    )
    account_id = fields.Many2one(
        "account.account",
        "Categoria",
        tracking=True,
        domain=f"[('company_ids', 'in', [company_id]), ('account_type', 'not in', "
        f"{list(TIPOS_SEM_CATEGORIA)})]",
    )

    # --- conta a pagar gerada -----------------------------------------
    move_id = fields.Many2one(
        "account.move",
        "Conta a pagar",
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
    )
    move_state = fields.Selection(related="move_id.state", string="Estado da conta")
    valor_conta = fields.Monetary(
        related="move_id.amount_total",
        string="Valor na conta",
        currency_field="moeda_conta",
    )
    moeda_conta = fields.Many2one(
        related="move_id.currency_id", string="Moeda da conta"
    )
    cambio_usado = fields.Float(
        "Câmbio usado", digits=(12, 4), compute="_compute_cambio_usado"
    )
    situacao = fields.Selection(
        [
            ("sem_conta", "Sem conta a pagar"),
            ("rascunho", "Rascunho"),
            ("aberto", "Em aberto"),
            ("parcial", "Baixado parcial"),
            ("pago", "Baixado"),
        ],
        "Situação",
        compute="_compute_situacao",
        store=True,
        index=True,
    )
    alterada_apos_conta = fields.Boolean(
        "Site mudou depois da conta",
        readonly=True,
        tracking=True,
        help="O site mudou esta despesa depois que a conta a pagar foi lançada. "
        "Confira e ajuste a conta à mão.",
    )

    # --- controle do que já foi mandado ao site (técnico) --------------
    enviado_situacao = fields.Char(readonly=True, copy=False)
    enviado_categoria = fields.Char(readonly=True, copy=False)
    enviado_vencimentos = fields.Char(readonly=True, copy=False)
    justificativa_pendente = fields.Boolean(readonly=True, copy=False)

    _sql_constraints = [
        (
            "id_despesa_uniq",
            "unique(id_despesa)",
            "Essa despesa do site já está na caixa.",
        ),
    ]

    @api.depends("budget", "mes", "nome_site")
    def _compute_descricao(self):
        for rec in self:
            rec.descricao = (
                f"{rec.budget or ''} · {rec.mes or ''} · {rec.nome_site or ''}"
            )

    @api.depends("move_id", "move_id.state", "move_id.payment_state")
    def _compute_situacao(self):
        for rec in self:
            move = rec.move_id
            if not move or move.state == "cancel":
                rec.situacao = "sem_conta"
            elif move.state == "draft":
                rec.situacao = "rascunho"
            elif move.payment_state in ("paid", "in_payment"):
                rec.situacao = "pago"
            elif move.payment_state == "partial":
                rec.situacao = "parcial"
            else:
                rec.situacao = "aberto"

    @api.depends("valor_site", "company_id", "cambio_data", "cambio_fixo")
    def _compute_valor_previsto(self):
        for rec in self:
            rec.valor_previsto = (
                rec._split_conversao(rec.company_id)["price_unit"]
                if rec.company_id
                else 0.0
            )

    @api.depends("move_id.invoice_line_ids.split_cambio_taxa")
    def _compute_cambio_usado(self):
        for rec in self:
            linha = rec.move_id.invoice_line_ids.filtered(
                lambda lin: lin.display_type == "product"
            )[:1]
            rec.cambio_usado = linha.split_cambio_taxa if linha else 0.0

    # --- justificativa trocada aqui vale para a linha inteira ---------
    def write(self, vals):
        res = super().write(vals)
        # Trocou a data do câmbio ou o câmbio fixo: o rascunho acompanha na hora.
        if {"cambio_data", "cambio_fixo"} & set(vals) and not self.env.context.get(
            "split_do_site"
        ):
            for rec in self.filtered(lambda r: r.move_id.state == "draft"):
                rec._split_atualizar_rascunho()
        return res

    # --- o que vem do site e não muda no Odoo ------------------------
    def _split_contrato_odoo(self):
        self.ensure_one()
        return contrato_do_site(self.contrato)

    def _split_dados_do_site(self):
        """Justificativa, contrato e serviço, no formato da linha da conta."""
        self.ensure_one()
        return {
            "split_justificativa_id": self.justificativa_id.id or False,
            "split_contrato": self._split_contrato_odoo(),
            "split_servico_ids": [(6, 0, self.servico_ids.ids)],
        }

    def _split_justificativa_nas_contas(self):
        """O site mudou justificativa, contrato ou serviço: as contas acompanham."""
        for rec in self.filtered("move_id"):
            linhas = rec.move_id.invoice_line_ids.filtered(
                lambda lin: lin.display_type == "product"
            )
            linhas.sudo().with_context(split_do_site=True).write(
                rec._split_dados_do_site()
            )

    @api.model
    def _split_servicos_do_site(self, texto, ids_texto):
        """'A | B' e '12 | 34' -> (serviços encontrados, algum ficou de fora?)."""
        Servico = self.env["split.funcao.tributacao"].sudo()
        nomes = [s.strip() for s in str(texto or "").split("|") if s.strip()]
        ids = [s.strip() for s in str(ids_texto or "").split("|")]
        achados, faltou = Servico.browse(), False
        todos = None
        for i, nome in enumerate(nomes):
            achado = (
                Servico.browse(para_int(ids[i])).exists()
                if i < len(ids) and ids[i]
                else Servico
            )
            if not achado:
                if todos is None:
                    todos = {
                        sem_acento(s.name).strip().lower(): s
                        for s in Servico.search([])
                    }
                achado = todos.get(sem_acento(nome).strip().lower(), Servico)
            if achado:
                achados |= achado
            else:
                faltou = True
        return achados, faltou

    # --- botões em lote -----------------------------------------------
    def action_gerar_contas(self):  # noqa: C901
        meses = set(
            self.filtered(
                lambda r: not r.move_id or r.move_id.state == "cancel"
            ).mapped("mes")
        )
        if len(meses) > 1:
            raise UserError(
                "Gere um mês por vez: a seleção tem despesas de "
                + ", ".join(sorted(m for m in meses if m))
                + "."
            )
        problemas, geradas = [], self.env["account.move"]
        Folha = self.env["split.folha.linha"].sudo()
        na_folha = 0
        for rec in self:
            falta = []
            if rec.move_id and rec.move_id.state != "cancel":
                continue
            if rec.vinculado_odoo:
                problemas.append(
                    f"- {rec.descricao}: possível duplicidade — no site, a célula "
                    "está vinculada a um pagamento já lançado no Odoo"
                )
                continue
            if (rec.contrato or "").strip().lower() in CORES_FOLHA:
                # Contrato de cor: vai para a Equipe Folha, não para conta a pagar.
                if rec.pendente:
                    problemas.append(f"- {rec.descricao}: linha incompleta no site")
                    continue
                if not (rec.partner_id and rec.budget_id and rec.justificativa_id):
                    problemas.append(
                        f"- {rec.descricao}: falta cadastro, budget ou justificativa"
                    )
                    continue
                if not rec.na_folha:
                    Folha._split_de_caixa(rec)
                    rec.with_context(
                        split_do_site=True, tracking_disable=True
                    ).sudo().write({"na_folha": True})
                    na_folha += 1
                continue
            if rec.removida_no_site:
                falta.append("removida no site")
            if rec.pendente:
                falta.append("linha incompleta no site")
            if not rec.journal_id:
                falta.append("conta bancária")
            if not rec.account_id:
                falta.append("categoria")
            if not rec.partner_id:
                falta.append("cadastro")
            if not rec.budget_id:
                falta.append("budget no Odoo")
            if not rec.justificativa_id:
                falta.append("justificativa")
            if (
                rec.account_id
                and rec.company_id
                and rec.company_id not in rec.account_id.company_ids
            ):
                falta.append("categoria de outra empresa")
            if falta:
                problemas.append(f"- {rec.descricao}: falta {', '.join(falta)}")
                continue
            geradas |= rec._split_criar_conta()
        mensagem = f"{len(geradas)} conta(s) gerada(s) em rascunho."
        if na_folha:
            mensagem += (
                f"\n{na_folha} despesa(s) de contrato de cor enviada(s) para a Equipe "
                f"Folha."
            )
        if problemas:
            mensagem += "\n\nNão geradas:\n" + "\n".join(problemas[:30])
            if len(problemas) > 30:
                mensagem += f"\n(e mais {len(problemas) - 30})"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Contas a pagar",
                "message": mensagem,
                "type": "warning" if problemas else "success",
                "sticky": bool(problemas),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _split_conversao(self, empresa):
        """Valor na moeda da empresa. O site é sempre em reais; fora do Brasil
        converte pela PTAX venda do BACEN, ou pelo câmbio fixo, se houver."""
        self.ensure_one()
        brl = self.env.ref("base.BRL")
        if empresa.currency_id == brl:
            return {"price_unit": self.valor_site, "split_valor_brl": self.valor_site}
        if self.cambio_fixo:
            origem, taxa, quando = "fixo", self.cambio_fixo, "fixo"
        else:
            dia = self.cambio_data or fields.Date.context_today(self)
            taxa = (
                self.env["split.cambio.bacen"]
                .sudo()
                .taxa(empresa.currency_id.name, dia)
            )
            origem, quando = "bacen", f"BACEN {dia:%d/%m/%Y}"
        preco = round(self.valor_site / taxa, 2) if taxa else 0.0
        return {
            "price_unit": preco,
            "split_valor_brl": self.valor_site,
            "split_cambio_origem": origem,
            "split_cambio_taxa": taxa,
            "_texto": (
                f"R$ {self.valor_site:,.2f} ÷ {taxa:.4f} ({quando}) = "
                f"{empresa.currency_id.name} {preco:,.2f}"
            )
            if taxa
            else f"Sem PTAX de {empresa.currency_id.name} para a data: informe o "
            f"valor à mão.",
        }

    def _split_valores_da_linha(self):
        self.ensure_one()
        conversao = self._split_conversao(self.company_id)
        conversao.pop("_texto", None)
        return {
            "name": f"{self.servico or self.nome_site or 'Despesa'} — {self.budget} "
            f"{self.mes}",
            "account_id": self.account_id.id,
            "quantity": 1,
            "tax_ids": [(6, 0, [])],
            "analytic_distribution": {str(self.budget_id.id): 100},
            "split_despesa_site_id": self.id,
            **self._split_dados_do_site(),
            **conversao,
        }

    def _split_vencimento(self):
        """Vencimento da conta: o do site; sem ele, dia 10 para contrato de cor."""
        self.ensure_one()
        if self.data_vencimento:
            return self.data_vencimento
        if (self.contrato or "").strip().lower() in CONTRATOS_DIA_10 and self.data_mes:
            return self.data_mes.replace(day=10)
        return False

    def _split_criar_conta(self):
        self.ensure_one()
        empresa = self.company_id
        Move = self.env["account.move"].with_company(empresa)
        move = Move.create(
            {
                "move_type": "in_invoice",
                "company_id": empresa.id,
                "partner_id": self.partner_id.id,
                "invoice_date": self.data_mes,
                "date": self.data_mes,
                "ref": f"Site {self.budget} {self.mes}",
                "split_origem": "site",
                "split_conta_prevista_id": self.journal_id.id,
                "invoice_line_ids": [(0, 0, self._split_valores_da_linha())],
            }
        )
        vencimento = self._split_vencimento()
        if vencimento:
            move.write(
                {
                    "invoice_date_due": vencimento,
                    "split_vencimento_original": vencimento,
                }
            )
        if empresa.currency_id != self.env.ref("base.BRL"):
            move.message_post(
                body="Câmbio: " + self._split_conversao(empresa)["_texto"]
            )
        self.with_context(
            split_do_site=True, tracking_disable=True, mail_create_nolog=True
        ).write({"move_id": move.id, "alterada_apos_conta": False})
        return move

    def action_aplicar_site(self):
        """Conta confirmada e ainda não paga, que o site mudou: volta para
        provisório, recebe o que está no site e é confirmada de novo."""
        aplicadas, recusadas = 0, []
        for rec in self.filtered("alterada_apos_conta"):
            move = rec.move_id
            if not move or move.state != "posted":
                continue
            if rec.congelada or rec.situacao in ("parcial", "pago"):
                recusadas.append(f"- {rec.descricao}: já paga, não muda")
                continue
            linhas = move.invoice_line_ids.filtered(
                lambda lin: lin.display_type == "product"
            )
            if len(linhas) > 1:
                recusadas.append(
                    f"- {rec.descricao}: conta dividida em várias linhas, ajuste à mão"
                )
                continue
            move.sudo().button_draft()
            rec._split_atualizar_rascunho()
            move.sudo().with_context(split_sem_janela=True).action_post()
            move.message_post(
                body=_("Mudança do site aplicada e conta confirmada de novo.")
            )
            aplicadas += 1
        mensagem = f"{aplicadas} conta(s) atualizada(s) com o site."
        if recusadas:
            mensagem += "\n\nNão aplicadas:\n" + "\n".join(recusadas[:30])
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Mudanças do site",
                "message": mensagem,
                "type": "warning" if recusadas else "success",
                "sticky": bool(recusadas),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_atualizar_rascunhos(self):
        """Leva o que está no site para as contas ainda em rascunho."""
        for rec in self.filtered(
            lambda r: r.move_id.state == "draft" and not r.congelada
        ):
            rec.with_context(split_recalcular=True)._split_atualizar_rascunho()

    def _split_atualizar_rascunho(self):
        self.ensure_one()
        move = self.move_id.with_company(self.move_id.company_id).sudo()
        linhas = move.invoice_line_ids.filtered(
            lambda lin: lin.display_type == "product"
        )
        if len(linhas) > 1:
            # Conta dividida em várias linhas: reescrever o valor na primeira
            # deixaria o total errado. Só a justificativa acompanha.
            linhas.with_context(split_do_site=True).write(self._split_dados_do_site())
            if abs(
                sum(linhas.mapped("split_valor_brl")) - self.valor_site
            ) > 0.005 or self.env.context.get("split_recalcular"):
                self.with_context(split_do_site=True).write(
                    {"alterada_apos_conta": True}
                )
                move.message_post(
                    body=_(
                        "Conta dividida em várias linhas: o valor não foi "
                        "recalculado sozinho. Confira e ajuste à mão."
                    )
                )
            return
        linha = linhas[:1]
        conversao = self._split_conversao(move.company_id)
        texto = conversao.pop("_texto", None)
        valores = {
            **self._split_dados_do_site(),
            "analytic_distribution": {str(self.budget_id.id): 100}
            if self.budget_id
            else False,
            **conversao,
        }
        if (
            texto
            and linha
            and abs((linha.price_unit or 0) - conversao["price_unit"]) > 0.005
        ):
            move.message_post(body="Câmbio atualizado: " + texto)
        move.write(
            {
                "partner_id": self.partner_id.id,
                "invoice_date": self.data_mes,
                "date": self.data_mes,
            }
        )
        vencimento = self._split_vencimento()
        if vencimento and move.invoice_date_due != vencimento:
            move.write(
                {
                    "invoice_date_due": vencimento,
                    "split_vencimento_original": vencimento,
                }
            )
        if linha:
            linha.with_context(split_do_site=True).write(valores)
        self.with_context(
            split_do_site=True, tracking_disable=True, mail_create_nolog=True
        ).write({"alterada_apos_conta": False})

    # =================================================================
    # Sincronização (chamada pelo cron da integração, a cada minuto)
    # =================================================================
    @api.model
    def _split_sincronizar(self, cliente, cursor, varrer_removidas, desde_envio=None):
        """Devolve o novo cursor (maior data de alteração lida)."""
        self._split_enviar_ao_site(cliente, desde=desde_envio)
        self.env["split.envio.site"].sudo()._split_enviar(cliente)
        self.env["split.folha.linha"].sudo()._split_atualizar_pagos()

        filtros = dict(FILTROS_SITE)
        if cursor:
            # Relê os últimos 2 minutos: um salvamento que começou antes da
            # última leitura pode ter terminado depois dela.
            try:
                inicio = datetime.fromisoformat(cursor) - timedelta(minutes=2)
                filtros["data_atualizacao"] = f"gt.{inicio.isoformat()}"
            except ValueError:
                filtros["data_atualizacao"] = f"gt.{cursor}"
        linhas = cliente.ler("despesas_projetos", CAMPOS_SITE, filtros)

        budgets = self._split_mapa_budgets()
        existentes = {
            r.id_despesa: r
            for r in self.search(
                [("id_despesa", "in", [lin["id_despesa"] for lin in linhas])]
            )
        }
        novo_cursor = cursor
        for lin in linhas:
            novo_cursor = max(novo_cursor or "", lin.get("data_atualizacao") or "")
            self._split_receber(lin, existentes.get(lin["id_despesa"]), budgets)

        if varrer_removidas:
            vivas = {
                lin["id_despesa"]
                for lin in cliente.ler("despesas_projetos", "id_despesa", FILTROS_SITE)
            }
            for rec in self.search([("removida_no_site", "=", False)]):
                if rec.id_despesa not in vivas:
                    rec._split_sumiu_do_site()
        self._split_ler_vinculos(cliente)
        return novo_cursor

    @api.model
    def _split_ler_vinculos(self, cliente):
        """Células do site vinculadas a um pagamento lançado no Odoo (aba ODOO
        do site). Elas não geram conta a pagar: seria pagar duas vezes."""
        try:
            vinculos = cliente.ler(
                "vinculos_odoo", "budget,id_linha,mes", {"order": "id"}
            )
        except Exception as e:
            _logger.warning("Split: não li os vínculos do site: %s", e)
            return
        chaves = {
            (
                (v.get("budget") or "").strip().upper(),
                str(v.get("id_linha") or ""),
                v.get("mes") or "",
            )
            for v in vinculos
        }
        for rec in self.search([]):
            vinculada = (
                (rec.budget or "").strip().upper(),
                rec.id_linha or "",
                rec.mes or "",
            ) in chaves
            if vinculada != rec.vinculado_odoo:
                rec.with_context(
                    split_do_site=True, tracking_disable=True, mail_create_nolog=True
                ).write({"vinculado_odoo": vinculada})

    @api.model
    def _split_mapa_budgets(self):
        plano = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "=ilike", "Budgets")], limit=1)
        )
        contas = (
            self.env["account.analytic.account"]
            .sudo()
            .with_context(active_test=False)
            .search([("plan_id", "child_of", plano.id)])
            if plano
            else []
        )
        return {c.name.strip().upper(): c.id for c in contas}

    @api.model
    def _split_receber(self, lin, rec, budgets):
        parceiro = (
            self.env["res.partner"]
            .sudo()
            .browse(para_int(lin.get("key_cadastro")))
            .exists()
        )
        just = (
            self.env["split.justificativa"]
            .sudo()
            .browse(para_int(lin.get("id_justificativa")))
            .exists()
        )
        servicos, servico_fora = self._split_servicos_do_site(
            lin.get("servico"), lin.get("id_servico")
        )
        contrato_texto = lin.get("contrato") or ""
        # Contrato "não informado" (ou fora da lista) conta como faltando.
        contrato_faltando = (
            lin.get("tipo_selecao") != "departamento"
            and not contrato_do_site(contrato_texto)
            and sem_acento(contrato_texto).strip().lower() != "splitcoin"
        )
        valores = {
            "id_despesa": lin["id_despesa"],
            "id_linha": lin.get("id_linha") or lin["id_despesa"],
            "budget": lin.get("budget") or "",
            "budget_id": budgets.get((lin.get("budget") or "").strip().upper(), False),
            "mes": lin.get("mes") or "",
            "data_mes": data_do_mes(lin.get("mes")),
            "valor_site": float(
                lin.get("valor_produtor")
                if lin.get("valor_produtor") is not None
                else (lin.get("valor") or 0)
            ),
            "partner_id": parceiro.id or False,
            "nome_site": lin.get("nome_completo") or "",
            "servico": lin.get("servico") or "",
            "servico_ids": [(6, 0, servicos.ids)],
            "contrato": contrato_texto,
            "data_vencimento": (lin.get("data_vencimento") or "")[:10] or False,
            "data_site": lin.get("data_atualizacao") or "",
            "removida_no_site": False,
            "pendente": bool(lin.get("pendente"))
            or servico_fora
            or not servicos
            or contrato_faltando,
            "infos_incentivados": lin.get("infos_incentivados") or "",
        }
        # A justificativa vem sempre do site (não muda mais no Odoo).
        valores["justificativa_id"] = just.id or False
        ctx = self.with_context(
            split_do_site=True, tracking_disable=True, mail_create_nolog=True
        ).sudo()
        if not rec:
            ctx.create(valores)
            return
        if rec.data_site == valores["data_site"] and not rec.removida_no_site:
            return  # já recebida (releitura da janela de 2 minutos)
        mudou = any(
            (rec[c].id if hasattr(rec[c], "id") else rec[c]) != valores[c]
            for c in ("valor_site", "partner_id", "budget_id", "data_mes")
        ) or (rec.data_vencimento or None) != fields.Date.to_date(
            valores["data_vencimento"] or None
        )
        rec.with_context(
            split_do_site=True, tracking_disable=True, mail_create_nolog=True
        ).sudo().write(valores)
        if "justificativa_id" in valores:
            rec._split_justificativa_nas_contas()
        if rec.na_folha:
            self.env["split.folha.linha"].sudo().search(
                [("id_despesa", "=", rec.id_despesa)]
            )._split_do_site()
        if not rec.move_id or rec.move_id.state == "cancel":
            return
        # Já paga: congelada para sempre. Só avisa que o site mudou.
        if rec.congelada or rec.situacao in ("parcial", "pago"):
            if mudou:
                rec.with_context(
                    split_do_site=True, tracking_disable=True, mail_create_nolog=True
                ).sudo().write({"alterada_apos_conta": True, "congelada": True})
                rec.move_id.message_post(
                    body=_(
                        "O site alterou esta despesa depois do pagamento. "
                        "A conta não muda; a diferença aparece no PAGO x PLANEJADO."
                    )
                )
            return
        if rec.move_id.state == "draft":
            rec._split_atualizar_rascunho()
        elif mudou:
            rec.with_context(
                split_do_site=True, tracking_disable=True, mail_create_nolog=True
            ).sudo().write({"alterada_apos_conta": True})
            rec.move_id.message_post(
                body=_(
                    "O site alterou esta despesa depois do lançamento. "
                    "Confira na caixa Despesas do site."
                )
            )

    def _split_sumiu_do_site(self):
        self.ensure_one()
        if self.na_folha:
            self.env["split.folha.linha"].sudo().search(
                [("id_despesa", "=", self.id_despesa)]
            )._split_removida_no_site()
        if not self.move_id or self.move_id.state == "cancel":
            self.sudo().unlink()
        elif self.move_id.state == "draft" and not self.congelada:
            move = self.move_id.sudo()
            self.sudo().unlink()
            move.unlink()
        else:
            self.with_context(
                split_do_site=True, tracking_disable=True, mail_create_nolog=True
            ).sudo().write({"removida_no_site": True})
            self.move_id.message_post(
                body=_("A despesa foi removida no site depois do lançamento.")
            )

    @api.model
    def _split_enviar_ao_site(self, cliente, desde=None, budgets=None):
        """desde: só as despesas que podem ter mudado a partir desse momento.
        budgets: todas as despesas desses budgets (nomes em maiúsculas).
        Sem nenhum dos dois: todas (varredura completa)."""
        # Justificativa trocada no Odoo: vale para a linha inteira do site.
        pendentes = self.search([("justificativa_pendente", "=", True)])
        for id_linha in set(pendentes.mapped("id_linha")):
            rec = pendentes.filtered(lambda r: r.id_linha == id_linha)[:1]  # noqa: B023
            cliente.alterar(
                "despesas_projetos",
                {"id_linha": f"eq.{id_linha}"},
                {
                    "justificativa": rec.justificativa_id.name or "",
                    "id_justificativa": str(rec.justificativa_id.id or ""),
                },
            )
        pendentes.with_context(
            split_do_site=True, tracking_disable=True, mail_create_nolog=True
        ).sudo().write({"justificativa_pendente": False})

        # Situação da conta e categorias, registro a registro.
        todas = self.search([])
        if budgets is not None:
            conferir = todas.filtered(
                lambda r: (r.budget or "").strip().upper() in budgets
            )
        elif desde:
            # Mudou a despesa, a conta ou alguma linha da conta; ou a situação
            # (paga, parcial...) está diferente da que o site tem.
            mudadas = self.search(
                [
                    "|",
                    "|",
                    ("write_date", ">=", desde),
                    ("move_id.write_date", ">=", desde),
                    ("move_id.line_ids.write_date", ">=", desde),
                ]
            )
            conferir = mudadas | todas.filtered(
                lambda r: (SITUACAO_NO_SITE[r.situacao or "sem_conta"] or "")
                != (r.enviado_situacao or "")
            )
        else:
            conferir = todas
        for rec in conferir:
            if rec.situacao in ("parcial", "pago") and not rec.congelada:
                rec.with_context(
                    split_do_site=True, tracking_disable=True, mail_create_nolog=True
                ).sudo().write({"congelada": True})
            sit = SITUACAO_NO_SITE[rec.situacao or "sem_conta"]
            texto, ids = rec._split_categorias_para_o_site()
            categoria = f"{ids}#{texto}"
            vencimentos = texto_vencimentos(self.env, rec.id_despesa)
            if (
                (sit or "") == (rec.enviado_situacao or "")
                and categoria == (rec.enviado_categoria or "")
                and vencimentos == (rec.enviado_vencimentos or "")
            ):
                continue
            # Célula que também tem valor lançado no Odoo continua travada.
            parte_odoo = sum(
                self.env["split.envio.site"]
                .sudo()
                .search([("id_despesa", "=", rec.id_despesa)])
                .mapped("valor_enviado")
            )
            cliente.alterar(
                "despesas_projetos",
                {"id_despesa": f"eq.{rec.id_despesa}"},
                {
                    "situacao_odoo": sit or ("baixado" if parte_odoo else None),
                    "bloqueado": False,  # sem cadeados no site
                    "categoria": texto,
                    "id_categoria": ids,
                    "vencimentos": vencimentos,
                },
            )
            rec.with_context(
                split_do_site=True, tracking_disable=True, mail_create_nolog=True
            ).sudo().write(
                {
                    "enviado_situacao": sit or "",
                    "enviado_categoria": categoria,
                    "enviado_vencimentos": vencimentos,
                }
            )

    def action_atualizar_agora(self):
        """Botão da caixa: o mesmo "Atualizar agora" da Integração com o site."""
        return (
            self.env["split.bigquery.config"]
            .sudo()
            ._principal()
            .action_atualizar_agora()
        )

    def _split_categorias_para_o_site(self):
        """'510100 Subcontractors (R$ 800,00) | 520300 Software (R$ 400,00)'
        e os ids na mesma ordem: '12|15'. Valor sempre em reais."""
        self.ensure_one()

        def brl(v):
            return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace(
                "X", "."
            )

        if not self.move_id or self.move_id.state == "cancel":
            conta = self.account_id
            return (
                (f"{conta.display_name} ({brl(self.valor_site)})" if conta else ""),
                (str(conta.id) if conta else ""),
            )
        move = self.move_id
        em_reais = move.currency_id == self.env.ref("base.BRL")
        pesos = {}
        for linha in move.invoice_line_ids.filtered(
            lambda lin: lin.display_type == "product"
        ):
            if linha.account_id:
                pesos[linha.account_id] = (
                    pesos.get(linha.account_id, 0.0) + linha.price_subtotal
                )
        if not pesos:
            return "", ""
        if em_reais:
            valores = {c: round(v, 2) for c, v in pesos.items()}
        else:
            # O valor em reais sai do site, nunca da conversão de volta (que
            # arredonda duas vezes). Várias categorias repartem o valor do site
            # na proporção de cada uma; a última fica com o resto dos centavos.
            total = sum(pesos.values())
            contas = list(pesos)
            valores, acumulado = {}, 0.0
            for i, c in enumerate(contas):
                if i == len(contas) - 1:
                    valores[c] = round(self.valor_site - acumulado, 2)
                else:
                    valores[c] = (
                        round(self.valor_site * pesos[c] / total, 2) if total else 0.0
                    )
                    acumulado += valores[c]
        texto = " | ".join(f"{c.display_name} ({brl(v)})" for c, v in valores.items())
        ids = "|".join(str(c.id) for c in valores)
        return texto, ids


class SplitGerarMes(models.TransientModel):
    """Gerar as contas a pagar de um mês do site, de uma vez."""

    _name = "split.gerar.mes"
    _description = "Gerar contas a pagar do mês"

    mes = fields.Selection(selection="_split_meses", string="Mês", required=True)
    journal_id = fields.Many2one(
        "account.journal",
        "Conta bancária (para quem estiver sem)",
        domain="[('type', 'in', ('bank', 'cash', 'credit'))]",
    )
    account_id = fields.Many2one("account.account", "Categoria (para quem estiver sem)")
    resumo = fields.Text("No mês", compute="_compute_resumo")

    @api.model
    def _split_meses(self):
        recs = self.env["split.despesa.site"].search(
            [
                ("situacao", "=", "sem_conta"),
                ("removida_no_site", "=", False),
                ("mes", "!=", False),
                ("na_folha", "=", False),
            ]
        )
        meses = {}
        for r in recs:
            meses.setdefault(r.mes, r.data_mes)
        return [
            (m, m.upper())
            for m, _d in sorted(
                meses.items(), key=lambda x: x[1] or fields.Date.today()
            )
        ]

    @api.depends("mes")
    def _compute_resumo(self):
        Caixa = self.env["split.despesa.site"]
        for wiz in self:
            if not wiz.mes:
                wiz.resumo = ""
                continue
            recs = Caixa.search(
                [
                    ("mes", "=", wiz.mes),
                    ("situacao", "=", "sem_conta"),
                    ("removida_no_site", "=", False),
                    ("na_folha", "=", False),
                ]
            )
            pend = recs.filtered("pendente")
            ok = recs - pend
            cor = ok.filtered(
                lambda r: (r.contrato or "").strip().lower() in CORES_FOLHA
            )
            outras = ok - cor
            sem_conta = outras.filtered(lambda r: not r.journal_id)
            sem_cat = outras.filtered(lambda r: not r.account_id)
            wiz.resumo = (
                f"{len(recs)} despesa(s) em {wiz.mes.upper()} ainda sem destino.\n"
                f"· {len(cor)} de contrato de cor → vão para a Equipe Folha "
                f"(não precisam de conta bancária nem categoria agora).\n"
                f"· {len(outras)} viram conta a pagar: {len(sem_conta)} sem conta "
                f"bancária, "
                f"{len(sem_cat)} sem categoria.\n"
                f"· {len(pend)} incompleta(s) no site: ficam de fora."
            )

    def action_gerar(self):
        self.ensure_one()
        recs = self.env["split.despesa.site"].search(
            [
                ("mes", "=", self.mes),
                ("situacao", "=", "sem_conta"),
                ("removida_no_site", "=", False),
                ("na_folha", "=", False),
            ]
        )
        ctx = recs.with_context(
            split_do_site=True, tracking_disable=True, mail_create_nolog=True
        )
        if self.journal_id:
            ctx.filtered(lambda r: not r.journal_id).write(
                {"journal_id": self.journal_id.id}
            )
        if self.account_id:
            ctx.filtered(lambda r: not r.account_id).write(
                {"account_id": self.account_id.id}
            )
        return recs.action_gerar_contas()
