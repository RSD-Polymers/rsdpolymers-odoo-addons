from odoo import api, models, _
from odoo.exceptions import UserError

import logging
_logger = logging.getLogger(__name__)

def _assert_output_form_unlocked(env, mo_ids, label):
    mo_ids = list(set(filter(None, mo_ids)))
    if not mo_ids:
        return {}

    forms = env['production.output.form'].sudo().search([
        ('production_id', 'in', mo_ids),
        ('production_id.is_packing_order', '=', False),
        ('state', 'in', ['draft', 'submitted', 'approved', 'produced']),
    ])
    if not forms:
        return {}

    locked_mo_ids = list(set(forms.mapped('production_id').ids))
    approved_forms = forms.filtered(lambda form: form.state == 'approved')
    all_forms_approved = bool(forms) and len(approved_forms) == len(forms)
    all_mos_in_completion = bool(forms) and all(
        form.production_id.output_form_completion_in_progress for form in forms
    )
    is_supervisor = (
        env.user.has_group('rsd_production.group_unloading_request_supervisor')
        or env.user.has_group('base.group_system')
    )
    normal_completion = all_forms_approved and all_mos_in_completion and is_supervisor

    correction_requests = {}
    if 'qa.manufacturing.correction.request' in env.registry.models:
        # One active request grants full edit access to all normally editable
        # production records belonging to this MO, not only selected lines or
        # specific fields. The request helper verifies the operator and all
        # linked Output Form / Deviation / QA status conditions.
        correction_requests = env['qa.manufacturing.correction.request']._get_active_correction_requests(
            locked_mo_ids,
            user=env.user,
            correction_kind='full_mo',
        )
    correction_authorized = bool(
        correction_requests and len(correction_requests) == len(set(locked_mo_ids))
    )

    if not (normal_completion or correction_authorized):
        raise UserError(
            _('%s are locked because an Output Form has been created. '
              'A Production Coordinator can edit the complete MO and its production details '
              'only while a valid Manufacturing Correction Request is In Progress.')
            % label
        )
    return correction_requests


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _get_related_production_ids(self):
        return list(set(
            self.mapped('raw_material_production_id').ids
            + self.mapped('production_id').ids
        ))

    def _check_output_form_lock(self):
        return _assert_output_form_unlocked(
            self.env, self._get_related_production_ids(),
            _('Manufacturing stock moves'),
        )

    def _action_assign(self, force_qty=False):
        return super(
            StockMove,
            self.with_context(_rsd_internal_mrp_assignment=True)
        )._action_assign(force_qty=force_qty)

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = []
        for vals in vals_list:
            move_ids.extend(filter(None, (
                vals.get('raw_material_production_id'),
                vals.get('production_id'),
            )))
        correction_requests = _assert_output_form_unlocked(
            self.env, move_ids, _('Manufacturing stock moves'),
        ) or {}
        moves = super().create(vals_list)
        for mo_id, request in correction_requests.items():
            mo = self.env['mrp.production'].browse(mo_id)
            related = moves.filtered(lambda move: move.raw_material_production_id.id == mo_id or move.production_id.id == mo_id)
            if related:
                mo.message_post(body=_(
                    'Manufacturing Correction: stock move(s) %(moves)s created by %(user)s. '
                    'Correction Request: %(request)s | Deviation: %(deviation)s'
                ) % {
                    'moves': ', '.join(related.mapped('display_name')),
                    'user': self.env.user.display_name,
                    'request': request.name,
                    'deviation': request.deviation_id.name,
                })
        return moves

    def write(self, vals):
        old_mos = self.mapped('raw_material_production_id') | self.mapped('production_id')
        correction_requests = self._check_output_form_lock() or {}
        target_ids = [
            vals[field_name]
            for field_name in ('raw_material_production_id', 'production_id')
            if vals.get(field_name)
        ]
        if target_ids:
            correction_requests.update(_assert_output_form_unlocked(
                self.env, target_ids, _('Manufacturing stock moves'),
            ) or {})
        res = super().write(vals)
        affected_mos = old_mos | self.mapped('raw_material_production_id') | self.mapped('production_id')
        for mo in affected_mos.filtered(lambda item: item.id in correction_requests):
            request = correction_requests[mo.id]
            mo.message_post(body=_(
                'Manufacturing Correction: stock move(s) %(moves)s updated by %(user)s. '
                'Fields updated: %(fields)s. Correction Request: %(request)s | Deviation: %(deviation)s'
            ) % {
                'moves': ', '.join(self.mapped('display_name')),
                'user': self.env.user.display_name,
                'fields': ', '.join(sorted(vals.keys())),
                'request': request.name,
                'deviation': request.deviation_id.name,
            })
        return res

    def unlink(self):
        affected_mos = self.mapped('raw_material_production_id') | self.mapped('production_id')
        correction_requests = self._check_output_form_lock() or {}
        move_names = ', '.join(self.mapped('display_name'))
        res = super().unlink()
        for mo in affected_mos.filtered(lambda item: item.id in correction_requests):
            request = correction_requests[mo.id]
            mo.message_post(body=_(
                'Manufacturing Correction: stock move(s) %(moves)s deleted by %(user)s. '
                'Correction Request: %(request)s | Deviation: %(deviation)s'
            ) % {
                'moves': move_names,
                'user': self.env.user.display_name,
                'request': request.name,
                'deviation': request.deviation_id.name,
            })
        return res




class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _get_related_production_ids(self):
        return list(set(
            self.mapped('move_id.raw_material_production_id').ids
            + self.mapped('move_id.production_id').ids
        ))

    def _check_output_form_lock(self):
        return _assert_output_form_unlocked(
            self.env,
            self._get_related_production_ids(),
            _('Manufacturing operation lines'),
        )

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = [vals.get('move_id') for vals in vals_list if vals.get('move_id')]
        moves = self.env['stock.move'].browse(move_ids)
        # Operation-line creation is allowed only through a validated full-MO
        # correction request while the linked request remains In Progress.
        related_mo_ids = (
            moves.mapped('raw_material_production_id').ids
            + moves.mapped('production_id').ids
        )
        correction_requests = _assert_output_form_unlocked(
            self.env, related_mo_ids, _('Manufacturing operation lines'),
        ) or {}
        lines = super().create(vals_list)
        affected_mos = lines.mapped('move_id.raw_material_production_id') | lines.mapped('move_id.production_id')
        for mo in affected_mos.filtered(lambda item: item.id in correction_requests):
            request = correction_requests[mo.id]
            created_lines = lines.filtered(lambda line: (line.move_id.raw_material_production_id | line.move_id.production_id) == mo)
            mo.message_post(body=_(
                'Manufacturing Correction: operation line(s) %(lines)s created by %(user)s. '
                'Correction Request: %(request)s | Deviation: %(deviation)s'
            ) % {
                'lines': ', '.join(str(line_id) for line_id in created_lines.ids),
                'user': self.env.user.display_name,
                'request': request.name,
                'deviation': request.deviation_id.name,
            })
        return lines

    def write(self, vals):
        # Allow only Odoo's internal MRP assignment update.
        # This is not a user modification of manufacturing data.
        is_mrp_assignment_update = (
                self.env.context.get('_rsd_internal_mrp_assignment')
                and bool(vals)
                and set(vals).issubset({'production_id', 'workorder_id'})
        )

        if is_mrp_assignment_update:
            for line in self:
                move = line.move_id

                if (
                        'production_id' in vals
                        and (move.raw_material_production_id.id or False) != vals['production_id']
                ):
                    is_mrp_assignment_update = False
                    break

                if (
                        'workorder_id' in vals
                        and (move.workorder_id.id or False) != vals['workorder_id']
                ):
                    is_mrp_assignment_update = False
                    break

        if is_mrp_assignment_update:
            return super().write(vals)

        correction_requests = self._check_output_form_lock() or {}
        if vals.get('move_id'):
            move = self.env['stock.move'].browse(vals['move_id'])
            target_mo_ids = (
                move.mapped('raw_material_production_id').ids
                + move.mapped('production_id').ids
            )
            target_requests = _assert_output_form_unlocked(
                self.env, target_mo_ids, _('Manufacturing operation lines'),
            ) or {}
            correction_requests.update(target_requests)

        affected_mos_before = self.mapped('move_id.raw_material_production_id') | self.mapped('move_id.production_id')
        res = super().write(vals)
        affected_mos = affected_mos_before | self.mapped('move_id.raw_material_production_id') | self.mapped('move_id.production_id')
        for mo in affected_mos.filtered(lambda item: item.id in correction_requests):
            request = correction_requests[mo.id]
            mo.message_post(body=_(
                'Manufacturing Correction: operation line(s) %(lines)s updated by %(user)s. '
                'Fields updated: %(fields)s. Correction Request: %(request)s | Deviation: %(deviation)s'
            ) % {
                'lines': ', '.join(str(line_id) for line_id in self.ids),
                'user': self.env.user.display_name,
                'fields': ', '.join(sorted(vals.keys())),
                'request': request.name,
                'deviation': request.deviation_id.name,
            })
        return res

    def unlink(self):
        affected_mos = self.mapped('move_id.raw_material_production_id') | self.mapped('move_id.production_id')
        correction_requests = self._check_output_form_lock() or {}
        line_ids = ', '.join(str(line_id) for line_id in self.ids)
        res = super().unlink()
        for mo in affected_mos.filtered(lambda item: item.id in correction_requests):
            request = correction_requests[mo.id]
            mo.message_post(body=_(
                'Manufacturing Correction: operation line(s) %(lines)s deleted by %(user)s. '
                'Correction Request: %(request)s | Deviation: %(deviation)s'
            ) % {
                'lines': line_ids,
                'user': self.env.user.display_name,
                'request': request.name,
                'deviation': request.deviation_id.name,
            })
        return res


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