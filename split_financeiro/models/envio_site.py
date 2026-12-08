# pylint: disable=consider-merging-classes-inherited
"""Contas lançadas direto no Odoo que aparecem no site (fase 2c).

Ao confirmar uma conta a pagar criada no Odoo com budget, uma janela pede,
para cada budget, em qual linha do site o valor deve entrar: uma linha do
mesmo contato naquele budget, uma linha nova, ou nenhuma ("não mostrar").

A escolha fica guardada em split.envio.site. O valor só vai ao site depois
da baixa (parcial ou total), já travado. Se a baixa for desfeita, sai.
No Supabase, a parte do Odoo fica em valor_odoo; valor_produtor (calculada
pelo próprio Supabase) é o que a caixa Despesas do site enxerga.
"""

import logging
import uuid

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .despesa_site import MESES, brl_texto, texto_vencimentos

_logger = logging.getLogger(__name__)

# Fase 2c desligada: o Odoo não soma mais valores nas células do site. O que
# o financeiro lança direto no Odoo aparece só no PAGO (e, depois, na aba ODOO).
# Com o envio desligado, o cron retira do site o que já tinha sido somado.
ENVIO_ATIVO = False

COLUNAS_COPIADAS = (
    "budget",
    "depto_origem",
    "ordem_linha",
    "tipo_selecao",
    "id_colaborador",
    "nome_completo",
    "razao_social",
    "cpf_cnpj",
    "eh_freela",
    "contrato",
    "vigencia_contrato",
    "servico",
    "id_servico",
    "justificativa",
    "id_justificativa",
    "infos_incentivados",
    "grupinho",
    "key_cadastro",
    "styles",
    "links",
    "origem",
)


def rotulo_do_mes(data):
    return f"{MESES[data.month - 1]}.{data.year}" if data else ""


def id_registro(id_linha, mes):
    """Mesma regra do site (main.py): uuid5 de 'id_linha|mes'."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{id_linha}|{mes}"))


class SplitEnvioSite(models.Model):
    _name = "split.envio.site"
    _description = "Conta do Odoo mostrada no site"
    _order = "id desc"

    move_id = fields.Many2one(
        "account.move", "Conta a pagar", index=True, ondelete="set null"
    )
    move_line_id = fields.Many2one(
        "account.move.line", "Linha da conta", index=True, ondelete="set null"
    )
    budget_id = fields.Many2one("account.analytic.account", "Budget", required=True)
    porcentagem = fields.Float("% do budget na linha", default=100.0)
    partner_id = fields.Many2one("res.partner", "Cadastro")
    mes = fields.Char("Mês no site")
    id_linha = fields.Char("Linha do site", index=True)
    nova_linha = fields.Boolean("Linha nova no site")
    nao_enviar = fields.Boolean("Não mostrar no site")
    id_despesa = fields.Char(
        "Célula do site", compute="_compute_id_despesa", store=True, index=True
    )
    valor_enviado = fields.Float(
        "Valor no site (BRL)",
        digits=(16, 2),
        readonly=True,
        help="Quanto desta conta está somado hoje na célula do site.",
    )
    enviado_vencimentos = fields.Char(readonly=True, copy=False)

    _sql_constraints = [
        (
            "linha_budget_uniq",
            "unique(move_line_id, budget_id)",
            "Esta linha da conta já tem destino no site para este budget.",
        ),
    ]

    def unlink(self):
        if any(r.valor_enviado > 0.005 for r in self):
            raise UserError(
                _(
                    "Este valor já está no site. Desfaça a baixa da conta, espere "
                    "1 minuto (o Odoo tira o valor do site) e tente de novo."
                )
            )
        return super().unlink()

    @api.depends("id_linha", "mes")
    def _compute_id_despesa(self):
        for rec in self:
            rec.id_despesa = (
                id_registro(rec.id_linha, rec.mes)
                if rec.id_linha and rec.mes
                else False
            )

    # --- quanto deve estar no site ------------------------------------
    def _split_valor_brl(self):
        """Valor em reais desta parte da linha (porcentagem do budget)."""
        self.ensure_one()
        linha = self.move_line_id
        if not linha:
            return 0.0
        move = linha.move_id
        fracao = (self.porcentagem or 0.0) / 100.0
        if move.currency_id == self.env.ref("base.BRL"):
            return round(linha.price_subtotal * fracao, 2)
        if linha.split_valor_brl:
            return round(linha.split_valor_brl * fracao, 2)
        taxa = linha.split_cambio_taxa or self.env["split.cambio.bacen"].sudo().taxa(
            move.currency_id.name, move.invoice_date or move.date
        )
        return round(linha.price_subtotal * taxa * fracao, 2)

    def _split_valor_desejado(self):
        self.ensure_one()
        if not ENVIO_ATIVO:
            return 0.0
        move = self.move_line_id.move_id
        if self.nao_enviar or not move or move.state != "posted":
            return 0.0
        if move.payment_state not in ("partial", "paid", "in_payment"):
            return 0.0
        return self._split_valor_brl()

    # --- envio ao Supabase (cron, a cada minuto) ----------------------
    @api.model
    def _split_enviar(self, cliente):
        for env in self.search([("nao_enviar", "=", False), ("id_linha", "!=", False)]):
            try:
                env._split_enviar_um(cliente)
            except Exception:
                _logger.exception(
                    "Split: falha ao mandar ao site a conta %s", env.move_id.name
                )
        # Destino sem linha da conta e sem nada no site: pode sair.
        self.search([("move_line_id", "=", False), ("valor_enviado", "=", 0)]).unlink()

    def _split_enviar_um(self, cliente):
        self.ensure_one()
        desejado = self._split_valor_desejado()
        delta = round(desejado - (self.valor_enviado or 0.0), 2)
        filtro = {"id_despesa": f"eq.{self.id_despesa}"}
        if abs(delta) < 0.005 and desejado <= 0.005:
            return  # nada no site e nada a mandar: não precisa nem calcular
        vencimentos = texto_vencimentos(self.env, self.id_despesa, {self.id: desejado})
        if abs(delta) < 0.005:
            # Valor igual; só o vencimento da conta mudou.
            if vencimentos != (self.enviado_vencimentos or ""):
                cliente.alterar(
                    "despesas_projetos", filtro, {"vencimentos": vencimentos}
                )
                self.write({"enviado_vencimentos": vencimentos})
            return
        atual = cliente.ler("despesas_projetos", "*", filtro)
        if atual:
            r = atual[0]
            valor = round(float(r.get("valor") or 0) + delta, 2)
            valor_odoo = round(float(r.get("valor_odoo") or 0) + delta, 2)
            produtor = round(valor - valor_odoo, 2)
            if valor <= 0.005 and produtor <= 0.005:
                cliente.apagar("despesas_projetos", filtro)
            else:
                bloqueado, situacao = self._split_trava(valor_odoo)
                cliente.alterar(
                    "despesas_projetos",
                    filtro,
                    {
                        "valor": valor,
                        "valor_odoo": valor_odoo,
                        "bloqueado": bloqueado,
                        "situacao_odoo": situacao,
                        "vencimentos": vencimentos,
                    },
                )
        elif delta > 0:
            registro = self._split_registro_novo(cliente, delta)
            registro["vencimentos"] = vencimentos
            cliente.inserir("despesas_projetos", [registro])
        self.write({"valor_enviado": desejado, "enviado_vencimentos": vencimentos})

    def _split_trava(self, valor_odoo):
        """Cadeado da célula: parte do Odoo baixada ou conta do produtor baixada."""
        caixa = (
            self.env["split.despesa.site"]
            .sudo()
            .search([("id_despesa", "=", self.id_despesa)], limit=1)
        )
        produtor_baixado = caixa.situacao in ("parcial", "pago")
        if valor_odoo > 0.005 or produtor_baixado:
            return True, "baixado"
        return False, (
            {"rascunho": "rascunho", "aberto": "em aberto"}.get(caixa.situacao)
            if caixa
            else None
        )

    def _split_registro_novo(self, cliente, valor):
        """Célula nova: copia os dados de outra célula da mesma linha do site,
        ou monta a partir do cadastro, se a linha for nova."""
        base = {}
        if not self.nova_linha:
            outras = cliente.ler(
                "despesas_projetos", "*", {"id_linha": f"eq.{self.id_linha}"}
            )
            base = outras[0] if outras else {}
        if base:
            registro = {c: base.get(c) for c in COLUNAS_COPIADAS}
        else:
            p = self.partner_id
            just = self.move_line_id.split_justificativa_id
            registro = {
                "budget": self.budget_id.name,
                "depto_origem": self.budget_id.name,
                "ordem_linha": 9999,
                "tipo_selecao": "nome",
                "id_colaborador": "",
                "nome_completo": p.name or "",
                "razao_social": p.split_razao_social or "",
                "cpf_cnpj": p.split_cpf_cnpj or "",
                "eh_freela": "nao",
                "contrato": "",
                "vigencia_contrato": "",
                "servico": "",
                "id_servico": "",
                "justificativa": just.name or "",
                "id_justificativa": str(just.id or ""),
                "infos_incentivados": "",
                "grupinho": "",
                "key_cadastro": str(p.id or ""),
                "styles": {},
                "links": {},
                "origem": "odoo",
            }
        conta = self.move_line_id.account_id
        registro.update(
            {
                "id_despesa": self.id_despesa,
                "id_linha": self.id_linha,
                "mes": self.mes,
                "valor": valor,
                "valor_odoo": valor,
                "bloqueado": True,
                "situacao_odoo": "baixado",
                "categoria": f"{conta.display_name} ({brl_texto(valor)})"
                if conta
                else "",
                "id_categoria": str(conta.id) if conta else "",
                "usuario_ultima_alteracao": "Odoo",
                "data_atualizacao": fields.Datetime.now().isoformat() + "+00:00",
            }
        )
        return registro


# =====================================================================
# Conta a pagar: a janela aparece ao Confirmar
# =====================================================================
class AccountMove(models.Model):
    _inherit = "account.move"

    split_envio_ids = fields.One2many("split.envio.site", "move_id", "Destinos no site")

    def action_post(self):
        if ENVIO_ATIVO and not self.env.context.get("split_sem_janela"):
            pendente = self._split_pendente_de_destino()
            if pendente:
                return self.env["split.envio.wizard"].abrir(*pendente)
        return super().action_post()

    def _split_pendente_de_destino(self):
        """Primeira (linha, budget, %) de conta do Odoo ainda sem destino no site."""
        config = self.env.ref(
            "split_financeiro.split_bigquery_config_principal", raise_if_not_found=False
        )
        if not config or not (
            config.sudo().supabase_url and config.sudo().supabase_chave
        ):
            return None
        budgets = self.env["split.despesa.site"]._split_mapa_budgets()
        ids_budget = set(budgets.values())
        for move in self:
            if (
                move.move_type != "in_invoice"
                or move.split_origem == "site"
                or move.state != "draft"
            ):
                continue
            for linha in move.invoice_line_ids.filtered(
                lambda lin: lin.display_type == "product"
            ):
                for chave, pct in (linha.analytic_distribution or {}).items():
                    for id_conta in str(chave).split(","):
                        if int(id_conta) not in ids_budget:
                            continue
                        existe = (
                            self.env["split.envio.site"]
                            .sudo()
                            .search_count(
                                [
                                    ("move_line_id", "=", linha.id),
                                    ("budget_id", "=", int(id_conta)),
                                ]
                            )
                        )
                        if not existe:
                            return move, linha, int(id_conta), float(pct)
        return None


# =====================================================================
# Janela: em qual linha do site?
# =====================================================================
class SplitEnvioWizard(models.TransientModel):
    _name = "split.envio.wizard"
    _description = "Em qual linha do site?"

    move_id = fields.Many2one("account.move", required=True)
    move_line_id = fields.Many2one("account.move.line", required=True)
    budget_id = fields.Many2one("account.analytic.account", "Budget", required=True)
    porcentagem = fields.Float()
    partner_id = fields.Many2one("res.partner", "Cadastro")
    mes = fields.Char("Mês no site")
    valor_brl = fields.Float("Valor (BRL)", digits=(16, 2))
    resumo = fields.Html(readonly=True)
    opcao_ids = fields.One2many("split.envio.opcao", "wizard_id", "Linhas do site")

    @api.model
    def abrir(self, move, linha, budget_id, pct):
        config = self.env.ref("split_financeiro.split_bigquery_config_principal").sudo()
        cliente = config._cliente_supabase()
        budget = self.env["account.analytic.account"].sudo().browse(budget_id)
        data = move.date or move.invoice_date or fields.Date.today()
        mes = rotulo_do_mes(data)
        provisorio = self.env["split.envio.site"].new(
            {"move_line_id": linha.id, "budget_id": budget_id, "porcentagem": pct}
        )
        valor = provisorio._split_valor_brl()

        # Todas as linhas do budget; as do fornecedor vão para o topo.
        registros = cliente.ler(
            "despesas_projetos",
            "id_linha,id_despesa,mes,valor,key_cadastro,nome_completo,contrato,cpf_cnpj,"
            "justificativa,situacao_odoo,ordem_linha,tipo_selecao",
            {"budget": f"ilike.{(budget.name or '').strip()}"},
        )
        parceiro = move.partner_id
        nome_parceiro = (parceiro.name or "").strip().lower()
        linhas = {}
        for r in registros:
            if (r.get("tipo_selecao") or "") == "departamento":
                continue
            id_linha = r.get("id_linha") or r.get("id_despesa")
            do_fornecedor = bool(parceiro) and (
                str(r.get("key_cadastro") or "").strip() == str(parceiro.id)
                or (r.get("nome_completo") or "").strip().lower() == nome_parceiro
            )
            item = linhas.setdefault(
                id_linha,
                {
                    "id_linha": id_linha,
                    "nome": r.get("nome_completo") or "",
                    "contrato": r.get("contrato") or "",
                    "cpf": r.get("cpf_cnpj") or "",
                    "justificativa": r.get("justificativa") or "",
                    "ordem": r.get("ordem_linha") or 0,
                    "valor_mes": 0.0,
                    "situacao": "",
                    "do_fornecedor": False,
                },
            )
            item["do_fornecedor"] = item["do_fornecedor"] or do_fornecedor
            if (r.get("mes") or "").lower() == mes:
                item["valor_mes"] = float(r.get("valor") or 0)
                item["situacao"] = r.get("situacao_odoo") or ""

        wiz = self.create(
            {
                "move_id": move.id,
                "move_line_id": linha.id,
                "budget_id": budget_id,
                "porcentagem": pct,
                "partner_id": move.partner_id.id,
                "mes": mes,
                "valor_brl": valor,
                "resumo": (
                    f"<b>{move.partner_id.name or 'Sem fornecedor'}</b> · budget "
                    f"<b>{budget.name}</b>"
                    f" · mês <b>{mes}</b> · {brl_texto(valor)}"
                    f"{f' ({pct:g}% da linha)' if pct != 100 else ''}<br/>"
                    f"<i>{linha.name or ''}</i><br/>"
                    f"Linhas no site: "
                    f"{sum(1 for v in linhas.values() if v['do_fornecedor'])} "
                    f"deste fornecedor · "
                    f"{sum(1 for v in linhas.values() if not v['do_fornecedor'])} "
                    f"outras do budget ({len(registros)} registros lidos)"
                ),
                "opcao_ids": [
                    (0, 0, dict(v, ordem=int(v["ordem"] or 0)))
                    for v in sorted(
                        linhas.values(),
                        key=lambda x: (not x["do_fornecedor"], x["ordem"] or 0),
                    )
                ],
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": "Em qual linha do site?",
            "res_model": self._name,
            "res_id": wiz.id,
            "view_mode": "form",
            "target": "new",
        }

    def _escolher(self, id_linha=False, nova=False, nao_enviar=False):
        self.ensure_one()
        self.env["split.envio.site"].sudo().create(
            {
                "move_id": self.move_id.id,
                "move_line_id": self.move_line_id.id,
                "budget_id": self.budget_id.id,
                "porcentagem": self.porcentagem,
                "partner_id": self.partner_id.id,
                "mes": self.mes,
                "id_linha": id_linha,
                "nova_linha": nova,
                "nao_enviar": nao_enviar,
            }
        )
        # Volta ao Confirmar: abre a próxima janela ou lança a conta.
        resultado = self.move_id.action_post()
        if isinstance(resultado, dict):
            return resultado
        return {"type": "ir.actions.client", "tag": "soft_reload"}

    def action_nova_linha(self):
        return self._escolher(id_linha=str(uuid.uuid4()), nova=True)

    def action_nao_enviar(self):
        return self._escolher(nao_enviar=True)


class SplitEnvioOpcao(models.TransientModel):
    _name = "split.envio.opcao"
    _description = "Linha do site para escolher"
    _order = "do_fornecedor desc, ordem, id"

    wizard_id = fields.Many2one("split.envio.wizard", ondelete="cascade")
    id_linha = fields.Char()
    do_fornecedor = fields.Boolean("Deste fornecedor")
    ordem = fields.Integer("Nº")
    nome = fields.Char()
    contrato = fields.Char()
    cpf = fields.Char("CPF/CNPJ")
    justificativa = fields.Char()
    valor_mes = fields.Float("Valor no mês (BRL)", digits=(16, 2))
    situacao = fields.Char("Situação no Odoo")

    def action_usar(self):
        self.ensure_one()
        return self.wizard_id._escolher(id_linha=self.id_linha)
