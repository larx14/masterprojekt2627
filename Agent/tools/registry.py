
"""
Registry: welche DocTypes der Agent lesen darf, mit den Feldern,
die er sieht und filtern kann. Neuer DocType = eine Zeile.
"""

AVAILABLE_DOCTYPES: dict[str, list[str]] = {
    "Supplier": ["name", "supplier_name", "supplier_group", "country", "disabled"],
    "Supplier Group": ["name", "parent_supplier_group", "is_group"],
    "Customer": ["name", "customer_name", "customer_group", "territory", "disabled"],
    "Company": ["name", "company_name", "default_currency", "country"],
    "Item": ["name", "item_code", "item_name", "item_group", "stock_uom", "last_purchase_rate", "disabled"],
    "Warehouse": ["name", "warehouse_name", "company", "disabled"],
    "Bin": ["name", "item_code", "warehouse", "actual_qty", "reserved_qty", "projected_qty"],
    "Purchase Order": ["name", "supplier", "status", "transaction_date", "grand_total", "docstatus",],
    "Sales Order": ["name", "customer", "status", "transaction_date", "delivery_date", "grand_total"],
    "BOM": ["name", "item", "quantity", "is_active", "is_default"],
    "Work Order": ["name", "production_item", "status", "qty", "produced_qty"],
    "Material Request": [ "name", "company", "material_request_type", "transaction_date", "schedule_date", "status", "docstatus", ],
    "Purchase Receipt": ["name", "supplier", "company", "posting_date", "status", "docstatus", ],
    "Purchase Invoice": ["name", "supplier", "company", "posting_date", "bill_no", "bill_date", "grand_total", "outstanding_amount", "status", "docstatus",],

"Payment Entry": [
    "name",
    "company",
    "payment_type",
    "party_type",
    "party",
    "posting_date",
    "reference_no",
    "reference_date",
    "paid_amount",
    "docstatus",
],
"Account": [
    "name",
    "account_name",
    "account_type",
    "company",
    "is_group",
    "disabled",
],

# --- Selling (Order-to-Cash) ---
"Customer Group": ["name", "parent_customer_group", "is_group"],
"Territory": ["name", "parent_territory", "is_group"],
"Price List": ["name", "selling", "buying", "currency", "enabled"],
"Item Price": ["name", "item_code", "price_list", "price_list_rate", "customer", "supplier", "selling", "buying"],
"Quotation": ["name", "party_name", "quotation_to", "transaction_date", "valid_till", "grand_total", "status", "docstatus"],
"Delivery Note": ["name", "customer", "posting_date", "status", "per_billed", "grand_total", "docstatus"],
"Sales Invoice": ["name", "customer", "posting_date", "due_date", "grand_total", "outstanding_amount", "status", "docstatus"],

# --- Production ---
"Stock Entry": ["name", "stock_entry_type", "purpose", "work_order", "posting_date", "docstatus"],
"Item Group": ["name", "parent_item_group", "is_group"],

}

# More fields for documents that already have an entry above (selling and
# production need dates and progress). Merged into AVAILABLE_DOCTYPES below.
_EXTRA_FIELDS = {
    "Sales Order": ["docstatus", "per_delivered", "per_billed", "company"],
    "Purchase Order": ["schedule_date", "per_received", "per_billed"],
    "Customer": ["customer_group", "email_id"],
    "Item": ["is_stock_item", "valuation_rate", "default_bom", "shelf_life_in_days", "is_sales_item",
             "is_purchase_item", "standard_rate",
             # purchase unit (packaging size: erp_buying_options) and weight per stock unit
             "purchase_uom", "weight_per_unit", "weight_uom"],
    # Custom Field: minimum net value of one Purchase Order (EUR)
    "Supplier": ["minimum_order_value"],
    "Work Order": ["bom_no", "planned_start_date", "expected_delivery_date", "sales_order", "docstatus",
                   "fg_warehouse", "wip_warehouse"],
    "BOM": ["docstatus", "company"],
    "Purchase Invoice": ["due_date"],
}
for _doctype, _fields in _EXTRA_FIELDS.items():
    AVAILABLE_DOCTYPES[_doctype] = AVAILABLE_DOCTYPES[_doctype] + [
        f for f in _fields if f not in AVAILABLE_DOCTYPES[_doctype]]

WRITE_DOCTYPES = {
    "Material Request",
    "Purchase Order",
    "Purchase Receipt",
    "Purchase Invoice",
    "Payment Entry",
    "Supplier",
    # Selling (playbooks/order_to_cash.yaml)
    "Customer",
    "Quotation",
    "Sales Order",
    "Delivery Note",
    "Sales Invoice",
    # Production (playbooks/production.yaml); BOMs (recipes) stay master
    # data of the employees and are only read
    "Work Order",
    "Stock Entry",
}

# Which process a document belongs to (rules and risk per process).
BUYING_DOCTYPES = {"Material Request", "Purchase Order", "Purchase Receipt", "Purchase Invoice", "Supplier"}
SELLING_DOCTYPES = {"Customer", "Quotation", "Sales Order", "Delivery Note", "Sales Invoice"}
PRODUCTION_DOCTYPES = {"Work Order", "Stock Entry"}


# Pflichtfelder pro DocType für erp_create.
# Wird an die Tool-Beschreibung von erp_create angehängt, damit Planner und
# Action Preparer wissen, welche Felder ERPNext beim Anlegen verlangt.
# Ein hier genannter Default gilt als "explizit definiert" (Regel 6 des
# Action Preparers) und darf daher verwendet werden.
REQUIRED_FIELDS: dict[str, str] = {
    "Purchase Order": (
        "supplier, company, transaction_date, schedule_date, "
        "items[item_code, qty, rate, schedule_date]. "
        "Default: schedule_date = transaction_date, if not given."
    ),
    "Material Request": (
        "material_request_type, company, transaction_date, schedule_date, "
        "items[item_code, qty, schedule_date, warehouse]. "
        "Default: schedule_date = transaction_date, if not given. "
        "Default: material_request_type = Purchase when the employee wants to "
        "buy, order or procure (beschaffen, bestellen, kaufen). "
        "Goods for one of our branches: material_request_type = Material Transfer, "
        "per item from_warehouse (the bakehouse) and warehouse (the branch)."
    ),
    "Purchase Receipt": "supplier, company, posting_date, items[item_code, qty, rate, warehouse]",
    "Purchase Invoice": "supplier, company, posting_date, items[item_code, qty, rate]",
    "Payment Entry": "payment_type, party_type, party, company, posting_date, paid_amount",
    "Supplier": "supplier_name, supplier_group",
    "Customer": (
        "customer_name, customer_type (Company or Individual), customer_group (an existing "
        "group that is not a group node, see erp_search Customer Group is_group 0), "
        "territory (same: not a group node). Optional: email_id."
    ),
    "Quotation": (
        "quotation_to (Customer), party_name (the customer), company, transaction_date, "
        "valid_till, items[item_code, qty, rate]."
    ),
    "Sales Order": (
        "customer, company, transaction_date, delivery_date, items[item_code, qty, rate, "
        "delivery_date, warehouse]. From a Quotation: create it with erp_map."
    ),
    "Delivery Note": (
        "Always create it from the submitted Sales Order with erp_map "
        "(customer, company, posting_date, items[item_code, qty, rate, warehouse, against_sales_order, so_detail])."
    ),
    "Sales Invoice": (
        "Create it from the submitted Delivery Note (or Sales Order) with erp_map "
        "(customer, company, posting_date, due_date, items[item_code, qty, rate])."
    ),
    "Work Order": (
        "production_item (the item code), qty (goods for a customer order or a branch: "
        "to_produce of erp_production_check), company, wip_warehouse, fg_warehouse, "
        "planned_start_date (YYYY-MM-DD without a time: the delivery date of the customer "
        "order, else today). Optional: sales_order. bom_no: leave it out, the tool takes "
        "the default BOM of the item (never ask for it). Raw materials come from the BOM."
    ),
    "Stock Entry": (
        "Create it from the submitted Work Order with erp_map (mapping_args purpose "
        "'Material Transfer for Manufacture' or 'Manufacture' and qty) or, for a branch, "
        "from the submitted Material Request (Material Transfer). Take the prepared "
        "document as it is; change qty only if the employee reports another quantity."
    ),
}


def render_required_fields() -> str:
    """Pflichtfelder als Text für die Tool-Beschreibung von erp_create."""
    lines = ["Required fields per DocType (all must be set):"]
    for doctype, fields in REQUIRED_FIELDS.items():
        lines.append(f"- {doctype}: {fields}")
    return "\n".join(lines)


def render_registry_overview() -> str:
    """Eine Zeile pro DocType, wird in die Tool-Beschreibung eingefügt."""
    lines = ["Available DocTypes and their fields:"]
    for doctype, fields in AVAILABLE_DOCTYPES.items():
        lines.append(f"- {doctype}: {', '.join(fields)}")
    return "\n".join(lines)

"""
Approved ERPNext document mapping methods.

Only explicitly registered source/target combinations
may be executed by the mapping tool.
"""

MAPPING_METHODS: dict[tuple[str, str], str] = {
    (
        "Material Request",
        "Purchase Order",
    ): (
        "erpnext.stock.doctype.material_request."
        "mapper.make_purchase_order"
    ),

    (
        "Purchase Order",
        "Purchase Receipt",
    ): (
        "erpnext.buying.doctype.purchase_order."
        "mapper.make_purchase_receipt"
    ),

    (
        "Purchase Order",
        "Purchase Invoice",
    ): (
        "erpnext.buying.doctype.purchase_order."
        "mapper.make_purchase_invoice"
    ),

    (
        "Purchase Receipt",
        "Purchase Invoice",
    ): (
        "erpnext.stock.doctype.purchase_receipt."
        "mapper.make_purchase_invoice"
    ),
}


def render_mapping_overview() -> str:
    """
    Return the available document transformations.
    """

    lines = ["Available document mappings:"]

    for source, target in MAPPING_METHODS:
        lines.append(f"- {source} -> {target}")

    return "\n".join(lines)
"""
Approved ERPNext document mapping methods.

Only explicitly registered source/target combinations
may be executed by the mapping tool.
"""

MAPPING_METHODS: dict[tuple[str, str], str] = {
    (
        "Material Request",
        "Purchase Order",
    ): (
        "erpnext.stock.doctype.material_request."
        "mapper.make_purchase_order"
    ),

    (
        "Purchase Order",
        "Purchase Receipt",
    ): (
        "erpnext.buying.doctype.purchase_order."
        "mapper.make_purchase_receipt"
    ),

    (
        "Purchase Order",
        "Purchase Invoice",
    ): (
        "erpnext.buying.doctype.purchase_order."
        "mapper.make_purchase_invoice"
    ),

    (
        "Purchase Receipt",
        "Purchase Invoice",
    ): (
        "erpnext.stock.doctype.purchase_receipt."
        "mapper.make_purchase_invoice"
    ),
}


def render_mapping_overview() -> str:
    """
    Return the available document transformations.
    """

    lines = ["Available document mappings:"]

    for source, target in MAPPING_METHODS:
        lines.append(f"- {source} -> {target}")

    return "\n".join(lines)


"""
Approved ERPNext document mapping methods.

Only explicitly registered source/target combinations
may be executed by the mapping tool.
"""

MAPPING_METHODS: dict[tuple[str, str], str] = {
    (
        "Material Request",
        "Purchase Order",
    ): (
        "erpnext.stock.doctype.material_request."
         "material_request.make_purchase_order"
    ),

    (
        "Purchase Order",
        "Purchase Receipt",
    ): (
        "erpnext.buying.doctype.purchase_order."
        "purchase_order.make_purchase_receipt"
    ),

    (
        "Purchase Order",
        "Purchase Invoice",
    ): (
        "erpnext.buying.doctype.purchase_order."
        "purchase_order.make_purchase_invoice"
    ),

    (
        "Purchase Receipt",
        "Purchase Invoice",
    ): (
        "erpnext.stock.doctype.purchase_receipt."
        "purchase_receipt.make_purchase_invoice"
    ),
}


def render_mapping_overview() -> str:
    """
    Return the available document transformations.
    """

    lines = ["Available document mappings:"]

    for source, target in MAPPING_METHODS:
        lines.append(f"- {source} -> {target}")

    return "\n".join(lines)

# Selling (playbooks/order_to_cash.yaml)
MAPPING_METHODS.update({
    ("Quotation", "Sales Order"):
        "erpnext.selling.doctype.quotation.quotation.make_sales_order",
    ("Sales Order", "Delivery Note"):
        "erpnext.selling.doctype.sales_order.sales_order.make_delivery_note",
    ("Sales Order", "Sales Invoice"):
        "erpnext.selling.doctype.sales_order.sales_order.make_sales_invoice",
    ("Delivery Note", "Sales Invoice"):
        "erpnext.stock.doctype.delivery_note.delivery_note.make_sales_invoice",
    # Supply of the branches (playbooks/branch_supply.yaml)
    ("Material Request", "Stock Entry"):
        "erpnext.stock.doctype.material_request.material_request.make_stock_entry",
})

# Mappings that are no "make_mapped_doc" methods (own call in erp_map.py)
SPECIAL_MAPPINGS = {
    ("Purchase Invoice", "Payment Entry"): "payment",
    ("Sales Invoice", "Payment Entry"): "payment",
    ("Work Order", "Stock Entry"): "work_order_stock_entry",
}


def render_mapping_overview() -> str:
    """The available document transformations (including the special ones)."""
    lines = ["Available document mappings:"]
    for source, target in list(MAPPING_METHODS) + list(SPECIAL_MAPPINGS):
        lines.append(f"- {source} -> {target}")
    return "\n".join(lines)


# System fields: only ERPNext sets them (erp_create refuses them).
PROTECTED_FIELDS = frozenset({
    "name", "doctype", "docstatus", "owner", "creation", "modified",
    "modified_by", "workflow_state", "amended_from",
})

# Only approved create fields are forwarded from mapped ERPNext documents.

MAPPED_DOCUMENT_PROFILES = {
    "Purchase Order": {
        "source_doctype": "Material Request",
        "source_reference": "material_request",
        "source_item_reference": "material_request_item",
        "already_used_field": "ordered_qty",
        "header_fields": ("supplier", "company"),
        "item_fields": (
            "item_code", "qty", "schedule_date", "warehouse", "uom",
            "material_request", "material_request_item",
        ),
        "required_header_fields": ("supplier", "company"),
        "required_item_fields": (
            "item_code", "qty", "schedule_date", "material_request", "material_request_item",
        ),
    },
    "Purchase Receipt": {
        "source_doctype": "Purchase Order",
        "source_reference": "purchase_order",
        "source_item_reference": "purchase_order_item",
        "already_used_field": "received_qty",
        "header_fields": ("supplier", "company"),
        "item_fields": (
            "item_code", "qty", "rate", "warehouse", "uom",
            "purchase_order", "purchase_order_item",
        ),
        "required_header_fields": ("supplier", "company"),
        "required_item_fields": (
            "item_code", "qty", "rate", "warehouse",
            "purchase_order", "purchase_order_item",
        ),
    },
    
    "Purchase Invoice": {
        "source_doctype": "Purchase Receipt",
        "source_reference": "purchase_receipt",
        "source_item_reference": "pr_detail",
        "already_used_field": "billed_amt",
        "header_fields": ("supplier", "company", "currency"),
        "item_fields": (
            "item_code", "qty", "rate", "uom", "expense_account", "cost_center",
            "purchase_receipt", "pr_detail", "purchase_order", "po_detail",
        ),
        "required_header_fields": ("supplier", "company"),
        "required_item_fields": (
            "item_code", "qty", "rate", "purchase_receipt", "pr_detail",
        ),
        },
    "Payment Entry":{
        "source_doctype": "Purchase Invoice",
        },

    # Selling: fields copied from the ERPNext draft (Agent/draft_completion.py)
    "Sales Order": {
        "source_doctype": "Quotation",
        "source_reference": "prevdoc_docname",
        "source_item_reference": "quotation_item",
        "already_used_field": "ordered_qty",
        "header_fields": ("customer", "company", "currency", "selling_price_list", "delivery_date"),
        "item_fields": ("item_code", "qty", "rate", "uom", "delivery_date", "warehouse",
                        "prevdoc_docname", "quotation_item"),
        "required_header_fields": ("customer", "company"),
        "required_item_fields": ("item_code", "qty", "rate"),
    },
    "Delivery Note": {
        "source_doctype": "Sales Order",
        "source_reference": "against_sales_order",
        "source_item_reference": "so_detail",
        "already_used_field": "delivered_qty",
        "header_fields": ("customer", "company", "currency", "selling_price_list"),
        "item_fields": ("item_code", "qty", "rate", "uom", "warehouse", "against_sales_order", "so_detail"),
        "required_header_fields": ("customer", "company"),
        "required_item_fields": ("item_code", "qty", "rate", "warehouse", "against_sales_order", "so_detail"),
    },
    "Sales Invoice": {
        "source_doctype": "Delivery Note",
        "source_reference": "delivery_note",
        "source_item_reference": "dn_detail",
        "already_used_field": "billed_amt",
        "header_fields": ("customer", "company", "currency", "debit_to", "due_date", "selling_price_list"),
        "item_fields": ("item_code", "qty", "rate", "uom", "income_account", "cost_center",
                        "delivery_note", "dn_detail", "sales_order", "so_detail"),
        "required_header_fields": ("customer", "company"),
        "required_item_fields": ("item_code", "qty", "rate"),
    },
    # Production (Work Order) and supply of the branches (Material Request).
    # ERPNext prepares the document completely and calculates amounts, transfer
    # quantity and posting time itself: only these fields (Agent/draft_completion.py).
    "Stock Entry": {
        "source_doctype": "Work Order",
        "only_approved": True,
        "header_fields": ("stock_entry_type", "purpose", "company", "work_order", "fg_completed_qty",
                          "from_bom", "bom_no", "use_multi_level_bom", "from_warehouse", "to_warehouse"),
        "item_fields": ("item_code", "qty", "uom", "stock_uom", "conversion_factor",
                        "s_warehouse", "t_warehouse", "is_finished_item",
                        "material_request", "material_request_item"),
    },
}
PAYMENT_ENTRY_PROFILE = {
    "source_doctype": "Purchase Invoice",
    "header_fields": (
        "payment_type", "company", "party_type", "party",
        "paid_from", "paid_to", "paid_amount", "received_amount",
        "source_exchange_rate", "target_exchange_rate",
        "paid_from_account_currency", "paid_to_account_currency",
        "mode_of_payment", "posting_date", "cost_center",
    ),
    "reference_fields": (
        "reference_doctype", "reference_name", "allocated_amount", "payment_term",
    ),
}
