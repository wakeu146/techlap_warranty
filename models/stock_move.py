from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class StockMove(models.Model):
    """Add explicit links for replacements and unmatched customer returns."""

    _inherit = "stock.move"

    warranty_replacement_claim_id = fields.Many2one(
        "techlap.warranty.claim",
        string="Warranty Replacement Claim",
        copy=True,
        ondelete="restrict",
    )
    warranty_return_id = fields.Many2one(
        "techlap.warranty",
        string="Warranty for Return",
        copy=False,
        ondelete="restrict",
    )

    @api.constrains(
        "product_id",
        "origin_returned_move_id",
        "warranty_replacement_claim_id",
        "warranty_return_id",
    )
    def _check_warranty_move_links(self):
        """Prevent users from linking a move to an unrelated product or claim."""
        for move in self:
            if (
                move.warranty_return_id
                and move.warranty_return_id.product_id != move.product_id
            ):
                raise ValidationError(
                    _("The selected warranty must belong to the returned product.")
                )
            if (
                move.warranty_return_id
                and move.warranty_return_id.company_id != move.company_id
            ):
                raise ValidationError(
                    _("The selected warranty must belong to the transfer company.")
                )
            claim = move.warranty_replacement_claim_id
            if claim and (
                claim.decision != "approved"
                or claim.outcome != "replacement"
                or claim.warranty_id.product_id != move.product_id
                or claim.warranty_id.company_id != move.company_id
            ):
                raise ValidationError(
                    _(
                        "A replacement move must match an approved replacement claim "
                        "for the same product and company."
                    )
                )
