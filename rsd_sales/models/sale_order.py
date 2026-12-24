# -*- coding: utf-8 -*-

from odoo import models, fields, _, api
from odoo.exceptions import UserError
import logging

_logger = logging.getLogger(__name__)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # -------------------------------------------------------------------------
    # SALES / DELIVERY INFORMATION
    # -------------------------------------------------------------------------

    all_in_stock = fields.Boolean(
        string="All Products in Stock",
        compute='_compute_all_in_stock',
        store=True,
    )

    delivery_terms = fields.Text(
        string="Terms of Delivery"
    )

    dispatch_through = fields.Char(
        string="Dispatched Through"
    )

    special_instructions = fields.Text(
        string="Special Instructions"
    )

    delivery_acknowledgement_ids = fields.One2many(
        comodel_name='sale.delivery.acknowledgement',
        inverse_name='sale_order_id',
        string='Delivery Acknowledgements',
        copy=False,
    )

    # -------------------------------------------------------------------------
    # SALES ORDER APPROVAL WORKFLOW
    # -------------------------------------------------------------------------

    approval_state = fields.Selection([
        ('draft', 'Draft'),
        ('send_for_checking', 'Send for Checking'),
        ('checked', 'Checked'),
        ('send_for_approval', 'Send for Approval'),
        ('approved', 'Approved'),
    ], default='draft', tracking=True)

    approval_manager_id = fields.Many2one(
        'res.users',
        string="Sales Manager",
        tracking=True,
    )

    checker_id = fields.Many2one(
        'res.users',
        string="Sales Executive-BD (Checker)",
        tracking=True,
    )

    is_sales_manager = fields.Boolean(
        compute="_compute_is_sales_manager",
        store=False,
    )

    rejection_remarks = fields.Text(
        string="Rejection Remarks"
    )

    # -------------------------------------------------------------------------
    # STORE / PACKED FG WORKFLOW
    # -------------------------------------------------------------------------

    is_fully_in_stock = fields.Boolean(
        string="Is Fully In Stock",
        compute="_compute_stock_status",
    )

    has_stock_shortage = fields.Boolean(
        string="Has Stock Shortage",
        compute="_compute_stock_status",
    )



    # -------------------------------------------------------------------------
    # PRODUCTION DEPARTMENT VISIBILITY
    # -------------------------------------------------------------------------
    #
    # This is retained because the current Sales Order XML uses this field
    # to control visibility of some fields/buttons for Production users.
    #
    # It does NOT control the Production Request workflow itself.
    # Production Request remains in rsd_production.
    # -------------------------------------------------------------------------

    is_production_user_by_dept = fields.Boolean(
        string="Is Production User (by Department)",
        compute='_compute_is_production_user_by_dept',
        store=False,
        help=(
            "Indicates if the current user is in the Production or "
            "Manufacturing department."
        ),
    )

    # =========================================================================
    # PRODUCTION USER BY DEPARTMENT
    # =========================================================================

    @api.depends('user_id.employee_id.department_id')
    def _compute_is_production_user_by_dept(self):
        for record in self:
            user = self.env.user

            employee = user.employee_id

            department_name = (
                employee.department_id.name.strip().lower()
                if employee and employee.department_id
                else ''
            )

            record.is_production_user_by_dept = department_name in (
                'production',
                'manufacturing',
            )

    # =========================================================================
    # SALES MANAGER
    # =========================================================================

    def _compute_is_sales_manager(self):
        is_manager = self.env.user.has_group(
            'rsd_sales.group_sale_approver'
        )

        for rec in self:
            rec.is_sales_manager = is_manager

    # =========================================================================
    # STOCK STATUS
    # =========================================================================

    @api.depends(
        'order_line.product_uom_qty',
        'order_line.product_id',
        'state',
        'approval_state',
    )
    def _compute_stock_status(self):
        """
        Check live Packed - FG availability for the Sales Order.

        This is informational/store-side stock checking only.
        It does NOT block Sales Manager approval.
        """

        packed_loc = self.env['stock.location'].search(
            [('name', '=', 'Packed - FG')],
            limit=1,
        )

        for order in self:

            # Only relevant for normal Odoo Sales Order states.
            if (
                order.state not in ('draft', 'sent', 'sale')
                or not order.order_line
            ):
                order.is_fully_in_stock = False
                order.has_stock_shortage = False
                continue

            all_in_stock = True
            has_storable_lines = False

            for line in order.order_line:

                if (
                    not line.display_type
                    and line.product_id.type == 'consu'
                    and line.product_id.is_storable
                ):
                    has_storable_lines = True

                    if packed_loc:
                        live_qty = (
                            self.env['stock.quant']
                            ._get_available_quantity(
                                line.product_id,
                                packed_loc,
                            )
                        )
                    else:
                        live_qty = 0.0

                    remaining_qty = max(
                        line.product_uom_qty - line.qty_delivered,
                        0.0,
                    )

                    if live_qty < remaining_qty:
                        all_in_stock = False
                        break

            if has_storable_lines:
                order.is_fully_in_stock = all_in_stock
                order.has_stock_shortage = not all_in_stock
            else:
                order.is_fully_in_stock = False
                order.has_stock_shortage = False

    # =========================================================================
    # ALL PRODUCTS IN STOCK
    # =========================================================================

    @api.depends('order_line.is_out_of_stock')
    def _compute_all_in_stock(self):
        """
        Check whether all Sales Order lines are marked as in stock.
        """
        _logger.info(
            "SALES ORDER: _compute_all_in_stock method triggered."
        )

        for order in self:
            is_out_of_stock = any(
                line.is_out_of_stock
                for line in order.order_line
            )

            order.all_in_stock = not is_out_of_stock

            _logger.info(
                "SALES ORDER: Order %s - All in stock status: %s",
                order.name,
                order.all_in_stock,
            )

    # =========================================================================
    # SALES ORDER CONFIRMATION
    # =========================================================================

    def action_confirm(self):
        for order in self:
            if order.approval_state != 'approved':
                raise UserError(_("Order must be approved first."))

        result = super().action_confirm()

        # Ensure every outgoing Delivery Order created by confirmation has a
        # Store acknowledgement. The stock.picking create hook may run before
        # sale_id is fully available, so perform this reliable post-confirmation
        # pass once Odoo has generated the pickings and their move links.
        for order in self:
            outgoing_pickings = order.picking_ids.filtered(
                lambda picking: (
                    picking.picking_type_code == 'outgoing'
                    and picking.state not in ('done', 'cancel')
                )
            )
            for picking in outgoing_pickings:
                order._get_or_create_store_acknowledgement(picking)

        return result
    # =========================================================================
    # INVOICE PREPARATION
    # =========================================================================

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()

        # Delivery Order information
        picking = self.picking_ids.filtered(
            lambda p: p.state == 'done'
        )[:1]

        if picking:
            vals.update({
                'delivery_note': picking.name,
                'delivery_date': picking.date_done,
            })

        # Sales Order information
        vals.update({
            'ref': self.client_order_ref or self.name or '',
            'dispatch_through': self.dispatch_through or '',
        })

        return vals

    # =========================================================================
    # SEND FOR APPROVAL
    # =========================================================================

    def action_send_for_approval(self):
        """
        Checker sends the checked Sales Order for Manager approval.

        The Checker selects the Sales Manager through the wizard.
        """
        self.ensure_one()

        if self.approval_state != 'checked':
            raise UserError(
                _("Order must be checked before sending for approval.")
            )

        if not self.order_line:
            raise UserError(
                _(
                    "You cannot send an empty order for approval. "
                    "Please add at least one product line."
                )
            )

        return {
            'name': _('Select Sales Manager'),
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order.approval.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'active_id': self.id,
            },
        }

    # =========================================================================
    # APPROVE ORDER
    # =========================================================================

    def action_approve_order(self):
        """
        Sales Manager approves the Sales Order.

        Approval immediately proceeds to STANDARD ODOO confirmation.
        """

        self.ensure_one()

        if not self.env.user.has_group(
            'rsd_sales.group_sale_approver'
        ):
            raise UserError(
                _(
                    "Only the assigned Sales Manager can "
                    "approve this order."
                )
            )

        if (
            self.approval_manager_id
            and self.env.user.id != self.approval_manager_id.id
        ):
            raise UserError(
                _(
                    "Access Denied: Only %s can approve this order."
                ) % self.approval_manager_id.name
            )

        if self.approval_state != 'send_for_approval':
            raise UserError(
                _("Not waiting for approval.")
            )

        # Mark the custom approval as complete.
        self.approval_state = 'approved'

        # IMPORTANT:
        # This now goes through the standard Odoo Sales Order
        # confirmation workflow.
        self.action_confirm()

        self.message_post(
            body=_(
                "Order approved and confirmed. "
                "Packed FG availability will be handled by Store "
                "after confirmation."
            )
        )

        return True

    # =========================================================================
    # REJECT ORDER
    # =========================================================================

    def action_reject_order(self):
        self.ensure_one()

        if not self.env.user.has_group(
            'rsd_sales.group_sale_approver'
        ):
            raise UserError(
                _(
                    "Only the assigned Sales Manager can "
                    "reject this order."
                )
            )

        if (
            self.approval_manager_id
            and self.env.user.id != self.approval_manager_id.id
        ):
            raise UserError(
                _(
                    "Access Denied: You are not the assigned Sales "
                    "Manager for this order. Only %s can reject it."
                ) % self.approval_manager_id.name
            )

        return {
            'name': _('Reject Order - Provide Remark'),
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order.reject.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'active_id': self.id,
            },
        }

    # =========================================================================
    # SEND FOR CHECKING
    # =========================================================================

    def action_send_for_checking(self):
        self.ensure_one()

        if self.approval_state != 'draft':
            raise UserError(
                _("Order already sent for checking.")
            )

        if not self.order_line:
            raise UserError(
                _("You cannot send an empty order for checking.")
            )

        return {
            'name': _('Select BDO Checker'),
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order.checker.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'active_id': self.id,
            },
        }

    # =========================================================================
    # CHECKER APPROVES CHECKING
    # =========================================================================

    def action_checker_checked(self):
        self.ensure_one()

        if self.env.user != self.checker_id:
            raise UserError(
                _(
                    "Only the assigned Sales Executive can "
                    "mark this order as Checked."
                )
            )

        if self.approval_state != 'send_for_checking':
            raise UserError(
                _("Order is not waiting for checking.")
            )

        self.approval_state = 'checked'

        return True

    # =========================================================================
    # CHECKER REJECT
    # =========================================================================

    def action_checker_reject(self):
        self.ensure_one()

        if self.approval_state != 'send_for_checking':
            raise UserError(
                _("Order is not waiting for checking.")
            )

        if self.env.user != self.checker_id:
            raise UserError(
                _(
                    "Only the assigned Sales Executive can "
                    "reject this order."
                )
            )

        return {
            'name': _('Reject Order'),
            'type': 'ir.actions.act_window',
            'res_model': 'sale.order.checker.reject.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'active_id': self.id,
            },
        }

    def _get_or_create_store_acknowledgement(self, picking):
        """Return the acknowledgement for an open outgoing picking.

        stock.picking.create() normally creates this record. This helper is
        also a safety net for older Delivery Orders without an acknowledgement
        link.
        """
        self.ensure_one()

        acknowledgement = picking.store_acknowledgement_id

        if not acknowledgement:
            acknowledgement = self.env[
                'sale.delivery.acknowledgement'
            ].sudo().search([
                ('picking_id', '=', picking.id),
            ], limit=1)

        # Reuse an existing unlinked acknowledgement before creating another.
        if not acknowledgement:
            orphaned = self.delivery_acknowledgement_ids.filtered(
                lambda ack: not ack.picking_id
            ).sorted('id', reverse=True)
            if orphaned:
                acknowledgement = orphaned[0]

        if not acknowledgement:
            initial_date = picking.scheduled_date or self.commitment_date
            acknowledgement = self.env[
                'sale.delivery.acknowledgement'
            ].sudo().create({
                'sale_order_id': self.id,
                'picking_id': picking.id,
                'event_type': 'confirmation',
                'revised_date': initial_date,
            })

            self.env[
                'sale.delivery.acknowledgement.revision'
            ].sudo().create({
                'acknowledgement_id': acknowledgement.id,
                'picking_id': picking.id,
                'event_type': 'confirmation',
                'revised_date': initial_date,
                'status': 'pending',
            })

            store_group = self.env.ref(
                'rsd_sales.group_store_delivery_acknowledger',
                raise_if_not_found=False,
            )
            logistic_group = self.env.ref(
                'rsd_sales.group_logistic_delivery_acknowledger',
                raise_if_not_found=False,
            )
            groups = store_group | logistic_group
            partner_ids = groups.users.partner_id.ids
            if partner_ids:
                acknowledgement.message_post(
                    body=_(
                        'A Store and Logistic acknowledgement is required '
                        'for Delivery Order %s.'
                    ) % picking.name,
                    partner_ids=partner_ids,
                )

        # Keep both sides of the relationship consistent.
        if not acknowledgement.picking_id:
            acknowledgement.sudo().write({'picking_id': picking.id})

        if picking.store_acknowledgement_id != acknowledgement:
            picking.sudo().write({
                'store_acknowledgement_id': acknowledgement.id,
            })

        # Activities are linked to this Delivery Order, not the shared
        # acknowledgement. This helper is idempotent.
        picking.sudo()._schedule_team_ack_activities()
        return acknowledgement

    def write(self, vals):
        # In this database the Sales Order form uses expected_date as the
        # Expected Date of Receipt. Keep commitment_date as a compatibility
        # path for forms/integrations that still write that field.
        date_field = (
            'expected_date' if 'expected_date' in vals
            else 'commitment_date' if 'commitment_date' in vals
            else False
        )
        previous_dates = {}

        if date_field:
            previous_dates = {
                order.id: order[date_field]
                for order in self
                if order.state == 'sale'
            }

        result = super().write(vals)

        if not date_field:
            return result

        for order in self:
            if order.id not in previous_dates:
                continue

            previous_date = previous_dates[order.id]
            revised_date = order[date_field]

            if previous_date == revised_date or not revised_date:
                continue

            # Do not filter on store_acknowledgement_id. Older Delivery Orders
            # may not have the link yet; the helper below repairs it.
            open_pickings = order.picking_ids.filtered(
                lambda picking: (
                    picking.picking_type_code == 'outgoing'
                    and picking.state not in ('done', 'cancel')
                )
            )

            if not open_pickings:
                continue

            # Backorders share their original acknowledgement. Register one
            # revision per acknowledgement, not once per related picking.
            acknowledgement_pickings = {}

            for picking in open_pickings:
                acknowledgement = (
                    order._get_or_create_store_acknowledgement(picking)
                )
                if acknowledgement:
                    current = acknowledgement_pickings.get(
                        acknowledgement.id,
                        (acknowledgement, self.env['stock.picking']),
                    )
                    acknowledgement_pickings[acknowledgement.id] = (
                        acknowledgement,
                        current[1] | picking,
                    )

            for acknowledgement, related_pickings in (
                acknowledgement_pickings.values()
            ):
                related_pickings.sudo().with_context(
                    skip_store_ack_revision=True
                ).write({'scheduled_date': revised_date})

                acknowledgement.sudo()._register_revision(
                    related_pickings[:1],
                    'date_change',
                    previous_date,
                    revised_date,
                    note=_(
                        'Expected Date of Receipt changed on Sales Order %s. '
                        'Open Delivery Orders / Backorders were updated.'
                    ) % order.name,
                )

        return result