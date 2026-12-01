from odoo import models


class AccountMove(models.Model):
    """Link newly posted customer invoices to their delivery warranties."""

    _inherit = "account.move"

    def _post(self, soft=True):
        """Link invoices after posting, when their final sale lines are available."""
        posted_moves = super()._post(soft=soft)
        customer_invoices = posted_moves.filtered(
            lambda move: move.state == "posted" and move.move_type == "out_invoice"
        )
        for invoice in customer_invoices:
            sale_lines = invoice.invoice_line_ids.sale_line_ids
            warranties = self.env["techlap.warranty"].search(
                [("sale_order_line_id", "in", sale_lines.ids)]
            )
            warranties._add_invoice(invoice)
        return posted_moves
