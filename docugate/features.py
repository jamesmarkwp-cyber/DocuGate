"""Which feature is in which edition (mirrors section 5 of the URS)."""
BASE = {"issue", "approve_user_id", "fixed_set_numbering", "batch_scheme_single",
        "effective_obsolete", "uncontrolled_copy", "return_batch_map", "retrieval_list",
        "audit_basic", "issue_register", "manual_backup", "contingency_master", "reprint"}
PRO = (BASE - {"approve_user_id"}) | {
    "esign", "review_stage", "sop_training", "numbering_builder", "custom_fields",
    "usage_reason", "incident_link", "reconciliation", "destruction", "offline_registration",
    "scheduled_backup", "audit_export", "full_reports", "masters_approval", "roles_editor", "reprint_reason_mandatory"}
MAXPRO = PRO | {"conditional_fields", "dual_sign", "ad_login", "network", "multisite", "qms_integration",
                "analytics", "backup_verify", "site_numbering"}
EDITIONS = {"Base": BASE, "Pro": PRO, "MaxPro": MAXPRO, "Trial": MAXPRO}


def has(edition, feature):
    return feature in EDITIONS[edition]
