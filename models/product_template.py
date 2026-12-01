from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class ProductTemplate(models.Model):
    """Add warranty settings to product templates."""

    _inherit = "product.template"

    has_warranty = fields.Boolean(string="Has Warranty")
    warranty_months = fields.Integer(string="Duration (Months)")
    warranty_terms = fields.Text(string="Warranty Terms")

    @api.constrains("has_warranty", "warranty_months")
    def _check_warranty_months(self):
        """Require a positive duration when the product has a warranty."""
        for product in self:
            if product.has_warranty and product.warranty_months <= 0:
                # Enforce the business rule on every ORM save, not only in the form.
                raise ValidationError(
                    _("Warranty duration must be greater than 0 months.")
                )

    @api.model_create_multi
    def create(self, vals_list):
        """Allow only managers to configure warranty fields on new products."""
        if not self._is_warranty_manager() and any(
            vals.get("has_warranty")
            or vals.get("warranty_months", 0)
            or vals.get("warranty_terms")
            for vals in vals_list
        ):
            raise AccessError(
                _("Only warranty managers can set product warranty rules.")
            )
        return super().create(vals_list)

    def write(self, vals):
        """Protect product warranty rules from edits by non-managers."""
        if (
            {"has_warranty", "warranty_months", "warranty_terms"} & vals.keys()
            and not self._is_warranty_manager()
        ):
            raise AccessError(
                _("Only warranty managers can change product warranty rules.")
            )
        return super().write(vals)

    def _is_warranty_manager(self):
        """Recognize the configured manager role and Odoo's system superuser."""
        return self.env.su or self.env.user.has_group(
            "techlap_warranty.group_warranty_manager"
        )
