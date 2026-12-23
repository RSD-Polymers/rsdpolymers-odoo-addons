
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError, UserError


class SalesForecastLine(models.Model):
    _name = 'rsd.sales.forecast.line'
    _description = 'Sales Forecast Line'
    _order = 'id'

    forecast_id = fields.Many2one(
        'rsd.sales.forecast',
        required=True,
        ondelete='cascade',
        index=True,
    )

    company_id = fields.Many2one(
        related='forecast_id.company_id',
        store=True,
        readonly=True,
    )

    customer_id = fields.Many2one(
        'res.partner',
        string='Customer Name',
        required=True,
        domain="[('customer_rank', '>', 0)]",
    )

    product_id = fields.Many2one(
        'product.product',
        string='Product Name',
        required=True,
        domain="[('sale_ok', '=', True)]",
    )

    packaging_id = fields.Many2one(
        'product.packaging',
        string='Packing',
        domain="['|', ('product_id', '=', product_id), ('product_id', '=', False)]",
        help='Only packaging configured for the selected product or its template is selectable.',
    )

    rate = fields.Float(
        string='Rate',
        digits='Product Price',
        required=True,
        default=0.0,
    )

    quantity = fields.Float(
        string='Qty.',
        digits='Product Unit of Measure',
        required=True,
        default=0.0,
    )

    amount = fields.Monetary(
        string='Amt.',
        compute='_compute_amount',
        store=True,
        currency_field='currency_id',
    )

    currency_id = fields.Many2one(
        related='forecast_id.currency_id',
        store=True,
        readonly=True,
    )

    salesperson_id = fields.Many2one(
        'res.users',
        string='Salesperson',
        required=True,
        default=lambda self: self.env.user,
    )

    @api.depends('rate', 'quantity')
    def _compute_amount(self):
        for line in self:
            line.amount = line.rate * line.quantity

    @api.onchange('product_id')
    def _onchange_product_id(self):
        self.packaging_id = False

    def _check_forecast_editable(self):
        for line in self:
            if line.forecast_id.state not in ('open', 'correction'):
                raise UserError(_(
                    'Forecast lines can only be changed while the forecast '
                    'is open or in correction.'
                ))

    @api.model_create_multi
    def create(self, vals_list):
        is_coordinator = self.env.user.has_group(
            'rsd_sales_forecast.group_sales_forecast_coordinator'
        )

        for vals in vals_list:
            forecast = self.env['rsd.sales.forecast'].browse(
                vals.get('forecast_id')
            ).exists()

            if not forecast:
                raise ValidationError(_('Please select a valid forecast.'))

            if forecast.state not in ('open', 'correction'):
                raise UserError(_(
                    'This forecast is not accepting new lines.'
                ))

            if not is_coordinator:
                # A non-coordinator can only create their own forecast lines.
                vals['salesperson_id'] = self.env.user.id
            else:
                vals.setdefault('salesperson_id', self.env.user.id)

        lines = super().create(vals_list)
        lines._check_forecast_editable()
        return lines

    def write(self, vals):
        is_coordinator = self.env.user.has_group(
            'rsd_sales_forecast.group_sales_forecast_coordinator'
        )

        if 'salesperson_id' in vals and not is_coordinator:
            raise AccessError(_(
                'Only a Sales Coordinator can reassign a forecast line.'
            ))

        self._check_forecast_editable()
        return super().write(vals)

    def unlink(self):
        self._check_forecast_editable()
        return super().unlink()

    @api.constrains('rate', 'quantity')
    def _check_non_negative_values(self):
        for line in self:
            if line.rate < 0 or line.quantity < 0:
                raise ValidationError(_(
                    'Rate and Quantity cannot be negative.'
                ))

    @api.constrains('packaging_id', 'product_id')
    def _check_packaging_product(self):
        for line in self:
            packaging = line.packaging_id

            if packaging and packaging.product_id:
                if packaging.product_id != line.product_id:
                    raise ValidationError(_(
                        'Selected packing does not belong to the selected product.'
                    ))

            elif packaging and packaging.product_tmpl_id:
                if packaging.product_tmpl_id != line.product_id.product_tmpl_id:
                    raise ValidationError(_(
                        'Selected packing does not belong to the selected product template.'
                    ))