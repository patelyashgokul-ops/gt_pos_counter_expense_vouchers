import base64
from uuid import uuid4

from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged, Form
from odoo.tools import mute_logger

from .common import ExpenseCommon


@tagged('post_install', '-at_install')
class TestPhaseOne(ExpenseCommon):

    def test_01_views(self):
        for model in (self.model, self.category):
            for view in ('form', 'list', 'search'):
                self.assertIn('arch', model.with_user(self.cashier).get_view(view_type=view))
        self.assertTrue(self.env['res.config.settings']._fields['pev_clearing_id'].related)

    def test_02_defaults(self):
        self.assertFalse(self.other_currency_config.pev_enabled)
        self.assertTrue(self.other_currency_config.pev_require_receipt)

    def test_03_mapping(self):
        vals = {'pev_journal_id': self.company_data['default_journal_misc'].id}
        with self.assertRaises(AccessError):
            self.company.with_user(self.accountant).write(vals)
        self.accountant.sudo().group_ids |= self.env.ref('base.group_erp_manager')
        self.company.with_user(self.accountant).write(vals)
        self.assertEqual(self.config.sudo()._pev_cash_journal(), self.cash_pm1.journal_id)

    def test_04_invalid_clearing(self):
        for account in (False, self.sales_account.id, self.receivable_account.id, self.cat.account_id.id):
            with self.assertRaises(ValidationError):
                self.company.sudo().pev_clearing_id = account

    def test_05_invalid_journal(self):
        with self.assertRaises(ValidationError):
            self.company.sudo().pev_journal_id = self.invoice_journal

    def test_06_wrong_company(self):
        for field in ('pev_journal_id', 'pev_clearing_id'):
            with self.assertRaises(ValidationError):
                self.company.sudo()[field] = self.foreign.company_id[field]

    def test_07_category(self):
        self.assertEqual(self.cat.code, 'CLEAN')
        self.assertEqual(self.foreign.code, self.cat.code)
        with self.assertRaises(ValidationError):
            self.cat.name = ' '

    @mute_logger('odoo.sql_db')
    def test_08_duplicate(self):
        with self.assertRaises(UniqueViolation):
            self.cat.copy({'code': 'clean'})

    def test_09_account(self):
        with self.assertRaises(ValidationError):
            self.cat.account_id = self.sales_account

    def test_10_protect(self):
        self.draft()
        with self.assertRaises(ValidationError):
            self.cat.unlink()
        self.cat.active = False
        with self.assertRaises(ValidationError):
            self.draft()

    def test_11_draft(self):
        rec = self.draft()
        self.assertEqual((rec.state, rec.description, rec.amount), ('draft', 'Cleaning supplies', 4.25))
        self.assertEqual(rec.sudo().expense_account_id, self.cat.account_id)
        self.assertTrue(rec.receipt_required)
        self.assertFalse(rec.has_receipt)

    def test_12_numbers(self):
        first, second = self.draft(), self.draft()
        self.assertRegex(first.name, r'^PEV/\d{4}/\d{5}$')
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(self.env['ir.sequence'].sudo().search_count([
            ('code', '=', self.model._name), ('company_id', 'in', [self.company.id, self.foreign.company_id.id])]), 2)

    def test_13_to_15_amount(self):
        for value in (0, -1, 0.001, 1.234, float('nan'), float('inf'), -float('inf'), 'abc', True):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.draft(amount=value)

    def test_16_description(self):
        with self.assertRaises(ValidationError):
            self.draft(description=' ')

    def test_17_session(self):
        with self.assertRaises(ValidationError):
            self.draft(pos_session_id=False)
        with self.assertRaises(ValidationError):
            self.model.sudo().create(self.values | {'pos_config_id': self.other_currency_config.id})

    def test_18_foreign(self):
        with self.assertRaises(UserError):
            self.draft(category_id=self.foreign.id)

    def test_19_receipt(self):
        rec = self.draft(receipt_binary={'content': self.png, 'filename': 'shop.png'})
        self.assertEqual(rec.receipt_binary.content, base64.b64decode(self.png))
        self.assertTrue(rec.has_receipt)
        rec.write({'receipt_binary': self.jpg})
        self.assertEqual(rec.receipt_filename, 'receipt.jpg')
        rec.receipt_binary = False
        self.assertFalse(rec.has_receipt)

    def test_20_to_22_invalid_file(self):
        for value in (self.invalid, '!!!', 'TVqQAA==', base64.b64encode(b'x' * (5242881)), self.png[:40]):
            with self.assertRaises(ValidationError):
                self.draft(receipt_binary=value)
        with self.assertRaises(ValidationError):
            self.draft(receipt_binary=self.png, receipt_filename='../x.png')

    def test_23_own(self):
        rec = self.draft()
        rec.amount = 6
        self.assertEqual(rec.cashier_user_id, self.cashier)
        self.assertEqual(rec.with_user(self.manager).amount, 6)
        self.assertIn(rec, self.model.with_user(self.accountant).search([]))

    def test_24_other(self):
        rec = self.draft()
        for user in (self.second, self.outsider):
            with self.assertRaises(AccessError):
                rec.with_user(user).read(['name'])
        self.config.sudo().write({'pev_user_ids': [Command.unlink(self.manager.id)]})
        self.assertFalse(rec.with_user(self.manager).has_access('read'))

    def test_25_mapping_security(self):
        with self.assertRaises(AccessError):
            self.cat.with_user(self.cashier).name = 'Other'
        with self.assertRaises(AccessError):
            self.config.with_user(self.cashier).pev_require_receipt = False
        with self.assertRaises(AccessError):
            self.company.with_user(self.cashier).pev_clearing_id = False

    def test_26_27_protected(self):
        rec = self.draft()
        for values in ({'state': 'posted'}, {'cash_move_id': 1}, {'cashier_user_id': self.second.id},
                       {'expense_account_id': 1}, {'request_uuid': str(uuid4())}, {'company_id': self.company.id}):
            with self.assertRaises(AccessError):
                rec.write(values)
        with self.assertRaises(AccessError):
            rec.with_user(self.accountant).action_cancel()

    def test_28_companies(self):
        with self.assertRaises(AccessError):
            self.foreign.with_user(self.cashier).read(['code'])
        self.assertNotIn(self.foreign, self.category.with_user(self.manager).search([]))

    def test_29_attachment(self):
        rec = self.draft(receipt_binary=self.png)
        att = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', rec._name), ('res_id', '=', rec.id), ('res_field', '=', 'receipt_binary')]).ensure_one()
        self.assertFalse(att.public or att.access_token)
        self.assertTrue(att.with_user(self.cashier).has_access('read'))
        with self.assertRaises(AccessError):
            att.with_user(self.second).read(['raw'])
        with self.assertRaises(AccessError):
            att.with_user(self.cashier).write({'public': True})
        rec.action_cancel()
        with self.assertRaises(AccessError):
            att.with_user(self.cashier).unlink()

    def test_30_cancel(self):
        rec = self.draft()
        rec.action_cancel()
        self.assertEqual(rec.state, 'cancelled')
        self.assertEqual(rec.cancelled_by, self.cashier)
        with self.assertRaises(ValidationError):
            rec.receipt_binary = self.png

    def test_31_reference(self):
        with self.assertRaises(AccessError):
            self.draft().name = 'NEW'

    @mute_logger('odoo.sql_db')
    def test_32_retry(self):
        key = str(uuid4())
        self.draft(request_uuid=key)
        for amount in (4.25, 8):
            with self.assertRaises(UniqueViolation):
                self.draft(request_uuid=key.upper(), amount=amount)

    def test_33_bypass(self):
        model = self.model.with_user(self.cashier).with_context(default_state='posted', default_cash_move_id=1)
        with self.assertRaises(AccessError):
            model.create(self.values | {'state': 'approved'})
        rec = model.create(self.values)
        self.assertFalse(rec.sudo().cash_move_id)
        self.assertEqual(rec.state, 'draft')

    def test_34_no_movement(self):
        def counts():
            return [self.env[m].sudo().search_count([]) for m in ('account.bank.statement.line', 'account.move')]
        before = counts()
        self.draft().action_cancel()
        self.assertEqual(before, counts())

    def test_35_standard_pos(self):
        self.session.try_cash_in_out('in', 10, 'Float', self.env.user.partner_id.id)
        self.session.try_cash_in_out('out', 2, 'Change', self.env.user.partner_id.id)
        self.assertEqual(sum(self.session.bank_statement_line_ids.mapped('amount')), 8)

    def test_backend_form(self):
        with Form(self.model.with_user(self.cashier)) as form:
            form.pos_config_id = self.config
            form.pos_session_id = self.session
            form.category_id = self.cat
            form.amount = 2
            form.description = 'Paper'
        self.assertEqual(form.record.state, 'draft')
