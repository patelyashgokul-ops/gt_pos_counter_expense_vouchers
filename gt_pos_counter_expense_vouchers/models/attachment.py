from odoo import api, models, _
from odoo.exceptions import AccessError

from .configuration import SEQ


class Attachment(models.Model):
    _inherit = 'ir.attachment'

    def _guard_pev(self, values):
        # Odoo Binary stores and removes attachments internally in superuser mode.
        if self.env.su:
            return
        for att in self.sudo():
            if (att.res_model == SEQ and att.res_field == 'receipt_binary') or (
                    values.get('res_model', att.res_model) == SEQ
                    and values.get('res_field', att.res_field) == 'receipt_binary'):
                raise AccessError(_("Change receipt evidence through its draft voucher."))

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                model = vals.get('res_model', self.env.context.get('default_res_model'))
                field = vals.get('res_field', self.env.context.get('default_res_field'))
                if model == SEQ and field == 'receipt_binary':
                    raise AccessError(_("Upload receipts through a draft voucher."))
        return super().create(vals_list)

    def write(self, vals):
        self._guard_pev(vals)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _protect_pev_receipts(self):
        self._guard_pev({})
