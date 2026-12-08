# pylint: disable=consider-merging-classes-inherited
import logging

from odoo import fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Tabelas do Supabase que guardam o budget pelo NOME. Ao renomear um budget
# no Odoo, todas passam a usar o nome novo na mesma hora (ao salvar).
TABELAS_DO_SITE_COM_BUDGET = (
    "despesas_projetos",
    "budget_config",
    "budget_themes",
    "comments",
    "historico_alteracoes",
    "larguras_usuario",
    "notificacoes",
    "temas_usuario",
    "vinculos_odoo",
)


class AccountAnalyticAccount(models.Model):
    """Colunas da t_budgets que o site usa. Ficam no próprio budget
    (conta analítica) e são publicadas no BigQuery."""

    _inherit = "account.analytic.account"

    split_fora_site = fields.Boolean(
        "Não enviar ao site",
        help="Budgets técnicos do Odoo (ex.: IGNORAR) ficam fora da t_budgets.",
    )
    split_natureza = fields.Char("Natureza")
    split_planilha = fields.Char("Planilha")
    split_situacao = fields.Char("Situação (site)")
    split_unid_negocio = fields.Char("Unidade de negócio (site)")
    split_budget_geral = fields.Char("Budget geral (site)")
    split_empresa = fields.Char("Empresa (site)")
    split_projeto = fields.Char("Projeto")
    split_tipo = fields.Char("Tipo (site)")
    split_emails_acesso = fields.Text(
        "E-mails com acesso",
        help="E-mails que enxergam este budget no site, separados por vírgula. "
        "Em branco, só os masters enxergam.",
    )

    # --- renomear sem quebrar o site --------------------------------------
    def _split_eh_budget(self):
        """Esta conta analítica é um budget (plano Budgets ou um subplano dele)?"""
        self.ensure_one()
        plano = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "=ilike", "Budgets")], limit=1)
        )
        if not plano or not self.plan_id:
            return False
        raiz = plano.root_id or plano
        return (self.sudo().plan_id.root_id or self.sudo().plan_id) == raiz

    def write(self, vals):
        if "name" not in vals:
            return super().write(vals)
        novo = (vals.get("name") or "").strip()
        trocas = []
        for conta in self:
            antigo = (conta.name or "").strip()
            if antigo and novo and antigo != novo and conta._split_eh_budget():
                outro = (
                    self.sudo()
                    .with_context(active_test=False)
                    .search(
                        [
                            ("id", "!=", conta.id),
                            ("plan_id", "=", conta.plan_id.id),
                            ("name", "=ilike", novo),
                        ],
                        limit=1,
                    )
                )
                if outro:
                    raise UserError(
                        f'Já existe outro budget chamado "{novo}". '
                        "Escolha outro nome."
                    )
                trocas.append((conta, antigo))
        res = super().write(vals)
        for conta, antigo in trocas:
            conta._split_renomear_no_site(antigo, novo)
        return res

    def _split_renomear_no_site(self, antigo, novo):
        """O nome mudou no Odoo: o site, a caixa de despesas e os vínculos
        passam a usar o nome novo. Se o site não responder, o Odoo desfaz a
        mudança (nada fica pela metade)."""
        self.ensure_one()
        config = self.env["split.bigquery.config"].sudo()._principal()
        Caixa = (
            self.env["split.despesa.site"]
            .sudo()
            .with_context(
                split_do_site=True, tracking_disable=True, mail_create_nolog=True
            )
        )
        Caixa.search([("budget", "=", antigo)]).write({"budget": novo})
        if not (config.supabase_url and config.supabase_chave):
            return
        cliente = config._cliente_supabase()
        feitas = []
        try:
            for tabela in TABELAS_DO_SITE_COM_BUDGET:
                try:
                    cliente.alterar(
                        tabela, {"budget": f"eq.{antigo}"}, {"budget": novo}
                    )
                except UserError as e:
                    # Tabela que ainda não existe neste Supabase: segue.
                    if (
                        "does not exist" in str(e)
                        or "42P01" in str(e)
                        or "PGRST205" in str(e)
                    ):
                        continue
                    raise
                feitas.append(tabela)
        except Exception as e:
            for tabela in feitas:  # desfaz o que já tinha mudado
                try:
                    cliente.alterar(
                        tabela, {"budget": f"eq.{novo}"}, {"budget": antigo}
                    )
                except Exception:
                    _logger.exception(
                        "Split: não consegui desfazer %s ao renomear", tabela
                    )
            raise UserError(
                f'Não consegui renomear "{antigo}" no site: {e}\n'
                "Nada foi alterado. Tente de novo."
            ) from e
        # Faz todas as cópias do site esquecerem a lista antiga (a mesma
        # marca usada pelo "Atualizar agora").
        try:
            cliente.inserir(
                "pedidos_atualizacao",
                [
                    {
                        "email": "odoo",
                        "budgets": [novo],
                        "todos": False,
                        "situacao": "feito",
                        "resultado": f'Budget renomeado: "{antigo}" -> "{novo}".',
                    }
                ],
            )
        except Exception:
            _logger.warning("Split: não marquei a atualização do site após renomear.")
