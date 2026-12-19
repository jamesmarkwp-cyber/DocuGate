"""QA-defined extra fields for the upload and indent forms (customer QA adds what their system needs)."""
import datetime as dt

from . import db, features, security
from .security import require

FORMS = ("Upload", "Indent")
TYPES = ("text", "number", "date", "choice")
DOC_TYPES = ("QC format", "BPCR", "SOP")


def _ts():
    return db.now().strftime("%Y-%m-%d %H:%M:%S")


def define_field(s, form, label, ftype, choices="", mandatory=False, cond_kind="", cond_value="",
                 edition="Base", password=""):
    require(s, "QA")
    if not features.has(edition, "custom_fields"):
        raise PermissionError("Extra fields are not part of this edition")
    label, choices, cond_value = label.strip(), choices.strip(), cond_value.strip()
    if form not in FORMS:
        raise ValueError(f"Form must be one of {FORMS}")
    if ftype not in TYPES:
        raise ValueError(f"Type must be one of {TYPES}")
    if not label:
        raise ValueError("A label is required")
    if ftype == "choice" and len([c for c in choices.split(",") if c.strip()]) < 2:
        raise ValueError("A choice field needs at least two choices, separated by commas")
    if cond_kind:
        if not features.has(edition, "conditional_fields"):
            raise PermissionError("Conditional fields are not part of this edition")
        if cond_kind not in ("doc_type", "product") or not cond_value:
            raise ValueError("A condition needs a kind (doc_type or product) and a value")
        if cond_kind == "doc_type" and cond_value not in DOC_TYPES:
            raise ValueError(f"Document type must be one of {DOC_TYPES}")
    if s.conn.execute("SELECT 1 FROM custom_fields WHERE form=? AND label=?", (form, label)).fetchone():
        raise ValueError(f"A field called '{label}' already exists on this form")
    security.need_sign(s, edition, password)
    with db.tx(s.conn):
        fid = s.conn.execute(
            "INSERT INTO custom_fields(form,label,ftype,choices,mandatory,cond_kind,cond_value,created_by,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (form, label, ftype, ",".join(c.strip() for c in choices.split(",") if c.strip()), int(bool(mandatory)),
             cond_kind, cond_value, s.username, _ts())).lastrowid
        db.audit(s.conn, s.username, "DEFINE_FIELD", f"{form}:{label}", f"{ftype}, mandatory={bool(mandatory)}")
        security.sign(s, edition, "Approved extra field", f"{form}:{label}")
    return fid


def retire_field(s, field_id, edition="Base"):
    """Fields that hold values are never deleted, only retired."""
    require(s, "QA")
    if not features.has(edition, "custom_fields"):
        raise PermissionError("Extra fields are not part of this edition")
    r = s.conn.execute("SELECT form,label FROM custom_fields WHERE id=?", (field_id,)).fetchone()
    if r is None:
        raise LookupError("Field not found")
    with db.tx(s.conn):
        s.conn.execute("UPDATE custom_fields SET active=0 WHERE id=?", (field_id,))
        db.audit(s.conn, s.username, "RETIRE_FIELD", f"{r['form']}:{r['label']}")


def list_fields(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM custom_fields ORDER BY id")]


def fields_for(conn, form, doc_type="", product_code=""):
    out = []
    for r in conn.execute("SELECT * FROM custom_fields WHERE form=? AND active=1 ORDER BY id", (form,)):
        if r["cond_kind"] == "doc_type" and r["cond_value"] != doc_type:
            continue
        if r["cond_kind"] == "product" and r["cond_value"].upper() != product_code.upper():
            continue
        out.append(dict(r))
    return out


def validate(conn, form, doc_type, product_code, values):
    """Check what the user entered against the fields that apply. Returns [(field_id, value)]."""
    values = {int(k): ("" if v is None else str(v).strip()) for k, v in (values or {}).items()}
    fields = fields_for(conn, form, doc_type, product_code)
    known = {f["id"] for f in fields}
    if set(values) - known:
        raise ValueError("A field was given that does not apply to this form")
    clean = []
    for f in fields:
        v = values.get(f["id"], "")
        if not v:
            if f["mandatory"]:
                raise ValueError(f"{f['label']} is required")
            continue
        if f["ftype"] == "number":
            try:
                float(v)
            except ValueError:
                raise ValueError(f"{f['label']} must be a number") from None
        elif f["ftype"] == "date":
            try:
                dt.date.fromisoformat(v)
            except ValueError:
                raise ValueError(f"{f['label']} must be a date (YYYY-MM-DD)") from None
        elif f["ftype"] == "choice" and v not in f["choices"].split(","):
            raise ValueError(f"{f['label']} must be one of: {f['choices']}")
        clean.append((f["id"], v))
    return clean


def store_values(conn, form, entity_id, clean):
    for fid, v in clean:
        conn.execute("INSERT INTO custom_values(form,entity_id,field_id,value) VALUES(?,?,?,?)", (form, entity_id, fid, v))


def values_for(conn, form, entity_id):
    return [(r["label"], r["value"]) for r in conn.execute(
        "SELECT f.label, v.value FROM custom_values v JOIN custom_fields f ON f.id=v.field_id "
        "WHERE v.form=? AND v.entity_id=? ORDER BY f.id", (form, entity_id))]
