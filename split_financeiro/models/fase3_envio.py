# pylint: disable=consider-merging-classes-inherited
"""Fase 3.2 — invoice da SplitUS/SplitCA que vai para o Brasil.

Na invoice da SplitUS/SplitCA para o cliente, "Vai para o Brasil" (total ou
parcial, por linha). Cada envio cria sozinho:
  1) a invoice da SplitBR para a SplitUS/SplitCA — documento comercial, SEM
     lançamento contábil: fica no diário de Invoices da SplitBR, numerada
     (2027/JAN/0001), e nunca é lançada (não gera conta a receber nem receita);
  2) a conta a pagar na SplitUS/SplitCA: fatura de fornecedor da SplitBR,
     débito 510100 Subcontractors - COS, crédito 222200 Due to Split Group
     Companies (conta a pagar do cadastro da SplitBR), marcada como
     "Transferência entre empresas do grupo".
O primeiro envio sai ao confirmar a invoice (se a seção estiver preenchida); os
seguintes, pelo botão "Novo envio ao Brasil".

Empresas do grupo: cada empresa tem um "Cadastro oficial" (o cadastro do Bling).
O cadastro interno da empresa (criado pelo Odoo) fica fora dos Cadastros
financeiros e das listas de escolha.
"""

import json
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .account_move import CONTRATOS
from .budget_importar import EMPRESAS_BR
from .fase3_documentos import MESES_EN
from .fase3_planos import NOMES_EXTERIOR, _digitos, _nome_norm

MODOS_BRASIL = [
    ("nao", "Não vai para o Brasil"),
    ("total", "Total"),
    ("parcial", "Parcial"),
]
CNPJ_CRIACOES = "17811379000112"
SUFIXOS = {"LTDA", "LLC", "INC", "ME", "EIRELI", "SA", "CORP", "LIMITED", "LTD"}


def _nome_base(texto):
    """Nome sem pontuação e sem LTDA/LLC/INC... no fim:
    "Split Studio Ltda." -> "SPLIT STUDIO".
    """
    partes = _nome_norm(texto).split()
    while partes and partes[-1] in SUFIXOS:
        partes.pop()
    return " ".join(partes)


class ResCompany(models.Model):
    _inherit = "res.company"

    split_cadastro_oficial_id = fields.Many2one(
        "res.partner",
        "Cadastro oficial",
        help="O cadastro desta empresa nos Cadastros financeiros (o que veio do "
        "Bling). É ele que "
        "aparece nos documentos entre as empresas do grupo. O cadastro interno do "
        "Odoo fica escondido.",
    )
    split_envio_contrato = fields.Selection(
        CONTRATOS,
        "Contrato da conta a pagar à SplitBR",
        default="fornecedor",
        help="Usado na conta a pagar criada sozinha quando uma invoice vai para o "
        "Brasil.",
    )
    split_envio_servico_ids = fields.Many2many(
        "split.funcao.tributacao",
        "split_company_envio_servico_rel",
        "company_id",
        "servico_id",
        string="Serviço da conta a pagar à SplitBR",
        help="Usado na conta a pagar criada sozinha quando uma invoice vai para o "
        "Brasil.",
    )

    def _split_e_brasil(self):
        self.ensure_one()
        return self.currency_id.name == "BRL" and (self.country_id.code or "BR") == "BR"

    def _split_parceiro_oficial(self):
        self.ensure_one()
        return self.split_cadastro_oficial_id or self.partner_id

    @api.model
    def _split_parceiros_do_grupo(self):
        """Todos os cadastros que são empresas do grupo (internos e oficiais)."""
        empresas = self.sudo().with_context(active_test=False).search([])
        return empresas.mapped("partner_id") | empresas.mapped(
            "split_cadastro_oficial_id"
        )

    @api.model
    def _split_preencher_cadastros_oficiais(self):
        """Na atualização: preenche o cadastro oficial vazio (BR pelo CNPJ, CA pelo
        Business Number, US pelo nome) e esconde o cadastro interno."""
        Parceiro = self.env["res.partner"].sudo()
        empresas = self.sudo().with_context(active_test=False).search([])
        internos = empresas.mapped("partner_id")
        cadastros = (
            Parceiro.search([("split_cadastro_financeiro", "=", True)]) - internos
        )
        for empresa in empresas:
            if not empresa.split_cadastro_oficial_id:
                doc = _digitos(empresa.vat)
                achado = cadastros.filtered(
                    lambda p: doc and _digitos(p.split_cpf_cnpj or p.vat) == doc  # noqa: B023
                )
                if not achado and empresa.country_id.code in ("US", "CA"):
                    nome = next(
                        (n for n in NOMES_EXTERIOR if n in _nome_norm(empresa.name)),
                        None,
                    )
                    variantes = {
                        nome,
                        (nome or "").replace("INTERNATIONAL", "INTERNACIONAL"),
                    } - {None, ""}
                    achado = cadastros.filtered(
                        lambda p: any(
                            v in _nome_norm(p.name)
                            or v in _nome_norm(p.split_razao_social)
                            for v in variantes  # noqa: B023
                        )
                    )
                if len(achado) == 1:
                    empresa.split_cadastro_oficial_id = achado
            oficial = empresa.split_cadastro_oficial_id
            interno = empresa.partner_id
            if oficial and oficial != interno and not interno.split_cadastro_interno:
                interno.split_cadastro_interno = True
        return True

    @api.model
    def _split_arquivar_sobras_do_grupo(self):
        """Cadastro financeiro repetido de empresa do grupo, sem documento e sem uso
        em nada do Odoo: arquivado (o site continua vendo, a t_cadastros inclui
        arquivados)."""
        rel = []
        Parceiro = self.env["res.partner"].sudo()
        empresas = self.sudo().with_context(active_test=False).search([])
        oficiais = empresas.mapped("split_cadastro_oficial_id")
        bases = {_nome_base(p.name) for p in oficiais} | {
            _nome_base(e.name) for e in empresas
        }
        # o nome inteiro ou só as duas primeiras palavras ("Split Studio", "Split
        # Animation")
        nomes = bases | {
            " ".join(b.split()[:2]) for b in bases if b.startswith("SPLIT ")
        }
        nomes.discard("")
        protegidos = oficiais | empresas.mapped("partner_id")
        for p in (
            Parceiro.search([("split_cadastro_financeiro", "=", True)]) - protegidos
        ):
            if (
                _nome_base(p.name) not in nomes
                or _digitos(p.split_cpf_cnpj)
                or _digitos(p.vat)
            ):
                continue
            usos = self._split_usos_do_parceiro(p)
            if usos:
                rel.append(
                    f"{p.name} (id {p.id}) ficou: usado em {', '.join(usos[:5])}"
                )
            else:
                p.active = False
                rel.append(f"{p.name} (id {p.id}) arquivado: repetido e sem uso")
        return rel

    def _split_diarios_br(self, empresa):
        rel = super()._split_diarios_br(empresa)
        Diario = self.env["account.journal"].sudo().with_context(active_test=False)
        if not Diario.search_count(
            [("company_id", "=", empresa.id), ("split_documento", "=", "invoice")]
        ):
            self._split_criar_diario_invoices_br(empresa)
            rel.append(f"{empresa.name}: diário Invoices (sem lançamento) criado.")
        return rel

    def _split_criar_diario_invoices_br(self, empresa):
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
        codigo = "INV"
        if Diario.search_count(
            [("company_id", "=", empresa.id), ("code", "=", codigo)]
        ):
            codigo = "INVB"
        vals = {
            "name": "Invoices",
            "code": codigo,
            "type": "sale",
            "company_id": empresa.id,
            "split_documento": "invoice",
            "sequence": 50,
        }
        receita = (
            self.env["account.move"]._split_conta(empresa, "400200")
            or venda.default_account_id
        )
        if receita:
            vals["default_account_id"] = receita.id
        return Diario.create(vals)

    def _split_usos_do_parceiro(self, parceiro):
        usos = []
        campos = (
            self.env["ir.model.fields"]
            .sudo()
            .search(
                [
                    ("ttype", "=", "many2one"),
                    ("relation", "=", "res.partner"),
                    ("store", "=", True),
                ]
            )
        )
        for campo in campos:
            modelo = campo.model
            if (
                modelo not in self.env
                or self.env[modelo]._transient
                or self.env[modelo]._abstract
            ):
                continue
            if (
                modelo.startswith(("mail.", "bus.", "res.users"))
                or modelo == "res.partner"
            ):
                continue
            Modelo = self.env[modelo].sudo().with_context(active_test=False)
            if campo.name not in Modelo._fields or not Modelo._fields[campo.name].store:
                continue
            try:
                n = Modelo.search_count([(campo.name, "=", parceiro.id)], limit=1)
            except Exception:
                continue
            if n:
                usos.append(f"{modelo}.{campo.name}")
        return usos


class ResPartner(models.Model):
    _inherit = "res.partner"

    split_cadastro_interno = fields.Boolean(
        "Cadastro interno de empresa do grupo",
        copy=False,
        help="Cadastro que o Odoo cria para cada empresa. Fica fora dos Cadastros "
        "financeiros; "
        "o que vale é o Cadastro oficial da empresa.",
    )


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def _split_sem_lancamento(self):
        """Diário de Invoices de empresa brasileira: invoice
        só comercial, nunca lançada.
        """
        self.ensure_one()
        return self.split_documento == "invoice" and self.company_id._split_e_brasil()


class AccountMove(models.Model):
    _inherit = "account.move"

    split_intercompany = fields.Boolean(
        "Transferência entre empresas do grupo",
        compute="_compute_split_intercompany",
        store=True,
        readonly=False,
        copy=False,
        help="Marcada sozinha quando o contato é uma empresa do grupo Split (dá para "
        "desmarcar). "
        "No consolidado, estes valores se anulam entre as empresas.",
    )
    split_numero_comercial = fields.Char(
        "Número da invoice (sem lançamento)", copy=False, readonly=True
    )
    split_sem_lancamento = fields.Boolean(compute="_compute_split_sem_lancamento")
    split_brasil_modo = fields.Selection(
        MODOS_BRASIL, "Vai para o Brasil", default="nao", copy=False
    )
    split_brasil_empresa_id = fields.Many2one(
        "res.company",
        "Empresa no Brasil",
        copy=False,
        domain="[('currency_id.name', '=', 'BRL')]",
        default=lambda self: self._split_empresa_br_padrao(),
    )
    split_brasil_envio_ids = fields.One2many(
        "split.envio.brasil", "invoice_id", "Envios ao Brasil", readonly=True
    )
    split_envio_origem_id = fields.Many2one(
        "split.envio.brasil", "Envio de origem", copy=False, readonly=True
    )
    split_brasil_enviado = fields.Monetary(
        "Já enviado ao Brasil", compute="_compute_split_brasil"
    )
    split_brasil_restante = fields.Monetary(
        "Falta enviar ao Brasil", compute="_compute_split_brasil"
    )
    split_e_invoice_exterior = fields.Boolean(compute="_compute_split_sem_lancamento")
    split_envio_aviso = fields.Boolean(compute="_compute_split_envio_aviso")

    @api.depends("split_envio_origem_id.aviso", "state", "move_type")
    def _compute_split_envio_aviso(self):
        for move in self:
            move.split_envio_aviso = bool(
                move.state == "draft"
                and move.move_type == "in_invoice"
                and move.split_envio_origem_id.aviso
            )

    @api.model
    def _split_empresa_br_padrao(self):
        Empresa = self.env["res.company"].sudo()
        cnpjs = {re.sub(r"\D", "", e["vat"]) for e in EMPRESAS_BR}
        for empresa in Empresa.search([("currency_id.name", "=", "BRL")], order="id"):
            if empresa._split_e_brasil() and _digitos(empresa.vat) not in cnpjs:
                return empresa
        return Empresa

    @api.depends("partner_id")
    def _compute_split_intercompany(self):
        grupo = self.env["res.company"]._split_parceiros_do_grupo()
        for move in self:
            parceiro = move.partner_id.commercial_partner_id
            move.split_intercompany = bool(
                parceiro and (parceiro in grupo or move.partner_id in grupo)
            )

    @api.depends("journal_id", "company_id")
    def _compute_split_sem_lancamento(self):
        for move in self:
            diario = move.journal_id
            move.split_sem_lancamento = bool(diario and diario._split_sem_lancamento())
            move.split_e_invoice_exterior = bool(
                diario
                and diario.split_documento == "invoice"
                and not diario._split_sem_lancamento()
                and move.move_type == "out_invoice"
            )

    @api.depends(
        "split_brasil_envio_ids.valor_total",
        "split_brasil_envio_ids.cancelado",
        "amount_untaxed",
    )
    def _compute_split_brasil(self):
        for move in self:
            enviado = sum(
                move.split_brasil_envio_ids.filtered(lambda e: not e.cancelado).mapped(
                    "valor_total"
                )
            )
            move.split_brasil_enviado = enviado
            move.split_brasil_restante = max(round(move.amount_untaxed - enviado, 2), 0)

    def split_numero_documento(self):
        self.ensure_one()
        if self.split_numero_comercial:
            return self.split_numero_comercial
        return self.name if self.name and self.name != "/" else ""

    def split_rascunho(self):
        self.ensure_one()
        return self.state == "draft" and not self.split_numero_comercial

    # --- invoice sem lançamento (SplitBR) --------------------------------

    def action_split_emitir_comercial(self):
        for move in self:
            if not move.split_sem_lancamento or move.split_numero_comercial:
                continue
            if not move.invoice_date:
                move.invoice_date = fields.Date.context_today(move)
            move.date = move.invoice_date
            if not move.invoice_date_due or move.invoice_date_due < move.invoice_date:
                move.invoice_date_due = move.invoice_date
            move._split_numerar_comercial()
        return True

    def _split_numerar_comercial(self):
        self.ensure_one()
        diario = self.journal_id
        ano = self.invoice_date.year
        self.env.cr.execute(
            "SELECT id FROM account_journal WHERE id = %s FOR UPDATE", [diario.id]
        )
        self.flush_model(["split_numero_comercial", "journal_id"])
        self.env.cr.execute(
            """SELECT max(substring(split_numero_comercial from
            '^[0-9]{4}/[A-Z]{3}/([0-9]+)$')::int)
                 FROM account_move WHERE journal_id = %s AND split_numero_comercial LIKE
                 %s""",
            [diario.id, f"{ano}/%"],
        )
        no_banco = self.env.cr.fetchone()[0] or 0
        contadores = diario._split_contadores()
        numero = max(no_banco, contadores.get(str(ano), 0)) + 1
        contadores[str(ano)] = numero
        self.env.cr.execute(
            "UPDATE account_journal SET split_contadores = %s WHERE id = %s",
            [json.dumps(contadores, sort_keys=True), diario.id],
        )
        diario.invalidate_recordset(["split_contadores", "split_ultimos_numeros"])
        self.split_numero_comercial = (
            f"{ano}/{MESES_EN[self.invoice_date.month - 1]}/{numero:04d}"
        )

    # --- envio ao Brasil (SplitUS/SplitCA) ---------------------------------
    def _post(self, soft=True):
        if self.filtered("split_sem_lancamento"):
            raise UserError(
                _(
                    "As invoices da SplitBR não são lançadas: não geram conta a "
                    "receber nem receita "
                    '(quem gera é a NF e o recibo). Use o botão "Emitir invoice" para '
                    "numerar."
                )
            )
        feito = super()._post(soft=soft)
        for move in feito.filtered(
            lambda m: m.split_e_invoice_exterior
            and m.split_brasil_modo != "nao"
            and not m.split_brasil_envio_ids.filtered(lambda e: not e.cancelado)
        ):
            linhas = move._split_linhas_para_envio(inicial=True)
            if linhas:
                move._split_criar_envio(
                    move.split_brasil_empresa_id or move._split_empresa_br_padrao(),
                    move.invoice_date or fields.Date.context_today(move),
                    linhas,
                )
        return feito

    def _split_linhas_produto(self):
        return self.invoice_line_ids.filtered(lambda lin: lin.display_type == "product")

    def _split_linhas_para_envio(self, inicial=False):
        """[(linha, valor)] do primeiro envio (pela seção) ou do que falta (botão)."""
        self.ensure_one()
        saida = []
        for linha in self._split_linhas_produto():
            restante = linha._split_brasil_restante()
            if inicial and self.split_brasil_modo == "parcial":
                valor = min(linha.split_valor_brasil or 0, restante)
            else:
                valor = restante
            if round(valor, 2) > 0:
                saida.append((linha, round(valor, 2)))
        return saida

    def action_split_novo_envio(self):
        self.ensure_one()
        if self.state != "posted" or not self.split_e_invoice_exterior:
            raise UserError(
                _("Só invoices confirmadas da SplitUS ou da SplitCA vão para o Brasil.")
            )
        assistente = self.env["split.envio.brasil.assistente"].create(
            {
                "invoice_id": self.id,
                "empresa_br_id": (
                    self.split_brasil_empresa_id or self._split_empresa_br_padrao()
                ).id,
                "linha_ids": [
                    (0, 0, {"origem_linha_id": linha.id, "valor": valor})
                    for linha, valor in self._split_linhas_para_envio()
                ],
            }
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": assistente._name,
            "res_id": assistente.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Novo envio ao Brasil"),
        }

    @api.model
    def _split_distribuicao_ignorar(self):
        conta = (
            self.env["account.analytic.account"]
            .sudo()
            .with_context(active_test=False)
            .search([("name", "=ilike", "IGNORAR")], limit=1)
        )
        return {str(conta.id): 100} if conta else False

    @api.model
    def _split_envios_budget_ignorar(self):
        """Atualização: documentos já criados por envios
        passam para o budget IGNORAR.
        """
        ignorar = self._split_distribuicao_ignorar()
        if not ignorar:
            return
        linhas = (
            self.env["account.move.line"]
            .sudo()
            .search(
                [
                    ("move_id.split_envio_origem_id", "!=", False),
                    ("display_type", "=", "product"),
                ]
            )
        )
        linhas.filtered(lambda lin: lin.analytic_distribution != ignorar).write(
            {"analytic_distribution": ignorar}
        )

    def _split_conta(self, empresa, codigo):
        return (
            self.env["account.account"]
            .sudo()
            .with_company(empresa)
            .search([("company_ids", "in", empresa.id), ("code", "=", codigo)], limit=1)
        )

    def _split_criar_envio(self, empresa_br, data, linhas):
        """Cria a invoice da SplitBR (sem lançamento) e a
        conta a pagar na SplitUS/SplitCA.
        """
        self.ensure_one()
        if not linhas:
            raise UserError(_("Nada para enviar ao Brasil."))
        if not empresa_br or not empresa_br._split_e_brasil():
            raise UserError(_("Escolha a empresa no Brasil."))
        if _digitos(empresa_br.vat) == CNPJ_CRIACOES:
            raise UserError(_("A Split Criações foi baixada e não emite documentos."))
        origem = self.company_id
        if (
            empresa_br not in self.env.user.company_ids
            or origem not in self.env.user.company_ids
        ):
            raise UserError(_("Você não tem acesso a %s.", empresa_br.name))
        empresas = (origem | empresa_br).ids
        Move = (
            self.env["account.move"].sudo().with_context(allowed_company_ids=empresas)
        )
        Diario = self.env["account.journal"].sudo()

        # Dinheiro entre empresas do grupo: budget IGNORAR nas duas pontas
        # (a parcela continua ligada, para o "Recebido em reais").
        ignorar = self._split_distribuicao_ignorar()

        # 1) Invoice da SplitBR (sem lançamento)
        diario_br = Diario.search(
            [("company_id", "=", empresa_br.id), ("split_documento", "=", "invoice")],
            limit=1,
        )
        if not diario_br:
            diario_br = (
                self.env["res.company"]
                .sudo()
                ._split_criar_diario_invoices_br(empresa_br)
            )
        receita_br = (
            self._split_conta(empresa_br, "400200") or diario_br.default_account_id
        )
        contato_br = (
            origem._split_parceiro_oficial().commercial_partner_id.split_contato_invoice
        )
        invoice_br = Move.with_company(empresa_br).create(
            {
                "move_type": "out_invoice",
                "company_id": empresa_br.id,
                "journal_id": diario_br.id,
                "partner_id": origem._split_parceiro_oficial().id,
                "currency_id": self.currency_id.id,
                "invoice_date": data,
                "date": data,
                "ref": self.name,
                "split_unidade_negocio": self.split_unidade_negocio,
                "split_contato_nome": contato_br or False,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": linha.name,
                            "split_servico": linha.split_servico,
                            "split_parcela_id": linha.split_parcela_id.id,
                            "split_parcela": linha.split_parcela,
                            "analytic_distribution": ignorar,
                            "split_justificativa_id": linha.split_justificativa_id.id,
                            "quantity": 1,
                            "price_unit": valor,
                            "tax_ids": [(6, 0, [])],
                            "account_id": receita_br.id,
                        },
                    )
                    for linha, valor in linhas
                ],
            }
        )
        invoice_br.invoice_date_due = max(data, self.invoice_date_due or data)
        invoice_br._split_numerar_comercial()

        # 2) Conta a pagar na SplitUS/SplitCA
        diario_compra = Diario.search(
            [("company_id", "=", origem.id), ("type", "=", "purchase")],
            order="sequence, id",
            limit=1,
        )
        custo = self._split_conta(origem, "510100") or diario_compra.default_account_id
        conta_pagar = Move.with_company(origem).create(
            {
                "move_type": "in_invoice",
                "company_id": origem.id,
                "journal_id": diario_compra.id,
                "partner_id": empresa_br._split_parceiro_oficial().id,
                "currency_id": self.currency_id.id,
                "invoice_date": data,
                "date": data,
                "ref": invoice_br.split_numero_comercial,
                "split_intercompany": True,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": f"{linha.split_servico or linha.name or ''} "
                            f"— {self.name}".strip(" —"),
                            "split_parcela_id": linha.split_parcela_id.id,
                            "split_parcela": linha.split_parcela,
                            "analytic_distribution": ignorar,
                            "split_justificativa_id": linha.split_justificativa_id.id,
                            "split_contrato": origem.split_envio_contrato
                            or "fornecedor",
                            "split_servico_ids": [
                                (6, 0, origem.split_envio_servico_ids.ids)
                            ],
                            "quantity": 1,
                            "price_unit": valor,
                            "tax_ids": [(6, 0, [])],
                            "account_id": custo.id,
                        },
                    )
                    for linha, valor in linhas
                ],
            }
        )
        aviso = False
        try:
            with self.env.cr.savepoint():
                conta_pagar.action_post()
        except (UserError, ValidationError) as erro:
            aviso = _("A conta a pagar ficou em rascunho: %s", erro)

        envio = (
            self.env["split.envio.brasil"]
            .sudo()
            .create(
                {
                    "invoice_id": self.id,
                    "empresa_br_id": empresa_br.id,
                    "data": data,
                    "invoice_br_id": invoice_br.id,
                    "conta_pagar_id": conta_pagar.id,
                    "aviso": aviso,
                    "linha_ids": [
                        (0, 0, {"origem_linha_id": linha.id, "valor": valor})
                        for linha, valor in linhas
                    ],
                }
            )
        )
        invoice_br.split_envio_origem_id = envio
        conta_pagar.split_envio_origem_id = envio
        return envio


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    split_valor_brasil = fields.Monetary(
        "Vai para o Brasil",
        currency_field="currency_id",
        copy=False,
        help="Só no envio parcial: quanto desta linha vai para o Brasil.",
    )

    def _split_brasil_restante(self):
        self.ensure_one()
        enviado = sum(
            self.env["split.envio.brasil.linha"]
            .sudo()
            .search(
                [("origem_linha_id", "=", self.id), ("envio_id.cancelado", "=", False)]
            )
            .mapped("valor")
        )
        return max(round(self.price_subtotal - enviado, 2), 0)


class SplitEnvioBrasil(models.Model):
    _name = "split.envio.brasil"
    _description = "Envio de invoice da SplitUS/SplitCA ao Brasil"
    _order = "data desc, id desc"

    invoice_id = fields.Many2one(
        "account.move",
        "Invoice de origem",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="invoice_id.company_id", store=True)
    currency_id = fields.Many2one(related="invoice_id.currency_id", store=True)
    empresa_br_id = fields.Many2one("res.company", "Empresa no Brasil", required=True)
    data = fields.Date(required=True)
    linha_ids = fields.One2many("split.envio.brasil.linha", "envio_id", "Linhas")
    valor_total = fields.Monetary("Valor", compute="_compute_valor_total", store=True)
    invoice_br_id = fields.Many2one(
        "account.move", "Invoice da SplitBR", ondelete="set null"
    )
    conta_pagar_id = fields.Many2one(
        "account.move", "Conta a pagar", ondelete="set null"
    )
    numero_br = fields.Char(
        related="invoice_br_id.split_numero_comercial",
        string="Nº da invoice da SplitBR",
    )
    aviso = fields.Char()
    cancelado = fields.Boolean("Desfeito", readonly=True)

    def action_desfazer(self):
        """Cancela a invoice da SplitBR (o número fica, cancelado) e a conta a pagar."""
        if not self.env.user.has_group("account.group_account_manager"):
            raise UserError(
                _(
                    "Só quem administra a contabilidade pode desfazer um envio ao "
                    "Brasil."
                )
            )
        for envio in self.sudo():
            if envio.cancelado:
                continue
            empresas = envio.company_id | envio.empresa_br_id
            if not empresas <= self.env.user.company_ids:
                raise UserError(_("Você não tem acesso às duas empresas deste envio."))
            pagar = envio.conta_pagar_id
            if pagar and pagar.state == "posted":
                if pagar.payment_state not in ("not_paid", False):
                    raise UserError(
                        _(
                            "A conta a pagar %s já tem pagamento: desfaça o pagamento "
                            "antes.",
                            pagar.name,
                        )
                    )
                pagar.button_draft()
            if pagar and pagar.state == "draft":
                pagar.button_cancel()
            if envio.invoice_br_id and envio.invoice_br_id.state == "draft":
                envio.invoice_br_id.button_cancel()
            envio.cancelado = True
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    @api.depends("linha_ids.valor")
    def _compute_valor_total(self):
        for envio in self:
            envio.valor_total = round(sum(envio.linha_ids.mapped("valor")), 2)

    def action_abrir(self):
        self.ensure_one()
        alvo = self.env.context.get("alvo", "invoice_br_id")
        return {
            "type": "ir.actions.act_window",
            "res_model": "account.move",
            "res_id": self[alvo].id,
            "view_mode": "form",
        }


class SplitEnvioBrasilLinha(models.Model):
    _name = "split.envio.brasil.linha"
    _description = "Linha de envio ao Brasil"

    envio_id = fields.Many2one(
        "split.envio.brasil", required=True, ondelete="cascade", index=True
    )
    # Apagar a invoice (rascunho, com envios desfeitos) leva junto o histórico do envio.
    origem_linha_id = fields.Many2one(
        "account.move.line",
        "Linha da invoice",
        required=True,
        index=True,
        ondelete="cascade",
    )
    currency_id = fields.Many2one(related="envio_id.currency_id")
    valor = fields.Monetary()


class SplitEnvioBrasilAssistente(models.TransientModel):
    _name = "split.envio.brasil.assistente"
    _description = "Novo envio ao Brasil"

    invoice_id = fields.Many2one("account.move", required=True)
    currency_id = fields.Many2one(related="invoice_id.currency_id")
    empresa_br_id = fields.Many2one(
        "res.company",
        "Empresa no Brasil",
        required=True,
        domain="[('currency_id.name', '=', 'BRL')]",
    )
    data = fields.Date(
        "Data do envio", required=True, default=fields.Date.context_today
    )
    linha_ids = fields.One2many(
        "split.envio.brasil.assistente.linha", "assistente_id", "Linhas"
    )
    total = fields.Monetary("Total do envio", compute="_compute_total")

    @api.depends("linha_ids.valor")
    def _compute_total(self):
        for w in self:
            w.total = sum(w.linha_ids.mapped("valor"))

    def action_confirmar(self):
        self.ensure_one()
        linhas = []
        for item in self.linha_ids:
            restante = item.origem_linha_id._split_brasil_restante()
            if item.valor < 0 or round(item.valor, 2) > restante:
                raise UserError(
                    _(
                        "%(l)s: o valor passa do que falta enviar (%(r).2f).",
                        l=item.descricao,
                        r=restante,
                    )
                )
            if round(item.valor, 2) > 0:
                linhas.append((item.origem_linha_id, round(item.valor, 2)))
        envio = self.invoice_id._split_criar_envio(
            self.empresa_br_id, self.data, linhas
        )
        if envio.aviso:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Envio criado"),
                    "message": envio.aviso,
                    "type": "warning",
                    "sticky": True,
                    "next": {"type": "ir.actions.client", "tag": "soft_reload"},
                },
            }
        return {"type": "ir.actions.client", "tag": "soft_reload"}


class SplitEnvioBrasilAssistenteLinha(models.TransientModel):
    _name = "split.envio.brasil.assistente.linha"
    _description = "Linha do novo envio ao Brasil"

    assistente_id = fields.Many2one(
        "split.envio.brasil.assistente", required=True, ondelete="cascade"
    )
    origem_linha_id = fields.Many2one(
        "account.move.line", "Linha da invoice", required=True
    )
    currency_id = fields.Many2one(related="assistente_id.currency_id")
    descricao = fields.Char(compute="_compute_info")
    parcela = fields.Char(compute="_compute_info")
    restante = fields.Monetary("Falta enviar", compute="_compute_info")
    valor = fields.Monetary("Enviar agora")

    @api.depends("origem_linha_id")
    def _compute_info(self):
        for item in self:
            linha = item.origem_linha_id
            item.descricao = linha.split_servico or linha.name or ""
            item.parcela = (
                " + ".join(linha.split_projetos_linha())
                + (f" · {linha.split_parcela}" if linha.split_parcela else "")
                if linha
                else ""
            )
            item.restante = linha._split_brasil_restante() if linha else 0


class AccountMoveBotao(models.Model):
    _inherit = "account.move"

    @api.depends("split_numero_comercial")
    def _compute_name_placeholder(self):  # pylint: disable=missing-return
        super()._compute_name_placeholder()
        for move in self:
            if move.split_sem_lancamento:
                move.name_placeholder = move.split_numero_comercial or False

    def _get_move_display_name(self, show_ref=False):
        if self.split_sem_lancamento:
            numero = self.split_numero_comercial or _("sem número")
            if self.state == "cancel":
                return _("Invoice %s (cancelada)", numero)
            return _("Invoice %s", numero)
        return super()._get_move_display_name(show_ref=show_ref)

    def button_draft(self):
        for move in self:
            if move.split_brasil_envio_ids.filtered(lambda e: not e.cancelado):
                raise UserError(
                    _(
                        "%s já foi enviada ao Brasil. Para mudar a invoice, desfaça "
                        "antes os envios "
                        "(aba Brasil) — isso cancela a invoice da SplitBR e a conta a "
                        "pagar.",
                        move.name,
                    )
                )
        return super().button_draft()

    @api.depends("journal_id")
    def _compute_hide_post_button(self):  # pylint: disable=missing-return
        super()._compute_hide_post_button()
        for move in self:
            if move.split_sem_lancamento:
                move.hide_post_button = True
