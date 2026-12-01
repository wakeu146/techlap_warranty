from odoo import _, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare


class StockPicking(models.Model):
    """Create warranties only after a customer delivery is completed."""

    _inherit = "stock.picking"

    def _action_done(self):
        """Create warranties after stock has confirmed the delivered quantities."""
        result = super()._action_done()
        completed_pickings = self.filtered(lambda picking: picking.state == "done")
        completed_pickings._record_warranty_returns()
        completed_pickings._check_warranty_replacements()
        completed_deliveries = self.filtered(
            lambda picking: picking.state == "done"
            and picking.picking_type_code == "outgoing"
            and not picking.return_id
        )
        completed_deliveries._create_delivery_warranties()
        return result

    def _record_warranty_returns(self):
        """Record returns only when a stock source or user link identifies warranty."""
        return_model = self.env["techlap.warranty.return"]
        for picking in self:
            return_moves = picking.move_ids.filtered(
                lambda move: move.state == "done"
                and move.location_id.usage == "customer"
                and move.location_dest_id.usage == "internal"
            )
            for move in return_moves:
                if move.product_id.tracking == "serial":
                    return_lines = move.move_line_ids.filtered(
                        lambda line: line.quantity > 0
                    )
                    if not return_lines and (
                        move.origin_returned_move_id or move.warranty_return_id
                    ):
                        raise ValidationError(
                            _("A serial return must identify the returned serial number.")
                        )
                    for move_line in return_lines:
                        if not move_line.lot_id:
                            raise ValidationError(
                                _("A serial return must identify the returned serial number.")
                            )
                        warranty = picking._get_warranty_for_return(
                            move, move_line.lot_id
                        )
                        if not warranty:
                            continue
                        if return_model.search_count(
                            [("return_move_line_id", "=", move_line.id)]
                        ):
                            continue
                        quantity = move_line.product_uom_id._compute_quantity(
                            move_line.quantity, move.product_id.uom_id
                        )
                        return_model.create(
                            {
                                "warranty_id": warranty.id,
                                "return_picking_id": picking.id,
                                "return_move_line_id": move_line.id,
                                "quantity": quantity,
                            }
                        )
                    continue

                warranty = picking._get_warranty_for_return(move)
                if not warranty:
                    continue
                if return_model.search_count([("return_move_id", "=", move.id)]):
                    continue
                quantity = move.product_uom._compute_quantity(
                    move.quantity, move.product_id.uom_id
                )
                return_model.create(
                    {
                        "warranty_id": warranty.id,
                        "return_picking_id": picking.id,
                        "return_move_id": move.id,
                        "quantity": quantity,
                    }
                )

    def _get_warranty_for_return(self, move, lot=False):
        """Resolve a return by its original move or an explicit warranty link."""
        warranty_model = self.env["techlap.warranty"]
        origin_move = move.origin_returned_move_id
        warranty = move.warranty_return_id
        if warranty:
            warranty_source_move = (
                warranty.source_move_id or warranty.source_move_line_id.move_id
            )
            if origin_move and warranty_source_move != origin_move:
                raise ValidationError(
                    _("The selected warranty does not match the original delivery line.")
                )
            if lot and warranty.lot_id != lot:
                raise ValidationError(
                    _("The selected warranty does not match the returned serial number.")
                )
            return warranty
        if not origin_move:
            return warranty_model

        if lot:
            domain = [
                ("source_move_line_id.move_id", "=", origin_move.id),
                ("lot_id", "=", lot.id),
            ]
        else:
            domain = [
                ("source_move_id", "=", origin_move.id),
                ("lot_id", "=", False),
            ]
        warranties = warranty_model.search(domain, limit=2)
        if len(warranties) > 1:
            raise ValidationError(
                _("The return matches more than one warranty. Link it manually.")
            )
        if not warranties and lot:
            source_warranties = warranty_model.search(
                [("source_move_line_id.move_id", "=", origin_move.id)], limit=1
            )
            if source_warranties:
                raise ValidationError(
                    _("The returned serial number does not match its warranty.")
                )
        return warranties

    def _check_warranty_replacements(self):
        """Keep linked replacement deliveries attached to the original claim."""
        for picking in self:
            replacement_moves = picking.move_ids.filtered(
                lambda move: move.warranty_replacement_claim_id
            )
            for move in replacement_moves:
                if (
                    picking.picking_type_code != "outgoing"
                    or move.location_dest_id.usage != "customer"
                ):
                    raise ValidationError(
                        _("A warranty replacement must be delivered to a customer.")
                    )
                if (
                    move.warranty_replacement_claim_id.warranty_id.company_id
                    != picking.company_id
                ):
                    raise ValidationError(
                        _("The replacement and warranty must belong to the same company.")
                    )

    def _create_delivery_warranties(self):
        """Create one warranty per delivered serial or non-serial move."""
        warranty_model = self.env["techlap.warranty"]
        for picking in self:
            if not picking.date_done:
                raise ValidationError(
                    _("A completed delivery must have a delivery date.")
                )

            start_date = picking._get_warranty_start_date(picking.date_done)
            moves = picking.move_ids.filtered(
                lambda move: move.state == "done"
                and move.sale_line_id
                and move.location_dest_id.usage == "customer"
                and not move.origin_returned_move_id
                and not move.warranty_replacement_claim_id
            )
            existing_move_ids = set(
                warranty_model.search(
                    [("source_move_id", "in", moves.ids)]
                ).mapped("source_move_id").ids
            )
            move_lines = moves.filtered(
                lambda move: move.product_id.tracking == "serial"
            ).move_line_ids
            existing_move_line_ids = set(
                warranty_model.search(
                    [("source_move_line_id", "in", move_lines.ids)]
                ).mapped("source_move_line_id").ids
            )
            existing_lot_ids = set(
                warranty_model.search(
                    [("lot_id", "in", move_lines.lot_id.ids)]
                ).mapped("lot_id").ids
            )
            warranty_values = []

            for move in moves:
                product = move.product_id
                template = product.product_tmpl_id
                if not template.has_warranty:
                    continue
                if template.warranty_months <= 0:
                    raise ValidationError(
                        _(
                            "Set a positive warranty duration on %(product)s before "
                            "validating this delivery.",
                            product=product.display_name,
                        )
                    )

                base_values = {
                    "partner_id": move.sale_line_id.order_id.partner_id.id,
                    "company_id": picking.company_id.id,
                    "product_id": product.id,
                    "sale_order_id": move.sale_line_id.order_id.id,
                    "sale_order_line_id": move.sale_line_id.id,
                    "picking_id": picking.id,
                    "start_date": start_date,
                    "warranty_months": template.warranty_months,
                    "warranty_terms": template.warranty_terms,
                }

                if product.tracking == "serial":
                    for move_line in move.move_line_ids.filtered(
                        lambda line: line.quantity > 0
                    ):
                        if not move_line.lot_id:
                            raise ValidationError(
                                _(
                                    "A serial number is required to create a warranty "
                                    "for %(product)s.",
                                    product=product.display_name,
                                )
                            )
                        if (
                            move_line.id in existing_move_line_ids
                            or move_line.lot_id.id in existing_lot_ids
                        ):
                            continue
                        delivered_quantity = move_line.product_uom_id._compute_quantity(
                            move_line.quantity, product.uom_id
                        )
                        if float_compare(
                            delivered_quantity,
                            1.0,
                            precision_rounding=product.uom_id.rounding,
                        ) != 0:
                            raise ValidationError(
                                _(
                                    "Each serial-tracked warranty must cover exactly "
                                    "one unit of %(product)s.",
                                    product=product.display_name,
                                )
                            )
                        warranty_values.append(
                            {
                                **base_values,
                                "lot_id": move_line.lot_id.id,
                                "quantity": delivered_quantity,
                                "source_move_line_id": move_line.id,
                            }
                        )
                        existing_lot_ids.add(move_line.lot_id.id)
                    continue

                if move.id in existing_move_ids:
                    continue
                delivered_quantity = move.product_uom._compute_quantity(
                    move.quantity, product.uom_id
                )
                if float_compare(
                    delivered_quantity,
                    0.0,
                    precision_rounding=product.uom_id.rounding,
                ) <= 0:
                    continue
                warranty_values.append(
                    {
                        **base_values,
                        "quantity": delivered_quantity,
                        "source_move_id": move.id,
                    }
                )

            if warranty_values:
                warranties = warranty_model.create(warranty_values)
                warranties._link_existing_invoices()

    def _get_warranty_start_date(self, delivery_datetime):
        """Use Douala's local calendar date rather than the server's UTC date."""
        return fields.Datetime.context_timestamp(
            self.with_context(tz="Africa/Douala"), delivery_datetime
        ).date()
