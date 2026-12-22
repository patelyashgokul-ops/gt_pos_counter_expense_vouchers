from odoo import api, models, _
from odoo.exceptions import UserError

from .configuration import SEQ


def protect(moves):
    if moves and moves.env[SEQ].sudo().search_count([('cash_move_id', 'in', moves.ids)], limit=1):
        raise UserError(_("A voucher withdrawal cannot be changed or deleted. Record returned cash separately."))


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

    def write(self, vals):
        if vals.keys() & {'name', 'state', 'line_ids', 'invoice_line_ids', 'date', 'statement_line_id',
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
        if vals.keys() & {'move_id', 'account_id', 'balance', 'credit', 'debit', 'amount_currency', 'currency_id',
                          'partner_id', 'date', 'journal_id', 'company_id', 'statement_line_id'}:
            protect(self.sudo().move_id)
            if vals.get('move_id'):
                protect(self.env['account.move'].browse(vals['move_id']))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _preserve_withdrawal(self):
        protect(self.sudo().move_id)
