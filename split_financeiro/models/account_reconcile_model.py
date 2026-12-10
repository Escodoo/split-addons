# pylint: disable=consider-merging-classes-inherited
import re

from odoo import fields, models

from .account_move import CONTRATOS, TIPOS_DOCUMENTO, sem_acento

# Regras que já vêm preenchidas (nome da regra -> justificativa, contrato,
# serviço). Usado na atualização do módulo e pelo "Configurar Canada".
# Só completa o que estiver vazio: o que alguém já escolheu fica.
REGRAS_PADRAO = {
    "boa - international transaction fee": (
        "TARIFA BANCÁRIA",
        "fornecedor",
        "Tarifa bancária",
    ),
    "boa - overdraft fee": ("TARIFA BANCÁRIA", "fornecedor", "Tarifa bancária"),
    "desjardins - fixed service charges": (
        "TARIFA BANCÁRIA",
        "fornecedor",
        "Tarifa bancária",
    ),
    "desjardins - funds transfer charges": (
        "TARIFA BANCÁRIA",
        "fornecedor",
        "Tarifa bancária",
    ),
    "boa - syncsketch": ("FERRAMENTAS", "fornecedor", "Software"),
    "boa - openai": ("FERRAMENTAS", "fornecedor", "Software"),
    "boa - adobe": ("FERRAMENTAS", "fornecedor", "Software"),
    "boa - at&t": ("INTERNET - TELEFONE", "fornecedor", "Telefonia e internet"),
    "boa - omotayo cpa": ("ASSESSORIA CONTÁBIL", "fornecedor", "Assessoria Contábil"),
    "boa - guaranteed payment jonas": (
        "REMUNERAÇÃO SÓCIOS",
        "socio",
        "Produção Executiva",
    ),
}
SERVICOS_NOVOS = (
    "Tarifa bancária",
    "Software",
    "Telefonia e internet",
    "Assessoria Contábil",
)


def chave_texto(texto):
    """Compara sem acento, sem maiúsculas e com qualquer tipo de traço."""
    texto = re.sub(r"[\u2010-\u2015-]+", "-", sem_acento(texto).lower())
    return " ".join(texto.split())


def preencher_regras_padrao(env):
    """Cria os serviços que faltam e completa as regras conhecidas.
    Devolve um resumo em texto."""
    Servico = env["split.funcao.tributacao"].sudo().with_context(active_test=False)
    Just = env["split.justificativa"].sudo().with_context(active_test=False)
    servicos = {chave_texto(s.name): s for s in Servico.search([])}
    justificativas = {chave_texto(j.name): j for j in Just.search([])}
    resumo = []
    for nome in SERVICOS_NOVOS:
        if chave_texto(nome) not in servicos:
            servicos[chave_texto(nome)] = Servico.create({"name": nome})
            resumo.append(f"Serviço criado: {nome}.")

    regras = (
        env["account.reconcile.model"].sudo().with_context(active_test=False).search([])
    )
    for regra in regras:
        padrao = REGRAS_PADRAO.get(chave_texto(regra.name))
        if not padrao:
            continue
        nome_just, contrato, nome_servico = padrao
        just = justificativas.get(chave_texto(nome_just))
        servico = servicos.get(chave_texto(nome_servico))
        for linha in regra.line_ids:
            vals = {}
            if not linha.split_justificativa_id and just:
                vals["split_justificativa_id"] = just.id
            if not linha.split_contrato:
                vals["split_contrato"] = contrato
            if not linha.split_servico_ids and servico:
                vals["split_servico_ids"] = [(6, 0, servico.ids)]
            if vals:
                linha.write(vals)
                resumo.append(
                    f"Regra {regra.name} ({regra.company_id.name}): preenchida."
                )
        if not just:
            resumo.append(f"Atenção: justificativa {nome_just} não encontrada.")
        if not servico:
            resumo.append(f"Atenção: serviço {nome_servico} não encontrado.")
    return resumo


class AccountReconcileModelLine(models.Model):
    _inherit = "account.reconcile.model.line"

    split_justificativa_id = fields.Many2one(
        "split.justificativa",
        "Justificativa",
        ondelete="restrict",
        help="Justificativa que a regra já preenche na conciliação.",
    )
    split_contrato = fields.Selection(CONTRATOS, "Contrato")
    split_servico_ids = fields.Many2many(
        "split.funcao.tributacao",
        "split_rml_servico_rel",
        "line_id",
        "servico_id",
        string="Serviços",
    )
    split_tipo_documento = fields.Selection(TIPOS_DOCUMENTO, "Tipo de documento")

    def _get_write_off_move_line_dict(self, balance, currency):
        vals = super()._get_write_off_move_line_dict(balance, currency)
        just = self.split_justificativa_id
        # Mesmo formato usado pela tela de conciliação: [id, nome].
        vals["split_justificativa_id"] = [just.id, just.display_name] if just else False
        vals["split_contrato"] = self.split_contrato or False
        vals["split_servico_ids"] = [
            [s.id, s.display_name] for s in self.split_servico_ids
        ]
        if self.split_tipo_documento:
            vals["split_tipo_documento"] = self.split_tipo_documento
        return vals
