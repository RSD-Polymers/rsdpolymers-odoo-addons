
from odoo import api, models, _
from odoo.exceptions import UserError, ValidationError


class QualityUnloadingRequest(models.Model):
    _inherit = "rsd.quality.unloading.request"

    @api.model_create_multi
    def create(self, vals_list):
        # Production RM Issue validation
        for vals in vals_list:
            production_id = vals.get("production_id")
            if production_id:
                production = self.env["mrp.production"].browse(
                    production_id
                ).exists()

                if (
                    production
                    and production.rm_issue_status != "issued"
                    and not production.rm_issue_not_required
                ):
                    raise ValidationError(_(
                        "Unloading Request can be created only after "
                        "RM Issue is issued or marked Not Required."
                    ))

                if production and production.is_packing_order:
                    raise ValidationError(_(
                        "Unloading Requests are not required for Packing Instructions."
                    ))

        # Output Form locking validation
        self._check_output_qc_lock([
            vals.get("production_id")
            for vals in vals_list
            if vals.get("production_id")
        ])

        return super().create(vals_list)

    def _check_output_qc_lock(self, production_ids=None):
        mo_ids = (
            production_ids
            if production_ids is not None
            else self.mapped("production_id").ids
        )

        if not mo_ids:
            return

        forms = self.env["production.output.form"].sudo().search([
            ("production_id", "in", mo_ids),
            ("state", "in", ["submitted", "approved", "produced"]),
        ])

        if forms:
            raise UserError(_(
                "Unloading records are locked by the submitted, "
                "approved or produced Output Form."
            ))

    def write(self, vals):
        self._check_output_qc_lock()

        if "production_id" in vals and vals["production_id"]:
            production = self.env["mrp.production"].browse(
                vals["production_id"]
            ).exists()

            if (
                    production
                    and production.rm_issue_status != "issued"
                    and not production.rm_issue_not_required
            ):
                raise ValidationError(_(
                    "Unloading Request can be reassigned only when "
                    "RM Issue is issued or marked Not Required."
                ))

            if production and production.is_packing_order:
                raise ValidationError(_(
                    "Unloading Requests are not required for Packing Instructions."
                ))

            self._check_output_qc_lock([production.id] if production else [])

        return super().write(vals)

    def unlink(self):
        self._check_output_qc_lock()
        return super().unlink()


class RSDQualityStageTest(models.Model):
    _inherit = "rsd.quality.stage.test"

    def _check_output_qc_lock(self, production_ids=None):
        mo_ids = (
            production_ids
            if production_ids is not None
            else self.mapped("production_id").ids
        )

        if not mo_ids:
            return

        forms = self.env["production.output.form"].sudo().search([
            ("production_id", "in", mo_ids),
            ("state", "in", ["submitted", "approved", "produced"]),
        ])

        if forms:
            raise UserError(_(
                "Performance Test records are locked by the submitted, "
                "approved or produced Output Form."
            ))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_output_qc_lock([
            vals.get("production_id")
            for vals in vals_list
            if vals.get("production_id")
        ])
        return super().create(vals_list)

    def write(self, vals):
        self._check_output_qc_lock()

        if vals.get("production_id"):
            self._check_output_qc_lock([vals["production_id"]])

        return super().write(vals)

    def unlink(self):
        self._check_output_qc_lock()
        return super().unlink()

class MrpProductionWorkflowExtension(models.Model):
    """Apply Quality-owned dependencies to Production-owned compute methods.

    This extension is loaded by rsd_quality, after its unloading and QC fields
    have been added to mrp.production. Production remains the owner of the
    Output Form and RM Issue workflows.
    """

    _inherit = "mrp.production"

    @api.depends("state", "is_packing_order", "qc_unloading_approved")
    @api.depends_context("uid")
    def _compute_output_form_button_visibility(self):
        return super()._compute_output_form_button_visibility()

    @api.depends(
        "unloading_request_ids.state",
        "rm_issue_status",
        "rm_issue_requirement",
        "rm_issue_not_required",
        "is_packing_order",
        "state",
    )
    @api.depends_context("uid")
    def _compute_unloading_request_controls(self):
        super()._compute_unloading_request_controls()
        for production in self:
            production.show_request_unloading_button = bool(
                production.show_request_unloading_button
                and not production.is_packing_order
                and (
                    production.rm_issue_status == "issued"
                    or production.rm_issue_not_required
                )
            )
