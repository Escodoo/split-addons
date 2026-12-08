# pylint: disable=consider-merging-classes-inherited
from decimal import ROUND_HALF_UP, Decimal

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

from .account_move import (
    CONTRATOS,
    TIPOS_DOCUMENTO,
    contas_tecnicas,
    precisa_justificativa,
)

MOEDAS_PTAX = {"USD", "CAD", "EUR"}
ORIGENS_CAMBIO = [
    ("bacen", "BACEN (PTAX)"),
    ("fechamento", "Câmbio de fechamento"),
    ("fixo", "Câmbio fixo"),
    ("recebido", "Valor recebido"),
    ("linhas", "Calculado pelas linhas"),
]
ORIGENS_LINHA = ORIGENS_CAMBIO[:-1]


def arredondar(valor, casas):
    """Arredonda para cima quando a casa seguinte for 5 ou mais."""
    quantum = Decimal(1).scaleb(-casas)
    return float(Decimal(str(valor or 0.0)).quantize(quantum, rounding=ROUND_HALF_UP))


# Campos que, ao mudar, pedem recálculo do câmbio gerencial.
CAMPOS_CAMBIO = {
    "date",
    "amount",
    "journal_id",
    "split_cambio_origem",
    "split_cambio_taxa",
}


def ids_dos_servicos(line):
    """Serviços guardados na linha da conciliação: [[id, nome], ...] -> [id, ...]."""
    ids = []
    for item in line.get("split_servico_ids") or []:
        if isinstance(item, list | tuple) and item:
            if item[0] == 6 and len(item) == 3:  # comando [6, 0, ids]
                ids.extend(item[2])
            elif isinstance(item[0], int):
                ids.append(item[0])
        elif isinstance(item, int):
            ids.append(item)
    return ids


class AccountBankStatementLine(models.Model):
    _inherit = "account.bank.statement.line"

    # ------------------------------------------------------------------
    # Justificativa na operação manual da conciliação (tela da OCA)
    # ------------------------------------------------------------------
    manual_split_justificativa_id = fields.Many2one(
        "split.justificativa",
        "Justificativa",
        store=False,
        default=False,
        prefetch=False,
    )
    manual_split_contrato = fields.Selection(
        CONTRATOS, "Contrato", store=False, prefetch=False
    )
    manual_split_servico_ids = fields.Many2many(
        "split.funcao.tributacao",
        "split_absl_manual_servico_rel",
        "st_id",
        "servico_id",
        string="Serviços",
        store=False,
        prefetch=False,
    )

    # Dados do cadastro escolhido, só para conferência (preenchidos sozinhos).
    manual_split_razao_social = fields.Char(
        "Razão social", compute="_compute_manual_split_cadastro"
    )
    manual_split_cpf_cnpj = fields.Char(
        "CPF/CNPJ", compute="_compute_manual_split_cadastro"
    )
    manual_split_cpf_vinculado = fields.Char(
        "CPF vinculado", compute="_compute_manual_split_cadastro"
    )
    manual_split_partner_ref = fields.Integer(
        "ID do cadastro", compute="_compute_manual_split_cadastro"
    )

    @api.depends("manual_partner_id")
    def _compute_manual_split_cadastro(self):
        for st in self:
            parceiro = st.manual_partner_id
            st.manual_split_razao_social = parceiro.split_razao_social or False
            st.manual_split_cpf_cnpj = parceiro.split_cpf_cnpj or False
            st.manual_split_cpf_vinculado = parceiro.split_cpf_vinculado or False
            st.manual_split_partner_ref = parceiro.id or 0

    manual_split_parcela = fields.Char("Parcela", store=False, prefetch=False)
    manual_split_cambio_origem = fields.Selection(
        ORIGENS_LINHA, "Origem do câmbio (linha)", store=False, prefetch=False
    )
    manual_split_cambio_taxa = fields.Float(
        "Câmbio gerencial (linha)", digits=(12, 6), store=False, prefetch=False
    )
    manual_split_valor_brl = fields.Float(
        "Valor em BRL (linha)", digits=(16, 2), store=False, prefetch=False
    )
    manual_split_tipo_documento = fields.Selection(
        TIPOS_DOCUMENTO, "Tipo de documento", store=False, prefetch=False
    )
    manual_split_numero_documento = fields.Char(
        "Nº do documento", store=False, prefetch=False
    )
    manual_split_valor_documento = fields.Float(
        "Valor do documento", digits=(16, 2), store=False, prefetch=False
    )
    manual_split_moeda_documento_id = fields.Many2one(
        "res.currency", "Moeda do documento", store=False, prefetch=False
    )

    def _split_brl_da_linha(self, valor, origem, taxa, valor_brl):
        """Calcula câmbio e BRL de uma linha classificada.
        O sinal acompanha o dinheiro: saída negativa, entrada positiva."""
        self.ensure_one()
        if origem == "bacen":
            taxa = self._split_ptax()
        if origem != "recebido":
            valor_brl = arredondar(-(valor or 0.0) * (taxa or 0.0), 2)
        return taxa, valor_brl

    def _get_manual_delete_vals(self):
        vals = super()._get_manual_delete_vals()
        vals.update(
            {
                "manual_split_justificativa_id": False,
                "manual_split_contrato": False,
                "manual_split_servico_ids": [(5, 0, 0)],
                "manual_split_parcela": False,
                "manual_split_cambio_origem": False,
                "manual_split_cambio_taxa": 0.0,
                "manual_split_valor_brl": 0.0,
                "manual_split_tipo_documento": False,
                "manual_split_numero_documento": False,
                "manual_split_valor_documento": 0.0,
                "manual_split_moeda_documento_id": False,
            }
        )
        return vals

    def _process_manual_reconcile_from_line(self, line):
        res = super()._process_manual_reconcile_from_line(line)
        valor = line.get("split_justificativa_id")
        self.manual_split_justificativa_id = valor and valor[0] or False
        self.manual_split_contrato = line.get("split_contrato") or False
        self.manual_split_servico_ids = [(6, 0, ids_dos_servicos(line))]
        self.manual_split_parcela = line.get("split_parcela") or False
        origem = line.get("split_cambio_origem") or "bacen"
        taxa, brl = self._split_brl_da_linha(
            line.get("amount", 0.0),
            origem,
            line.get("split_cambio_taxa"),
            line.get("split_valor_brl"),
        )
        self.manual_split_cambio_origem = origem
        self.manual_split_cambio_taxa = taxa
        self.manual_split_valor_brl = brl
        self.manual_split_tipo_documento = line.get("split_tipo_documento") or False
        self.manual_split_numero_documento = line.get("split_numero_documento") or False
        self.manual_split_valor_documento = line.get("split_valor_documento") or 0.0
        moeda = line.get("split_moeda_documento_id")
        self.manual_split_moeda_documento_id = (
            moeda
            and moeda[0]
            or (self.currency_id.id or self.company_id.currency_id.id)
        )
        return res

    def _get_manual_reconcile_vals(self):
        vals = super()._get_manual_reconcile_vals()
        just = self.manual_split_justificativa_id
        # Na tela, os registros escolhidos chegam como "novos" (NewId); só o
        # id verdadeiro (_origin) pode ser guardado nos dados da conciliação.
        vals["split_justificativa_id"] = (
            [just._origin.id, just.display_name] if just._origin else False
        )
        vals["split_contrato"] = self.manual_split_contrato or False
        vals["split_servico_ids"] = [
            [s._origin.id, s.display_name]
            for s in self.manual_split_servico_ids
            if s._origin
        ]
        vals["split_parcela"] = self.manual_split_parcela or False
        vals["split_cambio_origem"] = self.manual_split_cambio_origem or "bacen"
        vals["split_cambio_taxa"] = self.manual_split_cambio_taxa
        vals["split_valor_brl"] = self.manual_split_valor_brl
        vals["split_tipo_documento"] = self.manual_split_tipo_documento or False
        vals["split_numero_documento"] = self.manual_split_numero_documento or False
        vals["split_valor_documento"] = self.manual_split_valor_documento
        moeda = self.manual_split_moeda_documento_id
        vals["split_moeda_documento_id"] = (
            [moeda._origin.id, moeda.display_name] if moeda._origin else False
        )
        return vals

    def _check_line_changed(self, line):
        atual = (line.get("split_justificativa_id") or [False])[0]
        return (
            super()._check_line_changed(line)
            or (self.manual_split_justificativa_id._origin.id or False) != atual
            or (self.manual_split_contrato or False)
            != (line.get("split_contrato") or False)
            or sorted(self.manual_split_servico_ids._origin.ids)
            != sorted(ids_dos_servicos(line))
            or (self.manual_split_parcela or "") != (line.get("split_parcela") or "")
            or (self.manual_split_cambio_origem or "bacen")
            != (line.get("split_cambio_origem") or "bacen")
            or float_compare(
                self.manual_split_cambio_taxa or 0.0,
                line.get("split_cambio_taxa") or 0.0,
                precision_digits=6,
            )
            or float_compare(
                self.manual_split_valor_brl or 0.0,
                line.get("split_valor_brl") or 0.0,
                precision_digits=2,
            )
            or (self.manual_split_tipo_documento or "")
            != (line.get("split_tipo_documento") or "")
            or (self.manual_split_numero_documento or "")
            != (line.get("split_numero_documento") or "")
            or float_compare(
                self.manual_split_valor_documento or 0.0,
                line.get("split_valor_documento") or 0.0,
                precision_digits=2,
            )
            or (self.manual_split_moeda_documento_id._origin.id or False)
            != (line.get("split_moeda_documento_id") or [False])[0]
        )

    @api.onchange(
        "manual_split_justificativa_id",
        "manual_split_contrato",
        "manual_split_servico_ids",
        "manual_split_parcela",
        "manual_split_tipo_documento",
        "manual_split_numero_documento",
        "manual_split_valor_documento",
        "manual_split_moeda_documento_id",
    )
    def _onchange_split_justificativa(self):
        self._onchange_manual_reconcile_vals()

    @api.onchange(
        "manual_split_cambio_origem",
        "manual_split_cambio_taxa",
        "manual_split_valor_brl",
    )
    def _onchange_split_cambio_linha(self):
        for st in self:
            st.manual_split_cambio_taxa, st.manual_split_valor_brl = (
                st._split_brl_da_linha(
                    st.manual_amount,
                    st.manual_split_cambio_origem or "bacen",
                    st.manual_split_cambio_taxa,
                    st.manual_split_valor_brl,
                )
            )
        self._onchange_manual_reconcile_vals()

    def _reconcile_move_line_vals(self, line, move_id=False):
        vals = super()._reconcile_move_line_vals(line, move_id=move_id)
        valor = line.get("split_justificativa_id")
        vals["split_justificativa_id"] = valor and valor[0] or False
        vals["split_contrato"] = line.get("split_contrato") or False
        vals["split_servico_ids"] = [(6, 0, ids_dos_servicos(line))]
        vals["split_parcela"] = line.get("split_parcela") or False
        vals["split_cambio_origem"] = line.get("split_cambio_origem") or "bacen"
        vals["split_cambio_taxa"] = line.get("split_cambio_taxa") or 0.0
        vals["split_valor_brl"] = line.get("split_valor_brl") or 0.0
        vals["split_tipo_documento"] = line.get("split_tipo_documento") or False
        vals["split_numero_documento"] = line.get("split_numero_documento") or False
        vals["split_valor_documento"] = line.get("split_valor_documento") or 0.0
        moeda = line.get("split_moeda_documento_id")
        vals["split_moeda_documento_id"] = moeda and moeda[0] or False
        return vals

    def reconcile_bank_line(self):
        self._split_verificar_linha_banco()
        self._split_verificar_justificativa_conciliacao()
        parceiro = self._split_parceiro_para_copiar()
        res = super().reconcile_bank_line()
        if parceiro:
            # Atualiza só o parceiro da linha do banco (caminho seguro da OCA).
            self.partner_id = parceiro
        self._split_preencher_cambio_linhas()
        self._split_cambio_pelas_linhas()
        return res

    def _split_linhas_classificadas(self):
        self.ensure_one()
        tecnicas = contas_tecnicas(self.env, self.company_id)
        return self.move_id.line_ids.filtered(
            lambda lin: lin.display_type == "product"
            and precisa_justificativa(lin.account_id, tecnicas)
        )

    def _split_preencher_cambio_linhas(self):
        """Linhas gravadas sem câmbio (por regra ou antes
        da v5) recebem a PTAX do dia.
        """
        for st in self:
            taxa_dia = st._split_ptax()
            for linha in st._split_linhas_classificadas():
                if linha.split_cambio_taxa or linha.split_valor_brl:
                    continue
                linha.write(
                    {
                        "split_cambio_origem": linha.split_cambio_origem or "bacen",
                        "split_cambio_taxa": taxa_dia,
                        "split_valor_brl": arredondar(
                            -(linha.balance or 0.0) * taxa_dia, 2
                        ),
                    }
                )

    @api.model
    def _split_corrigir_cambio_todos(self):
        """Corrige o câmbio das linhas já conciliadas."""
        linhas = self.search([("is_reconciled", "=", True)])
        linhas._split_preencher_cambio_linhas()
        linhas._split_cambio_pelas_linhas()

    def _split_cambio_pelas_linhas(self):
        """Depois de reconciliar, o câmbio da linha do extrato passa a ser a
        média das linhas classificadas (soma dos BRL / valor na moeda da empresa)."""
        for st in self:
            linhas = st._split_linhas_classificadas()
            if not linhas or not any(lin.split_valor_brl for lin in linhas):
                continue
            total = sum(linhas.mapped("split_valor_brl"))
            base = st.split_valor_empresa or st._split_valor_empresa()
            st.with_context(split_sem_calculo=True).write(
                {
                    "split_cambio_origem": "linhas",
                    "split_cambio_taxa": arredondar(total / base, 6) if base else 0.0,
                    "split_valor_brl": arredondar(total, 2),
                }
            )

    def _split_verificar_linha_banco(self):
        """A linha do banco não pode mudar de conta nem de valor."""
        self.ensure_one()
        conta_banco = self.journal_id.default_account_id
        liquidez, _suspensa, _outras = self._seek_for_lines()
        total_dados = 0.0
        for line in self.reconcile_data_info.get("data", []):
            if line.get("kind") != "liquidity":
                continue
            if conta_banco and (line.get("account_id") or [False])[0] != conta_banco.id:
                raise UserError(
                    f"A linha do banco precisa ficar na conta "
                    f"{conta_banco.display_name}. "
                    "Clique em Redefinir Reconciliação e classifique de novo."
                )
            total_dados += line.get("amount", 0.0)
        if liquidez and float_compare(
            total_dados,
            sum(liquidez.mapped("balance")),
            precision_rounding=self.company_id.currency_id.rounding,
        ):
            raise UserError(
                _(
                    "O valor da linha do banco foi alterado. "
                    "Clique em Redefinir Reconciliação e classifique de novo."
                )
            )

    def _split_parceiro_para_copiar(self):
        """Se a linha do banco está sem parceiro e as linhas classificadas têm
        um único parceiro, ele é copiado para a linha do banco."""
        self.ensure_one()
        if self.partner_id:
            return False
        ids = set()
        for line in self.reconcile_data_info.get("data", []):
            if line.get("kind") in ("liquidity", "suspense"):
                continue
            parceiro = (line.get("partner_id") or [False])[0]
            if parceiro:
                ids.add(parceiro)
        return self.env["res.partner"].browse(ids.pop()) if len(ids) == 1 else False

    def _split_verificar_justificativa_conciliacao(self):
        self.ensure_one()
        tecnicas = contas_tecnicas(self.env, self.company_id)
        saida = (self.amount or 0.0) < 0
        faltando = []
        for line in self.reconcile_data_info.get("data", []):
            if line.get("kind") in ("liquidity", "suspense"):
                continue
            # Linhas que quitam faturas já lançadas: a justificativa está na fatura.
            if (
                line.get("id")
                or line.get("counterpart_line_ids")
                or line.get("original_exchange_line_id")
                or line.get("is_exchange_counterpart")
            ):
                continue
            conta_id = (line.get("account_id") or [False])[0]
            conta = self.env["account.account"].browse(conta_id) if conta_id else False
            if not precisa_justificativa(conta, tecnicas):
                continue
            if not line.get("split_justificativa_id"):
                faltando.append(f"- Justificativa — {conta.display_name}")
            if not line.get("split_tipo_documento"):
                faltando.append(f"- Tipo de documento — {conta.display_name}")
            # Saída: contrato e serviço também (como nas contas a pagar),
            # menos nas contas que dispensam (ex.: IR e IOF das aplicações).
            if conta.split_dispensa_contrato:
                continue
            if saida and not line.get("split_contrato"):
                faltando.append(f"- Contrato — {conta.display_name}")
            if saida and not ids_dos_servicos(line):
                faltando.append(f"- Serviço — {conta.display_name}")
        if faltando:
            raise UserError(
                _("Preencha estes campos (aba Operação manual) antes de reconciliar:\n")
                + "\n".join(faltando)
            )

    # ------------------------------------------------------------------
    # Câmbio gerencial
    # ------------------------------------------------------------------
    split_cambio_origem = fields.Selection(
        ORIGENS_CAMBIO, "Origem do câmbio", default="bacen"
    )
    split_valor_empresa = fields.Float(
        "Valor na moeda da empresa",
        digits=(16, 2),
        help="Valor da linha convertido para a moeda da empresa (taxa oficial do "
        "Odoo). "
        "É sobre ele que a PTAX é aplicada.",
    )
    split_cambio_taxa = fields.Float(
        "Câmbio gerencial", digits=(12, 6), aggregator=False
    )
    split_valor_brl = fields.Float("Valor em BRL", digits=(16, 2))
    split_cambio_efetivo = fields.Float(
        "Câmbio efetivo",
        digits=(12, 6),
        compute="_compute_split_cambio_efetivo",
        help="Valor em BRL dividido pelo valor da linha.",
    )

    @api.depends("split_valor_brl", "split_valor_empresa")
    def _compute_split_cambio_efetivo(self):
        for st in self:
            st.split_cambio_efetivo = (
                st.split_valor_brl / st.split_valor_empresa
                if st.split_valor_empresa
                else 0.0
            )

    def _split_valor_empresa(self):
        """Valor na moeda da empresa (ex.: USD recebido pela Split Canada vira CAD)."""
        self.ensure_one()
        moeda_empresa = self.company_id.currency_id
        moeda_linha = self.currency_id or moeda_empresa
        if moeda_linha == moeda_empresa or not self.date:
            return self.amount
        return moeda_linha._convert(
            self.amount, moeda_empresa, self.company_id, self.date
        )

    def _split_ptax(self):
        """PTAX da moeda da empresa (BRL sempre pelo BACEN)."""
        self.ensure_one()
        moeda = self.company_id.currency_id.name
        if moeda == "BRL":
            return 1.0
        if moeda in MOEDAS_PTAX and self.date:
            return self.env["split.cambio.bacen"].taxa(moeda, self.date)
        return 0.0

    def _split_valores_cambio(self, origem, taxa, valor_brl):
        """Devolve (valor_empresa, taxa, valor_brl) conforme a origem escolhida."""
        self.ensure_one()
        base = self._split_valor_empresa()
        if origem == "linhas":
            return base, taxa, valor_brl
        if origem == "bacen":
            taxa = self._split_ptax()
        if origem != "recebido":
            valor_brl = round(base * (taxa or 0.0), 2)
        return base, taxa, valor_brl

    def _split_calcular_cambio(self):
        for st in self:
            base, taxa, brl = st._split_valores_cambio(
                st.split_cambio_origem or "bacen",
                st.split_cambio_taxa,
                st.split_valor_brl,
            )
            vals = {}
            if float_compare(
                base or 0.0, st.split_valor_empresa or 0.0, precision_digits=2
            ):
                vals["split_valor_empresa"] = base
            if float_compare(
                taxa or 0.0, st.split_cambio_taxa or 0.0, precision_digits=6
            ):
                vals["split_cambio_taxa"] = taxa
            if float_compare(brl or 0.0, st.split_valor_brl or 0.0, precision_digits=2):
                vals["split_valor_brl"] = brl
            if not st.split_cambio_origem:
                vals["split_cambio_origem"] = "bacen"
            if vals:
                st.with_context(split_sem_calculo=True).write(vals)

    @api.model
    def _split_calcular_cambio_todos(self):
        linhas = self.search([])
        linhas._split_calcular_cambio()
        linhas._split_numerar()

    @api.onchange("split_cambio_origem", "split_cambio_taxa", "split_valor_brl")
    def _onchange_split_cambio(self):
        for st in self:
            st.split_valor_empresa, st.split_cambio_taxa, st.split_valor_brl = (
                st._split_valores_cambio(
                    st.split_cambio_origem, st.split_cambio_taxa, st.split_valor_brl
                )
            )

    # ------------------------------------------------------------------
    # Ordem do extrato por mês (mais antigo primeiro)
    # ------------------------------------------------------------------
    split_seq = fields.Integer("Nº no mês", readonly=True, index=True)
    split_seq_mes = fields.Char(
        "Linha do extrato",
        readonly=True,
        index=True,
        help="Mês do extrato / posição da linha no mês.",
    )

    def _split_numerar(self):
        meses = {
            (st.journal_id.id, st.date.strftime("%Y-%m")) for st in self if st.date
        }
        for journal_id, mes in meses:
            journal = self.env["account.journal"].browse(journal_id)
            ano, m = (int(x) for x in mes.split("-"))
            inicio = fields.Date.to_date(f"{ano}-{m:02d}-01")
            fim = fields.Date.to_date(f"{ano + (m == 12)}-{(m % 12) + 1:02d}-01")
            linhas = self.search(
                [
                    ("journal_id", "=", journal_id),
                    ("date", ">=", inicio),
                    ("date", "<", fim),
                ]
            )
            sinal = -1 if journal.split_extrato_decrescente else 1
            zeradas = linhas.filtered(lambda st: not st.amount)
            for st in zeradas:
                if st.split_seq or st.split_seq_mes:
                    st.with_context(split_sem_calculo=True).write(
                        {"split_seq": 0, "split_seq_mes": False}
                    )
            ordenadas = (linhas - zeradas).sorted(
                key=lambda st: (st.date, sinal * st.id)
            )
            prefixo = journal.split_prefixo or journal.code or journal.name
            for n, st in enumerate(ordenadas, start=1):
                rotulo = f"{prefixo} / {mes} / {n:03d}"
                if st.split_seq != n or st.split_seq_mes != rotulo:
                    st.with_context(split_sem_calculo=True).write(
                        {"split_seq": n, "split_seq_mes": rotulo}
                    )

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._split_calcular_cambio()
        records._split_numerar()
        return records

    def write(self, vals):
        if "payment_ref" in vals and self.env.uid != SUPERUSER_ID:
            for st in self:
                if st.payment_ref and (vals["payment_ref"] or "") != st.payment_ref:
                    raise UserError(
                        _(
                            "O Rótulo é o histórico original do banco e não pode ser "
                            "alterado. "
                            "Use o Histórico da linha classificada para observações."
                        )
                    )
        res = super().write(vals)
        if not self.env.context.get("split_sem_calculo"):
            if CAMPOS_CAMBIO & set(vals):
                self._split_calcular_cambio()
            if {"date", "journal_id"} & set(vals):
                self._split_numerar()
        return res
