# pylint: disable=consider-merging-classes-inherited
from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

GRUPO_CADASTROS = "split_financeiro.group_split_cadastros"
SEM_DADOS = "SEM DADOS"

# Campos que só o financeiro pode alterar num cadastro financeiro.
CAMPOS_PROTEGIDOS = [
    "name",
    "split_cadastro_financeiro",
    "split_tipo_contato",
    "split_tipo_pessoa",
    "split_cpf_cnpj",
    "split_cpf_vinculado",
    "split_razao_social",
]
CAMPOS_OBRIGATORIOS = [
    "name",
    "split_tipo_contato",
    "split_tipo_pessoa",
    "split_cpf_cnpj",
    "split_cpf_vinculado",
    "split_razao_social",
]
CAMPOS_TEXTO = ["split_cpf_cnpj", "split_cpf_vinculado", "split_razao_social"]


class ResPartner(models.Model):
    _inherit = "res.partner"
    # A busca por nome também encontra pela razão social e pelo CPF/CNPJ.
    _rec_names_search = [
        "complete_name",
        "email",
        "ref",
        "vat",
        "company_registry",
        "split_razao_social",
        "split_cpf_cnpj",
    ]

    split_cadastro_financeiro = fields.Boolean(
        "Cadastro financeiro",
        index=True,
        help="Marca o contato como cadastro mestre do financeiro. "
        "Os campos principais passam a ser protegidos.",
    )
    split_tipo_contato = fields.Selection(
        [
            ("colaborador", "Colaborador"),
            ("cliente", "Cliente"),
            ("fornecedor", "Fornecedor"),
            ("socio", "Sócio"),
            ("outro", "Outro"),
        ],
        "Tipo de contato",
    )
    split_tipo_pessoa = fields.Selection(
        [
            ("pf", "Pessoa Física"),
            ("pj", "Pessoa Jurídica"),
            ("estrangeiro", "Estrangeiro"),
        ],
        "Tipo de pessoa",
    )
    split_cpf_cnpj = fields.Char(
        "CPF/CNPJ", index=True, help=f'Use "{SEM_DADOS}" quando não houver.'
    )
    split_cpf_vinculado = fields.Char(
        "CPF vinculado",
        index=True,
        help="CPF da pessoa dona deste cadastro (agrupa a PF e as PJs dela). "
        f'Use "{SEM_DADOS}" quando não houver.',
    )
    split_razao_social = fields.Char("Razão social")

    # Vindos do RH (livres)
    split_email_pessoal = fields.Char("E-mail pessoal")
    split_email_profissional = fields.Char("E-mail profissional")
    split_nome_creditos = fields.Char("Nome nos créditos")
    split_nome_social = fields.Char("Nome social")

    split_pode_editar = fields.Boolean(compute="_compute_split_pode_editar")

    # ------------------------------------------------------------------
    # Lista de escolha detalhada (para não escolher o cadastro errado)
    # ------------------------------------------------------------------
    def _split_rotulo_detalhado(self):
        self.ensure_one()
        doc = {"pj": "CNPJ", "pf": "CPF"}.get(self.split_tipo_pessoa, "Doc.")
        partes = [
            self.name or "",
            self.split_razao_social or "",
            f"{doc} {self.split_cpf_cnpj or SEM_DADOS}",
            f"vinc. {self.split_cpf_vinculado or SEM_DADOS}",
            f"id {self.id}",
        ]
        return " · ".join(p for p in partes if p)

    @api.model
    def name_search(self, name="", *args, **kwargs):
        """Só na lista de escolha (campos com o contexto split_detalhado):
        os cadastros financeiros aparecem com razão social, documento,
        CPF vinculado e id. Depois de escolhido, o campo volta a mostrar
        só o nome."""
        resultado = super().name_search(name, *args, **kwargs)
        if not self.env.context.get("split_detalhado"):
            return resultado
        parceiros = self.browse([r[0] for r in resultado]).filtered(
            "split_cadastro_financeiro"
        )
        detalhes = {p.id: p._split_rotulo_detalhado() for p in parceiros}
        return [(pid, detalhes.get(pid, nome)) for pid, nome in resultado]

    # ------------------------------------------------------------------
    def _split_pode(self):
        return self.env.uid == SUPERUSER_ID or self.env.user.has_group(GRUPO_CADASTROS)

    def _compute_split_pode_editar(self):
        pode = self._split_pode()
        for partner in self:
            partner.split_pode_editar = pode

    @staticmethod
    def _split_normalizar(vals):
        for campo in CAMPOS_TEXTO:
            if isinstance(vals.get(campo), str):
                vals[campo] = vals[campo].strip()
                if vals[campo].upper() == SEM_DADOS:
                    vals[campo] = SEM_DADOS

    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if (
            any(v.get("split_cadastro_financeiro") for v in vals_list)
            and not self._split_pode()
        ):
            raise AccessError(
                _("Somente o financeiro pode criar cadastros financeiros.")
            )
        for vals in vals_list:
            self._split_normalizar(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._split_normalizar(vals)
        campos = [c for c in CAMPOS_PROTEGIDOS if c in vals]
        if campos and not self._split_pode():
            alvo = (
                self
                if vals.get("split_cadastro_financeiro")
                else self.filtered("split_cadastro_financeiro")
            )
            for partner in alvo:
                for campo in campos:
                    if (partner[campo] or "") != (vals[campo] or ""):
                        rotulo = self._fields[campo].string
                        raise AccessError(
                            f'O campo "{rotulo}" de "{partner.name}" só pode ser '
                            "alterado pelo financeiro."
                        )
        return super().write(vals)

    # ------------------------------------------------------------------
    @api.constrains(*(["split_cadastro_financeiro"] + CAMPOS_OBRIGATORIOS))
    def _check_split_obrigatorios(self):
        for partner in self.filtered("split_cadastro_financeiro"):
            faltando = [
                self._fields[c].string for c in CAMPOS_OBRIGATORIOS if not partner[c]
            ]
            if faltando:
                raise ValidationError(
                    f'Cadastro "{partner.name or partner.split_razao_social}": '
                    f"preencha {', '.join(faltando)}."
                )

    @api.constrains("split_cpf_cnpj", "split_cpf_vinculado")
    def _check_split_cpf_cnpj_unico(self):
        """O mesmo CPF/CNPJ só pode se repetir se o CPF vinculado for
        diferente (ex.: duas pessoas recebendo pela mesma PJ)."""
        for partner in self:
            valor = (partner.split_cpf_cnpj or "").strip()
            if not valor or valor == SEM_DADOS:
                continue
            outros = self.with_context(active_test=False).search(
                [("id", "!=", partner.id), ("split_cpf_cnpj", "=ilike", valor)]
            )
            for outro in outros:
                vinc_a = partner.split_cpf_vinculado or SEM_DADOS
                vinc_b = outro.split_cpf_vinculado or SEM_DADOS
                if SEM_DADOS in (vinc_a, vinc_b) or vinc_a == vinc_b:
                    raise ValidationError(
                        f'O CPF/CNPJ {valor} já está no cadastro "{outro.name}". '
                        "Para repetir o mesmo CNPJ, os dois cadastros precisam ter "
                        "CPFs vinculados diferentes."
                    )
