from odoo import api, fields, models, _
from odoo.exceptions import UserError


class RSDExperimentAccessSettings(models.Model):
    _name = 'rsd.quality.experiment.access.settings'
    _description = 'R&D Experiment Access Settings'

    # A unique constant key enforces one settings row without assuming that
    # PostgreSQL will assign the record database ID 1.
    singleton_key = fields.Boolean(
        string='Singleton Key',
        default=True,
        required=True,
        readonly=True,
        copy=False,
    )

    _sql_constraints = [
        (
            'experiment_access_settings_singleton_key_unique',
            'UNIQUE(singleton_key)',
            'Only one global Experiment Access Settings record is allowed.',
        ),
    ]

    name = fields.Char(
        string='Settings',
        default='Global Experiment Access',
        required=True,
        readonly=True,
    )

    download_user_ids = fields.Many2many(
        comodel_name='res.users',
        relation='rsd_quality_experiment_download_user_rel',
        column1='settings_id',
        column2='user_id',
        string='Users Allowed to Download Experiment Attachments',
        domain=[('share', '=', False), ('active', '=', True)],
        help=(
            'Only the selected internal users can download files linked to '
            'R&D Application Experiments. This permission applies globally.'
        ),
    )

    @api.model_create_multi
    def create(self, vals_list):
        if self.sudo().search_count([]):
            raise UserError(_(
                'Only one global Experiment Access Settings record is allowed.'
            ))

        for vals in vals_list:
            vals['singleton_key'] = True

        # The SQL unique constraint also protects against concurrent creates.
        return super().create(vals_list)

    def write(self, vals):
        if 'singleton_key' in vals and vals['singleton_key'] is not True:
            raise UserError(_('The singleton key cannot be changed.'))
        vals.pop('singleton_key', None)
        return super().write(vals)

    def user_can_download(self, user):
        self.ensure_one()
        return (
            user.has_group('base.group_system')
            or user.id in self.download_user_ids.ids
        )
