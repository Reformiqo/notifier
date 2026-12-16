"""Give Notifier's WhatsApp doctypes names no other app uses.

A DocType name is global on a site. Notifier called its doctypes "WhatsApp
Instance", "WhatsApp Contact", "WhatsApp Message" and so on, and the AI Assist
app used the same names for its own. With both installed, whichever migrated
last overwrote the other's definition and the other app broke. Every Notifier
WhatsApp doctype is now "Notifier WhatsApp ...".

Runs in pre_model_sync (like rename_settings_doctype) so the table, its rows,
every Link pointing at it (the Notification and User custom fields included)
and the documents' history move across before model sync, which then finds the
new name already there instead of creating an empty doctype.

Only a doctype Notifier still owns is renamed. Where another app's definition
overwrote ours, the record and table belong to that app now; renaming them
would take its doctype away from it. Our rows in that shared table are copied
across after the sync instead, by copy_rows_left_behind.
"""

import frappe

MODULE = "Notifier"

RENAMES = {
    "WhatsApp Settings": "Notifier WhatsApp Settings",
    "WhatsApp Instance": "Notifier WhatsApp Instance",
    "WhatsApp Contact": "Notifier WhatsApp Contact",
    "WhatsApp Group": "Notifier WhatsApp Group",
    "WhatsApp Template": "Notifier WhatsApp Template",
    "WhatsApp Message": "Notifier WhatsApp Message",
    "WhatsApp Broadcast": "Notifier WhatsApp Broadcast",
}

# For the doctypes another app also defines: a column only Notifier's version
# has and that its rows fill. A row with it set in a shared table is ours.
OURS = {
    "WhatsApp Instance": "token",
    "WhatsApp Contact": "phone_number",
    "WhatsApp Message": "content_type",
}


def execute():
    """pre_model_sync: rename what is still ours."""
    for old, new in RENAMES.items():
        if not frappe.db.exists("DocType", old) or frappe.db.exists("DocType", new):
            continue
        if frappe.db.get_value("DocType", old, "module") != MODULE:
            continue  # another app's now; see copy_rows_left_behind
        frappe.rename_doc("DocType", old, new, force=True, ignore_permissions=True)
        frappe.clear_cache(doctype=new)
        frappe.db.commit()
    report_code_that_names_old_doctypes()


def copy_rows_left_behind():
    """post_model_sync: our rows in a table another app took over.

    Copied, not moved: the old table is that app's now. Rows already copied
    are skipped, so running this again changes nothing.
    """
    for old, marker in OURS.items():
        new = RENAMES[old]
        if not frappe.db.exists("DocType", old) or not frappe.db.exists("DocType", new):
            continue
        if frappe.db.get_value("DocType", old, "module") == MODULE:
            continue  # still ours: execute() renamed it
        old_columns = set(frappe.db.get_table_columns(old))
        if marker not in old_columns:
            continue  # the table never held our rows
        columns = sorted(old_columns & set(frappe.db.get_table_columns(new)))
        listed = ", ".join(f"`{c}`" for c in columns)
        # Only column names read from the two tables' own definitions are
        # interpolated; nothing here comes from a caller.
        frappe.db.sql(
            f"""insert ignore into `tab{new}` ({listed})
                select {listed} from `tab{old}` where ifnull(`{marker}`, '') != ''"""
        )
    frappe.db.commit()


# Places where a site keeps its own code. A rename moves links, not text inside
# code, so a script that names an old doctype breaks after it. Which app's
# doctype such a script means cannot be told from here, so they are listed for
# a person rather than rewritten.
CODE = {
    "Client Script": "script",
    "Server Script": "script",
    "Report": "query",
    "Notification": "message",
    "Print Format": "html",
}


def report_code_that_names_old_doctypes():
    found = []
    for doctype, field in CODE.items():
        if not frappe.db.table_exists(doctype) or not frappe.db.has_column(doctype, field):
            continue
        for old, new in RENAMES.items():
            for name in frappe.get_all(doctype, filters={field: ("like", f"%{old}%")}, pluck="name"):
                found.append(f"{doctype} {name!r} names {old!r}: use {new!r}")
    if found:
        frappe.log_error(
            title="Notifier WhatsApp rename: update these scripts",
            message="\n".join(sorted(set(found))),
        )
