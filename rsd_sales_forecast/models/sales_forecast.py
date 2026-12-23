from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from datetime import date


class SalesForecast(models.Model):
    _name = 'rsd.sales.forecast'
    _description = 'Monthly Sales Forecast'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'forecast_month desc, id desc'

    name = fields.Char(
        string='Forecast Reference', required=True, copy=False,
        readonly=True, default='New', tracking=True,
    )
    forecast_month = fields.Date(
        string='Forecast Month',
        required=True,
        tracking=True,
        default=lambda self: fields.Date.context_today(self).replace(day=1),
        help='The first day of the month being forecast.',
    )
    forecast_year = fields.Char(
        string='Year',
        compute='_compute_forecast_period',
        inverse='_inverse_forecast_year',
        size=4,
    )

    forecast_month_number = fields.Selection(
        selection=[
            ('1', 'January'),
            ('2', 'February'),
            ('3', 'March'),
            ('4', 'April'),
            ('5', 'May'),
            ('6', 'June'),
            ('7', 'July'),
            ('8', 'August'),
            ('9', 'September'),
            ('10', 'October'),
            ('11', 'November'),
            ('12', 'December'),
        ],
        string='Month',
        compute='_compute_forecast_period',
        inverse='_inverse_forecast_month',
    )

    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company,
        index=True,
    )
    currency_id = fields.Many2one(
        related='company_id.currency_id', store=True, readonly=True,
    )
    line_ids = fields.One2many(
        'rsd.sales.forecast.line', 'forecast_id', string='Forecast Details',
    )
    state = fields.Selection([
        ('draft', 'Draft'),
        ('open', 'Open for Entry'),
        ('closed', 'Entry Closed'),
        ('submitted', 'Submitted'),
        ('correction', 'Correction Required'),
        ('approved', 'Approved'),
    ], default='draft', required=True, tracking=True, copy=False)
    submitted_date = fields.Datetime(readonly=True, copy=False)
    approved_by = fields.Many2one('res.users', readonly=True, copy=False)
    approval_date = fields.Datetime(readonly=True, copy=False)
    total_amount = fields.Monetary(
        string='Total Forecast Amount', compute='_compute_total_amount',
        store=True, currency_field='currency_id',
    )

    _sql_constraints = [
        ('unique_company_forecast_month',
         'unique(company_id, forecast_month)',
         'A forecast already exists for this company and month.'),
    ]

    @api.depends('line_ids.amount')
    def _compute_total_amount(self):
        for forecast in self:
            forecast.total_amount = sum(forecast.line_ids.mapped('amount'))

    @api.constrains('forecast_month')
    def _check_forecast_month_is_first_day(self):
        for forecast in self:
            if forecast.forecast_month and forecast.forecast_month.day != 1:
                raise ValidationError(_('Forecast Month must be the first day of the month.'))

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('rsd_sales_forecast.group_sales_forecast_coordinator'):
            raise AccessError(_('Only Sales Coordinators can create a monthly forecast header.'))
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('rsd.sales.forecast') or 'New'
            vals.setdefault('company_id', self.env.company.id)
        return super().create(vals_list)

    @api.depends('forecast_month')
    def _compute_forecast_period(self):
        for forecast in self:
            if forecast.forecast_month:
                forecast.forecast_year = str(forecast.forecast_month.year)
                forecast.forecast_month_number = str(
                    forecast.forecast_month.month
                )
            else:
                forecast.forecast_year = False
                forecast.forecast_month_number = False

    def _inverse_forecast_year(self):
        self._update_forecast_month_from_selection()

    def _inverse_forecast_month(self):
        self._update_forecast_month_from_selection()

    def _update_forecast_month_from_selection(self):
        for forecast in self:
            if forecast.forecast_year and forecast.forecast_month_number:
                year_text = forecast.forecast_year.strip()

                if not year_text.isdigit() or len(year_text) != 4:
                    raise ValidationError(_(
                        'Please enter a valid four-digit year, for example 2027.'
                    ))

                forecast.forecast_month = date(
                    int(year_text),
                    int(forecast.forecast_month_number),
                    1,
                )

    def write(self, vals):
        protected = {'name', 'forecast_month', 'company_id', 'state', 'submitted_date', 'approved_by', 'approval_date'}
        if protected.intersection(vals) and not self.env.user.has_group('base.group_system'):
            if not self.env.user.has_group('rsd_sales_forecast.group_sales_forecast_coordinator'):
                raise AccessError(_('Only a Sales Coordinator or Administrator can change forecast header fields.'))
        if 'state' in vals and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Use the forecast workflow actions to change the status.'))
        return super().write(vals)

    def _check_coordinator_or_manager(self):
        if not (
            self.env.user.has_group('rsd_sales_forecast.group_sales_forecast_coordinator')
            or self.env.user.has_group('rsd_sales_forecast.group_sales_forecast_manager')
            or self.env.user.has_group('base.group_system')
        ):
            raise AccessError(_('You are not allowed to perform this forecast action.'))

    def action_open_forecast(self):
        self._check_coordinator_or_manager()
        for forecast in self:
            if forecast.state != 'draft':
                raise UserError(_('Only a draft forecast can be opened.'))
            super(SalesForecast, forecast).write({'state': 'open'})
            forecast.message_post(body=_('Forecast opened for sales entry.'))

    def action_close_forecast(self):
        self._check_coordinator_or_manager()
        for forecast in self:
            if forecast.state != 'open':
                raise UserError(_('Only an open forecast can be closed.'))
            super(SalesForecast, forecast).write({'state': 'closed'})
            forecast.message_post(body=_('Forecast entry period closed.'))

    def action_submit(self):
        self._check_coordinator_or_manager()
        for forecast in self:
            if forecast.state not in ('open', 'closed', 'correction'):
                raise UserError(_('This forecast cannot be submitted from its current status.'))
            super(SalesForecast, forecast).write({
                'state': 'submitted', 'submitted_date': fields.Datetime.now(),
            })
            forecast.message_post(body=_('Forecast submitted for manager approval.'))

    def action_approve(self):
        if not self.env.user.has_group('rsd_sales_forecast.group_sales_forecast_manager'):
            raise AccessError(_('Only a Sales Manager can approve a forecast.'))
        for forecast in self:
            if forecast.state != 'submitted':
                raise UserError(_('Only submitted forecasts can be approved.'))
            super(SalesForecast, forecast).write({
                'state': 'approved', 'approved_by': self.env.user.id,
                'approval_date': fields.Datetime.now(),
            })
            forecast.message_post(body=_('Forecast approved by %s.', self.env.user.display_name))

    def action_send_back(self):
        if not self.env.user.has_group('rsd_sales_forecast.group_sales_forecast_manager'):
            raise AccessError(_('Only a Sales Manager can send a forecast back.'))
        for forecast in self:
            if forecast.state != 'submitted':
                raise UserError(_('Only submitted forecasts can be sent back.'))
            super(SalesForecast, forecast).write({'state': 'correction'})
            forecast.message_post(body=_('Forecast sent back for correction.'))

    def action_reopen(self, reason=None):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only an Administrator can reopen an approved forecast.'))
        for forecast in self:
            if forecast.state != 'approved':
                raise UserError(_('Only an approved forecast can be reopened.'))
            if not reason or not reason.strip():
                raise ValidationError(_('A reason is required to reopen an approved forecast.'))
            super(SalesForecast, forecast).write({'state': 'correction'})
            forecast.message_post(
                body=_('Approved forecast reopened by %(user)s. Reason: %(reason)s',
                       user=self.env.user.display_name, reason=reason)
            )
