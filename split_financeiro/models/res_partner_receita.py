# pylint: disable=consider-merging-classes-inherited
import logging
import re
import time
from datetime import timedelta

import requests

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

URL_BRASILAPI = "https://brasilapi.com.br/api/cnpj/v1/{cnpj}"
LOTE = 40  # CNPJs por rodada
PAUSA = 1.5  # segundos entre consultas (a API limita chamadas seguidas)
SIM_NAO = [("sim", "Sim"), ("nao", "Não")]


def so_digitos(valor):
    return re.sub(r"\D", "", valor or "")


class ResPartner(models.Model):
    _inherit = "res.partner"

    split_receita_porte = fields.Char("Porte atual", readonly=True)
    split_receita_regime = fields.Char("Regime tributário atual", readonly=True)
    split_receita_simples = fields.Selection(
        SIM_NAO, "Optante pelo Simples", readonly=True
    )
    split_receita_data_opcao_simples = fields.Date(
        "Data de opção pelo Simples", readonly=True
    )
    split_receita_data_exclusao_simples = fields.Date(
        "Data de exclusão do Simples", readonly=True
    )
    split_receita_simei = fields.Selection(SIM_NAO, "Optante pelo SIMEI", readonly=True)
    split_receita_data_opcao_simei = fields.Date(
        "Data de opção pelo SIMEI", readonly=True
    )
    split_receita_data_exclusao_simei = fields.Date(
        "Data de exclusão do SIMEI", readonly=True
    )
    split_receita_atualizado_em = fields.Date("Consultado na Receita em", readonly=True)
    split_receita_situacao = fields.Char("Resultado da consulta", readonly=True)
    split_receita_situacao_cadastral = fields.Char(
        "Situação na Receita",
        readonly=True,
        help="ATIVA, BAIXADA, INAPTA, SUSPENSA ou NULA (BrasilAPI). O site mostra "
        "em cor no dropdown de nome.",
    )
    split_receita_data_situacao = fields.Date("Situação desde", readonly=True)

    # ------------------------------------------------------------------
    @staticmethod
    def _split_data(valor):
        return fields.Date.to_date(valor[:10]) if valor else False

    @staticmethod
    def _split_sim_nao(valor):
        if valor is None:
            return False
        return "sim" if valor else "nao"

    @api.model
    def _split_valores_receita(self, dados):
        simples = self._split_sim_nao(dados.get("opcao_pelo_simples"))
        simei = self._split_sim_nao(dados.get("opcao_pelo_mei"))
        if simei == "sim":
            regime = "SIMEI"
        elif simples == "sim":
            regime = "SIMPLES NACIONAL"
        else:
            anos = [
                r
                for r in (dados.get("regime_tributario") or [])
                if r.get("forma_de_tributacao")
            ]
            ultimo = max(anos, key=lambda r: r.get("ano") or 0) if anos else None
            regime = (
                f"{ultimo['forma_de_tributacao']} ({ultimo.get('ano')})"
                if ultimo
                else False
            )
        return {
            "split_receita_porte": dados.get("descricao_porte")
            or dados.get("porte")
            or False,
            "split_receita_regime": regime,
            "split_receita_simples": simples,
            "split_receita_data_opcao_simples": self._split_data(
                dados.get("data_opcao_pelo_simples")
            ),
            "split_receita_data_exclusao_simples": self._split_data(
                dados.get("data_exclusao_do_simples")
            ),
            "split_receita_simei": simei,
            "split_receita_data_opcao_simei": self._split_data(
                dados.get("data_opcao_pelo_mei")
            ),
            "split_receita_data_exclusao_simei": self._split_data(
                dados.get("data_exclusao_do_mei")
            ),
            "split_receita_situacao_cadastral": (
                str(dados.get("descricao_situacao_cadastral") or "").strip().upper()
                or False
            ),
            "split_receita_data_situacao": self._split_data(
                dados.get("data_situacao_cadastral")
            ),
        }

    @api.model
    def _split_pendentes_receita(self):
        """Cadastros PJ com CNPJ ainda não consultados neste mês."""
        hoje = fields.Date.context_today(self)
        inicio_mes = hoje.replace(day=1)
        return self.with_context(active_test=False).search(
            [
                ("split_cadastro_financeiro", "=", True),
                ("split_tipo_pessoa", "=", "pj"),
                ("split_cpf_cnpj", "not in", [False, "", "SEM DADOS"]),
                "|",
                ("split_receita_atualizado_em", "=", False),
                ("split_receita_atualizado_em", "<", inicio_mes),
            ]
        )

    @api.model
    def _cron_atualizar_receita(self):
        """Roda em segundo plano, em lotes, até consultar todos os CNPJs do mês."""
        cron = self.env.ref("split_financeiro.cron_split_receita").sudo()
        hoje = fields.Date.context_today(self)
        pendentes = self._split_pendentes_receita()
        # Agrupa por CNPJ: cadastros com o mesmo CNPJ recebem os mesmos dados.
        por_cnpj = {}
        for partner in pendentes:
            por_cnpj.setdefault(so_digitos(partner.split_cpf_cnpj), self.browse())
            por_cnpj[so_digitos(partner.split_cpf_cnpj)] |= partner
        feitos = 0
        for cnpj, partners in list(por_cnpj.items())[:LOTE]:
            if len(cnpj) != 14:
                partners.write(
                    {
                        "split_receita_atualizado_em": hoje,
                        "split_receita_situacao": "CNPJ inválido",
                    }
                )
                continue
            try:
                resp = requests.get(URL_BRASILAPI.format(cnpj=cnpj), timeout=30)
            except Exception as erro:  # noqa: BLE001
                _logger.warning("Receita %s: falha de conexão: %s", cnpj, erro)
                break
            if resp.status_code == 429:
                _logger.info(
                    "Receita: limite da API atingido; nova tentativa em 10 minutos."
                )
                break
            if resp.status_code == 404:
                partners.write(
                    {
                        "split_receita_atualizado_em": hoje,
                        "split_receita_situacao": "CNPJ não encontrado",
                    }
                )
            elif resp.ok:
                vals = self._split_valores_receita(resp.json())
                vals.update(
                    {
                        "split_receita_atualizado_em": hoje,
                        "split_receita_situacao": "OK",
                    }
                )
                partners.write(vals)
            else:
                _logger.warning("Receita %s: resposta %s", cnpj, resp.status_code)
                break
            feitos += 1
            # grava a cada CNPJ, sem prender o Odoo
            self.env.cr.commit()  # pylint: disable=invalid-commit
            time.sleep(PAUSA)
        if self._split_pendentes_receita():
            espera = 1 if feitos else 10
            cron._trigger(fields.Datetime.now() + timedelta(minutes=espera))

    def action_split_atualizar_receita(self):
        """Botão: dispara a consulta em segundo plano."""
        self.env.ref("split_financeiro.cron_split_receita").sudo()._trigger()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Receita Federal",
                "message": "Consulta iniciada em segundo plano. Pode continuar usando "
                "o Odoo.",
                "type": "info",
                "sticky": False,
            },
        }
