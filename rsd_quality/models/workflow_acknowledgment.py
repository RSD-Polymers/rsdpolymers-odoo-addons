# -*- coding: utf-8 -*-
from odoo import fields, models, _
from odoo.exceptions import UserError


class RsdWorkflowAcknowledgmentMixin(models.AbstractModel):
    _name = 'rsd.workflow.acknowledgment.mixin'
    _description = 'Mandatory Workflow Activity Acknowledgment'

    workflow_ack_pending = fields.Boolean(
        string='Acknowledgment Pending', default=False, readonly=True,
        copy=False, tracking=True,
    )
    workflow_acknowledged_by = fields.Many2one(
        'res.users', string='Acknowledged By', readonly=True,
        copy=False, tracking=True,
    )
    workflow_acknowledged_on = fields.Datetime(
        string='Acknowledged On', readonly=True, copy=False, tracking=True,
    )

    def _schedule_creator_acknowledgment(self, note):
        for record in self:
            if record.workflow_ack_pending:
                continue
            record.sudo().write({
                'workflow_ack_pending': True,
                'workflow_acknowledged_by': False,
                'workflow_acknowledged_on': False,
            })
            record.activity_schedule(
                'mail.mail_activity_data_todo',
                user_id=record.create_uid.id,
                summary='Workflow Acknowledgment',
                note=note,
            )
            record.message_post(
                body=_('Mandatory acknowledgment activity assigned to document creator: %s.')
                % record.create_uid.display_name
            )

    def _check_creator_acknowledgment(self):
        for record in self:
            if record.workflow_ack_pending:
                raise UserError(_(
                    'Mandatory acknowledgment is still pending. The document creator (%s) '
                    'must mark the Workflow Acknowledgment activity as Done before continuing.'
                ) % record.create_uid.display_name)
