# -*- coding: utf-8 -*-

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class SaleDeliveryAcknowledgement(models.Model):
    _name = "sale.delivery.acknowledgement"
    _description = "Delivery Acknowledgement"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "create_date desc, id desc"

    name = fields.Char(required=True, copy=False, readonly=True, default=lambda self: _("New"), tracking=True)
    sale_order_id = fields.Many2one("sale.order", string="Sales Order", index=True, ondelete="set null", readonly=True)
    picking_id = fields.Many2one("stock.picking", string="Original Delivery Order", index=True, ondelete="restrict", readonly=True)
    picking_ids = fields.One2many("stock.picking", "store_acknowledgement_id", string="Related Delivery Orders", readonly=True)

    event_type = fields.Selection([
        ("confirmation", "Initial Delivery Confirmation"),
        ("date_change", "Revised Delivery Confirmation"),
        ("backorder", "Backorder Confirmation Revision"),
    ], string="Latest Event", required=True, default="confirmation", tracking=True, readonly=True)
    previous_date = fields.Datetime(string="Previous Scheduled Date", readonly=True)
    revised_date = fields.Datetime(string="Current Scheduled Date", readonly=True)

    store_status = fields.Selection([
        ("pending", "Pending"), ("acknowledged", "Acknowledged"), ("rejected", "Rejected")
    ], default="pending", tracking=True, required=True, readonly=True)
    store_remarks = fields.Text(string="Store Remarks")
    store_user_id = fields.Many2one("res.users", string="Store Action By", readonly=True)
    store_action_date = fields.Datetime(string="Store Action Date", readonly=True)

    logistic_status = fields.Selection([
        ("pending", "Pending"), ("acknowledged", "Acknowledged"), ("rejected", "Rejected")
    ], default="pending", tracking=True, required=True, readonly=True)
    logistic_remarks = fields.Text(string="Logistic Remarks")
    logistic_user_id = fields.Many2one("res.users", string="Logistic Action By", readonly=True)
    logistic_action_date = fields.Datetime(string="Logistic Action Date", readonly=True)

    revision_ids = fields.One2many("sale.delivery.acknowledgement.revision", "acknowledgement_id", string="Revision History", readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("name") or vals.get("name") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("sale.delivery.acknowledgement") or "New"
        return super().create(vals_list)

    def _check_store_group(self):
        if not self.env.user.has_group("rsd_sales.group_store_delivery_acknowledger"):
            raise UserError(_("Only Store Team can perform this action."))

    def _check_logistic_group(self):
        if not self.env.user.has_group("rsd_sales.group_logistic_delivery_acknowledger"):
            raise UserError(_("Only Logistic Team can perform this action."))

    def _update_latest_revision(self, prefix, status, remarks=False, now=False):
        self.ensure_one()
        latest = self.revision_ids.sorted("id")[-1:]
        if latest:
            vals = {"%s_status" % prefix: status,
                    "%s_action_user_id" % prefix: self.env.user.id,
                    "%s_action_date" % prefix: now or fields.Datetime.now()}
            if remarks:
                vals["%s_remarks" % prefix] = remarks
            latest.write(vals)

    def _complete_team_ack_activity(self, team):
        """Complete the relevant activity on every open Delivery Order linked to this acknowledgement."""
        self.ensure_one()
        for picking in self.picking_ids:
            picking._complete_team_ack_activity(team)

    def action_store_acknowledge(self):
        self._check_store_group()
        for rec in self:
            if rec.store_status != "pending":
                raise UserError(_("There is no pending Store confirmation."))
            now = fields.Datetime.now()
            rec.write({"store_status": "acknowledged", "store_user_id": self.env.user.id, "store_action_date": now})
            rec._update_latest_revision("store", "acknowledged", now=now)
            rec.message_post(body=_("Store acknowledged the delivery confirmation."))
            rec._complete_team_ack_activity("store")
        return True

    def action_store_reject(self):
        self._check_store_group()
        for rec in self:
            if rec.store_status != "pending":
                raise UserError(_("There is no pending Store confirmation."))
            if not rec.store_remarks or not rec.store_remarks.strip():
                raise UserError(_("Please enter Store rejection remarks."))
            now = fields.Datetime.now()
            rec.write({"store_status": "rejected", "store_user_id": self.env.user.id, "store_action_date": now})
            rec._update_latest_revision("store", "rejected", rec.store_remarks, now)
            rec.message_post(body=_("Store rejected the delivery confirmation: %s") % rec.store_remarks)
            rec._complete_team_ack_activity("store")
        return True

    def action_logistic_acknowledge(self):
        self._check_logistic_group()
        for rec in self:
            if rec.logistic_status != "pending":
                raise UserError(_("There is no pending Logistic confirmation."))
            now = fields.Datetime.now()
            rec.write({"logistic_status": "acknowledged", "logistic_user_id": self.env.user.id, "logistic_action_date": now})
            rec._update_latest_revision("logistic", "acknowledged", now=now)
            rec.message_post(body=_("Logistic Team acknowledged the delivery confirmation."))
            rec._complete_team_ack_activity("logistic")
        return True

    def action_logistic_reject(self):
        self._check_logistic_group()
        for rec in self:
            if rec.logistic_status != "pending":
                raise UserError(_("There is no pending Logistic confirmation."))
            if not rec.logistic_remarks or not rec.logistic_remarks.strip():
                raise UserError(_("Please enter Logistic rejection remarks."))
            now = fields.Datetime.now()
            rec.write({"logistic_status": "rejected", "logistic_user_id": self.env.user.id, "logistic_action_date": now})
            rec._update_latest_revision("logistic", "rejected", rec.logistic_remarks, now)
            rec.message_post(body=_("Logistic Team rejected the delivery confirmation: %s") % rec.logistic_remarks)
            rec._complete_team_ack_activity("logistic")
        return True

    def _register_revision(self, picking, event_type, previous_date, revised_date, note=None):
        self.ensure_one()
        self.write({
            "event_type": event_type, "previous_date": previous_date, "revised_date": revised_date,
            "store_status": "pending", "store_user_id": False, "store_action_date": False, "store_remarks": False,
            "logistic_status": "pending", "logistic_user_id": False, "logistic_action_date": False, "logistic_remarks": False,
        })
        self.env["sale.delivery.acknowledgement.revision"].sudo().create({
            "acknowledgement_id": self.id, "picking_id": picking.id, "event_type": event_type,
            "previous_date": previous_date, "revised_date": revised_date, "status": "pending", "note": note or False,
        })
        store_group = self.env.ref("rsd_sales.group_store_delivery_acknowledger", raise_if_not_found=False)
        logistic_group = self.env.ref("rsd_sales.group_logistic_delivery_acknowledger", raise_if_not_found=False)
        partner_ids = (store_group.users | logistic_group.users).partner_id.ids if store_group and logistic_group else (store_group or logistic_group).users.partner_id.ids if (store_group or logistic_group) else []
        self.message_post(
            body=_("Delivery confirmation revised for %s. Store and Logistic acknowledgements are required.") % picking.name,
            partner_ids=partner_ids,
        )
        # Refresh activities on each open Delivery Order. Activities belong
        # to stock.picking, while this acknowledgement remains the shared
        # source of status and revision history.
        open_pickings = self.picking_ids.filtered(
            lambda p: p.picking_type_code == "outgoing"
            and p.state not in ("done", "cancel")
        )
        for related_picking in open_pickings:
            related_picking._refresh_team_ack_activities()
        return True


class SaleDeliveryAcknowledgementRevision(models.Model):
    _name = "sale.delivery.acknowledgement.revision"
    _description = "Delivery Confirmation Revision"
    _order = "create_date desc, id desc"

    acknowledgement_id = fields.Many2one("sale.delivery.acknowledgement", required=True, ondelete="cascade", index=True)
    picking_id = fields.Many2one("stock.picking", string="Delivery Order", ondelete="set null", readonly=True)
    event_type = fields.Selection([
        ("confirmation", "Initial Confirmation"), ("date_change", "Scheduled Date Changed"), ("backorder", "Backorder Created")
    ], required=True, readonly=True)
    previous_date = fields.Datetime(readonly=True)
    revised_date = fields.Datetime(readonly=True)
    status = fields.Selection([("pending", "Pending"), ("acknowledged", "Acknowledged"), ("rejected", "Rejected")], default="pending", required=True, readonly=True)
    remarks = fields.Text(readonly=True)
    note = fields.Char(readonly=True)
    store_status = fields.Selection([("pending", "Pending"), ("acknowledged", "Acknowledged"), ("rejected", "Rejected")], default="pending", readonly=True)
    store_remarks = fields.Text(readonly=True)
    store_action_user_id = fields.Many2one("res.users", readonly=True)
    store_action_date = fields.Datetime(readonly=True)
    logistic_status = fields.Selection([("pending", "Pending"), ("acknowledged", "Acknowledged"), ("rejected", "Rejected")], default="pending", readonly=True)
    logistic_remarks = fields.Text(readonly=True)
    logistic_action_user_id = fields.Many2one("res.users", readonly=True)
    logistic_action_date = fields.Datetime(readonly=True)
