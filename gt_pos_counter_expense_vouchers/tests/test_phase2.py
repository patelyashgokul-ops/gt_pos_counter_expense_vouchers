from unittest.mock import patch
from uuid import uuid4

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged
from odoo.addons.point_of_sale.tests.common import CommonPosTest

from .common import ExpenseCommon


@tagged('post_install', '-at_install')
class TestWithdrawal(ExpenseCommon, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for user in (cls.cashier, cls.second, cls.manager):
            user.sudo().write({'group_ids': [Command.link(cls.env.ref('point_of_sale.group_pos_manager').id)]})
        cls.register = cls.pos_session.with_user(cls.cashier)
        cls.method = cls.config._get_cash_payment_method()

    def setUp(self):
        super().setUp()
        self.payload = dict(request_uuid=str(uuid4()), category_id=self.cat.id, amount=25,
                            description='Cleaning', receipt_binary=self.png, receipt_filename='soap.png')

    def submit(self, **updates):
        return self.register.submit_counter_expense(self.payload | updates)

    def voucher(self):
        return self.model.sudo().search([('request_uuid', '=', self.payload['request_uuid'])])

    def test_ledger(self):
        self.assertTrue(self.register.pev_options())
        result = self.submit()
        v = self.voucher()
        self.assertEqual(v.state, 'pending_review')
        self.assertEqual(v.cashier_user_id, self.cashier)
        self.assertEqual(v.cash_method_id, self.method)
        self.assertEqual(v.cash_statement_line_id.pos_session_id, self.pos_session)
        self.assertEqual(v.cash_statement_line_id.amount, -25)
        self.assertFalse(v.expense_move_id)
        self.assertEqual(v.cash_move_id.state, 'posted')
        self.assertEqual({l.account_id: l.balance for l in v.cash_move_id.line_ids},
                         {self.company.sudo().pev_clearing_id: 25, self.method.journal_id.default_account_id: -25})
        self.assertTrue(v.with_user(self.cashier).receipt_binary)
        self.assertEqual(result, self.register.pev_status(self.payload['request_uuid']))
        self.assertEqual(result, self.submit(description=' Cleaning ', amount=25.0))
        self.assertEqual(self.register.pev_history()['total'], 25)
        self.assertEqual(self.register.with_user(self.second).pev_history()['rows'], [])
        self.assertEqual(self.register.with_user(self.manager).pev_history()['rows'], [result])
        self.assertEqual(self.register.pev_count, 1)
        with self.assertRaises(UserError):
            self.submit(amount=26)
        for operation, arg in [('pev_status', self.payload['request_uuid']), ('submit_counter_expense', self.payload)]:
            with self.assertRaises(AccessError):
                getattr(self.register.with_user(self.second), operation)(arg)
        old = v.clearing_account_id
        self.company.sudo().pev_clearing_id = old.copy({'code': 'PEV999'})
        self.assertEqual(v.clearing_account_id, old)

    def test_guard(self):
        self.submit()
        v = self.voucher()
        line = v.cash_statement_line_id
        for record, vals in [(v, {'amount': 3}), (line, {'amount': -3}),
                             (v.cash_move_id, {'state': 'draft'}),
                             (v.cash_move_id.line_ids, {'account_id': v.expense_account_id.id})]:
            with self.assertRaises(UserError):
                record.write(vals)
            with self.assertRaises(UserError):
                record.unlink()
        with self.assertRaises(UserError):
            self.register.delete_cash_in_out(line.id, self.cashier.partner_id.id)

    def test_inputs(self):
        for vals in [dict(category_id=c) for c in (0, True, 99999999, self.foreign.id)] + [
            dict(amount=a) for a in (0, -1, True, 0.001, '25', float('nan'))
        ] + [dict(description='  '), dict(request_uuid='bad'), dict(cashier_user_id=self.manager.id),
             dict(company_id=self.company.id), dict(clearing_account_id=1), dict(state='posted'),
             dict(receipt_binary='', receipt_filename=''), dict(receipt_binary=self.invalid),
             dict(receipt_binary=self.jpg), dict(receipt_binary='A' * 6990510)]:
            with self.subTest(keys=list(vals)), self.assertRaises(UserError):
                self.submit(**vals)
        self.cat.active = False
        with self.assertRaises(UserError):
            self.submit()
        self.assertFalse(self.voucher())

    def test_access(self):
        with self.assertRaises(AccessError):
            self.register.with_user(self.outsider).submit_counter_expense(self.payload)
        self.config.sudo().pev_user_ids = [Command.unlink(self.cashier.id)]
        with self.assertRaises(AccessError):
            self.submit()
        self.config.sudo().pev_user_ids = [Command.link(self.cashier.id)]
        self.config.sudo().pev_enabled = False
        self.assertFalse(self.register.pev_options())
        with self.assertRaises(UserError):
            self.submit()
        self.config.sudo().pev_enabled = True
        self.pos_session.sudo().state = 'closed'
        with self.assertRaises(UserError):
            self.submit()

    def test_native_rights(self):
        with patch.object(type(self.cashier), '_has_cash_move_permission', return_value=False):
            self.assertFalse(self.register.pev_options())
            with self.assertRaises(AccessError):
                self.submit()
        with patch.object(type(self.config), '_get_cash_payment_method', return_value=self.method.browse()):
            with self.assertRaises(UserError):
                self.submit()
        with patch.object(type(self.company), '_validate_pev_accounts', side_effect=UserError('invalid mapping')):
            with self.assertRaisesRegex(UserError, 'invalid mapping'):
                self.submit()
        self.assertFalse(self.voucher())

    def test_company(self):
        self.submit()
        other = self.other['company']
        self.cashier.sudo().write({'company_ids': [Command.link(other.id)]})
        foreign_session = self.register.with_context(allowed_company_ids=[other.id])
        with self.assertRaises(AccessError):
            foreign_session.submit_counter_expense(self.payload)
        with self.assertRaises(AccessError):
            foreign_session.pev_status(self.payload['request_uuid'])
        with self.assertRaises(AccessError):
            self.voucher().with_env(foreign_session.env).read(['receipt_binary'])

    def test_evidence_http(self):
        self.submit()
        v = self.voucher()
        v.with_user(self.manager).action_request_correction('Replace evidence')
        v.with_user(self.cashier).write(dict(receipt_binary=self.jpg, receipt_filename='replacement.jpg'))
        event = v.event_ids.filtered('evidence')
        path = f'/web/content/{event._name}/{event.id}/evidence'
        self.authenticate(self.cashier.login, self.cashier.login)
        self.assertEqual(self.url_open(path).content, event.evidence.content)
        self.authenticate(self.second.login, self.second.login)
        self.assertIn(self.url_open(path).status_code, (403, 404))
        report = f'/report/html/gt_pos_counter_expense_vouchers.voucher_print/{v.id}'
        response = self.url_open(report)
        self.assertNotIn(v.name.encode(), response.content)
        self.assertGreaterEqual(response.status_code, 400)

    def test_tour(self):
        self.start_tour(f'/pos/ui/{self.config.id}', 'CounterExpenseValidation',
                        login=self.cashier.login, timeout=120)
        self.assertFalse(self.register.pev_history()['rows'])

    def test_rollback(self):
        def counts():
            return [self.env[m].sudo().search_count([]) for m in
                    ('ir.attachment', 'account.bank.statement.line', 'account.move', self.model._name)]
        for model, method in [(self.method, '_create_payment_line'), (self.model, '_record_payment')]:
            before = counts()
            with patch.object(type(model), method, side_effect=UserError('injected')), self.assertRaisesRegex(UserError, 'injected'):
                self.submit()
            self.assertEqual(before, counts())

    def order(self, price, refund=False):
        product = self.env['product.product'].create(dict(name='Paper', list_price=price, taxes_id=[Command.clear()]))
        payment = dict(payment_method_id=self.method.id)
        self.pos_config_usd = self.config
        return CommonPosTest.create_backend_pos_order(self, dict(pos_config=self.config, payment_data=[payment],
            line_data=[dict(product_id=product.id, qty=1)], refund_data=[payment] if refund else []))

    def test_refund(self):
        order, refund = self.order(12, True)
        self.assertEqual(order.amount_total, -refund.amount_total)
        self.assertEqual(self.pos_session.get_closing_control_data()['default_cash_details']['amount'], 0)

    def test_close(self):
        s = self.pos_session
        s._handle_cash_statement_entries({self.method.id: 1000})
        self.order(300)
        for kind, amount in [('in', 100), ('out', 50)]:
            s.try_cash_in_out(kind, amount, 'Float', self.env.user.partner_id.id)
        for _ in range(2):
            self.submit()
            details = s.get_closing_control_data()['default_cash_details']
            self.assertEqual(details['payment_amount'], 300)
            self.assertEqual(details['amount'], 1325)
        s.close_session_from_ui({self.method.id: 1325})
        self.assertEqual(s.state, 'closed')
        self.assertEqual(s.bank_statement_id.balance_end, 1325)
        self.assertEqual(self.submit()['reference'], self.voucher().name)
        with self.assertRaises(UserError):
            self.submit(request_uuid=str(uuid4()))

        voucher = self.voucher()
        voucher.with_user(self.manager).action_approve()
        accountant = voucher.with_user(self.accountant)
        accountant.action_post_expense()
        self.assertEqual(accountant.action_post_expense()['res_id'], voucher.expense_move_id.id)
        self.assertEqual(voucher.state, 'posted')
        self.assertEqual(s.bank_statement_id.balance_end, 1325)
        self.assertEqual(voucher.expense_move_id.line_ids.filtered(
            lambda line: line.account_id == voucher.approved_account_id).debit, 25)
        self.assertTrue(voucher.cash_move_id.line_ids.full_reconcile_id)
        self.assertIn(voucher.name, accountant.env['ir.actions.report']._render_qweb_html(
            'gt_pos_counter_expense_vouchers.voucher_print', voucher.ids)[0].decode())

    def _ordinary_operations(self):
        s = self.pos_session
        self.order(12, True)
        self.method = self.bank_pm1
        self.order(18, True)
        self.method = self.cash_pm1
        partner = self.cashier.partner_id.id
        self.register.try_cash_in_out('in', 8, 'Change', partner)
        self.register.try_cash_in_out('out', 3, 'Float', partner)
        line = s.bank_statement_line_ids.filtered(lambda l: l.amount == -3)
        self.register.delete_cash_in_out(line.id, partner)
        self.assertFalse(line.exists())
        self.assertEqual(s.get_closing_control_data()['default_cash_details']['amount'], 8)
        s.close_session_from_ui({self.method.id: 8})
        self.assertEqual(s.state, 'closed')
        self.assertEqual(s.bank_statement_id.balance_end, 8)
        self.assertFalse(self.model.sudo().search([('pos_session_id', '=', s.id)]))

    def test_ordinary_enabled(self):
        self._ordinary_operations()

    def test_ordinary_disabled(self):
        self.config.sudo().pev_enabled = False
        self._ordinary_operations()
