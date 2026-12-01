from odoo import api, fields, models, _
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare


class TechlapWarrantyReturn(models.Model):
    """Keep an immutable quantity record for each validated customer return."""

    _name = "techlap.warranty.return"
    _description = "Warranty Return History"
    _order = "id desc"

    warranty_id = fields.Many2one(
        "techlap.warranty", string="Warranty", required=True, ondelete="restrict"
    )
    company_id = fields.Many2one(
        related="warranty_id.company_id", string="Company", store=True, index=True
    )
    return_picking_id = fields.Many2one(
        "stock.picking", string="Return Transfer", required=True, ondelete="restrict"
    )
    return_move_id = fields.Many2one(
        "stock.move", string="Return Line", ondelete="restrict"
    )
    return_move_line_id = fields.Many2one(
        "stock.move.line", string="Returned Serial Operation", ondelete="restrict"
    )
    quantity = fields.Float(string="Returned Quantity", required=True)

    _return_move_unique = models.Constraint(
        "UNIQUE(return_move_id)",
        "A stock return line can only be recorded once.",
    )
    _return_move_line_unique = models.Constraint(
        "UNIQUE(return_move_line_id)",
        "A returned serial operation can only be recorded once.",
    )

    @api.constrains(
        "warranty_id",
        "return_picking_id",
        "return_move_id",
        "return_move_line_id",
        "quantity",
    )
    def _check_returned_quantity(self):
        """Validate return links and keep cumulative quantity within the warranty."""
        for return_record in self:
            warranty = return_record.warranty_id
            if return_record.quantity <= 0:
                raise ValidationError(_("Returned quantity must be greater than zero."))
            if bool(return_record.return_move_id) == bool(
                return_record.return_move_line_id
            ):
                raise ValidationError(
                    _(
                        "A return record must point to one stock move or serial "
                        "operation."
                    )
                )
            if return_record.return_picking_id.state != "done":
                raise ValidationError(
                    _("Return history can only record completed moves.")
                )

            if return_record.return_move_line_id:
                move_line = return_record.return_move_line_id
                move = move_line.move_id
                warranty_source_move = (
                    warranty.source_move_id or warranty.source_move_line_id.move_id
                )
                if (
                    move.picking_id != return_record.return_picking_id
                    or move.product_id != warranty.product_id
                    or move_line.lot_id != warranty.lot_id
                ):
                    raise ValidationError(
                        _("The returned serial operation does not match this warranty.")
                    )
                if (
                    move.origin_returned_move_id
                    and move.origin_returned_move_id != warranty_source_move
                ):
                    raise ValidationError(
                        _("The return operation does not match the original delivery.")
                    )
                actual_quantity = move_line.product_uom_id._compute_quantity(
                    move_line.quantity, warranty.product_uom_id
                )
            else:
                move = return_record.return_move_id
                warranty_source_move = (
                    warranty.source_move_id or warranty.source_move_line_id.move_id
                )
                if (
                    move.picking_id != return_record.return_picking_id
                    or move.product_id != warranty.product_id
                    or move.product_id.tracking == "serial"
                ):
                    raise ValidationError(
                        _("The returned stock line does not match this warranty.")
                    )
                if (
                    move.origin_returned_move_id
                    and move.origin_returned_move_id != warranty_source_move
                ):
                    raise ValidationError(
                        _("The return line does not match the original delivery.")
                    )
                actual_quantity = move.product_uom._compute_quantity(
                    move.quantity, warranty.product_uom_id
                )
            if (
                move.state != "done"
                or move.location_id.usage != "customer"
                or move.location_dest_id.usage != "internal"
                or move.company_id != warranty.company_id
            ):
                raise ValidationError(
                    _(
                        "Warranty return history requires a completed customer return "
                        "in the warranty company."
                    )
                )
            if (
                move.origin_returned_move_id
                and move.origin_returned_move_id != warranty_source_move
            ) or (
                not move.origin_returned_move_id
                and move.warranty_return_id != warranty
            ):
                raise ValidationError(
                    _(
                        "The return must use its original move or an explicit "
                        "warranty link."
                    )
                )
            if float_compare(
                return_record.quantity,
                actual_quantity,
                precision_rounding=warranty.product_uom_id.rounding,
            ) != 0:
                raise ValidationError(
                    _("The recorded quantity must match the validated return quantity.")
                )
            total_returned = sum(warranty.return_ids.mapped("quantity"))
            if float_compare(
                total_returned,
                warranty.quantity,
                precision_rounding=warranty.product_uom_id.rounding,
            ) > 0:
                raise ValidationError(
                    _("Returned quantity cannot exceed the warranty quantity.")
                )
