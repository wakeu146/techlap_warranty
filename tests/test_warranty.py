from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestTechlapWarranty(TransactionCase):
    """Test warranty, claim, return, delivery, report, and expiry behavior."""

    def setUp(self):
        """Create the customer and a product with a configured warranty duration."""
        super().setUp()
        self.partner = self.env["res.partner"].create({"name": "Warranty Customer"})
        self.product_template = self.env["product.template"].create(
            {
                "name": "Warranty Product",
                "is_storable": True,
                "has_warranty": True,
                "warranty_months": 6,
                "warranty_terms": "Keep the serial number available.",
            }
        )
        self.product = self.product_template.product_variant_id
        self.stock_location = self.env.ref("stock.stock_location_stock")
        self.customer_location = self.env.ref("stock.stock_location_customers")
        self.outgoing_type = self.env.ref("stock.picking_type_out")

    def _create_warranty(self, **values):
        """Create a warranty with common required values for each test."""
        warranty_values = {
            "partner_id": self.partner.id,
            "product_id": self.product.id,
            "start_date": fields.Date.to_date("2026-12-01"),
        }
        warranty_values.update(values)
        return self.env["techlap.warranty"].create(warranty_values)

    def _create_sale_delivery(
        self,
        product=None,
        ordered=1.0,
        delivered=1.0,
        lots=None,
        sale_line=None,
        create_backorder=False,
        replacement_claim=None,
        validation_user=None,
    ):
        """Validate a stock delivery with exactly the supplied available stock."""
        product = product or self.product
        if not sale_line:
            sale_line = self._create_sale_line(product=product, ordered=ordered)

        quant_model = self.env["stock.quant"]
        if lots:
            for lot in lots:
                quant_model._update_available_quantity(
                    product, self.stock_location, 1.0, lot_id=lot
                )
        else:
            quant_model._update_available_quantity(
                product, self.stock_location, delivered
            )

        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.outgoing_type.id,
                "location_id": self.stock_location.id,
                "location_dest_id": self.customer_location.id,
                "partner_id": self.partner.id,
            }
        )
        move_values = {
            "description_picking": product.display_name,
            "product_id": product.id,
            "product_uom_qty": ordered,
            "product_uom": product.uom_id.id,
            "location_id": self.stock_location.id,
            "location_dest_id": self.customer_location.id,
            "picking_id": picking.id,
            "sale_line_id": sale_line.id,
        }
        if replacement_claim:
            move_values["warranty_replacement_claim_id"] = replacement_claim.id
        self.env["stock.move"].create(move_values)
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.quantity = delivered
        picking.move_ids.picked = True
        if validation_user:
            picking = picking.with_user(validation_user)
        if create_backorder:
            picking._action_done()
        else:
            picking.with_context(cancel_backorder=True)._action_done()
        picking = self.env["stock.picking"].browse(picking.id)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.move_ids.mapped("state"), ["done"])
        self.assertEqual(picking.move_ids.mapped("sale_line_id"), sale_line)
        self.assertTrue(
            all(move.location_dest_id.usage == "customer" for move in picking.move_ids)
        )
        self.assertEqual(sum(picking.move_ids.mapped("quantity")), delivered)
        return picking, sale_line

    def _create_sale_line(self, product=None, ordered=1.0):
        """Create a sale line for delivery and invoice-link tests."""
        product = product or self.product
        order = self.env["sale.order"].create({"partner_id": self.partner.id})
        return self.env["sale.order.line"].create(
            {
                "order_id": order.id,
                "name": product.display_name,
                "product_id": product.id,
                "product_uom_qty": ordered,
                "product_uom_id": product.uom_id.id,
                "price_unit": 100.0,
            }
        )

    def _create_posted_invoice(self, sale_line):
        """Post a customer invoice linked to a sale line for integration tests."""
        company = self.env.company
        journal = self.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", company.id)],
            limit=1,
        )
        if not journal:
            journal = self.env["account.journal"].create(
                {
                    "name": "Warranty Test Sales",
                    "code": "WTS",
                    "type": "sale",
                    "company_id": company.id,
                }
            )

        account_model = self.env["account.account"]
        income_account = account_model.search(
            [
                ("account_type", "=", "income"),
                ("company_ids", "in", company.id),
            ],
            limit=1,
        )
        if not income_account:
            income_account = account_model.create(
                {
                    "name": "Warranty Test Revenue",
                    "code": "WRT001",
                    "account_type": "income",
                    "company_ids": [Command.set([company.id])],
                }
            )
        receivable_account = account_model.search(
            [
                ("account_type", "=", "asset_receivable"),
                ("company_ids", "in", company.id),
            ],
            limit=1,
        )
        if not receivable_account:
            receivable_account = account_model.create(
                {
                    "name": "Warranty Test Receivable",
                    "code": "WRT002",
                    "account_type": "asset_receivable",
                    "reconcile": True,
                    "company_ids": [Command.set([company.id])],
                }
            )
        sale_line.product_id.property_account_income_id = income_account
        self.partner.with_company(company).property_account_receivable_id = (
            receivable_account
        )

        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "journal_id": journal.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": sale_line.name,
                            "product_id": sale_line.product_id.id,
                            "account_id": income_account.id,
                            "quantity": 1.0,
                            "price_unit": sale_line.price_unit,
                            "sale_line_ids": [Command.set([sale_line.id])],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

    def _create_claim(self, warranty, **values):
        """Create a claim linked to a warranty for focused workflow tests."""
        claim_values = {
            "warranty_id": warranty.id,
            "problem": "Device does not start.",
        }
        claim_values.update(values)
        return self.env["techlap.warranty.claim"].create(claim_values)

    def _create_role_user(self, group_xml_id, extra_group_xml_ids=None):
        """Create a user with its requested role and required core access."""
        name = group_xml_id.rsplit(".", 1)[-1]
        group_ids = [self.env.ref(group_xml_id).id]
        group_ids.extend(
            self.env.ref(xml_id).id for xml_id in extra_group_xml_ids or []
        )
        return self.env["res.users"].create(
            {
                "name": name,
                "login": name,
                "group_ids": [Command.set(group_ids)],
            }
        )

    def test_end_date_includes_the_last_covered_day(self):
        """Six months from December 1 includes May 31 as the final day."""
        warranty = self._create_warranty()

        self.assertEqual(warranty.end_date, fields.Date.to_date("2027-05-31"))
        self.assertTrue(warranty.reference.startswith("WAR/"))

    def test_duration_must_be_positive(self):
        """Reject explicit zero duration instead of silently substituting a value."""
        with self.assertRaises(ValidationError):
            self._create_warranty(warranty_months=0)

    def test_duration_is_copied_from_product_and_stays_unchanged(self):
        """Store a copy so later product edits cannot alter existing warranties."""
        warranty = self._create_warranty()
        original_end_date = warranty.end_date

        self.product_template.write({"warranty_months": 12})

        self.assertEqual(warranty.warranty_months, 6)
        self.assertEqual(warranty.end_date, original_end_date)

    def test_delivery_uses_the_entered_duration_and_snapshots_product_terms(self):
        """Copy the entered duration and terms without following later product edits."""
        self.product_template.write(
            {
                "warranty_months": 9,
                "warranty_terms": "Terms saved at delivery.",
            }
        )
        picking, _sale_line = self._create_sale_delivery()
        warranty = self.env["techlap.warranty"].search(
            [("picking_id", "=", picking.id)]
        )

        self.assertEqual(warranty.warranty_months, 9)
        self.assertEqual(warranty.warranty_terms, "Terms saved at delivery.")
        self.product_template.write(
            {
                "warranty_months": 18,
                "warranty_terms": "Changed after delivery.",
            }
        )
        self.assertEqual(warranty.warranty_months, 9)
        self.assertEqual(warranty.warranty_terms, "Terms saved at delivery.")

    def test_missing_product_duration_does_not_fall_back_to_six(self):
        """Do not invent a six-month duration when the product has none."""
        product_template = self.env["product.template"].create(
            {"name": "Product Without Warranty Duration"}
        )

        with self.assertRaises(ValidationError):
            self._create_warranty(
                product_id=product_template.product_variant_id.id,
            )

    def test_serial_number_must_match_product(self):
        """Reject a serial number linked to a different product."""
        other_template = self.env["product.template"].create(
            {"name": "Different Product"}
        )
        lot = self.env["stock.lot"].create(
            {
                "name": "SERIAL-OTHER",
                "product_id": other_template.product_variant_id.id,
            }
        )

        with self.assertRaises(ValidationError):
            self._create_warranty(lot_id=lot.id)

    def test_expiry_runs_after_end_date_and_keeps_void_warranties(self):
        """Keep the end date covered and never change Void warranties."""
        today = fields.Date.to_date("2027-05-31")
        past_warranty = self._create_warranty(
            start_date=fields.Date.to_date("2026-11-01"),
            warranty_months=6,
        )
        covered_today = self._create_warranty(
            start_date=fields.Date.to_date("2026-12-01"),
            warranty_months=6,
        )
        void_warranty = self._create_warranty(
            start_date=fields.Date.to_date("2026-11-01"),
            warranty_months=6,
            status="void",
            void_reason="Voided for expiry test.",
        )

        with patch("odoo.fields.Date.context_today", return_value=today):
            self.env["techlap.warranty"]._cron_expire_warranties()

        self.assertEqual(past_warranty.status, "expired")
        self.assertEqual(covered_today.status, "active")
        self.assertEqual(void_warranty.status, "void")
        self.assertEqual(covered_today.end_date, today)

    def test_partial_and_backorder_deliveries_create_distinct_warranties(self):
        """Create separate warranties for an actual partial delivery and backorder."""
        first_picking, sale_line = self._create_sale_delivery(
            ordered=5.0,
            delivered=2.0,
            create_backorder=True,
        )
        first_warranty = self.env["techlap.warranty"].search(
            [("picking_id", "=", first_picking.id)]
        )
        self.assertEqual(len(first_warranty), 1)
        self.assertEqual(first_warranty.quantity, 2.0)
        self.assertEqual(first_warranty.warranty_months, 6)
        self.assertEqual(
            first_warranty.start_date,
            first_picking._get_warranty_start_date(first_picking.date_done),
        )
        self.assertEqual(
            first_warranty.warranty_terms,
            self.product_template.warranty_terms,
        )

        first_picking._action_done()
        self.assertEqual(
            self.env["techlap.warranty"].search_count(
                [("picking_id", "=", first_picking.id)]
            ),
            1,
        )

        backorder_picking = first_picking.backorder_ids
        self.assertEqual(len(backorder_picking), 1)
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_location, 3.0
        )
        backorder_picking.action_assign()
        backorder_picking.move_ids.quantity = 3.0
        backorder_picking.move_ids.picked = True
        backorder_picking.with_context(cancel_backorder=True)._action_done()
        backorder_warranty = self.env["techlap.warranty"].search(
            [("picking_id", "=", backorder_picking.id)]
        )

        self.assertEqual(len(backorder_warranty), 1)
        self.assertEqual(backorder_warranty.quantity, 3.0)
        self.assertEqual(backorder_warranty.sale_order_id, sale_line.order_id)
        self.assertEqual(backorder_warranty.sale_order_line_id, sale_line)

    def test_serial_delivery_creates_one_warranty_per_serial(self):
        """Create separate warranty records for every delivered serial number."""
        serial_template = self.env["product.template"].create(
            {
                "name": "Serial Warranty Product",
                "is_storable": True,
                "tracking": "serial",
                "has_warranty": True,
                "warranty_months": 12,
            }
        )
        serial_product = serial_template.product_variant_id
        lots = self.env["stock.lot"].create(
            [
                {"name": "SERIAL-1", "product_id": serial_product.id},
                {"name": "SERIAL-2", "product_id": serial_product.id},
            ]
        )

        picking, _sale_line = self._create_sale_delivery(
            product=serial_product,
            ordered=2.0,
            delivered=2.0,
            lots=lots,
        )
        warranties = self.env["techlap.warranty"].search(
            [("picking_id", "=", picking.id)]
        )

        self.assertEqual(len(warranties), 2)
        self.assertEqual(set(warranties.mapped("lot_id").ids), set(lots.ids))
        self.assertEqual(set(warranties.mapped("quantity")), {1.0})
        picking._action_done()
        self.assertEqual(
            self.env["techlap.warranty"].search_count(
                [("picking_id", "=", picking.id)]
            ),
            2,
        )

    def test_serial_return_matches_the_original_serial_warranty(self):
        """Resolve a return by its source move and exact serial number."""
        serial_template = self.env["product.template"].create(
            {
                "name": "Returned Serial Product",
                "is_storable": True,
                "tracking": "serial",
                "has_warranty": True,
                "warranty_months": 6,
            }
        )
        serial_product = serial_template.product_variant_id
        lot = self.env["stock.lot"].create(
            {"name": "SERIAL-RETURN", "product_id": serial_product.id}
        )
        delivery, _sale_line = self._create_sale_delivery(
            product=serial_product,
            ordered=1.0,
            delivered=1.0,
            lots=lot,
        )
        warranty = self.env["techlap.warranty"].search(
            [("lot_id", "=", lot.id)]
        )
        return_picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_in").id,
                "location_id": self.customer_location.id,
                "location_dest_id": self.stock_location.id,
                "partner_id": self.partner.id,
            }
        )
        return_move = self.env["stock.move"].create(
            {
                "description_picking": serial_product.display_name,
                "product_id": serial_product.id,
                "product_uom_qty": 1.0,
                "product_uom": serial_product.uom_id.id,
                "location_id": self.customer_location.id,
                "location_dest_id": self.stock_location.id,
                "picking_id": return_picking.id,
                "origin_returned_move_id": delivery.move_ids.id,
            }
        )
        return_picking.action_confirm()
        return_picking.action_assign()
        return_move.move_line_ids.lot_id = lot
        return_move.quantity = 1.0
        return_move.picked = True

        matched_warranty = return_picking._get_warranty_for_return(
            return_move, lot
        )

        self.assertEqual(matched_warranty, warranty)
        return_picking.with_context(cancel_backorder=True)._action_done()
        self.assertEqual(warranty.returned_quantity, 1.0)
        self.assertEqual(len(warranty.return_ids), 1)
        self.assertEqual(warranty.return_ids.return_move_line_id.lot_id, lot)

    def test_delivery_start_date_uses_douala_timezone(self):
        """Convert late UTC deliveries to the next local calendar day."""
        delivery_datetime = fields.Datetime.to_datetime("2026-12-01 23:30:00")

        start_date = self.env["stock.picking"]._get_warranty_start_date(
            delivery_datetime
        )

        self.assertEqual(start_date, fields.Date.to_date("2026-12-02"))

    def test_multiple_invoices_preserve_the_primary_invoice(self):
        """Retain the first invoice and store later invoices without overwriting it."""
        journal = self.env["account.journal"].search(
            [
                ("type", "=", "sale"),
                ("company_id", "=", self.env.company.id),
            ],
            limit=1,
        )
        if not journal:
            journal = self.env["account.journal"].create(
                {
                    "name": "Warranty Test Sales",
                    "code": "WTS",
                    "type": "sale",
                    "company_id": self.env.company.id,
                }
            )
        invoice_model = self.env["account.move"]
        invoices = invoice_model.create(
            [
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner.id,
                    "journal_id": journal.id,
                },
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner.id,
                    "journal_id": journal.id,
                },
            ]
        )
        warranty = self._create_warranty()

        warranty._add_invoice(invoices[0])
        warranty._add_invoice(invoices[1])

        self.assertEqual(warranty.invoice_id, invoices[0])
        self.assertEqual(warranty.invoice_ids, invoices[1])

    def test_posted_invoices_before_and_after_delivery_are_linked(self):
        """Link posted invoices from both delivery-time and invoice-posting hooks."""
        sale_line = self._create_sale_line()
        invoice_before_delivery = self._create_posted_invoice(sale_line)
        picking, _sale_line = self._create_sale_delivery(sale_line=sale_line)
        warranty = self.env["techlap.warranty"].search(
            [("picking_id", "=", picking.id)]
        )
        self.assertEqual(warranty.invoice_id, invoice_before_delivery)

        invoice_after_delivery = self._create_posted_invoice(sale_line)
        warranty.invalidate_recordset(["invoice_id", "invoice_ids"])

        self.assertEqual(warranty.invoice_id, invoice_before_delivery)
        self.assertIn(invoice_after_delivery, warranty.invoice_ids)

    def test_certificate_report_contains_formatted_warranty_details(self):
        """Render formatted certificate HTML and a single-page A4 PDF."""
        warranty = self._create_warranty(
            company_id=self.env.company.id,
            warranty_terms=self.product_template.warranty_terms,
        )
        report = self.env.ref(
            "techlap_warranty.action_report_warranty_certificate"
        )
        rendered, _content_type = report._render_qweb_html(
            report.report_name, warranty.ids
        )
        if isinstance(rendered, bytes):
            rendered = rendered.decode()

        self.assertIn("Warranty Certificate", rendered)
        self.assertIn(self.env.company.name, rendered)
        self.assertIn("Warranty Customer", rendered)
        self.assertIn("01/12/2026", rendered)
        self.assertIn("31/05/2027", rendered)
        self.assertIn("Keep the serial number available.", rendered)
        self.assertEqual(report.paperformat_id.format, "A4")

    def test_claim_approval_requires_active_covered_warranty_and_reason(self):
        """Check dates and status as well as a required approval reason."""
        warranty = self._create_warranty()
        claim = self._create_claim(
            warranty,
            date_received=fields.Date.to_date("2027-05-31"),
            outcome="repair",
        )
        with self.assertRaises(UserError):
            claim.action_approve()

        claim.decision_reason = "Inspection confirms a covered issue."
        claim.action_approve()
        self.assertEqual(claim.decision, "approved")
        self.assertEqual(claim.status, "approved")

    def test_claim_approval_rejects_out_of_coverage_dates_and_inactive_status(self):
        """Do not approve claims outside the dates or on expired and Void records."""
        outside_dates = self._create_claim(
            self._create_warranty(),
            date_received=fields.Date.to_date("2027-06-01"),
            decision_reason="Checked",
            outcome="repair",
        )
        with self.assertRaises(UserError):
            outside_dates.action_approve()

        for status in ("expired", "void"):
            warranty_values = {"status": status}
            if status == "void":
                warranty_values["void_reason"] = "Voided for claim test."
            warranty = self._create_warranty(**warranty_values)
            claim = self._create_claim(
                warranty,
                decision_reason="Checked",
                outcome="repair",
            )
            with self.assertRaises(UserError):
                claim.action_approve()

    def test_claim_rejection_requires_a_reason(self):
        """Require a recorded explanation for rejected claims."""
        claim = self._create_claim(self._create_warranty())

        with self.assertRaises(UserError):
            claim.action_reject()

        claim.decision_reason = "The reported damage is not covered."
        claim.action_reject()
        self.assertEqual(claim.decision, "rejected")

    def test_partial_return_updates_only_its_warranty_and_keeps_history(self):
        """Record a partial customer return once against its source delivery."""
        delivery, _sale_line = self._create_sale_delivery(
            ordered=4.0,
            delivered=4.0,
        )
        source_move = delivery.move_ids
        warranty = self.env["techlap.warranty"].search(
            [("source_move_id", "=", source_move.id)]
        )
        return_picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_in").id,
                "location_id": self.customer_location.id,
                "location_dest_id": self.stock_location.id,
                "partner_id": self.partner.id,
            }
        )
        return_move = self.env["stock.move"].create(
            {
                "description_picking": self.product.display_name,
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "product_uom": self.product.uom_id.id,
                "location_id": self.customer_location.id,
                "location_dest_id": self.stock_location.id,
                "picking_id": return_picking.id,
                "origin_returned_move_id": source_move.id,
            }
        )
        return_picking.action_confirm()
        return_move.quantity = 1.0
        return_move.picked = True
        stock_user = self._create_role_user("stock.group_stock_user")
        return_picking.with_user(stock_user)._action_done()

        self.assertEqual(warranty.returned_quantity, 1.0)
        self.assertEqual(len(warranty.return_ids), 1)

        claim = self._create_claim(
            warranty,
            date_received=fields.Date.to_date("2027-01-01"),
            quantity=4.0,
            decision_reason="Checked after the return.",
            outcome="repair",
        )
        with self.assertRaises(UserError):
            claim.action_approve()

        return_picking._action_done()
        self.assertEqual(warranty.returned_quantity, 1.0)
        self.assertEqual(len(warranty.return_ids), 1)

    def test_vendor_receipts_and_internal_transfers_do_not_create_warranties(self):
        """Ignore stock movements that are not customer sales deliveries."""
        supplier_location = self.env.ref("stock.stock_location_suppliers")
        incoming_picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_in").id,
                "location_id": supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "partner_id": self.partner.id,
            }
        )
        incoming_move = self.env["stock.move"].create(
            {
                "description_picking": self.product.display_name,
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "product_uom": self.product.uom_id.id,
                "location_id": supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "picking_id": incoming_picking.id,
            }
        )
        incoming_picking.action_confirm()
        incoming_move.quantity = 1.0
        incoming_move.picked = True
        incoming_picking.with_context(cancel_backorder=True)._action_done()

        internal_location = self.env["stock.location"].create(
            {
                "name": "Warranty Test Internal",
                "usage": "internal",
                "location_id": self.stock_location.id,
                "company_id": self.env.company.id,
            }
        )
        internal_picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_internal").id,
                "location_id": self.stock_location.id,
                "location_dest_id": internal_location.id,
            }
        )
        internal_move = self.env["stock.move"].create(
            {
                "description_picking": self.product.display_name,
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "product_uom": self.product.uom_id.id,
                "location_id": self.stock_location.id,
                "location_dest_id": internal_location.id,
                "picking_id": internal_picking.id,
            }
        )
        internal_picking.action_confirm()
        internal_picking.action_assign()
        internal_move.quantity = 1.0
        internal_move.picked = True
        internal_picking.with_context(cancel_backorder=True)._action_done()

        self.assertFalse(
            self.env["techlap.warranty"].search(
                [("product_id", "=", self.product.id)]
            )
        )

    def test_replacement_delivery_does_not_create_a_new_warranty(self):
        """Keep a replacement attached to the approved claim and original warranty."""
        original_delivery, _sale_line = self._create_sale_delivery()
        warranty = self.env["techlap.warranty"].search(
            [("picking_id", "=", original_delivery.id)]
        )
        original_end_date = warranty.end_date
        claim = self._create_claim(
            warranty,
            decision_reason="Replacement approved after inspection.",
            outcome="replacement",
        )
        claim.action_approve()

        replacement_delivery, _sale_line = self._create_sale_delivery(
            replacement_claim=claim
        )

        self.assertEqual(
            self.env["techlap.warranty"].search_count(
                [("product_id", "=", self.product.id)]
            ),
            1,
        )
        self.assertEqual(warranty.end_date, original_end_date)
        self.assertEqual(len(claim.replacement_move_ids), 1)
        self.assertEqual(claim.replacement_move_ids.picking_id, replacement_delivery)

    def test_sales_can_view_warranties_and_open_claims_but_not_edit_warranties(self):
        """Keep sales access read-only for warranties and create-only for claims."""
        warranty = self._create_warranty()
        sales_user = self._create_role_user(
            "techlap_warranty.group_warranty_sales",
            extra_group_xml_ids=["product.group_product_manager"],
        )
        warranty_model = self.env["techlap.warranty"].with_user(sales_user)
        claim_model = self.env["techlap.warranty.claim"].with_user(sales_user)

        self.assertEqual(warranty_model.search_count([]), 1)
        with self.assertRaises(AccessError):
            warranty_model.create(
                {
                    "partner_id": self.partner.id,
                    "product_id": self.product.id,
                    "start_date": fields.Date.to_date("2026-12-01"),
                    "warranty_months": 6,
                }
            )
        with self.assertRaises(AccessError):
            self.product_template.with_user(sales_user).write(
                {"warranty_months": 12}
            )
        with self.assertRaises(AccessError):
            self.env["product.template"].with_user(sales_user).create(
                {
                    "name": "Unauthorized Warranty Product",
                    "has_warranty": True,
                    "warranty_months": 6,
                }
            )
        ordinary_product = self.env["product.template"].with_user(
            sales_user
        ).create(
            {
                "name": "Product Without Warranty Settings",
                "has_warranty": False,
                "warranty_months": 0,
                "warranty_terms": False,
            }
        )
        self.assertFalse(ordinary_product.has_warranty)

        claim = claim_model.create(
            {"warranty_id": warranty.id, "problem": "No display."}
        )
        with self.assertRaises(AccessError):
            claim.write({"problem": "Changed by sales."})

    def test_technician_can_review_normal_claims_but_not_exceptions_or_refunds(self):
        """Allow normal technician decisions while protecting manager exceptions."""
        warranty = self._create_warranty()
        technician = self._create_role_user(
            "techlap_warranty.group_warranty_technician"
        )
        with self.assertRaises(AccessError):
            self.product_template.with_user(technician).write(
                {"warranty_months": 12}
            )
        with self.assertRaises(AccessError):
            warranty.with_user(technician).write({"status": "void"})

        claim = self.env["techlap.warranty.claim"].with_user(technician).create(
            {"warranty_id": warranty.id, "problem": "No display."}
        )
        claim.write(
            {
                "decision_reason": "Inspection confirms a covered issue.",
                "outcome": "repair",
            }
        )
        claim.action_approve()
        self.assertEqual(claim.decision, "approved")

        expired_warranty = self._create_warranty(status="expired")
        exception_claim = self.env["techlap.warranty.claim"].with_user(
            technician
        ).create(
            {"warranty_id": expired_warranty.id, "problem": "No display."}
        )
        with self.assertRaises(AccessError):
            exception_claim.action_approve_exception()

        refund_claim = self.env["techlap.warranty.claim"].with_user(
            technician
        ).create(
            {"warranty_id": warranty.id, "problem": "Refund requested."}
        )
        with self.assertRaises(AccessError):
            refund_claim.write({"outcome": "refund"})

    def test_manager_can_void_with_reason_and_approve_inactive_exception(self):
        """Require manager-only reasons when voiding or approving an exception."""
        manager = self._create_role_user(
            "techlap_warranty.group_warranty_manager",
            extra_group_xml_ids=["product.group_product_manager"],
        )
        self.product_template.with_user(manager).write({"warranty_months": 12})
        manual_warranty = self.env["techlap.warranty"].with_user(manager).create(
            {
                "partner_id": self.partner.id,
                "product_id": self.product.id,
                "start_date": fields.Date.to_date("2026-12-01"),
                "warranty_months": 12,
            }
        )
        manual_warranty.write({"warranty_terms": "Manager-entered terms."})
        self.assertEqual(manual_warranty.warranty_months, 12)

        warranty = self._create_warranty()
        manager_warranty = warranty.with_user(manager)
        with self.assertRaises(ValidationError):
            manager_warranty.write({"status": "void"})
        manager_warranty.write(
            {"status": "void", "void_reason": "Confirmed outside normal handling."}
        )

        for status in ("expired", "void"):
            warranty_values = {"status": status}
            if status == "void":
                warranty_values["void_reason"] = "Documented before this test."
            inactive_warranty = self._create_warranty(**warranty_values)
            exception_claim = self.env["techlap.warranty.claim"].with_user(
                manager
            ).create(
                {
                    "warranty_id": inactive_warranty.id,
                    "problem": "No display.",
                    "date_received": fields.Date.to_date("2027-05-01"),
                    "decision_reason": "Inspection supports an exception.",
                    "manager_exception_reason": (
                        "Approved as a documented exception."
                    ),
                    "outcome": "repair",
                }
            )
            exception_claim.action_approve_exception()
            self.assertEqual(exception_claim.decision, "approved")

        refund_claim = self.env["techlap.warranty.claim"].with_user(manager).create(
            {
                "warranty_id": manual_warranty.id,
                "problem": "Refund requested.",
                "date_received": fields.Date.to_date("2027-05-01"),
                "decision_reason": "Manager approved a refund.",
                "outcome": "refund",
            }
        )
        refund_claim.action_approve()
        refund_claim.action_close()
        self.assertEqual(refund_claim.status, "closed")

    def test_warranties_and_claims_cannot_be_deleted(self):
        """Block deletion even when a caller has superuser access."""
        warranty = self._create_warranty()
        claim = self._create_claim(warranty)

        with self.assertRaises(AccessError):
            warranty.unlink()
        with self.assertRaises(AccessError):
            claim.unlink()

    def test_stock_user_can_create_only_a_delivery_backed_warranty(self):
        """Keep automatic delivery creation available without manual stock edits."""
        stock_user = self._create_role_user("stock.group_stock_user")
        picking, _sale_line = self._create_sale_delivery(validation_user=stock_user)
        warranties = self.env["techlap.warranty"].search(
            [("picking_id", "=", picking.id)]
        )

        self.assertEqual(len(warranties), 1)
        with self.assertRaises(AccessError):
            self.env["techlap.warranty"].with_user(stock_user).create(
                {
                    "partner_id": self.partner.id,
                    "product_id": self.product.id,
                    "start_date": fields.Date.to_date("2026-12-01"),
                    "warranty_months": 6,
                }
            )
        with self.assertRaises(AccessError):
            warranties.with_user(stock_user).write({"status": "void"})
