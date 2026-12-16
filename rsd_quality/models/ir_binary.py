
from odoo import models


class IrBinary(models.AbstractModel):
    _inherit = 'ir.binary'

    def _get_stream_from(
        self,
        record,
        field_name='raw',
        filename=None,
        filename_field='name',
        mimetype=None,
        default_mimetype='application/octet-stream',
    ):
        # Apply R&D experiment attachment security before
        # Odoo creates the binary stream.
        if record and record._name == 'ir.attachment' and record.id:
            record._check_rnd_experiment_attachment_access()

        return super()._get_stream_from(
            record,
            field_name,
            filename=filename,
            filename_field=filename_field,
            mimetype=mimetype,
            default_mimetype=default_mimetype,
        )
