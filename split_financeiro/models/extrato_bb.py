"""Importação dos extratos do BB que só existem em PDF/xlsx (aplicações e
fatura do cartão), com conciliação automática das linhas técnicas.

As linhas entram com uma etiqueta no começo do texto ([RESGATE], [IR]...).
Cada etiqueta tem uma regra de conciliação (conta, justificativa, tipo de
documento). Ao importar, a linha é conciliada pelo mesmo caminho do botão
Reconciliar da OCA (passando pelas checagens do módulo), com o budget do ano
da linha (ex.: ADM -> 26-ADM). Compras do cartão ficam para classificar à mão.
Se alguma linha técnica precisar mudar: "Redefinir Reconciliação".
"""

import base64
import io
import logging

from odoo import _, fields, models
from odoo.exceptions import UserError

from . import bb_extratos

_logger = logging.getLogger(__name__)

MESES = [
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

# tipo da linha -> (etiqueta, nome da regra, conta, justificativa, budget)
#   budget: "IGNORAR" = transferência; "diario" = budget de rendimentos do diário
ETIQUETAS = {
    "aplicacao": (
        "[APLICACAO]",
        "Extrato BB - Aplicação (conta corrente <> aplicação)",
        "101900",
        None,
        "IGNORAR",
    ),
    "resgate": (
        "[RESGATE]",
        "Extrato BB - Resgate (aplicação <> conta corrente)",
        "101900",
        None,
        "IGNORAR",
    ),
    "rendimento": (
        "[RENDIMENTO]",
        "Extrato BB - Rendimento da aplicação",
        "440100",
        "RENDIMENTO",
        "diario",
    ),
    "ir": (
        "[IR]",
        "Extrato BB - IR da aplicação",
        "113500",
        "APLICAÇÃO - IR",
        "diario",
    ),
    "iof": (
        "[IOF]",
        "Extrato BB - IOF da aplicação",
        "660200",
        "APLICAÇÃO - IOF",
        "diario",
    ),
    "pagamento": (
        "[PAGAMENTO FATURA]",
        "Extrato BB - Pagamento da fatura do cartão",
        "101900",
        None,
        "IGNORAR",
    ),
}
AUTOMATICAS = set(ETIQUETAS)  # compras e IOF de compra do cartão: à mão
NOME_REGRA_PAGTO_CARTAO_CC = "BB - Pagamento de fatura de cartão (conta corrente)"
# Conta (Split BR) -> budget de rendimentos, IR e IOF (só o nome; o ano é o da linha)
BUDGET_FINANCEIRO_PADRAO = {
    "I5448": "ADM",
    "B2009": "ADM",
    "B4917": "22-WRNR_ART39-WEEBOOM-SERIE2",
    "B7087": "GAMES",
    "B1088": "24-SPLIT_RUTH-ATS-FILME",
    "MPAGO": "ADM",
    "BTG": "ADM",
    "A2009": "ADM",
    "A1088": "24-SPLIT_RUTH-ATS-FILME",
    "C7087": "GAMES",
    "R7087": "GAMES",
    "WBRL": "ADM",
    "WUSD": "ADM",
    "WCAD": "ADM",
    "WEUR": "ADM",
}
CONTAS_SEM_CONTRATO = ("113500", "660200", "440100")


def regras_extratos_bb(env, empresa):
    """Cria (ou completa) as regras das etiquetas e a do pagamento de fatura
    na conta corrente; marca as contas que dispensam contrato e serviço e
    preenche o budget de rendimentos dos diários. Só completa o que falta."""
    rel = []
    Conta = env["account.account"].sudo().with_company(empresa)
    dom = [("company_ids", "in", empresa.id)]
    Regra = env["account.reconcile.model"].sudo().with_company(empresa)
    Just = env["split.justificativa"].sudo().with_context(active_test=False)
    ignorar = (
        env["account.analytic.account"]
        .sudo()
        .with_context(active_test=False)
        .search([("name", "=ilike", "IGNORAR")], limit=1)
    )
    diarios = (
        env["account.journal"]
        .sudo()
        .search([("company_id", "=", empresa.id), ("type", "in", ("bank", "credit"))])
    )

    for codigo in CONTAS_SEM_CONTRATO:
        conta = Conta.search(dom + [("code", "=", codigo)], limit=1)
        if conta and not conta.split_dispensa_contrato:
            conta.split_dispensa_contrato = True
    for diario in diarios:
        base = BUDGET_FINANCEIRO_PADRAO.get(diario.code)
        if base and not diario.split_budget_financeiro:
            diario.split_budget_financeiro = base
            rel.append(f"Diário {diario.name}: budget de rendimentos {base}.")

    def criar(nome, texto, codigo, justificativa, budget, jornais):
        if Regra.search(
            [("company_id", "=", empresa.id), ("name", "=", nome)], limit=1
        ):
            return
        conta = Conta.search(dom + [("code", "=", codigo)], limit=1)
        if not conta:
            rel.append(
                f"Atenção: conta {codigo} não encontrada; regra {nome} não criada."
            )
            return
        linha = {"account_id": conta.id, "amount_type": "percentage", "label": nome}
        if "amount_string" in env["account.reconcile.model.line"]._fields:
            linha["amount_string"] = "100"
        else:
            linha["amount"] = 100
        if budget == "IGNORAR" and ignorar:
            linha["analytic_distribution"] = {str(ignorar.id): 100}
        if justificativa:
            just = Just.search([("name", "=ilike", justificativa)], limit=1)
            if just:
                linha["split_justificativa_id"] = just.id
                linha["split_tipo_documento"] = "outro"
            else:
                rel.append(
                    f"Atenção: justificativa {justificativa} não existe; regra {nome} "
                    f"sem ela."
                )
        Regra.create(
            {
                "name": nome,
                "company_id": empresa.id,
                "rule_type": "writeoff_suggestion",
                "match_journal_ids": [(6, 0, jornais.ids)],
                "match_label": "contains",
                "match_label_param": texto,
                "line_ids": [(0, 0, linha)],
            }
        )
        rel.append(f"Regra criada: {nome} → {codigo}.")

    for etiqueta, nome, codigo, justificativa, budget in ETIQUETAS.values():
        criar(nome, etiqueta, codigo, justificativa, budget, diarios)
    contas_bb = diarios.filtered(
        lambda d: (d.split_prefixo or "").startswith("BB-")
        and "-INV" not in (d.split_prefixo or "")
    )
    if contas_bb:
        criar(
            NOME_REGRA_PAGTO_CARTAO_CC,
            "Pagto cartão",
            "101900",
            None,
            "IGNORAR",
            contas_bb,
        )
    return rel


class SplitBbImport(models.TransientModel):
    _name = "split.bb.import"
    _description = "Importar extrato BB (aplicações em PDF e fatura do cartão em xlsx)"

    journal_id = fields.Many2one(
        "account.journal",
        "Diário",
        required=True,
        domain="[('type', 'in', ('bank', 'credit')), ('company_id', 'in', "
        "allowed_company_ids)]",
        help="Aplicação: o diário de investimento da conta (ex.: BB 2009-5 - INV). "
        "Fatura: o diário do cartão (ex.: Cartão BB 2603).",
    )
    arquivos = fields.Many2many(
        "ir.attachment",
        required=True,
        help="PDF do Rende Fácil, do CDB/RDB ou de Fundos, ou o xlsx "
        "da fatura do cartão. Pode escolher vários meses de uma vez.",
    )
    resultado = fields.Text(readonly=True)

    def _ler(self, anexo):
        conteudo = base64.b64decode(anexo.datas)
        try:
            if conteudo[:2] == b"PK":
                return bb_extratos.ler_fatura_xlsx(conteudo)
            return bb_extratos.ler_pdf(io.BytesIO(conteudo))
        except bb_extratos.ErroLeitura as erro:
            raise UserError(f"{anexo.name}: {erro}") from erro

    def _conferir_diario(self, nome, dados):
        diario = self.journal_id
        if dados["tipo"] == "cartao":
            if diario.type != "credit":
                raise UserError(
                    f"{nome}: é uma fatura de cartão; escolha o diário do cartão."
                )
            return
        if diario.type == "credit":
            raise UserError(
                f"{nome}: é extrato de aplicação; escolha o diário de investimento."
            )
        if "-INV" not in (diario.split_prefixo or ""):
            raise UserError(
                f"{nome}: escolha o diário de investimento (… - INV) da conta "
                f"{dados['conta']}."
            )
        if (
            dados["conta"]
            and dados["conta"] not in (diario.split_prefixo or "") + diario.name
        ):
            raise UserError(
                f"{nome}: o extrato é da conta {dados['conta']}, mas o diário "
                f"escolhido é {diario.name}."
            )

    def action_importar(self):
        self.ensure_one()
        Linha = self.env["account.bank.statement.line"]
        lidos = []
        for anexo in self.arquivos:
            dados = self._ler(anexo)
            self._conferir_diario(anexo.name, dados)
            primeira = min(
                (lin["data"] for lin in dados["linhas"]), default=fields.Date.today()
            )
            lidos.append((primeira, anexo.name, dados))
        lidos.sort(key=lambda x: x[0])  # do mês mais antigo para o mais novo

        relatorio, criadas, conciliadas, pendentes = [], 0, 0, []
        for _primeira, _nome, dados in lidos:
            diario = self.journal_id
            novas = []
            for seq, lin in enumerate(dados["linhas"], 1):
                ident = (
                    f"bb-{dados['tipo']}-{dados['conta']}-{lin['data']}-{seq}-"
                    f"{lin['valor']:.2f}-{diario.id}"
                )
                if Linha.search_count([("unique_import_id", "=", ident)]):
                    continue
                etiqueta = ETIQUETAS.get(lin["tipo"], ("",))[0]
                novas.append(
                    {
                        "journal_id": diario.id,
                        "date": lin["data"],
                        "amount": lin["valor"],
                        "payment_ref": f"{etiqueta} {lin['descricao']}".strip(),
                        "unique_import_id": ident,
                        "_tipo": lin["tipo"],
                    }
                )
            ultima = max(
                (lin["data"] for lin in dados["linhas"]), default=fields.Date.today()
            )
            rotulo = (
                f"{diario.split_prefixo or diario.code} venc. "
                f"{dados['vencimento']:%d/%m/%Y}"
                if dados["tipo"] == "cartao"
                else f"{diario.split_prefixo or diario.code} "
                f"{MESES[ultima.month]}.{ultima.year}"
            )
            if not novas:
                relatorio.append(f"{rotulo}: já estava importado.")
                continue
            tipos = [v.pop("_tipo") for v in novas]
            extrato = self.env["account.bank.statement"].create(
                {
                    "name": rotulo,
                    "journal_id": diario.id,
                    "date": ultima,
                    "balance_start": dados["inicio"],
                    "balance_end_real": dados["fim"],
                    "line_ids": [(0, 0, v) for v in novas],
                }
            )
            criadas += len(novas)
            for st_line, tipo in zip(
                extrato.line_ids.sorted("id"), tipos, strict=False
            ):
                if tipo not in AUTOMATICAS:
                    continue
                motivo = self._conciliar(st_line, tipo)
                if motivo:
                    pendentes.append(
                        f"   {st_line.date:%d/%m} {st_line.payment_ref}: {motivo}"
                    )
                else:
                    conciliadas += 1
            aviso = (
                f" ({len(dados['linhas']) - len(novas)} já existiam)"
                if len(novas) < len(dados["linhas"])
                else ""
            )
            relatorio.append(
                f"{rotulo}: {len(novas)} linhas{aviso} · saldo inicial "
                f"{dados['inicio']:,.2f} · final {dados['fim']:,.2f}"
            )

        texto = (
            f"{criadas} linhas importadas, {conciliadas} conciliadas automaticamente.\n"
            + "\n".join(relatorio)
        )
        if pendentes:
            texto += "\n\nFicaram para conciliar à mão:\n" + "\n".join(pendentes[:40])
        self.resultado = texto
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Extrato BB importado"),
        }

    def _conciliar(self, st_line, tipo):
        """Concilia como o botão Reconciliar, com a regra da etiqueta e o budget
        do ano. Devolve o motivo se não der (a linha fica para fazer à mão)."""
        etiqueta, nome_regra, _conta, _just, budget = ETIQUETAS[tipo]
        regra = self.env["account.reconcile.model"].search(
            [("company_id", "=", st_line.company_id.id), ("name", "=", nome_regra)],
            limit=1,
        )
        if not regra:
            return f"regra {nome_regra} não encontrada"
        analitica = False
        if budget == "diario":
            conta_budget = st_line.journal_id._split_budget_do_ano(st_line.date)
            if not conta_budget:
                return (
                    f"budget de rendimentos do diário não encontrado para "
                    f"{st_line.date.year} "
                    f"(aba Split do diário: "
                    f"{st_line.journal_id.split_budget_financeiro or 'vazio'})"
                )
            analitica = {str(conta_budget.id): 100}
        try:
            with self.env.cr.savepoint():
                liquidez, _suspensa, _outras = st_line._seek_for_lines()
                dados, auxiliar = [], 1
                for linha in liquidez:
                    auxiliar, linhas = st_line._get_reconcile_line(
                        linha, "liquidity", reconcile_auxiliary_id=auxiliar, move=True
                    )
                    dados += linhas
                dados, auxiliar = st_line._reconcile_data_by_model(
                    dados, regra, auxiliar
                )
                if analitica:
                    for d in dados:
                        if d.get("kind") == "other":
                            d["analytic_distribution"] = analitica
                info = st_line._recompute_suspense_line(
                    dados, auxiliar, st_line.manual_reference
                )
                if not info.get("can_reconcile"):
                    return "a sugestão não fechou a linha"
                st_line.reconcile_data_info = info
                st_line.can_reconcile = True
                st_line.reconcile_bank_line()
        except UserError as erro:
            return str(erro.args[0] if erro.args else erro).replace("\n", " ")
        except Exception as erro:  # noqa: BLE001
            _logger.exception("Split: conciliação automática falhou")
            return f"erro: {erro}"
        return None
