from odoo import api, models, _
from odoo.exceptions import AccessError


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    def _check_rnd_experiment_attachment_access(self):
        """Enforce the global SnM download policy for Experiment attachments.

        The policy is evaluated against env.user (the logged-in user), even
        when the attachment record itself was obtained with sudo().
        """

        if not self:
            return True

        user = self.env.user
        attachments = self.sudo()

        # Find attachments linked through the Experiment Many2many field.
        experiments = self.env[
            'rsd.quality.application.experiment'
        ].sudo().search([
            ('attachment_ids', 'in', attachments.ids),
        ])

        # Also cover attachments directly linked through res_model/res_id.
        linked_experiment_ids = attachments.filtered(
            lambda attachment: (
                attachment.res_model == 'rsd.quality.application.experiment'
                and attachment.res_id
            )
        ).mapped('res_id')

        if linked_experiment_ids:
            experiments |= self.env[
                'rsd.quality.application.experiment'
            ].sudo().browse(linked_experiment_ids).exists()

        if not experiments:
            return True

        # Public and portal users must never obtain Experiment attachments.
        if not user._is_internal():
            raise AccessError(_(
                'Public and portal users cannot access R&D Experiment attachments.'
            ))

        # System Administrators retain unrestricted access.
        if user.has_group('base.group_system'):
            return True

        # This global download policy applies specifically to SnM.
        # Other internal roles retain their existing attachment permissions.
        if not user.has_group('rnd_workflow.group_rnd_sm'):
            return True

        settings = self.env[
            'rsd.quality.experiment.access.settings'
        ].sudo().search([], limit=1)

        if not settings or not settings.user_can_download(user):
            raise AccessError(_(
                'You are not authorized to download Application Experiment attachments. '
                'Please contact the R&D administrator.'
            ))

        # SnM may download only after submission or approval. A returned
        # Experiment is blocked until it is resubmitted.
        if any(
            experiment.state not in ('submitted', 'approved')
            for experiment in experiments
        ):
            raise AccessError(_(
                'SnM can access Experiment attachments only after submission. '
                'Attachments are unavailable while an Experiment is returned for rework.'
            ))

        return True

    @api.model
    def check(self, mode, values=None):
        # Preserve all standard Odoo attachment security checks first.
        result = super().check(mode, values=values)

        # Do not skip the policy merely because a caller sudo()'d the
        # attachment record. env.user still identifies the requesting user.
        if mode == 'read':
            self._check_rnd_experiment_attachment_access()

        return result
