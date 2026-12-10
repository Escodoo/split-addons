# pylint: disable=consider-merging-classes-inherited
"""Fase 3 — Linhas das invoices (18.0.37.1.3).

- Parcela do projeto: nome legível ("26-ACE-EMP-SERIE · 01-06 · 15/01/2027"),
  busca pelo nome do projeto e lista só com as parcelas não recebidas.
- Ao escolher a parcela: Parcela (rótulo), Analítico (budget), valor que falta
  faturar e a descrição "Provision of [Serviço] Services for the project
  "[Nome completo do projeto]"" (editável).
- Linha nova de invoice já vem com justificativa (RECEITAS; IGNORAR entre
  empresas do grupo), contrato "cliente" e serviço "Animation".
- Vencimento da invoice = data prevista da parcela (a mais antiga, se houver
  várias), sempre que a parcela é escolhida ou trocada. Depois disso, editável.
- No projeto: "Adicionar uma linha" nas parcelas já pega o próximo número livre.
- Diários "Faturas de clientes" padrão das empresas brasileiras (sem uso na
  Split) são arquivados, se não tiverem lançamento.
"""

import logging
import re

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

TIPOS_CLIENTE = ("out_invoice", "out_refund")
RE_DESCRICAO_AUTO = re.compile(r'^Provision of .* Services for the project ".*"$', re.S)


class SplitBudgetParcela(models.Model):
    _inherit = "split.budget.parcela"

    _rec_names_search = [
        "budget_id.name",
        "budget_id.split_projeto",
        "budget_id.split_sigla",
    ]

    budget_ativo = fields.Boolean(related="budget_id.active", string="Projeto ativo")

    @api.depends(
        "budget_id.name",
        "numero",
        "extra",
        "data_prevista",
        "budget_id.split_qtd_parcelas",
        "budget_id.split_qtd_extras",
    )
    def _compute_display_name(self):
        for p in self:
            partes = [
                p.sudo().budget_id.name or "",
                ("extra " if p.extra else "") + (p.rotulo or ""),
            ]
            if p.data_prevista:
                partes.append(p.data_prevista.strftime("%d/%m/%Y"))
            p.display_name = " · ".join(x for x in partes if x)


class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    @api.onchange("split_parcela_ids", "split_extra_ids")
    def _onchange_split_numerar_parcelas(self):
        """Linha nova de parcela: pega o próximo número livre (01, 02, 03…)."""
        for campo in ("split_parcela_ids", "split_extra_ids"):
            if campo not in self._fields:
                continue
            linhas = self[campo]
            usados = {lin.numero for lin in linhas if lin._origin}
            for linha in linhas.filtered(lambda lin: not lin._origin):
                if not linha.numero or linha.numero in usados:
                    numero = 1
                    while numero in usados:
                        numero += 1
                    linha.numero = numero
                usados.add(linha.numero)


class AccountJournal(models.Model):
    _inherit = "account.journal"

    @api.model
    def _split_arquivar_fat_br(self):
        """Atualização: arquiva os diários "Faturas de clientes" padrão das
        empresas brasileiras (sem documento da Split). Só os que não têm lançamento."""
        diarios = (
            self.sudo()
            .search([("type", "=", "sale"), ("split_documento", "=", False)])
            .filtered(lambda d: d.company_id.country_id.code == "BR")
        )
        for diario in diarios:
            if (
                self.env["account.move"]
                .sudo()
                .search_count([("journal_id", "=", diario.id)], limit=1)
            ):
                _logger.warning(
                    "Split: diário %s (%s) tem lançamentos; não foi arquivado.",
                    diario.name,
                    diario.company_id.name,
                )
                continue
            diario.active = False
            _logger.info(
                "Split: diário %s (%s) arquivado.", diario.name, diario.company_id.name
            )
        return True


class AccountMove(models.Model):
    _inherit = "account.move"

    split_vencimento_parcelas = fields.Date(
        "Vencimento pelas parcelas",
        compute="_compute_split_vencimento_parcelas",
        help="Data prevista mais antiga das parcelas do projeto nas linhas.",
    )

    @api.depends("move_type", "invoice_line_ids.split_parcela_id")
    def _compute_split_vencimento_parcelas(self):
        for move in self:
            datas = []
            if move.move_type in TIPOS_CLIENTE:
                datas = [
                    d
                    for d in move.invoice_line_ids.split_parcela_id.sudo().mapped(
                        "data_prevista"
                    )
                    if d
                ]
            move.split_vencimento_parcelas = min(datas) if datas else False

    @api.onchange("split_vencimento_parcelas")
    def _onchange_split_vencimento_parcelas(self):
        if (
            self.split_vencimento_parcelas
            and self.state == "draft"
            and self.move_type in TIPOS_CLIENTE
            and not self.invoice_payment_term_id
        ):
            self.invoice_date_due = self.split_vencimento_parcelas

    @api.onchange("split_intercompany")
    def _onchange_split_intercompany_justificativa(self):
        """Contato trocado (empresa do grupo ↔ cliente): RECEITAS ↔ IGNORAR nas linhas
        que estão com uma das duas."""
        if (
            self.state != "draft"
            or self.move_type not in TIPOS_CLIENTE
            or self.journal_id.split_documento != "invoice"
        ):
            return
        Linha = self.env["account.move.line"]
        receitas, ignorar = (
            Linha._split_justificativa("RECEITAS"),
            Linha._split_justificativa("IGNORAR"),
        )
        certa = ignorar if self.split_intercompany else receitas
        if not certa:
            return
        for linha in self.invoice_line_ids.filtered(
            lambda lin: lin.display_type == "product"
        ):
            if linha.split_justificativa_id and linha.split_justificativa_id in (
                receitas | ignorar
            ):
                linha.split_justificativa_id = certa


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    # --- padrões -------------------------------------------------------
    @api.model
    def _split_justificativa(self, nome):
        return (
            self.env["split.justificativa"]
            .sudo()
            .search([("name", "=ilike", nome)], limit=1)
        )

    @api.model
    def _split_servico_padrao(self):
        Servico = self.env["split.funcao.tributacao"].sudo()
        return Servico.search(
            [("name", "=ilike", "Animation")], limit=1
        ) or Servico.search([("name_en", "=ilike", "Animation")], limit=1)

    def _split_e_invoice_cliente(self):
        move = self.move_id
        return (
            move.move_type in TIPOS_CLIENTE
            and move.journal_id.split_documento == "invoice"
            and self.display_type in (False, "product")
            and move.state == "draft"
        )

    @api.onchange("display_type")
    def _onchange_split_padroes_invoice(self):
        """Linha nova de invoice: justificativa, contrato e serviço já preenchidos."""
        if not self._split_e_invoice_cliente():
            return
        if not self.split_justificativa_id:
            nome = "IGNORAR" if self.move_id.split_intercompany else "RECEITAS"
            self.split_justificativa_id = self._split_justificativa(nome)
        if not self.split_contrato:
            self.split_contrato = "cliente"
        if not self.split_servico_ids:
            servico = self._split_servico_padrao()
            if servico:
                self.split_servico_ids = servico

    # --- descrição do serviço -----------------------------------------
    def _split_descricao_automatica(self):
        """Provision of Animation Services for the project
        "Nome completo do projeto".
        """
        self.ensure_one()
        conta = self.split_parcela_id.sudo().budget_id
        if not conta:
            return False
        nomes = [
            (s.name_en or s.name or "").strip() for s in self.split_servico_ids.sudo()
        ]
        nomes = [n for n in nomes if n]
        if not nomes:
            servico = "Animation"
        elif len(nomes) == 1:
            servico = nomes[0]
        else:
            servico = ", ".join(nomes[:-1]) + " and " + nomes[-1]
        projeto = (conta.split_projeto or conta.name or "").strip()
        return f'Provision of {servico} Services for the project "{projeto}"'

    @api.onchange("split_parcela_id", "split_servico_ids")
    def _onchange_split_descricao_servico(self):
        """Monta a descrição; se ela foi escrita à mão
        (fora do modelo), fica como está.
        """
        if self.move_id.move_type not in TIPOS_CLIENTE or not self.split_parcela_id:
            return
        atual = (self.split_servico or "").strip()
        if atual and not RE_DESCRICAO_AUTO.match(atual):
            return
        nova = self._split_descricao_automatica()
        if nova:
            self.split_servico = nova

    @api.onchange("split_parcela_id")
    def _onchange_split_parcela_rotulo(self):
        if not self.split_parcela_id and self.move_id.move_type in TIPOS_CLIENTE:
            self.split_parcela = False

    def write(self, vals):
        if "split_parcela_id" in vals and "split_parcela" not in vals:
            parcela = (
                self.env["split.budget.parcela"]
                .sudo()
                .browse(vals["split_parcela_id"] or [])
            )
            if parcela:
                vals = dict(
                    vals,
                    split_parcela=("extra " if parcela.extra else "") + parcela.rotulo,
                )
            elif any(lin.move_id.move_type in TIPOS_CLIENTE for lin in self):
                vals = dict(vals, split_parcela=False)
        return super().write(vals)
