# pylint: disable=consider-merging-classes-inherited
"""Acessos da Split.

- Masters do código (MASTERS_CODIGO): sempre masters, não podem ser arquivados,
  excluídos, nem ter o login trocado ou o acesso tirado, nem por eles mesmos.
  Só eles incluem ou tiram outros masters.
- Usuários internos só com e-mail do Workspace da Split (@splitstudio.tv).
- Painel "Acessos" (split.acesso): uma linha por usuário interno; cada um só
  muda o que pode dar (masters: tudo; administração geral: tudo menos masters e
  dados sensíveis; o RH, no split_rh: Funcionários, Folga e dados sensíveis).
- Menus de Contatos e Painéis só para quem tem o acesso.
- E-mails: nada sai do Odoo enquanto um master não liberar o envio
  (Definições › Geral › Split). O Odoo está numa máquina local.
"""

import logging

from odoo import _, api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

MASTERS_CODIGO = ("victor.leal@splitstudio.tv", "cid@splitstudio.tv")
DOMINIO = "splitstudio.tv"
G_MASTER = "split_financeiro.group_split_master"
G_ADMIN = "split_financeiro.group_split_admin_geral"
G_CONTATOS = "split_financeiro.group_split_contatos"
G_PAINEIS = "split_financeiro.group_split_dashboards"
# Usuários técnicos do Odoo (fora das regras)
USUARIOS_TECNICOS = (
    "base.user_root",
    "base.default_user",
    "base.public_user",
    "base.template_portal_user_id",
)
# Grupos que o painel nunca tira
GRUPOS_FIXOS = (
    "base.group_user",
    "base.group_portal",
    "base.group_public",
    "base.group_allow_export",
    "base.group_multi_company",
    "base.group_multi_currency",
    "base.group_no_one",
)


def eh_master_codigo(login):
    return (login or "").strip().lower() in MASTERS_CODIGO


def email_split(login):
    return (login or "").strip().lower().endswith("@" + DOMINIO)


# ----------------------------------------------------------------------
# Usuários
# ----------------------------------------------------------------------
class ResUsers(models.Model):
    _inherit = "res.users"

    def _split_ids_tecnicos(self):
        ids = set()
        for xmlid in USUARIOS_TECNICOS:
            registro = self.env.ref(xmlid, raise_if_not_found=False)
            if registro:
                ids.add(registro.id)
        return ids

    def _split_masters(self):
        """{id: é master} dos usuários de self (lido no banco, sem cache)."""
        grupo = self.env.ref(G_MASTER, raise_if_not_found=False)
        if not grupo or not self.ids:
            return {}
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT uid FROM res_groups_users_rel WHERE gid = %s AND uid IN %s",
            [grupo.id, tuple(self.ids)],
        )
        com = {r[0] for r in self.env.cr.fetchall()}
        return {uid: uid in com for uid in self.ids}

    def _split_conferir_masters(self, antes):
        """Depois de uma mudança: os masters do código continuam masters, e só
        eles (ou o próprio sistema, nas atualizações) incluem ou tiram masters."""
        depois = self._split_masters()
        codigo = {u.id for u in self.sudo() if eh_master_codigo(u.login)}
        if any(antes.get(uid) and not depois.get(uid) for uid in codigo):
            raise ValidationError(
                _(
                    "Os masters do código (Victor e Cid) não podem perder o acesso de "
                    "master."
                )
            )
        mudou = [uid for uid in depois if depois[uid] != antes.get(uid, False)]
        if mudou and not self.env.su and not eh_master_codigo(self.env.user.login):
            raise AccessError(
                _("Só os masters do código (Victor e Cid) incluem ou tiram masters.")
            )

    @api.constrains("login", "active", "groups_id")
    def _check_split_email_workspace(self):
        tecnicos = self._split_ids_tecnicos()
        for user in self:
            if (
                user.id in tecnicos
                or not user.active
                or user._is_portal()
                or user._is_public()
            ):
                continue
            if not email_split(user.login):
                raise ValidationError(
                    _(
                        "Usuário interno só com e-mail do Workspace da Split "
                        "(@%(dominio)s): %(login)s",
                        dominio=DOMINIO,
                        login=user.login,
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        users = super().create(vals_list)
        users._split_conferir_masters({})
        internos = users.filtered(
            lambda u: not u.share and u.id not in self._split_ids_tecnicos()
        )
        if internos:
            self.env["split.acesso"].sudo()._split_criar_linhas(internos)
        return users

    def write(self, vals):
        codigo = self.filtered(lambda u: eh_master_codigo(u.login))
        if codigo:
            if "login" in vals and any(
                (vals["login"] or "").strip().lower() != u.login.lower() for u in codigo
            ):
                raise UserError(
                    _("O login dos masters do código não pode ser trocado.")
                )
            if "active" in vals and not vals["active"]:
                raise UserError(_("Os masters do código não podem ser arquivados."))
        antes = self._split_masters()
        res = super().write(vals)
        self._split_conferir_masters(antes)
        if any(
            k == "groups_id" or k.startswith(("in_group_", "sel_groups_")) for k in vals
        ):
            internos = self.filtered(
                lambda u: not u.share and u.id not in self._split_ids_tecnicos()
            )
            if internos:
                self.env["split.acesso"].sudo()._split_criar_linhas(internos)
        return res

    def unlink(self):
        if any(eh_master_codigo(u.login) for u in self):
            raise UserError(_("Os masters do código não podem ser excluídos."))
        if (
            not self.env.su
            and not eh_master_codigo(self.env.user.login)
            and any(v for v in self._split_masters().values())
        ):
            raise AccessError(
                _("Só os masters do código (Victor e Cid) excluem masters.")
            )
        return super().unlink()


class ResGroups(models.Model):
    _inherit = "res.groups"

    def write(self, vals):
        grupo = self.env.ref(G_MASTER, raise_if_not_found=False)
        if grupo and "users" in vals:
            todos = (
                self.env["res.users"].with_context(active_test=False).sudo().search([])
            )
            antes = todos._split_masters()
            res = super().write(vals)
            todos._split_conferir_masters(antes)
            return res
        return super().write(vals)


# ----------------------------------------------------------------------
# Menus de Contatos e Painéis
# ----------------------------------------------------------------------
class IrUiMenu(models.Model):
    _inherit = "ir.ui.menu"

    @api.model
    def _split_menus_restritos(self):
        """[(xmlid do menu, grupo que vê)]. O split_rh
        acrescenta Funcionários e Folga.
        """
        return [
            ("contacts.menu_contacts", G_CONTATOS),
            ("spreadsheet_dashboard.spreadsheet_dashboard_menu_root", G_PAINEIS),
            ("base.menu_management", G_MASTER),
        ]  # Aplicativos

    @api.model
    @tools.ormcache("frozenset(self.env.user.groups_id.ids)", "debug")
    def _visible_menu_ids(self, debug=False):
        visiveis = set(super()._visible_menu_ids(debug))
        for xmlid, grupo in self._split_menus_restritos():
            menu = self.env.ref(xmlid, raise_if_not_found=False)
            if menu and menu.id in visiveis and not self.env.user.has_group(grupo):
                filhos = (
                    self.sudo()
                    .with_context(**{"ir.ui.menu.full_list": True})
                    .search([("id", "child_of", menu.id)])
                )
                visiveis -= set(filhos.ids)
        return frozenset(visiveis)


# ----------------------------------------------------------------------
# E-mails bloqueados
# ----------------------------------------------------------------------
def emails_bloqueados(env):
    return (
        not env["ir.config_parameter"]
        .sudo()
        .get_param("split_financeiro.emails_liberados")
    )


class MailMail(models.Model):
    _inherit = "mail.mail"

    def send(self, auto_commit=False, raise_exception=False, post_send_callback=None):
        """Envio bloqueado: o e-mail fica cancelado na fila (nem tenta conectar)."""
        if emails_bloqueados(self.env):
            pendentes = self.filtered(lambda m: m.state in ("outgoing", "exception"))
            if pendentes:
                _logger.warning(
                    "%s e-mail(s) NÃO enviado(s): envio bloqueado na Split.",
                    len(pendentes),
                )
                pendentes.sudo().write(
                    {
                        "state": "cancel",
                        "failure_reason": "Envio de e-mails bloqueado na Split (Odoo "
                        "local).",
                    }
                )
            return True
        return super().send(
            auto_commit=auto_commit,
            raise_exception=raise_exception,
            post_send_callback=post_send_callback,
        )


class IrMailServer(models.Model):
    _inherit = "ir.mail_server"

    def send_email(self, message, *args, **kwargs):
        if emails_bloqueados(self.env):
            _logger.warning(
                "E-mail NÃO enviado (envio bloqueado na Split): %s",
                message.get("Subject"),
            )
            return message.get("Message-Id") or "split-envio-bloqueado"
        return super().send_email(message, *args, **kwargs)


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    split_emails_liberados = fields.Boolean(
        "Liberar o envio de e-mails",
        config_parameter="split_financeiro.emails_liberados",
        help="Desligado: nenhum e-mail sai do Odoo (convites, avisos, senhas). Ligue "
        "só "
        "depois da hospedagem.",
    )


# ----------------------------------------------------------------------
# Painel de acessos
# ----------------------------------------------------------------------
class SplitAcesso(models.Model):
    _name = "split.acesso"
    _description = "Acessos da Split"
    _order = "name"
    _rec_name = "name"

    user_id = fields.Many2one(
        "res.users",
        "Usuário",
        required=True,
        ondelete="cascade",
        readonly=True,
        index=True,
    )
    name = fields.Char(related="user_id.name", string="Nome", store=True)
    login = fields.Char(related="user_id.login", string="E-mail", store=True)
    ativo = fields.Boolean(compute="_compute_ativo")
    master_codigo = fields.Boolean(
        compute="_compute_permissoes", string="Master do código"
    )
    # o que quem está olhando pode mudar nesta linha
    # default: na tela de "Novo" o Odoo não calcula (usa o default)
    pode_master = fields.Boolean(
        compute="_compute_permissoes",
        default=lambda self: "codigo" in self._split_niveis(),
    )
    pode_geral = fields.Boolean(
        compute="_compute_permissoes",
        default=lambda self: self._split_pode("geral", self._split_niveis()),
    )
    bloqueada = fields.Boolean(compute="_compute_permissoes")

    # novos acessos: e-mail e nome (só na criação)
    novo_email = fields.Char(
        "E-mail (@splitstudio.tv)", compute="_compute_novo", inverse="_inverse_nada"
    )
    novo_nome = fields.Char(
        "Nome da pessoa", compute="_compute_novo", inverse="_inverse_nada"
    )

    master = fields.Boolean(compute="_compute_acessos", inverse="_inverse_nada")
    admin_geral = fields.Boolean(
        "Administração geral",
        compute="_compute_acessos",
        inverse="_inverse_nada",
        help="Entra em todos os módulos e dá acessos (menos masters e dados "
        "sensíveis). Não entra em Definições.",
    )
    contatos = fields.Boolean(compute="_compute_acessos", inverse="_inverse_nada")
    paineis = fields.Boolean(
        "Painéis", compute="_compute_acessos", inverse="_inverse_nada"
    )
    faturamento = fields.Selection(
        [
            ("nenhum", "Sem acesso"),
            ("faturamento", "Faturamento"),
            ("administrador", "Administrador"),
        ],
        compute="_compute_acessos",
        inverse="_inverse_nada",
        default="nenhum",
    )
    fin_cadastros = fields.Boolean(
        "Cadastros financeiros", compute="_compute_acessos", inverse="_inverse_nada"
    )
    fin_pagar = fields.Boolean(
        "Botão Pagar", compute="_compute_acessos", inverse="_inverse_nada"
    )
    fin_folha_liberar = fields.Boolean(
        "Equipe Folha: congelar e liberar",
        compute="_compute_acessos",
        inverse="_inverse_nada",
    )
    fin_folha_financeiro = fields.Boolean(
        "Equipe Folha: conta e tomador",
        compute="_compute_acessos",
        inverse="_inverse_nada",
    )
    fin_site = fields.Boolean(
        "Acessos do site", compute="_compute_acessos", inverse="_inverse_nada"
    )

    _sql_constraints = [
        ("usuario_unico", "unique(user_id)", "Este usuário já está no painel.")
    ]

    # ------------------------------------------------------------------
    # Regras: campo -> (nível de quem pode dar, {valor: [grupos]})
    # O split_rh acrescenta Funcionários/Folga e dados sensíveis.
    # ------------------------------------------------------------------
    @api.model
    def _split_regras(self):
        return {
            "master": ("codigo", {True: [G_MASTER]}),
            "admin_geral": ("geral", {True: [G_ADMIN]}),
            "contatos": ("geral", {True: [G_CONTATOS]}),
            "paineis": ("geral", {True: [G_PAINEIS]}),
            "faturamento": (
                "geral",
                {
                    "faturamento": ["account.group_account_invoice"],
                    "administrador": ["account.group_account_manager"],
                },
            ),
            "fin_cadastros": (
                "geral",
                {True: ["split_financeiro.group_split_cadastros"]},
            ),
            "fin_pagar": (
                "geral",
                {True: ["split_financeiro.group_split_botao_pagar"]},
            ),
            "fin_folha_liberar": (
                "geral",
                {True: ["split_financeiro.group_folha_liberar"]},
            ),
            "fin_folha_financeiro": (
                "geral",
                {True: ["split_financeiro.group_folha_financeiro"]},
            ),
            "fin_site": ("geral", {True: ["split_financeiro.group_split_paineis"]}),
        }

    @api.model
    def _split_niveis(self):
        """Níveis que o usuário atual tem para dar acessos."""
        user = self.env.user
        niveis = set()
        if self.env.su or eh_master_codigo(user.login):
            niveis |= {"codigo", "master", "geral"}
        if user.has_group(G_MASTER):
            niveis |= {"master", "geral"}
        if user.has_group(G_ADMIN):
            niveis.add("geral")
        return niveis

    @api.model
    def _split_pode(self, nivel, niveis):
        return nivel in niveis or ("master" in niveis and nivel != "codigo")

    def _grupo(self, xmlid):
        return self.env.ref(xmlid, raise_if_not_found=False)

    def _tem(self, user, xmlids):
        grupos = [self._grupo(x) for x in xmlids]
        return all(g and g in user.groups_id for g in grupos)

    @api.depends("user_id")
    def _compute_ativo(self):
        for linha in self:
            linha.ativo = linha.user_id.with_context(active_test=False).active

    @api.depends_context("uid")
    def _compute_permissoes(self):
        niveis = self._split_niveis()
        codigo = "codigo" in niveis
        for linha in self:
            linha.master_codigo = eh_master_codigo(linha.user_id.login)
            linha.pode_master = codigo and not linha.master_codigo
            linha.pode_geral = self._split_pode("geral", niveis)
            # masters do código: sempre tudo (não há o que mudar); outro master:
            # só os masters do código mexem
            linha.bloqueada = linha.master_codigo or bool(
                linha.user_id
                and linha.user_id.sudo().has_group(G_MASTER)
                and not codigo
            )

    def _compute_acessos(self):
        regras = self._split_regras()
        for linha in self:
            user = linha.user_id.sudo()
            for campo, (_nivel, valores) in regras.items():
                if list(valores) == [True]:
                    linha[campo] = self._tem(user, valores[True])
                else:
                    atual = "nenhum"
                    for valor, xmlids in valores.items():
                        if self._tem(user, xmlids):
                            atual = valor  # o último (o mais alto) que a pessoa tem
                    linha[campo] = atual

    def _compute_novo(self):
        self.novo_email = False
        self.novo_nome = False

    def _inverse_nada(self):
        """Gravado em write() (os acessos viram grupos do usuário)."""

    # ------------------------------------------------------------------
    # Gravar
    # ------------------------------------------------------------------
    def _split_grupos_gerenciados(self):
        """Grupos que o painel controla (e os que eles trazem junto)."""
        fixos = {g.id for g in (self._grupo(x) for x in GRUPOS_FIXOS) if g}
        ids = set()
        for _nivel, valores in self._split_regras().values():
            for xmlids in valores.values():
                for xmlid in xmlids:
                    grupo = self._grupo(xmlid)
                    if grupo:
                        ids |= {grupo.id} | set(grupo.trans_implied_ids.ids)
        return ids - fixos

    def _split_aplicar(self, mudancas):
        """Confere quem pode e grava os grupos do usuário de cada linha."""
        regras = self._split_regras()
        niveis = self._split_niveis()
        for campo in mudancas:
            nivel = regras[campo][0]
            if not self._split_pode(nivel, niveis):
                raise AccessError(
                    _('Você não pode mudar o acesso "%s".', self._fields[campo].string)
                )
        gerenciados = self._split_grupos_gerenciados()
        for linha in self:
            if linha.master_codigo and mudancas.get("master") is False:
                raise UserError(_("Os masters do código são sempre masters."))
            if (
                linha.master_codigo or linha.user_id.sudo().has_group(G_MASTER)
            ) and "codigo" not in niveis:
                raise AccessError(
                    _(
                        "Só os masters do código (Victor e Cid) mudam os acessos de um "
                        "master."
                    )
                )
            desejado = {campo: linha[campo] for campo in regras}
            desejado.update(mudancas)
            if linha.master_codigo:
                desejado["master"] = True
            explicitos = set()
            for campo, (_nivel, valores) in regras.items():
                for xmlid in valores.get(desejado[campo], []):
                    grupo = self._grupo(xmlid)
                    if grupo:
                        explicitos.add(grupo.id)
            user = linha.user_id.sudo()
            atuais = set(user.groups_id.ids)
            novos = (atuais - gerenciados) | explicitos
            if novos != atuais:
                # sudo: quem dá o acesso não precisa de "Direitos de acesso" do Odoo;
                # a conferência de quem pode foi feita acima.
                user.with_context(split_painel=True).write(
                    {"groups_id": [(6, 0, sorted(novos))]}
                )
        self.invalidate_recordset()

    @api.model_create_multi
    def create(self, vals_list):
        regras = self._split_regras()
        niveis = self._split_niveis()
        linhas = self.browse()
        for vals in vals_list:
            if vals.get("user_id") and self.env.su:
                user = self.env["res.users"].browse(vals["user_id"])
            else:
                if (
                    not (niveis & {"geral", "master"})
                    and not self._split_pode_criar_extra()
                ):
                    raise AccessError(_("Você não pode dar acesso a novas pessoas."))
                email = (vals.get("novo_email") or "").strip().lower()
                if not email_split(email):
                    raise ValidationError(
                        _("Informe um e-mail do Workspace da Split (@%s).", DOMINIO)
                    )
                Users = (
                    self.env["res.users"]
                    .sudo()
                    .with_context(active_test=False, no_reset_password=True)
                )
                user = Users.search([("login", "=", email)], limit=1)
                if user and user.share:
                    # quem já entra no "Meu cadastro" (portal) passa a ser usuário
                    # interno
                    user.write(
                        {"groups_id": [(6, 0, [self.env.ref("base.group_user").id])]}
                    )
                elif not user:
                    empresas = self.env["res.company"].sudo().search([])
                    user = Users.create(
                        {
                            "name": vals.get("novo_nome") or email.split("@")[0],
                            "login": email,
                            "email": email,
                            "lang": self.env.user.lang or "pt_BR",
                            "tz": self.env.user.tz or "America/Sao_Paulo",
                            "company_id": self.env.company.id,
                            "company_ids": [(6, 0, empresas.ids)],
                            "groups_id": [(6, 0, [self.env.ref("base.group_user").id])],
                        }
                    )
                if not user.active:
                    user.active = True
            linha = self.sudo().search([("user_id", "=", user.id)], limit=1)
            if not linha:
                linha = super(SplitAcesso, self.sudo()).create({"user_id": user.id})
            mudancas = {k: v for k, v in vals.items() if k in regras}
            if mudancas:
                linha.with_env(self.env)._split_aplicar(mudancas)
            linhas |= linha
        return linhas.with_env(self.env)

    @api.model
    def _split_pode_criar_extra(self):
        """O split_rh deixa o administrador do RH dar acesso a novas pessoas."""
        return False

    def write(self, vals):
        regras = self._split_regras()
        mudancas = {k: vals.pop(k) for k in list(vals) if k in regras}
        vals.pop("novo_email", None)
        vals.pop("novo_nome", None)
        if mudancas:
            self._split_aplicar(mudancas)
        return super().write(vals) if vals else True

    def action_tirar_acesso(self):
        """Arquiva o usuário (some do Odoo; o histórico fica)."""
        niveis = self._split_niveis()
        if not self._split_pode("geral", niveis):
            raise AccessError(_("Você não pode tirar o acesso de alguém ao Odoo."))
        for linha in self:
            if linha.master_codigo:
                raise UserError(_("Os masters do código não podem ser arquivados."))
            if linha.user_id.sudo().has_group(G_MASTER) and "codigo" not in niveis:
                raise AccessError(
                    _("Só os masters do código (Victor e Cid) tiram um master.")
                )
            linha.user_id.sudo().active = False
        return True

    def action_devolver_acesso(self):
        niveis = self._split_niveis()
        if not self._split_pode("geral", niveis):
            raise AccessError(_("Você não pode devolver o acesso de alguém ao Odoo."))
        self.user_id.sudo().with_context(active_test=False).write({"active": True})
        return True

    @api.model
    def _split_criar_linhas(self, users):  # pylint: disable=missing-return
        existentes = set(self.sudo().search([("user_id", "in", users.ids)]).user_id.ids)
        for user in users:
            if user.id not in existentes:
                super(SplitAcesso, self.sudo()).create({"user_id": user.id})

    @api.model
    def _split_sincronizar(self):
        """Uma linha por usuário interno (na instalação/atualização)."""
        Users = self.env["res.users"].sudo().with_context(active_test=False)
        tecnicos = Users._split_ids_tecnicos()
        internos = Users.search([("share", "=", False)]).filtered(
            lambda u: u.id not in tecnicos
        )
        self._split_criar_linhas(internos)
