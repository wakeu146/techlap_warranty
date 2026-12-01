from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare


class TechlapWarrantyClaim(models.Model):
    """Track a customer's request and its review without creating stock moves."""

    _name = "techlap.warranty.claim"
    _description = "TECH LAP Warranty Claim"
    _rec_name = "reference"
    _order = "date_received desc, id desc"

    reference = fields.Char(
        string="Reference",
        required=True,
        readonly=True,
        copy=False,
        default="New",
        index=True,
    )
    warranty_id = fields.Many2one(
        "techlap.warranty", string="Warranty", required=True, ondelete="restrict"
    )
    partner_id = fields.Many2one(
        related="warranty_id.partner_id", string="Customer", store=True
    )
    company_id = fields.Many2one(
        related="warranty_id.company_id", string="Company", store=True, index=True
    )
    product_id = fields.Many2one(
        related="warranty_id.product_id", string="Product", store=True
    )
    date_received = fields.Date(
        string="Date Received", required=True, default=fields.Date.context_today
    )
    problem = fields.Text(string="Reported Problem", required=True)
    device_condition = fields.Text(string="Device Condition")
    items_received = fields.Text(string="Items Received")
    quantity = fields.Float(string="Claim Quantity", required=True, default=1.0)
    decision = fields.Selection(
        [
            ("pending", "Pending"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
        ],
        required=True,
        default="pending",
        readonly=True,
    )
    decision_reason = fields.Text(string="Decision Reason")
    manager_exception_reason = fields.Text(
        string="Manager Exception Reason",
        groups="techlap_warranty.group_warranty_manager",
    )
    outcome = fields.Selection(
        [
            ("repair", "Repair"),
            ("replacement", "Replacement"),
            ("refund", "Refund"),
            ("paid_repair", "Paid Repair"),
            ("returned_unchanged", "Returned Unchanged"),
        ],
        string="Outcome",
    )
    status = fields.Selection(
        [
            ("open", "Open"),
            ("in_progress", "In Progress"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
            ("closed", "Closed"),
        ],
        required=True,
        default="open",
        readonly=True,
        index=True,
    )
    repair_id = fields.Many2one(
        "repair.order", string="Repair Order", ondelete="restrict"
    )
    replacement_move_ids = fields.One2many(
        "stock.move", "warranty_replacement_claim_id", string="Replacement Deliveries"
    )

    _reference_unique = models.Constraint(
        "UNIQUE(reference)",
        "Claim reference must be unique.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Assign a stable sequence number to each newly received claim."""
        if not self._is_warranty_manager():
            for vals in vals_list:
                if (
                    vals.get("reference") not in (None, False, "New")
                    or vals.get("decision", "pending") != "pending"
                    or vals.get("status", "open") != "open"
                    or vals.get("decision_reason")
                    or vals.get("manager_exception_reason")
                    or vals.get("outcome")
                    or vals.get("repair_id")
                ):
                    raise AccessError(
                        _("Claims must be opened before a technician reviews them.")
                    )
        for vals in vals_list:
            if not vals.get("reference") or vals["reference"] == "New":
                reference = self.env["ir.sequence"].next_by_code(
                    "techlap.warranty.claim"
                )
                if not reference:
                    raise UserError(_("The warranty claim sequence is not configured."))
                vals["reference"] = reference
        return super().create(vals_list)

    def write(self, vals):
        """Restrict role-only fields and keep claim decisions in valid transitions."""
        if not self._is_warranty_manager():
            if "manager_exception_reason" in vals:
                raise AccessError(_("Only managers can record exception reasons."))
            if vals.get("outcome") == "refund":
                raise AccessError(_("Only managers can approve refund outcomes."))
        for claim in self:
            if claim.decision != "pending":
                locked_fields = {
                    "warranty_id",
                    "date_received",
                    "decision",
                    "decision_reason",
                    "manager_exception_reason",
                    "outcome",
                }
                if any(
                    field in vals and vals[field] != claim[field]
                    for field in locked_fields
                ):
                    raise UserError(_("A decided claim's basis and decision are locked."))
            if "decision" in vals and vals["decision"] != claim.decision:
                new_decision = vals["decision"]
                expected_status = {
                    "approved": "approved",
                    "rejected": "rejected",
                }.get(new_decision)
                if (
                    claim.decision != "pending"
                    or claim.status not in ("open", "in_progress")
                    or vals.get("status") != expected_status
                ):
                    raise UserError(_("Use a valid claim decision transition."))
            if "status" in vals and vals["status"] != claim.status:
                new_status = vals["status"]
                valid_transition = (
                    claim.status == "open"
                    and new_status == "in_progress"
                    and claim.decision == "pending"
                ) or (
                    claim.status in ("open", "in_progress")
                    and new_status in ("approved", "rejected")
                    and vals.get("decision") == new_status
                ) or (
                    claim.status in ("approved", "rejected")
                    and new_status == "closed"
                    and claim.decision == claim.status
                )
                if not valid_transition:
                    raise UserError(_("Use a valid claim status transition."))
        return super().write(vals)

    def unlink(self):
        """Keep claims as permanent business records."""
        raise AccessError(_("Warranty claims cannot be deleted."))

    def action_start_review(self):
        """Move an open claim into review without making a decision."""
        self._check_technician_access()
        for claim in self:
            if claim.status != "open":
                raise UserError(_("Only an open claim can enter review."))
        self.write({"status": "in_progress"})

    def action_approve(self):
        """Approve only claims within the warranty's active covered period."""
        self._check_technician_access()
        for claim in self:
            if claim.status not in ("open", "in_progress"):
                raise UserError(_("Only an open claim can be approved."))
            claim._check_can_be_approved()
        self.write({"decision": "approved", "status": "approved"})

    def action_approve_exception(self):
        """Let managers override status only with a recorded exception reason."""
        self._check_manager_access()
        for claim in self:
            if claim.status not in ("open", "in_progress"):
                raise UserError(_("Only an open claim can be approved."))
            claim._check_can_be_approved(allow_inactive=True)
            if (
                not claim.manager_exception_reason
                or not claim.manager_exception_reason.strip()
            ):
                raise UserError(
                    _("Enter a manager exception reason before approving this claim.")
                )
        self.write({"decision": "approved", "status": "approved"})

    def action_reject(self):
        """Reject a claim only after recording the reason for the decision."""
        self._check_technician_access()
        for claim in self:
            if claim.status not in ("open", "in_progress"):
                raise UserError(_("Only an open claim can be rejected."))
            if not claim.decision_reason or not claim.decision_reason.strip():
                raise UserError(_("Enter a reason before rejecting a claim."))
        self.write({"decision": "rejected", "status": "rejected"})

    def action_close(self):
        """Close a decided claim while retaining its decision and history."""
        self._check_technician_access()
        for claim in self:
            if claim.decision == "pending":
                raise UserError(
                    _("A claim must be approved or rejected before closing.")
                )
        self.write({"status": "closed"})

    def _check_can_be_approved(self, allow_inactive=False):
        """Check coverage dates, status, and unreturned quantity before approval."""
        self.ensure_one()
        warranty = self.warranty_id
        if not self.decision_reason or not self.decision_reason.strip():
            raise UserError(_("Enter a reason before approving a claim."))
        if not self.outcome:
            raise UserError(_("Choose an outcome before approving a claim."))
        if self.outcome == "refund" and not self._is_warranty_manager():
            raise UserError(_("Only warranty managers can approve refund outcomes."))
        if warranty.status != "active" and not allow_inactive:
            raise UserError(_("Claims on expired or void warranties cannot be approved."))
        if not warranty.start_date <= self.date_received <= warranty.end_date:
            raise UserError(
                _("The claim was received outside the warranty coverage dates.")
            )
        available_quantity = warranty.quantity - warranty.returned_quantity
        if float_compare(
            self.quantity,
            available_quantity,
            precision_rounding=warranty.product_uom_id.rounding,
        ) > 0:
            raise UserError(
                _("The claim quantity exceeds the warranty quantity not returned.")
            )

    def _check_technician_access(self):
        """Require the technician role for inspections and claim decisions."""
        if not (
            self.env.su
            or self.env.user.has_group("techlap_warranty.group_warranty_technician")
        ):
            raise AccessError(_("Only warranty technicians can review claims."))

    def _check_manager_access(self):
        """Require the manager role for exception decisions."""
        if not (
            self.env.su
            or self.env.user.has_group("techlap_warranty.group_warranty_manager")
        ):
            raise AccessError(_("Only warranty managers can approve exceptions."))

    def _is_warranty_manager(self):
        """Recognize the manager role and Odoo's system superuser."""
        return self.env.su or self.env.user.has_group(
            "techlap_warranty.group_warranty_manager"
        )

    @api.constrains(
        "decision",
        "decision_reason",
        "outcome",
        "status",
        "warranty_id",
        "date_received",
        "quantity",
    )
    def _check_decision_rules(self):
        """Enforce decision rules even when records are changed outside the form."""
        for claim in self:
            if claim.quantity <= 0:
                raise ValidationError(_("Claim quantity must be greater than zero."))
            if claim.decision in ("approved", "rejected") and (
                not claim.decision_reason or not claim.decision_reason.strip()
            ):
                raise ValidationError(
                    _("A reason is required to approve or reject a claim.")
                )
            if claim.decision == "approved":
                if not claim.outcome:
                    raise ValidationError(_("An approved claim must have an outcome."))
                if claim.warranty_id.status != "active":
                    if not claim._is_warranty_manager():
                        raise ValidationError(
                            _("Only managers can approve an expired or void warranty.")
                        )
                    if (
                        not claim.manager_exception_reason
                        or not claim.manager_exception_reason.strip()
                    ):
                        raise ValidationError(
                            _("A reason is required for a manager approval exception.")
                        )
                    claim._check_can_be_approved(allow_inactive=True)
                else:
                    claim._check_can_be_approved()
                if (
                    claim.outcome == "refund"
                    and not claim._is_warranty_manager()
                ):
                    raise ValidationError(
                        _("Only managers can approve a refund outcome.")
                    )
            if claim.status == "approved" and claim.decision != "approved":
                raise ValidationError(
                    _("An approved claim must have an approved decision.")
                )
            if claim.status == "rejected" and claim.decision != "rejected":
                raise ValidationError(_("A rejected claim must have a rejected decision."))
            if claim.decision == "approved" and claim.status not in (
                "approved",
                "closed",
            ):
                raise ValidationError(
                    _("An approved decision must have an approved or closed status.")
                )
            if claim.decision == "rejected" and claim.status not in (
                "rejected",
                "closed",
            ):
                raise ValidationError(
                    _("A rejected decision must have a rejected or closed status.")
                )
            if claim.status == "closed" and claim.decision == "pending":
                raise ValidationError(
                    _("A pending claim cannot be closed before a decision.")
                )
