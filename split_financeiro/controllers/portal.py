"""Pré-visualizar (portal) e o download de lá no modelo da Split."""

from odoo.addons.account.controllers.portal import PortalAccount

PADRAO_ODOO = (
    "account.account_invoices",
    "account.report_invoice",
    "account.report_invoice_with_payments",
)


class SplitPortalAccount(PortalAccount):
    def _show_report(self, model, report_type, report_ref, download=False):
        if (
            getattr(model, "_name", "") == "account.move"
            and len(model) == 1
            and report_ref in PADRAO_ODOO
        ):
            relatorio = model.sudo()._split_relatorio()
            if relatorio:
                report_ref = relatorio.report_name
        return super()._show_report(model, report_type, report_ref, download=download)
