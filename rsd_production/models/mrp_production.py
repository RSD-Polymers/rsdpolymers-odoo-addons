from odoo import models, fields, api, _
from odoo.exceptions import UserError, AccessError
import logging

_logger = logging.getLogger(__name__)

class MrpProduction(models.Model):
    _inherit = "mrp.production"

    tare_weight = fields.Float("Tare Weight (KG)")
    output_form_completion_in_progress = fields.Boolean(
        string="Output Form Completion In Progress", default=False, copy=False,
        help="Internal flag used only while an authorised standard MRP workflow action executes on a locked MO.",
    )

    packed_by = fields.Many2one(
        "res.users",
        string="Packed By"
    )

    prepared_by = fields.Many2one(
        "res.users",
        string="Prepared By",
        default=lambda self: self.env.user,
        readonly=True
    )

    rm_issue_status = fields.Selection([
        ('not_requested', 'Not Requested'),
        ('requested', 'Waiting RM Issue'),
        ('issued', 'RM Issued'),
        ('not_required', 'RM Issue Not Required'),
    ], default='not_requested', tracking=True)

    show_request_rm_button = fields.Boolean(
        compute="_compute_show_request_rm_button"
    )

    rm_issue_requirement = fields.Selection([
        ('pending', 'Decision Pending'),
        ('required', 'RM Issue Required'),
        ('not_required', 'RM Issue Not Required'),
    ], string='Raw Material Issue Requirement', default='pending', required=True, copy=False, tracking=True)
    rm_issue_not_required = fields.Boolean(compute="_compute_rm_issue_not_required")

    show_rm_issue_smart_button = fields.Boolean(
        compute="_compute_show_rm_issue_smart_button"
    )

    rm_issue_id = fields.Many2one('rm.issue', string="Latest RM Issue")
    rm_issue_count = fields.Integer(compute="_compute_rm_issue_count")
    rm_return_count = fields.Integer(compute="_compute_rm_return_count")

    production_request_line_id = fields.Many2one(
        'production.request.line',
        string='Production Request Line',
        readonly=False,
        index=True,
        copy=False,
        help='The single Production Request Line this Manufacturing Order or Packing Instruction executes.',
    )
    production_request_id = fields.Many2one(
        related='production_request_line_id.request_id',
        string='Production Request',
        readonly=True,
        store=True,
        index=True,
    )
    production_request_count = fields.Integer(compute="_compute_production_request_count")

    show_create_output_form_button = fields.Boolean(
        string="Show Create Output Form Button",
        compute="_compute_output_form_button_visibility",
    )

    output_form_count = fields.Integer(
        string="Output Form Count",
        compute="_compute_output_form_count",
    )

    # Production Start/End tracking (controlled by the existing Production Supervisor group).
    production_tracking_state = fields.Selection([
        ('not_started', 'Not Started'), ('in_progress', 'In Progress'), ('completed', 'Completed'),
    ], string='Production Tracking Status', default='not_started', readonly=True, copy=False, tracking=True)
    production_started_on = fields.Datetime(string='Production Started On', readonly=True, copy=False, tracking=True)
    production_started_by = fields.Many2one('res.users', string='Production Started By', readonly=True, copy=False, tracking=True)
    production_ended_on = fields.Datetime(string='Production Ended On', readonly=True, copy=False, tracking=True)
    production_ended_by = fields.Many2one('res.users', string='Production Ended By', readonly=True, copy=False, tracking=True)
    production_duration_hours = fields.Float(string='Production Duration (Hours)', compute='_compute_production_duration', readonly=True)

    def action_confirm(self):
        result = super().action_confirm()
        # Prompt immediately after confirming a single MO. Multi-record confirmation
        # remains supported; each MO exposes the same decision action.
        for mo in self.filtered(lambda record: not record.is_packing_order):
            if mo._is_unpack_only_components() and mo.rm_issue_requirement == 'pending':
                mo._apply_rm_issue_requirement('not_required')
        if len(self) == 1:
            mo = self
            if not mo.is_packing_order and not mo.rm_issue_not_required and mo.rm_issue_requirement == 'pending':
                return mo.action_open_rm_issue_decision()
        return result

    def action_open_rm_issue_decision(self):
        self.ensure_one()
        if self.is_packing_order:
            raise UserError(_('Raw Material Issue decisions are not required for Packing Instructions.'))
        if self.state not in ('confirmed', 'progress', 'to_close'):
            raise UserError(_('Confirm the Manufacturing Order before setting the RM Issue requirement.'))
        if self.rm_issue_requirement != 'pending':
            raise UserError(_('The Raw Material Issue requirement has already been decided.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Raw Material Issue Requirement'),
            'res_model': 'mrp.production.rm.issue.decision.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_production_id': self.id},
        }

    def _write_rm_issue_status(self, status):
        self.ensure_one()
        allowed = {'not_requested', 'requested', 'issued', 'not_required'}
        if status not in allowed:
            raise UserError(_('Invalid RM Issue status.'))
        self.env.cr.execute(
            'UPDATE mrp_production SET rm_issue_status = %s WHERE id = %s',
            (status, self.id),
        )
        self.invalidate_recordset(['rm_issue_status'])
        return True

    def _apply_rm_issue_requirement(self, decision):
        self.ensure_one()
        if decision not in ('required', 'not_required'):
            raise UserError(_('Select whether Raw Material Issue is required.'))
        if self.state not in ('confirmed', 'progress', 'to_close'):
            raise UserError(_('Only an active Manufacturing Order can have this decision.'))
        if self.rm_issue_requirement != 'pending':
            raise UserError(_('The Raw Material Issue requirement has already been decided.'))
        active_issue = self.env['rm.issue'].sudo().search([
            ('mo_id', '=', self.id), ('state', '!=', 'cancelled'),
        ], order='id desc', limit=1)
        if decision == 'not_required' and active_issue:
            raise UserError(_('An active RM Issue already exists. Complete or cancel it before selecting Not Required.'))
        if decision == 'not_required':
            status = 'not_required'
        elif active_issue and active_issue.state == 'issued':
            status = 'issued'
        elif active_issue and active_issue.state == 'requested':
            status = 'requested'
        else:
            status = 'not_requested'
        self.env.cr.execute(
            'UPDATE mrp_production SET rm_issue_requirement = %s, rm_issue_status = %s WHERE id = %s',
            (decision, status, self.id),
        )
        self.invalidate_recordset(['rm_issue_requirement', 'rm_issue_status', 'rm_issue_not_required'])
        self.message_post(body=_('Raw Material Issue requirement set to: %s.') % dict(self._fields['rm_issue_requirement'].selection).get(decision))
        return True

    @api.depends('production_started_on', 'production_ended_on')
    def _compute_production_duration(self):
        for mo in self:
            if mo.production_started_on and mo.production_ended_on:
                mo.production_duration_hours = max((mo.production_ended_on - mo.production_started_on).total_seconds() / 3600.0, 0.0)
            else:
                mo.production_duration_hours = 0.0

    def _write_production_tracking_values(self, values):
        # Internal action helper: direct SQL avoids exposing a context flag that
        # could be supplied by an RPC caller to bypass the write() guard.
        self.ensure_one()
        allowed = {'production_tracking_state', 'production_started_on', 'production_started_by', 'production_ended_on', 'production_ended_by'}
        if not values or not set(values).issubset(allowed):
            raise UserError(_('Invalid production tracking update.'))
        columns = list(values)
        assignments = ', '.join('"%s" = %%s' % col for col in columns)
        params = [values[col] for col in columns] + [self.id]
        self.env.cr.execute('UPDATE mrp_production SET %s WHERE id = %%s' % assignments, params)
        self.invalidate_recordset(columns)

    def _check_production_tracking_authority(self):
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            from odoo.exceptions import AccessError
            raise AccessError(_('Only a Production Supervisor or System Administrator can start or end production.'))

    def action_start(self):
        for mo in self:
            if mo.state in ('confirmed', 'progress', 'to_close'):
                if mo.rm_issue_status != 'issued' and not mo.rm_issue_not_required:
                    if mo.rm_issue_requirement == 'pending':
                        raise UserError(_('Decide whether Raw Material Issue is required before starting the Manufacturing Order.'))
                    if mo.rm_issue_requirement == 'required':
                        raise UserError(_('Raw Material Issue must be issued before starting the Manufacturing Order.'))

        # Creating an Output Form locks manual MO edits, but the standard Start
        # Production action remains available if the form was created while the
        # MO was still Confirmed. Scope the internal bypass to this action only.
        locked_mos = self.filtered(lambda mo: self.env['production.output.form'].sudo().search_count([
            ('production_id', '=', mo.id),
            ('state', 'in', ('draft', 'submitted', 'approved', 'produced')),
        ]))
        for mo in locked_mos:
            super(MrpProduction, mo).write({'output_form_completion_in_progress': True})
        try:
            return super().action_start()
        finally:
            for mo in locked_mos.filtered(lambda item: item.output_form_completion_in_progress):
                super(MrpProduction, mo).write({'output_form_completion_in_progress': False})

    def action_start_production_tracking(self):
        self.ensure_one(); self._check_production_tracking_authority()
        self.env.cr.execute('SELECT id FROM mrp_production WHERE id = %s FOR UPDATE', (self.id,))
        self.invalidate_recordset(['production_tracking_state', 'production_started_on', 'production_ended_on'])
        if self.is_packing_order:
            raise UserError(_('Production tracking is not required for Packing Instructions.'))
        if self.state not in ('confirmed', 'progress', 'to_close'):
            raise UserError(_('Only an active Manufacturing Order can be started.'))
        if self.rm_issue_status != 'issued' and not self.rm_issue_not_required:
            if self.rm_issue_requirement == 'pending':
                raise UserError(_('Decide whether Raw Material Issue is required before starting production.'))
            if self.rm_issue_requirement == 'required':
                raise UserError(_('Raw Material Issue must be issued before starting production.'))
        if self.production_tracking_state != 'not_started':
            raise UserError(_('Production tracking has already been started or completed.'))
        self._write_production_tracking_values({
            'production_tracking_state': 'in_progress', 'production_started_on': fields.Datetime.now(),
            'production_started_by': self.env.user.id,
        })
        self.message_post(body=_('Production tracking started by %s.') % self.env.user.display_name)
        return True

    def action_end_production_tracking(self):
        raise UserError(_('Production tracking is ended automatically when the Output Form is submitted.'))

    @api.constrains('production_request_line_id', 'product_id', 'product_qty', 'product_uom_id')
    def _check_production_request_link(self):
        for mo in self:
            line = mo.production_request_line_id
            if not line:
                continue
            if mo.product_id != line.product_id:
                raise UserError(_(
                    'The Manufacturing Order/Packing Instruction product must match Production Request Line %s.'
                ) % line.product_id.display_name)
            if mo.product_uom_id.category_id != line.product_uom_id.category_id:
                raise UserError(_('The Production Request Line and Manufacturing Order must use compatible Units of Measure.'))
            if mo.state == 'cancel':
                continue
            allocated = line.allocated_qty
            if allocated > line.shortage_qty + 1e-6:
                raise UserError(_(
                    'Execution quantity for %s exceeds the Production Request shortage by %s %s.'
                ) % (line.product_id.display_name, allocated - line.shortage_qty, line.product_uom_id.name))

    def write(self, vals):
        tracking_fields = {
            'production_tracking_state', 'production_started_on', 'production_started_by',
            'production_ended_on', 'production_ended_by',
        }
        if tracking_fields.intersection(vals):
            raise UserError(_('Production tracking fields can only be changed using Start/End Production actions.'))
        if 'rm_issue_requirement' in vals:
            raise UserError(_('The RM Issue requirement can only be changed through the decision wizard.'))
        if 'rm_issue_status' in vals:
            raise UserError(_('RM Issue status can only be changed through the RM Issue workflow.'))
        if 'output_form_completion_in_progress' in vals:
            raise UserError(_('The internal Output Form completion flag cannot be changed manually.'))

        # Lock the Manufacturing Order immediately after Output Form creation.
        # The lock is released only when the form is rejected, returned or cancelled.
        # Standard Produce All is allowed only during the protected internal
        # completion transaction started by button_mark_done below.
        locked_forms = self.env['production.output.form'].sudo().search([
            ('production_id', 'in', self.ids),
            ('production_id.is_packing_order', '=', False),
            ('state', 'in', ('draft', 'submitted', 'approved', 'produced')),
        ])

        correction_requests = {}
        locked_mo_ids = set(locked_forms.mapped('production_id').ids)
        if locked_forms:
            # An In Progress Manufacturing Correction Request temporarily
            # unlocks the complete linked MO for the Production Coordinator.
            # The helper revalidates the operator, active Output Form,
            # open Deviation, request state, and QA Verified restriction.
            if 'qa.manufacturing.correction.request' in self.env.registry.models:
                correction_requests = self.env[
                    'qa.manufacturing.correction.request'
                ]._get_active_correction_requests(
                    list(locked_mo_ids),
                    user=self.env.user,
                    correction_kind='full_mo',
                )

            correction_authorized = bool(
                correction_requests
                and len(correction_requests) == len(locked_mo_ids)
            )

            # Permit only the QA Verified tag update from the QA verification
            # workflow. All other MO modifications remain blocked unless the
            # current user has a valid In Progress full-MO correction request.
            qa_manager_group = self.env.ref(
                'rsd_qa_management.group_qa_manager',
                raise_if_not_found=False
            )
            qa_verification_tag_update = (
                set(vals) == {'qa_inspection_tag_ids'}
                and self.env.context.get('_qa_mo_verification_tag_update') is True
                and bool(qa_manager_group and qa_manager_group in self.env.user.groups_id)
            )

            if (
                set(vals) - {'message_follower_ids', 'message_partner_ids'}
                and not qa_verification_tag_update
            ):
                internal_completion = all(
                    mo.id not in locked_mo_ids or mo.output_form_completion_in_progress
                    for mo in self
                )
                if not internal_completion and not correction_authorized:
                    raise UserError(_(
                        'This Manufacturing Order is locked because an Output Form has been created. '
                        'A Production Coordinator can edit the MO and its production details only '
                        'while a valid Manufacturing Correction Request is In Progress.'
                    ))

        if 'production_request_line_id' in vals:
            for mo in self:
                if mo.production_request_line_id.id != vals.get('production_request_line_id') and mo.state != 'draft':
                    raise UserError(_('The Production Request Line cannot be changed after the document is confirmed.'))
        old_lines = self.mapped('production_request_line_id')
        correction_audit = bool(
            locked_forms and correction_requests
            and len(correction_requests) == len(locked_mo_ids)
        )
        correction_fields = sorted(
            set(vals) - {'message_follower_ids', 'message_partner_ids'}
        )
        res = super().write(vals)
        if correction_audit:
            for mo in self.filtered(lambda item: item.id in locked_mo_ids):
                request = correction_requests.get(mo.id)
                if not request:
                    raise UserError(_(
                        'The correction audit could not identify the validated active request for %s. '
                        'No correction may proceed.'
                    ) % mo.display_name)
                mo.message_post(body=_(
                    'Manufacturing Correction: MO details updated by %(user)s. '
                    'Fields updated: %(fields)s. Correction Request: %(request)s | Deviation: %(deviation)s'
                ) % {
                    'user': self.env.user.display_name,
                    'fields': ', '.join(correction_fields) or _('No business fields'),
                    'request': request.name,
                    'deviation': request.deviation_id.name,
                })
        affected_lines = old_lines | self.mapped('production_request_line_id')
        if affected_lines:
            affected_lines.mapped('request_id')._sync_state_from_lines()
        return res

    def _compute_production_request_count(self):
        for mo in self:
            mo.production_request_count = 1 if mo.production_request_line_id else 0

    def action_view_production_requests(self):
        self.ensure_one()
        if not self.production_request_line_id:
            raise UserError(_('No Production Request Line is linked to this document.'))
        return {
            'type': 'ir.actions.act_window',
            'name': 'Production Request',
            'res_model': 'production.request',
            'view_mode': 'form',
            'res_id': self.production_request_line_id.request_id.id,
            'target': 'current',
        }

    def _compute_rm_issue_count(self):
        for mo in self:
            mo.rm_issue_count = self.env['rm.issue'].search_count([('mo_id', '=', mo.id)])

    def _compute_rm_return_count(self):
        for mo in self:
            mo.rm_return_count = self.env['rm.return'].search_count([('mo_id', '=', mo.id)])

    def _compute_prepared_by(self):
        for rec in self:
            rec.prepared_by = rec.create_uid.name

    def _is_unpack_only_components(self):
        """True only when this MO has components and every active component is FG Un-Pack."""
        self.ensure_one()
        category = self.env['product.category'].search([
            ('complete_name', '=', 'All / Sales / Finished Goods (Un-Pack)')
        ], limit=1)
        if not category:
            return False
        unpack_category_ids = self.env['product.category'].search([
            ('id', 'child_of', category.id)
        ]).ids
        components = self.move_raw_ids.filtered(lambda move: move.state != 'cancel' and move.product_id)
        return bool(components) and all(
            move.product_id.categ_id and move.product_id.categ_id.id in unpack_category_ids
            for move in components
        )

    @api.depends('state', 'product_qty', 'qty_producing', 'rm_issue_status', 'rm_issue_requirement', 'is_packing_order', 'move_raw_ids', 'move_raw_ids.product_id', 'move_raw_ids.state')
    def _compute_show_produce(self):
        super()._compute_show_produce()

        # A Manufacturing Order may be edited during an active correction, but
        # it must not be produced until the coordinator completes that request.
        active_correction_mo_ids = set()
        if 'qa.manufacturing.correction.request' in self.env.registry.models:
            active_requests = self.env['qa.manufacturing.correction.request'].sudo().search([
                ('production_id', 'in', self.ids),
                ('state', '=', 'in_progress'),
            ])
            active_correction_mo_ids = set(active_requests.mapped('production_id').ids)

        for production in self:
            # If every component is FG Un-Pack, RM Issue is not required for this MO.
            if not production.is_packing_order and production.rm_issue_status != 'issued' and not production.rm_issue_not_required:
                production.show_produce = False
                production.show_produce_all = False

            # Hide both Produce / Produce All while the correction is In Progress.
            if production.id in active_correction_mo_ids:
                production.show_produce = False
                production.show_produce_all = False

    @api.depends('rm_issue_requirement', 'is_packing_order', 'move_raw_ids', 'move_raw_ids.product_id', 'move_raw_ids.state')
    def _compute_rm_issue_not_required(self):
        for rec in self:
            rec.rm_issue_not_required = (
                not rec.is_packing_order
                and (rec.rm_issue_requirement == 'not_required' or rec._is_unpack_only_components())
            )

    @api.depends(
        'is_packing_order', 'rm_issue_requirement', 'rm_issue_status',
        'move_raw_ids', 'move_raw_ids.product_id', 'move_raw_ids.state',
    )
    @api.depends_context('uid')
    def _compute_show_request_rm_button(self):
        user = self.env.user
        is_admin = user.has_group('base.group_system')

        is_production = False
        if user.employee_id and user.employee_id.department_id:
            is_production = user.employee_id.department_id.name.strip().lower() == "production"

        for rec in self:
            has_active_rm_issue = bool(self.env['rm.issue'].sudo().search_count([
                ('mo_id', '=', rec.id),
                ('state', '!=', 'cancelled'),
            ]))
            rec.show_request_rm_button = (
                (is_admin or is_production)
                and rec.rm_issue_requirement == 'required'
                and not rec.rm_issue_not_required
                and not has_active_rm_issue
            )

    def _compute_show_rm_issue_smart_button(self):
        user = self.env.user
        is_admin = user.has_group('base.group_system')

        is_store = False
        if user.employee_id and user.employee_id.department_id:
            is_store = user.employee_id.department_id.name.strip().lower() == "store"

        for rec in self:
            rec.show_rm_issue_smart_button = is_admin or is_store

    # -----------------------------------------------------
    # RM ISSUE REQUEST (Production → Store)
    # -----------------------------------------------------

    @api.depends('state', 'is_packing_order')
    @api.depends_context('uid')
    def _compute_output_form_button_visibility(self):
        for mo in self:
            active_form = self.env['production.output.form'].sudo().search_count([
                ('production_id', '=', mo.id), ('state', '!=', 'cancelled'),
            ])
            valid_state = mo.state in ('confirmed', 'progress', 'to_close')
            # Performance, Internal COA and Quality Request no longer gate Output Form creation.
            # The existing Unloading acceptance remains required.
            mo.show_create_output_form_button = bool(
                not mo.is_packing_order and valid_state and not active_form
                and getattr(mo, 'qc_unloading_approved', False)
            )

    def _compute_output_form_count(self):
        grouped = self.env['production.output.form'].sudo()._read_group(
            [('production_id', 'in', self.ids)], ['production_id'], ['__count']
        )
        counts = {production.id: count for production, count in grouped}
        for mo in self:
            mo.output_form_count = counts.get(mo.id, 0)

    def action_view_output_forms(self):
        self.ensure_one()
        forms = self.env['production.output.form'].search([('production_id', '=', self.id)])
        if len(forms) == 1:
            return {
                'type': 'ir.actions.act_window', 'name': _('Output Form'),
                'res_model': 'production.output.form', 'view_mode': 'form',
                'res_id': forms.id, 'target': 'current',
            }
        return {
            'type': 'ir.actions.act_window', 'name': _('Output Forms'),
            'res_model': 'production.output.form', 'view_mode': 'list,form',
            'domain': [('production_id', '=', self.id)], 'target': 'current',
        }

    def _check_output_form_eligibility(self):
        self.ensure_one()
        if self.is_packing_order:
            raise UserError(_('Output Forms are not required for Packing Instructions.'))
        if self.state not in ('confirmed', 'progress', 'to_close'):
            raise UserError(_('Only confirmed, in-progress or To Close Manufacturing Orders can have an Output Form.'))
        if not getattr(self, 'qc_unloading_approved', False):
            raise UserError(_('The existing Unloading Request must be accepted before creating or submitting the Output Form.'))
        return True

    def action_create_output_form(self):
        self.ensure_one()
        if self.is_packing_order:
            raise UserError(_('Output Forms are not required for Packing Instructions.'))
        if not (self.env.user.has_group('mrp.group_mrp_user') or self.env.user.has_group('mrp.group_mrp_manager') or self.env.user.has_group('base.group_system')):
            raise UserError(_('Only Production users can create an Output Form.'))
        existing = self.env['production.output.form'].search([
            ('production_id', '=', self.id),
            ('state', '!=', 'cancelled')
        ], limit=1)
        if existing:
            raise UserError(_(
                'An Output Form has already been created for this Manufacturing Order. '
                'Please check the existing Output Form.'
            ))

        self._check_output_form_eligibility()

        form = self.env['production.output.form'].create({
            'production_id': self.id
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _('Output Form'),
            'res_model': 'production.output.form',
            'view_mode': 'form',
            'res_id': form.id,
            'target': 'current',
        }
    def action_open_eligible_output_mos(self):
        """Open only MOs that currently satisfy all QC gates and have no active form."""
        candidates = self.search([
            ('state', 'in', ('confirmed', 'progress', 'to_close')),
            ('is_packing_order', '=', False),
        ])
        eligible = candidates.filtered(
            lambda mo: getattr(mo, 'qc_unloading_approved', False)
        )
        active_forms = self.env['production.output.form'].sudo().search([
            ('production_id', 'in', eligible.ids), ('state', '!=', 'cancelled'),
        ])
        eligible -= active_forms.mapped('production_id')
        return {
            'type': 'ir.actions.act_window',
            'name': _('Eligible Manufacturing Orders'),
            'res_model': 'mrp.production',
            'view_mode': 'list,form',
            'domain': [('id', 'in', eligible.ids)],
            'context': {'create': False},
        }

    def _check_output_form_qa_gates(self):
        self.ensure_one()
        issues = []
        if not self.qc_batch_eligible:
            if self.qc_performance_state not in ('passed', 'not_required'):
                issues.append(_('Performance Test: %s') % dict(self._fields['qc_performance_state'].selection).get(self.qc_performance_state, self.qc_performance_state))
            if self.qc_internal_coa_state not in ('passed', 'not_required'):
                issues.append(_('Internal COA: %s') % dict(self._fields['qc_internal_coa_state'].selection).get(self.qc_internal_coa_state, self.qc_internal_coa_state))
            if not getattr(self, 'qc_unloading_approved', False):
                issues.append(_('Unloading Request is not accepted'))
        checks = self.sudo().qc_quality_check_ids
        if checks and any(check.quality_request_status != 'requested' for check in checks):
            issues.append(_('Quality Request has not been submitted for all Quality Checks'))
        if issues:
            raise UserError(_('Manufacturing Order cannot be completed until the QA gates are passed: %s') % '; '.join(issues))
        return True

    def button_mark_done(self):
        # A correction request grants temporary edit access only. It must not
        # permit production completion until the request is completed/rejected.
        normal_orders = self.filtered(lambda mo: not mo.is_packing_order)
        if normal_orders and 'qa.manufacturing.correction.request' in self.env.registry.models:
            active_corrections = self.env['qa.manufacturing.correction.request'].sudo().search([
                ('production_id', 'in', normal_orders.ids),
                ('state', '=', 'in_progress'),
            ])
            if active_corrections:
                refs = ', '.join(active_corrections.mapped('name'))
                raise UserError(_(
                    'Production is blocked while a Manufacturing Correction Request is In Progress (%s). '
                    'Save the required MO corrections, complete the Correction Request, and then use Produce All.'
                ) % refs)

        # Packing Instructions follow the standard MRP completion flow. They do
        # not require an Output Form, Unloading approval or Performance Test.
        packing_orders = self.filtered(lambda mo: mo.is_packing_order)
        normal_orders = self - packing_orders

        output_forms = self.env['production.output.form'].sudo().search([
            ('production_id', 'in', normal_orders.ids), ('state', '!=', 'cancelled'),
        ])
        for mo in normal_orders:
            if mo.rm_issue_status != 'issued' and not mo.rm_issue_not_required:
                if mo.rm_issue_requirement == 'pending':
                    raise UserError(_('Decide whether Raw Material Issue is required before Produce All.'))
                if mo.rm_issue_requirement == 'required':
                    raise UserError(_('Raw Material Issue must be issued before Produce All.'))
            form = output_forms.filtered(lambda item: item.production_id == mo)[:1]
            if not form or form.state != 'approved':
                raise UserError(_('An approved Output Form is required before Produce All.'))
            if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
                raise UserError(_('Only an authorised Production Supervisor can use Produce All after Output Form approval.'))
            mo._check_output_form_eligibility()
            mo._check_output_form_qa_gates()
            pending_returns = self.env['rm.return'].search_count([
                ('mo_id', '=', mo.id), ('state', 'in', ['draft', 'submitted']),
            ])
            if pending_returns:
                raise UserError(_('Complete or cancel all Draft/Submitted RM Return requests before using Produce All.'))

        # Keep the protected completion flag only for normal MOs with Output Forms.
        for mo in normal_orders:
            super(MrpProduction, mo).write({'output_form_completion_in_progress': True})
        try:
            result = super(MrpProduction, self).button_mark_done()
        finally:
            for mo in normal_orders.filtered(lambda item: item.output_form_completion_in_progress):
                super(MrpProduction, mo).write({'output_form_completion_in_progress': False})

        for form in output_forms.filtered(lambda item: item.state == 'approved' and item.production_id.state == 'done'):
            form.sudo()._mark_produced_after_completion()
            form.message_post(body=_('Manufacturing Order successfully completed through standard Produce All. QA can now proceed with post-production inspection.'))
            qa_group = self.env.ref('rsd_qa_management.group_qa_officer', raise_if_not_found=False)
            if qa_group:
                for qa_user in qa_group.users:
                    form.production_id.activity_schedule(
                        'mail.mail_activity_data_todo', user_id=qa_user.id,
                        summary=_('Post-production QA inspection'),
                        note=_('Output Form %s has been produced. Please accept and complete the post-production QA inspection.') % form.name,
                    )
        return result

    def _check_rm_function_state(self):
        self.ensure_one()
        if self.state not in ('confirmed', 'progress', 'to_close'):
            raise UserError(_('RM Issue and RM Return are available only when the MO is Confirmed, In Progress or To Close.'))
        if self.is_packing_order:
            raise UserError(_('RM Issue and RM Return are not available for Packing Orders.'))

    def action_request_rm_issue(self):
        self.ensure_one()
        self._check_rm_function_state()
        if self.rm_issue_not_required:
            raise UserError(_('RM Issue is not required for this Manufacturing Order.'))
        if self.rm_issue_requirement != 'required':
            raise UserError(_('First decide whether Raw Material Issue is required for this Manufacturing Order.'))

        # Serialize requests for this MO so concurrent clicks cannot create duplicates.
        self.env.cr.execute(
            'SELECT id FROM mrp_production WHERE id = %s FOR UPDATE', (self.id,)
        )
        active_rm_issue = self.env['rm.issue'].sudo().search([
            ('mo_id', '=', self.id),
            ('state', '!=', 'cancelled'),
        ], limit=1)
        if active_rm_issue:
            raise UserError(_(
                'An active RM Issue (%s) already exists for this Manufacturing Order. '
                'Cancel it before creating another RM Issue.'
            ) % active_rm_issue.name)

        rm_issue = self.env['rm.issue'].create({
            'mo_id': self.id,
            'sale_id': self.origin_sale_id.id if self.origin_sale_id else False,
            'company_id': self.company_id.id,
        })
        excluded_category = self.env['product.category'].search([('complete_name', '=', 'All / Sales / Finished Goods (Un-Pack)')], limit=1)
        lines = []
        for move in self.move_raw_ids.filtered(lambda m: m.state != 'cancel' and m.product_id):
            if excluded_category and move.product_id.categ_id and move.product_id.categ_id.id in self.env['product.category'].search([('id', 'child_of', excluded_category.id)]).ids:
                continue
            lines.append((0, 0, {'product_id': move.product_id.id, 'qty': move.product_uom_qty, 'uom_id': move.product_uom.id}))
        if lines:
            rm_issue.line_ids = lines
        self.rm_issue_id = rm_issue.id
        return {'type': 'ir.actions.act_window', 'name': _('RM Issue'), 'res_model': 'rm.issue', 'view_mode': 'form', 'res_id': rm_issue.id, 'target': 'current'}

    def action_request_rm_return(self):
        self.ensure_one()
        self._check_rm_function_state()
        return {'type': 'ir.actions.act_window', 'name': _('RM Return'), 'res_model': 'rm.return', 'view_mode': 'form', 'context': {'default_mo_id': self.id, 'default_company_id': self.company_id.id}, 'target': 'current'}

    def action_view_rm_returns(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('RM Returns'), 'res_model': 'rm.return', 'view_mode': 'list,form', 'domain': [('mo_id', '=', self.id)], 'target': 'current'}

    def action_view_rm_issue(self):
        self.ensure_one()
        issues = self.env['rm.issue'].search([('mo_id', '=', self.id)], order='id desc')
        if len(issues) == 1:
            return {'type': 'ir.actions.act_window', 'name': _('RM Issue'), 'res_model': 'rm.issue', 'view_mode': 'form', 'res_id': issues.id, 'target': 'current'}
        return {'type': 'ir.actions.act_window', 'name': _('RM Issues'), 'res_model': 'rm.issue', 'view_mode': 'list,form', 'domain': [('mo_id', '=', self.id)], 'target': 'current'}

    def action_create_unloading_request(self):
        self.ensure_one()
        if self.is_packing_order:
            raise UserError(_('Unloading Requests are not required for Packing Instructions.'))
        if self.rm_issue_status != 'issued' and not self.rm_issue_not_required:
            raise UserError(_('Request Unloading is available only after RM Issue is issued or marked Not Required.'))
        return super().action_create_unloading_request()