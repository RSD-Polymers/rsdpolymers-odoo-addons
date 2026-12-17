from odoo import api, fields, models, _
from odoo.exceptions import UserError


class HrExpenseSheet(models.Model):
    _inherit = 'hr.expense.sheet'

    rsd_payment_state = fields.Selection(
        [
            ('accounts_review', 'Accounts Review'),
            ('finance_review', 'Finance Review'),
            ('finance_approved', 'Finance Approved'),
        ],
        string='RSD Payment Stage',
        copy=False,
        tracking=True,
    )

    rsd_payment_id = fields.Many2one(
        'rsd.payment',
        string='RSD Payment',
        readonly=True,
        copy=False,
        index=True,
    )

    rsd_send_back_reason = fields.Text(
        string='Finance Send Back Reason',
        readonly=True,
        copy=False,
        tracking=True,
    )

    rsd_accounts_involved = fields.Boolean(
        string='Accounts Involved',
        copy=False,
        readonly=True,
        tracking=True,
    )

    rsd_finance_involved = fields.Boolean(
        string='Finance Involved',
        copy=False,
        readonly=True,
        tracking=True,
    )

    # -------------------------------------------------------------------------
    # NOTIFICATION
    # -------------------------------------------------------------------------

    def _notify_rsd_group(self, group_xmlid, subject, body):
        group = self.env.ref(group_xmlid)
        partner_ids = group.users.mapped('partner_id').ids

        if partner_ids:
            self.message_notify(
                partner_ids=partner_ids,
                subject=subject,
                body=body,
            )

    # -------------------------------------------------------------------------
    # MANAGER APPROVAL
    # -------------------------------------------------------------------------

    def _do_approve(self):
        """
        Keep native Odoo Expense approval completely independent from the
        Payment Desk Accounts/Finance edit restriction.

        Native Odoo must be allowed to approve the Expense Report first.
        Only after successful approval do we move it into Accounts Review.
        """

        result = super(
            HrExpenseSheet,
            self.with_context(
                rsd_payment_bypass_write_restriction=True
            )
        )._do_approve()

        for sheet in self:
            if not sheet.rsd_payment_id:
                sheet.with_context(
                    rsd_payment_bypass_write_restriction=True
                ).write({
                    'rsd_payment_state': 'accounts_review',
                    'rsd_send_back_reason': False,
                    'rsd_accounts_involved': True,
                    'rsd_finance_involved': False,
                })

                sheet._notify_rsd_group(
                    'rsd_payment.group_rsd_payment_accounts',
                    _('Expense Report Ready for Accounts Review'),
                    _(
                        'Expense Report <b>%s</b> is ready for Accounts Review.'
                    ) % sheet.display_name,
                )

        return result

    # -------------------------------------------------------------------------
    # NATIVE MANAGER WORKFLOW ACTIONS
    # -------------------------------------------------------------------------

    def _do_refuse(self, reason):
        """
        Keep native Odoo refusal permissions and accounting checks, but do not
        let the Payment Desk edit restriction block the workflow-state update.
        """
        return super(
            HrExpenseSheet,
            self.with_context(rsd_payment_bypass_write_restriction=True),
        )._do_refuse(reason)

    def action_reset_expense_sheets(self):
        """
        Allow a manager to reset a Submitted report to Draft before it enters
        the Payment Desk workflow. Native Odoo reset permissions and accounting
        reversals remain in force. Once Accounts Review starts, reset is blocked.
        """
        if not (
            self.env.user.has_group('hr_expense.group_hr_expense_team_approver')
            or self.env.user.has_group('hr_expense.group_hr_expense_manager')
            or self.env.user.has_group('base.group_system')
        ):
            raise UserError(_('Only an Expense Manager can reset a submitted report.'))
        if any(sheet.rsd_payment_state or sheet.rsd_payment_id for sheet in self):
            raise UserError(_(
                'An Expense Report cannot be reset after Manager Approval has '
                'sent it to the Payment Desk.'
            ))
        return super(
            HrExpenseSheet,
            self.with_context(rsd_payment_bypass_write_restriction=True),
        ).action_reset_expense_sheets()

    # -------------------------------------------------------------------------
    # EXPENSE REPORT WRITE RESTRICTION
    # -------------------------------------------------------------------------

    def write(self, vals):
        """
        Payment Desk restriction applies only to Accounts and Finance users
        editing Expense Reports belonging to other employees.

        Employees and Managers retain the normal Odoo workflow.
        Accounts and Finance users can edit their own Expense Reports.
        """

        # Allow controlled internal workflow operations.
        if self.env.context.get(
                'rsd_payment_bypass_write_restriction'
        ):
            return super().write(vals)

        # System administrators are not restricted.
        if self.env.user.has_group('base.group_system'):
            return super().write(vals)

        employee_submitted_sheets = self.filtered(
            lambda sheet: (
                sheet.employee_id.user_id == self.env.user
                and sheet.state != 'draft'
            )
        )
        if employee_submitted_sheets:
            raise UserError(_(
                'You cannot edit an Expense Report after submitting it. '
                'Please ask your Manager to refuse it or reset it to Draft.'
            ))

        accounts_user = self.env.user.has_group(
            'rsd_payment.group_rsd_payment_accounts'
        )

        finance_user = self.env.user.has_group(
            'rsd_payment.group_rsd_payment_finance'
        )

        # Users outside Accounts and Finance retain normal Odoo behavior.
        if not accounts_user and not finance_user:
            return super().write(vals)

        # Apply the stage restriction only to reports owned by other users.
        restricted_sheets = self.filtered(
            lambda sheet: sheet.employee_id.user_id != self.env.user
        )

        # All selected reports belong to the current user.
        if not restricted_sheets:
            return super().write(vals)

        # User belongs to both Accounts and Finance.
        if accounts_user and finance_user:
            if any(
                    sheet.rsd_payment_state not in (
                            'accounts_review',
                            'finance_review',
                    )
                    for sheet in restricted_sheets
            ):
                raise UserError(_(
                    'Expense Reports can only be edited during '
                    'Accounts Review or Finance Review.'
                ))

        # Accounts only.
        elif accounts_user:
            if any(
                    sheet.rsd_payment_state != 'accounts_review'
                    for sheet in restricted_sheets
            ):
                raise UserError(_(
                    'Expense Reports can only be edited by Accounts '
                    'while they are in Accounts Review.'
                ))

        # Finance only.
        elif finance_user:
            if any(
                    sheet.rsd_payment_state != 'finance_review'
                    for sheet in restricted_sheets
            ):
                raise UserError(_(
                    'Expense Reports can only be edited by Finance '
                    'while they are in Finance Review.'
                ))

        return super().write(vals)

    def unlink(self):
        if any(sheet.state != 'draft' for sheet in self):
            raise UserError(_(
                'An Expense Report cannot be deleted after it has been submitted.'
            ))
        return super().unlink()

    # -------------------------------------------------------------------------
    # ACCOUNTS -> FINANCE
    # -------------------------------------------------------------------------

    def action_rsd_send_to_finance(self):
        self.ensure_one()

        if not self.env.user.has_group(
            'rsd_payment.group_rsd_payment_accounts'
        ):
            raise UserError(_(
                'Only Accounts users can send Expense Reports to Finance.'
            ))

        if self.rsd_payment_state != 'accounts_review':
            raise UserError(_(
                'Only Expense Reports in Accounts Review can be sent to Finance.'
            ))

        if self.rsd_payment_id:
            raise UserError(_(
                'An RSD Payment already exists for this Expense Report.'
            ))

        self.with_context(
            rsd_payment_bypass_write_restriction=True
        ).write({
            'rsd_payment_state': 'finance_review',
            'rsd_send_back_reason': False,
            'rsd_accounts_involved': True,
            'rsd_finance_involved': True,
        })

        self._notify_rsd_group(
            'rsd_payment.group_rsd_payment_finance',
            _('Expense Report Ready for Finance Review'),
            _(
                'Expense Report <b>%s</b> has been sent to Finance for review.'
            ) % self.display_name,
        )

        return True

    # -------------------------------------------------------------------------
    # FINANCE -> ACCOUNTS
    # -------------------------------------------------------------------------

    def action_rsd_send_back_to_accounts(self, reason=False):
        self.ensure_one()

        if not self.env.user.has_group(
            'rsd_payment.group_rsd_payment_finance'
        ):
            raise UserError(_(
                'Only Finance users can send Expense Reports back to Accounts.'
            ))

        if self.rsd_payment_state != 'finance_review':
            raise UserError(_(
                'Only Expense Reports in Finance Review can be sent back.'
            ))

        if self.rsd_payment_id:
            raise UserError(_(
                'An RSD Payment already exists for this Expense Report.'
            ))

        if not reason or not reason.strip():
            raise UserError(_(
                'A reason is required when sending an Expense Report back.'
            ))

        self.with_context(
            rsd_payment_bypass_write_restriction=True
        ).write({
            'rsd_payment_state': 'accounts_review',
            'rsd_send_back_reason': reason,
            'rsd_accounts_involved': True,
            'rsd_finance_involved': True,
        })

        self._notify_rsd_group(
            'rsd_payment.group_rsd_payment_accounts',
            _('Expense Report Sent Back by Finance'),
            _(
                'Expense Report <b>%s</b> has been sent back by Finance '
                'for review.<br/><br/>'
                '<b>Reason:</b> %s'
            ) % (self.display_name, reason),
        )

        return True

class HrExpense(models.Model):
    _inherit = 'hr.expense'

    def _rsd_check_payment_desk_edit_access(self):
        """Apply Accounts/Finance stage permissions to expense-line edits."""
        if self.env.context.get('rsd_payment_bypass_write_restriction'):
            return
        if self.env.user.has_group('base.group_system'):
            return

        accounts_user = self.env.user.has_group(
            'rsd_payment.group_rsd_payment_accounts'
        )
        finance_user = self.env.user.has_group(
            'rsd_payment.group_rsd_payment_finance'
        )
        if not accounts_user and not finance_user:
            return

        sheets = self.mapped('sheet_id').filtered(
            lambda sheet: sheet.employee_id.user_id != self.env.user
        )
        for sheet in sheets:
            if accounts_user and finance_user:
                allowed = sheet.rsd_payment_state in (
                    'accounts_review', 'finance_review'
                )
            elif accounts_user:
                allowed = sheet.rsd_payment_state == 'accounts_review'
            else:
                allowed = sheet.rsd_payment_state == 'finance_review'
            if not allowed:
                raise UserError(_(
                    'Expense lines can only be edited during your assigned '
                    'Payment Desk review stage.'
                ))

    def write(self, vals):
        if not self.env.context.get('rsd_payment_bypass_write_restriction'):
            # Employees may maintain their own expenses only before submission.
            employee_expenses = self.filtered(
                lambda expense: expense.employee_id.user_id == self.env.user
            )
            if any(
                expense.sheet_id and expense.sheet_id.state != 'draft'
                for expense in employee_expenses
            ):
                raise UserError(_(
                    'You cannot edit an expense after its report has been submitted.'
                ))
            self._rsd_check_payment_desk_edit_access()
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get('rsd_payment_bypass_write_restriction'):
            # Once an expense is submitted, its line cannot be deleted. The
            # manager must refuse/reset the report instead of deleting lines.
            if any(
                expense.sheet_id and expense.sheet_id.state != 'draft'
                for expense in self
            ):
                raise UserError(_(
                    'Expenses cannot be deleted after the Expense Report has '
                    'been submitted.'
                ))
        return super().unlink()


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    def _rsd_get_linked_expense_sheets(self):
        """Return Expense Reports owning these expense/report attachments."""
        sheets = self.env['hr.expense.sheet']
        expense_ids = self.filtered(
            lambda attachment: attachment.res_model == 'hr.expense'
        ).mapped('res_id')
        sheet_ids = self.filtered(
            lambda attachment: attachment.res_model == 'hr.expense.sheet'
        ).mapped('res_id')
        if expense_ids:
            sheets |= self.env['hr.expense'].browse(expense_ids).exists().mapped('sheet_id')
        if sheet_ids:
            sheets |= self.env['hr.expense.sheet'].browse(sheet_ids).exists()
        return sheets

    def _rsd_check_attachment_edit_access(self, vals=None):
        if self.env.context.get('rsd_payment_bypass_write_restriction'):
            return
        if self.env.user.has_group('base.group_system'):
            return
        vals = vals or {}
        sheets = self._rsd_get_linked_expense_sheets()
        target_model = vals.get('res_model')
        target_res_id = vals.get('res_id')
        if target_model == 'hr.expense.sheet' and target_res_id:
            sheets |= self.env['hr.expense.sheet'].browse(target_res_id).exists()
        elif target_model == 'hr.expense' and target_res_id:
            expense = self.env['hr.expense'].browse(target_res_id).exists()
            sheets |= expense.mapped('sheet_id')
        if any(sheet.state != 'draft' for sheet in sheets):
            raise UserError(_(
                'Expense attachments cannot be modified after the Expense '
                'Report has been submitted.'
            ))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._rsd_check_attachment_edit_access(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._rsd_check_attachment_edit_access(vals)
        return super().write(vals)

    def unlink(self):
        self._rsd_check_attachment_edit_access()
        return super().unlink()
