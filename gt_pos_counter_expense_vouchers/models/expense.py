import hashlib
import json
import logging
from uuid import UUID

from psycopg2 import IntegrityError

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

from .configuration import FINANCE, SEQ
from .voucher import STATES

_logger = logging.getLogger(__name__)
ROLE = 'gt_pos_counter_expense_vouchers.group_'
CATEGORY = 'gt.pos.expense.category'


def request_key(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValidationError(_("Invalid expense request identifier."))
    try:
        key = UUID(value)
        if key.version != 4 or str(key) != value:
            raise ValueError()
        return value
    except ValueError as error:
        raise ValidationError(_("Invalid expense request identifier.")) from error


class Expense(models.Model):
    _inherit = SEQ

    submitted_at = fields.Datetime(readonly=True, copy=False, index=True)
    cash_method_id = fields.Many2one('pos.payment.method', readonly=True, groups=FINANCE, ondelete='restrict')
    request_digest = fields.Char(readonly=True, groups=FINANCE, copy=False)
    _cash_entry = models.Constraint('UNIQUE(cash_move_id)', 'Cash entry already linked.')

    def _summary(self):
        return dict(reference=self.name, category=self.category_id.name, amount=self.amount,
                    currency=self.currency_id.name, session=self.pos_session_id.name,
                    state=self.state, status=_(dict(STATES)[self.state]), receipt=self.has_receipt,
                    submitted=fields.Datetime.to_string(self.submitted_at))

    def _withdraw(self, digest):
        self.ensure_one()
        session = self.pos_session_id
        method = self.pos_config_id._get_cash_payment_method()
        journal = self.cash_journal_id
        if self.receipt_required and not self.has_receipt:
            raise ValidationError(_("Attach the required receipt."))
        # Empty statements compute their journal from the first movement.
        statement = session.bank_statement_id
        if not statement or (statement.journal_id and statement.journal_id != journal):
            raise ValidationError(_("Check the cash statement for this register."))
        debit = method._create_payment_line(session, -self.amount, self.clearing_account_id,
                                            f'{session.name}-out-{self.name}', self.cashier_user_id.partner_id)
        move = debit.move_id
        line = move.statement_line_id
        credit = move.line_ids - debit
        if not (len(debit) == len(credit) == len(line) == 1 and move.state == 'posted'
                and line.move_id == move and line.statement_id == statement and statement.journal_id == journal
                and line.pos_session_id == session and line.amount == -self.amount
                and move.company_id == self.company_id and move.journal_id == journal
                and move.currency_id == self.currency_id and move.date == self.expense_date
                and debit.account_id == self.clearing_account_id and debit.balance == self.amount
                and credit.account_id == journal.default_account_id and credit.balance == -self.amount):
            raise ValidationError(_("Cash withdrawal could not be verified. Check register settings and lock dates."))
        self._record_payment(method, line, digest)


class Session(models.Model):
    _inherit = 'pos.session'

    pev_count = fields.Integer(compute='_compute_pev_count')

    @api.depends_context('uid', 'company')
    def _compute_pev_count(self):
        counts = dict(self.env[SEQ]._read_group([('pos_session_id', 'in', self.ids)],
                                                ['pos_session_id'], ['__count']))
        for session in self:
            session.pev_count = counts.get(session, 0)

    def action_pev(self):
        self.ensure_one()
        self.check_access('read')
        action = self.env['ir.actions.actions']._for_xml_id('gt_pos_counter_expense_vouchers.voucher_action')
        return dict(action, domain=[('pos_session_id', '=', self.id)], context={'create': False})

    def _serialize_cash(self):
        self.ensure_one()
        self.check_access('read')
        # Advance the row version even when no session fields change. Under
        # repeatable read, stale contenders must restart with a fresh snapshot.
        self.env.cr.execute('UPDATE pos_session SET state = state WHERE id = %s', [self.id])
        self.invalidate_recordset(['state', 'bank_statement_id'])

    def close_session_from_ui(self, payment_method_closing=None):
        if self.config_id.pev_enabled:
            self._serialize_cash()
        return super().close_session_from_ui(payment_method_closing or {})

    def try_cash_in_out(self, _type, amount, reason, partner_id):
        if self.config_id.pev_enabled:
            self._serialize_cash()
            self._require_open()
        return super().try_cash_in_out(_type, amount, reason, partner_id)

    def delete_cash_in_out(self, absl_id, partner_id):
        if self.config_id.pev_enabled:
            self._serialize_cash()
            self._require_open()
        return super().delete_cash_in_out(absl_id, partner_id)

    def _require_open(self):
        if self.state != 'opened' or self.config_id.current_session_id != self:
            raise ValidationError(_("This register session is no longer open."))

    def _expense_session(self):
        self.ensure_one()
        user = self.env.user
        company = self.env.company
        if not (type(self.id) is int and user._is_internal() and user.has_group('point_of_sale.group_pos_user')
                and (user.has_group(ROLE + 'cashier') or user.has_group(ROLE + 'manager'))
                and user._has_cash_move_permission() and self.exists()):
            raise AccessError(_("You cannot record counter withdrawals."))
        session = self.with_context(dict(allowed_company_ids=[company.id], lang=user.lang, tz=user.tz or 'UTC'))
        session.check_access('read')
        config = session.config_id
        config.check_access('read')
        if session.company_id != company or config.company_id != company or user not in config.pev_user_ids:
            raise AccessError(_("You are not assigned to this counter."))
        return session

    def _eligible(self):
        self._require_open()
        if not self.config_id.pev_enabled:
            raise ValidationError(_("Counter expenses are disabled here."))
        self.config_id.sudo()._pev_cash_journal()

    def pev_options(self):
        try:
            session = self._expense_session()
            session._eligible()
        except UserError:
            return False
        cats = session.env[CATEGORY].search([('company_id', '=', session.company_id.id), ('active', '=', True)])
        return dict(cashier=session.env.user.name, uid=session.env.uid, session=session.name,
                    currency=session.company_id.currency_id.name,
                    categories=[dict(id=c.id, name=c.name, code=c.code,
                                     required=session.config_id.pev_require_receipt or c.receipt_required) for c in cats])

    def pev_history(self, offset=0):
        if type(offset) is not int or not 0 <= offset < 2**31:
            raise ValidationError(_("Invalid history offset."))
        session = self._expense_session()
        own = not session.env.user.has_group(ROLE + 'manager')
        domain = [('pos_session_id', '=', session.id), ('submitted_at', '!=', False)]
        if own:
            domain.append(('cashier_user_id', '=', session.env.uid))
        vouchers = session.env[SEQ]
        records = vouchers.search(domain, order='submitted_at desc, id desc', offset=offset, limit=51)
        total = vouchers._read_group(domain, [], ['amount:sum'])[0][0] or 0
        return dict(own=own, total=session.company_id.currency_id.round(total),
                    offset=offset, more=len(records) > 50, rows=[v._summary() for v in records[:50]])

    def _previous_expense(self, key, digest=None):
        voucher = self.env[SEQ].sudo().search([('company_id', '=', self.company_id.id), ('request_uuid', '=', key)])
        if not voucher:
            return False
        if voucher.pos_session_id != self or voucher.cashier_user_id != self.env.user:
            raise AccessError(_("Expense request unavailable."))
        if not voucher.submitted_at or (digest and voucher.request_digest != digest):
            raise ValidationError(_("Conflicting expense request. Check voucher history."))
        return voucher.sudo(False)._summary()

    def pev_status(self, key):
        return self._expense_session()._previous_expense(request_key(key))

    def submit_counter_expense(self, payload):
        session = self._expense_session()
        required = {'request_uuid', 'category_id', 'amount', 'description'}
        optional = {'paid_to_name', 'receipt_filename', 'receipt_binary'}
        if (type(payload) is not dict or not required <= payload.keys() <= required | optional
                or type(payload['category_id']) is not int or not 0 < payload['category_id'] < 2**31
                or type(payload['amount']) not in (int, float) or not 0 < payload['amount'] < 1e15
                or any(not isinstance(payload[k], str) or '\x00' in payload[k]
                       for k in payload.keys() - {'amount', 'category_id'})
                or bool(payload.get('receipt_filename')) != bool(payload.get('receipt_binary'))
                or len(payload.get('receipt_binary', '')) > 6990508):
            raise ValidationError(_("Invalid expense details or receipt size."))
        key = request_key(payload['request_uuid'])
        vals = dict(payload, description=payload['description'].strip(), amount=float(payload['amount']),
                    paid_to_name=payload.get('paid_to_name', '').strip(),
                    pos_session_id=session.id, pos_config_id=session.config_id.id)
        if not vals.get('receipt_binary'):
            for k in ('receipt_binary', 'receipt_filename'):
                vals.pop(k, None)
        digest = hashlib.sha256(json.dumps(vals, sort_keys=True).encode()).hexdigest()
        previous = session._previous_expense(key, digest)
        if previous:
            return previous
        with session.env.cr.savepoint():
            session._serialize_cash()
            session._eligible()
            if not session.env[CATEGORY].browse(vals['category_id']).exists():
                raise ValidationError(_("Select an available expense category."))
            try:
                with session.env.cr.savepoint():
                    voucher = session.env[SEQ].create(vals)
                    voucher.sudo()._withdraw(digest)
            except IntegrityError as exc:
                _logger.exception('Expense integrity check failed')
                raise ValidationError(_("Unable to record expense. Check request status and configuration.")) from exc
            return voucher._summary()
