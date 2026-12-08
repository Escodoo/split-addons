"""18.0.20.7.0 - contrato e serviço nas linhas das contas.

As despesas do site que já estavam no Odoo ganham os serviços (pela lista
Split → Serviços) e o contrato, e as contas que vieram delas passam a
mostrar os dois. Contrato "não informado" ou serviço fora da lista marcam a
despesa como incompleta, como acontece com as novas.
"""

from odoo import SUPERUSER_ID, api

from odoo.addons.split_financeiro.models.account_move import contrato_do_site


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Caixa = env["split.despesa.site"].with_context(
        split_do_site=True, tracking_disable=True, mail_create_nolog=True
    )
    for rec in Caixa.search([]):
        servicos, fora = Caixa._split_servicos_do_site(rec.servico, "")
        vals = {"servico_ids": [(6, 0, servicos.ids)]}
        if fora or not servicos or not contrato_do_site(rec.contrato):
            vals["pendente"] = True
        rec.write(vals)
        if rec.move_id:
            rec._split_justificativa_nas_contas()
