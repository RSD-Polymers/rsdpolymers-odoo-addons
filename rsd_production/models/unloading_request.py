from odoo import api, models, _
from odoo.exceptions import ValidationError


class QualityUnloadingRequest(models.Model):
    _inherit = "rsd.quality.unloading.request"

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            production_id = vals.get("production_id")
            if production_id:
                production = self.env["mrp.production"].browse(production_id).exists()
                if production and production.rm_issue_status != "issued" and not production.rm_issue_not_required:
                    raise ValidationError(_("Unloading Request can be created only after RM Issue is issued or marked Not Required."))
                if production and production.is_packing_order:
                    raise ValidationError(_("Unloading Requests are not required for Packing Instructions."))
        return super().create(vals_list)
