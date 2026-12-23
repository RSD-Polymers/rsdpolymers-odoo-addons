from odoo import fields, models, _
from odoo.exceptions import AccessError, UserError


class SalesForecastReopenWizard(models.TransientModel):
    _name = 'rsd.sales.forecast.reopen.wizard'
    _description = 'Reopen Approved Sales Forecast'

    forecast_id = fields.Many2one('rsd.sales.forecast', required=True, readonly=True)
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only an Administrator can reopen an approved forecast.'))
        if self.forecast_id.state != 'approved':
            raise UserError(_('Only an approved forecast can be reopened.'))
        self.forecast_id.action_reopen(reason=self.reason)
        return {'type': 'ir.actions.act_window_close'}
