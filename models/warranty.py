from dateutil.relativedelta import relativedelta

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare


class TechlapWarranty(models.Model):
    """Store warranty details for a customer's product."""

    _name = "techlap.warranty"
    _description = "TECH LAP Warranty"
    _rec_name = "reference"
    _order = "start_date desc, id desc"

    reference = fields.Char(
        string="Reference",
        required=True,
        readonly=True,
        copy=False,
        default="New",
        index=True,
    )
    partner_id = fields.Many2one(
        "res.partner", string="Customer", required=True, index=True
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    product_id = fields.Many2one(
        "product.product", string="Product", required=True, index=True
    )
    lot_id = fields.Many2one("stock.lot", string="Serial Number", index=True)
    sale_order_id = fields.Many2one("sale.order", string="Sales Order")
    sale_order_line_id = fields.Many2one(
        "sale.order.line", string="Sales Order Line", ondelete="restrict", index=True
    )
    picking_id = fields.Many2one("stock.picking", string="Delivery")
    source_move_id = fields.Many2one(
        "stock.move", string="Source Delivery Line", ondelete="restrict", copy=False
    )
    source_move_line_id = fields.Many2one(
        "stock.move.line",
        string="Source Serial Operation",
        ondelete="restrict",
        copy=False,
    )
    quantity = fields.Float(string="Quantity", required=True, default=1.0)
    product_uom_id = fields.Many2one(
        "uom.uom", string="Unit of Measure", related="product_id.uom_id", store=True
    )
    warranty_terms = fields.Text(string="Warranty Terms")
    invoice_id = fields.Many2one(
        "account.move", string="Primary Invoice", index=True
    )
    invoice_ids = fields.Many2many(
        "account.move",
        "techlap_warranty_additional_invoice_rel",
        "warranty_id",
        "invoice_id",
        string="Additional Invoices",
    )
    start_date = fields.Date(
        string="Start Date", required=True, default=fields.Date.context_today
    )
    warranty_months = fields.Integer(string="Duration (Months)", required=True)
    end_date = fields.Date(
        string="End Date", compute="_compute_end_date", store=True, index=True
    )
    status = fields.Selection(
        [
            ("active", "Active"),
            ("expired", "Expired"),
            ("void", "Void"),
        ],
        string="Status",
        required=True,
        default="active",
        index=True,
    )
    void_reason = fields.Text(
        string="Reason for Voiding",
        groups="techlap_warranty.group_warranty_manager",
    )
    return_ids = fields.One2many(
        "techlap.warranty.return",
        "warranty_id",
        string="Return History",
        readonly=True,
    )
    returned_quantity = fields.Float(
        string="Returned Quantity",
        compute="_compute_returned_quantity",
        store=True,
    )
    claim_ids = fields.One2many(
        "techlap.warranty.claim", "warranty_id", string="Claims", readonly=True
    )

    _reference_unique = models.Constraint(
        "UNIQUE(reference)",
        "Warranty reference must be unique.",
    )
    _source_move_unique = models.Constraint(
        "UNIQUE(source_move_id)",
        "A delivery line can only create one warranty.",
    )
    _source_move_line_unique = models.Constraint(
        "UNIQUE(source_move_line_id)",
        "A serial operation can only create one warranty.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Assign references and snapshot the product's duration at creation."""
        if not self._is_warranty_manager():
            if not self.env.user.has_group("stock.group_stock_user"):
                raise AccessError(
                    _("Only warranty managers or authorized stock users can create warranties.")
                )
            for vals in vals_list:
                self._check_automatic_create_values(vals)

        products = self.env["product.product"].browse(
            [vals["product_id"] for vals in vals_list if vals.get("product_id")]
        )
        products_by_id = {product.id: product for product in products}

        for vals in vals_list:
            if not vals.get("reference") or vals["reference"] == "New":
                reference = self.env["ir.sequence"].next_by_code("techlap.warranty")
                if not reference:
                    raise UserError(_("The warranty sequence is not configured."))
                vals["reference"] = reference

            if "warranty_months" not in vals and vals.get("product_id"):
                product = products_by_id[vals["product_id"]]
                vals["warranty_months"] = self._get_product_warranty_months(product)

        return super().create(vals_list)

    def write(self, vals):
        """Restrict operational users to verified invoice links and no manual edits."""
        if not self._is_warranty_manager():
            if not self.env.user.has_group("account.group_account_invoice"):
                raise AccessError(_("Only warranty managers can edit warranties."))
            if set(vals) - {"invoice_id", "invoice_ids"}:
                raise AccessError(
                    _("Accounting users may only link matching posted invoices.")
                )
            self._check_invoice_values(vals)
        return super().write(vals)

    def unlink(self):
        """Keep warranties as permanent business records."""
        raise AccessError(_("Warranties cannot be deleted."))

    @api.onchange("product_id")
    def _onchange_product_id(self):
        """Prefill an empty duration without replacing a user's entered value."""
        if self.product_id and not self.warranty_months:
            self.warranty_months = self._get_product_warranty_months(self.product_id)

    def _get_product_warranty_months(self, product):
        """Read the current duration to copy it into a new warranty record."""
        return product.product_tmpl_id.warranty_months

    def _add_invoice(self, invoice):
        """Store every related invoice while preserving the original invoice field."""
        for warranty in self:
            if invoice == warranty.invoice_id or invoice in warranty.invoice_ids:
                continue
            if warranty.invoice_id:
                warranty.invoice_ids = [Command.link(invoice.id)]
            else:
                warranty.invoice_id = invoice

    def _link_existing_invoices(self):
        """Link invoices already posted when a delivery warranty is created."""
        if not (
            self.env.su
            or self.env.user.has_group("account.group_account_invoice")
        ):
            return
        for warranty in self.filtered("sale_order_line_id"):
            invoices = warranty.sale_order_line_id.invoice_lines.mapped("move_id")
            invoices = invoices.filtered(
                lambda invoice: invoice.state == "posted"
                and invoice.move_type == "out_invoice"
            )
            for invoice in invoices:
                warranty._add_invoice(invoice)

    def _check_invoice_values(self, vals):
        """Allow accounting users to link only posted invoices for this sale line."""
        invoice_ids = []
        if "invoice_id" in vals:
            if not vals["invoice_id"]:
                raise AccessError(_("Accounting users cannot remove invoice links."))
            invoice_ids.append(vals["invoice_id"])
        if "invoice_ids" in vals:
            for command in vals["invoice_ids"]:
                if command[0] != 4:
                    raise AccessError(
                        _("Accounting users may only add invoice links.")
                    )
                invoice_ids.append(command[1])

        invoices = self.env["account.move"].browse(invoice_ids)
        for warranty in self:
            if (
                "invoice_id" in vals
                and warranty.invoice_id
                and vals["invoice_id"] != warranty.invoice_id.id
            ):
                raise AccessError(
                    _("Accounting users cannot replace the primary invoice.")
                )
            for invoice in invoices:
                if (
                    invoice.state != "posted"
                    or invoice.move_type != "out_invoice"
                    or warranty.sale_order_line_id
                    not in invoice.invoice_line_ids.sale_line_ids
                ):
                    raise AccessError(
                        _("The invoice must be posted and match the warranty's sales line.")
                    )

    def _check_automatic_create_values(self, vals):
        """Permit stock users to create only exact records from done customer moves."""
        allowed_fields = {
            "partner_id",
            "company_id",
            "product_id",
            "lot_id",
            "sale_order_id",
            "sale_order_line_id",
            "picking_id",
            "source_move_id",
            "source_move_line_id",
            "quantity",
            "warranty_terms",
            "start_date",
            "warranty_months",
        }
        if set(vals) - allowed_fields:
            raise AccessError(
                _("Stock users can create warranties only from completed deliveries.")
            )
        source_move = self.env["stock.move"].browse(vals.get("source_move_id"))
        source_line = self.env["stock.move.line"].browse(
            vals.get("source_move_line_id")
        )
        if bool(source_move) == bool(source_line):
            raise AccessError(_("A generated warranty needs one exact delivery source."))

        move = source_line.move_id if source_line else source_move
        picking = move.picking_id
        sale_line = move.sale_line_id
        product = move.product_id
        template = product.product_tmpl_id
        if (
            move.state != "done"
            or picking.state != "done"
            or picking.picking_type_code != "outgoing"
            or picking.return_id
            or move.location_dest_id.usage != "customer"
            or move.origin_returned_move_id
            or move.warranty_replacement_claim_id
            or not sale_line
            or not template.has_warranty
            or template.warranty_months <= 0
        ):
            raise AccessError(
                _("The source must be a completed, warranty-eligible customer delivery.")
            )

        is_serial = product.tracking == "serial"
        if is_serial != bool(source_line):
            raise AccessError(
                _("The delivery source does not match the product's tracking method.")
            )
        expected_quantity = (
            source_line.product_uom_id._compute_quantity(
                source_line.quantity, product.uom_id
            )
            if source_line
            else move.product_uom._compute_quantity(move.quantity, product.uom_id)
        )
        expected_lot = source_line.lot_id.id if source_line else False
        expected_start = picking._get_warranty_start_date(picking.date_done)
        expected_values = {
            "partner_id": sale_line.order_id.partner_id.id,
            "company_id": picking.company_id.id,
            "product_id": product.id,
            "lot_id": expected_lot,
            "sale_order_id": sale_line.order_id.id,
            "sale_order_line_id": sale_line.id,
            "picking_id": picking.id,
            "source_move_id": move.id if not source_line else False,
            "source_move_line_id": source_line.id if source_line else False,
            "warranty_terms": template.warranty_terms or False,
            "start_date": expected_start,
            "warranty_months": template.warranty_months,
        }
        if any(
            vals.get(field, False) != value
            for field, value in expected_values.items()
        ):
            raise AccessError(
                _("Warranty values must match the source delivery and product settings.")
            )
        if float_compare(
            vals.get("quantity", 0.0),
            expected_quantity,
            precision_rounding=product.uom_id.rounding,
        ) != 0:
            raise AccessError(_("Warranty quantity must match the delivered quantity."))

    def _is_warranty_manager(self):
        """Recognize the manager role and Odoo's system superuser."""
        return self.env.su or self.env.user.has_group(
            "techlap_warranty.group_warranty_manager"
        )

    @api.depends("start_date", "warranty_months")
    def _compute_end_date(self):
        """Calculate the inclusive end date from the start date and duration."""
        for warranty in self:
            if warranty.start_date and warranty.warranty_months > 0:
                warranty.end_date = (
                    warranty.start_date
                    + relativedelta(months=warranty.warranty_months)
                    - relativedelta(days=1)
                )
            else:
                warranty.end_date = False

    @api.constrains("warranty_months")
    def _check_warranty_months(self):
        """Reject warranty records with a zero or negative duration."""
        for warranty in self:
            if warranty.warranty_months <= 0:
                raise ValidationError(
                    _("Warranty duration must be greater than 0 months.")
                )

    @api.constrains("product_id", "lot_id")
    def _check_lot_product(self):
        """Keep a selected serial number tied to its actual product."""
        for warranty in self:
            if (
                warranty.lot_id
                and warranty.product_id
                and warranty.lot_id.product_id != warranty.product_id
            ):
                raise ValidationError(
                    _("The serial number must belong to the selected product.")
                )

    @api.depends("return_ids.quantity")
    def _compute_returned_quantity(self):
        """Show the cumulative quantity returned without erasing the warranty."""
        for warranty in self:
            warranty.returned_quantity = sum(warranty.return_ids.mapped("quantity"))

    @api.constrains("status", "void_reason")
    def _check_void_reason(self):
        """Require a recorded manager explanation whenever a warranty is void."""
        for warranty in self:
            if warranty.status == "void" and (
                not warranty.void_reason or not warranty.void_reason.strip()
            ):
                raise ValidationError(_("A reason is required to void a warranty."))

    @api.model
    def _cron_expire_warranties(self):
        """Link posted invoices and expire warranties after their covered day."""
        warranties_to_reconcile = self.search(
            [("sale_order_line_id", "!=", False)]
        )
        warranties_to_reconcile._link_existing_invoices()
        today = fields.Date.context_today(self.with_context(tz="Africa/Douala"))
        expired_warranties = self.search(
            [("status", "=", "active"), ("end_date", "<", today)]
        )
        expired_warranties.write({"status": "expired"})
        return len(expired_warranties)
