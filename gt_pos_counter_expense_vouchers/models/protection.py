from odoo import api, models
from odoo.exceptions import UserError

from .configuration import SEQ

MATCH = object()


def protect(moves):
    if moves and moves.env[SEQ].sudo().search_count([
            '|', '|', ('cash_move_id', 'in', moves.ids), ('return_move_id', 'in', moves.ids),
            ('expense_move_id', 'in', moves.ids)], limit=1):
        raise UserError(moves.env._("This entry is protected by a counter expense voucher."))


class StatementLine(models.Model):
    _inherit = 'account.bank.statement.line'

    def write(self, vals):
        if vals.keys() & {'amount', 'amount_currency', 'foreign_currency_id', 'statement_id', 'move_id',
                          'pos_session_id', 'payment_ref', 'partner_id', 'journal_id', 'date', 'company_id'}:
            protect(self.sudo().move_id)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _preserve_withdrawal(self):
        protect(self.sudo().move_id)


class Move(models.Model):
    _inherit = 'account.move'

    def _reverse_moves(self, default_values_list=None, cancel=False):
        protect(self)
        return super()._reverse_moves(default_values_list, cancel)

    def write(self, vals):
        if vals.keys() & {'ref', 'name', 'state', 'line_ids', 'invoice_line_ids', 'date', 'statement_line_id',
                          'journal_id', 'company_id', 'currency_id', 'partner_id', 'move_type'}:
            protect(self)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _preserve_withdrawal(self):
        protect(self)


class Item(models.Model):
    _inherit = 'account.move.line'

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        protect(lines.sudo().move_id)
        return lines

    def write(self, vals):
        if vals.keys() & {'full_reconcile_id', 'amount_residual', 'reconciled', 'amount_residual_currency',
                          'matched_credit_ids', 'matched_debit_ids', 'move_id', 'account_id', 'balance', 'credit', 'debit', 'amount_currency', 'currency_id',
                          'partner_id', 'date', 'journal_id', 'company_id', 'statement_line_id'}:
            protect(self.sudo().move_id)
            if vals.get('move_id'):
                protect(self.env['account.move'].browse(vals['move_id']))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _preserve_withdrawal(self):
        protect(self.sudo().move_id)


def guard_match(lines):
    if lines.env.context.get('pev_match') is not MATCH:
        protect(lines.sudo().move_id)


class Partial(models.Model):
    _inherit = 'account.partial.reconcile'

    @api.model_create_multi
    def create(self, vals_list):
        ids = [vals.get(k, self.env.context.get('default_' + k)) for vals in vals_list
               for k in ('debit_move_id', 'credit_move_id')]
        guard_match(self.env['account.move.line'].browse([i for i in ids if i]))
        return super().create(vals_list)

    def write(self, vals):
        guard_match(self.sudo().debit_move_id | self.sudo().credit_move_id)
        guard_match(self.env['account.move.line'].browse([vals[k] for k in
                    ('debit_move_id', 'credit_move_id') if vals.get(k)]))
        return super().write(vals)

    def unlink(self):
        guard_match(self.sudo().debit_move_id | self.sudo().credit_move_id)
        return super().unlink()


class Full(models.Model):
    _inherit = 'account.full.reconcile'

    @api.model_create_multi
    def create(self, vals_list):
        # Core assigns both FKs directly, without calling journal item write().
        if self.env.context.get('pev_match') is not MATCH:
            def linked(key):
                return [i for vals in vals_list for cmd in vals.get(key, [])
                        for i in ([cmd[1]] if cmd[0] == 4 else cmd[2])]
            partials = self.env['account.partial.reconcile'].sudo().browse(linked('partial_reconcile_ids'))
            guard_match(self.env['account.move.line'].sudo().browse(linked('reconciled_line_ids'))
                        | partials.debit_move_id | partials.credit_move_id)
        return super().create(vals_list)

    def write(self, vals):
        guard_match(self.sudo().reconciled_line_ids)
        return super().write(vals)

    def unlink(self):
        guard_match(self.sudo().reconciled_line_ids)
        return super().unlink()

class Module(models.Model):
    _inherit = 'ir.module.module'

    def _check_voucher_removal(self):
        if 'gt_pos_counter_expense_vouchers' in self.mapped('name') and self.env[SEQ].sudo().search_count(
                [('submitted_at', '!=', False)], limit=1):
            raise UserError(self.env._("Counter expenses have financial history. Disable the feature instead of uninstalling."))

    def button_uninstall(self):
        (self | self.downstream_dependencies())._check_voucher_removal()
        return super().button_uninstall()

    def module_uninstall(self):
        self._check_voucher_removal()
        return super().module_uninstall()
