from uuid import uuid4

from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_amount
from odoo.tools.binary import BinaryBytes

from .configuration import FINANCE, SEQ, validate_account
from .expense import ROLE
from .voucher import Voucher
from .protection import MATCH

EVENT = 'gt.pos.expense.event'
REPORT = 'gt_pos_counter_expense_vouchers.voucher_print'
APPROVAL = ('approved_by', 'approved_at', 'approved_amount', 'approved_category_id',
            'approved_account_id', 'approved_revision', 'approved_receipt')


class Event(models.Model):
    _name = EVENT
    _description = 'Counter Expense History'
    _order = 'id desc'

    voucher_id = fields.Many2one(SEQ, required=True, index=True, ondelete='restrict')
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    previous = fields.Char()
    result = fields.Char()
    details = fields.Text(required=True)
    revision = fields.Integer()
    filename = fields.Char()
    evidence = fields.Binary(attachment=False)
    uploader_id = fields.Many2one('res.users', ondelete='restrict')
    uploaded_at = fields.Datetime()
    account_id = fields.Many2one('account.account', groups=FINANCE, ondelete='restrict')


class Workflow(models.Model):
    _inherit = SEQ

    original_category_id = fields.Many2one('gt.pos.expense.category', readonly=True, ondelete='restrict')
    revision = fields.Integer(readonly=True, default=1)
    receipt_revision = fields.Integer(readonly=True)
    uploader_id = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    uploaded_at = fields.Datetime(readonly=True)
    approved_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    approved_at = fields.Datetime(readonly=True)
    approved_amount = fields.Monetary(readonly=True)
    approved_category_id = fields.Many2one('gt.pos.expense.category', readonly=True, ondelete='restrict')
    approved_account_id = fields.Many2one('account.account', readonly=True, groups=FINANCE, ondelete='restrict')
    approved_revision = fields.Integer(readonly=True)
    approved_receipt = fields.Integer(readonly=True)
    correction_reason = fields.Text(readonly=True)
    resubmitted_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    resubmitted_at = fields.Datetime(readonly=True)
    posted_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    posted_at = fields.Datetime(readonly=True)
    posting_date = fields.Date(readonly=True)
    return_session_id = fields.Many2one('pos.session', readonly=True, ondelete='restrict', check_company=True)
    returned_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    returned_at = fields.Datetime(readonly=True)
    returned_amount = fields.Monetary(readonly=True)
    return_reason = fields.Text(readonly=True)
    return_uuid = fields.Char(readonly=True)
    return_line_id = fields.Many2one('account.bank.statement.line', groups=FINANCE, readonly=True,
                                     check_company=True, ondelete='restrict')
    return_move_id = fields.Many2one('account.move', groups=FINANCE, readonly=True,
                                     check_company=True, ondelete='restrict')
    return_journal_id = fields.Many2one('account.journal', groups=FINANCE, readonly=True, ondelete='restrict')
    reconciled_at = fields.Datetime(readonly=True)
    event_ids = fields.One2many(EVENT, 'voucher_id', readonly=True)
    readiness = fields.Char(compute='_compute_controls')
    can_manage = fields.Boolean(compute='_compute_controls')
    can_correct = fields.Boolean(compute='_compute_controls')
    can_post = fields.Boolean(compute='_compute_controls')
    can_return = fields.Boolean(compute='_compute_controls')

    _return_line = models.Constraint('UNIQUE(return_line_id)', 'Return already recorded.')
    _return_move = models.Constraint('UNIQUE(return_move_id)', 'Return move already linked.')
    _return_key = models.Constraint('UNIQUE(return_uuid)', 'Return identifier already used.')

    def init(self):
        super().init()
        # Phase 2 used a higher development version than the commercial release.
        # Odoo skips versioned upgrade scripts in that direction.
        # Before corrections existed all submitted classifications and uploads were original.
        self.env.cr.execute("""
            UPDATE gt_pos_expense_voucher
               SET original_category_id = category_id,
                   revision = 1,
                   receipt_revision = CASE WHEN has_receipt THEN 1 ELSE 0 END,
                   uploader_id = CASE WHEN has_receipt THEN cashier_user_id END,
                   uploaded_at = CASE WHEN has_receipt THEN submitted_at END
             WHERE submitted_at IS NOT NULL AND original_category_id IS NULL
               AND COALESCE(revision, 1) <= 1 AND uploaded_at IS NULL
        """)

    def _role(self, role):
        user = self.env.user
        if not user.has_group(ROLE + role):
            return False
        if role == 'accountant':
            return user.has_group('account.group_account_invoice')
        return user.has_group('point_of_sale.group_pos_user') and user in self.pos_config_id.pev_user_ids

    def _authorized(self, operation):
        self.ensure_one()
        self.check_access('read')
        company = self.company_id
        if company not in self.env.companies:
            raise AccessError(_("Activate the voucher company."))
        user = self.env.user
        v = self.with_context(dict(allowed_company_ids=[company.id], lang=user.lang, tz=user.tz or 'UTC'))
        if not (v._role(operation) or
                (operation == 'cashier' and v._role('manager'))):
            raise AccessError(_("You cannot perform this voucher operation."))
        if operation == 'cashier' and v.cashier_user_id != user and not v._role('manager'):
            raise AccessError(_("Only the original cashier or assigned manager can correct this voucher."))
        # Wait behind another request so Odoo can retry stale repeatable-read snapshots.
        self.env.cr.execute('SELECT id FROM gt_pos_expense_voucher WHERE id = %s FOR UPDATE', [self.id])
        v.invalidate_recordset()
        return v

    def _record(self, changes, details, **history):
        # Called only after role and state checks. Accounting creation and posting remain in caller env.
        v = self._draft_context().sudo()
        previous = v.state
        super(Voucher, v).write(changes)
        v.env[EVENT].create(dict(voucher_id=v.id, actor_id=self.env.uid, previous=previous,
                                 result=v.state, details=details, revision=v.revision, **history))
        return True

    def _record_payment(self, method, line, digest):
        super()._record_payment(method, line, digest)
        self._record(dict(original_category_id=self.category_id.id, receipt_revision=int(self.has_receipt),
                          uploader_id=self.cashier_user_id.id if self.has_receipt else False,
                          uploaded_at=self.submitted_at if self.has_receipt else False),
                     _("Cash withdrawn and review requested. Receipt: %s", self.receipt_filename or '—'))

    def _open_item(self, item, balance):
        cur = self.currency_id
        if (len(item) != 1 or item.company_id != self.company_id or item.currency_id != cur
                or item.account_id != self.clearing_account_id or item.move_id.state != 'posted'
                or item.matched_credit_ids or item.matched_debit_ids or item.full_reconcile_id or item.reconciled
                or any(cur.compare_amounts(value, balance) for value in
                       (item.balance, item.amount_currency, item.amount_residual, item.amount_residual_currency))):
            raise ValidationError(_("Clearing entry requires review."))

    def _native(self, incoming=False):
        line = self.return_line_id if incoming else self.cash_statement_line_id
        move = self.return_move_id if incoming else self.cash_move_id
        session = self.return_session_id if incoming else self.pos_session_id
        amount = self.amount if incoming else -self.amount
        if not line or not move or move.state != 'posted':
            raise ValidationError(_("Waiting for POS accounting recognition."))
        company = self.company_id
        validate_account(self.clearing_account_id, company, 'asset_current')
        if not self.clearing_account_id.reconcile:
            raise ValidationError(_("Enable reconciliation on the original clearing account."))
        item = move.line_ids.filtered(lambda l: l.account_id == self.clearing_account_id)
        cash = move.line_ids - item
        if (not self.submitted_at or not self.cash_method_id or not self.request_digest
                or self.currency_id != company.currency_id or not session or session.config_id != self.pos_config_id
                or any(r.company_id != company for r in (session, self.pos_config_id, line, move, self.cash_journal_id))
                or line.move_id != move or move.statement_line_id != line or line.pos_session_id != session
                or not line.statement_id or line.statement_id != session.bank_statement_id
                or move.journal_id != self.cash_journal_id or move.currency_id != self.currency_id
                or (not incoming and move.date != self.expense_date)
                or line.amount != amount or len(cash) != 1 or cash.balance != amount
                or cash.account_id.account_type != 'asset_cash' or cash.currency_id != self.currency_id):
            raise ValidationError(_("The native cash transaction no longer matches this voucher."))
        self._open_item(item, -amount)
        return item

    def _eligible_item(self, *states):
        v = self.sudo()
        if v.state not in states or v.return_line_id or v.return_move_id or v.expense_move_id or v.reconciled_at:
            raise ValidationError(_("The voucher is no longer eligible. Refresh its status."))
        return v._native().with_env(self.env)

    def _classification(self):
        v = self.sudo()
        if not v.category_id.active or v.category_id.company_id != v.company_id or not v.description.strip():
            raise ValidationError(_("Check the expense category and description."))
        v.category_id._check_account()
        if (v.receipt_required or v.has_receipt) and not v.receipt_binary:
            raise ValidationError(_("Attach the required receipt."))
        return v.category_id.account_id.id

    def action_approve(self):
        v = self._authorized('manager')
        v._eligible_item('pending_review')
        account = v._classification()
        return v._record(dict(state='approved', approved_by=v.env.uid, approved_at=fields.Datetime.now(),
                              approved_amount=v.amount, approved_category_id=v.category_id.id,
                              approved_account_id=account, approved_revision=v.revision,
                              approved_receipt=v.receipt_revision),
                         _("Approved %s · %s · receipt revision %s", v.category_id.name,
                           format_amount(v.env, v.amount, v.currency_id), v.receipt_revision), account_id=account)

    def action_request_correction(self, reason):
        self.check_access('read')
        manager = self._role('manager')
        v = self._authorized('manager' if manager else 'accountant')
        v._eligible_item(*(['pending_review', 'approved'] if manager else ['approved']))
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_("Give a reason for correction."))
        return v._record(dict.fromkeys(APPROVAL, False) | dict(state='needs_correction', correction_reason=reason.strip()),
                         _("Returned for correction. Any approval is void. %s", reason.strip()))

    def write(self, vals):
        if not self or all(v.state == 'draft' for v in self):
            return super().write(vals)
        if self.state != 'needs_correction':
            return super().write(vals)
        v = self._authorized('cashier')
        v._eligible_item('needs_correction')
        if vals.keys() - {'description', 'category_id', 'paid_to_name', 'receipt_binary', 'receipt_filename'}:
            raise AccessError(_("Only classification, description, payee and receipt can be corrected."))
        changes = dict(vals)
        v._prepare_draft(changes)
        history = {}
        changes['revision'] = v.revision + 1
        details = []
        for key in ('description', 'paid_to_name', 'category_id'):
            if key in changes:
                old, new = v[key], changes[key]
                if key == 'category_id':
                    category = v.env['gt.pos.expense.category'].browse(new)
                    if not category.active or category.company_id != v.company_id:
                        raise ValidationError(_("Choose an active category in this company."))
                    old, new = old.name, category.name
                details.append('%s: %s → %s' % (key, old or '—', new or '—'))
        if 'receipt_binary' in changes:
            if not changes['receipt_binary']:
                raise ValidationError(_("Replace the receipt with a valid image."))
            if v.has_receipt:
                history.update(evidence=BinaryBytes(v.receipt_binary.content), filename=v.receipt_filename,
                               uploader_id=v.uploader_id.id or v.cashier_user_id.id,
                               uploaded_at=v.uploaded_at or v.submitted_at)
            changes.update(uploader_id=v.env.uid, uploaded_at=fields.Datetime.now(),
                           receipt_revision=changes['revision'])
            details.append(_("Receipt %s → %s", v.receipt_filename or '—', changes['receipt_filename']))
        return v._record(changes, '\n'.join(details) or _("Reviewed"), **history)

    def action_resubmit(self):
        v = self._authorized('cashier')
        v._eligible_item('needs_correction')
        v._classification()
        return v._record(dict(state='pending_review', resubmitted_by=v.env.uid, resubmitted_at=fields.Datetime.now()),
                         _("Resubmitted for review."))

    def _posting_inputs(self, preview=False):
        debit = self._eligible_item('approved')
        v = self.sudo()
        expense = v.approved_account_id.with_env(self.env)
        journal = v.posting_journal_id.with_env(self.env)
        if (not v.approved_by or not v.approved_at or v.amount != v.approved_amount
                or v.category_id != v.approved_category_id or v.revision != v.approved_revision
                or v.approved_receipt != v.receipt_revision or (not preview and v.has_receipt and not v.receipt_binary)):
            raise ValidationError(_("Check approval and receipt history."))
        validate_account(expense, self.company_id, 'expense')
        if (not journal or not journal.active or journal.type != 'general' or journal.company_id != self.company_id
                or journal.currency_id and journal.currency_id != self.currency_id):
            raise ValidationError(_("Accounting configuration invalid. Check the original posting journal."))
        date = fields.Date.context_today(self)
        if self.company_id._get_violated_lock_dates(date, False, journal):
            raise ValidationError(_("Accounting period locked."))
        self.env['account.move'].check_access('create')
        debit.check_access('write')
        journal.check_access('read')
        return debit, expense, journal, date

    @api.depends_context('uid', 'company')
    @api.depends('state', 'reconciled_at')
    def _compute_controls(self):
        for v in self:
            v.can_manage = v._role('manager')
            v.can_correct = v.can_manage or (v._role('cashier') and v.cashier_user_id == self.env.user)
            v.can_return = v.can_manage and self.env.user._has_cash_move_permission()
            v.can_post = v._role('accountant')
            v.readiness = False
            if v.state == 'approved' and self.env.user.has_group(ROLE + 'accountant'):
                try:
                    if not v.can_post:
                        raise AccessError(_("Posting permission missing."))
                    v.with_company(v.company_id)._posting_inputs(preview=True)
                    v.readiness = _("Ready to Post")
                except AccessError:
                    v.readiness = _("Posting permission missing.")
                except UserError as error:
                    v.readiness = str(error)

    def _match(self, debit, credit):
        pair = debit | credit
        pair.lock_for_update()
        self.sudo()._open_item(debit, self.amount)
        self.sudo()._open_item(credit, -self.amount)
        pair.with_context(pev_match=MATCH).reconcile()
        if (len(pair.full_reconcile_id) != 1 or pair.full_reconcile_id.reconciled_line_ids != pair
                or any(not l.reconciled or not self.currency_id.is_zero(l.amount_residual)
                       or not self.currency_id.is_zero(l.amount_residual_currency) for l in pair)):
            raise ValidationError(_("Clearing reconciliation failed."))

    def action_post_expense(self):
        v = self._authorized('accountant')
        if v.state == 'posted':
            move = v.sudo().expense_move_id.with_env(v.env)
            move.check_access('read')
            return dict(type='ir.actions.act_window', res_model='account.move', res_id=move.id, views=[(False, 'form')])
        with v.env.cr.savepoint():
            debit, expense, journal, date = v._posting_inputs()
            debit.lock_for_update()
            lines = [Command.create(dict(name=v.description, account_id=account.id, balance=balance,
                                         currency_id=v.currency_id.id, amount_currency=balance, tax_ids=[Command.clear()]))
                     for account, balance in [(expense, v.amount), (debit.account_id, -v.amount)]]
            move = v.env['account.move'].create(dict(move_type='entry', ref=v.name, date=date, journal_id=journal.id,
                                                     company_id=v.company_id.id, currency_id=v.currency_id.id, line_ids=lines))
            move.action_post()
            cost = move.line_ids.filtered(lambda l: l.account_id == expense)
            if (move.state != 'posted' or move.date != date or move.company_id != v.company_id
                    or len(move.line_ids) != 2 or len(cost) != 1 or cost.balance != v.amount):
                raise ValidationError(_("Check the posted journal items and accounting date."))
            v._match(debit, move.line_ids - cost)
            now = fields.Datetime.now()
            v._record(dict(state='posted', posted_by=v.env.uid, posted_at=now, posting_date=date,
                           expense_move_id=move.id, reconciled_at=now), _("Expense posted and clearing reconciled."))
            return dict(type='ir.actions.client', tag='display_notification', params=dict(
                title=_("Expense Posted Successfully"), type='success',
                message=_("%s · %s · %s · Posted · Clearing reconciled", v.name,
                          format_amount(v.env, v.amount, v.currency_id), move.name),
                next=dict(type='ir.actions.client', tag='reload')))

    def action_return_cash(self, session_id, amount, reason, confirmed):
        v = self._authorized('manager')
        if not v.env.user._has_cash_move_permission():
            raise AccessError(_("Native cash movement permission required."))
        if (confirmed is not True or not isinstance(reason, str) or not reason.strip()
                or type(amount) not in (float, int) or amount != v.amount or type(session_id) is not int):
            raise ValidationError(_("Confirm actual receipt of the full amount and give a reason."))
        if v.state == 'cash_returned' and session_id == v.return_session_id.id and reason.strip() == v.return_reason:
            return True
        with v.env.cr.savepoint():
            v._eligible_item('pending_review', 'needs_correction', 'approved')
            session = v.env['pos.session'].browse(session_id)._expense_session()
            if session.config_id != v.pos_config_id:
                raise ValidationError(_("Select the original counter."))
            session._serialize_cash()
            session._eligible()
            method = session.config_id._get_cash_payment_method()
            journal = v.sudo().cash_journal_id
            if (method.journal_id != journal or not session.bank_statement_id
                    or session.bank_statement_id.journal_id and session.bank_statement_id.journal_id != journal):
                raise ValidationError(_("Open a session with the original cash journal."))
            if v.company_id._get_violated_lock_dates(fields.Date.context_today(v), False, journal):
                raise ValidationError(_("Accounting period locked."))
            item = method._create_payment_line(session, amount, v.sudo().clearing_account_id,
                                               f'{session.name}-in-{v.name}', v.env.user.partner_id)
            move = item.move_id
            if move.date != fields.Date.context_today(v) or move.state != 'posted':
                raise ValidationError(_("The cash-in could not be verified."))
            v._record(dict(state='cash_returned', return_uuid=str(uuid4()), returned_by=v.env.uid,
                           returned_at=fields.Datetime.now(), returned_amount=amount, return_session_id=session.id,
                           return_journal_id=journal.id, return_reason=reason.strip(),
                           return_move_id=move.id, return_line_id=move.statement_line_id.id),
                      _("Full cash return received. %s", reason.strip()))
            # Managers without accounting rights leave the exact pair for an accountant.
            v.sudo()._native(True)
            if v.env.user.has_group('account.group_account_invoice'):
                v._finish_return()
            return True

    def _finish_return(self):
        if self.state != 'cash_returned' or self.reconciled_at or self.sudo().expense_move_id:
            raise ValidationError(_("No outstanding returned cash."))
        debit, credit = (self.sudo()._native(direction).with_env(self.env) for direction in (False, True))
        self._match(debit, credit)
        return self._record(dict(reconciled_at=fields.Datetime.now()), _("Returned cash reconciled."))

    def action_reconcile_return(self):
        with self.env.cr.savepoint():
            return self._authorized('accountant')._finish_return()

    def action_open_evidence(self):
        self.ensure_one()
        self.check_access('read')
        return dict(type='ir.actions.act_window', name=_("Receipt and review history"),
                    res_model=EVENT, views=[(self.env.ref('gt_pos_counter_expense_vouchers.event_list').id, 'list')],
                    domain=[('voucher_id', '=', self.id)], target='new')

    def action_open_entry(self):
        self.ensure_one()
        self.check_access('read')
        field = self.env.context.get('voucher_link')
        if field not in ('cash_move_id', 'expense_move_id', 'cash_statement_line_id'):
            raise ValidationError(_("Select a linked transaction."))
        record = self[field]
        record.ensure_one()
        record.check_access('read')
        return dict(type='ir.actions.act_window', res_model=record._name, res_id=record.id, views=[(False, 'form')])

    def action_print(self):
        self.check_access('read')
        return self.env.ref('gt_pos_counter_expense_vouchers.print_action').report_action(self)


class PrintVoucher(models.AbstractModel):
    _name = 'report.' + REPORT
    _description = 'Counter Expense Print'

    def _get_report_values(self, docids, data=None):
        docs = self.env[SEQ].browse(docids)
        docs.check_access('read')
        return dict(docs=docs, doc_ids=docs.ids, doc_model=SEQ, generated=fields.Datetime.now(),
                    finance=self.env.user.has_group(FINANCE) and self.env.user.has_group(ROLE + 'accountant'))



class Decision(models.TransientModel):
    _name = 'gt.pos.expense.decision'
    _description = 'Expense Decision'

    voucher_id = fields.Many2one(SEQ, required=True)
    returning = fields.Boolean()
    reason = fields.Text(required=True)
    config_id = fields.Many2one(related='voucher_id.pos_config_id')
    currency_id = fields.Many2one(related='voucher_id.currency_id')
    amount = fields.Monetary(related='voucher_id.amount')
    session_id = fields.Many2one('pos.session')
    confirmed = fields.Boolean()

    def action_confirm(self):
        self.ensure_one()
        if self.returning:
            self.voucher_id.action_return_cash(self.session_id.id, self.amount, self.reason, self.confirmed)
        else:
            self.voucher_id.action_request_correction(self.reason)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

