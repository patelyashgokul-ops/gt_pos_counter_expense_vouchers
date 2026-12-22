import base64
import io
import math
import re
import uuid

from PIL import Image

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes, BinaryValue

from .configuration import FINANCE, RECEIPT_WRITE, SEQ

LIMIT = 5 * 1024 * 1024
EDITABLE = {'amount', 'description', 'category_id', 'paid_to_name', 'expense_date', 'receipt_binary', 'receipt_filename'}
CONTEXT = {'company_id', 'pos_config_id', 'pos_session_id', 'request_uuid'}
STATES = [('draft', 'Draft'), ('pending_review', 'Pending Review'), ('needs_correction', 'Needs Correction'),
          ('approved', 'Approved'), ('posted', 'Posted'), ('cash_returned', 'Cash Returned'), ('cancelled', 'Cancelled')]


def prepare_receipt(env, vals):
    if 'receipt_binary' not in vals:
        if vals.get('receipt_filename'):
            raise ValidationError(env._("Upload the receipt with its filename."))
        vals.pop('receipt_filename', None)
        return
    value = vals['receipt_binary']
    if value is False or value is None:
        vals['receipt_filename'] = False
        return
    filename = vals.get('receipt_filename')
    if isinstance(value, dict):
        filename = value.get('filename') or filename
        value = value.get('content')
    if isinstance(value, BinaryValue):
        filename = value.filename or filename
        raw = value.content
    else:
        if not isinstance(value, (str, bytes)) or len(value) > 4 * ((LIMIT + 2) // 3):
            raise ValidationError(env._("Provide a base64 receipt up to 5 MB."))
        try:
            raw = base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValidationError(env._("Malformed receipt encoding.")) from exc
    if not raw or len(raw) > LIMIT:
        raise ValidationError(env._("Receipt must be nonempty and at most 5 MB."))
    try:
        with Image.open(io.BytesIO(raw), formats=['PNG', 'JPEG']) as image:
            fmt = image.format
            if image.width * image.height > 20000000 or getattr(image, 'is_animated', False):
                raise ValueError()
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ValidationError(env._("Upload a valid single JPEG or PNG image up to 20 megapixels.")) from exc
    filename = filename or ('receipt.png' if fmt == 'PNG' else 'receipt.jpg')
    if not isinstance(filename, str) or not re.fullmatch(r'[\w-][\w .()-]{0,110}\.(png|jpe?g)', filename, re.I) or (
            filename.lower().endswith('.png') != (fmt == 'PNG') or '..' in filename):
        raise ValidationError(env._("Use a simple filename matching the receipt image format."))
    vals.update(receipt_binary=BinaryBytes(raw, filename=filename), receipt_filename=filename)


class Voucher(models.Model):
    _name = SEQ
    _description = 'Counter Expense Voucher'
    _inherit = ['mail.thread']
    _order = 'expense_date desc, id desc'
    _check_company_auto = True

    name = fields.Char('Voucher Number', required=True, readonly=True, copy=False, default='New')
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 index=True, ondelete='restrict')
    currency_id = fields.Many2one('res.currency', default=lambda self: self.env.company.currency_id, required=True, readonly=True, ondelete='restrict')
    state = fields.Selection(STATES, required=True, default='draft', readonly=True, tracking=True, index=True)
    pos_config_id = fields.Many2one('pos.config', 'Point of Sale', required=True, check_company=True,
                                    ondelete='restrict', index=True)
    pos_session_id = fields.Many2one('pos.session', 'Session', required=True, check_company=True,
                                     ondelete='restrict', index=True)
    cashier_user_id = fields.Many2one('res.users', 'Cashier', required=True, readonly=True,
                                      index=True, ondelete='restrict', default=lambda self: self.env.user)
    expense_date = fields.Date(required=True, default=fields.Date.context_today, tracking=True)
    category_id = fields.Many2one('gt.pos.expense.category', required=True, check_company=True,
                                  ondelete='restrict', index=True, tracking=True)
    amount = fields.Monetary(required=True, tracking=True)
    description = fields.Text(required=True)
    paid_to_name = fields.Char('Paid to')
    receipt_binary = fields.Binary('Receipt', attachment=True, copy=False)
    receipt_filename = fields.Char(readonly=True, copy=False)
    has_receipt = fields.Boolean('Receipt attached', readonly=True, tracking=True)
    receipt_required = fields.Boolean(compute='_compute_receipt_required')
    request_uuid = fields.Char(required=True, readonly=True, copy=False, default=lambda self: str(uuid.uuid4()))
    expense_account_id = fields.Many2one('account.account', groups=FINANCE, readonly=True, ondelete='restrict')
    clearing_account_id = fields.Many2one('account.account', groups=FINANCE, readonly=True, ondelete='restrict')
    posting_journal_id = fields.Many2one('account.journal', groups=FINANCE, readonly=True, ondelete='restrict')
    cash_journal_id = fields.Many2one('account.journal', groups=FINANCE, readonly=True, ondelete='restrict')
    cash_statement_line_id = fields.Many2one('account.bank.statement.line', groups=FINANCE, readonly=True,
                                             check_company=True, ondelete='restrict')
    cash_move_id = fields.Many2one('account.move', groups=FINANCE, readonly=True, check_company=True, ondelete='restrict')
    expense_move_id = fields.Many2one('account.move', groups=FINANCE, readonly=True, check_company=True, ondelete='restrict')
    cancellation_reason = fields.Char(readonly=True)
    cancelled_by = fields.Many2one('res.users', readonly=True)
    cancelled_at = fields.Datetime(readonly=True)

    _number = models.Constraint('UNIQUE(company_id, name)', 'Voucher number already assigned.')
    _request = models.Constraint('UNIQUE(company_id, request_uuid)', 'Request already recorded. Check existing vouchers.')
    _cash = models.Constraint('UNIQUE(cash_statement_line_id)', 'Withdrawal already linked.')
    _posting = models.Constraint('UNIQUE(expense_move_id)', 'Posting already linked.')

    @api.onchange('company_id')
    def _onchange_currency(self):
        self.currency_id = self.company_id.currency_id

    @api.depends('pos_config_id.pev_require_receipt', 'category_id.receipt_required')
    def _compute_receipt_required(self):
        for rec in self:
            rec.receipt_required = rec.pos_config_id.pev_require_receipt or rec.category_id.receipt_required

    def _prepare_draft(self, vals):
        if 'description' in vals:
            if not isinstance(vals['description'], str) or not vals['description'].strip():
                raise ValidationError(_("Describe the expense."))
            vals['description'] = vals['description'].strip()
        if 'amount' in vals:
            currency = self.company_id.currency_id
            amount = vals['amount']
            if (type(amount) not in (int, float) or not 0 < amount < 1e15 or not math.isfinite(amount)
                    or currency.compare_amounts(amount, 0) <= 0 or currency.round(amount) != amount):
                raise ValidationError(_("Enter a positive amount in company currency using its rounding increment."))
        prepare_receipt(self.env, vals)
        if 'receipt_binary' in vals:
            vals['has_receipt'] = bool(vals['receipt_binary'])

    def _snapshot(self):
        self.ensure_one()
        config, session, cat = self.pos_config_id, self.pos_session_id, self.category_id
        company = self.company_id
        for record in (config, session, cat):
            record.check_access('read')
        if company not in self.env.companies or (not self.env.su and self.env.user not in config.pev_user_ids):
            raise AccessError(_("This counter is outside your assignments."))
        if (not cat.active or session.config_id != config or session.state != 'opened'
                or any(r.company_id != company for r in (config, session, cat))):
            raise ValidationError(_("Choose an open session and active category for this counter and company."))
        cat.sudo()._check_account()
        cash = config.sudo()._pev_cash_journal()
        return dict(expense_account_id=cat.sudo().account_id.id, cash_journal_id=cash.id,
                    clearing_account_id=company.sudo().pev_clearing_id.id,
                    posting_journal_id=company.sudo().pev_journal_id.id)

    def _draft_context(self):
        # Do not pass RPC defaults through to sequences or to Binary's sudo attachments.
        context = {k: v for k, v in self.env.context.items()
                   if not k.startswith(('default_', 'mail_', 'tracking_', 'ir_sequence_'))}
        return self.with_context(context, image_no_postprocess=True, pev_receipt_write=RECEIPT_WRITE)

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        model = self._draft_context()
        prepared, snapshots = [], []
        for values in vals_list:
            vals = dict(values)
            if set(vals) - EDITABLE - CONTEXT:
                raise AccessError(_("Only draft expense inputs may be supplied."))
            if not all(vals.get(k) for k in ('pos_config_id', 'pos_session_id', 'category_id', 'description', 'amount')):
                raise ValidationError(_("Provide counter, session, category, description and amount."))
            vals.setdefault('company_id', self.env.company.id)
            try:
                vals['request_uuid'] = str(uuid.UUID(str(vals.get('request_uuid', uuid.uuid4()))))
            except ValueError as exc:
                raise ValidationError(_("Invalid request UUID.")) from exc
            draft = model.new({key: vals[key] for key in ('company_id', 'pos_config_id', 'pos_session_id', 'category_id')})
            snapshots.append(draft._snapshot())
            draft._prepare_draft(vals)
            company = draft.company_id
            number = model.env['ir.sequence'].sudo().with_company(company).next_by_code(SEQ)
            if not number:
                raise ValidationError(_("Missing company voucher sequence."))
            vals.update(name=number, cashier_user_id=self.env.uid, currency_id=company.currency_id.id, state='draft')
            prepared.append(vals)
        records = super(Voucher, model).create(prepared)
        for record, snapshot in zip(records, snapshots):
            super(Voucher, record.sudo()).write(snapshot)
        return records.with_env(self.env)

    def _check_untouched(self):
        self.check_access('write')
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        for rec in self.sudo():
            if rec.state != 'draft' or rec.cash_statement_line_id or rec.cash_move_id or rec.expense_move_id:
                raise ValidationError(_("Only financially untouched drafts are editable."))

    def write(self, vals):
        self._check_untouched()
        if set(vals) - EDITABLE:
            raise AccessError(_("Voucher identity, workflow and financial fields are protected."))
        for record in self._draft_context():
            changes = dict(vals)
            record._prepare_draft(changes)
            super(Voucher, record).write(changes)
            snapshot = record._snapshot()
            if 'category_id' in changes:
                super(Voucher, record.sudo()).write(snapshot)
        return True

    def action_cancel(self):
        self._check_untouched()
        return super(Voucher, self._draft_context()).write(dict(state='cancelled', cancelled_by=self.env.uid,
                                  cancelled_at=fields.Datetime.now(), cancellation_reason=_("Draft withdrawn")))

    @api.ondelete(at_uninstall=False)
    def _preserve_history(self):
        raise AccessError(_("Cancel a draft to retain its history."))

    def _record_payment(self, method, line, digest):
        super().write(dict(cash_method_id=method.id, cash_statement_line_id=line.id,
                                       cash_move_id=line.move_id.id, request_digest=digest,
                                       submitted_at=fields.Datetime.now(), state='pending_review'))
