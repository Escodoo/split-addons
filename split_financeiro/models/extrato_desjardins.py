"""Importação do extrato da Desjardins em PDF.

Cada seção do PDF (PCA, TS 1, SHR) vai para o diário que tem o mesmo folio e
a mesma seção na aba Split. Linha já importada é pulada (o identificador leva
folio, seção, data, valor e saldo), então importar o mesmo PDF duas vezes
não duplica nada.
"""

import base64
import io

from odoo import _, fields, models
from odoo.exceptions import UserError

from . import desjardins_pdf

SECOES = [
    ("PCA", "Conta corrente (PCA)"),
    ("TS1", "Investimento (TS 1)"),
    ("SHR", "Cota de sócio (SHR)"),
]
MESES_PT = [
    "",
    "jan",
    "fev",
    "mar",
    "abr",
    "mai",
    "jun",
    "jul",
    "ago",
    "set",
    "out",
    "nov",
    "dez",
]


class SplitDesjardinsImport(models.TransientModel):
    _name = "split.desjardins.import"
    _description = "Importar extrato Desjardins (PDF)"

    arquivos = fields.Many2many(
        "ir.attachment",
        string="Extratos em PDF",
        required=True,
        help="Pode escolher vários meses de uma vez.",
    )
    resultado = fields.Text(readonly=True)

    def action_importar(self):
        self.ensure_one()
        Linha = self.env["account.bank.statement.line"]
        tem_id_unico = "unique_import_id" in Linha._fields
        relatorio, criadas = [], 0
        # Do mês mais antigo para o mais novo, para os saldos encadearem.
        lidos = []
        for anexo in self.arquivos:
            try:
                ano, folio, secoes = desjardins_pdf.ler(
                    io.BytesIO(base64.b64decode(anexo.datas))
                )
            except ValueError as erro:
                raise UserError(f"{anexo.name}: {erro}") from erro
            if not ano or not folio:
                raise UserError(f"{anexo.name}: não parece um extrato da Desjardins.")
            primeira = min(
                (lin["data"] for s in secoes.values() for lin in s["linhas"]),
                default=None,
            )
            lidos.append((primeira or fields.Date.today(), anexo.name, folio, secoes))
        lidos.sort(key=lambda x: x[0])

        for _primeira, nome, folio, secoes in lidos:
            for secao, dados in secoes.items():
                linhas = [lin for lin in dados["linhas"] if lin["valor"]]
                if not linhas:
                    continue
                diario = self.env["account.journal"].search(
                    [
                        ("split_desjardins_folio", "=", folio),
                        ("split_desjardins_secao", "=", secao),
                        ("company_id", "in", self.env.companies.ids),
                    ],
                    limit=1,
                )
                if not diario:
                    raise UserError(
                        f"{nome}: nenhum diário com folio {folio} e seção {secao}. "
                        f"Abra o diário "
                        "da Desjardins, aba Split, e preencha Folio e Seção do extrato "
                        "Desjardins "
                        "(e confira se a empresa certa está selecionada no canto de "
                        "cima)."
                    )
                novas = []
                for lin in linhas:
                    ident = (
                        f"desj-{folio}-{secao}-{lin['data']}-"
                        f"{lin['valor']:.2f}-{lin['saldo']:.2f}"
                    )
                    if tem_id_unico and Linha.search_count(
                        [("unique_import_id", "=", ident)]
                    ):
                        continue
                    vals = {
                        "journal_id": diario.id,
                        "date": lin["data"],
                        "payment_ref": f"{lin['codigo']} {lin['descricao']}".strip(),
                        "amount": lin["valor"],
                    }
                    if tem_id_unico:
                        vals["unique_import_id"] = ident
                    novas.append(vals)
                data = linhas[-1]["data"]
                rotulo = (
                    f"{diario.split_prefixo or diario.code} "
                    f"{MESES_PT[data.month]}.{data.year}"
                )
                if not novas:
                    relatorio.append(f"{rotulo}: já estava importado.")
                    continue
                extrato = self.env["account.bank.statement"].create(
                    {
                        "name": rotulo,
                        "journal_id": diario.id,
                        "date": data,
                        "balance_start": dados["inicio"],
                        "balance_end_real": dados["saldo"],
                        "line_ids": [(0, 0, v) for v in novas],
                    }
                )
                criadas += len(novas)
                aviso = ""
                if len(novas) < len(linhas):
                    aviso = f" ({len(linhas) - len(novas)} já existiam)"
                relatorio.append(
                    f"{rotulo}: {len(novas)} linhas{aviso} · saldo inicial "
                    f"{dados['inicio']:,.2f} · final {dados['saldo']:,.2f}"
                )
                if extrato.balance_end != extrato.balance_end_real and len(
                    novas
                ) == len(linhas):
                    relatorio.append(
                        f"   atenção: saldo final calculado {extrato.balance_end:,.2f}"
                    )

        self.resultado = f"{criadas} linhas importadas.\n" + "\n".join(relatorio)
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Extrato Desjardins importado"),
        }
