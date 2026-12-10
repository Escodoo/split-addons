# pylint: disable=consider-merging-classes-inherited
"""Plano de contas unificado da SplitUS e da SplitCA (aprovado em 12/11/2026).

- Mesmo código e nome para o mesmo conceito nas duas empresas.
- Contas bancárias: código próprio por empresa (1021xx SplitUS, 1022xx SplitCA).
- Exceções: GST/QST, retenções da CRA/RQ e impostos do Canadá; Texas Franchise,
  EIDL e impostos da folha dos EUA. Patrimônio: as contas existem nas duas, cada
  empresa usa as da sua forma jurídica (as outras ficam obsoletas nela).
- Contas entre empresas do grupo: 222200 Due to Split Group Companies (SplitUS e
  SplitCA, conta a pagar dos cadastros das empresas do grupo) e 112300 Clientes -
  empresas do grupo (SplitBR, conta a receber dos cadastros da SplitUS/SplitCA).
- 3.01.01.01.01.05 (revenda de mercadorias) fica obsoleta nas SplitBR.

Mudar código ou nome não mexe nos lançamentos; nada é apagado (obsoleta = some
das listas). Roda no _register_hook da atualização (ver fase3_empresas) e pode
rodar de novo: o que já está no lugar é mantido.
"""

import logging
import re

from odoo import models

from .budget_importar import EMPRESAS_BR

_logger = logging.getLogger(__name__)

PARAM_PLANOS = "split_financeiro.unificar_planos"

# (código final, nome final, tipo, conciliável, GIFI, SplitUS, SplitCA)
# Em cada empresa: None = não existe nela; ("keep",) = já está com o código final;
# ("move", "código hoje") = muda código/nome; ("new",) = criar; ("off",) = criar
# obsoleta.
K, N, obj = ("keep",), ("new",), ("off",)


def M(codigo):
    return ("move", codigo)


PLANO = [
    # Contas bancárias: código próprio por empresa
    (
        "102101",
        "Bank of America 3026 - Split USA",
        "asset_cash",
        False,
        None,
        M("101405"),
        None,
    ),
    ("102102", "Wise USD - Split USA", "asset_cash", False, None, M("101406"), None),
    ("102103", "Wise CAD - Split USA", "asset_cash", False, None, M("101407"), None),
    ("102104", "Wise EUR - Split USA", "asset_cash", False, None, M("101408"), None),
    (
        "102201",
        "Desjardins PCA - Split Canada",
        "asset_cash",
        False,
        "1000",
        None,
        M("101101"),
    ),
    (
        "102202",
        "Desjardins Investment TS1 - Split Canada",
        "asset_cash",
        False,
        "1000",
        None,
        M("101102"),
    ),
    (
        "102203",
        "Desjardins Qualifying Share SHR - Split Canada",
        "asset_cash",
        False,
        "1000",
        None,
        M("101103"),
    ),
    (
        "102204",
        "Wise CAD - Split Canada",
        "asset_cash",
        False,
        "1000",
        None,
        M("101404"),
    ),
    (
        "102205",
        "Wise USD - Split Canada",
        "asset_cash",
        False,
        "1000",
        None,
        M("101405"),
    ),
    (
        "102206",
        "Wise EUR - Split Canada",
        "asset_cash",
        False,
        "1000",
        None,
        M("101406"),
    ),
    # Técnicas de conciliação
    (
        "101900",
        "Liquidity Transfer",
        "asset_current",
        True,
        None,
        M("101701"),
        M("111101"),
    ),
    (
        "101901",
        "Bank Suspense Account",
        "asset_current",
        False,
        None,
        M("101402"),
        M("111312"),
    ),
    (
        "101902",
        "Outstanding Receipts",
        "asset_current",
        True,
        None,
        M("101403"),
        M("111313"),
    ),
    (
        "101903",
        "Outstanding Payments",
        "asset_current",
        True,
        None,
        M("101404"),
        M("111314"),
    ),
    # Ativo
    ("112110", "Accounts Receivable", "asset_receivable", True, "1060", M("121000"), K),
    ("118100", "GST receivable", "asset_current", False, "1483", None, K),
    ("118200", "QST receivable", "asset_current", False, "1483", None, M("118200")),
    ("130100", "Prepaid Expenses", "asset_prepayments", False, "1484", M("128000"), K),
    (
        "150100",
        "Machinery, Equipment, Furniture and Fixtures",
        "asset_fixed",
        False,
        "1740",
        M("152200"),
        K,
    ),
    (
        "150900",
        "Accumulated Amortization - Equipment",
        "asset_fixed",
        False,
        "1741",
        M("159100"),
        K,
    ),
    (
        "171100",
        "Loan to Partner / Due from Shareholder",
        "asset_non_current",
        False,
        "1300",
        M("171100"),
        N,
    ),
    # Passivo
    ("201100", "Credit Card", "liability_credit_card", False, "2707", M("201100"), N),
    ("216100", "Salaries Payable", "liability_current", True, "2960", M("230000"), K),
    (
        "216200",
        "Source Deductions Payable - CRA",
        "liability_current",
        True,
        "2960",
        None,
        K,
    ),
    (
        "216300",
        "Source Deductions Payable - Revenu Quebec",
        "liability_current",
        True,
        "2960",
        None,
        K,
    ),
    (
        "216400",
        "Employee Payroll Taxes Payable",
        "liability_current",
        True,
        None,
        M("230100"),
        None,
    ),
    (
        "216500",
        "Employer Payroll Taxes Payable",
        "liability_current",
        True,
        None,
        M("230200"),
        None,
    ),
    (
        "218100",
        "Penalties and Interest Payable - CRA/RQ",
        "liability_current",
        True,
        "2960",
        None,
        K,
    ),
    (
        "221110",
        "Accounts Payable",
        "liability_payable",
        True,
        "2620",
        M("211000"),
        M("221110"),
    ),
    (
        "222200",
        "Due to Split Group Companies",
        "liability_payable",
        True,
        "2620",
        N,
        M("222200"),
    ),
    ("231000", "GST to pay", "liability_current", False, "2680", None, K),
    ("232000", "QST to pay", "liability_current", False, "2680", None, M("232000")),
    ("240100", "Income Tax Payable", "liability_current", True, "2680", None, K),
    (
        "240200",
        "State Franchise Tax Payable (Texas)",
        "liability_current",
        False,
        None,
        M("241100"),
        None,
    ),
    (
        "260100",
        "Loan from Partner / Due to Shareholder",
        "liability_current",
        True,
        "2780",
        M("281100"),
        M("260100"),
    ),
    ("291100", "BOA EIDL Loan", "liability_non_current", False, None, K, None),
    # Patrimônio: existem nas duas; cada empresa usa as da sua forma jurídica
    ("300100", "Common Shares", "equity", False, "3500", obj, K),
    ("310100", "Partners Capital Contributions", "equity", False, None, K, obj),
    ("310200", "Partners Draws and Distributions", "equity", False, None, K, obj),
    ("320100", "Retained Earnings", "equity", False, "3600", N, K),
    (
        "999999",
        "Undistributed Profits/Losses",
        "equity_unaffected",
        False,
        None,
        K,
        M("322000"),
    ),
    # Receitas
    ("400000", "Service Income", "income", False, "8000", K, K),
    (
        "440100",
        "Interest and Dividend Income",
        "income_other",
        False,
        "8090",
        M("911100"),
        K,
    ),
    ("441000", "Foreign Exchange Gain", "income_other", False, "8231", K, M("423100")),
    ("442000", "Cash Difference Gain", "income_other", False, None, K, M("999001")),
    ("460100", "Other Revenue", "income_other", False, "8230", M("450000"), K),
    ("460200", "Credit Card Rewards", "income_other", False, "8230", M("911200"), N),
    ("470100", "Gain/Loss on Sale of Assets", "income_other", False, "8210", K, N),
    # Custos e despesas
    (
        "510100",
        "Subcontractors - Cost of Services",
        "expense_direct_cost",
        False,
        "9110",
        K,
        K,
    ),
    ("610100", "Guaranteed Payments to Partners", "expense", False, "9060", K, N),
    ("610200", "Salaries and Wages", "expense", False, "9060", K, K),
    (
        "610300",
        "Employer Payroll Taxes and Contributions",
        "expense",
        False,
        "9060",
        M("610300"),
        M("610300"),
    ),
    ("610400", "Payroll Service Fees", "expense", False, "8860", M("650500"), K),
    ("640100", "Advertising and Promotion", "expense", False, "8520", K, K),
    ("640200", "Bank Service Charges", "expense", False, "8715", K, K),
    ("640300", "Legal and Professional Fees", "expense", False, "8860", K, K),
    ("640400", "Software and Subscriptions", "expense", False, "9150", K, K),
    ("640500", "Telephone and Internet", "expense", False, "9225", K, K),
    ("640600", "Rent", "expense", False, "8910", M("612000"), K),
    ("640700", "Insurance", "expense", False, "8690", M("640700"), K),
    ("640800", "Travel and Transportation", "expense", False, "9200", K, K),
    ("640900", "Meals and Entertainment", "expense", False, "8523", M("640900"), K),
    (
        "640910",
        "Entertainment (Non-deductible)",
        "expense",
        False,
        "8523",
        M("650100"),
        N,
    ),
    ("641000", "Supplies", "expense", False, "9130", M("640600"), K),
    ("641100", "Utilities", "expense", False, "9220", N, K),
    ("641200", "Postage and Delivery", "expense", False, "9275", N, K),
    (
        "641300",
        "Business Taxes, Licences and Memberships",
        "expense",
        False,
        "8760",
        M("630100"),
        K,
    ),
    ("641400", "Equipment (expensed)", "expense", False, "9130", M("611000"), N),
    ("641500", "Repairs and Maintenance", "expense", False, "8960", M("620200"), N),
    ("641600", "Education and Training", "expense", False, "8876", M("650200"), N),
    ("641700", "Home Office Reimbursement", "expense", False, "8910", M("650300"), N),
    ("641800", "Materials", "expense", False, "9130", M("650400"), N),
    ("642000", "Cash Difference Loss", "expense", False, None, K, M("999002")),
    ("642100", "Interest Expense", "expense", False, "8710", M("630200"), N),
    ("642200", "Bad Debts", "expense", False, "8590", M("630400"), N),
    (
        "650100",
        "Amortization of Tangible Assets",
        "expense_depreciation",
        False,
        "8670",
        M("630300"),
        K,
    ),
    ("660100", "Penalties and Interest - CRA/RQ", "expense", False, "9985", None, K),
    (
        "661000",
        "Foreign Exchange Loss",
        "expense",
        False,
        "8231",
        M("641000"),
        M("522100"),
    ),
    ("670100", "Current Income Taxes", "expense", False, "9990", None, K),
    ("999100", "Ask My Accountant (To Classify)", "asset_current", True, None, K, N),
]

OBSOLETAS = {
    "US": [
        "101000",
        "101300",
        "101401",
        "101501",
        "110100",
        "110200",
        "110300",
        "110400",
        "110500",
        "121100",
        "131000",
        "132000",
        "132100",
        "141000",
        "151000",
        "152100",
        "191000",
        "201000",
        "211100",
        "212000",
        "251000",
        "252000",
        "291000",
        "301000",
        "302000",
        "461100",
        "500000",
        "600000",
        "620000",
        "620100",
        "630000",
        "911300",
        "961000",
        "962000",
    ],
    "CA": [
        "112100",
        "112113",
        "112120",
        "112130",
        "112131",
        "112132",
        "112133",
        "112140",
        "112150",
        "112160",
        "112210",
        "112220",
        "112230",
        "118300",
        "118400",
        "118500",
        "221120",
        "221130",
        "221200",
        "221201",
        "221202",
        "221203",
        "221204",
        "221205",
        "221206",
        "221207",
        "221208",
        "221209",
        "221210",
        "221211",
        "222100",
        "222300",
        "233000",
        "234000",
        "235000",
    ],
}
OBSOLETAS_BR = ["3.01.01.01.01.05"]
CLIENTES_GRUPO_BR = ("112300", "Clientes - empresas do grupo")
NOMES_EXTERIOR = ("SPLIT STUDIO INTERNATIONAL", "SPLIT STUDIO CANADA")


def _digitos(texto):
    return re.sub(r"\D", "", texto or "")


def _nome_norm(texto):
    return re.sub(r"[^A-Z0-9 ]", "", (texto or "").upper())


class ResCompany(models.Model):
    _inherit = "res.company"

    # ------------------------------------------------------------------
    def _split_unificar_planos(self):
        rel = []
        Empresa = self.sudo().with_context(active_test=False)
        exterior = {}
        for empresa in Empresa.search([("chart_template", "!=", False)]):
            pais = empresa.country_id.code
            if pais in ("US", "CA") and pais not in exterior:
                exterior[pais] = empresa
        for pais, empresa in exterior.items():
            try:
                with self.env.cr.savepoint():
                    rel.extend(self._split_aplicar_plano(empresa, pais))
            except Exception as e:
                _logger.exception("Split planos: falha em %s", empresa.name)
                rel.append(f"{empresa.name}: ERRO — {e}")
        try:
            with self.env.cr.savepoint():
                self._split_preencher_cadastros_oficiais()
                rel.extend(self._split_contas_grupo(exterior))
                rel.extend(self._split_arquivar_sobras_do_grupo())
        except Exception as e:
            _logger.exception("Split planos: falha nas contas do grupo")
            rel.append(f"Contas do grupo: ERRO — {e}")
        return rel

    def _split_conta(self, empresa, codigo):
        Conta = self.env["account.account"].sudo().with_company(empresa)
        return Conta.search(
            [("company_ids", "in", empresa.id), ("code", "=", codigo)], limit=1
        )

    def _split_nomear(self, conta, nome):
        for lang in ("en_US", "pt_BR"):
            if self.env["res.lang"]._lang_get(lang):
                conta.with_context(lang=lang).name = nome

    def _split_aplicar_plano(self, empresa, pais):  # noqa: C901
        Conta = self.env["account.account"].sudo().with_company(empresa)
        Linha = self.env["account.move.line"].sudo()
        coluna = 5 if pais == "US" else 6
        canada = self.env["split.canada.setup"]
        criadas = movidas = ajustadas = conflitos = 0
        avisos = []

        # 1) Contas que mudam de código: primeiro para um código provisório,
        # depois para o final (um código final pode estar com outra conta que também
        # muda).
        # Rodando de novo: conta que já está no código final (com o nome final) não se
        # mexe.
        finais = {linha[0]: linha[1] for linha in PLANO if linha[coluna]}
        mover = []
        for linha in PLANO:
            acao = linha[coluna]
            if not (acao and acao[0] == "move" and acao[1] != linha[0]):
                continue
            no_lugar = self._split_conta(empresa, linha[0])
            if no_lugar and no_lugar.name == linha[1]:
                continue
            conta = self._split_conta(empresa, acao[1])
            if not conta or (acao[1] in finais and conta.name == finais[acao[1]]):
                continue
            mover.append((conta, linha))
        for conta, linha in mover:
            conta.code = f"TMP{linha[0]}"
        for conta, linha in mover:
            ocupante = self._split_conta(empresa, linha[0])
            if ocupante and ocupante != conta:
                original = linha[coluna][1]
                conflitos += 1
                avisos.append(
                    f'código {linha[0]} já é de "{ocupante.name}"; '
                    f'"{conta.name}" ficou em {original}'
                )
                conta.code = original
                continue
            conta.code = linha[0]
            movidas += 1

        # 2) Nome, tipo, situação e GIFI de todas as contas do plano; cria as que
        # faltam.
        for codigo, nome, tipo, conciliavel, gifi, us, ca in PLANO:
            acao = us if pais == "US" else ca
            if not acao:
                continue
            conta = self._split_conta(empresa, codigo)
            obsoleta = acao[0] == "off"
            if not conta:
                if acao[0] not in ("new", "off"):
                    avisos.append(f"{codigo} {nome}: não encontrada")
                    continue
                conta = Conta.create(
                    {
                        "code": codigo,
                        "name": nome,
                        "account_type": tipo,
                        "reconcile": conciliavel,
                        "deprecated": obsoleta,
                        "tag_ids": [(6, 0, [])],
                        "company_ids": [(6, 0, [empresa.id])],
                    }
                )
                self._split_nomear(conta, nome)
                criadas += 1
            else:
                vals = {}
                if conta.name != nome:
                    self._split_nomear(conta, nome)
                    ajustadas += 1
                if conta.deprecated != obsoleta:
                    vals["deprecated"] = obsoleta
                sem_lancamentos = not Linha.search_count(
                    [("account_id", "=", conta.id)], limit=1
                )
                if sem_lancamentos and conta.account_type != tipo:
                    vals["account_type"] = tipo
                if (
                    sem_lancamentos
                    and conta.reconcile != conciliavel
                    and tipo not in ("asset_receivable", "liability_payable")
                ):
                    vals["reconcile"] = conciliavel
                if vals:
                    conta.write(vals)
            # Conta criada por nós: o Odoo copia as etiquetas da conta de código
            # vizinho;
            # ficam só as certas (o GIFI, no Canadá).
            if acao[0] in ("new", "off"):
                certas = (
                    canada._etiqueta(gifi)
                    if (pais == "CA" and gifi)
                    else self.env["account.account.tag"]
                )
                if conta.tag_ids != certas:
                    conta.tag_ids = [(6, 0, certas.ids)]
            elif pais == "CA" and gifi:
                canada._marcar(conta, gifi)

        # 3) Obsoletas (e os impostos que usam essas contas, arquivados)
        obsoletas = Conta
        for codigo in OBSOLETAS[pais]:
            conta = self._split_conta(empresa, codigo)
            if conta and not conta.deprecated:
                obsoletas |= conta
        if obsoletas:
            Imposto = self.env["account.tax"].sudo().with_context(active_test=False)
            impostos = Imposto.search(
                [("company_id", "=", empresa.id), ("active", "=", True)]
            ).filtered(
                lambda t: (
                    t.invoice_repartition_line_ids.account_id
                    | t.refund_repartition_line_ids.account_id
                )
                & obsoletas
            )
            for campo in ("account_sale_tax_id", "account_purchase_tax_id"):
                if campo in empresa._fields and empresa[campo] in impostos:
                    empresa[campo] = False
            if impostos:
                impostos.write({"active": False})
                avisos.append(
                    f"{len(impostos)} impostos arquivados "
                    f"({', '.join(impostos.mapped('name'))})"
                )
            # O Odoo não deixa marcar como obsoleta uma conta citada num imposto, mesmo
            # arquivado: os impostos arquivados deixam de apontar para essas contas.
            Repart = self.env["account.tax.repartition.line"].sudo()
            citadas = Repart.search([("account_id", "in", obsoletas.ids)])
            de_ativos = citadas.filtered(lambda r: r.tax_id.active)
            if de_ativos:
                presas = de_ativos.mapped("account_id")
                obsoletas -= presas
                avisos.append(
                    "ficam ativas por estarem em impostos em uso: "
                    + ", ".join(presas.with_company(empresa).mapped("code"))
                )
            (citadas - de_ativos).write({"account_id": False})
            obsoletas.write({"deprecated": True})
            # Diários de banco/caixa genéricos, sem lançamentos, presos a conta
            # obsoleta: arquivados
            Diario = self.env["account.journal"].sudo()
            for diario in Diario.search(
                [
                    ("company_id", "=", empresa.id),
                    ("type", "in", ("bank", "cash")),
                    ("default_account_id", "in", obsoletas.ids),
                ]
            ):
                if (
                    not self.env["account.move"]
                    .sudo()
                    .search_count([("journal_id", "=", diario.id)], limit=1)
                ):
                    diario.active = False
                    avisos.append(f"diário genérico arquivado: {diario.name}")

        # 4) Contas padrão que apontem para conta obsoleta
        receita = self._split_conta(empresa, "400000")
        custo = self._split_conta(empresa, "510100")
        if "product.category" in self.env:
            for cat in (
                self.env["product.category"].sudo().with_company(empresa).search([])
            ):
                if cat.property_account_income_categ_id.deprecated and receita:
                    cat.property_account_income_categ_id = receita
                if cat.property_account_expense_categ_id.deprecated and custo:
                    cat.property_account_expense_categ_id = custo
        Diario = self.env["account.journal"].sudo().with_context(active_test=False)
        for tipo_diario, padrao in (("sale", receita), ("purchase", custo)):
            for diario in Diario.search(
                [("company_id", "=", empresa.id), ("type", "=", tipo_diario)]
            ):
                if padrao and (
                    not diario.default_account_id
                    or diario.default_account_id.deprecated
                ):
                    diario.default_account_id = padrao

        texto = (
            f"{empresa.name}: plano unificado — {movidas} contas mudaram de código, "
            f"{ajustadas} de nome, {criadas} criadas, {len(obsoletas)} obsoletas"
        )
        if conflitos:
            texto += f", {conflitos} conflitos"
        return [texto + "."] + [f"{empresa.name}: {a}" for a in avisos]

    # ------------------------------------------------------------------
    def _split_parceiros_grupo(self, exterior):
        """Cadastros das empresas do grupo: (brasileiras, exterior)."""
        Parceiro = self.env["res.partner"].sudo().with_context(active_test=False)
        Empresa = self.sudo().with_context(active_test=False)
        cnpjs = {_digitos(e["vat"]) for e in EMPRESAS_BR}
        brasil = Empresa.search([]).filtered(
            lambda e: e.currency_id.name == "BRL"
            and (e.country_id.code or "BR") == "BR"
        )
        cnpjs |= {_digitos(e.vat) for e in brasil if _digitos(e.vat)}
        cnpjs.discard("")
        brs = brasil.mapped("partner_id")
        for p in Parceiro.search(
            ["|", ("vat", "!=", False), ("split_cpf_cnpj", "!=", False)]
        ):
            if _digitos(p.split_cpf_cnpj) in cnpjs or _digitos(p.vat) in cnpjs:
                brs |= p
        brs |= brasil.mapped("split_cadastro_oficial_id")
        ext = Parceiro.browse([e.partner_id.id for e in exterior.values()])
        ext |= Parceiro.browse(
            [e.split_cadastro_oficial_id.id for e in exterior.values()]
        )
        for nome in NOMES_EXTERIOR:
            variantes = {nome, nome.replace("INTERNATIONAL", "INTERNACIONAL")}
            for v in variantes:
                for p in Parceiro.search([("name", "ilike", v.split()[-1])]):
                    if v in _nome_norm(p.name) or v in _nome_norm(p.split_razao_social):
                        ext |= p
        return brs, ext

    def _split_contas_grupo(self, exterior):
        rel = []
        Conta = self.env["account.account"].sudo()
        brs, ext = self._split_parceiros_grupo(exterior)
        Empresa = self.sudo().with_context(active_test=False)
        brasil = Empresa.search([("chart_template", "!=", False)]).filtered(
            lambda e: e.currency_id.name == "BRL"
            and (e.country_id.code or "BR") == "BR"
        )
        # SplitBR: 112300 Clientes - empresas do grupo; 3.01.01.01.01.05 obsoleta
        codigo, nome = CLIENTES_GRUPO_BR
        for empresa in brasil:
            conta = self._split_conta(empresa, codigo)
            if not conta:
                conta = Conta.with_company(empresa).create(
                    {
                        "code": codigo,
                        "name": nome,
                        "account_type": "asset_receivable",
                        "reconcile": True,
                        "tag_ids": [(6, 0, [])],
                        "company_ids": [(6, 0, [empresa.id])],
                    }
                )
                self._split_nomear(conta, nome)
                rel.append(f"{empresa.name}: conta {codigo} {nome} criada.")
            for velho in OBSOLETAS_BR:
                antiga = self._split_conta(empresa, velho)
                if antiga and not antiga.deprecated:
                    antiga.deprecated = True
            proprios = (
                brs.filtered(
                    lambda p: _digitos(p.split_cpf_cnpj or p.vat)
                    == _digitos(empresa.vat)  # noqa: B023
                    and _digitos(empresa.vat)  # noqa: B023
                )
                | empresa.partner_id
                | empresa.split_cadastro_oficial_id
            )
            for p in ext | (brs - proprios):
                if p.with_company(empresa).property_account_receivable_id != conta:
                    p.with_company(empresa).property_account_receivable_id = conta
        # SplitUS / SplitCA: 222200 Due to Split Group Companies
        for empresa in exterior.values():
            conta = self._split_conta(empresa, "222200")
            if not conta:
                continue
            nome_proprio = next(
                (n for n in NOMES_EXTERIOR if n in _nome_norm(empresa.name)), None
            )
            variantes = {
                nome_proprio,
                (nome_proprio or "").replace("INTERNATIONAL", "INTERNACIONAL"),
            } - {None, ""}
            proprios = (
                ext.filtered(
                    lambda p: any(
                        v in _nome_norm(p.name) or v in _nome_norm(p.split_razao_social)
                        for v in variantes  # noqa: B023
                    )
                )
                | empresa.split_cadastro_oficial_id
            )
            for p in brs | (ext - proprios - empresa.partner_id):
                if p.with_company(empresa).property_account_payable_id != conta:
                    p.with_company(empresa).property_account_payable_id = conta
        nomes_br = sorted(
            {
                f"{p.name} [{p.split_cpf_cnpj or p.vat or 'sem CNPJ'}] (id {p.id})"
                for p in brs
            }
        )
        nomes_ext = sorted({f"{p.name} (id {p.id})" for p in ext})
        rel.append(
            f"Cadastros das empresas do grupo no Brasil ({len(nomes_br)}): "
            + "; ".join(nomes_br)
        )
        rel.append(
            f"Cadastros da SplitUS/SplitCA ({len(nomes_ext)}): " + "; ".join(nomes_ext)
        )
        return rel
