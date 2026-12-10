import logging
from datetime import date, timedelta

import requests

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# API pública do Banco Central (PTAX). Datas no formato MM-DD-AAAA.
URL_PTAX = (
    "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
    "CotacaoMoedaPeriodo(moeda=@moeda,dataInicial=@dataInicial,"
    "dataFinalCotacao=@dataFinalCotacao)"
    "?@moeda='{moeda}'&@dataInicial='{ini}'&@dataFinalCotacao='{fim}'"
    "&$top=10000&$format=json"
)
MOEDAS = [("USD", "USD"), ("CAD", "CAD"), ("EUR", "EUR")]
INICIO_HISTORICO = date(2020, 1, 1)


class SplitCambioBacen(models.Model):
    _name = "split.cambio.bacen"
    _description = "Câmbio PTAX (BACEN)"
    _order = "data desc, moeda"

    moeda = fields.Selection(MOEDAS, required=True, index=True)
    data = fields.Date(required=True, index=True)
    compra = fields.Float("PTAX compra", digits=(12, 4))
    venda = fields.Float("PTAX venda", digits=(12, 4))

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
            rec.display_name = f"{rec.moeda} {rec.data or ''}"

    # ------------------------------------------------------------------
    # Consulta
    # ------------------------------------------------------------------
    @api.model
    def taxa(self, moeda, data, tipo="venda"):
        """PTAX da data; se não houver (fim de semana/feriado),
        a do último dia útil anterior."""
        rec = self.search(
            [("moeda", "=", moeda), ("data", "<=", data)],
            order="data desc",
            limit=1,
        )
        return rec[tipo] if rec else 0.0

    # ------------------------------------------------------------------
    # Busca na API do BACEN
    # ------------------------------------------------------------------
    @api.model
    def _buscar_ptax(self, data_ini, data_fim, levantar_erro=False):
        gravadas = 0
        for moeda, _nome in MOEDAS:
            url = URL_PTAX.format(
                moeda=moeda,
                ini=data_ini.strftime("%m-%d-%Y"),
                fim=data_fim.strftime("%m-%d-%Y"),
            )
            try:
                resp = requests.get(url, timeout=60)
                resp.raise_for_status()
                valores = resp.json().get("value", [])
            except Exception as erro:  # noqa: BLE001
                _logger.warning("PTAX %s: falha ao consultar o BACEN: %s", moeda, erro)
                if levantar_erro:
                    raise UserError(
                        f"Não foi possível consultar o BACEN ({moeda}): {erro}"
                    ) from erro
                continue

            fechamentos = [v for v in valores if v.get("tipoBoletim") == "Fechamento"]
            existentes = {
                r.data: r
                for r in self.search(
                    [
                        ("moeda", "=", moeda),
                        ("data", ">=", data_ini),
                        ("data", "<=", data_fim),
                    ]
                )
            }
            novos = []
            for v in fechamentos:
                dia = fields.Date.to_date(v["dataHoraCotacao"][:10])
                vals = {"compra": v["cotacaoCompra"], "venda": v["cotacaoVenda"]}
                registro = existentes.get(dia)
                if registro:
                    registro.write(vals)
                elif dia not in existentes:
                    novos.append(dict(vals, moeda=moeda, data=dia))
                    existentes[dia] = False
            if novos:
                self.create(novos)
            gravadas += len(fechamentos)
        return gravadas

    @api.model
    def _recalcular_extratos(self, desde=None):
        """Atualiza o câmbio das linhas de extrato que usam a PTAX."""
        dominio = [("split_cambio_origem", "=", "bacen")]
        if desde:
            dominio.append(("date", ">=", desde))
        self.env["account.bank.statement.line"].search(dominio)._split_calcular_cambio()

    @api.model
    def _cron_atualizar(self):
        hoje = fields.Date.context_today(self)
        inicio = hoje - timedelta(days=10)
        self._buscar_ptax(inicio, hoje)
        self._recalcular_extratos(inicio)

    def _notificar(self, mensagem):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "PTAX (BACEN)",
                "message": mensagem,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_atualizar_agora(self):
        hoje = fields.Date.context_today(self)
        inicio = hoje - timedelta(days=10)
        n = self._buscar_ptax(inicio, hoje, levantar_erro=True)
        self._recalcular_extratos(inicio)
        return self._notificar(f"{n} cotações conferidas (últimos 10 dias).")

    def action_buscar_historico(self):
        hoje = fields.Date.context_today(self)
        total = 0
        for ano in range(INICIO_HISTORICO.year, hoje.year + 1):
            ini = date(ano, 1, 1)
            fim = min(date(ano, 12, 31), hoje)
            total += self._buscar_ptax(ini, fim, levantar_erro=True)
        self._recalcular_extratos()
        return self._notificar(
            f"{total} cotações gravadas desde {INICIO_HISTORICO:%d/%m/%Y}."
        )
