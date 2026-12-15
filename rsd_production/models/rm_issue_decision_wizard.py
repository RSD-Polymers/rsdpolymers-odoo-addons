# -*- coding: utf-8 -*-
from odoo import fields, models, _
from odoo.exceptions import UserError, AccessError


class MrpProductionRmIssueDecisionWizard(models.TransientModel):
    _name = 'mrp.production.rm.issue.decision.wizard'
    _description = 'Manufacturing Order RM Issue Requirement Decision'

    production_id = fields.Many2one('mrp.production', required=True, readonly=True)
    decision = fields.Selection([
        ('required', 'Yes - Request Raw Material from Store'),
        ('not_required', 'No - Raw Material is already available in WIP'),
    ], required=True, string='Is Raw Material Issue Required?')

    def action_confirm(self):
        self.ensure_one()
        if not (
            self.env.user.has_group('rsd_production.group_unloading_request_supervisor')
            or self.env.user.has_group('mrp.group_mrp_user')
            or self.env.user.has_group('base.group_system')
        ):
            raise AccessError(_('Only authorised Production users can set the RM Issue requirement.'))
        self.production_id._apply_rm_issue_requirement(self.decision)
        return {'type': 'ir.actions.act_window_close'}
