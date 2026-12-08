# pylint: disable=consider-merging-classes-inherited
"""18.0.37.1.5 — Invoice da Split em todo lugar e Contact Name no cadastro.

- Enviar (e-mail), Imprimir e Pré-visualizar usam o modelo da Split:
  diário de invoices → "Invoice - Split"; diário de recibos → "Recibo - Split".
- Botão "Pagar" escondido: a baixa é sempre pela conciliação do extrato.
- Contact Name fica no cadastro financeiro e vem sozinho na invoice.
- IBAN da conta bancária é conferido ao salvar (dígitos de controle).
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .fatura_split import iban_valido

RELATORIO_POR_DOCUMENTO = {
    "invoice": "split_financeiro.split_report_invoice",
    "recibo": "split_financeiro.split_report_recibo",
}
TIPOS_CLIENTE = ("out_invoice", "out_refund")


class ResPartner(models.Model):
    _inherit = "res.partner"

    split_contato_invoice = fields.Char(
        "Contact Name (invoices)",
        help="Contato do cliente que sai nas invoices (ex.: Sichta, Joe). Preenche "
        "sozinho o "
        '"Contact Name" das invoices deste cadastro.',
    )


class ResPartnerBank(models.Model):
    _inherit = "res.partner.bank"

    @api.constrains("split_iban")
    def _check_split_iban(self):
        for conta in self:
            if conta.split_iban and not iban_valido(conta.split_iban):
                raise ValidationError(
                    _(
                        "O IBAN %s não confere (os dígitos de controle não batem). "
                        "Confira no banco: "
                        "uma transferência com IBAN errado é devolvida.",
                        conta.split_iban,
                    )
                )


class AccountMove(models.Model):
    _inherit = "account.move"

    def _split_relatorio(self):
        """Modelo de PDF da Split para o documento (ou nada, se não houver)."""
        self.ensure_one()
        if self.move_type not in TIPOS_CLIENTE:
            return self.env["ir.actions.report"]
        ref = RELATORIO_POR_DOCUMENTO.get(self.journal_id.split_documento)
        return (
            self.env.ref(ref, raise_if_not_found=False)
            if ref
            else self.env["ir.actions.report"]
        )

    def _get_invoice_report_filename(self, extension="pdf"):
        relatorio = (
            not self.env.context.get("invoice_report") and self._split_relatorio()
        )
        if relatorio:
            return super(
                AccountMove, self.with_context(invoice_report=relatorio)
            )._get_invoice_report_filename(extension=extension)
        return super()._get_invoice_report_filename(extension=extension)

    @api.onchange("partner_id")
    def _onchange_split_contato_invoice(self):
        if (
            self.move_type in TIPOS_CLIENTE
            and self.state == "draft"
            and self.partner_id
        ):
            contato = self.partner_id.commercial_partner_id.split_contato_invoice
            if contato or self.split_contato_nome:
                self.split_contato_nome = contato or False


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _get_default_pdf_report_id(self, move):
        return move._split_relatorio() or super()._get_default_pdf_report_id(move)
