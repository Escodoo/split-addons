# pylint: disable=consider-merging-classes-inherited
"""Empresas do grupo Split para a emissão de documentos (fase 3.1).

- SplitBR (Animation, Service, Criações, Instituto): recebem o mesmo plano de
  contas da Split Studio (mesmos códigos, nomes, tipos e contas obsoletas). As
  contas e diários de banco da Studio não são copiados: são só dela.
- Diários de documentos:
  * Split Studio, Animation, Service e Instituto: "NFS-e" e "Recibos" (venda);
  * SplitUS e SplitCA: o diário de faturas de clientes passa a ser o de Invoices.
  A Criações (baixada) recebe o plano, mas não emite documentos.
- Cores do layout (só se a empresa ainda não tiver): Studio ciano, Service
  amarelo, Animation verde, Instituto goiaba, Criações off-white.

Carregar um plano de contas precisa do Odoo inteiro carregado, por isso a
atualização do módulo só deixa o pedido marcado e o trabalho é feito no
_register_hook (logo depois que o Odoo termina de carregar, na mesma
atualização). Pode rodar de novo: o que já existe é mantido.
"""

import logging
import re

from odoo import api, models

from .budget_importar import EMPRESAS_BR
from .fase3_planos import PARAM_PLANOS

_logger = logging.getLogger(__name__)

PARAM_PEDIDO = "split_financeiro.preparar_empresas"

# CNPJ (só números) -> (cor forte, cor clara)
CORES_BR = {
    "09551843000150": ("#2e9e5b", "#e3f4ea"),  # Animation: verde
    "48826878000107": ("#e0a800", "#fdf4d6"),  # Service: amarelo
    "17811379000112": ("#b8ab8f", "#f7f4ec"),  # Criações: off-white
    "54508123000167": ("#e2555f", "#fbe3e5"),  # Instituto: goiaba
}
COR_STUDIO = ("#00a3c4", "#dff3f8")  # Studio: ciano
CNPJ_CRIACOES = "17811379000112"
CNPJS_EMPRESAS_BR = {re.sub(r"\D", "", e["vat"]) for e in EMPRESAS_BR}

TIPOS_SEM_COPIA = ("asset_cash", "liability_credit_card")
TIPOS_SEMPRE_ATIVOS = (
    "asset_receivable",
    "liability_payable",
    "equity_unaffected",
    "off_balance",
)


def _cnpj(empresa):
    return re.sub(r"\D", "", empresa.vat or "")


class ResCompany(models.Model):
    _inherit = "res.company"

    # ------------------------------------------------------------------
    @api.model
    def _split_pedir_preparacao(self):
        """Chamado pela atualização do módulo: marca o pedido."""
        self.env["ir.config_parameter"].sudo().set_param(PARAM_PEDIDO, "1")
        return True

    @api.model
    def _split_pedir_unificacao(self):
        """Chamado pela atualização do módulo: unificar os
        planos da SplitUS e da SplitCA.
        """
        self.env["ir.config_parameter"].sudo().set_param(PARAM_PLANOS, "1")
        return True

    def _register_hook(self):
        super()._register_hook()
        Param = self.env["ir.config_parameter"].sudo()
        try:
            pedido = Param.get_param(PARAM_PEDIDO)
            planos = Param.get_param(PARAM_PLANOS)
        except Exception:  # tabela ainda não existe (instalação nova)
            return
        if pedido:
            try:
                with self.env.cr.savepoint():
                    for linha in self.sudo()._split_preparar_empresas():
                        _logger.info("Split empresas: %s", linha)
                Param.set_param(PARAM_PEDIDO, False)
            except Exception:
                _logger.exception(
                    "Split empresas: a preparação falhou; tenta de novo na próxima "
                    "atualização."
                )
        if planos:
            try:
                with self.env.cr.savepoint():
                    for linha in self.sudo()._split_unificar_planos():
                        _logger.info("Split planos: %s", linha)
                Param.set_param(PARAM_PLANOS, False)
            except Exception:
                _logger.exception(
                    "Split planos: a unificação falhou; tenta de novo na próxima "
                    "atualização."
                )

    # ------------------------------------------------------------------
    def _split_empresa_modelo_br(self):
        """A Split Studio: empresa do Brasil com plano de contas que não é uma
        das outras SplitBR."""
        candidatas = (
            self.sudo()
            .with_context(active_test=False)
            .search([("chart_template", "!=", False)])
        )
        candidatas = candidatas.filtered(
            lambda e: e.currency_id.name == "BRL"
            and (e.country_id.code or "BR") == "BR"
            and _cnpj(e) not in CNPJS_EMPRESAS_BR
        )
        return candidatas.sorted("id")[:1]

    def _split_preparar_empresas(self):
        rel = []
        modelo = self._split_empresa_modelo_br()
        todas = self.sudo().with_context(active_test=False).search([])
        if not modelo:
            rel.append(
                "Não achei a Split Studio com plano de contas: nada feito nas SplitBR."
            )
        else:
            if not modelo.primary_color:
                modelo.primary_color = COR_STUDIO[0]
                modelo.split_cor_clara = COR_STUDIO[1]
            irmas = todas.filtered(lambda e: _cnpj(e) in CNPJS_EMPRESAS_BR)
            for empresa in irmas:
                try:
                    with self.env.cr.savepoint():
                        rel.extend(self._split_preparar_br(modelo, empresa))
                except Exception as e:
                    _logger.exception("Split empresas: falha em %s", empresa.name)
                    rel.append(f"{empresa.name}: ERRO — {e}")
            for empresa in modelo | irmas.filtered(lambda e: _cnpj(e) != CNPJ_CRIACOES):
                if empresa.chart_template:
                    rel.extend(self._split_diarios_br(empresa))
        for empresa in todas.filtered(
            lambda e: e.country_id.code in ("US", "CA") and e.chart_template
        ):
            rel.extend(self._split_diario_invoices(empresa))
        return rel

    # ------------------------------------------------------------------
    def _split_preparar_br(self, modelo, empresa):
        rel = []
        cor = CORES_BR.get(_cnpj(empresa))
        if cor and not empresa.primary_color:
            empresa.write({"primary_color": cor[0], "split_cor_clara": cor[1]})
        if not empresa.chart_template:
            if empresa.currency_id.name != "BRL":
                empresa.currency_id = self.env.ref("base.BRL")
            self.env["account.chart.template"].try_loading(
                modelo.chart_template, company=empresa, install_demo=False
            )
            rel.append(
                f"{empresa.name}: plano de contas {modelo.chart_template} instalado."
            )
        rel.extend(self._split_espelhar_contas(modelo, empresa))
        return rel

    def _split_contas_de_banco(self, empresa):
        Diario = self.env["account.journal"].sudo().with_context(active_test=False)
        diarios = Diario.search(
            [
                ("company_id", "=", empresa.id),
                ("type", "in", ("bank", "cash", "credit")),
            ]
        )
        return diarios.mapped("default_account_id")

    def _split_espelhar_contas(self, modelo, empresa):  # noqa: C901
        """Deixa o plano da empresa igual ao da Studio (pelo código)."""
        Conta = self.env["account.account"].sudo()
        Linha = self.env["account.move.line"].sudo()
        de_banco = self._split_contas_de_banco(modelo)
        contas_modelo = Conta.with_company(modelo).search(
            [("company_ids", "in", modelo.id)]
        )
        da_empresa = {
            c.code: c
            for c in Conta.with_company(empresa).search(
                [("company_ids", "in", empresa.id)]
            )
        }
        criadas = ajustadas = obsoletas = 0
        codigos = set()
        for origem in contas_modelo:
            if origem in de_banco or origem.account_type in TIPOS_SEM_COPIA:
                continue
            codigo = origem.code
            codigos.add(codigo)
            destino = da_empresa.get(codigo)
            if not destino:
                vals = {
                    "code": codigo,
                    "name": origem.name,
                    "account_type": origem.account_type,
                    "reconcile": origem.reconcile,
                    "deprecated": origem.deprecated,
                    "tag_ids": [(6, 0, origem.tag_ids.ids)],
                    "company_ids": [(6, 0, [empresa.id])],
                }
                if origem.currency_id:
                    vals["currency_id"] = origem.currency_id.id
                Conta.with_company(empresa).create(vals)
                criadas += 1
                continue
            vals = {}
            if destino.name != origem.name:
                vals["name"] = origem.name
            if destino.deprecated != origem.deprecated:
                vals["deprecated"] = origem.deprecated
            sem_lancamentos = not Linha.search_count(
                [("account_id", "=", destino.id)], limit=1
            )
            if sem_lancamentos and destino.account_type != origem.account_type:
                vals["account_type"] = origem.account_type
            if sem_lancamentos and destino.reconcile != origem.reconcile:
                vals["reconcile"] = origem.reconcile
            if vals:
                destino.with_company(empresa).write(vals)
                ajustadas += 1
        # contas que a Studio não tem: obsoletas, se nada da empresa as usa
        em_uso = self._split_contas_em_uso(empresa)
        for codigo, conta in da_empresa.items():
            if (
                codigo in codigos
                or conta.deprecated
                or conta in em_uso
                or conta.account_type in TIPOS_SEMPRE_ATIVOS + TIPOS_SEM_COPIA
            ):
                continue
            if Linha.search_count([("account_id", "=", conta.id)], limit=1):
                continue
            conta.deprecated = True
            obsoletas += 1
        # diários de venda e compra: mesma conta padrão da Studio
        Diario = self.env["account.journal"].sudo()
        for tipo in ("sale", "purchase"):
            padrao_modelo = Diario.search(
                [("company_id", "=", modelo.id), ("type", "=", tipo)],
                order="sequence, id",
                limit=1,
            ).default_account_id
            if not padrao_modelo:
                continue
            padrao = Conta.with_company(empresa).search(
                [
                    ("company_ids", "in", empresa.id),
                    ("code", "=", padrao_modelo.with_company(modelo).code),
                ],
                limit=1,
            )
            for d in Diario.search(
                [("company_id", "=", empresa.id), ("type", "=", tipo)]
            ):
                if padrao and d.default_account_id != padrao:
                    d.default_account_id = padrao
        if not modelo.account_purchase_tax_id and empresa.account_purchase_tax_id:
            empresa.account_purchase_tax_id = False
        return [
            f"{empresa.name}: plano igual ao da Studio — {criadas} contas criadas, "
            f"{ajustadas} ajustadas, {obsoletas} marcadas como obsoletas."
        ]

    def _split_contas_em_uso(self, empresa):
        impostos = (
            self.env["account.tax"]
            .sudo()
            .with_context(active_test=False)
            .search([("company_id", "=", empresa.id)])
        )
        em_uso = impostos.mapped(
            "invoice_repartition_line_ids.account_id"
        ) | impostos.mapped("refund_repartition_line_ids.account_id")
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
        diarios = (
            self.env["account.journal"]
            .sudo()
            .with_context(active_test=False)
            .search([("company_id", "=", empresa.id)])
        )
        return em_uso | diarios.mapped("default_account_id")

    # ------------------------------------------------------------------
    def _split_diarios_br(self, empresa):
        """NFS-e e Recibos (venda), com a conta padrão do diário de faturas."""
        rel = []
        Diario = self.env["account.journal"].sudo().with_context(active_test=False)
        venda = Diario.search(
            [
                ("company_id", "=", empresa.id),
                ("type", "=", "sale"),
                ("split_documento", "=", False),
            ],
            order="sequence, id",
            limit=1,
        )
        for tipo, nome, codigo in (
            ("nfse", "NFS-e", "NFSE"),
            ("recibo", "Recibos", "REC"),
        ):
            if Diario.search_count(
                [("company_id", "=", empresa.id), ("split_documento", "=", tipo)]
            ):
                continue
            vals = {
                "name": nome,
                "code": codigo,
                "type": "sale",
                "company_id": empresa.id,
                "split_documento": tipo,
            }
            if venda.default_account_id:
                vals["default_account_id"] = venda.default_account_id.id
            if Diario.search_count(
                [("company_id", "=", empresa.id), ("code", "=", codigo)]
            ):
                vals["code"] = codigo[:3] + "D"
            Diario.create(vals)
            rel.append(f"{empresa.name}: diário {nome} criado.")
        return rel

    def _split_diario_invoices(self, empresa):
        Diario = self.env["account.journal"].sudo().with_context(active_test=False)
        if Diario.search_count(
            [("company_id", "=", empresa.id), ("split_documento", "=", "invoice")]
        ):
            return []
        venda = Diario.search(
            [("company_id", "=", empresa.id), ("type", "=", "sale")],
            order="sequence, id",
            limit=1,
        )
        if not venda:
            return [f"{empresa.name}: sem diário de faturas de clientes."]
        venda.split_documento = "invoice"
        return [f"{empresa.name}: diário {venda.name} marcado como diário de Invoices."]
