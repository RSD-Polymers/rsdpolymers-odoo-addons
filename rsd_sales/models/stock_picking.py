# -*- coding: utf-8 -*-

from odoo import api, fields, models, _


class StockPicking(models.Model):
    _inherit = "stock.picking"

    store_acknowledgement_id = fields.Many2one(
        "sale.delivery.acknowledgement",
        string="Store Acknowledgement",
        copy=False,
        index=True,
        readonly=True,
    )

    store_ack_status = fields.Selection(
        related="store_acknowledgement_id.store_status",
        string="Store Status",
        readonly=True,
    )

    store_ack_date = fields.Datetime(
        related="store_acknowledgement_id.revised_date",
        string="Confirmed Scheduled Date",
        readonly=True,
    )

    store_ack_user_id = fields.Many2one(
        related="store_acknowledgement_id.store_user_id",
        string="Store Action By",
        readonly=True,
    )

    store_ack_action_date = fields.Datetime(
        related="store_acknowledgement_id.store_action_date",
        string="Store Action Date",
        readonly=True,
    )

    store_ack_remarks = fields.Text(
        related="store_acknowledgement_id.store_remarks",
        string="Store Remarks",
        readonly=False,
    )

    store_ack_revision_ids = fields.One2many(
        related="store_acknowledgement_id.revision_ids",
        string="Confirmation History",
        readonly=True,
    )

    logistic_ack_status = fields.Selection(
        related="store_acknowledgement_id.logistic_status",
        string="Logistic Status",
        readonly=True,
    )
    logistic_ack_user_id = fields.Many2one(
        related="store_acknowledgement_id.logistic_user_id",
        string="Logistic Action By",
        readonly=True,
    )
    logistic_ack_action_date = fields.Datetime(
        related="store_acknowledgement_id.logistic_action_date",
        string="Logistic Action Date",
        readonly=True,
    )
    logistic_ack_remarks = fields.Text(
        related="store_acknowledgement_id.logistic_remarks",
        string="Logistic Remarks",
        readonly=False,
    )

    def _team_ack_activity_summaries(self):
        return {
            "store": _("Store acknowledgement required"),
            "logistic": _("Logistic acknowledgement required"),
        }

    def _schedule_team_ack_activities(self):
        """Create one To-Do per Store/Logistic user on this Delivery Order."""
        self.ensure_one()
        todo_type = self.env.ref(
            "mail.mail_activity_data_todo", raise_if_not_found=False
        )
        if not todo_type:
            return

        teams = [
            (
                "rsd_sales.group_store_delivery_acknowledger",
                _("Store acknowledgement required"),
                _("Please review and acknowledge delivery %s.") % self.name,
            ),
            (
                "rsd_sales.group_logistic_delivery_acknowledger",
                _("Logistic acknowledgement required"),
                _("Please review and acknowledge delivery %s.") % self.name,
            ),
        ]
        deadline = fields.Date.context_today(self)
        for xmlid, summary, note in teams:
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if not group:
                continue
            for user in group.users:
                existing = self.env["mail.activity"].sudo().search([
                    ("res_model", "=", "stock.picking"),
                    ("res_id", "=", self.id),
                    ("user_id", "=", user.id),
                    ("summary", "=", summary),
                ], limit=1)
                if existing:
                    # Keep a pending task current without creating duplicates.
                    existing.write({"date_deadline": deadline, "note": note})
                else:
                    self.activity_schedule(
                        activity_type_id=todo_type.id,
                        user_id=user.id,
                        summary=summary,
                        note=note,
                        date_deadline=deadline,
                    )

    def _complete_team_ack_activity(self, team):
        """Complete this user's Store or Logistic To-Do on this picking."""
        self.ensure_one()
        summary = self._team_ack_activity_summaries()[team]
        activities = self.env["mail.activity"].sudo().search([
            ("res_model", "=", "stock.picking"),
            ("res_id", "=", self.id),
            ("user_id", "=", self.env.user.id),
            ("summary", "=", summary),
        ])
        for activity in activities:
            activity.action_feedback(feedback=_("Acknowledgement submitted."))

    def _refresh_team_ack_activities(self):
        """Re-open independent Store and Logistic tasks after a new revision."""
        self.ensure_one()
        summaries = list(self._team_ack_activity_summaries().values())
        old_activities = self.env["mail.activity"].sudo().search([
            ("res_model", "=", "stock.picking"),
            ("res_id", "=", self.id),
            ("summary", "in", summaries),
        ])
        old_activities.unlink()
        self._schedule_team_ack_activities()

    @api.model_create_multi
    def create(self, vals_list):
        pickings = super().create(vals_list)

        for picking in pickings:
            if picking.picking_type_code != "outgoing":
                continue

            sale = picking.sale_id

            # Backorders must share the original delivery acknowledgement.
            if picking.backorder_id:
                acknowledgement = (
                    picking.backorder_id.store_acknowledgement_id
                )

                if acknowledgement:
                    picking.sudo().write({
                        "store_acknowledgement_id": acknowledgement.id,
                    })

                    # Keep the backorder in the same acknowledgement history.
                    acknowledgement.sudo()._register_revision(
                        picking,
                        "backorder",
                        picking.backorder_id.scheduled_date,
                        picking.scheduled_date,
                        note=_(
                            "Backorder created for remaining quantity: %s"
                        ) % sum(
                            picking.move_ids.mapped("product_uom_qty")
                        ),
                    )
                    # Every backorder has its own activities, even though
                    # acknowledgement status/history is shared.
                    picking._schedule_team_ack_activities()
                elif sale:
                    # Safety net: if the original picking has no link yet,
                    # recover/create the Sales Order acknowledgement.
                    sale._get_or_create_store_acknowledgement(picking)

                continue

            # For a Sales Order delivery, use the Sales Order helper. It
            # reuses an existing acknowledgement or creates exactly one.
            if sale:
                sale._get_or_create_store_acknowledgement(picking)

        return pickings

    def write(self, vals):
        # Sales Order date propagation updates pickings in a batch and creates
        # one revision centrally. Do not create duplicate revisions here.
        if self.env.context.get("skip_store_ack_revision"):
            return super().write(vals)

        old_dates = {}

        if "scheduled_date" in vals:
            for picking in self:
                if (
                    picking.picking_type_code == "outgoing"
                    and picking.state not in ("done", "cancel")
                    and picking.store_acknowledgement_id
                ):
                    old_dates[picking.id] = (
                        picking.scheduled_date,
                        picking.store_acknowledgement_id,
                    )

        result = super().write(vals)

        if "scheduled_date" in vals:
            # Group by acknowledgement so a shared acknowledgement (for
            # example, an original delivery and its backorder) receives only
            # one revision for a single batch write.
            grouped = {}

            for picking in self:
                if picking.id not in old_dates:
                    continue

                old_date, acknowledgement = old_dates[picking.id]
                new_date = picking.scheduled_date

                if old_date == new_date:
                    continue

                entry = grouped.setdefault(
                    acknowledgement.id,
                    {
                        "acknowledgement": acknowledgement,
                        "picking": picking,
                        "old_date": old_date,
                        "new_date": new_date,
                    },
                )

                # Keep the first old date and the final new date for the
                # shared acknowledgement.
                entry["new_date"] = new_date

            for entry in grouped.values():
                entry["acknowledgement"].sudo()._register_revision(
                    entry["picking"],
                    "date_change",
                    entry["old_date"],
                    entry["new_date"],
                    note=_(
                        "Scheduled date changed on Delivery Order %s."
                    ) % entry["picking"].name,
                )

        return result

    def action_store_acknowledge(self):
        self.ensure_one()

        if self.store_acknowledgement_id:
            return (
                self.store_acknowledgement_id.action_store_acknowledge()
            )

        return True

    def action_store_reject(self):
        self.ensure_one()

        if self.store_acknowledgement_id:
            return self.store_acknowledgement_id.action_store_reject()

        return True

    def action_logistic_acknowledge(self):
        self.ensure_one()
        if self.store_acknowledgement_id:
            return self.store_acknowledgement_id.action_logistic_acknowledge()
        return True

    def action_logistic_reject(self):
        self.ensure_one()
        if self.store_acknowledgement_id:
            return self.store_acknowledgement_id.action_logistic_reject()
        return True
