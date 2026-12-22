from . import models


def post_init_hook(env):
    env['res.company'].sudo().search([])._ensure_pev_sequence()
