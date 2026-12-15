from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

_QA_CORRECTION_WORKFLOW_TOKEN = object()


class QAManufacturingCorrectionRequest(models.Model):
    _name = 'qa.manufacturing.correction.request'
    _description = 'Manufacturing Correction Request'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(string='Correction Reference', required=True, copy=False, readonly=True, default='New', tracking=True)
    deviation_id = fields.Many2one('qa.deviation', string='QA Deviation', required=True, ondelete='restrict', index=True, tracking=True)
    production_id = fields.Many2one('mrp.production', string='Manufacturing Order', required=True, ondelete='restrict', index=True, tracking=True)
    output_form_id = fields.Many2one('production.output.form', string='Output Form', required=True, ondelete='restrict', tracking=True)
    company_id = fields.Many2one(related='production_id.company_id', store=True, readonly=True)
    correction_scope = fields.Selection([
        (
            'deviation_lines_and_finished_output',
            'Legacy: Deviation Lines + Finished Product Output'
        ),
        ('full_mo', 'Full Manufacturing Order'),
    ], required=True, default='full_mo', readonly=True, tracking=True)
    correction_reason = fields.Text(required=True, tracking=True)
    correction_notes = fields.Text(string='Correction Completion Notes', tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('submitted', 'Submitted'),
        # Retained for existing historical requests. New requests do not require approval.
        ('approved', 'Approved (Legacy)'),
        ('in_progress', 'In Progress'),
        ('completed', 'Completed'),
        ('rejected', 'Rejected (Legacy)'),
    ], default='draft', required=True, tracking=True)
    requested_by_id = fields.Many2one('res.users', string='Requested By', readonly=True, tracking=True)
    requested_on = fields.Datetime(readonly=True, tracking=True)
    approved_by_id = fields.Many2one('res.users', string='Approved By (Legacy)', readonly=True, tracking=True)
    approved_on = fields.Datetime(readonly=True, tracking=True)
    started_by_id = fields.Many2one('res.users', string='Correction Started By', readonly=True, tracking=True)
    started_on = fields.Datetime(readonly=True, tracking=True)
    completed_by_id = fields.Many2one('res.users', string='Completed By', readonly=True, tracking=True)
    completed_on = fields.Datetime(readonly=True, tracking=True)
    admin_override = fields.Boolean(string='Administrator Direct Override', default=False, readonly=True, tracking=True)
    authorized_raw_line_ids = fields.Many2many(
        'stock.move.line', 'qa_correction_authorized_raw_line_rel',
        'request_id', 'move_line_id', string='Authorized Raw Material Lines',
        readonly=True, copy=False,
    )
    authorized_byproduct_line_ids = fields.Many2many(
        'stock.move.line', 'qa_correction_authorized_byproduct_line_rel',
        'request_id', 'move_line_id', string='Authorized By-product Lines',
        readonly=True, copy=False,
    )

    _sql_constraints = [('name_unique', 'unique(name)', 'Correction reference must be unique.')]

    @api.model
    def _is_coordinator_or_admin(self):
        return (self.env.user.has_group('rsd_production.group_production_output_coordinator')
                or self.env.user.has_group('base.group_system'))

    @api.model
    def _is_correction_operator(self, user=None):
        user = user or self.env.user
        # Temporary correction rights are limited to the Production
        # Co-Ordinator and System Administrator.
        return (user.has_group('rsd_production.group_production_output_coordinator')
                or user.has_group('base.group_system'))

    @api.model
    def _get_correctable_output_form(self, production):
        """Return the latest Output Form eligible for a manufacturing correction."""
        if not production:
            return self.env['production.output.form']
        return self.env['production.output.form'].sudo().search([
            ('production_id', '=', production.id),
            ('state', 'in', ('draft', 'submitted', 'approved')),
        ], order='id desc', limit=1)

    @api.model
    def default_get(self, fields_list):
        """Populate linked records from the Deviation action context."""
        vals = super().default_get(fields_list)
        deviation_id = (
            vals.get('deviation_id')
            or self.env.context.get('default_deviation_id')
            or (
                self.env.context.get('active_id')
                if self.env.context.get('active_model') == 'qa.deviation'
                else False
            )
        )
        deviation = self.env['qa.deviation'].browse(deviation_id).exists() if deviation_id else self.env['qa.deviation']

        production = deviation.production_id if deviation else self.env['mrp.production']
        production_id = vals.get('production_id') or self.env.context.get('default_production_id')
        if not production and production_id:
            production = self.env['mrp.production'].browse(production_id).exists()

        if deviation and 'deviation_id' in fields_list and not vals.get('deviation_id'):
            vals['deviation_id'] = deviation.id
        if production and 'production_id' in fields_list and not vals.get('production_id'):
            vals['production_id'] = production.id

        if deviation and 'correction_reason' in fields_list and not vals.get('correction_reason'):
            vals['correction_reason'] = (deviation.corrective_action or '').strip()

        if production and 'output_form_id' in fields_list and not vals.get('output_form_id'):
            output_form = self._get_correctable_output_form(production)
            if output_form:
                vals['output_form_id'] = output_form.id
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        if not self._is_coordinator_or_admin():
            raise AccessError(_('Only a Production Co-Ordinator or System Administrator can create a correction request.'))
        sequence = self.env['ir.sequence']
        locked_production_ids = set()
        for vals in vals_list:
            if vals.get('state', 'draft') != 'draft':
                raise UserError(_('A new correction request must start in Draft.'))
            if any(field_name in vals for field_name in ('authorized_raw_line_ids', 'authorized_byproduct_line_ids')):
                raise UserError(_('Authorized operation-line snapshots can only be created by the correction workflow.'))
            if vals.get('admin_override') or any(vals.get(field_name) for field_name in (
                'approved_by_id', 'approved_on', 'started_by_id', 'started_on', 'completed_by_id', 'completed_on'
            )):
                raise UserError(_('Workflow audit details can only be set by correction request actions.'))
            # Read-only linked fields can be shown on the form but omitted from
            # the browser's create payload. Resolve the source Deviation from the
            # action defaults, then from active-record context, before failing.
            deviation_id = (
                vals.get('deviation_id')
                or self.env.context.get('default_deviation_id')
                or (
                    self.env.context.get('active_id')
                    if self.env.context.get('active_model') == 'qa.deviation'
                    else False
                )
            )
            if not deviation_id:
                deviation_id = self.default_get(['deviation_id']).get('deviation_id')
            deviation = self.env['qa.deviation'].browse(deviation_id).exists() if deviation_id else self.env['qa.deviation']
            if not deviation:
                raise ValidationError(_(
                    'Select a valid QA Deviation. Reopen the Correction Request from the submitted Deviation.'
                ))
            vals['deviation_id'] = deviation.id
            if not (vals.get('correction_reason') or '').strip():
                vals['correction_reason'] = (deviation.corrective_action or '').strip()
            if deviation.state not in ('submitted', 'investigation', 'action_required'):
                raise UserError(_('A correction request can be created only after QA submits the Deviation.'))

            production = deviation.production_id
            if not production:
                raise ValidationError(_('The selected QA Deviation is not linked to a Manufacturing Order.'))
            if production.state in ('done', 'cancel'):
                raise UserError(_('A correction request cannot be created for a Done or Cancelled Manufacturing Order.'))

            # QA correction note must be provided by QA.
            if not (deviation.corrective_action or '').strip():
                raise ValidationError(_(
                    'QA Correction Note / Corrective Action must be entered '
                    'on the Deviation before creating a Manufacturing Correction Request.'
                ))

            # QA Verified MO cannot enter correction workflow.
            inspection = self.env['qa.manufacturing.inspection'].sudo().search([
                ('production_id', '=', production.id),
                ('state', '=', 'verified'),
            ], limit=1)

            if inspection:
                raise UserError(_(
                    'A Manufacturing Correction Request cannot be created '
                    'because this MO is already QA Verified.'
                ))
            # Serialize creation per MO to prevent concurrent overlapping requests.
            self.env.cr.execute(
                'SELECT id FROM mrp_production WHERE id = %s FOR UPDATE',
                [production.id],
            )
            if production.id in locked_production_ids:
                raise UserError(_('Only one correction request can be created per Manufacturing Order in a single operation.'))
            locked_production_ids.add(production.id)
            duplicate = self.sudo().search_count([
                ('production_id', '=', production.id),
                ('state', 'in', ('draft', 'submitted', 'approved', 'in_progress')),
            ])
            if duplicate:
                raise UserError(_('An active Manufacturing Correction Request already exists for this Manufacturing Order. Complete or reject it before creating another request.'))
            if vals.get('production_id') and vals['production_id'] != production.id:
                raise ValidationError(_('The Manufacturing Order must match the selected QA Deviation.'))
            vals['production_id'] = production.id
            output_form = self.env['production.output.form'].sudo().search([
                ('production_id', '=', production.id), ('state', 'in', ('draft', 'submitted', 'approved')),
            ], order='id desc', limit=1)
            if not output_form:
                raise UserError(_('No active Output Form was found for this Manufacturing Order.'))
            if vals.get('output_form_id') and vals['output_form_id'] != output_form.id:
                raise ValidationError(_('The Output Form must belong to the selected Manufacturing Order.'))
            vals.update({
                'output_form_id': output_form.id,
                'requested_by_id': self.env.user.id,
                'requested_on': fields.Datetime.now(),
                'correction_scope': 'full_mo',
            })
            if vals.get('name', 'New') == 'New':
                vals['name'] = sequence.next_by_code('qa.manufacturing.correction.request') or 'New'
        return super().create(vals_list)

    def write(self, vals):
        internal = self.env.context.get('_qa_correction_request_workflow_token') is _QA_CORRECTION_WORKFLOW_TOKEN
        protected = {'state', 'requested_by_id', 'requested_on', 'approved_by_id', 'approved_on',
                     'started_by_id', 'started_on', 'completed_by_id', 'completed_on', 'admin_override',
                     'production_id', 'output_form_id', 'deviation_id', 'correction_scope',
                     'authorized_raw_line_ids', 'authorized_byproduct_line_ids'}
        chatter_fields = {'message_follower_ids', 'message_partner_ids', 'message_main_attachment_id'}
        business_fields = set(vals) - chatter_fields
        if protected.intersection(business_fields) and not internal:
            raise UserError(_('Workflow, audit and linked-record fields can only be changed through correction request actions.'))
        for rec in self:
            if rec.state in ('completed', 'rejected') and business_fields and not internal:
                raise UserError(_('Completed or Rejected correction requests cannot be edited.'))
            if not internal and business_fields:
                allowed = {'correction_reason'} if rec.state == 'draft' else ({'correction_notes'} if rec.state == 'in_progress' else set())
                if business_fields - allowed:
                    raise UserError(_('Only the correction reason in Draft or completion notes during In Progress can be edited.'))
        return super().write(vals)

    def _workflow_write(self, vals):
        return self.with_context(_qa_correction_request_workflow_token=_QA_CORRECTION_WORKFLOW_TOKEN).write(vals)

    def _notify_manufacturing_managers(self):
        self.ensure_one()
        group = self.env.ref('mrp.group_mrp_manager', raise_if_not_found=False)
        partners = group.users.mapped('partner_id') if group else self.env['res.partner']
        self.message_post(
            body=_('Manufacturing Manager notification: %s has been submitted. No approval is required. Production may continue after the Production Co-Ordinator starts the correction.') % self.display_name,
            partner_ids=partners.ids,
            subtype_xmlid='mail.mt_comment',
        )

    def action_submit(self):
        for rec in self:
            if not self._is_coordinator_or_admin():
                raise AccessError(_('Only a Production Co-Ordinator or System Administrator can submit a correction request.'))
            if rec.state != 'draft':
                raise UserError(_('Only Draft correction requests can be submitted.'))
            if not rec.correction_reason or not rec.correction_reason.strip():
                raise UserError(_('Enter the reason for the required correction.'))
            rec._assert_correction_is_still_valid()
            # The current workflow authorizes the complete linked MO while this
            # request is In Progress. Do not snapshot operation lines from the
            # Deviation: qa.deviation does not own raw_material_line_ids or
            # byproduct_line_ids. The legacy snapshot fields remain on this
            # model solely for database compatibility.
            rec._workflow_write({
                'state': 'submitted',
                'requested_by_id': self.env.user.id,
                'requested_on': fields.Datetime.now(),
            })
            rec._notify_manufacturing_managers()
            rec.message_post(body=_('Correction request submitted. Manufacturing Managers have been notified; approval is not required.'))
        return True

    def action_start_correction(self):
        for rec in self:
            if not self._is_coordinator_or_admin():
                raise AccessError(_('Only a Production Co-Ordinator or System Administrator can start the correction.'))
            if rec.state not in ('submitted', 'approved'):
                raise UserError(_('Only a Submitted correction request can be started.'))
            rec._assert_correction_is_still_valid()
            rec._workflow_write({'state': 'in_progress', 'started_by_id': self.env.user.id, 'started_on': fields.Datetime.now()})
            rec.message_post(body=_('Temporary correction permission activated by %s. Manufacturing Manager approval was not required.') % self.env.user.display_name)
        return True

    def action_admin_override(self):
        for rec in self:
            if not self.env.user.has_group('base.group_system'):
                raise AccessError(_('Only a System Administrator can activate the direct correction override.'))
            if rec.state not in ('draft', 'submitted'):
                raise UserError(_('Direct override is available only for Draft or Submitted correction requests.'))
            if not rec.correction_reason or not rec.correction_reason.strip():
                raise UserError(_('Enter the correction reason before activating the override.'))
            rec._assert_correction_is_still_valid()
            now = fields.Datetime.now()
            rec._workflow_write({
                'state': 'in_progress',
                'admin_override': True,
                'started_by_id': self.env.user.id,
                'started_on': now,
                'requested_by_id': rec.requested_by_id.id or self.env.user.id,
                'requested_on': rec.requested_on or now,
            })
            rec.message_post(body=_('System Administrator activated a direct, audited correction override.'))
        return True

    def action_complete(self):
        for rec in self:
            if not self._is_coordinator_or_admin():
                raise AccessError(_('Only a Production Co-Ordinator or System Administrator can complete the correction.'))
            if rec.state != 'in_progress':
                raise UserError(_('Only an In Progress correction request can be completed.'))
            if not rec.correction_notes or not rec.correction_notes.strip():
                raise UserError(_('Enter the correction completion notes before closing the request.'))
            rec._workflow_write({'state': 'completed', 'completed_by_id': self.env.user.id, 'completed_on': fields.Datetime.now()})
            rec.message_post(body=_('Correction completed by %s. Temporary correction permission has been deactivated.') % self.env.user.display_name)
        return True

    def _assert_correction_is_still_valid(self):
        self.ensure_one()
        if self.production_id.state in ('done', 'cancel'):
            raise UserError(_('Correction access cannot be activated for a Done or Cancelled Manufacturing Order.'))
        if self.output_form_id.state not in ('draft', 'submitted', 'approved'):
            raise UserError(_('The linked Output Form is no longer in a correctable state.'))
        current_form = self.env['production.output.form'].sudo().search([
            ('production_id', '=', self.production_id.id), ('state', 'in', ('draft', 'submitted', 'approved')),
        ], order='id desc', limit=1)
        if current_form != self.output_form_id:
            raise UserError(_('The linked Output Form is no longer the active Output Form for this Manufacturing Order.'))
        if self.deviation_id.state not in ('submitted', 'investigation', 'action_required'):
            raise UserError(_('The linked Deviation is no longer open for manufacturing correction.'))
        if not (self.deviation_id.corrective_action or '').strip():
            raise UserError(_(
                'The QA Correction Note / Corrective Action has been removed. '
                'QA must restore it before manufacturing correction can continue.'
            ))
        inspection = self.env['qa.manufacturing.inspection'].sudo().search([
            ('production_id', '=', self.production_id.id), ('state', '=', 'verified'),
        ], limit=1)
        if inspection:
            raise UserError(_('Correction access cannot be activated because this Manufacturing Order is QA Verified.'))
        if self.authorized_raw_line_ids.filtered(lambda line: line.move_id.raw_material_production_id != self.production_id):
            raise UserError(_('A selected raw-material operation line no longer belongs to this Manufacturing Order.'))
        if self.authorized_byproduct_line_ids.filtered(lambda line: line.move_id.production_id != self.production_id or line.move_id.product_id == self.production_id.product_id):
            raise UserError(_('A selected by-product operation line must belong to this Manufacturing Order and be a secondary finished product.'))

    @api.model
    def _get_active_correction_requests(self, production_ids, user=None, line_ids=None, correction_kind=None):
        """Return the one validated active request per MO, or an empty map.

        ``full_mo`` authorizes normal MO and related production-detail edits while
        the linked request is In Progress. Legacy correction kinds retain their
        existing operation-line restrictions.
        """
        user = user or self.env.user
        if not self._is_correction_operator(user):
            return {}
        production_ids = list(set(filter(None, production_ids)))
        if not production_ids:
            return {}
        requests = self.sudo().search([
            ('production_id', 'in', production_ids), ('state', '=', 'in_progress'),
        ])
        by_production = {}
        for request in requests:
            by_production.setdefault(request.production_id.id, []).append(request)
        if any(len(by_production.get(mo_id, [])) != 1 for mo_id in production_ids):
            return {}

        lines_by_production = {}
        if line_ids:
            lines = self.env['stock.move.line'].sudo().browse(list(set(line_ids))).exists()
            for line in lines:
                mo = line.move_id.raw_material_production_id or line.move_id.production_id
                if mo:
                    lines_by_production.setdefault(mo.id, set()).add(line.id)

        valid = {}
        for mo_id in production_ids:
            request = by_production[mo_id][0]
            try:
                request._assert_correction_is_still_valid()
            except (UserError, ValidationError):
                return {}
            allowed_kinds = {
                'raw_lot',
                'byproduct_lot',
                'finished_lot',
                'finished_quantity',
                'full_mo',
            }
            if correction_kind not in allowed_kinds:
                return {}

            if request.correction_scope == 'full_mo':
                # A Full MO request authorizes all supported production-detail
                # operations, including raw-material and by-product lot edits.
                # Do not apply the legacy selected-line snapshots to this scope.
                valid[mo_id] = request
                continue

            if request.correction_scope != 'deviation_lines_and_finished_output':
                return {}

            # Legacy requests remain restricted to their explicitly authorized
            # operation lines. They never receive Full MO access.
            if correction_kind == 'raw_lot':
                allowed_ids = set(request.authorized_raw_line_ids.ids)
                selected_ids = lines_by_production.get(mo_id, set())
                if not selected_ids or not selected_ids.issubset(allowed_ids):
                    return {}
            elif correction_kind == 'byproduct_lot':
                allowed_ids = set(request.authorized_byproduct_line_ids.ids)
                selected_ids = lines_by_production.get(mo_id, set())
                if not selected_ids or not selected_ids.issubset(allowed_ids):
                    return {}
            elif correction_kind not in ('finished_lot', 'finished_quantity'):
                return {}
            valid[mo_id] = request
        return valid

    @api.model
    def _has_active_correction(self, production_ids, user=None, line_ids=None, correction_kind=None):
        production_ids = list(set(filter(None, production_ids)))
        requests = self._get_active_correction_requests(
            production_ids, user=user, line_ids=line_ids, correction_kind=correction_kind,
        )
        return bool(production_ids) and len(requests) == len(production_ids)

    # Backward-compatible method name used by earlier custom code. It now only
    # authorizes the exact operation lines selected on the Deviation.
    @api.model
    def _has_active_lot_correction(self, production_ids, user=None, line_ids=None, correction_kind=None):
        return self._has_active_correction(production_ids, user=user, line_ids=line_ids, correction_kind=correction_kind)


class MrpProduction(models.Model):
    _inherit = 'mrp.production'

    manufacturing_correction_request_ids = fields.One2many(
        'qa.manufacturing.correction.request',
        'production_id',
        string='Manufacturing Correction Requests',
        readonly=True,
    )
    manufacturing_correction_request_count = fields.Integer(
        string='Manufacturing Correction Requests',
        compute='_compute_manufacturing_correction_request_count',
    )

    @api.depends('manufacturing_correction_request_ids')
    def _compute_manufacturing_correction_request_count(self):
        for production in self:
            production.manufacturing_correction_request_count = len(
                production.manufacturing_correction_request_ids
            )

    def action_view_manufacturing_correction_requests(self):
        self.ensure_one()
        if not (
            self.env.user.has_group('rsd_production.group_production_output_coordinator')
            or self.env.user.has_group('mrp.group_mrp_manager')
            or self.env.user.has_group('base.group_system')
        ):
            raise AccessError(
                _('Only a Production Coordinator, Manufacturing Manager or System Administrator can view Manufacturing Correction Requests.')
            )

        requests = self.env['qa.manufacturing.correction.request'].search([
            ('production_id', '=', self.id),
        ], order='id desc')

        action = {
            'type': 'ir.actions.act_window',
            'name': _('Manufacturing Correction Requests'),
            'res_model': 'qa.manufacturing.correction.request',
            'view_mode': 'list,form',
            'domain': [('production_id', '=', self.id)],
            'context': {
                'default_production_id': self.id,
                'search_default_production_id': self.id,
            },
            'target': 'current',
        }
        if len(requests) == 1:
            action.update({
                'view_mode': 'form',
                'res_id': requests.id,
            })
        return action
