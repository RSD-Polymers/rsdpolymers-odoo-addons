
# -*- coding: utf-8 -*-

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class SaleDeliveryAcknowledgement(models.Model):
    _name = "sale.delivery.acknowledgement"
    _description = "Sales Delivery Acknowledgement"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "create_date desc, id desc"

    name = fields.Char(
        string="Reference",
        required=True,
        copy=False,
        readonly=True,
        default=lambda self: _("New"),
    )

    sale_order_id = fields.Many2one(
        "sale.order",
        string="Sales Order",
        required=True,
        ondelete="cascade",
        index=True,
    )

    event_type = fields.Selection([
        ("confirmation", "Initial Confirmation"),
        ("date_change", "Delivery Date Revision"),
    ], required=True, tracking=True)

    previous_date = fields.Datetime(
        string="Previous Expected Date",
        readonly=True,
    )

    revised_date = fields.Datetime(
        string="Revised Expected Date",
        required=True,
        readonly=True,
    )

    store_status = fields.Selection([
        ("pending", "Pending"),
        ("acknowledged", "Acknowledged"),
        ("rejected", "Rejected"),
    ], default="pending", tracking=True, required=True)

    logistic_status = fields.Selection([
        ("pending", "Pending"),
        ("acknowledged", "Acknowledged"),
        ("rejected", "Rejected"),
    ], default="pending", tracking=True, required=True)

    store_remarks = fields.Text(string="Store Remarks")
    logistic_remarks = fields.Text(string="Logistic Remarks")

    store_user_id = fields.Many2one(
        "res.users", string="Store Action By", readonly=True
    )
    logistic_user_id = fields.Many2one(
        "res.users", string="Logistic Action By", readonly=True
    )

    store_action_date = fields.Datetime(
        string="Store Action Date", readonly=True
    )
    logistic_action_date = fields.Datetime(
        string="Logistic Action Date", readonly=True
    )

    def _check_store_group(self):
        if not self.env.user.has_group(
            "rsd_sales.group_store_delivery_acknowledger"
        ):
            raise UserError(_("Only Store Team can perform this action."))

    def _check_logistic_group(self):
        if not self.env.user.has_group(
            "rsd_sales.group_logistic_delivery_acknowledger"
        ):
            raise UserError(_("Only Logistic Team can perform this action."))

    def action_store_acknowledge(self):
        self._check_store_group()
        for rec in self:
            rec.write({
                "store_status": "acknowledged",
                "store_user_id": self.env.user.id,
                "store_action_date": fields.Datetime.now(),
            })
            rec.message_post(
                body=_("Store Team acknowledged this delivery event.")
            )
        return True

    def action_store_reject(self):
        self._check_store_group()
        for rec in self:
            if not rec.store_remarks:
                raise UserError(_("Please enter Store rejection remarks."))
            rec.write({
                "store_status": "rejected",
                "store_user_id": self.env.user.id,
                "store_action_date": fields.Datetime.now(),
            })
            rec.message_post(
                body=_("Store Team rejected this delivery event: %s")
                % rec.store_remarks
            )
        return True

    def action_logistic_acknowledge(self):
        self._check_logistic_group()
        for rec in self:
            rec.write({
                "logistic_status": "acknowledged",
                "logistic_user_id": self.env.user.id,
                "logistic_action_date": fields.Datetime.now(),
            })
            rec.message_post(
                body=_("Logistic Team acknowledged this delivery event.")
            )
        return True

    def action_logistic_reject(self):
        self._check_logistic_group()
        for rec in self:
            if not rec.logistic_remarks:
                raise UserError(
                    _("Please enter Logistic rejection remarks.")
                )
            rec.write({
                "logistic_status": "rejected",
                "logistic_user_id": self.env.user.id,
                "logistic_action_date": fields.Datetime.now(),
            })
            rec.message_post(
                body=_("Logistic Team rejected this delivery event: %s")
                % rec.logistic_remarks
            )
        return True