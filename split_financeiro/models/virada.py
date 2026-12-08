"""Virada para 2027 — "Zerar movimentação" (antes da virada).

Apaga do Odoo todo o movimento de teste/de antes da virada, para 2027 começar
limpo. FICA: cadastros, plano de contas, diários, regras, budgets e parcelas
(com o que veio da planilha), câmbio, configurações, folha PJ, caixa de
despesas do site (as despesas em si) e tudo o que é do site (o planejado).
SAI: extratos importados e suas linhas, conciliações, contas a pagar e a
receber, faturas, NFs e recibos, pagamentos, lançamentos manuais, envios ao
Brasil, recebimentos na SplitBR e as NFs importadas por XML.

Depois, o que o site mostrava vindo do Odoo (situação da conta, categoria,
vencimentos, PAGO, saldos) é mandado de novo, já vazio.

Só o administrador do sistema usa, digitando ZERAR. Depois da virada
(parâmetro split_financeiro.virada_concluida) fica travado.
"""

import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

PARAM_VIRADA = "split_financeiro.virada_concluida"
# Quem pode zerar (ids de usuário, separados por vírgula). Na atualização,
# fica o administrador principal (usuário 2), que é o Victor.
PARAM_QUEM = "split_financeiro.zerar_usuarios"
PALAVRA = "ZERAR"


class SplitZerarMovimento(models.TransientModel):
    _name = "split.zerar.movimento"
    _description = "Zerar a movimentação (antes da virada)"

    resumo = fields.Text("O que vai sair", readonly=True)
    confirmacao = fields.Char("Digite ZERAR para confirmar")
    resultado = fields.Text(readonly=True)

    @api.model
    def _split_checar(self):
        permitidos = {
            int(x)
            for x in (
                self.env["ir.config_parameter"].sudo().get_param(PARAM_QUEM) or "2"
            ).split(",")
            if x.strip().isdigit()
        }
        if (
            not self.env.user.has_group("base.group_system")
            or self.env.uid not in permitidos
        ):
            raise UserError(_("Só o Victor pode zerar a movimentação."))
        if self.env["ir.config_parameter"].sudo().get_param(PARAM_VIRADA):
            raise UserError(
                _(
                    "A virada de 2027 já foi feita: não dá mais para zerar a "
                    "movimentação."
                )
            )
        # Trava automática: existe lançamento confirmado da data de corte em diante
        # (movimento de verdade). Só volta a abrir restaurando um backup.
        from .fase3_conciliacao import data_de_corte

        corte = data_de_corte(self.env)
        reais = (
            self.env["account.move"]
            .sudo()
            .search_count([("state", "=", "posted"), ("date", ">=", corte)], limit=1)
        )
        if reais:
            raise UserError(
                _(
                    "Já existe lançamento confirmado a partir de %s (movimento de "
                    "verdade): "
                    "zerar não é mais permitido.",
                    corte.strftime("%d/%m/%Y"),
                )
            )

    @api.model
    def _split_contagem(self):
        def n(modelo, dominio=None):
            if modelo not in self.env:
                return 0
            return (
                self.env[modelo]
                .sudo()
                .with_context(active_test=False)
                .search_count(dominio or [])
            )

        Move = self.env["account.move"].sudo()
        linhas = [
            ("Linhas de extrato bancário", n("account.bank.statement.line")),
            ("Extratos importados", n("account.bank.statement")),
            (
                "Faturas, NFs, recibos e invoices de clientes",
                n(
                    "account.move",
                    [("move_type", "in", ("out_invoice", "out_refund", "out_receipt"))],
                ),
            ),
            (
                "Contas a pagar (faturas de fornecedor)",
                n(
                    "account.move",
                    [("move_type", "in", ("in_invoice", "in_refund", "in_receipt"))],
                ),
            ),
            (
                "Lançamentos manuais e outros (fora os dos extratos)",
                n(
                    "account.move",
                    [("move_type", "=", "entry"), ("statement_line_id", "=", False)],
                ),
            ),
            ("Pagamentos", n("account.payment")),
            ("Envios ao Brasil", n("split.envio.brasil")),
            ("Recebimentos na SplitBR", n("split.recebimento.br")),
            ("NFs importadas por XML", n("split.nfse")),
        ]
        protegidos = (
            Move.search_count([("inalterable_hash", "!=", False)])
            if "inalterable_hash" in Move._fields
            else 0
        )
        return linhas, protegidos

    @api.model
    def default_get(self, campos):
        res = super().default_get(campos)
        self._split_checar()
        linhas, protegidos = self._split_contagem()
        texto = "\n".join(f"- {nome}: {qtd}" for nome, qtd in linhas)
        if protegidos:
            texto += (
                f"\n\nATENÇÃO: {protegidos} lançamento(s) com selo de inalterabilidade "
                f"não podem ser apagados."
            )
        texto += (
            "\n\nFICAM: cadastros, plano de contas, diários, regras de conciliação, "
            "budgets e parcelas, "
            "câmbio, configurações, folha PJ e as despesas do site (o planejado)."
        )
        res["resumo"] = texto
        return res

    def action_zerar(self):
        self.ensure_one()
        self._split_checar()
        if (self.confirmacao or "").strip().upper() != PALAVRA:
            raise UserError(_("Digite ZERAR no campo de confirmação."))
        antes, _protegidos = self._split_contagem()
        env = self.env(su=True)
        ctx = {
            "force_delete": True,
            "skip_invoice_sync": True,
            "tracking_disable": True,
            "split_zerando": True,
            "active_test": False,
        }

        # 1) Envios ao Brasil e recebimentos (antes dos documentos que eles criaram)
        for modelo in ("split.recebimento.br", "split.envio.brasil", "split.nfse"):
            if modelo in env:
                env[modelo].with_context(**ctx).search([]).unlink()

        # 2) Conciliações
        Move = env["account.move"].with_context(**ctx)
        todos = Move.search([])
        todos.line_ids.remove_move_reconcile()

        # 3) Pagamentos
        if "account.payment" in env:
            pagamentos = env["account.payment"].with_context(**ctx).search([])
            for p in pagamentos.filtered(
                lambda p: p.state not in ("draft", "canceled", "cancel")
            ):
                p.action_draft()
            pagamentos.unlink()

        # 4) Linhas de extrato (apagam os lançamentos delas) e extratos
        env["account.bank.statement.line"].with_context(**ctx).search([]).unlink()
        env["account.bank.statement"].with_context(**ctx).search([]).unlink()

        # 5) Todo o resto dos lançamentos
        resto = Move.search([])
        postados = resto.filtered(lambda m: m.state == "posted")
        if postados:
            postados.button_draft()
        resto.unlink()

        # Parcelas que tinham o recebido vindo de documentos do Odoo voltam a pendente
        parcelas = env["split.budget.parcela"].search([("split_pelo_odoo", "=", True)])
        if parcelas:
            parcelas._split_atualizar_pelo_odoo()

        # 6) Numerações próprias (invoices e recibos) voltam ao começo
        diarios = (
            env["account.journal"]
            .with_context(active_test=False)
            .search([("split_documento", "!=", False)])
        )
        for d in diarios:
            self.env.cr.execute(
                "UPDATE account_journal SET split_contadores = %s WHERE id = %s",
                [json.dumps({}), d.id],
            )
        diarios.invalidate_recordset(["split_contadores"])

        # 7) Caixa de despesas do site: destravar e mandar tudo de novo ao site
        if "split.despesa.site" in env:
            caixa = (
                env["split.despesa.site"]
                .with_context(split_do_site=True, tracking_disable=True)
                .search([])
            )
            vals = {
                "congelada": False,
                "alterada_apos_conta": False,
                "enviado_situacao": "",
                "enviado_categoria": "",
                "enviado_vencimentos": "",
            }
            caixa.write({k: v for k, v in vals.items() if k in caixa._fields})

        depois, _p = self._split_contagem()
        relatorio = [
            "MOVIMENTAÇÃO ZERADA em "
            + fields.Datetime.to_string(fields.Datetime.now()),
            "",
        ]
        for (nome, qtd), (_n, resta) in zip(antes, depois, strict=False):
            relatorio.append(f"- {nome}: {qtd} → {resta}")
        relatorio.append("")
        relatorio.append(
            'Próximo passo: Integração com o site › "Publicar tudo de novo" e '
            '"Atualizar agora".'
        )
        _logger.warning("Split: movimentação zerada por %s", self.env.user.login)

        # 8) Publicar de novo (BigQuery e site) — sem travar se a integração estiver
        # desligada
        try:
            config = env["split.bigquery.config"]._principal()
            config.action_publicar()
            relatorio[-1] = (
                "BigQuery: publicação completa pedida (sai em segundo plano)."
            )
        except Exception as e:  # noqa: BLE001
            relatorio.append(
                f'Publicação no BigQuery não pedida ({e}). Use "Publicar tudo de novo".'
            )
        self.resultado = "\n".join(relatorio)
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Zerar movimentação"),
        }
