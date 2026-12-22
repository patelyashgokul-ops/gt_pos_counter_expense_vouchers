import base64
import io

from PIL import Image

from odoo import Command
from odoo.tests.common import new_test_user
from odoo.addons.point_of_sale.tests.common import TestPoSCommon

MODULE = 'gt_pos_counter_expense_vouchers'


def picture(fmt):
    data = io.BytesIO()
    Image.new('RGB', (12, 18), 'white').save(data, fmt)
    return base64.b64encode(data.getvalue()).decode()


class ExpenseCommon(TestPoSCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other = cls.setup_other_company()
        cls.category = cls.env['gt.pos.expense.category'].sudo()
        cls.model = cls.env['gt.pos.expense.voucher']
        cls.config = cls.basic_config
        cls.png, cls.jpg, cls.invalid = picture('PNG'), picture('JPEG'), picture('GIF')
        cls.categories = []
        for data in (cls.company_data, cls.other):
            company = data['company'].sudo()
            clearing = cls.env['account.account'].sudo().with_company(company).create({
                'name': 'Test Clearing', 'code': 'GT163', 'account_type': 'asset_current',
                'reconcile': True, 'company_ids': [Command.set(company.ids)],
            })
            company.write(dict(pev_clearing_id=clearing.id, pev_journal_id=data['default_journal_misc'].id))
            cls.categories.append(cls.category.with_company(company).create(dict(
                name='Cleaning', code=' clean ', company_id=company.id, account_id=data['default_account_expense'].id)))
        cls.cat, cls.foreign = cls.categories

        def user(login, role=None):
            groups = 'point_of_sale.group_pos_user'
            if role:
                groups += ',' + MODULE + '.group_' + role
            if role == 'accountant':
                groups += ',account.group_account_manager'
            return new_test_user(cls.env, login='pev_' + login, groups=groups,
                                 company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)])

        cls.cashier = user('one', 'cashier')
        cls.second = user('two', 'cashier')
        cls.manager = user('manager', 'manager')
        cls.accountant = user('finance', 'accountant')
        cls.outsider = user('ordinary')
        cls.config.sudo().write(dict(pev_enabled=True, pev_user_ids=[Command.set(
            [cls.cashier.id, cls.second.id, cls.manager.id])]))
        cls.config.open_ui()
        cls.pos_session = cls.config.current_session_id
        cls.pos_session.set_opening_control(0, None)
        cls.values = dict(pos_config_id=cls.config.id, pos_session_id=cls.pos_session.id, category_id=cls.cat.id,
                          company_id=cls.company.id, description='  Cleaning supplies  ', amount=4.25)

    def draft(self, **values):
        return self.model.with_user(self.cashier).create(self.values | values)
