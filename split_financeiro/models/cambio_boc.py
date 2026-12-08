# pylint: disable=consider-merging-classes-inherited
import logging
from datetime import date, timedelta

import requests

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# API pública do Bank of Canada (Valet). Taxas em CAD por 1 unidade da moeda.
URL_BOC = (
    "https://www.bankofcanada.ca/valet/observations/FXUSDCAD,FXEURCAD/json"
    "?start_date={ini}&end_date={fim}"
)
SERIES = {"FXUSDCAD": "USD", "FXEURCAD": "EUR"}
INICIO_HISTORICO = date(2020, 1, 1)


class ResCompany(models.Model):
    _inherit = "res.company"

    split_taxas_boc = fields.Boolean(
        "Taxas oficiais pelo Bank of Canada",
        help="Ligue só na Split Studio Canada: as taxas oficiais do Odoo "
        "(USD e EUR → CAD) passam a vir do Bank of Canada todos os dias.",
    )


class SplitCambioBoc(models.Model):
    _name = "split.cambio.boc"
    _description = "Câmbio Bank of Canada"
    _order = "data desc, moeda"

    moeda = fields.Selection(
        [("USD", "USD"), ("EUR", "EUR")], required=True, index=True
    )
    data = fields.Date(required=True, index=True)
    taxa = fields.Float("CAD por 1 unidade", digits=(12, 6))

    _sql_constraints = [
        (
            "moeda_data_uniq",
            "unique(moeda, data)",
            "Já existe cotação para esta moeda nesta data.",
        ),
    ]

    @api.depends("moeda", "data")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = f"{rec.moeda}/CAD {rec.data or ''}"

    @api.model
    def taxa_cad(self, moeda, data):
        """CAD por 1 unidade da moeda na data (ou no último dia útil anterior)."""
        rec = self.search(
            [("moeda", "=", moeda), ("data", "<=", data)], order="data desc", limit=1
        )
        return rec.taxa if rec else 0.0

    @api.model
    def _buscar_boc(self, data_ini, data_fim, levantar_erro=False):
        url = URL_BOC.format(ini=data_ini.isoformat(), fim=data_fim.isoformat())
        try:
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            observacoes = resp.json().get("observations", [])
        except Exception as erro:  # noqa: BLE001
            _logger.warning("Bank of Canada: falha ao consultar: %s", erro)
            if levantar_erro:
                raise UserError(
                    f"Não foi possível consultar o Bank of Canada: {erro}"
                ) from erro
            return 0
        existentes = {
            (r.moeda, r.data): r
            for r in self.search([("data", ">=", data_ini), ("data", "<=", data_fim)])
        }
        novos, gravadas = [], 0
        for obs in observacoes:
            dia = fields.Date.to_date(obs["d"])
            for serie, moeda in SERIES.items():
                valor = (obs.get(serie) or {}).get("v")
                if not valor:
                    continue
                taxa = float(valor)
                registro = existentes.get((moeda, dia))
                if registro:
                    registro.write({"taxa": taxa})
                elif (moeda, dia) not in existentes:
                    novos.append({"moeda": moeda, "data": dia, "taxa": taxa})
                    existentes[(moeda, dia)] = False
                gravadas += 1
        if novos:
            self.create(novos)
        return gravadas

    @api.model
    def _aplicar_taxas_oficiais(self, data_ini):
        """Grava as taxas oficiais do Odoo nas empresas que usam o Bank of Canada."""
        empresas = self.env["res.company"].search([("split_taxas_boc", "=", True)])
        if not empresas:
            return
        Taxa = self.env["res.currency.rate"].sudo()
        moedas = {m: self.env.ref(f"base.{m}") for m in ("USD", "EUR")}
        for moeda in moedas.values():
            if not moeda.active:
                moeda.active = True
        for empresa in empresas:
            if empresa.currency_id.name != "CAD":
                continue
            for cot in self.search([("data", ">=", data_ini)]):
                if not cot.taxa:
                    continue
                moeda = moedas[cot.moeda]
                # No Odoo, a taxa é "quantas unidades da moeda valem 1 CAD".
                valor = 1.0 / cot.taxa
                existente = Taxa.search(
                    [
                        ("currency_id", "=", moeda.id),
                        ("company_id", "=", empresa.id),
                        ("name", "=", cot.data),
                    ],
                    limit=1,
                )
                if existente:
                    existente.rate = valor
                else:
                    Taxa.create(
                        {
                            "currency_id": moeda.id,
                            "company_id": empresa.id,
                            "name": cot.data,
                            "rate": valor,
                        }
                    )

    @api.model
    def _cron_atualizar(self):
        hoje = fields.Date.context_today(self)
        inicio = hoje - timedelta(days=10)
        self._buscar_boc(inicio, hoje)
        self._aplicar_taxas_oficiais(inicio)

    def _notificar(self, mensagem):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Bank of Canada",
                "message": mensagem,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_atualizar_agora(self):
        hoje = fields.Date.context_today(self)
        inicio = hoje - timedelta(days=10)
        n = self._buscar_boc(inicio, hoje, levantar_erro=True)
        self._aplicar_taxas_oficiais(inicio)
        return self._notificar(f"{n} cotações conferidas (últimos 10 dias).")

    def action_buscar_historico(self):
        hoje = fields.Date.context_today(self)
        total = 0
        for ano in range(INICIO_HISTORICO.year, hoje.year + 1):
            total += self._buscar_boc(
                date(ano, 1, 1), min(date(ano, 12, 31), hoje), levantar_erro=True
            )
        self._aplicar_taxas_oficiais(INICIO_HISTORICO)
        return self._notificar(
            f"{total} cotações gravadas desde {INICIO_HISTORICO:%d/%m/%Y}."
        )
