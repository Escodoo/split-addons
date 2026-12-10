from odoo import api, fields, models


class SplitEmailSite(models.Model):
    """Lista de quem pode entrar no site (antiga t_emails)."""

    _name = "split.email.site"
    _description = "E-mail com acesso ao site"
    _order = "name"

    name = fields.Char("E-mail", required=True)
    active = fields.Boolean("Ativo", default=True)

    _sql_constraints = [
        ("name_uniq", "unique(name)", "Esse e-mail já está na lista."),
    ]

    @staticmethod
    def _split_limpar(vals):
        if isinstance(vals.get("name"), str):
            vals["name"] = vals["name"].strip().lower()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._split_limpar(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._split_limpar(vals)
        return super().write(vals)


class SplitRastreio(models.Model):
    """Equipe fixa de cada departamento, um período por linha (antiga t_rastreio)."""

    _name = "split.rastreio"
    _description = "Rastreio - equipe fixa"
    _order = "departamento, name, data_entrada"

    departamento = fields.Char(required=True, index=True)
    name = fields.Char("Nome completo", required=True)
    cpf = fields.Char("CPF")
    data_entrada = fields.Date("Entrada")
    data_saida = fields.Date("Saída")


class SplitFuncaoTributacao(models.Model):
    """Lista de serviços do site (antiga t_funcoes_tributacao)."""

    _name = "split.funcao.tributacao"
    _description = "Serviço / código de tributação"
    _order = "name"

    name = fields.Char("Serviço", required=True)
    name_en = fields.Char(
        "Serviço em inglês",
        help="Usado nos projetos internacionais (budget de tipo SERVIÇO "
        "INTERNACIONAL): "
        "na coluna Serviço do Controle despesas do site e na descrição da nota. "
        "Vazio: continua em português.",
    )
    codigo = fields.Char("Código de tributação")
    active = fields.Boolean("Ativa", default=True)

    @api.model
    def _split_mapa_ingles(self):
        """{"animação": "Animation", ...} (chave sem diferença de maiúsculas)."""
        return {
            f.name.strip().lower(): f.name_en.strip()
            for f in self.sudo()
            .with_context(active_test=False)
            .search([("name_en", "!=", False)])
            if f.name and f.name_en and f.name_en.strip()
        }

    def write(self, vals):
        res = super().write(vals)
        if {"name", "name_en"} & set(vals):
            # Notas da Equipe Folha que ainda não foram pedidas: refaz o texto
            # (o nome em inglês pode ter acabado de ser preenchido).
            linhas = (
                self.env["split.folha.linha"]
                .sudo()
                .search([("status", "in", ("aguardando", "liberado"))])
            )
            if linhas:
                self.env.add_to_compute(linhas._fields["rubrica"], linhas)
                linhas._recompute_recordset(["rubrica"])
        return res
