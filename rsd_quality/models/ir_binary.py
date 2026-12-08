from odoo import models


class IrBinary(models.AbstractModel):
    _inherit = 'ir.binary'

    def _get_stream_from(
        self,
        record,
        field_name,
        filename=None,
        filename_field='name',
        mimetype=None,
    ):
        # Check before Odoo creates a binary stream. The custom check evaluates
        # the logged-in user even if the record was fetched with sudo().
        if record and record._name == 'ir.attachment' and record.id:
            record._check_rnd_experiment_attachment_access()

        return super()._get_stream_from(
            record,
            field_name,
            filename=filename,
            filename_field=filename_field,
            mimetype=mimetype,
        )
