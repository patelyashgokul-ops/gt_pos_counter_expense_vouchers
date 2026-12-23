# POS Counter Expense Vouchers

Golok Technology · Odoo 20 Community · USD 29 · OPL-1

Record gross operating expenses paid directly from a cash drawer. A backend draft does not withdraw money. Start an actual payment in the online POS. Use a unique Odoo login for each cashier. Shared logins identify the authenticated account only, even when employees switch at the register.

## Set up one company at a time

1. Back up the database and filestore together. Place the gt_pos_counter_expense_vouchers folder on your addons path, restart Odoo, update the Apps list in developer mode, clear the Apps filter and install POS Counter Expense Vouchers. Dependencies are Point of Sale, Accounting and Mail. Test on a staging copy first.
2. In Settings → Users & Companies → Groups (developer mode), assign the expense groups below alongside the corresponding native permissions. Users need POS access to use the POS menus.
3. In Point of Sale → Dashboard, open the counter menu → Configure → Counter Expenses. Assign the intended cashiers and managers. Leave the feature off until accounting setup is complete.
4. A qualified accounting administrator with Counter Expense Accountant, Settings, company write and POS administration access should open Point of Sale → Configuration → Settings → Counter Expenses. Select a dedicated active reconcilable current asset account for Expense clearing.
5. Select an active company general journal for Expense posting and save. Use company currency throughout. Do not reuse the cash liquidity account for clearing.
6. In Point of Sale → Counter Expenses → Expense Categories, enter a unique code, name and active operating expense account for each category. Archive obsolete categories.
7. Return to Configure → Counter Expenses. Verify the counter has a company-currency cash payment method and enable vouchers.
8. Set Require Receipt Evidence. Either the category or the counter can require a receipt. Save and reopen the POS.
9. Open the register, enter opening cash and confirm the active company. Repeat setup independently for each company. Never reuse another company's journals or categories.
10. In the register menu choose Counter Expense. Select a category, enter the positive amount at currency precision, describe the purchase, optionally identify the recipient and choose a receipt. Use one valid JPEG or PNG up to 5 MiB and 20 megapixels with a simple matching filename. Check the preview and amount before Confirm Cash Payment. Keep the returned reference.
11. In Point of Sale → Counter Expenses → Pending Review, check the cashier, evidence and classification. Approve Expense freezes the current classification. For errors, use Return for Correction with a reason. The original cashier or assigned manager can update the category, description, recipient or receipt and Resubmit for Review even after closing. History retains replaced evidence. No second payment is needed.
12. Check the native withdrawal and close the register normally. In this build the native cash move posts at withdrawal. If recognition is missing, investigate the original movement. Never create a substitute withdrawal.
13. Under Ready to Post check the readiness message for each approved voucher. Post Expense uses today's permitted accounting date. Use All Expense Vouchers → Accounting to inspect the links with accounting administration access.
14. Verify that the original move debits clearing and credits cash once. Classification debits the approved expense and credits original clearing. Confirm the two clearing items share one full reconciliation with zero residual. Other vouchers can still be outstanding. Print Voucher generates a PDF reflecting the current status. Store printed evidence securely.

## Permissions and operating controls

- Counter Expense Cashier covers the user's own assigned-counter records. Cash movements also require native cash rights, provided here by POS administrator or native billing access. Review the wider rights these confer before assignment.
- Counter Expense Manager reviews assigned counters and can record full returns with cash rights. Counter Expense Accountant needs native billing and journal permissions for posting and reconciliation. Account mappings require accounting administration. Roles may overlap and self-approval is possible. Separate accounts and permissions if independent review is required.
- For an actual full refund before posting, choose Record Full Cash Return on the voucher. Select an open session on the same counter with its original cash journal, enter the reason and confirm physical receipt. A separate cash-in preserves the withdrawal. If outstanding, use the Returned Cash Awaiting Reconciliation filter and have an accountant choose Reconcile Returned Cash. Session history shows gross withdrawals before returns.
- Cancel only untouched drafts. Posted vouchers are protected. For classification mistakes after posting, have an authorized accountant assess a separate balanced expense reclassification referencing the original voucher. Leave cash and the original match intact.

## Troubleshooting

- **Missing action** — Check connectivity, active company, counter assignment, role, native cash rights, open session, cash method and feature switch.
- **Receipt rejected** — Check actual format, dimensions, size and extension. A renamed PDF is invalid.
- **Submission failed** — Read the validation message and correct the input. For an uncertain result, reconnect in the same tab and use Check status or Retry same request. Check Session history and All Expense Vouchers with a manager before any new payment. Never repeat a physical payment to recover a response.
- **Posting blocked** — Verify approval, original journal, account availability and linked posted withdrawal. Resolve locks under company policy and retry on a permitted day. The voucher does not silently move a locked date.
- **Clearing blocked** — Inspect both linked items, residuals and existing matches with an accountant. Never force a match by amount or bypass entry protections.
- **Return unavailable** — Verify full receipt, eligible unposted state, manager assignment, original counter, journal and live session.
- **Retiring the feature** — Finish open cases and disable each counter. Uninstall is blocked after submission. Removing an unused installation can erase drafts and settings. Preserve a tested database and matching filestore backup before changes. Do not remove module files from a live database.

## Scope and support

Online, company currency, one approval level and gross expense amounts only. No offline queue, currency conversion, partial returns, employee reimbursements or advances, budgeting, multiple approvals, OCR, AI classification, automatic tax recovery, vendor bills, automatic posted reversals, external payment integration or advanced dashboards.

Contact Golok Technology at patelyash.gokul@gmail.com with the voucher reference, status and redacted error. Do not email credentials or sensitive receipts.
