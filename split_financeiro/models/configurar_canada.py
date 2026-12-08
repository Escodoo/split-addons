# pylint: disable=consider-merging-classes-inherited
"""Configuração da Split Studio Canada INC.

Roda sobre o pacote do Canadá já instalado na empresa (plano genérico + GST/QST):
- cria as contas usadas pela Split Canada, com os mesmos códigos da LLC quando
  o conceito é o mesmo, e marca cada uma com o código GIFI (etiqueta), para o
  balanço e o resultado saírem no formato do T2;
- marca com GIFI também as contas que o pacote criou e que ficam (a receber,
  a pagar, impostos);
- deixa obsoletas as contas do plano genérico que não serão usadas (somem das
  listas de escolha; nada é apagado);
- cria os diários da Desjardins (PCA, TS 1, SHR) e da Wise (CAD, USD, EUR).
Pode ser executada de novo: o que já existe é mantido.
"""

import re
from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .account_reconcile_model import preencher_regras_padrao

# (código, nome, tipo, conciliável, GIFI, moeda): as contas da Split Canada vêm do
# plano unificado com a SplitUS (fase3_planos.PLANO), para rodar de novo sem estragar
# nada.
from .fase3_planos import PLANO as _PLANO  # noqa: E402

_MOEDAS = {"102205": "USD", "102206": "EUR"}
CONTAS = [
    (cod, nome, tipo, conc, gifi, _MOEDAS.get(cod))
    for cod, nome, tipo, conc, gifi, _us, ca in _PLANO
    if ca and ca[0] != "off"
]

# GIFI das contas técnicas que o pacote cria (achadas pelo tipo).
GIFI_POR_TIPO = {
    "asset_receivable": "1060",
    "liability_payable": "2620",
}

NOMES_GIFI = {
    "1000": "Cash and deposits",
    "1060": "Accounts receivable",
    "1483": "Taxes recoverable/refundable",
    "1484": "Prepaid expenses",
    "1740": "Machinery, equipment, furniture and fixtures",
    "1741": "Accum amort - machinery/equip/furn/fixtures",
    "2620": "Amounts payable and accrued liabilities",
    "2680": "Taxes payable",
    "2707": "Credit card loans",
    "2780": "Due to shareholder(s)/director(s)",
    "2960": "Other current liabilities",
    "3500": "Common shares",
    "3600": "Retained earnings/deficit",
    "8000": "Trade sales of goods and services",
    "8090": "Investment revenue",
    "8230": "Other revenue",
    "8231": "Foreign exchange gain/loss",
    "8520": "Advertising and promotion",
    "8523": "Meals and entertainment",
    "8670": "Amortization of tangible assets",
    "8690": "Insurance",
    "8715": "Bank charges",
    "8760": "Business taxes, licences and memberships",
    "8860": "Professional fees",
    "8876": "Training expense",
    "8910": "Rental",
    "9060": "Salaries and wages",
    "9110": "Sub-contracts",
    "9130": "Supplies",
    "9150": "Computer-related expenses",
    "9200": "Travel expenses",
    "9220": "Utilities",
    "9225": "Telephone and telecommunications",
    "9275": "Delivery, freight and express",
    "9985": "Unusual items",
    "9990": "Current income taxes",
    "1300": "Due from shareholder(s)/director(s)",
    "8210": "Realized gains/losses on disposal of assets",
    "8590": "Bad debt expense",
    "8710": "Interest and bank charges",
    "8960": "Repairs and maintenance",
}

# (nome, código curto, conta, prefixo, número da conta, seção Desjardins, moeda, usa
# modelo Wise)
DIARIOS = [
    (
        "Desjardins PCA 100655 - Split Canada",
        "DPCA",
        "102201",
        "DESJ-PCA",
        "100655",
        "PCA",
        None,
        False,
    ),
    (
        "Desjardins Investimento TS1 - Split Canada",
        "DTS1",
        "102202",
        "DESJ-TS1",
        None,
        "TS1",
        None,
        False,
    ),
    (
        "Desjardins Cota SHR - Split Canada",
        "DSHR",
        "102203",
        "DESJ-SHR",
        None,
        "SHR",
        None,
        False,
    ),
    (
        "Wise CAD - Split Canada",
        "WICAD",
        "102204",
        "WISE-CAD-CA",
        "200117045078",
        None,
        None,
        True,
    ),
    (
        "Wise USD - Split Canada",
        "WIUSD",
        "102205",
        "WISE-USD-CA",
        "212055254907",
        None,
        "USD",
        True,
    ),
    (
        "Wise EUR - Split Canada",
        "WIEUR",
        "102206",
        "WISE-EUR-CA",
        "BE35905531145937",
        None,
        "EUR",
        True,
    ),
]
FOLIO_DESJARDINS = "100655"

# Regras de conciliação da Desjardins: (nome, texto no histórico, conta, justificativa,
# diário)
REGRAS = [
    (
        "Desjardins - Fixed service charges",
        "Fixed service charges",
        "640200",
        "TARIFA BANCÁRIA",
        "DPCA",
    ),
    (
        "Desjardins - Funds transfer charges",
        "FUNDS TRANSFER CHARGES",
        "640200",
        "TARIFA BANCÁRIA",
        "DPCA",
    ),
    ("Desjardins - Interest on TS", "Interest on TS", "440100", "RECEITAS", "DTS1"),
    ("Desjardins - Dividend", "Dividend", "440100", "RECEITAS", "DTS1"),
]
QST_CANADA = "1231744955TQ0001"
GST_CANADA = "761674225RT0001"


class ResCompany(models.Model):
    _inherit = "res.company"

    split_qst = fields.Char("Número do QST (Québec)")
    split_idioma_fatura = fields.Selection(
        "_split_idiomas",
        "Idioma das faturas",
        help="As faturas desta empresa saem sempre neste idioma, qualquer que seja "
        "o idioma do cadastro do cliente. Em branco, usa o idioma do cliente.",
    )

    @api.model
    def _split_idiomas(self):
        return self.env["res.lang"].get_installed()


class AccountMove(models.Model):
    _inherit = "account.move"

    def _get_report_lang(self):
        idioma = self.company_id.split_idioma_fatura
        if idioma:
            return idioma
        original = getattr(super(), "_get_report_lang", None)
        return original() if original else (self.partner_id.lang or self.env.lang)


class SplitCanadaSetup(models.TransientModel):
    _name = "split.canada.setup"
    _description = "Configurar Split Canada"

    company_id = fields.Many2one(
        "res.company", "Empresa", required=True, default=lambda self: self.env.company
    )
    resultado = fields.Text(readonly=True)

    def _etiqueta(self, gifi):
        Tag = self.env["account.account.tag"]
        nome = f"GIFI {gifi} {NOMES_GIFI.get(gifi, '')}".strip()
        tag = Tag.search(
            [("name", "=like", f"GIFI {gifi}%"), ("applicability", "=", "accounts")],
            limit=1,
        )
        return tag or Tag.create(
            {
                "name": nome,
                "applicability": "accounts",
                "country_id": self.env.ref("base.ca").id,
            }
        )

    def _marcar(self, conta, gifi):
        tag = self._etiqueta(gifi)
        antigas = conta.tag_ids.filtered(
            lambda t: t.name.startswith("GIFI ") and t != tag
        )
        conta.write({"tag_ids": [(3, t.id) for t in antigas] + [(4, tag.id)]})

    def action_configurar(self):  # noqa: C901
        self.ensure_one()
        empresa = self.company_id
        if empresa.currency_id.name != "CAD":
            raise UserError(
                _("A empresa escolhida não está em CAD. Confira se é a Split Canada.")
            )
        if not empresa.chart_template:
            raise UserError(
                _(
                    "Instale antes o pacote do Canadá: Faturamento → Configuração → "
                    "Configurações → Localização fiscal."
                )
            )
        Conta = self.env["account.account"].with_company(empresa)
        dominio_empresa = [("company_ids", "in", empresa.id)]
        rel = []

        # 1. Contas da Split Canada
        nossas = self.env["account.account"]
        for codigo, nome, tipo, conciliavel, gifi, moeda in CONTAS:
            conta = Conta.search(dominio_empresa + [("code", "=", codigo)], limit=1)
            if not conta:
                vals = {
                    "code": codigo,
                    "name": nome,
                    "account_type": tipo,
                    "reconcile": conciliavel,
                    "company_ids": [(6, 0, [empresa.id])],
                }
                if moeda:
                    vals["currency_id"] = self.env.ref(f"base.{moeda}").id
                conta = Conta.create(vals)
                rel.append(f"Conta criada: {codigo} {nome} (GIFI {gifi or '-'})")
            if gifi:
                self._marcar(conta, gifi)
            nossas |= conta

        # 2. Contas técnicas do pacote que ficam: GIFI nelas também
        for tipo, gifi in GIFI_POR_TIPO.items():
            for conta in Conta.search(dominio_empresa + [("account_type", "=", tipo)]):
                self._marcar(conta, gifi)
                nossas |= conta
        impostos = self.env["account.tax"].search([("company_id", "=", empresa.id)])
        contas_impostos = impostos.mapped(
            "invoice_repartition_line_ids.account_id"
        ) | impostos.mapped("refund_repartition_line_ids.account_id")
        for conta in contas_impostos:
            ativo = conta.account_type.startswith("asset")
            self._marcar(conta, "1483" if ativo else "2680")
        rel.append(
            f"GIFI marcado em {len(contas_impostos)} contas de impostos (GST/QST)."
        )
        for campo, gifi in (
            ("income_currency_exchange_account_id", "8231"),
            ("expense_currency_exchange_account_id", "8231"),
        ):
            conta = empresa[campo]
            if conta:
                self._marcar(conta, gifi)

        # 3. Diários
        Diario = self.env["account.journal"].with_company(empresa)
        modelo_wise = (
            self.env["account.statement.import.sheet.mapping"].search(
                [("name", "ilike", "wise")], limit=1
            )
            if "account.statement.import.sheet.mapping" in self.env
            else False
        )
        for nome, codigo, conta_cod, prefixo, numero, secao, moeda, wise in DIARIOS:
            diario = Diario.search(
                [("company_id", "=", empresa.id), ("code", "=", codigo)], limit=1
            )
            conta = Conta.search(dominio_empresa + [("code", "=", conta_cod)], limit=1)
            if not diario:
                vals = {
                    "name": nome,
                    "code": codigo,
                    "type": "bank",
                    "company_id": empresa.id,
                    "default_account_id": conta.id,
                    "split_prefixo": prefixo,
                }
                if moeda:
                    vals["currency_id"] = self.env.ref(f"base.{moeda}").id
                if numero:
                    vals["bank_acc_number"] = numero
                diario = Diario.create(vals)
                rel.append(f"Diário criado: {nome}")
            extra = {}
            if secao:
                extra.update(
                    split_desjardins_folio=FOLIO_DESJARDINS,
                    split_desjardins_secao=secao,
                )
            if wise:
                extra["split_extrato_decrescente"] = True
                if modelo_wise and not diario.split_sheet_mapping_id:
                    extra["split_sheet_mapping_id"] = modelo_wise.id
            if extra:
                diario.write(extra)
            nossas |= diario.default_account_id

        # 4. Obsoletas: contas do plano genérico que não vamos usar
        em_uso = nossas | contas_impostos
        for campo in (
            "income_currency_exchange_account_id",
            "expense_currency_exchange_account_id",
            "account_journal_suspense_account_id",
            "transfer_account_id",
            "default_cash_difference_income_account_id",
            "default_cash_difference_expense_account_id",
            "account_journal_early_pay_discount_gain_account_id",
            "account_journal_early_pay_discount_loss_account_id",
        ):
            if campo in empresa._fields and empresa[campo]:
                em_uso |= empresa[campo]
        em_uso |= Diario.search([("company_id", "=", empresa.id)]).mapped(
            "default_account_id"
        )
        # Contas padrão das categorias de produto (usadas quando a linha tem produto).
        if "product.category" in self.env:
            categorias = self.env["product.category"].with_company(empresa).search([])
            for campo in (
                "property_account_income_categ_id",
                "property_account_expense_categ_id",
            ):
                if campo in categorias._fields:
                    em_uso |= categorias.mapped(campo)
        manter_tipos = (
            "asset_receivable",
            "liability_payable",
            "equity_unaffected",
            "off_balance",
        )
        obsoletas = 0
        for conta in Conta.search(dominio_empresa + [("deprecated", "=", False)]):
            if conta in em_uso or conta.account_type in manter_tipos:
                continue
            if self.env["account.move.line"].search_count(
                [("account_id", "=", conta.id)], limit=1
            ):
                continue
            conta.deprecated = True
            obsoletas += 1
        rel.append(
            f"{obsoletas} contas do plano genérico marcadas como obsoletas "
            "(somem das listas; dá para reativar)."
        )

        # 5. Diários de venda e compra: conta padrão
        for tipo, codigo in (("sale", "400000"), ("purchase", "510100")):
            conta = Conta.search(dominio_empresa + [("code", "=", codigo)], limit=1)
            for diario in Diario.search(
                [("company_id", "=", empresa.id), ("type", "=", tipo)]
            ):
                if conta and diario.default_account_id != conta:
                    antiga = diario.default_account_id
                    diario.default_account_id = conta
                    rel.append(
                        f"Diário {diario.name}: conta padrão agora {conta.code} "
                        f"{conta.name}"
                    )
                    if (
                        antiga
                        and not antiga.deprecated
                        and antiga not in nossas
                        and not self.env["account.move.line"].search_count(
                            [("account_id", "=", antiga.id)], limit=1
                        )
                    ):
                        antiga.deprecated = True

        # 6. Imposto padrão nas compras: nenhum (marca-se só quando o documento tem
        # GST/QST)
        if (
            "account_purchase_tax_id" in empresa._fields
            and empresa.account_purchase_tax_id
        ):
            rel.append(
                f"Imposto padrão nas compras removido "
                f"({empresa.account_purchase_tax_id.name})."
            )
            empresa.account_purchase_tax_id = False

        # 7. Diários genéricos do pacote, sem lançamentos: arquivados
        nossos_codigos = {d[1] for d in DIARIOS}
        for diario in Diario.search(
            [
                ("company_id", "=", empresa.id),
                ("type", "in", ("bank", "cash")),
                ("code", "not in", list(nossos_codigos)),
            ]
        ):
            if not self.env["account.move"].search_count(
                [("journal_id", "=", diario.id)], limit=1
            ):
                diario.active = False
                rel.append(f"Diário genérico arquivado: {diario.name}")

        # 8. Budgets valem para todas as empresas
        # sudo + sem filtro de ativos: com só a Canada selecionada, o Odoo esconde
        # os budgets presos à LLC, e eles precisam ser vistos para serem liberados.
        Analitica = (
            self.env["account.analytic.account"].sudo().with_context(active_test=False)
        )
        planos = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "ilike", "budget")])
        )
        if planos:
            presos = Analitica.search(
                [("plan_id", "child_of", planos.ids), ("company_id", "!=", False)]
            )
            total = Analitica.search_count([("plan_id", "child_of", planos.ids)])
            if presos:
                presos.write({"company_id": False})
                rel.append(
                    f"{len(presos)} budgets liberados para todas as empresas (de "
                    f"{total})."
                )
            else:
                rel.append(f"Budgets: os {total} já valiam para todas as empresas.")
        else:
            rel.append("Atenção: plano analítico de budgets não encontrado.")
        presos = (
            self.env["res.partner"]
            .sudo()
            .with_context(active_test=False)
            .search_count(
                [("split_cadastro_financeiro", "=", True), ("company_id", "!=", False)]
            )
        )
        rel.append(
            "Cadastros financeiros: todos compartilhados."
            if not presos
            else f"Atenção: {presos} cadastros financeiros presos a uma empresa."
        )

        # 9. Regras de conciliação da Desjardins
        Regra = self.env["account.reconcile.model"].with_company(empresa)
        Just = self.env["split.justificativa"]
        for nome, texto, codigo, justificativa, diario_cod in REGRAS:
            existente = Regra.search(
                [("company_id", "=", empresa.id), ("name", "=", nome)], limit=1
            )
            if existente:
                just = (
                    Just.search([("name", "=", justificativa)], limit=1)
                    if justificativa
                    else Just
                )
                sem = existente.line_ids.filtered(
                    lambda lin: not lin.split_justificativa_id
                )
                if just and sem:
                    sem.write({"split_justificativa_id": just.id})
                    rel.append(
                        f"Regra {nome}: justificativa {justificativa} preenchida."
                    )
                continue
            conta = Conta.search(dominio_empresa + [("code", "=", codigo)], limit=1)
            diario = Diario.search(
                [("company_id", "=", empresa.id), ("code", "=", diario_cod)], limit=1
            )
            linha = {
                "account_id": conta.id,
                "amount_type": "percentage",
                "label": texto,
            }
            if "amount_string" in self.env["account.reconcile.model.line"]._fields:
                linha["amount_string"] = "100"
            else:
                linha["amount"] = 100
            if justificativa:
                just = Just.search([("name", "=", justificativa)], limit=1)
                if just:
                    linha["split_justificativa_id"] = just.id
                else:
                    rel.append(
                        f'Atenção: justificativa "{justificativa}" não existe; regra '
                        f"sem ela."
                    )
            Regra.create(
                {
                    "name": nome,
                    "company_id": empresa.id,
                    "rule_type": "writeoff_suggestion",
                    "match_journal_ids": [(6, 0, diario.ids)],
                    "match_label": "contains",
                    "match_label_param": texto,
                    "line_ids": [(0, 0, linha)],
                }
            )
            rel.append(f"Regra criada: {nome} → {codigo}")
        # Contrato e serviço das regras conhecidas (só completa o que falta).
        rel.extend(preencher_regras_padrao(self.env))

        # 10. Dados fiscais e faturas: GST, QST, rodapé, idioma, e-mail e assinante
        if not empresa.vat:
            try:
                with self.env.cr.savepoint():
                    empresa.vat = GST_CANADA
                    empresa.flush_recordset()
                rel.append(f"Número fiscal (GST/HST) preenchido: {GST_CANADA}")
            except Exception as erro:  # validação de formato do Odoo
                rel.append(f"Atenção: não consegui gravar o GST ({erro}).")
        if not empresa.split_qst:
            empresa.split_qst = QST_CANADA
        # O modelo padrão já mostra o GST no alto; o rodapé fica só com o QST.
        rodape = f"QST: {empresa.split_qst}"
        atual = re.sub(r"<[^>]+>", "", str(empresa.report_footer or "")).strip()
        if not atual or atual.startswith("GST/HST:"):
            if atual != rodape:
                empresa.report_footer = rodape
                rel.append(f"Rodapé das faturas: {rodape}")
        if not empresa.email:
            empresa.email = "financeiro@splitstudio.tv"
        for diario in Diario.search(
            [("company_id", "=", empresa.id), ("type", "=", "sale")]
        ):
            lancadas = self.env["account.move"].search_count(
                [("journal_id", "=", diario.id), ("state", "=", "posted")]
            )
            if diario.code != "INV" and not lancadas:
                diario.code = "INV"
                rel.append(
                    f"Diário {diario.name}: código agora INV (faturas INV/ano/número)."
                )
        if not empresa.split_prefixo_invoice:
            empresa.split_prefixo_invoice = "SplitCA"
        if not empresa.split_assinante:
            empresa.split_assinante = "Cid Keishi Lago Makino"
        wise_usd = Diario.search(
            [("company_id", "=", empresa.id), ("code", "=", "WIUSD")], limit=1
        )
        conta_banco = wise_usd.bank_account_id
        if conta_banco and not conta_banco.split_routing:
            conta_banco.write(
                {
                    "split_beneficiario": "SPLIT STUDIO CANADA INC.",
                    "split_banco_nome": "Wise US Inc",
                    "split_banco_endereco": "108 W 13th St, Wilmington, DE, 19801, "
                    "United States",
                    "split_tipo_conta": "Checking",
                    "split_routing": "101019628",
                }
            )
            rel.append(
                "Wise USD: instruções de pagamento da fatura preenchidas (sem SWIFT, "
                "por enquanto)."
            )
        for diario in Diario.search(
            [("company_id", "=", empresa.id), ("type", "=", "bank")]
        ):
            if diario.bank_account_id and not diario.bank_account_id.split_beneficiario:
                diario.bank_account_id.split_beneficiario = "SPLIT STUDIO CANADA INC."
        if not empresa.split_idioma_fatura:
            empresa.split_idioma_fatura = "en_US"
            rel.append("Faturas da Split Canada: sempre em inglês.")

        # 11. Câmbio oficial pelo Bank of Canada desde 2025
        empresa.split_taxas_boc = True
        self.env["split.cambio.boc"]._aplicar_taxas_oficiais(date(2025, 1, 1))
        n = self.env["res.currency.rate"].search_count(
            [("company_id", "=", empresa.id), ("name", ">=", "2025-01-01")]
        )
        rel.append(
            f"Câmbio Bank of Canada: {n} taxas oficiais da Split Canada desde "
            f"01/01/2025."
        )

        self.resultado = "\n".join(rel) or "Nada a fazer: tudo já estava configurado."
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": "Split Canada configurada",
        }
