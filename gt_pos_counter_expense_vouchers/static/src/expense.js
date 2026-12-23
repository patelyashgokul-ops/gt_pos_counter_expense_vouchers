import { Component, proxy, t, useProps } from "@odoo/owl";
import { BurgerMenuDialog } from "@point_of_sale/app/components/navbar/burger_menu/burger_menu_dialog";
import { usePos } from "@point_of_sale/app/hooks/pos_hook";
import { uuidv4 } from "@point_of_sale/utils";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { parseFloat } from "@web/views/fields/parsers";

patch(BurgerMenuDialog.prototype, {
    setup() {
        super.setup();
        this.expense = proxy({ options: false });
        if (this.showCashMoveButton && this.pos.accessRight.canCashMove) {
            useService("orm").silent.call("pos.session", "pev_options", [[this.pos.session.id]])
                .then((options) => (this.expense.options = options))
                .catch(() => {}); // A disconnected register can still use the rest of the menu.
        }
    },
    openExpense() {
        this.dialog.add(ExpenseDialog, { options: this.expense.options });
    },
});

export class ExpenseDialog extends Component {
    static template = "gt_pos_counter_expense_vouchers.Dialog";
    static components = { Dialog };
    props = useProps({ options: t.object(), close: t.function() });

    setup() {
        this.pos = usePos();
        this.orm = useService("orm");
        this.session = this.pos.session.id;
        this.key = `pev:${this.props.options.uid}:${this.session}`;
        this.state = proxy({
            category: "", amount: "", description: "", recipient: "", image: "", filename: "",
            busy: false, error: "", result: false, history: false, pending: sessionStorage.getItem(this.key),
        });
        if (this.state.pending) {
            this.checkStatus();
        }
    }

    call(method, ...args) {
        // Direct ORM only. Never feed a withdrawal into POS offline synchronization.
        return this.orm.silent.call("pos.session", method, [[this.session], ...args]);
    }

    get category() {
        return this.props.options.categories.find((c) => c.id === Number(this.state.category));
    }

    get amount() {
        try {
            const value = parseFloat(this.state.amount);
            return Number.isFinite(value) && value > 0 ? value : 0;
        } catch {
            return 0;
        }
    }

    remove() {
        this.state.image = this.state.filename = "";
    }

    async choose(ev) {
        const file = ev.target.files[0];
        ev.target.value = "";
        if (!file) {
            return;
        }
        this.remove();
        const s = this.state;
        s.error = "";
        if (!["image/jpeg", "image/png"].includes(file.type) || !file.size || file.size > 5242880) {
            s.error = _t("Choose a JPEG or PNG up to 5 MB.");
            return;
        }
        s.busy = true;
        try {
            const reader = new FileReader();
            const url = await new Promise((resolve, reject) => {
                reader.onload = () => resolve(reader.result);
                reader.onerror = reject;
                reader.readAsDataURL(file);
            });
            const img = new Image();
            img.src = url;
            await img.decode();
            s.image = url;
            s.filename = file.name;
        } catch {
            s.error = _t("Unable to read this image.");
        } finally {
            s.busy = false;
        }
    }

    async history(offset = 0) {
        this.state.busy = true;
        this.state.error = "";
        try {
            this.state.history = await this.call("pev_history", offset);
        } catch {
            this.state.error = _t("Cannot load history. Check connection and access.");
        } finally {
            this.state.busy = false;
        }
    }

    async confirmed(result) {
        if (!result?.reference) {
            throw new Error();
        }
        this.state.result = result;
        this.state.pending = null;
        this.payload = null;
        this.remove();
        sessionStorage.removeItem(this.key);
        try {
            await this.call("get_cash_in_out_list");
        } catch {
            this.state.error = _t("Recorded. Reopen Cash In/Out when connected to refresh.");
        }
    }

    async checkStatus() {
        const s = this.state;
        s.busy = true;
        s.error = "";
        try {
            await this.confirmed(await this.call("pev_status", s.pending));
        } catch {
            s.error = _t("Outcome unknown. Do not pay again. Check status or verify history with a manager.");
        } finally {
            s.busy = false;
        }
    }

    async confirm() {
        const s = this.state;
        if (s.busy || s.result || (s.pending && !this.payload)) {
            return;
        }
        if (!navigator.onLine) {
            s.error = s.pending ? _t("Offline. Outcome unknown. Do not pay again.") : _t("Offline. Nothing submitted.");
            return;
        }
        const retry = Boolean(s.pending);
        if (!retry) {
            if (!this.category || !this.amount || !s.description.trim()) {
                s.error = _t("Select a category, enter a positive amount and describe the expense.");
                return;
            }
            if (this.category.required && !s.image) {
                s.error = _t("Attach the required receipt.");
                return;
            }
            this.payload = {
                request_uuid: uuidv4(), category_id: this.category.id, amount: this.amount,
                description: s.description.trim(), paid_to_name: s.recipient.trim(),
                receipt_filename: s.filename, receipt_binary: s.image.split(",")[1] || "",
            };
            try {
                sessionStorage.setItem(this.key, this.payload.request_uuid);
            } catch {
                s.error = _t("Enable session storage before submitting.");
                return;
            }
            s.pending = this.payload.request_uuid;
        }
        s.busy = true;
        s.error = "";
        try {
            await this.confirmed(await this.call("submit_counter_expense", this.payload));
        } catch (err) {
            if (!retry && err.data?.name?.startsWith("odoo.exceptions.")) {
                sessionStorage.removeItem(this.key);
                s.pending = null;
                this.payload = null;
                s.error = err.data.name.endsWith("ValidationError") ? err.data.message :
                    _t("Withdrawal denied. Check permissions, register and accounting settings.");
            } else {
                await this.checkStatus();
            }
        } finally {
            s.busy = false;
        }
    }
}
