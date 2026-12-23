def migrate(cr, version):
    # Before corrections existed all submitted classifications and uploads were original.
    cr.execute("""
        UPDATE gt_pos_expense_voucher
           SET original_category_id = category_id,
               revision = 1,
               receipt_revision = CASE WHEN has_receipt THEN 1 ELSE 0 END,
               uploader_id = CASE WHEN has_receipt THEN cashier_user_id END,
               uploaded_at = CASE WHEN has_receipt THEN submitted_at END
         WHERE submitted_at IS NOT NULL AND original_category_id IS NULL
    """)
