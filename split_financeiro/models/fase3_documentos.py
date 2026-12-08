# pylint: disable=consider-merging-classes-inherited
"""Documentos de receita (fase 3.1): invoices, NFS-e e recibos.

- Cada diário de venda pode ser o de Invoices, NFS-e ou Recibos da empresa.
- Numeração de invoices e recibos: AAAA/MÊS/NNNN pela data de competência
  (o campo "date" do Odoo). O número corre o ano de competência inteiro, por
  diário (= por empresa e tipo): 2027/JAN/0001 … 2027/DEC/0099; uma emitida
  depois com competência 31/12/2027 é 2027/DEC/0100. Invoice com o mês em
  inglês; recibo em português.
- Recibo com competência de um mês anterior ao atual: o Odoo pergunta antes de
  lançar (com "Não perguntar novamente hoje").
- Rateio: cada linha do documento pode apontar a parcela do projeto. A parcela
  mostra quanto já tem de invoice, NF e recibo.
- No cliente: "Documentos da receita" (30% NF / 70% recibo, só NF, só recibo
  ou outra divisão), usado quando os documentos forem gerados.
"""

import json
import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import date_utils

from .budget_projetos import GRUPOS_VALORES

MESES_EN = [
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
]
MESES_PT = [
    "JAN",
    "FEV",
    "MAR",
    "ABR",
    "MAI",
    "JUN",
    "JUL",
    "AGO",
    "SET",
    "OUT",
    "NOV",
    "DEZ",
]
RE_NUMERO = re.compile(r"^(\d{4})/([A-Z]{3})/(\d+)$")
DOCUMENTOS = [("invoice", "Invoices"), ("nfse", "NFS-e"), ("recibo", "Recibos")]
DIVISOES = [
    ("30_70", "30% NF / 70% recibo"),
    ("so_nf", "Só NF"),
    ("so_recibo", "Só recibo"),
    ("outra", "Outra divisão"),
]


class AccountJournal(models.Model):
    _inherit = "account.journal"

    split_documento = fields.Selection(
        DOCUMENTOS,
        "Documento da Split",
        copy=False,
        help="Invoices e Recibos: número AAAA/MÊS/NNNN pela data de competência, "
        "correndo o ano "
        "inteiro. NFS-e: o número vem da prefeitura.",
    )
    split_contadores = fields.Text(
        "Últimos números por ano",
        copy=False,
        readonly=True,
        help="Ano de competência: último número usado.",
    )
    split_ultimos_numeros = fields.Char(
        "Último número por ano", compute="_compute_split_ultimos_numeros"
    )

    @api.constrains("split_documento", "company_id", "type")
    def _check_split_documento(self):
        for diario in self.filtered("split_documento"):
            if diario.type != "sale":
                raise ValidationError(
                    _("Só diário de venda pode ser de Invoices, NFS-e ou Recibos.")
                )
            outros = self.search_count(
                [
                    ("id", "!=", diario.id),
                    ("company_id", "=", diario.company_id.id),
                    ("split_documento", "=", diario.split_documento),
                ]
            )
            if outros:
                raise ValidationError(
                    _(
                        "A empresa %(e)s já tem um diário de %(d)s.",
                        e=diario.company_id.name,
                        d=dict(DOCUMENTOS)[diario.split_documento],
                    )
                )

    def _split_contadores(self):
        try:
            return {
                str(k): int(v)
                for k, v in json.loads(self.split_contadores or "{}").items()
            }
        except (ValueError, TypeError, AttributeError):
            return {}

    @api.depends("split_contadores")
    def _compute_split_ultimos_numeros(self):
        for diario in self:
            cont = diario._split_contadores()
            diario.split_ultimos_numeros = (
                " · ".join(f"{a}: {n:04d}" for a, n in sorted(cont.items())) or False
            )

    def _split_meses(self):
        return MESES_PT if self.split_documento == "recibo" else MESES_EN


class AccountMove(models.Model):
    _inherit = "account.move"

    split_documento = fields.Selection(
        related="journal_id.split_documento", string="Documento da Split"
    )

    # --- numeração ------------------------------------------------------
    def _split_numeracao_propria(self):
        return self.journal_id.split_documento in ("invoice", "recibo")

    def _split_maior_numero(self, ano):
        """Maior número já usado no ano de competência, neste diário."""
        self.flush_model(["name", "journal_id"])
        self.env.cr.execute(
            """SELECT max(substring(name from '^[0-9]{4}/[A-Z]{3}/([0-9]+)$')::int)
                 FROM account_move
                WHERE journal_id = %s AND name LIKE %s AND id != %s""",
            [self.journal_id.id, f"{ano}/%", self._origin.id or 0],
        )
        no_banco = self.env.cr.fetchone()[0] or 0
        return max(no_banco, self.journal_id._split_contadores().get(str(ano), 0))

    def _split_formatar(self, numero):
        competencia = self.date
        mes = self.journal_id._split_meses()[competencia.month - 1]
        return f"{competencia.year}/{mes}/{numero:04d}"

    def _set_next_sequence(self):
        if not self._split_numeracao_propria():
            return super()._set_next_sequence()
        self.ensure_one()
        diario = self.journal_id
        ano = self.date.year
        # Trava o diário: dois lançamentos ao mesmo tempo não pegam o mesmo número.
        # O contador é gravado no diário; quem chegar depois refaz a operação.
        self.env.cr.execute(
            "SELECT id FROM account_journal WHERE id = %s FOR UPDATE", [diario.id]
        )
        numero = self._split_maior_numero(ano) + 1
        contadores = diario._split_contadores()
        contadores[str(ano)] = numero
        self.env.cr.execute(
            "UPDATE account_journal SET split_contadores = %s WHERE id = %s",
            [json.dumps(contadores, sort_keys=True), diario.id],
        )
        diario.invalidate_recordset(["split_contadores", "split_ultimos_numeros"])
        self.with_context(clear_sequence_mixin_cache=False).name = self._split_formatar(
            numero
        )
        self._compute_split_sequence()

    def _sequence_matches_date(self):
        self.ensure_one()
        if not self._split_numeracao_propria():
            return super()._sequence_matches_date()
        achado = RE_NUMERO.match(self.name or "")
        if not achado or not self.date:
            return True
        return (
            int(achado.group(1)) == self.date.year
            and achado.group(2) == self.journal_id._split_meses()[self.date.month - 1]
        )

    @api.depends(
        "date",
        "journal_id",
        "move_type",
        "name",
        "posted_before",
        "sequence_number",
        "sequence_prefix",
        "state",
    )
    def _compute_name_placeholder(self):  # pylint: disable=missing-return
        proprios = self.filtered(lambda m: m._split_numeracao_propria())
        super(AccountMove, self - proprios)._compute_name_placeholder()
        for move in proprios:
            if (not move.name or move.name == "/") and move.date:
                move.name_placeholder = move._split_formatar(
                    move._split_maior_numero(move.date.year) + 1
                )
            else:
                move.name_placeholder = False

    # --- recibo com competência retroativa ------------------------------
    def _split_recibos_retroativos(self):
        inicio_mes = date_utils.start_of(fields.Date.context_today(self), "month")
        return self.filtered(
            lambda m: m.journal_id.split_documento == "recibo"
            and m.state == "draft"
            and m.date
            and m.date < inicio_mes
        )

    def action_post(self):
        if not self.env.context.get("split_recibo_retro_ok"):
            hoje = fields.Date.context_today(self)
            retro = self._split_recibos_retroativos()
            if retro and self.env.user.split_recibo_retro_dia != hoje:
                assistente = self.env["split.recibo.retroativo"].create(
                    {"move_ids": [(6, 0, self.ids)]}
                )
                return {
                    "type": "ir.actions.act_window",
                    "res_model": assistente._name,
                    "res_id": assistente.id,
                    "view_mode": "form",
                    "target": "new",
                    "name": _("Recibo com competência retroativa"),
                }
        return super().action_post()

    # --- nomes de arquivo ----------------------------------------------
    def split_nome_arquivo_recibo(self):
        """SplitBR x
        Cliente_2027.01.15_2027-JAN-0001_Cliente_26-ACE-EMP-SERIE_R$
        1.234,56
        """
        self.ensure_one()
        empresa = self.company_id
        prefixo = empresa.split_prefixo_invoice or "SplitBR"
        data = (
            self.invoice_date.strftime("%Y.%m.%d") if self.invoice_date else "rascunho"
        )
        numero = (
            self.name.replace("/", "-")
            if self.name and self.name != "/"
            else "rascunho"
        )
        budgets = []
        for linha in self.invoice_line_ids.filtered(
            lambda lin: lin.display_type == "product"
        ):
            for nome in linha.split_budgets_linha():
                if nome not in budgets:
                    budgets.append(nome)
        valor = (
            f"{self.amount_total:,.2f}".replace(",", "#")
            .replace(".", ",")
            .replace("#", ".")
        )
        simbolo = "R$" if self.currency_id.name == "BRL" else self.currency_id.name
        partes = [
            f"{prefixo} x Cliente",
            data,
            numero,
            self.partner_id.name or "",
            "+".join(budgets),
            f"{simbolo} {valor}",
        ]
        nome = "_".join(p for p in partes if p)
        return "".join("-" if c in '\\/:*?"<>|' else c for c in nome)

    def split_valor_por_extenso(self):
        """Valor por extenso, em português (ex.: setenta mil reais)."""
        self.ensure_one()
        try:
            if self.currency_id.name == "BRL":
                from num2words import num2words

                texto = num2words(
                    round(self.amount_total, 2), lang="pt_BR", to="currency"
                )
                texto = texto.replace(", ", " ")
                if texto.startswith("zero reais e "):
                    texto = texto[len("zero reais e ") :]
                return texto
            return self.currency_id.with_context(lang="pt_BR").amount_to_text(
                self.amount_total
            )
        except Exception:
            return ""


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    split_parcela_id = fields.Many2one(
        "split.budget.parcela",
        "Parcela do projeto",
        index=True,
        ondelete="restrict",
        copy=True,
        help="Parcela do projeto a que este valor pertence. Uma invoice, NF ou recibo "
        "pode ter "
        "linhas de várias parcelas, de projetos diferentes.",
    )

    @api.model
    def _split_completar_parcela(self, vals):
        """Linha com parcela: rótulo da parcela e budget no
        analítico, se vierem vazios.
        """
        if not vals.get("split_parcela_id"):
            return vals
        parcela = (
            self.env["split.budget.parcela"]
            .sudo()
            .browse(vals["split_parcela_id"])
            .exists()
        )
        if parcela:
            if not vals.get("split_parcela"):
                vals["split_parcela"] = (
                    "extra " if parcela.extra else ""
                ) + parcela.rotulo
            if not vals.get("analytic_distribution"):
                vals["analytic_distribution"] = {str(parcela.budget_id.id): 100}
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._split_completar_parcela(vals)
        return super().create(vals_list)

    @api.onchange("split_parcela_id")
    def _onchange_split_parcela_id(self):
        parcela = self.split_parcela_id.sudo()
        if not parcela:
            return
        conta = parcela.budget_id
        self.split_parcela = ("extra " if parcela.extra else "") + parcela.rotulo
        self.analytic_distribution = {str(conta.id): 100}
        if not self.name:
            self.name = (
                f"{conta.split_projeto or conta.name} — parcela {self.split_parcela}"
            )
        if not self.price_unit:
            sugestao = parcela._split_sugestao_valor(self.move_id)
            if sugestao:
                self.quantity = 1
                self.price_unit = sugestao


class SplitBudgetParcela(models.Model):
    _inherit = "split.budget.parcela"

    split_documento_linha_ids = fields.One2many(
        "account.move.line",
        "split_parcela_id",
        "Linhas de documentos",
        readonly=True,
        groups=GRUPOS_VALORES,
    )
    split_invoice_moeda = fields.Float(
        "Invoice (na moeda)",
        digits=(16, 2),
        compute="_compute_split_documentos",
        groups=GRUPOS_VALORES,
    )
    split_nf_reais = fields.Float(
        "NF (R$)",
        digits=(16, 2),
        compute="_compute_split_documentos",
        groups=GRUPOS_VALORES,
    )
    split_recibo_reais = fields.Float(
        "Recibo (R$)",
        digits=(16, 2),
        compute="_compute_split_documentos",
        groups=GRUPOS_VALORES,
    )
    split_documentos = fields.Char(
        "Documentos", compute="_compute_split_documentos", groups=GRUPOS_VALORES
    )

    def _split_linhas_lancadas(self):
        self.ensure_one()
        if not self.id:
            return self.env["account.move.line"]
        return (
            self.env["account.move.line"]
            .sudo()
            .search(
                [
                    ("split_parcela_id", "=", self.id),
                    ("parent_state", "=", "posted"),
                    ("display_type", "=", "product"),
                    ("move_id.move_type", "in", ("out_invoice", "out_refund")),
                ]
            )
        )

    def _compute_split_documentos(self):
        for parcela in self:
            totais = {"invoice": 0.0, "nfse": 0.0, "recibo": 0.0}
            nomes = []
            for linha in parcela._split_linhas_lancadas():
                move = linha.move_id
                tipo = move.journal_id.split_documento
                if tipo not in totais:
                    continue
                sinal = -1 if move.move_type == "out_refund" else 1
                totais[tipo] += sinal * linha.price_subtotal
                if move.name not in nomes:
                    nomes.append(move.name)
            parcela.split_invoice_moeda = totais["invoice"]
            parcela.split_nf_reais = totais["nfse"]
            parcela.split_recibo_reais = totais["recibo"]
            parcela.split_documentos = ", ".join(nomes) or False

    def _split_sugestao_valor(self, move):
        """Valor que falta faturar desta parcela na moeda do documento."""
        self.ensure_one()
        tipo = move.journal_id.split_documento
        if tipo == "invoice" and self.moeda and move.currency_id.name == self.moeda:
            return max(round((self.valor_moeda or 0) - self.split_invoice_moeda, 2), 0)
        if tipo in ("nfse", "recibo") and move.currency_id.name == "BRL":
            base = self.valor_recebido_reais or self.valor_previsto_reais or 0
            ja = self.split_nf_reais + self.split_recibo_reais
            falta = max(round(base - ja, 2), 0)
            parte = move.partner_id.commercial_partner_id._split_parte_documento(tipo)
            return round(min(falta, base * parte), 2) if parte else falta
        return 0


class ResPartner(models.Model):
    _inherit = "res.partner"

    split_docs_receita = fields.Selection(
        DIVISOES,
        "Documentos da receita",
        default="30_70",
        help="Como o valor recebido se divide entre NF e recibo. Pode ser mudado na "
        "hora, em cada parcela.",
    )
    split_pct_nf = fields.Float(
        "% em NF",
        digits=(5, 2),
        default=30.0,
        help='Só para "Outra divisão": parte do valor que vai em NF; o resto vai em '
        "recibo.",
    )

    def _split_parte_documento(self, tipo):
        """Fração do valor que vai no documento (nfse ou recibo)."""
        self.ensure_one()
        regra = self.split_docs_receita or "30_70"
        nf = {"30_70": 0.30, "so_nf": 1.0, "so_recibo": 0.0}.get(
            regra, (self.split_pct_nf or 0) / 100
        )
        return nf if tipo == "nfse" else 1 - nf

    @api.constrains("split_pct_nf")
    def _check_split_pct_nf(self):
        for p in self:
            if not 0 <= (p.split_pct_nf or 0) <= 100:
                raise ValidationError(_("O % em NF fica entre 0 e 100."))


class ResUsers(models.Model):
    _inherit = "res.users"

    split_recibo_retro_dia = fields.Date(
        "Recibo retroativo sem perguntar em", copy=False
    )


class SplitReciboRetroativo(models.TransientModel):
    _name = "split.recibo.retroativo"
    _description = "Confirmar recibo com competência retroativa"

    move_ids = fields.Many2many("account.move", string="Documentos")
    mensagem = fields.Text(compute="_compute_mensagem")
    nao_perguntar_hoje = fields.Boolean("Não perguntar novamente hoje")

    @api.depends("move_ids")
    def _compute_mensagem(self):
        for w in self:
            retro = w.move_ids._split_recibos_retroativos()
            linhas = [
                f"- {m.partner_id.name or ''}: competência "
                f"{m.date.strftime('%d/%m/%Y')}"
                for m in retro
            ]
            w.mensagem = _(
                "A competência destes recibos é de um mês anterior ao atual:\n%s\n\n"
                "Quer mesmo lançar com essa competência?",
                "\n".join(linhas),
            )

    def action_confirmar(self):
        self.ensure_one()
        if self.nao_perguntar_hoje:
            self.env.user.sudo().split_recibo_retro_dia = fields.Date.context_today(
                self
            )
        return self.move_ids.with_context(split_recibo_retro_ok=True).action_post()
