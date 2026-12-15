from odoo import api, fields, models, _, Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare

class ProductionOutputForm(models.Model):
    _name = 'production.output.form'
    _description = 'Production Output Form'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char(default='New', readonly=True, copy=False, tracking=True)
    production_id = fields.Many2one('mrp.production', required=True, ondelete='restrict', index=True, tracking=True)
    product_id = fields.Many2one(related='production_id.product_id', store=True, readonly=True)
    lot_id = fields.Many2one('stock.lot', string='Batch / Lot', readonly=True)
    production_date = fields.Datetime(readonly=True)
    planned_output_qty = fields.Float(readonly=True)
    actual_output_qty = fields.Float(string='Total Output Received', tracking=True)
    output_uom_id = fields.Many2one('uom.uom', readonly=True)
    raw_line_ids = fields.One2many('production.output.form.raw.line', 'output_form_id', copy=True)
    variance_reason_ids = fields.One2many('production.output.form.variance.reason', 'output_form_id', copy=True)
    extra_material_line_ids = fields.One2many('production.output.form.extra.material.line', 'output_form_id', string='Extra Raw Material Used', copy=True)
    surplus_return_line_ids = fields.One2many('production.output.form.surplus.return.line', 'output_form_id', string='Surplus Raw Material Returned', copy=True)
    return_picking_id = fields.Many2one('stock.picking', string='Primary Surplus Return Transfer', readonly=True, copy=False, tracking=True)
    return_picking_ids = fields.One2many('stock.picking', 'output_form_id', string='Surplus Return Transfers', readonly=True)
    return_transfer_status = fields.Selection([
        ('not_started', 'Not Started'), ('waiting', 'Waiting for Store'), ('done', 'Returned'), ('cancelled', 'Cancelled')
    ], compute='_compute_return_transfer_status', string='Surplus Return Status')
    performance_decision = fields.Selection([
        ('pending', 'Decision Pending'), ('required', 'Performance Request Required'),
        ('not_required', 'Performance Request Not Required'),
    ], default='pending', readonly=True, copy=False, tracking=True)
    performance_decided_by = fields.Many2one('res.users', readonly=True, copy=False)
    performance_decided_on = fields.Datetime(readonly=True, copy=False)
    variance_tracking_enabled = fields.Boolean(readonly=True)
    remarks = fields.Text()
    rejection_reason = fields.Text(readonly=True, tracking=True)
    return_reason = fields.Text(string='Send Back Reason', readonly=True, tracking=True)
    returned_by = fields.Many2one('res.users', string='Returned By', readonly=True, tracking=True)
    returned_on = fields.Datetime(string='Returned On', readonly=True, tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('submitted', 'Submitted'), ('rejected', 'Rejected'), ('returned', 'Returned'),
        ('approved', 'Approved'), ('produced', 'Produced'), ('cancelled', 'Cancelled')
    ], default='draft', required=True, tracking=True, index=True)
    prepared_by = fields.Many2one('res.users', default=lambda self: self.env.user, readonly=True)
    submitted_by = fields.Many2one('res.users', readonly=True)
    submitted_on = fields.Datetime(readonly=True)
    approved_by = fields.Many2one('res.users', readonly=True)
    approved_on = fields.Datetime(readonly=True)
    produced_on = fields.Datetime(readonly=True)
    variance_total = fields.Float(compute='_compute_variance_total', store=True)
    is_locked = fields.Boolean(compute='_compute_is_locked')

    @api.depends('return_picking_id.state', 'return_picking_ids.state')
    def _compute_return_transfer_status(self):
        for rec in self:
            pickings = rec.return_picking_ids
            if not pickings:
                rec.return_transfer_status = 'not_started'
            elif all(p.state == 'cancel' for p in pickings):
                rec.return_transfer_status = 'cancelled'
            elif all(p.state == 'done' for p in pickings):
                rec.return_transfer_status = 'done'
            else:
                rec.return_transfer_status = 'waiting'

    @api.depends('raw_line_ids.variance_qty')
    def _compute_variance_total(self):
        for rec in self:
            rec.variance_total = sum(rec.raw_line_ids.mapped('variance_qty'))

    @api.depends('state')
    def _compute_is_locked(self):
        for rec in self:
            rec.is_locked = rec.state in ('submitted', 'approved', 'produced')

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only Production Supervisors can create Output Forms.'))
        processed_production_ids = set()
        for vals in vals_list:
            mo = self.env['mrp.production'].browse(vals.get('production_id')).exists()
            if not mo:
                raise ValidationError(_('Select a valid Manufacturing Order.'))
            self.env.cr.execute("SELECT id FROM mrp_production WHERE id = %s FOR UPDATE", (mo.id,))
            mo.invalidate_recordset()
            if mo.is_packing_order:
                raise UserError(_('Output Forms are not required for Packing Instructions.'))
            if mo.state not in ('confirmed', 'progress', 'to_close'):
                raise UserError(_(
                    'Only confirmed, in-progress or To Close Manufacturing Orders '
                    'can have an Output Form.'
                ))

            mo._check_output_form_eligibility()
            if mo.id in processed_production_ids or self.sudo().search_count([('production_id', '=', mo.id), ('state', '!=', 'cancelled')]):
                raise UserError(_('An Output Form already exists for this Manufacturing Order.'))
            processed_production_ids.add(mo.id)
            snapshot = self._snapshot_values(mo)
            vals.update(snapshot)
            if not vals.get('extra_material_line_ids'):
                vals['extra_material_line_ids'] = self._extra_material_line_commands(mo)
            # Seed the surplus-return rows from the MO's actual component
            # consumption move lines. Quantities remain user-entered; lots do not.
            if not vals.get('surplus_return_line_ids'):
                vals['surplus_return_line_ids'] = self._surplus_lot_line_commands(mo)
            vals.update({
                'name': self.env['ir.sequence'].next_by_code('production.output.form') or _('New'),
                'state': 'draft',
                'prepared_by': self.env.user.id,
                'submitted_by': False, 'submitted_on': False,
                'approved_by': False, 'approved_on': False, 'produced_on': False,
            })
        return super().create(vals_list)

    @api.model
    def _snapshot_values(self, mo):
        enabled = self.env['ir.config_parameter'].sudo().get_param('rsd_production.enable_rm_consumption_variance_tracking') == 'True'
        lines = []
        for move in mo.move_raw_ids.filtered(lambda m: m.state != 'cancel' and m.product_id):
            # To Consume is the planned component demand; Quantity is the
            # actual consumed quantity recorded on the stock move.
            planned = move.product_uom_qty
            actual = move.quantity
            lines.append(Command.create({
                'product_id': move.product_id.id,
                'planned_qty': planned,
                'actual_qty': actual,
                'variance_qty': actual - planned,
                'uom_id': move.product_uom.id,
                'raw_move_id': move.id,
            }))
        return {
            'lot_id': mo.lot_producing_id.id,
            'production_date': mo.date_start or fields.Datetime.now(),
            'planned_output_qty': mo.product_qty,
            'output_uom_id': mo.product_uom_id.id,
            'variance_tracking_enabled': enabled,
            'raw_line_ids': [Command.clear()] + lines,
        }

    @api.model
    def _extra_material_line_commands(self, mo):
        """Create extra-consumption rows from positive Actual - To Consume variance."""
        quantities = {}
        for move in mo.move_raw_ids.filtered(lambda item: item.state != 'cancel' and item.product_id):
            product = move.product_id
            planned = move.product_uom._compute_quantity(
                move.product_uom_qty, product.uom_id, round=False
            )
            actual = move.product_uom._compute_quantity(
                move.quantity, product.uom_id, round=False
            )
            extra = max(actual - planned, 0.0)
            if extra:
                quantities[product.id] = quantities.get(product.id, 0.0) + extra
        return [Command.create({
            'product_id': product_id,
            'quantity': quantity,
            'uom_id': self.env['product.product'].browse(product_id).uom_id.id,
        }) for product_id, quantity in quantities.items()]

    def _sync_extra_material_lines_from_raw_lines(self):
        """Update the automatically derived extra quantities, retaining remarks."""
        self.ensure_one()
        expected = {}
        for raw in self.raw_line_ids:
            extra = max(raw.actual_qty - raw.planned_qty, 0.0)
            if extra:
                expected[raw.product_id.id] = expected.get(raw.product_id.id, 0.0) + extra
        existing = {line.product_id.id: line for line in self.extra_material_line_ids}
        commands = []
        for product_id, quantity in expected.items():
            line = existing.get(product_id)
            product = self.env['product.product'].browse(product_id)
            if line:
                line.sudo().write({'quantity': quantity, 'uom_id': product.uom_id.id})
            else:
                commands.append(Command.create({
                    'product_id': product_id,
                    'quantity': quantity,
                    'uom_id': product.uom_id.id,
                }))
        if commands:
            super(ProductionOutputForm, self).write({'extra_material_line_ids': commands})

    @api.model
    def _get_mo_surplus_lot_rows(self, mo):
        """Allocate returnable variance across picked component lots.

        To Consume is the planned quantity and stock.move.quantity is actual
        consumption. A positive planned-minus-actual balance is distributed
        across picked lots, up to each lot's picked quantity. Only lots receiving
        a positive returnable allocation are included in the result.
        """
        grouped = {}
        for move in mo.move_raw_ids.filtered(lambda item: item.state != 'cancel' and item.product_id):
            picked_lines = move.move_line_ids.filtered(
                lambda line: line.picked and line.quantity > 0 and line.location_id
            ).sorted(key=lambda line: line.id)
            if not picked_lines:
                continue

            product = move.product_id
            planned = move.product_uom._compute_quantity(
                move.product_uom_qty, product.uom_id, round=False
            )
            actual = move.product_uom._compute_quantity(
                move.quantity, product.uom_id, round=False
            )
            remaining_consumption = max(actual, 0.0)
            # In this workflow the variance (To Consume - actual Quantity) is
            # the returnable amount. Do not subtract actual consumption from
            # the picked move-line quantity again: that quantity is the
            # production-issued lot allocation, not the variance basis.
            remaining_returnable = max(planned - actual, 0.0)
            for move_line in picked_lines:
                picked_qty = move_line.product_uom_id._compute_quantity(
                    move_line.quantity, product.uom_id, round=False
                )
                consumed_qty = min(picked_qty, remaining_consumption)
                remaining_consumption = max(remaining_consumption - consumed_qty, 0.0)
                lot_returnable = min(max(picked_qty, 0.0), remaining_returnable)
                remaining_returnable = max(remaining_returnable - lot_returnable, 0.0)
                # Only create a surplus row for a lot that actually receives
                # a positive share of the planned-versus-actual variance.
                if lot_returnable <= 0:
                    continue
                key = (product.id, move_line.lot_id.id or False, move_line.location_id.id)
                row = grouped.setdefault(key, {
                    'picked_qty': 0.0,
                    'consumed_qty': 0.0,
                    'returnable_qty': 0.0,
                })
                row['picked_qty'] += picked_qty
                row['consumed_qty'] += consumed_qty
                row['returnable_qty'] += lot_returnable
        return grouped

    @api.model
    def _surplus_lot_line_commands(self, mo):
        commands = []
        for (product_id, lot_id, source_location_id), quantities in self._get_mo_surplus_lot_rows(mo).items():
            product = self.env['product.product'].browse(product_id)
            commands.append(Command.create({
                'product_id': product_id,
                'lot_id': lot_id,
                'source_location_id': source_location_id,
                'picked_qty': quantities['picked_qty'],
                'consumed_qty': quantities['consumed_qty'],
                'returnable_qty': quantities['returnable_qty'],
                # Returned Qty remains zero until a return transfer is validated.
                'quantity': 0.0,
                'uom_id': product.uom_id.id,
            }))
        return commands

    def _sync_surplus_lot_lines_from_mo(self):
        """Refresh lot rows while preserving entered return quantities."""
        self.ensure_one()
        rows = self._get_mo_surplus_lot_rows(self.production_id)
        existing = {
            (line.product_id.id, line.lot_id.id or False, line.source_location_id.id or False): line
            for line in self.surplus_return_line_ids
        }
        commands = []
        # Remove stale rows for components/lots that no longer have a positive
        # returnable variance. This keeps the tab limited to actual surplus.
        stale_lines = self.surplus_return_line_ids.filtered(
            lambda line: (line.product_id.id, line.lot_id.id or False,
                          line.source_location_id.id or False) not in rows
        )
        if stale_lines:
            stale_lines.unlink()
        for (product_id, lot_id, source_location_id), quantities in rows.items():
            key = (product_id, lot_id, source_location_id)
            line = existing.get(key)
            picked_qty = quantities['picked_qty']
            consumed_qty = quantities['consumed_qty']
            returnable_qty = quantities['returnable_qty']
            if line:
                values = {
                    'picked_qty': picked_qty,
                    'consumed_qty': consumed_qty,
                    'returnable_qty': returnable_qty,
                    'quantity': min(line.quantity, returnable_qty),
                }
                if any(line[field] != value for field, value in values.items()):
                    line.sudo().write(values)
            else:
                product = self.env['product.product'].browse(product_id)
                commands.append(Command.create({
                    'product_id': product_id,
                    'lot_id': lot_id,
                    'source_location_id': source_location_id,
                    'picked_qty': picked_qty,
                    'consumed_qty': consumed_qty,
                    'returnable_qty': returnable_qty,
                    'quantity': 0.0,
                    'uom_id': product.uom_id.id,
                }))
        if commands:
            super(ProductionOutputForm, self).write({'surplus_return_line_ids': commands})
        return len(rows)

    def action_refresh_surplus_lot_lines(self):
        self.ensure_one()
        if self.state not in ('draft', 'rejected', 'returned'):
            raise UserError(_('MO consumption lots can only be refreshed before Output Form submission.'))
        if self.return_picking_ids.filtered(lambda p: p.state != 'cancel'):
            raise UserError(_('Cancel the existing surplus return transfers before refreshing their lot lines.'))
        count = self._sync_surplus_lot_lines_from_mo()
        if not count:
            raise UserError(_(
                'No picked component lots were found on this Manufacturing Order yet. '
                'Pick the MO components, then refresh again.'
            ))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('MO Lots Refreshed'),
                'message': _('%s product/lot rows are now available in Surplus Raw Material Returned.') % count,
                'type': 'success',
                'sticky': False,
            },
        }

    def _check_coordinator(self):
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only Production Supervisors can prepare Output Forms.'))

    def write(self, vals):
        supervisor_or_admin = self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')
        coordinator = self.env.user.has_group('rsd_production.group_production_output_coordinator')
        workflow_only = {'state', 'approved_by', 'approved_on', 'produced_on', 'submitted_by', 'submitted_on', 'return_reason', 'returned_by', 'returned_on'}
        if not supervisor_or_admin and not coordinator:
            raise AccessError(_('Only Production Supervisors or Production Co-Ordinators may modify Output Forms.'))
        if coordinator and not supervisor_or_admin and (set(vals) - workflow_only):
            raise AccessError(_('Production Co-Ordinator cannot edit Output Form details.'))
        workflow_fields = {
            'state', 'return_picking_id', 'performance_decision', 'performance_test_id',
            'performance_decided_by', 'performance_decided_on',
        }
        if workflow_fields.intersection(vals):
            raise AccessError(_('Output Form workflow fields can only be changed through workflow buttons.'))
        protected = {
            'production_id', 'lot_id', 'production_date', 'planned_output_qty',
            'actual_output_qty', 'output_uom_id', 'raw_line_ids', 'extra_material_line_ids',
            'surplus_return_line_ids', 'return_picking_id', 'performance_decision',
            'performance_test_id', 'state', 'approved_by', 'approved_on', 'produced_on',
            'submitted_by', 'submitted_on', 'prepared_by', 'name', 'return_reason',
            'returned_by', 'returned_on',
        }
        for rec in self:
            if rec.state in ('submitted', 'approved', 'produced') and protected.intersection(vals):
                raise UserError(_('This Output Form is locked. Use the authorized workflow actions.'))
            if 'state' in vals:
                raise AccessError(_('Output Form status can only be changed through its workflow buttons.'))
            if rec.state not in ('draft', 'rejected', 'returned') and any(k in vals for k in ('remarks', 'variance_reason_ids')):
                raise UserError(_('This Output Form is locked.'))
        return super().write(vals)

    def action_submit(self):
        self._check_coordinator()
        for rec in self:
            if rec.state not in ('draft', 'rejected', 'returned'):
                raise UserError(_('Only Draft, Rejected or Returned Output Forms can be submitted.'))
            rec.production_id._check_output_form_eligibility()
            if rec.production_id.production_tracking_state == 'not_started':
                raise UserError(_('Start Production before submitting the Output Form.'))
            # A surplus return transfer must be CREATED before submission,
            # but Store validation is not required. Waiting/Ready/Done transfers
            # are all acceptable; only missing or cancelled transfers block.
            positive_surplus = rec.surplus_return_line_ids.filtered(lambda line: line.quantity > 0)
            if positive_surplus:
                linked_pickings = rec.return_picking_id | rec.return_picking_ids
                if 'output_form_id' in self.env['stock.picking']._fields:
                    linked_pickings |= self.env['stock.picking'].search([
                        ('output_form_id', '=', rec.id),
                    ])
                active_pickings = linked_pickings.filtered(lambda picking: picking.state != 'cancel')
                if not active_pickings:
                    raise UserError(_(
                        'Create the Surplus Raw Material Return transfer before submitting the Output Form. '
                        'The transfer does not need to be validated by Store yet.'
                    ))

            # Refresh stock-move consumption snapshot without overwriting the
            # manually entered Total Output Received.
            snapshot = rec._snapshot_values(rec.production_id)
            rec.write(snapshot)
            rec._sync_extra_material_lines_from_raw_lines()
            rec._sync_surplus_lot_lines_from_mo()
            if rec.actual_output_qty <= 0:
                raise ValidationError(_('The Manufacturing Order must have a Total Output Received quantity before submitting the Output Form.'))

            if rec.variance_tracking_enabled:
                require_reason = (
                        self.env['ir.config_parameter'].sudo().get_param(
                            'rsd_production.require_rm_consumption_variance_reason',
                            'True'
                        ) == 'True'
                )

                if require_reason:
                    for raw_line in rec.raw_line_ids:
                        # Additional consumption exists only when Actual > Planned.
                        additional_qty = max(
                            raw_line.actual_qty - raw_line.planned_qty,
                            0.0
                        )

                        if additional_qty <= 0:
                            continue

                        explained = sum(
                            rec.variance_reason_ids.filtered(
                                lambda reason: reason.product_id == raw_line.product_id
                            ).mapped('quantity')
                        )

                        if explained + 1e-6 < additional_qty:
                            raise ValidationError(_(
                                'Provide quantity-wise reasons covering the additional '
                                'consumption of %(product)s. Additional quantity: %(qty)s'
                            ) % {
                                                      'product': raw_line.product_id.display_name,
                                                      'qty': additional_qty,
                                                  })

            # Submitting the Output Form ends production tracking.
            mo = rec.production_id
            if mo.production_tracking_state == 'in_progress':
                mo._check_production_tracking_authority()
                mo._write_production_tracking_values({
                    'production_tracking_state': 'completed',
                    'production_ended_on': fields.Datetime.now(),
                    'production_ended_by': self.env.user.id,
                })
                mo.message_post(body=_('Production tracking completed automatically on Output Form submission by %s.') % self.env.user.display_name)
            elif mo.production_tracking_state != 'completed':
                raise UserError(_('Production tracking must be started before submitting the Output Form.'))

            super(ProductionOutputForm, rec).write({
                'state': 'submitted',
                'submitted_by': self.env.user.id,
                'submitted_on': fields.Datetime.now(),
                'rejection_reason': False,
            })
            rec.message_post(body=_('Output Form submitted for Production Coordinator approval. The Manufacturing Order remains locked.'))
        return True

    def action_create_surplus_return_transfer(self):
        self.ensure_one()
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only a Production Supervisor or System Administrator can create the surplus return transfer.'))
        if self.state not in ('draft', 'rejected', 'returned'):
            raise UserError(_('Surplus material must be returned before the Output Form is submitted.'))
        self.env.cr.execute('SELECT id FROM production_output_form WHERE id = %s FOR UPDATE', (self.id,))
        self.invalidate_recordset(['return_picking_id', 'return_picking_ids'])
        if self.return_picking_ids.filtered(lambda p: p.state != 'cancel'):
            raise UserError(_('Cancel all existing Surplus Raw Material Return transfers before creating them again.'))
        self._sync_surplus_lot_lines_from_mo()
        lines = self.surplus_return_line_ids.filtered(lambda line: line.quantity > 0)
        if not lines:
            raise UserError(_('Enter a return quantity greater than zero for at least one product.'))

        company = self.production_id.company_id
        Location = self.env['stock.location']
        Quant = self.env['stock.quant']
        planned_product_ids = set(self.raw_line_ids.mapped('product_id').ids) | set(self.extra_material_line_ids.mapped('product_id').ids)
        for line in lines:
            source = line.source_location_id
            destination = line.destination_location_id
            if (
                not source
                or source.usage not in ('internal', 'production')
                or (source.company_id and source.company_id != company)
                or not destination
                or destination.usage != 'internal'
                or (destination.company_id and destination.company_id != company)
            ):
                raise UserError(_(
                    'Every surplus line must have a valid Production/Internal Source Location '
                    'and an Internal Destination Location for this company.'
                ))
            if source == destination:
                raise UserError(_('Source and Destination Locations must be different for %s.') % line.product_id.display_name)
            if line.product_id.id not in planned_product_ids:
                raise ValidationError(_('%s is not a planned Raw Material on this Manufacturing Order.') % line.product_id.display_name)
            if line.uom_id.category_id != line.product_id.uom_id.category_id:
                raise ValidationError(_('The return unit of measure is incompatible with %s.') % line.product_id.display_name)
            if line.product_id.tracking != 'none' and not line.lot_id:
                raise ValidationError(_('No consumed lot was found on the Manufacturing Order for tracked product %s.') % line.product_id.display_name)
            if line.lot_id and line.lot_id.product_id != line.product_id:
                raise ValidationError(_('The selected MO consumption lot does not belong to %s.') % line.product_id.display_name)
            max_return = line.returnable_qty
            if float_compare(line.quantity, max_return, precision_rounding=line.uom_id.rounding) > 0:
                raise ValidationError(_('The return quantity for %(product)s / lot %(lot)s cannot exceed the calculated Returnable Qty (%(qty)s %(uom)s).') % {'product': line.product_id.display_name, 'lot': line.lot_id.name if line.lot_id else _('Untracked'), 'qty': max_return, 'uom': line.uom_id.name})
            available = Quant._get_available_quantity(line.product_id, source, lot_id=line.lot_id or False, strict=True)
            available_in_line_uom = line.product_id.uom_id._compute_quantity(available, line.uom_id, round=False)
            if float_compare(line.quantity, available_in_line_uom, precision_rounding=line.uom_id.rounding) > 0:
                raise UserError(_('Insufficient stock at %(location)s for %(product)s / lot %(lot)s. Available: %(available)s %(uom)s; requested: %(requested)s.') % {'location': source.complete_name, 'product': line.product_id.display_name, 'lot': line.lot_id.name if line.lot_id else _('Untracked'), 'available': available_in_line_uom, 'uom': line.uom_id.name, 'requested': line.quantity})

        # One Output Form always creates exactly one internal picking. The picking
        # header uses the first line's locations; each stock move carries its own
        # source and destination locations.
        first_line = lines[0]
        picking_type = self.env['stock.picking.type'].search([
            ('code', '=', 'internal'), ('company_id', '=', company.id),
        ], order='sequence, id', limit=1)
        if not picking_type:
            raise UserError(_('No Internal Transfer operation type was found for this company.'))

        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'origin': self.name,
            'company_id': company.id,
            'location_id': first_line.source_location_id.id,
            'location_dest_id': first_line.destination_location_id.id,
        })

        for line in lines:
            move = self.env['stock.move'].create({
                'name': '%s - %s - %s' % (
                    self.name,
                    line.product_id.display_name,
                    line.lot_id.name if line.lot_id else _('Untracked'),
                ),
                'product_id': line.product_id.id,
                'product_uom_qty': line.quantity,
                'product_uom': line.uom_id.id,
                'location_id': line.source_location_id.id,
                'location_dest_id': line.destination_location_id.id,
                'picking_id': picking.id,
                'company_id': company.id,
            })
            if line.lot_id:
                if 'lot_ids' not in move._fields:
                    raise UserError(_('This Odoo database does not support lot-specific stock move assignment.'))
                move.write({'lot_ids': [Command.set([line.lot_id.id])]})

        picking._link_output_form_workflow(self)
        self.env.cr.execute(
            'UPDATE production_output_form SET return_picking_id = %s WHERE id = %s',
            (picking.id, self.id),
        )
        self.invalidate_recordset(['return_picking_id', 'return_picking_ids', 'return_transfer_status'])
        picking.action_confirm()
        picking.action_assign()
        self.message_post(body=_('One surplus material return transfer was created for %s product/lot line(s).') % len(lines))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Surplus Material Return Transfer'),
            'res_model': 'stock.picking',
            'view_mode': 'form',
            'res_id': picking.id,
            'target': 'current',
        }

    def action_request_performance_test(self):
        self.ensure_one()
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only a Production Supervisor or System Administrator can request a Performance Test.'))
        if self.state not in ('submitted', 'approved', 'produced'):
            raise UserError(_('A Performance Request can only be made after the Output Form is submitted.'))
        self.env.cr.execute('SELECT id FROM production_output_form WHERE id = %s FOR UPDATE', (self.id,))
        self.invalidate_recordset(['performance_decision', 'performance_test_id'])
        if self.performance_decision != 'pending':
            raise UserError(_('The Performance Request decision has already been made.'))
        # Set the decision first in the same transaction. The Performance Test
        # model verifies that its creation originated from this Output Form.
        super(ProductionOutputForm, self).write({
            'performance_decision': 'required',
            'performance_decided_by': self.env.user.id,
            'performance_decided_on': fields.Datetime.now(),
        })
        Test = self.env['rsd.quality.stage.test'].sudo()
        test = Test.search([
            ('production_id', '=', self.production_id.id),
            ('test_kind', '=', 'performance'),
        ], order='id desc', limit=1)
        if not test:
            template = self.env['rsd.quality.spec.template'].search([
                ('product_id', '=', self.product_id.id),
                ('test_kind', '=', 'performance'),
                ('active', '=', True),
                ('company_id', 'in', [False, self.production_id.company_id.id]),
            ], limit=1)
            test = Test.create({
                'production_id': self.production_id.id,
                'test_kind': 'performance',
                'template_id': template.id if template else False,
                'lot_id': self.lot_id.id or self.production_id.lot_producing_id.id or False,
            })
        super(ProductionOutputForm, self).write({'performance_test_id': test.id})
        self.message_post(body=_('Performance Test %s was requested from the Output Form.') % test.name)
        return {'type': 'ir.actions.act_window', 'res_model': 'rsd.quality.stage.test', 'view_mode': 'form', 'res_id': test.id, 'target': 'current'}

    def action_skip_performance_test(self):
        self.ensure_one()
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only a Production Supervisor or System Administrator can decide to skip the Performance Test.'))
        if self.state not in ('submitted', 'approved', 'produced'):
            raise UserError(_('The Performance Request decision is available only after Output Form submission.'))
        self.env.cr.execute('SELECT id FROM production_output_form WHERE id = %s FOR UPDATE', (self.id,))
        self.invalidate_recordset(['performance_decision'])
        if self.performance_decision != 'pending':
            raise UserError(_('The Performance Request decision has already been made.'))
        super(ProductionOutputForm, self).write({
            'performance_decision': 'not_required',
            'performance_decided_by': self.env.user.id,
            'performance_decided_on': fields.Datetime.now(),
        })
        self.message_post(body=_('Performance Test marked as Not Required from the Output Form.'))
        return True

    def action_approve(self):
        if not (self.env.user.has_group('rsd_production.group_production_output_coordinator') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only a Production Co-Ordinator or System Administrator can approve Output Forms.'))
        for rec in self:
            if rec.state != 'submitted':
                raise UserError(_('Only submitted Output Forms can be approved.'))
            if rec.performance_decision == 'pending':
                raise UserError(_('Decide whether a Performance Request is required before approving the Output Form.'))
            if rec.submitted_by and rec.submitted_by == self.env.user:
                raise AccessError(_('The user who submitted an Output Form cannot approve the same form.'))
            rec.production_id._check_output_form_eligibility()
            super(ProductionOutputForm, rec).write({'state': 'approved', 'approved_by': self.env.user.id, 'approved_on': fields.Datetime.now()})
            rec.message_post(body=_('Output Form approved. Only an authorised Production Supervisor can now use Produce All.'))
        return True

    def action_reject(self):
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only System Administrators can reject Output Forms.'))
        return {'type': 'ir.actions.act_window', 'name': _('Reject Output Form'), 'res_model': 'production.output.form.reject.wizard', 'view_mode': 'form', 'target': 'new', 'context': {'default_output_form_id': self.id}}

    def action_send_back(self):
        self.ensure_one()
        if not (self.env.user.has_group('rsd_production.group_production_output_coordinator') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only a Production Co-Ordinator or System Administrator can send back an Output Form.'))
        if self.state not in ('submitted', 'approved'):
            raise UserError(_('Only Submitted or Approved Output Forms can be sent back.'))
        if self.production_id.state == 'done':
            raise UserError(_('A produced Manufacturing Order cannot be sent back through the Output Form workflow.'))
        if self.return_picking_ids.filtered(lambda p: p.state != 'cancel'):
            raise UserError(_('Cancel the linked Surplus Return transfer before sending the Output Form back to Production. A validated transfer cannot be reversed through this workflow.'))
        requested_checks = self.production_id.sudo().qc_quality_check_ids.filtered(
            lambda check: check.quality_request_status == 'requested'
        )
        if requested_checks:
            raise UserError(_('This Output Form cannot be sent back after the Quality Request has been submitted. Follow the QA workflow for any required correction.'))
        inspection = False

        if 'qa.manufacturing.inspection' in self.env.registry.models:
            inspection = self.env['qa.manufacturing.inspection'].sudo().search(
                [('production_id', '=', self.production_id.id)], limit=1
            )
        # QA must not have started its post-production review. Pending is the
        # only safe state; rejected/rework/under_review/verified mean QA engaged.
        if inspection and inspection.state != 'pending':
            raise UserError(_(
                'This Output Form cannot be sent back because QA Inspection is already %s. '
                'Contact QA to follow the controlled QA workflow.'
            ) % dict(inspection._fields['state'].selection).get(inspection.state, inspection.state))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Send Back Output Form'),
            'res_model': 'production.output.form.return.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_output_form_id': self.id},
        }

    def _mark_produced_after_completion(self):
        """Internal completion hook called only after standard MO completion."""
        if not (self.env.user.has_group('rsd_production.group_unloading_request_supervisor') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only an authorised Production Supervisor or System Administrator can finalize an Output Form.'))
        for rec in self:
            if rec.state != 'approved' or rec.production_id.state != 'done':
                continue
            super(ProductionOutputForm, rec).write({
                'state': 'produced', 'produced_on': fields.Datetime.now(),
            })
        return True

    def action_cancel(self):
        self._check_coordinator()
        for rec in self:
            if rec.state not in ('draft', 'rejected', 'returned'):
                raise UserError(_('Only Draft, Rejected or Returned Output Forms can be cancelled.'))
            if rec.return_picking_ids.filtered(lambda p: p.state != 'cancel'):
                raise UserError(_('Cancel the linked Surplus Return transfer before cancelling the Output Form.'))
            super(ProductionOutputForm, rec).write({'state': 'cancelled'})
        return True

    def action_refresh_snapshot(self):
        self._check_coordinator()
        for rec in self:
            if rec.state not in ('draft', 'rejected', 'returned'):
                raise UserError(_('Snapshot can only be refreshed before submission.'))
            rec.write(rec._snapshot_values(rec.production_id))
        return True

    def unlink(self):
        if any(rec.state in ('submitted', 'approved', 'produced', 'returned') for rec in self):
            raise UserError(_('Submitted, approved, produced or returned Output Forms cannot be deleted.'))
        return super().unlink()


class ProductionOutputFormExtraMaterialLine(models.Model):
    _name = 'production.output.form.extra.material.line'
    _description = 'Extra Raw Material Used on Output Form'

    output_form_id = fields.Many2one('production.output.form', required=True, ondelete='cascade', index=True)
    product_id = fields.Many2one('product.product', required=True)
    quantity = fields.Float(required=True, default=0.0)
    uom_id = fields.Many2one('uom.uom', required=True)
    remarks = fields.Char()

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            self.uom_id = self.product_id.uom_id

    @api.constrains('output_form_id', 'product_id')
    def _check_unique_product(self):
        for line in self:
            if line.output_form_id and line.product_id and self.search_count([
                ('id', '!=', line.id),
                ('output_form_id', '=', line.output_form_id.id),
                ('product_id', '=', line.product_id.id),
            ]):
                raise ValidationError(_('A product can only appear once in this Output Form section.'))

    @api.constrains('quantity', 'product_id', 'uom_id')
    def _check_values(self):
        for line in self:
            if line.quantity < 0:
                raise ValidationError(_('Extra Raw Material quantity cannot be negative.'))
            if line.uom_id and line.product_id and line.uom_id.category_id != line.product_id.uom_id.category_id:
                raise ValidationError(_('The unit of measure is incompatible with %s.') % line.product_id.display_name)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            form = self.env['production.output.form'].browse(vals.get('output_form_id'))
            if not form or form.state not in ('draft', 'rejected', 'returned'):
                raise UserError(_('Extra Raw Material lines can only be added before Output Form submission.'))
        return super().create(vals_list)

    def write(self, vals):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') for line in self):
            raise UserError(_('Extra Raw Material lines cannot be changed after Output Form submission.'))
        return super().write(vals)

    def unlink(self):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') for line in self):
            raise UserError(_('Extra Raw Material lines cannot be deleted after Output Form submission.'))
        return super().unlink()


class ProductionOutputFormSurplusReturnLine(models.Model):
    _name = 'production.output.form.surplus.return.line'
    _description = 'Surplus Raw Material Return Line on Output Form'

    output_form_id = fields.Many2one('production.output.form', required=True, ondelete='cascade', index=True)
    product_id = fields.Many2one('product.product', required=True, readonly=True)
    lot_id = fields.Many2one('stock.lot', string='MO Consumption Lot', readonly=True, ondelete='restrict')
    source_location_id = fields.Many2one('stock.location', string='Source Location', readonly=True)
    company_id = fields.Many2one(related='output_form_id.production_id.company_id', store=True, readonly=True)
    destination_location_id = fields.Many2one('stock.location', string='Destination Location', domain="[('usage', '=', 'internal'), '|', ('company_id', '=', False), ('company_id', '=', company_id)]")
    picked_qty = fields.Float(string='Picked Qty', readonly=True)
    consumed_qty = fields.Float(string='Actual Consumed Qty', readonly=True)
    returnable_qty = fields.Float(string='Returnable Qty', readonly=True)
    quantity = fields.Float(string='Returned Qty', required=True, default=0.0)
    uom_id = fields.Many2one('uom.uom', required=True, readonly=True)

    @api.constrains('output_form_id', 'product_id', 'lot_id')
    def _check_unique_product_lot(self):
        for line in self:
            if line.output_form_id and line.product_id and self.search_count([
                ('id', '!=', line.id),
                ('output_form_id', '=', line.output_form_id.id),
                ('product_id', '=', line.product_id.id),
                ('lot_id', '=', line.lot_id.id or False),
            ]):
                raise ValidationError(_('A product/lot combination can only appear once in this Output Form section.'))

    @api.constrains('quantity', 'returnable_qty', 'product_id', 'uom_id')
    def _check_values(self):
        for line in self:
            if line.quantity < 0:
                raise ValidationError(_('Surplus return quantity cannot be negative.'))
            max_return = line.returnable_qty
            if float_compare(line.quantity, max_return, precision_rounding=line.uom_id.rounding if line.uom_id else 0.01) > 0:
                raise ValidationError(_(
                    'Returned quantity cannot exceed the calculated Returnable Qty (%s).'
                ) % max_return)
            if line.uom_id and line.product_id and line.uom_id.category_id != line.product_id.uom_id.category_id:
                raise ValidationError(_('The unit of measure is incompatible with %s.') % line.product_id.display_name)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            form = self.env['production.output.form'].browse(vals.get('output_form_id'))
            if not form or form.state not in ('draft', 'rejected', 'returned') or form.return_picking_ids.filtered(lambda p: p.state != 'cancel'):
                raise UserError(_('Surplus return lines can only be added before submission and before creating the transfer.'))
        return super().create(vals_list)

    def write(self, vals):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') or line.output_form_id.return_picking_ids.filtered(lambda p: p.state != 'cancel') for line in self):
            raise UserError(_('Surplus return lines cannot be changed after the transfer is created or Output Form is submitted.'))
        return super().write(vals)

    def unlink(self):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') or line.output_form_id.return_picking_ids.filtered(lambda p: p.state != 'cancel') for line in self):
            raise UserError(_('Surplus return lines cannot be deleted after the transfer is created or Output Form is submitted.'))
        return super().unlink()


class ProductionOutputFormRawLine(models.Model):
    _name = 'production.output.form.raw.line'
    _description = 'Output Form Raw Material Snapshot'
    _order = 'id'

    output_form_id = fields.Many2one('production.output.form', required=True, ondelete='cascade')
    raw_move_id = fields.Many2one('stock.move', readonly=True, ondelete='restrict')
    product_id = fields.Many2one('product.product', required=True, readonly=True)
    planned_qty = fields.Float(readonly=True)
    actual_qty = fields.Float(readonly=True)
    variance_qty = fields.Float(readonly=True)
    uom_id = fields.Many2one('uom.uom', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            form = self.env['production.output.form'].browse(vals.get('output_form_id'))
            if form and form.state not in ('draft', 'rejected', 'returned'):
                raise UserError(_('Raw material snapshots cannot be changed after submission.'))
        return super().create(vals_list)

    def write(self, vals):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') for line in self):
            raise UserError(_('Raw material snapshots cannot be changed after submission.'))
        return super().write(vals)

    def unlink(self):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') for line in self):
            raise UserError(_('Raw material snapshots cannot be deleted after submission.'))
        return super().unlink()


class ProductionOutputFormVarianceReason(models.Model):
    _name = 'production.output.form.variance.reason'
    _description = 'Output Form Consumption Variance Reason'

    output_form_id = fields.Many2one('production.output.form', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', required=True)
    quantity = fields.Float(required=True)
    reason = fields.Text(required=True)
    uom_id = fields.Many2one('uom.uom')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            form = self.env['production.output.form'].browse(vals.get('output_form_id'))
            if form and form.state not in ('draft', 'rejected', 'returned'):
                raise UserError(_('Variance reasons cannot be changed after submission.'))
        return super().create(vals_list)

    def write(self, vals):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') for line in self):
            raise UserError(_('Variance reasons cannot be changed after submission.'))
        return super().write(vals)

    def unlink(self):
        if any(line.output_form_id.state not in ('draft', 'rejected', 'returned') for line in self):
            raise UserError(_('Variance reasons cannot be deleted after submission.'))
        return super().unlink()


class ProductionOutputFormRejectWizard(models.TransientModel):
    _name = 'production.output.form.reject.wizard'
    _description = 'Reject Production Output Form'

    output_form_id = fields.Many2one('production.output.form', required=True, readonly=True)
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only System Administrators can reject Output Forms.'))
        if not (self.reason or '').strip():
            raise ValidationError(_('A rejection reason is required.'))
        form = self.output_form_id
        if form.state != 'submitted':
            raise UserError(_('Only a submitted Output Form can be rejected.'))
        if form.return_picking_ids.filtered(lambda p: p.state != 'cancel'):
            raise UserError(_('Cancel the linked Surplus Return transfer before rejecting the Output Form.'))
        if form.production_id.sudo().qc_quality_check_ids.filtered(lambda check: check.quality_request_status == 'requested'):
            raise UserError(_('The Output Form cannot be rejected after the Quality Request has been submitted. Follow the QA workflow for any required correction.'))
        super(ProductionOutputForm, form).write({
            'state': 'rejected', 'rejection_reason': self.reason,
            'submitted_by': False, 'submitted_on': False,
        })
        form.message_post(body=_('Rejected. Reason: %s. Lock released for Production Supervisor corrections.') % self.reason)
        return {'type': 'ir.actions.act_window', 'res_model': 'production.output.form', 'view_mode': 'form', 'res_id': form.id, 'target': 'current'}


class ProductionOutputFormReturnWizard(models.TransientModel):
    _name = 'production.output.form.return.wizard'
    _description = 'Send Back Production Output Form'

    output_form_id = fields.Many2one('production.output.form', required=True, readonly=True)
    reason = fields.Text(string='Reason for Sending Back', required=True)

    def action_confirm(self):
        self.ensure_one()
        if not (self.env.user.has_group('rsd_production.group_production_output_coordinator') or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only a Production Co-Ordinator or System Administrator can send back an Output Form.'))
        reason = (self.reason or '').strip()
        if not reason:
            raise ValidationError(_('A reason is required when sending an Output Form back.'))
        form = self.output_form_id
        if form.state not in ('submitted', 'approved'):
            raise UserError(_('Only Submitted or Approved Output Forms can be sent back.'))
        if form.production_id.state == 'done':
            raise UserError(_('A produced Manufacturing Order cannot be sent back.'))
        inspection = False

        if 'qa.manufacturing.inspection' in self.env.registry.models:
            inspection = self.env['qa.manufacturing.inspection'].sudo().search(
                [('production_id', '=', form.production_id.id)], limit=1
            )
        if inspection and inspection.state != 'pending':
            raise UserError(_(
                'QA Inspection has already moved to %s. The Output Form cannot be sent back.'
            ) % dict(inspection._fields['state'].selection).get(inspection.state, inspection.state))
        values = {
            'state': 'returned',
            'return_reason': reason,
            'returned_by': self.env.user.id,
            'returned_on': fields.Datetime.now(),
            'approved_by': False,
            'approved_on': False,
        }
        # Use the model's workflow-controlled write path; the wizard is the
        # only exposed transition and validates manager permissions above.
        super(ProductionOutputForm, form).write(values)
        form.message_post(body=_(
            'Output Form sent back to Production by %s. Reason: %s. '
            'The Manufacturing Order is unlocked for correction.'
        ) % (self.env.user.display_name, reason))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'production.output.form',
            'view_mode': 'form',
            'res_id': form.id,
            'target': 'current',
        }