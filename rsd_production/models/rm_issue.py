from odoo import models, fields, api, _
from odoo.exceptions import UserError
import logging

_logger = logging.getLogger(__name__)

class RmIssue(models.Model):
    _name = 'rm.issue'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'RM Issue'
    _rec_name = 'name'

    name = fields.Char(default='New', readonly=True, copy=False)

    mo_id = fields.Many2one('mrp.production', required=True, string="Manufacturing Order")
    sale_id = fields.Many2one('sale.order', string="Sales Order")

    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    internal_transfer_ref = fields.Many2one(
        'stock.picking',
        string='Internal Transfer'
    )

    state = fields.Selection([
        ('draft', 'Draft'),
        ('requested', 'Requested'),
        ('issued', 'Issued'),
        ('cancelled', 'Cancelled'),
    ], default='draft', tracking=True)

    availability_state = fields.Selection([
        ('not_checked', 'Not Checked'),
        ('available', 'Available'),
        ('partial', 'Partially Available'),
        ('unavailable', 'Unavailable'),
    ], default='not_checked', compute='_compute_availability_state', store=False)

    can_issue_material = fields.Boolean(
        string='Can Issue RM',
        compute='_compute_can_issue_material',
    )

    availability_note = fields.Char(compute='_compute_availability_state', store=False)

    @api.depends(
        'line_ids.qty',
        'line_ids.product_id',
        'internal_transfer_ref.state',
        'internal_transfer_ref.move_ids.state',
        'internal_transfer_ref.move_ids.move_line_ids.quantity',
        'internal_transfer_ref.move_ids.move_line_ids.product_uom_id',
    )

    @api.depends('state', 'internal_transfer_ref', 'internal_transfer_ref.state')
    def _compute_can_issue_material(self):
        for rm in self:
            rm.can_issue_material = (
                    rm.state == 'requested'
                    and bool(rm.internal_transfer_ref)
                    and rm.internal_transfer_ref.state == 'done'
            )
    def _compute_availability_state(self):
        for rm in self:
            if not rm.line_ids:
                rm.availability_state = 'not_checked'
                rm.availability_note = 'No RM lines.'
                continue
            if rm.internal_transfer_ref:
                moves = rm.internal_transfer_ref.move_ids.filtered(lambda m: m.state not in ('cancel',))
                if not moves:
                    rm.availability_state = 'not_checked'
                    rm.availability_note = 'Internal transfer has no active moves.'
                    continue
                total_required = sum(m.product_uom_qty for m in moves)
                total_reserved = sum(
                    ml.product_uom_id._compute_quantity(
                        ml.quantity,
                        ml.move_id.product_uom,
                        round=False,
                    )
                    for m in moves
                    for ml in m.move_line_ids
                )
                if total_reserved >= total_required:
                    rm.availability_state = 'available'
                    rm.availability_note = 'All requested raw materials are reserved.'
                elif total_reserved > 0:
                    rm.availability_state = 'partial'
                    rm.availability_note = 'Some raw materials are reserved; remaining quantity is short.'
                else:
                    rm.availability_state = 'unavailable'
                    rm.availability_note = 'No requested raw material is currently reserved.'
            else:
                rm.availability_state = 'not_checked'
                rm.availability_note = 'Create the internal transfer to check/reserve RM availability.'

    def _get_existing_internal_transfers(self):
        self.ensure_one()
        return self.env['stock.picking'].search([
            ('picking_type_id.code', '=', 'internal'),
            ('company_id', '=', self.company_id.id),
            ('origin', '=', self.name),
            ('state', '!=', 'cancel'),
        ], order='id asc')

    def _check_store_user(self):
        user = self.env.user
        if (
            user.has_group('base.group_system')
            or user.has_group('stock.group_stock_manager')
        ):
            return True

        employee = user.employee_id
        department = (
            employee.department_id.name.strip().lower()
            if employee and employee.department_id
            else ''
        )
        if department != 'store':
            raise UserError(_('Only Store users can process RM Issues.'))
        return True

    def action_check_availability(self):
        self.ensure_one()
        self.mo_id._check_rm_function_state()
        self._check_store_user()

        if self.state != 'requested':
            raise UserError(
                _('RM availability can be checked only for a Requested RM Issue.')
            )

        if not self.internal_transfer_ref:
            existing = self._get_existing_internal_transfers()

            if len(existing) == 1:
                self.with_context(skip_internal_transfer_link_check=True).write({'internal_transfer_ref': existing.id})
                existing.action_assign()
            elif len(existing) > 1:
                if not (
                    self.env.user.has_group('base.group_system')
                    or self.env.user.has_group('stock.group_stock_manager')
                ):
                    raise UserError(_(
                        'Multiple existing Internal Transfers were found for %s. '
                        'Only a Store Admin can select the correct transfer.'
                    ) % self.name)
                raise UserError(_(
                    'Multiple existing Internal Transfers were found. '
                    'Select the correct Internal Transfer in the field and '
                    'click Check RM Availability again.'
                ))
            else:
                return self.action_create_internal_transfer()
        else:
            self.internal_transfer_ref.action_assign()

        return {
            'type': 'ir.actions.act_window',
            'name': _('Internal Transfer'),
            'res_model': 'stock.picking',
            'view_mode': 'form',
            'res_id': self.internal_transfer_ref.id,
            'target': 'current',
        }

    def _check_internal_transfer_link(self, transfer_id):
        if not transfer_id:
            return
        transfer = self.env['stock.picking'].browse(transfer_id).exists()
        if not transfer:
            raise UserError(_('The selected Internal Transfer does not exist.'))
        if transfer.picking_type_id.code != 'internal':
            raise UserError(_('The linked document must be an Internal Transfer.'))
        if transfer.company_id != self.company_id:
            raise UserError(_('The Internal Transfer must belong to the same company as the RM Issue.'))
        if transfer.state in ('cancel', 'done'):
            raise UserError(_('A cancelled or completed Internal Transfer cannot be linked.'))

    line_ids = fields.One2many('rm.issue.line', 'rm_issue_id')


    requested_by = fields.Many2one('res.users')
    issued_by = fields.Many2one('res.users')


    # Production confirms receipt of the materials issued by Store.
    production_acknowledged = fields.Boolean(
        string='Production Acknowledged', default=False, readonly=True,
        copy=False, tracking=True,
    )
    production_acknowledged_by = fields.Many2one(
        'res.users', string='Acknowledged By', readonly=True,
        copy=False, tracking=True,
    )
    production_acknowledged_date = fields.Datetime(
        string='Acknowledged On', readonly=True, copy=False, tracking=True,
    )
    can_acknowledge_production = fields.Boolean(
        compute='_compute_can_acknowledge_production',
    )

    # Production feedback about the Store's material issue transaction.
    production_feedback_intime = fields.Selection(
        [('yes', 'Yes'), ('no', 'No')], string='Material Issued Intime',
        copy=False, tracking=True,
    )
    production_feedback_correct = fields.Selection(
        [('yes', 'Yes'), ('no', 'No')], string='Material Issued Correctly',
        copy=False, tracking=True,
    )
    production_feedback_submitted = fields.Boolean(
        string='Production Feedback Submitted', default=False, readonly=True, copy=False, tracking=True,
    )
    production_feedback_by = fields.Many2one(
        'res.users', string='Production Feedback By', readonly=True, copy=False, tracking=True,
    )
    production_feedback_date = fields.Datetime(
        string='Production Feedback On', readonly=True, copy=False, tracking=True,
    )
    can_submit_production_feedback = fields.Boolean(compute='_compute_can_submit_production_feedback')

    @api.depends('state', 'production_feedback_submitted')
    @api.depends_context('uid')
    def _compute_can_submit_production_feedback(self):
        is_production_user = (
            self.env.user.has_group('mrp.group_mrp_user')
            or self.env.user.has_group('base.group_system')
        )
        for rm in self:
            rm.can_submit_production_feedback = bool(
                rm.state == 'issued' and not rm.production_feedback_submitted and is_production_user
            )

    def action_submit_production_feedback(self):
        """Acknowledge RM receipt and submit Production feedback in one step."""
        if not (
            self.env.user.has_group('mrp.group_mrp_user')
            or self.env.user.has_group('base.group_system')
        ):
            raise UserError(_('Only Production users can acknowledge RM receipt and submit feedback.'))

        for rm in self:
            # Serialize submissions so two users cannot submit the same feedback.
            self.env.cr.execute(
                'SELECT id FROM rm_issue WHERE id = %s FOR UPDATE', (rm.id,)
            )
            rm.invalidate_recordset([
                'state', 'production_acknowledged', 'production_feedback_intime',
                'production_feedback_correct', 'production_feedback_submitted',
            ])

            if rm.state != 'issued':
                raise UserError(_('RM receipt can be acknowledged only after the raw materials are issued.'))
            if rm.production_feedback_submitted:
                raise UserError(_('Production feedback has already been submitted.'))
            if not rm.production_feedback_intime or not rm.production_feedback_correct:
                raise UserError(_(
                    'Please select Yes or No for both Intime and Correct before '
                    'acknowledging receipt and submitting feedback.'
                ))

            now = fields.Datetime.now()
            values = {
                'production_feedback_submitted': True,
                'production_feedback_by': self.env.user.id,
                'production_feedback_date': now,
            }
            # Also acknowledge receipt in the same database transaction.
            # Preserve the original acknowledgement audit details for legacy records.
            if not rm.production_acknowledged:
                values.update({
                    'production_acknowledged': True,
                    'production_acknowledged_by': self.env.user.id,
                    'production_acknowledged_date': now,
                })

            # Deliberately bypass write() only for this validated, atomic action;
            # ordinary edits remain subject to the acknowledgement/feedback locks.
            super(RmIssue, rm).write(values)
            rm.message_post(
                body=_(
                    'Production acknowledged receipt of raw materials and submitted '
                    'feedback for RM Issue <b>%s</b>.'
                ) % rm.name,
                subtype_xmlid='mail.mt_comment',
            )
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    @api.depends('state', 'production_acknowledged')
    @api.depends_context('uid')
    def _compute_can_acknowledge_production(self):
        is_production_user = (
            self.env.user.has_group('mrp.group_mrp_user')
            or self.env.user.has_group('base.group_system')
        )
        for rm in self:
            rm.can_acknowledge_production = bool(
                rm.state == 'issued'
                and not rm.production_acknowledged
                and is_production_user
            )

    def action_acknowledge_production(self):
        if not (
            self.env.user.has_group('mrp.group_mrp_user')
            or self.env.user.has_group('base.group_system')
        ):
            raise UserError(_('Only Production users can acknowledge receipt of raw materials.'))

        for rm in self:
            # Lock the row so two simultaneous clicks cannot acknowledge twice.
            self.env.cr.execute(
                'SELECT id FROM rm_issue WHERE id = %s FOR UPDATE', (rm.id,)
            )
            rm.invalidate_recordset(['state', 'production_acknowledged'])

            if rm.state != 'issued':
                raise UserError(_('Raw materials can be acknowledged only after they are issued.'))
            if rm.production_acknowledged:
                raise UserError(_('This RM Issue has already been acknowledged.'))

            # Bypass write() only for this controlled acknowledgement action.
            super(RmIssue, rm).write({
                'production_acknowledged': True,
                'production_acknowledged_by': self.env.user.id,
                'production_acknowledged_date': fields.Datetime.now(),
            })
            rm.message_post(
                body=_('Production acknowledged receipt of raw materials for RM Issue <b>%s</b>.') % rm.name,
                subtype_xmlid='mail.mt_comment',
            )
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def write(self, vals):
        # Acknowledgement audit fields can only be set by the button action.
        acknowledgement_fields = {
            'production_acknowledged',
            'production_acknowledged_by',
            'production_acknowledged_date',
        }
        if acknowledgement_fields.intersection(vals):
            raise UserError(_('Production acknowledgement can only be recorded using the Acknowledge RM Receipt button.'))

        # Keep Production Feedback independent; all other RM Issue changes are
        # blocked after Production confirms receipt.
        feedback_fields = {
            'production_feedback_intime',
            'production_feedback_correct',
            'production_feedback_submitted',
            'production_feedback_by',
            'production_feedback_date',
        }
        # Once acknowledged, only the two feedback answers may still be edited
        # until the combined submission is completed. This also lets legacy
        # records acknowledged with the old button finish their feedback.
        editable_feedback_answers = {
            'production_feedback_intime',
            'production_feedback_correct',
        }
        for rm in self:
            if rm.production_acknowledged:
                if not set(vals).issubset(editable_feedback_answers):
                    raise UserError(
                        _('This RM Issue has been acknowledged and is locked. '
                          'Only the pending Production feedback answers can be completed.')
                    )
                if rm.production_feedback_submitted:
                    raise UserError(_('Submitted Production feedback is locked and cannot be changed.'))
        # Preserve the existing protection for manual Internal Transfer linking.
        if (
            'internal_transfer_ref' in vals
            and not self.env.context.get('skip_internal_transfer_link_check')
        ):
            new_transfer_id = vals.get('internal_transfer_ref') or False
            if new_transfer_id:
                self._check_internal_transfer_link(new_transfer_id)
            changing_transfer = any(
                rm.internal_transfer_ref.id != new_transfer_id for rm in self
            )
            if changing_transfer and not (
                self.env.user.has_group('base.group_system')
                or self.env.user.has_group('stock.group_stock_manager')
            ):
                raise UserError(_(
                    'Only a Store Admin can manually link or change '
                    'the Internal Transfer.'
                ))

        # Preserve the existing Production Feedback permissions and lock.
        if feedback_fields.intersection(vals):
            is_production_user = (
                self.env.user.has_group('mrp.group_mrp_user')
                or self.env.user.has_group('base.group_system')
            )
            if not is_production_user:
                raise UserError(_('Only Production users can change Production feedback.'))
            if any(rm.production_feedback_submitted for rm in self):
                if not self.env.user.has_group('base.group_system'):
                    raise UserError(_(
                        'Submitted Production feedback is locked '
                        'and cannot be changed.'
                    ))

        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        acknowledgement_fields = {
            'production_acknowledged',
            'production_acknowledged_by',
            'production_acknowledged_date',
        }
        for vals in vals_list:
            mo = self.env['mrp.production'].browse(vals.get('mo_id')).exists() if vals.get('mo_id') else self.env['mrp.production']
            if mo and (mo.rm_issue_not_required or mo.rm_issue_requirement != 'required'):
                raise UserError(_('RM Issue can only be created when the Manufacturing Order decision is RM Issue Required.'))
            if acknowledgement_fields.intersection(vals):
                raise UserError(_('Production acknowledgement can only be recorded after issuing the RM.'))
            if vals.get('name', 'New') == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('rm.issue') or 'New'
        return super().create(vals_list)

    def action_mark_requested(self):
        self.ensure_one()
        if not (self.env.user.has_group('mrp.group_mrp_user') or self.env.user.has_group('base.group_system')):
            raise UserError(_('Only Production users can submit RM Issue requests.'))
        self.mo_id._check_rm_function_state()
        if self.mo_id.rm_issue_not_required or self.mo_id.rm_issue_requirement != 'required':
            raise UserError(_('RM Issue is not enabled for this Manufacturing Order.'))
        if not self.line_ids:
            raise UserError(_('Add at least one eligible raw-material line before submitting the request.'))
        if self.state != 'draft':
            raise UserError(_('Only Draft RM Issues can be submitted.'))
        self.state = 'requested'
        self.requested_by = self.env.user
        # Keep the MO-level readiness flag meaningful for the first request.
        # Later requests on an already-running MO must not re-block production.
        if self.mo_id.state == 'confirmed' and self.mo_id.rm_issue_status != 'issued':
            self.mo_id._write_rm_issue_status('requested')
        self.mo_id.message_post(body=_('RM Issue request %s was submitted by %s.') % (self.name, self.env.user.display_name))
        self.env['mail.mail'].sudo().create({
            'subject': 'RM Issue Request for %s' % self.mo_id.name,
            'body_html': '<p>RM Issue request <b>%s</b> was submitted for MO <b>%s</b>. Please review and process it.</p>' % (self.name, self.mo_id.name),
            'email_to': 'store@rsdpolymers.com',
            'email_from': 'production@rsdpolymers.com',
        }).send()

    def action_issue_material(self):
        self._check_store_user()
        for rm in self:
            if rm.mo_id.state not in ('confirmed', 'progress', 'to_close'):
                raise UserError(_('RM can only be issued while the MO is Confirmed, In Progress or To Close.'))
            if rm.state != 'requested':
                raise UserError("RM issue request is not in Requested state.")

            if not rm.internal_transfer_ref:
                raise UserError(
                    "Please create the Internal Transfer before marking the RM Issue as Issued."
                )

            if rm.internal_transfer_ref.state != 'done':
                raise UserError(
                    "The Internal Transfer must be completed before marking Raw Materials as Issued."
                )

            rm.write({
                'state': 'issued',
                'issued_by': self.env.user.id,
            })
            if rm.mo_id and not self.env['rm.issue'].search_count([('mo_id', '=', rm.mo_id.id), ('state', '=', 'requested'), ('id', '!=', rm.id)]):
                rm.mo_id._write_rm_issue_status('issued')

            body = f"""
                <p>Hello Production Team,</p>
                <p>Raw materials have been issued for the following Manufacturing Order:</p>
                <p>
                    <b>MO:</b> {rm.mo_id.name}<br/>
                    <b>Product:</b> {rm.mo_id.product_id.display_name}<br/>
                    <b>Quantity:</b> {rm.mo_id.product_qty}
                </p>
                <p>You may now start production.</p>
            """
            self.env['mail.mail'].sudo().create({
                'subject': f'Raw Material Issued for {rm.mo_id.name}',
                'body_html': body,
                'email_to': 'production@rsdpolymers.com',
                'email_from': 'store@rsdpolymers.com',
            }).send()

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Success',
                'message': 'Raw Materials issued successfully. Production team notified.',
                'type': 'success',
                'sticky': False,
                'next': {'type': 'ir.actions.client', 'tag': 'reload'},
            }
        }

    def action_print_rm_slip(self):
        self.ensure_one()

        # Ensure there is an MO linked before trying to print
        if not self.mo_id:
            raise UserError("There is no Manufacturing Order linked to this RM Issue to print.")

        # Call the existing report, passing the linked mo_id as the target record
        # Note: Replace 'your_module_name' with the actual technical name of the
        # module where the report XML is located (likely 'rm_issue_slip' based on your code).
        return self.env.ref('rsd_production.action_rm_issue_slip').report_action(self.mo_id)

    def action_cancel(self):
        for rm in self:
            if rm.state == 'issued':
                raise UserError(_('An Issued RM Issue cannot be cancelled.'))
            if rm.internal_transfer_ref and rm.internal_transfer_ref.state not in ('cancel', 'done'):
                raise UserError(_(
                    'Cancel the linked Internal Transfer before cancelling RM Issue %s.'
                ) % rm.name)
            rm.state = 'cancelled'
        return True

    def unlink(self):
        for rm in self:
            if rm.internal_transfer_ref or rm.state in ('requested', 'issued'):
                raise UserError(_(
                    'RM Issue %s cannot be deleted after stock processing has started. '
                    'Use Cancel instead.'
                ) % rm.name)
        return super().unlink()

    def action_create_internal_transfer(self):
        self.ensure_one()
        self.mo_id._check_rm_function_state()
        self._check_store_user()

        if self.internal_transfer_ref:
            raise UserError(
                f"Internal Transfer already exists: {self.internal_transfer_ref.name}"
            )

        # Find Internal Transfer Operation Type
        picking_type = self.env['stock.picking.type'].search([
            ('code', '=', 'internal'),
            ('company_id', '=', self.company_id.id)
        ], limit=1)

        if not picking_type:
            raise UserError("No Internal Transfer operation type found.")

        # Create Transfer
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'origin': self.name,
            'company_id': self.company_id.id,
            'location_id': picking_type.default_location_src_id.id,
            'location_dest_id': picking_type.default_location_dest_id.id,
        })

        # Create Move Lines
        for line in self.line_ids:
            self.env['stock.move'].create({
                'name': line.product_id.display_name,
                'product_id': line.product_id.id,
                'product_uom_qty': line.qty,
                'product_uom': line.uom_id.id,
                'location_id': picking.location_id.id,
                'location_dest_id': picking.location_dest_id.id,
                'picking_id': picking.id,
            })

        picking.action_confirm()
        picking.action_assign()
        self.with_context(skip_internal_transfer_link_check=True).write({'internal_transfer_ref': picking.id})

        return {
            'type': 'ir.actions.act_window',
            'name': 'Internal Transfer',
            'res_model': 'stock.picking',
            'view_mode': 'form',
            'res_id': picking.id,
            'target': 'current',
        }
