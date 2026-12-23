import base64
from unittest.mock import patch
from uuid import uuid4

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import ExpenseCommon
from ..models.workflow import REPORT
from ..models.voucher import Voucher


@tagged('post_install', '-at_install')
class TestLifecycle(ExpenseCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for user in (cls.cashier, cls.manager):
            user.sudo().write({'group_ids': [Command.link(cls.env.ref('point_of_sale.group_pos_manager').id)]})
        cls.method = cls.config._get_cash_payment_method()
        cls.stationery = cls.cat.copy(dict(name='Stationery', code='PAPER',
                                           account_id=cls.cat.account_id.copy({'code': 'GT164'}).id))

    def pay(self, amount=25, category=None, receipt=True):
        key = str(uuid4())
        payload = dict(request_uuid=key, amount=amount, category_id=(category or self.cat).id, description='Supplies')
        if receipt:
            payload.update(receipt_filename='proof.png', receipt_binary=self.png)
        self.pos_session.with_user(self.cashier).submit_counter_expense(payload)
        return self.model.sudo().search([('request_uuid', '=', key)])

    def approve(self, v):
        v.with_user(self.manager).action_approve()
        self.assertEqual(v.approved_by, self.manager)
        self.assertEqual(v.approved_amount, v.amount)
        self.assertEqual(v.approved_category_id, v.category_id)
        self.assertFalse(v.expense_move_id)
        return v.with_user(self.accountant)

    def test_review_permissions(self):
        v = self.pay()
        for user in (self.cashier, self.accountant, self.outsider):
            with self.assertRaises(AccessError):
                v.with_user(user).action_approve()
        self.config.sudo().pev_user_ids = [Command.unlink(self.manager.id)]
        with self.assertRaises(AccessError):
            v.with_user(self.manager).action_approve()
        self.config.sudo().pev_user_ids = [Command.link(self.manager.id)]
        self.manager.sudo().company_ids = [Command.link(self.other['company'].id)]
        with self.assertRaises(AccessError):
            v.with_user(self.manager).with_context(allowed_company_ids=self.other['company'].ids).action_approve()
        with self.assertRaises(UserError):
            v.with_user(self.manager).write(dict(state='approved'))
        with self.assertRaises(UserError):
            v.with_user(self.accountant).action_post_expense()
        self.cat.active = False
        with self.assertRaises(UserError):
            v.with_user(self.manager).action_approve()
        self.cat.active = True
        self.approve(v)
        self.assertEqual(self.pos_session.bank_statement_line_ids, v.cash_statement_line_id)
        for user in (self.cashier, self.manager):
            with self.assertRaises(AccessError):
                v.with_user(user).action_post_expense()

    def test_policy(self):
        self.config.sudo().pev_require_receipt = False
        v = self.pay(receipt=False)
        self.cat.receipt_required = True
        with self.assertRaises(UserError):
            v.with_user(self.manager).action_approve()

    def test_correction_closed(self):
        v = self.pay(40, self.stationery)
        line = v.cash_statement_line_id
        self.pos_session.close_session_from_ui({self.method.id: -40})
        self.assertEqual(self.pos_session.state, 'closed')
        a = self.approve(v)
        with self.assertRaises(UserError):
            a.action_request_correction(' ')
        a.action_request_correction('Wrong category')
        self.assertFalse(v.approved_by)
        c = v.with_user(self.cashier)
        for key in ('amount', 'clearing_account_id', 'pos_session_id', 'state'):
            with self.assertRaises(UserError):
                c.write({key: False})
        with self.assertRaises(AccessError):
            v.with_user(self.second).write(dict(receipt_binary=self.jpg))
        c.write(dict(category_id=self.cat.id, description='Soap', paid_to_name='Shop',
                     receipt_binary=self.jpg, receipt_filename='new.jpg'))
        old = c.event_ids.filtered('evidence')
        self.assertEqual(old.evidence.content, base64.b64decode(self.png))
        self.assertEqual(old.uploader_id, self.cashier)
        self.assertEqual(old.filename, 'proof.png')
        self.assertEqual(c.description, 'Soap')
        with self.assertRaises(AccessError):
            old.with_user(self.second).read(['evidence'])
        with self.assertRaises(AccessError):
            old.unlink()
        self.cashier.sudo().company_ids = [Command.link(self.other['company'].id)]
        with self.assertRaises(AccessError):
            old.with_context(allowed_company_ids=self.other['company'].ids).read(['evidence'])
        c.action_resubmit()
        self.assertEqual(v.state, 'pending_review')
        self.assertEqual(v.cash_statement_line_id, line)
        self.assertEqual(v.original_category_id, self.stationery)
        self.approve(v).action_post_expense()
        self.assertNotIn(self.stationery.account_id, v.expense_move_id.line_ids.account_id)
        self.assertEqual(v.expense_move_id.line_ids.filtered(lambda l: l.account_id == self.cat.account_id).debit, 40)
        self.assertEqual(self.pos_session.bank_statement_id.balance_end, -40)

    def test_exact_posting(self):
        delivery = self.cat.copy({'name': 'Delivery', 'code': 'DEL'})
        left, v, right = self.pay(), self.pay(category=self.stationery), self.pay(category=delivery)
        a = self.approve(v)
        account, clearing = v.approved_account_id, v.clearing_account_id
        self.stationery.account_id = self.cat.account_id
        self.company.sudo().pev_clearing_id = clearing.copy({'code': 'GT165'})
        self.assertEqual(a.readiness, 'Ready to Post')
        a.with_context(default_move_type='out_invoice').action_post_expense()
        move = v.expense_move_id
        self.assertEqual(a.action_post_expense()['res_id'], move.id)
        self.assertEqual(move.ref, v.name)
        self.assertEqual(move.state, 'posted')
        self.assertEqual(v.posted_by, self.accountant)
        self.assertEqual(v.posting_date, move.date)
        self.assertEqual(v.state, 'posted')
        self.assertEqual({l.account_id: l.balance for l in move.line_ids}, {account: 25, clearing: -25})
        self.assertEqual(self.pos_session.bank_statement_id.balance_end, -75)
        def items(vouchers):
            return (vouchers.cash_move_id | vouchers.expense_move_id).line_ids.filtered(lambda l: l.account_id == clearing)
        pair = items(v)
        self.assertEqual(pair.full_reconcile_id.reconciled_line_ids, pair)
        self.assertEqual(pair.mapped('amount_residual'), [0, 0])
        self.assertEqual(items(left | right).mapped('amount_residual'), [25, 25])
        for operation in (pair.remove_move_reconcile, pair.full_reconcile_id.unlink, move.button_draft,
                          move.button_cancel, move._reverse_moves, move.unlink, v.unlink,
                          lambda: move.write({'ref': 'changed'}), lambda: v.write({'amount': 3}),
                          lambda: v.write({'receipt_binary': self.png})):
            with self.assertRaises(UserError):
                operation()

    def test_failure_rollback(self):
        v = self.pay()
        a = self.approve(v)
        for model, method in [('account.move', 'create'), ('account.move', 'action_post'),
                              ('account.move.line', 'reconcile'), (v._name, '_record')]:
            with patch.object(type(self.env[model]), method, side_effect=UserError('injected')), self.assertRaisesRegex(UserError, 'injected'):
                a.action_post_expense()
            self.assertFalse(self.env['account.move'].sudo().search([('ref', '=', v.name)]))
            self.assertEqual(v.state, 'approved')
            self.assertFalse(v.cash_move_id.line_ids.full_reconcile_id)
        with patch.object(type(self.company), '_get_violated_lock_dates', return_value=[(fields.Date.today(), 'hard')]):
            with self.assertRaisesRegex(UserError, 'locked'):
                a.action_post_expense()
        a.action_post_expense()

    def test_cash_return(self):
        s = self.pos_session
        s._handle_cash_statement_entries({self.method.id: 500})
        v = self.pay(60)
        self.assertEqual(s.bank_statement_id.balance_end, 440)
        m = v.with_user(self.manager)
        args = (s.id, 60, 'Refund', True)
        for invalid in [(s.id, 30, 'Refund', True), (s.id, 60, ' ', True), (s.id, 60, 'Refund', False)]:
            with self.assertRaises(UserError):
                m.action_return_cash(*invalid)
        with self.assertRaises(AccessError):
            v.with_user(self.cashier).action_return_cash(*args)
        with patch.object(type(v), '_record', side_effect=UserError('injected')), self.assertRaisesRegex(UserError, 'injected'):
            m.action_return_cash(*args)
        self.assertEqual(s.bank_statement_id.balance_end, 440)
        for i in range(2):
            m.action_return_cash(*args)
        self.assertEqual(s.bank_statement_id.balance_end, 500)
        self.assertEqual(v.return_line_id.amount, 60)
        self.assertEqual(v.cash_statement_line_id.amount, -60)
        self.assertEqual(v.state, 'cash_returned')
        self.assertFalse(v.expense_move_id)
        with self.assertRaises(UserError):
            v.with_user(self.accountant).action_post_expense()
        if not v.reconciled_at:
            v.with_user(self.accountant).action_reconcile_return()
        self.assertTrue(v.reconciled_at)
        self.assertEqual(v.cash_move_id.line_ids.full_reconcile_id.reconciled_line_ids.move_id,
                         v.cash_move_id | v.return_move_id)

    def test_later_session(self):
        v = self.pay()
        m = v.with_user(self.manager)
        self.pos_session.close_session_from_ui({self.method.id: -25})
        with self.assertRaises(UserError):
            m.action_return_cash(self.pos_session.id, 25, 'Refund', True)
        self.config.open_ui()
        new = self.config.current_session_id
        new.set_opening_control(0, None)
        m.action_return_cash(new.id, 25, 'Refund', True)
        self.assertEqual(v.return_session_id, new)

    def test_report(self):
        v = self.pay()
        def html(user, records):
            return self.env['ir.actions.report'].with_user(user)._render_qweb_html(REPORT, records.ids)[0].decode()
        a = self.approve(v)
        self.assertIn('NOT POSTED', html(self.cashier, v))
        a.action_post_expense()
        body = html(self.accountant, v)
        self.assertIn(v.expense_move_id.name, body)
        self.assertIn('25.00', body)
        self.assertIn('Posted', body)
        self.assertNotIn(v.expense_move_id.name, html(self.cashier, v))
        with self.assertRaises(AccessError):
            html(self.second, v)
        with self.assertRaises(UserError):
            v.with_user(self.manager).action_return_cash(self.pos_session.id, 25, 'Refund', True)



    def test_inconsistent_history(self):
        # Construct damaged historical links independently of the public mutation guards.
        v = self.pay()
        m = v.with_user(self.manager)
        for changes in [dict(cash_move_id=False), dict(amount=26), dict(cash_statement_line_id=False)]:
            with self.assertRaises(UserError), self.env.cr.savepoint():
                super(Voucher, v).write(changes)
                m.action_approve()
        a = self.approve(v)
        for changes in [dict(approved_account_id=v.clearing_account_id.id),
                        dict(clearing_account_id=v.expense_account_id.id),
                        dict(posting_journal_id=v.cash_journal_id.id), dict(approved_amount=24),
                        dict(approved_account_id=self.foreign.account_id.id)]:
            with self.assertRaises(UserError), self.env.cr.savepoint():
                super(Voucher, v).write(changes)
                a.action_post_expense()
        with self.assertRaisesRegex(UserError, 'Waiting for POS'), self.env.cr.savepoint():
            super(Voucher, v).write(dict(cash_move_id=False))
            a.invalidate_recordset(['readiness'])
            self.assertIn('Waiting for POS', a.readiness)
            a.action_post_expense()

    def test_external_matching(self):
        v = self.pay()
        a = self.approve(v)
        clearing = v.clearing_account_id
        debit = v.cash_move_id.line_ids.filtered(lambda l: l.account_id == clearing)
        for amount in (10, 25):
            with self.assertRaisesRegex(UserError, 'Clearing entry'), self.env.cr.savepoint():
                entry = a.env['account.move'].create(dict(journal_id=v.posting_journal_id.id,
                    line_ids=[Command.create(dict(account_id=account.id, balance=value))
                              for account, value in [(clearing, -amount), (v.expense_account_id, amount)]]))
                entry.action_post()
                credit = entry.line_ids.filtered(lambda l: l.account_id == clearing)
                with self.assertRaises(UserError), self.env.cr.savepoint():
                    (debit | credit).reconcile()
                # Simulate an existing match from before voucher association.
                original = v.cash_move_id
                super(Voucher, v).write(dict(cash_move_id=False))
                (debit | credit).reconcile()
                super(Voucher, v).write(dict(cash_move_id=original.id))
                self.assertEqual(debit.amount_residual, 25 - amount)
                a.action_post_expense()

    def test_report_companies(self):
        v = self.pay()
        other = self.draft()
        self.cashier.sudo().company_ids = [Command.link(self.other['company'].id)]
        report = self.env['ir.actions.report'].with_user(self.cashier)
        with self.assertRaises(AccessError):
            report.with_context(allowed_company_ids=self.other['company'].ids)._render_qweb_html(REPORT, v.ids)
        other.with_user(self.manager).action_cancel()
        with self.assertRaises(AccessError):
            report.with_user(self.second)._render_qweb_html(REPORT, (v | other).ids)

    def test_return_session_rules(self):
        v = self.pay()
        alt = self.config.sudo().copy({'name': 'Alternate', 'pev_enabled': False})
        alt.open_ui()
        with self.assertRaises(AccessError):
            v.with_user(self.manager).action_return_cash(alt.current_session_id.id, 25, 'Refund', True)
        with patch.object(type(self.manager), '_has_cash_move_permission', return_value=False):
            with self.assertRaises(AccessError):
                v.with_user(self.manager).action_return_cash(self.pos_session.id, 25, 'Refund', True)

    def test_history_retention(self):
        module = self.env['ir.module.module'].sudo().search([('name', '=', 'gt_pos_counter_expense_vouchers')])
        v = self.pay()
        for operation in (module.button_uninstall, module.module_uninstall):
            with self.assertRaisesRegex(UserError, 'financial history'):
                operation()
        self.assertEqual(v.cash_move_id.state, 'posted')
        self.assertTrue(v.receipt_binary)

    def test_return_matching_rollback(self):
        v = self.pay()
        v.with_user(self.manager).action_return_cash(self.pos_session.id, 25, 'Refund', True)
        accountant = v.with_user(self.accountant)
        with patch.object(type(v), '_record', side_effect=UserError('injected')), self.assertRaisesRegex(UserError, 'injected'):
            accountant.action_reconcile_return()
        self.assertFalse((v.cash_move_id | v.return_move_id).line_ids.full_reconcile_id)
        self.assertFalse(v.reconciled_at)
        accountant.action_reconcile_return()
        self.assertTrue(v.reconciled_at)

    def test_unrelated_entry(self):
        journal = self.company.sudo().pev_journal_id
        move = self.env['account.move'].sudo().create(dict(journal_id=journal.id, line_ids=[
            Command.create(dict(account_id=self.company.sudo().pev_clearing_id.id, balance=5)),
            Command.create(dict(account_id=self.cat.account_id.id, balance=-5)),
        ]))
        move.action_post()
        reverse = move._reverse_moves()
        reverse.action_post()
        pair = (move | reverse).line_ids.filtered(lambda l: l.account_id == self.company.sudo().pev_clearing_id)
        pair.reconcile()
        self.assertTrue(pair.full_reconcile_id)
        pair.remove_move_reconcile()
        self.assertFalse(pair.full_reconcile_id)
