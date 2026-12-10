# pylint: disable=consider-merging-classes-inherited
import unicodedata

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

# Contratos: os mesmos do site. Splitcoin não vem (nunca vai para o Odoo)
# e "não informado" não vale como contrato (a linha fica incompleta no site).
CONTRATOS = [
    ("black", "black"),
    ("black-navy", "black-navy"),
    ("blue", "blue"),
    ("green", "green"),
    ("navy", "navy"),
    ("orange", "orange"),
    ("pink", "pink"),
    ("purple", "purple"),
    ("yellow", "yellow"),
    ("fornecedor", "fornecedor"),
    ("socio", "sócio"),
    ("cliente", "cliente"),
    ("outro", "outro"),
    ("reembolso", "reembolso"),
]
CODIGOS_CONTRATO = {c for c, _r in CONTRATOS}

# Justificativa, contrato e serviço de conta que veio do site: só mudam no site.
CAMPOS_DO_SITE = {"split_justificativa_id", "split_contrato", "split_servico_ids"}


def sem_acento(texto):
    texto = unicodedata.normalize("NFD", str(texto or ""))
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def contrato_do_site(texto):
    """'Sócio', 'navy', 'nãoinformado'... -> código da lista, ou False."""
    codigo = sem_acento(texto).strip().lower().replace(" ", "")
    return codigo if codigo in CODIGOS_CONTRATO else False


TIPOS_DOCUMENTO = [
    ("invoice", "Invoice"),
    ("nfse", "NFS-e"),
    ("nfce", "NFC-e"),
    ("nfst", "NFST"),
    ("nfe", "NF-e"),
    ("cte", "CT-e"),
    ("mdfe", "MDF-e"),
    ("boleto", "Boleto sem NF"),
    ("outro", "Outro"),
]

# Linhas "técnicas": o próprio banco, cartão, contas a receber e a pagar.
TIPOS_TECNICOS = {
    "asset_cash",
    "liability_credit_card",
    "asset_receivable",
    "liability_payable",
    "off_balance",
}


def contas_tecnicas(env, company):
    """Contas de passagem que não precisam de justificativa (nem contrato e
    serviço): transitória dos bancos, transferência entre contas e as
    marcadas como técnicas (ex.: mútuo entre as empresas do grupo)."""
    contas = (
        env["account.journal"]
        .search([("company_id", "=", company.id)])
        .mapped("suspense_account_id")
    )
    marcadas = (
        env["account.account"]
        .sudo()
        .search([("split_conta_tecnica", "=", True), ("company_ids", "in", company.id)])
    )
    return contas | company.transfer_account_id | marcadas


class AccountAccount(models.Model):
    _inherit = "account.account"

    split_conta_tecnica = fields.Boolean(
        "Conta técnica (Split)",
        help="Transferência ou mútuo entre contas e empresas do grupo: não é despesa "
        "nem receita, então não exige justificativa, contrato e serviço.",
    )
    split_dispensa_contrato = fields.Boolean(
        "Não exige contrato e serviço (Split)",
        help="Pede justificativa, mas não contrato e serviço: ex.: IR e IOF das "
        "aplicações, que não são pagamento a fornecedor nem a colaborador.",
    )


def precisa_justificativa(conta, tecnicas):
    return (
        bool(conta)
        and conta.account_type not in TIPOS_TECNICOS
        and conta not in tecnicas
    )


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    split_justificativa_id = fields.Many2one(
        "split.justificativa", "Justificativa", index=True, ondelete="restrict"
    )
    split_parcela = fields.Char(
        "Parcela",
        help="Na fatura de cliente vem sozinha da Parcela do projeto. Nas contas a "
        "pagar: ex.: 1/6.",
    )
    split_contrato = fields.Selection(CONTRATOS, "Contrato", index=True)
    split_servico_ids = fields.Many2many(
        "split.funcao.tributacao",
        "split_aml_servico_rel",
        "line_id",
        "servico_id",
        string="Serviços",
        help="Um ou mais serviços, todos com o mesmo código de tributação "
        "(a solicitação de nota usa um código só).",
    )

    # Conta que veio do site: de qual despesa (linha + mês) é esta linha.
    # É o que deixa o site marcar a célula paga sem ninguém vincular.
    split_despesa_site_id = fields.Many2one(
        "split.despesa.site", "Despesa do site", index=True, readonly=True, copy=False
    )

    @api.constrains("split_servico_ids")
    def _check_split_servicos_mesmo_codigo(self):
        for linha in self:
            # Conta do site segue o site (linhas antigas podem misturar códigos).
            if linha.move_id.split_origem == "site":
                continue
            codigos = {(s.codigo or "").strip() for s in linha.split_servico_ids}
            if len(codigos) > 1:
                raise ValidationError(
                    _(
                        "Os serviços de uma linha precisam ter o mesmo código de "
                        "tributação:\n"
                    )
                    + "\n".join(
                        f"- {s.name}: {s.codigo or 'sem código'}"
                        for s in linha.split_servico_ids
                    )
                )

    def write(self, vals):
        if CAMPOS_DO_SITE & set(vals) and not self.env.context.get("split_do_site"):
            do_site = self.filtered(lambda lin: lin.move_id.split_origem == "site")
            if do_site:
                raise UserError(
                    _(
                        "Esta conta veio do site: justificativa, contrato e serviço só "
                        "podem ser mudados no site."
                    )
                )
        return super().write(vals)

    split_gera_credito = fields.Boolean(
        "Gera crédito PIS/COFINS",
        compute="_compute_split_gera_credito",
        store=True,
        readonly=False,
        help="Regra atual da Split BR: gera crédito a nota de serviço (MEI inclusive) "
        "de conta a pagar "
        "ligada a budget do tipo Servico Nacional. Pode ser corrigido à mão em cada "
        "linha.",
    )

    @api.depends(
        "analytic_distribution", "move_id.move_type", "move_id.company_id", "account_id"
    )
    def _compute_split_gera_credito(self):
        for linha in self:
            move = linha.move_id
            if (
                move.company_id.country_id.code != "BR"
                or move.move_type not in ("in_invoice", "in_refund")
                or linha.display_type != "product"
            ):
                linha.split_gera_credito = False
                continue
            ids = [
                int(i)
                for chave in (linha.analytic_distribution or {})
                for i in str(chave).split(",")
            ]
            budgets = self.env["account.analytic.account"].sudo().browse(ids).exists()
            linha.split_gera_credito = any(
                (b.split_tipo or "").strip().lower().replace("ç", "c")
                == "servico nacional"
                for b in budgets
            )

    split_cambio_origem = fields.Selection(
        [
            ("bacen", "BACEN (PTAX)"),
            ("fechamento", "Câmbio de fechamento"),
            ("fixo", "Câmbio fixo"),
            ("recebido", "Valor recebido"),
        ],
        "Origem do câmbio",
        default="bacen",
    )
    split_cambio_taxa = fields.Float(
        "Câmbio gerencial", digits=(12, 6), aggregator=False
    )
    split_valor_brl = fields.Float("Valor em BRL", digits=(16, 2))
    split_tipo_documento = fields.Selection(TIPOS_DOCUMENTO, "Tipo de documento")
    split_numero_documento = fields.Char("Nº do documento")
    split_valor_documento = fields.Float("Valor do documento", digits=(16, 2))
    split_moeda_documento_id = fields.Many2one("res.currency", "Moeda do documento")


class AccountMove(models.Model):
    _inherit = "account.move"

    # A competência é a própria data contábil do Odoo (campo date).
    # Este nome fica só para as telas e relatórios que já o usavam.
    split_data_competencia = fields.Date(related="date", string="Data de competência")
    split_vencimento_original = fields.Date(
        "Vencimento original",
        copy=False,
        readonly=True,
        help="Primeiro vencimento da conta. Fixado ao confirmar (ou ao vir do site) e "
        "não muda mais, mesmo que o vencimento seja alterado depois.",
    )
    split_data_pagamento = fields.Date(
        "Data de pagamento", copy=False, help="Preenchida à mão. Não é previsão."
    )

    # --- emissão e competência: a primeira preenchida copia para a outra ---
    @api.depends("invoice_date", "company_id")
    def _compute_date(self):  # pylint: disable=missing-return
        compras = self.filtered(lambda m: m.is_purchase_document(include_receipts=True))
        for move in compras:
            # Só preenche a competência se ela ainda estiver vazia.
            if not move.date and move.invoice_date:
                move.date = move.invoice_date
        super(AccountMove, self - compras)._compute_date()

    @api.onchange("date")
    def _split_onchange_competencia(self):
        for move in self:
            if (
                move.is_purchase_document(include_receipts=True)
                and move.date
                and not move.invoice_date
            ):
                move.invoice_date = move.date

    @api.model_create_multi
    def create(self, vals_list):
        tipos = ("in_invoice", "in_refund", "in_receipt")
        for vals in vals_list:
            tipo = vals.get("move_type") or self.env.context.get("default_move_type")
            if tipo in tipos and not vals.get("date"):
                vals["date"] = vals.get("invoice_date") or fields.Date.context_today(
                    self
                )
        return super().create(vals_list)

    # Split BR: PJ e PF (RPA) viram custo ou despesa pelo budget da linha.
    # Budget de departamento → despesa; qualquer projeto → custo.
    PARES_CUSTO_DESPESA = {"510100": "620100", "510200": "620200"}

    def _split_custo_ou_despesa(self):
        Conta = self.env["account.account"]
        pares = self.PARES_CUSTO_DESPESA
        todos = set(pares) | set(pares.values())
        for move in self:
            if move.company_id.country_id.code != "BR" or not move.is_purchase_document(
                include_receipts=True
            ):
                continue
            for linha in move.invoice_line_ids.filtered(
                lambda lin: lin.display_type == "product"
            ):
                codigo = linha.account_id.code
                if codigo not in todos or not linha.analytic_distribution:
                    continue
                ids = [
                    int(i)
                    for chave in linha.analytic_distribution
                    for i in str(chave).split(",")
                ]
                budgets = (
                    self.env["account.analytic.account"].sudo().browse(ids).exists()
                )
                depto = any(
                    (b.split_natureza or "").strip().upper() == "DEPARTAMENTO"
                    for b in budgets
                )
                custo = (
                    codigo
                    if codigo in pares
                    else next(k for k, v in pares.items() if v == codigo)
                )
                alvo = pares[custo] if depto else custo
                if alvo != codigo:
                    nova = Conta.with_company(move.company_id).search(
                        [
                            ("company_ids", "in", move.company_id.id),
                            ("code", "=", alvo),
                        ],
                        limit=1,
                    )
                    if nova:
                        linha.account_id = nova

    def _post(self, soft=True):
        self._split_custo_ou_despesa()
        self._split_verificar_justificativa()
        for move in self:
            if (
                move.is_invoice(include_receipts=True)
                and move.invoice_date_due
                and not move.split_vencimento_original
            ):
                move.split_vencimento_original = move.invoice_date_due
        return super()._post(soft=soft)

    def _split_verificar_justificativa(self):
        """Justificativa em toda linha de categoria. Nas contas a pagar
        (saídas), também contrato e serviço."""
        faltando = []
        for move in self:
            # Conciliação bancária: verificada no botão Reconciliar.
            if move.statement_line_id:
                continue
            if getattr(move, "origin_payment_id", False) or getattr(
                move, "payment_id", False
            ):
                continue
            company = move.company_id
            automaticos = (
                company.currency_exchange_journal_id | company.tax_cash_basis_journal_id
            )
            if move.journal_id in automaticos or move.tax_cash_basis_origin_move_id:
                continue
            tecnicas = contas_tecnicas(self.env, company)
            saida = move.move_type in ("in_invoice", "in_refund", "in_receipt")
            for line in move.line_ids:
                if line.display_type != "product":
                    continue
                if not precisa_justificativa(line.account_id, tecnicas):
                    continue
                falta = []
                if not line.split_justificativa_id:
                    falta.append("justificativa")
                if saida and not line.split_contrato:
                    falta.append("contrato")
                if saida and not line.split_servico_ids:
                    falta.append("serviço")
                if falta:
                    faltando.append(
                        f"- {move.name or move.ref or 'Rascunho'}: "
                        f"{line.account_id.display_name} "
                        f"({line.name or 'sem rótulo'}): " + ", ".join(falta)
                    )
        if faltando:
            raise UserError(_("Preencha antes de lançar:\n") + "\n".join(faltando[:20]))
