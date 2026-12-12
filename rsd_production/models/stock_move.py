from odoo import api, models, _
from odoo.exceptions import UserError

import logging
_logger = logging.getLogger(__name__)

def _assert_output_form_unlocked(env, mo_ids, label):
    mo_ids = list(set(filter(None, mo_ids)))
    if not mo_ids:
        return

    forms = env['production.output.form'].sudo().search([
        ('production_id', 'in', mo_ids),
        ('production_id.is_packing_order', '=', False),
        ('state', 'in', ['draft', 'submitted', 'approved', 'produced']),
    ])
    if not forms:
        return

    approved_forms = forms.filtered(lambda form: form.state == 'approved')
    all_forms_approved = bool(forms) and len(approved_forms) == len(forms)
    all_mos_in_completion = bool(forms) and all(
        form.production_id.output_form_completion_in_progress for form in forms
    )
    is_supervisor = (
        env.user.has_group('rsd_quality.group_unloading_request_supervisor')
        or env.user.has_group('base.group_system')
    )
    if not (all_forms_approved and all_mos_in_completion and is_supervisor):
        raise UserError(
            _('%s are locked because an Output Form has been created. Only the authorised Produce All workflow may update them after approval.')
            % label
        )


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _check_output_form_lock(self):
        raw_moves = self.filtered(lambda move: move.raw_material_production_id)
        _assert_output_form_unlocked(self.env, raw_moves.mapped('raw_material_production_id').ids, _('Raw material moves'))

    @api.model_create_multi
    def create(self, vals_list):
        mo_ids = [vals.get('raw_material_production_id') for vals in vals_list if vals.get('raw_material_production_id')]
        _assert_output_form_unlocked(self.env, mo_ids, _('Raw material moves'))
        return super().create(vals_list)

    def write(self, vals):
        self._check_output_form_lock()
        if vals.get('raw_material_production_id'):
            _assert_output_form_unlocked(self.env, [vals['raw_material_production_id']], _('Raw material moves'))
        return super().write(vals)

    def unlink(self):
        self._check_output_form_lock()
        return super().unlink()


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _check_output_form_lock(self):
        mo_ids = self.mapped('move_id.raw_material_production_id').ids
        _assert_output_form_unlocked(self.env, mo_ids, _('Raw material operation lines'))

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = [vals.get('move_id') for vals in vals_list if vals.get('move_id')]
        moves = self.env['stock.move'].browse(move_ids)
        _assert_output_form_unlocked(self.env, moves.mapped('raw_material_production_id').ids, _('Raw material operation lines'))
        return super().create(vals_list)

    def write(self, vals):
        metadata_fields = {'production_id', 'workorder_id'}
        is_valid_mrp_metadata_update = (
            bool(vals)
            and set(vals).issubset(metadata_fields)
            and all(line.move_id.raw_material_production_id for line in self)
        )
        if is_valid_mrp_metadata_update:
            for line in self:
                move = line.move_id
                if 'production_id' in vals and vals['production_id'] != (move.raw_material_production_id.id or False):
                    is_valid_mrp_metadata_update = False
                    break
                if 'workorder_id' in vals and vals['workorder_id'] != (move.workorder_id.id or False):
                    is_valid_mrp_metadata_update = False
                    break
        if not is_valid_mrp_metadata_update:
            self._check_output_form_lock()
            if vals.get('move_id'):
                move = self.env['stock.move'].browse(vals['move_id'])
                _assert_output_form_unlocked(self.env, move.mapped('raw_material_production_id').ids, _('Raw material operation lines'))
        return super().write(vals)

    def unlink(self):
        self._check_output_form_lock()
        return super().unlink()


class QualityCheck(models.Model):
    _inherit = 'quality.check'

    def _check_output_qc_lock(self, production_ids=None):
        mo_ids = production_ids if production_ids is not None else self.mapped('production_id').ids
        if not mo_ids:
            return
        forms = self.env['production.output.form'].sudo().search([
            ('production_id', 'in', mo_ids),
            ('state', 'in', ['submitted', 'approved', 'produced']),
        ])
        if forms:
            raise UserError(_('Quality Checks are locked by the submitted, approved or produced Output Form.'))

    def _is_authorized_request_generation(self, vals_list):
        """Validate controlled Quality Check generation from the request workflow."""

        if not self.env.context.get('_rsd_create_quality_checks_from_request'):
            return False

        # Validate the actual logged-in user, not a user ID supplied in context.
        if not self.env.user.has_group('mrp.group_mrp_user'):
            return False
        seen_pairs = set()
        for vals in vals_list:
            production = self.env['mrp.production'].sudo().browse(
                vals.get('production_id')
            ).exists()

            point = self.env['quality.point'].sudo().browse(
                vals.get('point_id')
            ).exists()

            if not production or not point:
                return False

            pair = (production.id, point.id)

            if pair in seen_pairs:
                return False

            seen_pairs.add(pair)

            if production.state in ('draft', 'cancel', 'done'):
                return False

            if not point.active:
                return False

            if point.company_id and point.company_id != production.company_id:
                return False

            if production.picking_type_id not in point.picking_type_ids:
                return False

            product_matches = production.product_id in point.product_ids
            category_matches = (
                    production.product_id.categ_id in point.product_category_ids
            )

            if not (product_matches or category_matches):
                return False

            if vals.get('product_id') != production.product_id.id:
                return False

            if vals.get('company_id') != production.company_id.id:
                return False

            if vals.get('team_id') != point.team_id.id:
                return False

            if vals.get('test_type_id') != point.test_type_id.id:
                return False

            # Do not allow duplicate checks for the same MO and Quality Point.
            existing = self.sudo().search_count([
                ('production_id', '=', production.id),
                ('point_id', '=', point.id),
            ])

            if existing:
                return False

            output_form = self.env['production.output.form'].sudo().search([
                ('production_id', '=', production.id),
                ('state', 'in', ('submitted', 'approved', 'produced')),
            ], order='id desc', limit=1)

            if not production.is_packing_order:
                if not output_form:
                    return False

                if output_form.performance_decision == 'pending':
                    return False

                if not production.unloading_request_ids.filtered(
                        lambda req: req.state == 'accepted'
                ):
                    return False

        return bool(vals_list)

    @api.model_create_multi
    def create(self, vals_list):
        if not self._is_authorized_request_generation(vals_list):
            self._check_output_qc_lock([
                vals.get('production_id') for vals in vals_list if vals.get('production_id')
            ])
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.context.get('_allow_output_form_qc_result'):
            allowed_fields = {
                'quality_request_status',
                'quality_requested_by',
                'quality_requested_on',
            }
            if not set(vals).issubset(allowed_fields):
                self._check_output_qc_lock()
        if vals.get('production_id'):
            self._check_output_qc_lock([vals['production_id']])
        return super().write(vals)

    def do_pass(self):
        return super(QualityCheck, self.with_context(_allow_output_form_qc_result=True)).do_pass()

    def do_fail(self):
        return super(QualityCheck, self.with_context(_allow_output_form_qc_result=True)).do_fail()

    def unlink(self):
        self._check_output_qc_lock()
        return super().unlink()


class RSDQualityStageTest(models.Model):
    _inherit = 'rsd.quality.stage.test'

    def _check_output_qc_lock(self, production_ids=None):
        mo_ids = production_ids if production_ids is not None else self.mapped('production_id').ids
        forms = self.env['production.output.form'].sudo().search([
            ('production_id', 'in', mo_ids), ('state', 'in', ['submitted', 'approved', 'produced'])
        ])
        if forms:
            raise UserError(_('Performance Test records are locked by the submitted, approved or produced Output Form.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_output_qc_lock([v.get('production_id') for v in vals_list if v.get('production_id')])
        return super().create(vals_list)

    def write(self, vals):
        self._check_output_qc_lock()
        if vals.get('production_id'):
            self._check_output_qc_lock([vals['production_id']])
        return super().write(vals)

    def unlink(self):
        self._check_output_qc_lock()
        return super().unlink()


class RSDQualityUnloadingRequest(models.Model):
    _inherit = 'rsd.quality.unloading.request'

    def _check_output_qc_lock(self, production_ids=None):
        mo_ids = production_ids if production_ids is not None else self.mapped('production_id').ids
        forms = self.env['production.output.form'].sudo().search([
            ('production_id', 'in', mo_ids), ('state', 'in', ['submitted', 'approved', 'produced'])
        ])
        if forms:
            raise UserError(_('Unloading records are locked by the submitted, approved or produced Output Form.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_output_qc_lock([v.get('production_id') for v in vals_list if v.get('production_id')])
        return super().create(vals_list)

    def write(self, vals):
        self._check_output_qc_lock()
        if vals.get('production_id'):
            self._check_output_qc_lock([vals['production_id']])
        return super().write(vals)

    def unlink(self):
        self._check_output_qc_lock()
        return super().unlink()