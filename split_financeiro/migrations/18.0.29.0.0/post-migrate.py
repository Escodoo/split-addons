"""18.0.29.0.0: acessos da Split.

- Os masters do código (Victor e Cid) ficam masters; o usuário do Cid é criado se faltar
  (sem senha: entra quando o login com Google for ligado, na hospedagem).
- Painel Acessos: uma linha por usuário interno.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    from odoo.addons.split_financeiro.models.acessos import G_MASTER, MASTERS_CODIGO

    env = api.Environment(cr, SUPERUSER_ID, {"no_reset_password": True})
    master = env.ref(G_MASTER)
    Users = env["res.users"].with_context(active_test=False)
    for login in MASTERS_CODIGO:
        user = Users.search([("login", "=ilike", login)], limit=1)
        if not user:
            empresas = env["res.company"].search([])
            user = Users.create(
                {
                    "name": "Cid" if login.startswith("cid@") else login.split("@")[0],
                    "login": login,
                    "email": login,
                    "company_id": env.ref("base.main_company").id,
                    "company_ids": [(6, 0, empresas.ids)],
                    "groups_id": [(6, 0, [env.ref("base.group_user").id])],
                }
            )
        if user.share:  # era só do portal ("Meu cadastro"): vira usuário interno
            user.write({"groups_id": [(6, 0, [env.ref("base.group_user").id])]})
        user.write({"active": True, "groups_id": [(4, master.id)]})
    env["split.acesso"]._split_sincronizar()
    # nada que estava na fila de e-mails sai mais (envio bloqueado até a hospedagem)
    env["mail.mail"].search([("state", "in", ("outgoing", "exception"))]).write(
        {
            "state": "cancel",
            "failure_reason": "Envio de e-mails bloqueado na Split (Odoo local).",
        }
    )
