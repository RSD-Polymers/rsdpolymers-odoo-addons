# -*- coding: utf-8 -*-

from odoo import fields, models


class ProductionOutputForm(models.Model):
    _inherit = 'production.output.form'

    performance_test_id = fields.Many2one(
        'rsd.quality.stage.test',
        string='Performance Test',
        readonly=True,
        copy=False,
        tracking=True,
    )