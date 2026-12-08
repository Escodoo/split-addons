# pylint: disable=consider-merging-classes-inherited
"""Fatura no modelo da Split ("Invoice - Split").

As instruções de pagamento ficam no cadastro de cada conta bancária
(res.partner.bank); a fatura imprime só os campos preenchidos da conta
escolhida em "Banco destinatário". Conta nova ou dado novo é só cadastro.
"""

from markupsafe import Markup, escape

from odoo import api, fields, models

REPORT_SPLIT = "split_financeiro.report_invoice_split"


def _so_letras_numeros(texto):
    return "".join(c for c in (texto or "").upper() if c.isalnum())


def iban_valido(iban):
    """Conferência padrão do IBAN (ISO 13616): resto da divisão por 97 igual a 1."""
    s = _so_letras_numeros(iban)
    if len(s) < 15 or not s[:2].isalpha() or not s[2:4].isdigit():
        return False
    numero = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(numero) % 97 == 1


PREFIXO_POR_PAIS = {"CA": "SplitCA", "US": "SplitUS", "BR": "SplitBR"}


class ResPartnerBank(models.Model):
    _inherit = "res.partner.bank"

    split_padrao_invoice = fields.Boolean(
        "Padrão nas invoices",
        help='Conta sugerida em "Banco destinatário" nas invoices desta empresa. Se '
        "houver mais de uma "
        "marcada, vale a da mesma moeda da invoice. Dá para trocar em cada invoice.",
    )
    split_beneficiario = fields.Char("Beneficiário (na fatura)")
    split_banco_nome = fields.Char("Nome do banco (na fatura)")
    # Mesmo campo do split_rh (lá vem com o dígito da agência separado, na seção
    # "Banco").
    split_agencia = fields.Char("Agência")
    split_banco_endereco = fields.Char("Endereço do banco")
    split_tipo_conta = fields.Char("Tipo de conta", help="Ex.: Checking, Savings.")
    split_routing = fields.Char("Routing number (ABA)")
    split_swift = fields.Char("SWIFT/BIC")
    split_iban = fields.Char("IBAN")
    split_instituicao = fields.Char("Instituição (Canadá)")
    split_transito = fields.Char("Trânsito (Canadá)")
    split_sort_code = fields.Char("Sort code")
    split_obs = fields.Text("Observação na fatura")

    def _compute_display_name(self):  # pylint: disable=missing-return
        """Na escolha do Banco destinatário: número · nome do diário."""
        super()._compute_display_name()
        diarios = (
            self.env["account.journal"]
            .sudo()
            .search([("bank_account_id", "in", self.ids)])
        )
        nomes = {d.bank_account_id.id: d.name for d in diarios}
        for conta in self:
            if conta.id in nomes:
                conta.display_name = f"{conta.acc_number} · {nomes[conta.id]}"

    def _split_agencia_completa(self):
        """Agência com o dígito (4328-1). O dígito fica em campo
        próprio quando o RH está instalado.
        """
        self.ensure_one()
        agencia = (self.split_agencia or "").strip()
        digito = (
            (self["split_agencia_digito"] or "").strip()
            if "split_agencia_digito" in self._fields
            else ""
        )
        if agencia and digito and not agencia.endswith(f"-{digito}"):
            agencia = f"{agencia}-{digito}"
        return agencia or None

    def _split_linhas_fatura(self):
        """Pares (rótulo, valor) na ordem em que aparecem na fatura."""
        self.ensure_one()
        pares = [
            (
                "Beneficiary",
                self.split_beneficiario or self.acc_holder_name or self.partner_id.name,
            ),
            ("Bank Name", self.split_banco_nome or self.bank_id.name),
            ("Agency number", self._split_agencia_completa()),
            ("Address", self.split_banco_endereco),
            ("Account type", self.split_tipo_conta),
            (
                "Account number",
                self.acc_number
                if _so_letras_numeros(self.acc_number)
                != _so_letras_numeros(self.split_iban)
                else None,
            ),
            ("IBAN", self.split_iban),
            ("Routing number", self.split_routing),
            ("Institution number", self.split_instituicao),
            ("Transit number", self.split_transito),
            ("Sort code", self.split_sort_code),
            ("SWIFT/BIC", self.split_swift or self.bank_id.bic),
        ]
        return [(r, v) for r, v in pares if v]

    def _split_linhas_fatura_agrupadas(self):
        """Linhas da tabela do banco na invoice: Account
        number e Routing number juntos.
        """
        pares = self._split_linhas_fatura()
        rotulos = dict(pares)
        linhas, usados = [], set()
        for rotulo, valor in pares:
            if rotulo in usados:
                continue
            if rotulo == "Account number" and "Routing number" in rotulos:
                linhas.append(
                    [(rotulo, valor), ("Routing number", rotulos["Routing number"])]
                )
                usados.add("Routing number")
            else:
                linhas.append([(rotulo, valor)])
        return linhas


class ResCompany(models.Model):
    _inherit = "res.company"

    split_assinatura = fields.Image(
        "Assinatura (imagem)", max_width=600, max_height=300
    )
    split_assinante = fields.Char("Quem assina as faturas")
    split_cor_clara = fields.Char(
        "Cor clara da invoice",
        default="#f4edf6",
        help="Fundo das caixas claras da Invoice (Split), ex.: #f4edf6. A cor forte é "
        "a cor "
        "principal do layout do documento.",
    )
    split_prefixo_invoice = fields.Char(
        "Prefixo do arquivo da invoice",
        help="Início do nome do PDF (ex.: SplitCA). Em branco: SplitCA, SplitUS ou "
        "SplitBR "
        "conforme o país da empresa.",
    )


class AccountMove(models.Model):
    _inherit = "account.move"

    split_unidade_negocio = fields.Char(
        "Business Unit", help="Unidade de negócio do cliente (ex.: USA)."
    )
    split_contato_nome = fields.Char(
        "Contact Name", help="Contato do cliente, como aparece na fatura."
    )
    # Campo antigo (parcela no topo da fatura). Fica só para a atualização passar:
    # a parcela agora é preenchida na linha. Não aparece em nenhuma tela.
    split_parcela_fatura = fields.Char("Parcela (antigo)")
    split_descricao_servico = fields.Text(
        "Service Provided Description",
        help="Texto que aparece na invoice, ex.: Provision of animation services for "
        'the project "Employment".',
    )

    @api.depends("bank_partner_id", "currency_id", "move_type", "company_id")
    def _compute_partner_bank_id(self):  # pylint: disable=missing-return
        """Fatura de cliente: sugere a conta da empresa na mesma moeda da fatura
        (USD → Wise USD, CAD → Desjardins, EUR → Wise EUR)."""
        super()._compute_partner_bank_id()
        for move in self:
            if (
                move.move_type not in ("out_invoice", "out_refund")
                or move.state != "draft"
            ):
                continue
            padroes = (
                self.env["res.partner.bank"]
                .sudo()
                .search(
                    [
                        ("partner_id", "=", move.company_id.partner_id.id),
                        ("split_padrao_invoice", "=", True),
                    ]
                )
            )
            if padroes:
                mesma = padroes.filtered(
                    lambda c: self._split_moeda_da_conta(c) == move.currency_id  # noqa: B023
                )
                move.partner_bank_id = (mesma or padroes)[0]
                continue
            atual = move.partner_bank_id
            if atual and self._split_moeda_da_conta(atual) == move.currency_id:
                continue
            diarios = self.env["account.journal"].search(
                [
                    ("company_id", "=", move.company_id.id),
                    ("type", "=", "bank"),
                    ("bank_account_id", "!=", False),
                ]
            )
            mesma = diarios.filtered(
                lambda d: (d.currency_id or d.company_id.currency_id)
                == move.currency_id  # noqa: B023
            )
            if mesma:
                move.partner_bank_id = mesma[0].bank_account_id

    def _split_moeda_da_conta(self, conta):
        diario = self.env["account.journal"].search(
            [("bank_account_id", "=", conta.id)], limit=1
        )
        return (
            (diario.currency_id or diario.company_id.currency_id) if diario else False
        )

    def _split_rotulo_fiscal(self):
        """Nome do número fiscal da empresa na invoice, pelo país."""
        return {"US": "EIN", "CA": "GST/HST", "BR": "CNPJ"}.get(
            self.company_id.country_id.code, "Tax ID"
        )

    def _split_pais_ingles(self, pais):
        if not pais:
            return ""
        if pais.code == "US":
            return "USA"
        return pais.with_context(lang="en_US").name

    def split_nome_arquivo_invoice(self):
        """SplitCA x
        Client_2027.01.15_2027-JAN-0001_Cliente_26-ACE-EMP-SERIE_USD
        19,882.00
        """
        self.ensure_one()
        empresa = self.company_id
        prefixo = empresa.split_prefixo_invoice or PREFIXO_POR_PAIS.get(
            empresa.country_id.code, empresa.name or "Split"
        )
        data = self.invoice_date.strftime("%Y.%m.%d") if self.invoice_date else "draft"
        numero = self.split_numero_documento().replace("/", "-") or "draft"
        budgets = []
        for linha in self.invoice_line_ids.filtered(
            lambda lin: lin.display_type == "product"
        ):
            for nome in linha.split_budgets_linha():
                if nome not in budgets:
                    budgets.append(nome)
        valor = f"{self.currency_id.name} {self.amount_total:,.2f}"
        partes = [
            f"{prefixo} x Client",
            data,
            numero,
            self.partner_id.name or "",
            "+".join(budgets),
            valor,
        ]
        nome = "_".join(p for p in partes if p)
        return "".join("-" if c in '\\/:*?"<>|' else c for c in nome)


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _split_contexto(self, report_ref):
        """Invoice (Split): documento inteiro em inglês (datas,
        números, layout) e moeda por código.
        """
        relatorio = self._get_report(report_ref)
        if relatorio.report_name != REPORT_SPLIT:
            return self
        Idioma = self.env["res.lang"].sudo()
        if not Idioma._lang_get("en_US"):
            Idioma._activate_lang("en_US")
        return self.with_context(lang="en_US", split_moeda_codigo=True)

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        return super(
            IrActionsReport, self._split_contexto(report_ref)
        )._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

    def _render_qweb_html(self, report_ref, docids, data=None):
        return super(
            IrActionsReport, self._split_contexto(report_ref)
        )._render_qweb_html(report_ref, docids, data=data)


class IrQwebFieldMonetary(models.AbstractModel):
    """No Invoice (Split): valor com o código da moeda (USD 19,882.00)."""

    _inherit = "ir.qweb.field.monetary"

    @api.model
    def value_to_html(self, value, options):
        moeda = options.get("display_currency")
        if (
            not self.env.context.get("split_moeda_codigo")
            or not moeda
            or options.get("from_currency")
        ):
            return super().value_to_html(value, options)
        lang = self.user_lang()
        texto = lang.format(
            f"%.{moeda.decimal_places}f", moeda.round(value), grouping=True
        )
        return Markup(f"{escape(moeda.name)}\N{NO-BREAK SPACE}{escape(texto)}")


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    split_servico = fields.Text(
        "Service Provided Description",
        help="Descrição do serviço na invoice, ex.: Provision of animation services "
        'for the project "Employment".',
    )

    def split_budgets_linha(self):
        """Nomes dos budgets do analítico da linha (plano Budgets)."""
        self.ensure_one()
        if self.split_parcela_id:
            return [self.split_parcela_id.sudo().budget_id.name]
        planos = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "ilike", "budget")])
        )
        nomes = []
        for chave in self.analytic_distribution or {}:
            for id_conta in str(chave).split(","):
                conta = (
                    self.env["account.analytic.account"]
                    .sudo()
                    .browse(int(id_conta))
                    .exists()
                )
                if (
                    conta
                    and (not planos or conta.root_plan_id in planos)
                    and conta.name not in nomes
                ):
                    nomes.append(conta.name)
        return nomes

    def split_projetos_linha(self):
        """Nome do projeto de cada budget da linha (campo Projeto do budget; sem ele, o
        nome do budget).
        Com parcela do projeto, vale o projeto da parcela (no envio ao Brasil o
        analítico é IGNORAR)."""
        self.ensure_one()
        if self.split_parcela_id:
            conta = self.split_parcela_id.sudo().budget_id
            return [conta.split_projeto or conta.name]
        planos = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "ilike", "budget")])
        )
        nomes = []
        for chave in self.analytic_distribution or {}:
            for id_conta in str(chave).split(","):
                conta = (
                    self.env["account.analytic.account"]
                    .sudo()
                    .browse(int(id_conta))
                    .exists()
                )
                if conta and (not planos or conta.root_plan_id in planos):
                    nome = conta.split_projeto or conta.name
                    if nome not in nomes:
                        nomes.append(nome)
        return nomes
