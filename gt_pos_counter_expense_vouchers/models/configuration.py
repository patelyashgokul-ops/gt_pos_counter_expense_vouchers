from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

ROLE = 'gt_pos_counter_expense_vouchers.group_accountant'
FINANCE = 'account.group_account_manager'
SEQ = 'gt.pos.expense.voucher'
RECEIPT_WRITE = object()


def check_mapping_rights(env):
    if not env.su and not (env.user.has_group(ROLE) and env.user.has_group(FINANCE)):
        raise AccessError(env._("Financial configuration requires both expense accountant and accounting administrator rights."))


def validate_account(account, company, kind):
    if not (account and account.active and account.account_type == kind
            and account.filtered_domain(account._check_company_domain(company))
            and (not account.currency_id or account.currency_id == company.currency_id)):
        raise ValidationError(company.env._("Select an active account of the correct type for this company and currency."))


class Company(models.Model):
    _inherit = 'res.company'

    pev_clearing_id = fields.Many2one('account.account', 'POS Expense Clearing Account',
                                     groups=FINANCE, ondelete='restrict', copy=False)
    pev_journal_id = fields.Many2one('account.journal', 'POS Expense Posting Journal',
                                    groups=FINANCE, ondelete='restrict', copy=False)

    def _ensure_pev_sequence(self):
        for company in self:
            sequences = self.env['ir.sequence'].sudo().with_context({}, active_test=False).with_company(company)
            if not sequences.search_count([('company_id', '=', company.id), ('code', '=', SEQ)]):
                sequences.create(dict(name='Counter Expense Vouchers', company_id=company.id,
                                      code=SEQ, prefix='PEV/%(year)s/', padding=5))

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(
            v.get(key, self.env.context.get('default_' + key))
            for v in vals_list for key in ('pev_clearing_id', 'pev_journal_id')
        ):
            check_mapping_rights(self.env)
        records = super().create(vals_list)
        records._ensure_pev_sequence()
        return records

    def write(self, vals):
        if {'pev_clearing_id', 'pev_journal_id'} & vals.keys():
            check_mapping_rights(self.env)
            if not self.env.su and self - self.env.companies:
                raise AccessError(_("Activate the company before changing its accounts."))
        return super().write(vals)

    @api.constrains('pev_clearing_id', 'pev_journal_id')
    def _check_pev_settings(self):
        for company in self:
            enabled = self.env['pos.config'].sudo().with_context(active_test=False).search_count(
                [('company_id', '=', company.id), ('pev_enabled', '=', True)])
            company._validate_pev_accounts(bool(enabled))

    def _validate_pev_accounts(self, required=True):
        self.ensure_one()
        account, journal = self.pev_clearing_id, self.pev_journal_id
        if account or required:
            validate_account(account, self, 'asset_current')
            if not account.reconcile:
                raise ValidationError(_("Enable reconciliation on the clearing account."))
        if journal or required:
            if not (journal.active and journal.type == 'general' and journal.company_id == self
                    and (not journal.currency_id or journal.currency_id == self.currency_id)):
                raise ValidationError(_("Select an active general journal in the company currency."))


class Settings(models.TransientModel):
    _inherit = 'res.config.settings'

    pev_clearing_id = fields.Many2one(related='company_id.pev_clearing_id', readonly=False, groups=FINANCE)
    pev_journal_id = fields.Many2one(related='company_id.pev_journal_id', readonly=False, groups=FINANCE)


class PosConfig(models.Model):
    _inherit = 'pos.config'

    pev_enabled = fields.Boolean('Enable Counter Expense Vouchers', copy=False)
    pev_require_receipt = fields.Boolean('Require Receipt Evidence', default=True)
    pev_user_ids = fields.Many2many('res.users', 'gt_pev_counter_user_rel', 'config_id', 'user_id',
                                   string='Assigned cashiers and managers', copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if any(v.get(key, self.env.context.get('default_' + key))
               for v in vals_list for key in ('pev_enabled', 'pev_user_ids')):
            self._check_pev_admin()
        return super().create(vals_list)

    def write(self, vals):
        if {'pev_enabled', 'pev_require_receipt', 'pev_user_ids'} & vals.keys():
            self._check_pev_admin()
        return super().write(vals)

    def _check_pev_admin(self):
        if not self.env.su and not self.env.user.has_group('point_of_sale.group_pos_manager'):
            raise AccessError(_("Only POS administrators can configure counter expenses."))

    @api.constrains('pev_enabled', 'payment_method_ids', 'company_id', 'journal_id', 'pricelist_id')
    def _check_pev_enabled(self):
        for config in self.filtered('pev_enabled'):
            config.sudo()._pev_cash_journal()

    def _pev_cash_journal(self):
        self.ensure_one()
        company = self.company_id
        company._validate_pev_accounts()
        method = self._get_cash_payment_method()
        journal = method.journal_id
        if not (self.pev_enabled and self.active and self.currency_id == company.currency_id
                and method.active and method.company_id == company and journal.active
                and journal.company_id == company and journal.type == 'cash'
                and (not journal.currency_id or journal.currency_id == company.currency_id)):
            raise ValidationError(_("Enable vouchers on an active POS with a company-currency cash method."))
        validate_account(journal.default_account_id, company, 'asset_cash')
        return journal


class Category(models.Model):
    _name = 'gt.pos.expense.category'
    _description = 'Counter Expense Category'
    _order = 'sequence, name, id'
    _check_company_auto = True

    name = fields.Char(required=True)
    code = fields.Char(required=True)
    active = fields.Boolean(default=True)
    sequence = fields.Integer(default=10)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 index=True, ondelete='restrict')
    account_id = fields.Many2one('account.account', 'Expense Account', required=True, groups=FINANCE,
                                 check_company=True, ondelete='restrict')
    receipt_required = fields.Boolean()
    note = fields.Text()
    _code_unique = models.Constraint('UNIQUE(company_id, code)', 'Category code already exists in this company.')

    def _normalized(self, values):
        check_mapping_rights(self.env)
        values = dict(values)
        for key in ('name', 'code'):
            if key in values:
                value = (values[key] or '').strip()
                if not value:
                    raise ValidationError(_("Category name and code cannot be blank."))
                values[key] = value.upper() if key == 'code' else value
        return values

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._normalized(self._add_missing_default_values(v)) for v in vals_list])

    def write(self, vals):
        if 'company_id' in vals and any(cat.company_id.id != vals['company_id'] for cat in self):
            raise ValidationError(_("Create a separate category for each company."))
        return super().write(self._normalized(vals))

    @api.constrains('account_id', 'company_id')
    def _check_account(self):
        for cat in self:
            validate_account(cat.account_id, cat.company_id, 'expense')

    @api.ondelete(at_uninstall=False)
    def _protect_used(self):
        check_mapping_rights(self.env)
        if self.env[SEQ].sudo().search_count([('category_id', 'in', self.ids)]):
            raise ValidationError(_("Archive categories used on vouchers."))
