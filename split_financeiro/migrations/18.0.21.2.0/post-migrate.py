"""18.0.21.2.0 - situação cadastral na Receita (ATIVA, BAIXADA...).

Os CNPJs já foram consultados neste mês, mas sem guardar a situação. Zera
a data da consulta das pessoas jurídicas para o Odoo reconsultar todas em
segundo plano (em lotes, respeitando o limite da BrasilAPI).
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    cr.execute("""
        UPDATE res_partner
           SET split_receita_atualizado_em = NULL
         WHERE split_cadastro_financeiro
           AND split_tipo_pessoa = 'pj'
    """)
    env = api.Environment(cr, SUPERUSER_ID, {})
    cron = env.ref("split_financeiro.cron_split_receita", raise_if_not_found=False)
    if cron:
        cron.sudo()._trigger()
