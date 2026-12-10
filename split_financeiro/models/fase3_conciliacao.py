# pylint: disable=consider-merging-classes-inherited
"""Fase 3.3 — conciliação das receitas.

- Contas bancárias da Animation, da Service e do Instituto (as da Studio, da
  SplitUS e da SplitCA já existem).
- Entrada vinda da SplitUS/SplitCA deixa de ser mútuo (115400): é o pagamento
  da NF e do recibo (112300), feito no "Recebimento na SplitBR".
- PTAX de venda do BACEN como taxa oficial do Odoo nas empresas brasileiras
  (dólar, dólar canadense e euro), para as contas em moeda estrangeira.
- Parcelas calculadas pelo Odoo a partir da data de corte (recebido, situação,
  data) e travadas na importação da planilha.
- Receita sem documento: aviso vermelho e duas confirmações na conciliação.
- Outras Receitas da era Odoo publicadas no BigQuery (t_outras_receitas).
"""

import logging
import re
from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .configurar_brasil import MODELOS_POR_PREFIXO

_logger = logging.getLogger(__name__)

# (nome, código, conta, nome da conta, tipo, moeda, número, conta principal, prefixo do
# extrato)
DIARIOS_EMPRESAS_BR = {
    "09551843000150": [  # Split Animation
        (
            "BB 2246-2 - Animation Recebimento",
            "B2246",
            "101501",
            "BB 2246-2 - Animation Recebimento",
            "bank",
            "2246-2",
            "2246-2",
            "BB-2246-2",
        ),
        (
            "Inter 6024379-1 - Animation Pagamento",
            "I6024",
            "101502",
            "INTER 6024379-1 - Animation Pagamento",
            "bank",
            "6024379-1",
            "6024379-1",
            "INTER-6024379-1",
        ),
        (
            "Santander 130054459 - Riofilme - CDT - Captação",
            "S0544",
            "101503",
            "SANTANDER 130054459 - Riofilme - CDT - Captação",
            "bank",
            "130054459",
            "130054459",
            "SANTANDER-130054459",
        ),
        (
            "BB 2246-2 - INV - Animation Recebimento - Investimento",
            "A2246",
            "101504",
            "BB 2246-2 - INV - Animation Recebimento - Investimento",
            "bank",
            None,
            "2246-2",
            "BB-2246-2-INV",
        ),
        (
            "Santander 130054459 - INV - Riofilme - CDT - Investimento",
            "A0544",
            "101505",
            "SANTANDER 130054459 - INV - Riofilme - CDT - Investimento",
            "bank",
            None,
            "130054459",
            "SANTANDER-130054459-INV",
        ),
        (
            "Cartão BB 3665 - Animation",
            "C3665",
            "202400",
            "Cartão de crédito BB final 3665",
            "credit",
            None,
            "Cartão 3665 - Animation",
            "CARTAO-3665",
        ),
    ],
    "48826878000107": [  # Split Service
        (
            "BB 9070-0 - Service Recebimento",
            "B9070",
            "101601",
            "BB 9070-0 - Service Recebimento",
            "bank",
            "9070-0",
            "9070-0",
            "BB-9070-0",
        ),
        (
            "BB 9070-0 - INV - Rende Fácil - Service - Investimento",
            "R9070",
            "101602",
            "BB 9070-0 - INV - Rende Fácil - Service - Investimento",
            "bank",
            None,
            "9070-0",
            "BB-9070-0-INV-RENDEFACIL",
        ),
        (
            "Inter 30635345-8 - Service Pagamento",
            "I3063",
            "101603",
            "INTER 30635345-8 - Service Pagamento",
            "bank",
            "30635345-8",
            "30635345-8",
            "INTER-30635345-8",
        ),
        (
            "Itaú 993023 - Service",
            "IT993",
            "101604",
            "ITAU 993023 - Service",
            "bank",
            "993023",
            "993023",
            "ITAU-993023",
        ),
    ],
    "54508123000167": [  # Instituto de Inovação Split
        (
            "BB 10750-6 - Instituto",
            "B1075",
            "101701",
            "BB 10750-6 - Instituto",
            "bank",
            "10750-6",
            "10750-6",
            "BB-10750-6",
        ),
    ],
}
REGRAS_ENTRADA_GRUPO = ("Mútuo - Split USA (entrada)", "Mútuo - Split Canada (entrada)")

# Receitas: contas por país
CONTAS_RECEITA_BR = ("400100", "400200", "400300", "400400", "440200", "460400")
CONTAS_RECEITA_EXT = ("400000", "440100", "460100")
# Receita sem documento: aviso vermelho + duas confirmações
CONTAS_EXIGEM_DOCUMENTO_BR = ("400100", "400200", "400400")
CONTAS_EXIGEM_DOCUMENTO_EXT = ("400000",)
DOCUMENTOS = ("nfse", "recibo", "invoice")


def _digitos(texto):
    return re.sub(r"\D", "", texto or "")


def data_de_corte(env):
    config = env["split.bigquery.config"].sudo().search([], limit=1)
    return (
        config.pago_odoo_desde
        if config and config.pago_odoo_desde
        else date(2027, 1, 1)
    )


def contas_receita(env, empresa, so_documento=False):
    brasil = empresa.currency_id.name == "BRL"
    if so_documento:
        codigos = CONTAS_EXIGEM_DOCUMENTO_BR if brasil else CONTAS_EXIGEM_DOCUMENTO_EXT
    else:
        codigos = CONTAS_RECEITA_BR if brasil else CONTAS_RECEITA_EXT
    return (
        env["account.account"]
        .sudo()
        .with_company(empresa)
        .search([("company_ids", "in", empresa.id), ("code", "in", list(codigos))])
    )


# ----------------------------------------------------------------------
# Contas bancárias e regras
# ----------------------------------------------------------------------
class ResCompany(models.Model):
    _inherit = "res.company"

    def _split_diarios_br(self, empresa):
        rel = super()._split_diarios_br(empresa)
        rel.extend(self._split_contas_bancarias_br(empresa))
        rel.extend(self._split_regras_entrada_grupo(empresa))
        return rel

    def _split_contas_bancarias_br(self, empresa):
        lista = DIARIOS_EMPRESAS_BR.get(_digitos(empresa.vat))
        if not lista:
            return []
        rel = []
        Diario = self.env["account.journal"].sudo().with_context(active_test=False)
        Conta = self.env["account.account"].sudo().with_company(empresa)
        Banco = self.env["res.partner.bank"].sudo().with_context(active_test=False)
        dom = [("company_ids", "in", empresa.id)]
        criados = Diario.browse()
        for nome, codigo, conta_cod, conta_nome, tipo, numero, pai, prefixo in lista:
            ja = Diario.search(
                [("company_id", "=", empresa.id), ("code", "=", codigo)], limit=1
            )
            if not ja and numero:
                contas = Banco.search(
                    [
                        ("acc_number", "=", numero),
                        ("company_id", "in", (empresa.id, False)),
                    ]
                )
                ja = Diario.search(
                    [
                        ("company_id", "=", empresa.id),
                        ("bank_account_id", "in", contas.ids),
                    ],
                    limit=1,
                )
            if ja:
                continue
            conta = Conta.search(dom + [("code", "=", conta_cod)], limit=1)
            if not conta:
                conta = Conta.create(
                    {
                        "code": conta_cod,
                        "name": conta_nome,
                        "reconcile": tipo == "credit",
                        "account_type": "liability_credit_card"
                        if tipo == "credit"
                        else "asset_cash",
                        "company_ids": [(6, 0, [empresa.id])],
                    }
                )
            vals = {
                "name": nome,
                "code": codigo,
                "type": tipo,
                "company_id": empresa.id,
                "default_account_id": conta.id,
                "split_prefixo": prefixo,
            }
            if numero and tipo == "bank":
                vals["bank_acc_number"] = numero
            if pai and pai != numero and "split_observacao" in Diario._fields:
                vals["split_observacao"] = f"Conta principal: {pai}"
            diario = Diario.with_company(empresa).create(vals)
            criados |= diario
            if "-INV" not in prefixo:
                for comeco, xmlid in MODELOS_POR_PREFIXO:
                    if prefixo.startswith(comeco):
                        modelo = self.env.ref(xmlid, raise_if_not_found=False)
                        if modelo:
                            diario.split_sheet_mapping_id = modelo
                        break
        if criados:
            rel.append(
                f"{empresa.name}: {len(criados)} conta(s) bancária(s) criada(s): "
                + ", ".join(criados.mapped("name"))
            )
        # Banco e Dinheiro genéricos do pacote, sem lançamento: arquivados
        for d in Diario.search(
            [
                ("company_id", "=", empresa.id),
                ("code", "in", ("BNK1", "CSH1")),
                ("active", "=", True),
            ]
        ):
            if (
                not self.env["account.move"]
                .sudo()
                .search_count([("journal_id", "=", d.id)], limit=1)
            ):
                d.active = False
                rel.append(f"{empresa.name}: diário genérico {d.name} arquivado.")
        return rel

    def _split_regras_entrada_grupo(self, empresa):
        regras = (
            self.env["account.reconcile.model"]
            .sudo()
            .search(
                [("company_id", "=", empresa.id), ("name", "in", REGRAS_ENTRADA_GRUPO)]
            )
        )
        if not regras:
            return []
        regras.write({"active": False})
        return [
            f"{empresa.name}: regra(s) {', '.join(regras.mapped('name'))} arquivada(s) "
            f"— "
            "entrada da SplitUS/SplitCA vai pelo Recebimento na SplitBR."
        ]


# ----------------------------------------------------------------------
# PTAX como taxa oficial nas empresas brasileiras
# ----------------------------------------------------------------------
class SplitCambioBacen(models.Model):
    _inherit = "split.cambio.bacen"

    @api.model
    def _buscar_ptax(self, data_ini, data_fim, levantar_erro=False):
        gravadas = super()._buscar_ptax(data_ini, data_fim, levantar_erro=levantar_erro)
        self._split_taxas_br(data_ini)
        return gravadas

    @api.model
    def _split_taxas_br(self, data_ini):
        """No Odoo, a taxa é "quantas unidades da moeda
        valem 1 real" (1 / PTAX venda).
        """
        empresas = (
            self.env["res.company"].sudo().search([("currency_id.name", "=", "BRL")])
        )
        if not empresas:
            return
        Taxa = self.env["res.currency.rate"].sudo()
        moedas = {}
        for codigo in ("USD", "CAD", "EUR"):
            moeda = self.env.ref(f"base.{codigo}", raise_if_not_found=False)
            if moeda:
                if not moeda.active:
                    moeda.active = True
                moedas[codigo] = moeda
        cotacoes = self.sudo().search([("data", ">=", data_ini), ("venda", ">", 0)])
        existentes = {
            (t.company_id.id, t.currency_id.id, t.name): t
            for t in Taxa.search(
                [
                    ("company_id", "in", empresas.ids),
                    ("currency_id", "in", [m.id for m in moedas.values()]),
                    ("name", ">=", data_ini),
                ]
            )
        }
        novos = []
        for cot in cotacoes:
            moeda = moedas.get(cot.moeda)
            if not moeda:
                continue
            valor = 1.0 / cot.venda
            for empresa in empresas:
                atual = existentes.get((empresa.id, moeda.id, cot.data))
                if atual:
                    if abs(atual.rate - valor) > 1e-12:
                        atual.rate = valor
                else:
                    novos.append(
                        {
                            "currency_id": moeda.id,
                            "company_id": empresa.id,
                            "name": cot.data,
                            "rate": valor,
                        }
                    )
        if novos:
            Taxa.create(novos)

    @api.model
    def _split_taxas_br_inicial(self):
        self._split_taxas_br(date(2026, 1, 1))


# ----------------------------------------------------------------------
# Parcelas calculadas pelo Odoo (da data de corte em diante)
# ----------------------------------------------------------------------
def _fracao_paga(move):
    if not move.amount_total:
        return 0.0
    return max(0.0, min(1.0, 1 - (move.amount_residual / move.amount_total)))


def _ultima_data_pagamento(move):
    datas = []
    for linha in move.line_ids.filtered(
        lambda lin: lin.account_id.account_type == "asset_receivable"
    ):
        for parcial in linha.matched_credit_ids | linha.matched_debit_ids:
            datas.append(parcial.max_date)
    return max(datas) if datas else False


class SplitBudgetParcela(models.Model):
    _inherit = "split.budget.parcela"

    split_pelo_odoo = fields.Boolean(
        "Recebido calculado pelo Odoo",
        readonly=True,
        copy=False,
        help="O recebido e a situação vêm dos documentos do Odoo (data de corte em "
        "diante).",
    )

    def _split_documentos_odoo(self):
        corte = data_de_corte(self.env)
        return (
            self.env["account.move.line"]
            .sudo()
            .search(
                [
                    ("split_parcela_id", "in", self.ids),
                    ("display_type", "=", "product"),
                    ("move_id.state", "=", "posted"),
                    ("move_id.move_type", "in", ("out_invoice", "out_refund")),
                    ("move_id.date", ">=", corte),
                ]
            )
        )

    def _split_bloqueada_importacao(self):
        """Parcela com documento no Odoo (da data de corte em diante): a importação
        da planilha não mexe mais no recebido nem na situação."""
        self.ensure_one()
        return bool(self._split_documentos_odoo())

    def _split_atualizar_pelo_odoo(self):  # noqa: C901
        Ptax = self.env["split.cambio.bacen"].sudo()
        linhas = self._split_documentos_odoo()
        por_parcela = {}
        for linha in linhas:
            por_parcela.setdefault(
                linha.split_parcela_id.id, self.env["account.move.line"]
            )
            por_parcela[linha.split_parcela_id.id] |= linha
        for parcela in self:
            docs = por_parcela.get(parcela.id)
            if not docs:
                if parcela.split_pelo_odoo:
                    # Os documentos do Odoo sumiram (desfeitos ou apagados): volta a
                    # pendente.
                    parcela.sudo().write(
                        {
                            "valor_recebido_moeda": 0.0,
                            "valor_recebido_reais": 0.0,
                            "data_recebimento": False,
                            "situacao": "pendente",
                            "split_pelo_odoo": False,
                        }
                    )
                continue
            moeda = parcela.budget_id.split_moeda or "BRL"
            recebido_moeda = recebido_reais = 0.0
            data_cliente = data_brasil = False
            tem_brasil = False
            for linha in docs:
                move = linha.move_id
                sinal = -1 if move.move_type == "out_refund" else 1
                fracao = _fracao_paga(move)
                pago = _ultima_data_pagamento(move) if fracao else False
                brasil = (
                    move.company_id.currency_id.name == "BRL"
                    and move.journal_id.split_documento in ("nfse", "recibo")
                )
                if brasil:
                    tem_brasil = True
                    recebido_reais += sinal * abs(linha.balance) * fracao
                    if pago:
                        data_brasil = max(data_brasil, pago) if data_brasil else pago
                if not move.split_intercompany:
                    # Documento do cliente final: recebido na moeda do projeto.
                    if move.currency_id.name == moeda:
                        recebido_moeda += sinal * linha.price_total * fracao
                    elif brasil and linha.split_valor_moeda:
                        recebido_moeda += sinal * linha.split_valor_moeda * fracao
                    if pago:
                        data_cliente = max(data_cliente, pago) if data_cliente else pago
            data = data_brasil or data_cliente
            if not tem_brasil and moeda != "BRL" and recebido_moeda:
                recebido_reais = recebido_moeda * (
                    Ptax.taxa(moeda, data or fields.Date.context_today(self)) or 0
                )
            if moeda == "BRL":
                recebido_moeda = 0.0
                base, recebido = parcela.valor_previsto_reais or 0.0, recebido_reais
            else:
                base, recebido = parcela.valor_moeda or 0.0, recebido_moeda
            if recebido <= 0.005:
                situacao = "pendente"
            elif base and recebido >= base - 0.01:
                situacao = "recebida"
            else:
                situacao = "parcial"
            vals = {
                "valor_recebido_moeda": round(recebido_moeda, 2),
                "valor_recebido_reais": round(recebido_reais, 2),
                "data_recebimento": data,
                "situacao": situacao,
                "split_pelo_odoo": True,
            }
            vals = {k: v for k, v in vals.items() if parcela[k] != v}
            if vals:
                parcela.sudo().write(vals)

    @api.model
    def _split_recalcular_pelo_odoo(self):
        """Atualização do módulo: recalcula as parcelas que têm documento do Odoo."""
        linhas = (
            self.env["account.move.line"]
            .sudo()
            .search([("split_parcela_id", "!=", False)])
        )
        parcelas = linhas.mapped("split_parcela_id") | self.sudo().search(
            [("split_pelo_odoo", "=", True)]
        )
        parcelas._split_atualizar_pelo_odoo()

    @api.model
    def _split_atualizar_dos_moves(self, moves):
        parcelas = moves.sudo().mapped("line_ids.split_parcela_id")
        if parcelas:
            parcelas._split_atualizar_pelo_odoo()


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    split_valor_moeda = fields.Monetary(
        "Valor na moeda do projeto",
        currency_field="currency_id",
        copy=False,
        help="NF/recibo de cliente do exterior: quanto da moeda do projeto esta linha "
        "recebeu "
        "(preenchido pelo Recebimento na SplitBR).",
    )


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    @api.model_create_multi
    def create(self, vals_list):
        parciais = super().create(vals_list)
        moves = parciais.mapped("debit_move_id.move_id") | parciais.mapped(
            "credit_move_id.move_id"
        )
        self.env["split.budget.parcela"]._split_atualizar_dos_moves(moves)
        return parciais

    def unlink(self):
        moves = self.mapped("debit_move_id.move_id") | self.mapped(
            "credit_move_id.move_id"
        )
        res = super().unlink()
        self.env["split.budget.parcela"]._split_atualizar_dos_moves(moves.exists())
        return res


class AccountMove(models.Model):
    _inherit = "account.move"

    def _post(self, soft=True):
        feito = super()._post(soft=soft)
        self.env["split.budget.parcela"]._split_atualizar_dos_moves(feito)
        return feito

    def button_draft(self):
        res = super().button_draft()
        self.env["split.budget.parcela"]._split_atualizar_dos_moves(self)
        return res

    def button_cancel(self):
        res = super().button_cancel()
        self.env["split.budget.parcela"]._split_atualizar_dos_moves(self)
        return res


# ----------------------------------------------------------------------
# Receita sem documento (conciliação bancária)
# ----------------------------------------------------------------------
class AccountBankStatementLine(models.Model):
    _inherit = "account.bank.statement.line"

    split_receita_sem_doc = fields.Boolean(
        "É receita sem documento",
        copy=False,
        help="Entrada lançada direto na receita, sem NF, recibo ou invoice.",
    )
    split_receita_sem_doc_confirma = fields.Boolean(
        "Confirmo: esta receita não terá NF, recibo nem invoice", copy=False
    )
    split_alerta_sem_doc = fields.Char(compute="_compute_split_alerta_sem_doc")

    def _split_contas_sem_doc(self):
        """Contas de receita que, nesta conciliação, entram sem documento."""
        self.ensure_one()
        exigem = contas_receita(self.env, self.company_id, so_documento=True)
        contas = self.env["account.account"]
        for line in (self.reconcile_data_info or {}).get("data", []):
            if line.get("kind") in ("liquidity", "suspense"):
                continue
            if line.get("id") or line.get("counterpart_line_ids"):
                continue
            conta_id = (line.get("account_id") or [False])[0]
            if conta_id and conta_id in exigem.ids:
                contas |= exigem.browse(conta_id)
        return contas

    @api.depends("reconcile_data_info")
    def _compute_split_alerta_sem_doc(self):
        for st in self:
            contas = st._split_contas_sem_doc() if st.id else False
            st.split_alerta_sem_doc = (
                _(
                    "Receita sem documento (%s): marque as duas confirmações abaixo "
                    "para reconciliar.",
                    ", ".join(contas.with_company(st.company_id).mapped("code")),
                )
                if contas
                else False
            )

    def reconcile_bank_line(self):
        for st in self:
            contas = st._split_contas_sem_doc()
            if contas and not (
                st.split_receita_sem_doc and st.split_receita_sem_doc_confirma
            ):
                raise UserError(
                    _(
                        "Esta entrada vai direto para a receita (%s) sem NF, recibo ou "
                        "invoice.\n\n"
                        'Se for isso mesmo, marque as duas confirmações ("É receita '
                        'sem documento" e '
                        '"Confirmo...") na aba Operação manual e reconcilie de novo. '
                        "Se houver documento, "
                        "ligue a entrada a ele.",
                        ", ".join(contas.with_company(st.company_id).mapped("code")),
                    )
                )
        return super().reconcile_bank_line()


# ----------------------------------------------------------------------
# Outras Receitas da era Odoo e cadastros internos (BigQuery)
# ----------------------------------------------------------------------
class SplitBigqueryConfig(models.Model):
    _inherit = "split.bigquery.config"

    def _split_fontes(self):
        fontes = super()._split_fontes()
        fontes["t_outras_receitas"] = [
            (self.env["account.analytic.line"].sudo(), []),
            (self.env["account.move.line"].sudo(), []),
        ]
        return fontes

    def _split_assinaturas_atuais(self):
        res = super()._split_assinaturas_atuais()
        internos = ",".join(
            str(i)
            for i in sorted(
                self.env["res.partner"]
                .sudo()
                .with_context(active_test=False)
                .search([("split_cadastro_interno", "=", True)])
                .ids
            )
        )
        res["t_parametros"] = res.get("t_parametros", "") + f";internos={internos}"
        return res

    def _tabelas(self):
        tabelas = super()._tabelas()
        tabelas["t_outras_receitas"] = self._split_tabela_outras_receitas()
        esquema, linhas = tabelas.get("t_parametros", ([], []))
        internos = (
            self.env["res.partner"]
            .sudo()
            .with_context(active_test=False)
            .search([("split_cadastro_interno", "=", True)])
        )
        linhas = list(linhas) + [
            {
                "chave": "cadastros_internos",
                "valor": ",".join(str(i) for i in sorted(internos.ids)),
            }
        ]
        tabelas["t_parametros"] = (esquema, linhas)
        return tabelas

    def _split_tabela_outras_receitas(self):
        """Receitas lançadas no Odoo (da data de corte em diante), por budget.
        Projeto: só o que não está ligado a parcela (a parcela já vem da
        t_receitas_projetos). Departamento: tudo. Com Faturamento = nasceu de
        NF, recibo ou invoice. Valor em reais (empresa de fora: PTAX de venda do
        dia)."""

        def texto(nome):
            return {"name": nome, "type": "STRING"}

        esquema = [
            texto("id"),
            texto("budget"),
            {"name": "data", "type": "DATE"},
            texto("mes"),
            texto("tipo"),
            texto("descricao"),
            texto("conta"),
            texto("empresa"),
            {"name": "valor_reais", "type": "FLOAT64"},
        ]
        corte = data_de_corte(self.env)
        coluna = self.env["account.analytic.line"]._split_coluna_budget()
        if not coluna:
            return esquema, []
        Ptax = self.env["split.cambio.bacen"].sudo()
        linhas = []
        Linha = self.env["account.analytic.line"].sudo()
        for empresa in self.env["res.company"].sudo().search([]):
            contas = contas_receita(self.env, empresa)
            if not contas:
                continue
            for al in Linha.search(
                [
                    ("company_id", "=", empresa.id),
                    ("date", ">=", corte),
                    ("general_account_id", "in", contas.ids),
                    (coluna, "!=", False),
                ]
            ):
                budget = al[coluna]
                if (budget.name or "").strip().upper() == "IGNORAR":
                    continue
                aml = al.move_line_id
                if budget.split_natureza == "PROJETO" and aml.split_parcela_id:
                    continue
                valor = al.amount
                moeda = empresa.currency_id.name
                if moeda != "BRL":
                    valor = valor * (Ptax.taxa(moeda, al.date) or 0.0)
                documento = aml.move_id.journal_id.split_documento in DOCUMENTOS
                linhas.append(
                    {
                        "id": str(al.id),
                        "budget": budget.name or "",
                        "data": al.date.isoformat(),
                        "mes": al.date.strftime("%Y-%m"),
                        "tipo": "outras_com_faturamento"
                        if documento
                        else "outras_sem_faturamento",
                        "descricao": al.name or "",
                        "conta": al.general_account_id.with_company(empresa).code or "",
                        "empresa": empresa.name or "",
                        "valor_reais": round(valor, 2),
                    }
                )
        return esquema, linhas
