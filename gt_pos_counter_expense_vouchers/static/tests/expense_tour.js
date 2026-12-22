import { registry } from "@web/core/registry";
import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";

registry.category("web_tour.tours").add("CounterExpenseValidation", {
    steps: () => [
        ...Chrome.startPoS().map((step) => ({ ...step, timeout: 60000 })),
        Chrome.clickMenuButton(),
        Chrome.clickMenuDialogOption("Counter Expense"),
        { trigger: ".modal button:contains(Confirm Cash Payment)", run: "click" },
        { trigger: ".modal .alert-danger:contains(Select a category)" },
        { trigger: ".modal button:contains(Session history)", run: "click" },
        { trigger: ".modal span:contains(My session total)" },
        { trigger: ".modal-footer button:contains(Close)", run: "click" },
        Chrome.clickMenuButton(),
        Chrome.clickMenuDialogOption("Cash In/Out"),
        { trigger: ".cash-reason" },
    ],
});
