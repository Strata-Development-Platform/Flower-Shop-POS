"""Order reconciliation issues and auditable staff decisions."""

from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from .request_payloads import STANDARD_JSON_LIMIT, json_object
    from . import customer_accounts, financials, imported_payments, historical_review, staff
else:
    from request_payloads import STANDARD_JSON_LIMIT, json_object
    import customer_accounts, financials, imported_payments, historical_review, staff


OUTCOMES = {"resolved", "needs_evidence", "open"}
HOUSE_REFUND = "House-account refund needs classification"
REFUND_CLASSIFICATIONS = {"account_adjustment", "payment_reversal", "money_returned"}


class Issues:
    def __init__(self, db, ledger, *, entity_id=None):
        self.accounts = customer_accounts.Accounts(db, ledger, lookup_only=entity_id is not None)
        self.history = defaultdict(dict)
        for row in db.execute("""SELECT id,at,actor,row_id,field,new FROM audit_log
                WHERE tbl='reconciliation' AND (? IS NULL OR row_id=?) ORDER BY id""",
                              (entity_id, str(entity_id))):
            if row["row_id"].isdecimal():
                self.history[int(row["row_id"])][row["field"]] = dict(row)
        self.refunds = defaultdict(list)
        self.payments = defaultdict(list)
        for row in db.execute("""SELECT entity_id,method,amount,raw,source FROM payments
                WHERE (? IS NULL OR entity_id=?) ORDER BY id""", (entity_id, entity_id)):
            self.payments[row["entity_id"]].append(tuple(row)[1:])
        if imported_payments.report_exists(db):
            for row in db.execute("""SELECT entity_id,source_key,payment_date,amount_cents
                    FROM imported_payment_activity WHERE entity_id IS NOT NULL AND kind='Refund' AND amount_cents<0
                    AND lower(trim(method)) IN ('house account','houseaccount','on account','charge to account','ha')
                    AND (? IS NULL OR entity_id=?) ORDER BY source_key""", (entity_id, entity_id)):
                self.refunds[row["entity_id"]].append(tuple(row)[1:])

    def for_order(self, entry):
        if entry["kind"] == "Cancelled":
            return []
        eid = entry["entity_id"]
        account_key = self.accounts.order_accounts.get(eid)
        account = self.accounts.profiles.get(account_key, {})
        flags = list(entry["flags"])
        if entry["kind"] in {"Invoice", "Credit"}:
            if not account:
                flags.append("Invoice buyer is unassigned")
            elif account.get("ambiguous_email"):
                flags.append("Shared email needs buyer review")
        refunds = self.refunds.get(eid, ())
        if refunds:
            flags.append(HOUSE_REFUND)
        if not flags:
            return []
        detail = {key: entry[key] for key in ("increment_id", "source", "business_date", "kind", "detail_status",
                  "invoice_total", "grid_total", "captured_total", "joined_report_total", "paid", "tender_paid",
                  "header_paid", "refund", "due", "tax", "tax_source", "payment_source", "selling_location_id",
                  "currency", "included", "house", "house_account_due_date")}
        detail["account"] = account_key
        detail["payment_records"] = self.payments.get(eid, ())
        detail["refund_events"] = refunds
        evidence = sha256(json.dumps(detail, sort_keys=True).encode()).hexdigest()
        result = []
        for flag in sorted(set(flags)):
            saved = self.history.get(eid, {}).get(flag, {})
            decision = financials.json_object(saved.get("new"))
            matches = decision.get("evidence") == evidence
            registered = (historical_review.lookup("Order reconciliation", entry["increment_id"], flag, evidence)
                          if entry["source"] != "clone" and not matches else None)
            outcome = "resolved" if registered else decision.get("outcome", "open") if matches else "open"
            result.append({"flag": flag, "evidence": evidence, "outcome": outcome, "revision": saved.get("id"),
                           "previous_outcome": "resolved" if registered else decision.get("outcome"),
                           "note": registered["explanation"] if registered else decision.get("note"),
                           "refund_classification": decision.get("refund_classification"),
                           "reviewed_at": registered["resolved_on"] if registered else saved.get("at"),
                           "reviewed_by": "Administrative archive review" if registered else saved.get("actor"),
                           "events": [{"date": r[1], "amount": r[2] / 100} for r in refunds] if flag == HOUSE_REFUND else []})
        return result


def save_decision(pos, eid, body):
    flag = body.get("flag")
    outcome = body.get("outcome")
    note = body.get("note")
    classification = body.get("refund_classification")
    if not isinstance(flag, str) or not isinstance(outcome, str) or outcome not in OUTCOMES:
        return JSONResponse({"error": "Choose a reconciliation issue and outcome."}, 400)
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500:
        return JSONResponse({"error": "Enter an evidence reference or a reason, up to 500 characters."}, 400)
    if flag == HOUSE_REFUND and outcome == "resolved":
        if not isinstance(classification, str) or classification not in REFUND_CLASSIFICATIONS:
            return JSONResponse({"error": "Choose how the archived refund was verified."}, 400)
    elif classification is not None:
        return JSONResponse({"error": "A refund classification requires a refund resolution."}, 400)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ledger = financials.OrderLedger(db)
        entry = ledger.entries.get(eid)
        if entry is None:
            return JSONResponse({"error": "Ticket not found."}, 404)
        user = staff.CURRENT.get()
        if user.location not in (None, entry["selling_location_id"]) or not staff.authorized(user, "reconcile"):
            return JSONResponse({"error": "Access denied for this role or location."}, 403)
        issue = next((row for row in Issues(db, ledger, entity_id=eid).for_order(entry) if row["flag"] == flag), None)
        if not issue or issue["evidence"] != body.get("evidence") or issue["revision"] != body.get("revision"):
            return JSONResponse({"error": "The issue or its evidence changed. Refresh the report before saving."}, 409)
        if issue["outcome"] == outcome:
            return JSONResponse({"error": "Choose a different outcome."}, 400)
        if outcome == "resolved" and flag in {"Invoice buyer is unassigned", "Shared email needs buyer review"}:
            return JSONResponse({"error": "Link or correct the buyer record to resolve this issue."}, 409)
        payload = {"outcome": outcome, "note": note.strip(), "evidence": issue["evidence"],
                   "refund_classification": classification}
        pos.audit(db, "reconciliation", eid, flag, issue["outcome"], json.dumps(payload))
    return {"ok": True}


def install(pos):
    @pos.app.post("/api/reconciliation/{eid}/decision")
    async def save_reconciliation_decision(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(save_decision, pos, eid, body)
