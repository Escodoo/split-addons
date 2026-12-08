def migrate(cr, version):
    # Contas já confirmadas: o vencimento de hoje vira o vencimento original.
    cr.execute("""
        UPDATE account_move
           SET split_vencimento_original = invoice_date_due
         WHERE state = 'posted'
           AND split_vencimento_original IS NULL
           AND invoice_date_due IS NOT NULL
           AND move_type IN ('in_invoice', 'in_refund', 'in_receipt',
                             'out_invoice', 'out_refund', 'out_receipt')
    """)
    # A competência dos relatórios passa a ser a data contábil da conta.
    cr.execute("""
        UPDATE account_analytic_line aal
           SET split_data_competencia = am.date
          FROM account_move_line aml
          JOIN account_move am ON am.id = aml.move_id
         WHERE aal.move_line_id = aml.id
    """)
