"""Painéis do site (dashboards) e quem pode vê-los.

Os painéis são cadastrados aqui e aparecem na tela "Painéis" do site
SplitCoin. Cada painel soma o PAGO (Bling antes do corte, Odoo depois) por uma
destas condições (o texto contém uma das palavras do painel):
- Busca por Justificativas: a justificativa;
- Busca por tipo de Conta Bancária: o tipo da conta que pagou (de-para da
  t_bancos, coluna tipo_conta), ex.: CONTA LIVRE;
- Busca por Budget: o nome do budget, ex.: ATS, GAME, SANRIOUS;
- Busca por Budget geral: o budget geral da conta analítica do budget;
- Busca por Cliente: o cliente da conta analítica do budget.
Fora a busca por justificativas, o budget IGNORAR nunca entra.

Só quem está no grupo "Liberar painéis do site" vê estes menus e pode
mudar alguma coisa.
"""

import re
import unicodedata

from odoo import api, fields, models
from odoo.exceptions import ValidationError

TIPOS_BUSCA = [
    ("justificativa", "Busca por Justificativas"),
    ("tipo_conta", "Busca por tipo de Conta Bancária"),
    ("budget", "Busca por Budget"),
    ("budget_geral", "Busca por Budget geral"),
    ("cliente", "Busca por Cliente"),
]

CORES_PAINEL = [
    ("#8B95FF", "Lavanda"),
    ("#4FD1C5", "Verde-água"),
    ("#F6AD55", "Laranja"),
    ("#B794F4", "Roxo"),
    ("#FC8181", "Vermelho"),
    ("#63B3ED", "Azul"),
    ("#68D391", "Verde"),
    ("#F687B3", "Rosa"),
    ("#F6E05E", "Amarelo"),
    ("#A3BFFA", "Azul-claro"),
    ("#81E6D9", "Turquesa"),
    ("#FBD38D", "Pêssego"),
    ("#D6BCFA", "Lilás"),
    ("#FEB2B2", "Salmão"),
    ("#90CDF4", "Céu"),
    ("#9AE6B4", "Menta"),
    ("#FBB6CE", "Rosa-claro"),
    ("#FAF089", "Limão"),
    ("#7F9CF5", "Anil"),
    ("#38B2AC", "Petróleo"),
    ("#ED8936", "Abóbora"),
    ("#9F7AEA", "Violeta"),
    ("#E53E3E", "Carmim"),
    ("#3182CE", "Azul-royal"),
    ("#38A169", "Verde-bandeira"),
    ("#D53F8C", "Magenta"),
    ("#D69E2E", "Mostarda"),
    ("#667EEA", "Índigo"),
    ("#4A5568", "Grafite"),
    ("#A0AEC0", "Cinza"),
    ("#C05621", "Ferrugem"),
    ("#B7791F", "Ocre"),
    ("#2C7A7B", "Verde-escuro"),
    ("#97266D", "Vinho"),
    ("#E2E8F0", "Gelo"),
]


def _sem_acento(texto):
    texto = unicodedata.normalize("NFD", str(texto or ""))
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def palavras_do_texto(texto):
    """ "evento, Espaço físico" -> ["EVENTO", "ESPACO FISICO"] (sem repetir)."""
    vistas, lista = set(), []
    for parte in re.split(r"[,;\n]", texto or ""):
        p = " ".join(_sem_acento(parte).upper().split())
        if p and p not in vistas:
            vistas.add(p)
            lista.append(p)
    return lista


class SplitPainel(models.Model):
    _name = "split.painel"
    _description = "Painel do site (dashboards)"
    _order = "sequence, id"

    name = fields.Char("Nome do painel", required=True)
    tipo_busca = fields.Selection(
        TIPOS_BUSCA,
        "Condição",
        required=True,
        default="justificativa",
        help="Justificativas: olha a justificativa do pagamento.\n"
        "Tipo de Conta Bancária: o tipo da conta que pagou (coluna tipo_conta da "
        "t_bancos).\n"
        "Budget: o nome do budget.\n"
        "Budget geral e Cliente: os da conta analítica do budget.\n"
        "Fora a busca por justificativas, o budget IGNORAR nunca entra.",
    )
    palavras = fields.Char(
        "Contém",
        required=True,
        help="Uma ou mais palavras, separadas por vírgula. Entra todo pagamento em que "
        "o texto da condição contenha qualquer uma delas. "
        "Justificativas: ex.: EVENTO ou VIAGEM, PASSAGEM. "
        "Tipo de conta bancária: ex.: CONTA LIVRE. "
        "Budget: ex.: ATS, GAME, SANRIOUS. "
        "Budget geral e Cliente: como estão na conta analítica. "
        "Não diferencia maiúsculas de minúsculas nem acentos.",
    )
    sequence = fields.Integer("Ordem", default=10)
    cor = fields.Selection(CORES_PAINEL, required=True, default="#8B95FF")
    active = fields.Boolean("Ativo", default=True)

    @api.constrains("palavras")
    def _check_palavras(self):
        for p in self:
            if not palavras_do_texto(p.palavras):
                raise ValidationError(
                    f'O painel "{p.name}" precisa de pelo menos uma palavra.'
                )


class SplitPainelAcesso(models.Model):
    _name = "split.painel.acesso"
    _description = "Quem vê os painéis do site"
    _order = "email"

    email = fields.Char("E-mail", required=True)
    paineis = fields.Boolean("Painéis", default=True)
    chat = fields.Boolean(
        "Pergunte ao SplitCoin",
        help="Para quando o chat com o Claude existir. Por enquanto não muda nada.",
    )
    obs = fields.Char("Observação")

    _sql_constraints = [
        ("email_unico", "unique(email)", "Este e-mail já está na lista."),
    ]

    @api.model
    def _limpar_email(self, valor):
        return (valor or "").strip().lower()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if "email" in vals:
                vals["email"] = self._limpar_email(vals["email"])
        return super().create(vals_list)

    def write(self, vals):
        if "email" in vals:
            vals["email"] = self._limpar_email(vals["email"])
        return super().write(vals)

    @api.constrains("email")
    def _check_email(self):
        for a in self:
            if not re.fullmatch(r"[^@\s]+@splitstudio\.tv", a.email or ""):
                raise ValidationError(
                    f'"{a.email}" não é um e-mail @splitstudio.tv. '
                    "O site só aceita entrar com a conta da Split."
                )


class SplitRestritoAcesso(models.Model):
    """Quem vê a janela DADOS RESTRITOS do site (cargo e salário atual de
    cada colaborador). Substitui a coluna email_com_acesso da antiga
    t_restrito: agora a lista é uma só, e vale para todas as pessoas.

    O RASTREIO tem regra própria (não depende desta lista): quem tem acesso
    a um budget de departamento vê o salário da equipe fixa só quando
    aquele departamento é projeto principal da pessoa no rateio do RH."""

    _name = "split.restrito.acesso"
    _description = "Quem vê os dados restritos do site"
    _order = "email"

    email = fields.Char("E-mail", required=True)
    obs = fields.Char("Observação")

    _sql_constraints = [
        ("email_unico", "unique(email)", "Este e-mail já está na lista."),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if "email" in vals:
                vals["email"] = (vals["email"] or "").strip().lower()
        return super().create(vals_list)

    def write(self, vals):
        if "email" in vals:
            vals["email"] = (vals["email"] or "").strip().lower()
        return super().write(vals)

    @api.constrains("email")
    def _check_email(self):
        for a in self:
            if not re.fullmatch(r"[^@\s]+@splitstudio\.tv", a.email or ""):
                raise ValidationError(
                    f'"{a.email}" não é um e-mail @splitstudio.tv. '
                    "O site só aceita entrar com a conta da Split."
                )
