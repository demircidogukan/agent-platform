"""Generates app/templates/collection.json (the "Debt Collection Assistant" template).

Run:  uv run python scripts/make_collection_template.py

Conditions and state updates are stored the way the UI builds them (structured rows)
together with the Jinja the backend runs ("when" / "value"), so they open in the
simple editors instead of the advanced Jinja box.
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "app" / "templates" / "collection.json"


# ── same rules the UI uses to turn rows into Jinja (frontend/src/logic.js) ──────

def lit(value, kind="string"):
    if kind in ("number", "integer"):
        return str(value)
    if kind == "boolean":
        return "true" if str(value).lower() in ("true", "1", "yes") else "false"
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def cond(left, op, value="", kind="string"):
    return {"left": left, "op": op, "value": value, "_kind": kind}


def compile_cond(c):
    L, v, k = c["left"], c["value"], c["_kind"]
    return {
        "is": f"{L} == {lit(v, k)}",
        "is_not": f"{L} != {lit(v, k)}",
        "matches": f"{L}|normalize == {lit(v)}|normalize",
        "gte": f"{L} >= {lit(v, 'number')}",
        "empty": f"not {L}",
        "not_empty": f"{L}",
        "not_date": f"not ({L}|to_date)",
        "before_today": f"({L}|string)[:10] < today",
        "after_days": f"({L}|string)[:10] > today|add_days({lit(v, 'number')})",
    }[c["op"]]


def case(label, conditions, set_state, output, match="all"):
    parts = [compile_cond(c) for c in conditions]
    when = (" and " if match == "all" else " or ").join(f"({p})" if len(parts) > 1 else p for p in parts)
    return {
        "label": label,
        "mode": "simple",
        "match": match,
        "conditions": [{k: v for k, v in c.items() if k != "_kind"} for c in conditions],
        "when": when,
        "set_state": set_state,
        "output": output,
    }


VAR_TYPES = {}


def setv(variable, action, value=""):
    kind = VAR_TYPES[variable]
    expr = {
        "set": lambda: lit(value, kind),
        "add": lambda: f"state.{variable} + {value}",
        "copy": lambda: f"args.{value} or " + ("0" if kind in ("number", "integer") else "''"),
    }[action]()
    return {"variable": variable, "action": action, "input": value, "value": expr}


# ── state ────────────────────────────────────────────────────────────────────

def var(name, kind, default, description):
    VAR_TYPES[name] = kind
    return {"name": name, "type": kind, "default": default, "description": description}


VARIABLES = [
    var("customer_name", "string", "John Miller", "The customer being called"),
    var("customer_segment", "string", "retail", "retail / corporate (filters the knowledge base)"),
    var("kyc", "string", "in_progress", "Identity check: in_progress / verified / failed"),
    var("father_status", "string", "pending", "pending / passed / locked"),
    var("year_status", "string", "pending", "pending / passed / locked"),
    var("place_status", "string", "pending", "pending / passed / locked"),
    var("father_wrong", "integer", "0", "Wrong answers for father's name"),
    var("year_wrong", "integer", "0", "Wrong answers for birth year"),
    var("place_wrong", "integer", "0", "Wrong answers for birth place"),
    var("passed_count", "integer", "0", "Questions answered correctly"),
    var("locked_count", "integer", "0", "Questions with no attempts left"),
    var("outcome", "string", "", "Call result"),
    var("promise_date", "string", "", "Promised payment date"),
    var("promised_amount", "number", "0", "Promised amount"),
    var("outcome_note", "string", "", "Note about the result"),
]


# ── tools ────────────────────────────────────────────────────────────────────

def progress(result, extra=""):
    return (
        "{\n"
        f'  "result": "{result}",{extra}\n'
        '  "verification": "{{ state.kyc }}",\n'
        '  "questions": {\n'
        '    "father_name": "{{ state.father_status }}",\n'
        '    "birth_year": "{{ state.year_status }}",\n'
        '    "birth_place": "{{ state.place_status }}"\n'
        "  }\n"
        "}"
    )


def verify_tool(name, arg, label, status, wrong, answer, desc):
    A = f"args.{arg}"
    S = f"state.{status}"
    W = f"state.{wrong}"
    return {
        "name": name,
        "description": desc,
        "parameters": [{"name": arg, "type": "string", "required": True, "source": "customer",
                        "display_name": label, "description": f"The {label} exactly as the customer said it."}],
        "cases": [
            case("Verification already finished", [cond("state.kyc", "is_not", "in_progress")], [],
                 '{\n  "result": "verification_already_finished",\n  "verification": "{{ state.kyc }}",\n  "next_step": "Ask no more security questions."\n}'),
            case("This question is already closed", [cond(S, "is_not", "pending")], [],
                 progress("question_already_{{ " + S + " }}")),
            case("Correct — second correct answer, verified",
                 [cond(A, "matches", answer), cond("state.passed_count", "is", "1", "integer")],
                 [setv(status, "set", "passed"), setv("passed_count", "set", "2"), setv("kyc", "set", "verified")],
                 progress("correct", '\n  "next_step": "Identity verified. Ask no more security questions; continue with the call.",')),
            case("Correct", [cond(A, "matches", answer)],
                 [setv(status, "set", "passed"), setv("passed_count", "add", "1")],
                 progress("correct")),
            case("Wrong — no attempts left, verification failed",
                 [cond(W, "is", "1", "integer"), cond("state.locked_count", "is", "1", "integer")],
                 [setv(wrong, "set", "2"), setv(status, "set", "locked"), setv("locked_count", "set", "2"),
                  setv("kyc", "set", "failed")],
                 progress("wrong", '\n  "attempts_left": 0,\n  "next_step": "Verification failed. Ask no more security questions.",')),
            case("Wrong — no attempts left", [cond(W, "is", "1", "integer")],
                 [setv(wrong, "set", "2"), setv(status, "set", "locked"), setv("locked_count", "add", "1")],
                 progress("wrong", '\n  "attempts_left": 0,')),
            case("Wrong — one attempt left", [],
                 [setv(wrong, "add", "1")],
                 progress("wrong", '\n  "attempts_left": 1,')),
        ],
    }


DEBTS = """{
  "customer_id": "CUST-1001",
  "currency": "USD",
  "debts": [
    {"product": "Credit card", "account": "**** 4821", "total_debt": 1245.00, "minimum_payment": 320.00, "days_past_due": 47},
    {"product": "Personal loan installment", "account": "LN-778201", "total_debt": 480.00, "minimum_payment": 480.00, "days_past_due": 32}
  ],
  "total_overdue": 1725.00,
  "minimum_to_stop_escalation": 800.00,
  "late_interest_monthly_percent": 4.25,
  "legal_follow_up_after_days": 90,
  "today": "{{ today }}",
  "today_weekday": "{{ today_weekday }}",
  "latest_acceptable_payment_date": "{{ today|add_days(30) }}"
}"""

OUTCOME = "args.outcome"
RECORD_CASES = [
    case("Already recorded", [cond("state.outcome", "not_empty")], [],
         '{"saved": false, "reason": "already_recorded"}'),
    case("Verification hasn't failed",
         [cond(OUTCOME, "is", "verification_failed"), cond("state.kyc", "is_not", "failed")], [],
         '{"saved": false, "reason": "verification_has_not_failed"}'),
    case("Customer not verified",
         [cond(OUTCOME, "is_not", "verification_failed"), cond("state.kyc", "is_not", "verified")], [],
         '{"saved": false, "reason": "not_verified"}'),
    case("Date missing or invalid",
         [cond(OUTCOME, "is", "promise_to_pay"), cond("args.promise_date", "not_date")], [],
         '{"saved": false, "reason": "promise_date_missing_or_invalid", "expected_format": "YYYY-MM-DD"}'),
    case("Date is in the past",
         [cond(OUTCOME, "is", "promise_to_pay"), cond("args.promise_date", "before_today")], [],
         '{"saved": false, "reason": "date_in_the_past"}'),
    case("Date is too far away",
         [cond(OUTCOME, "is", "promise_to_pay"), cond("args.promise_date", "after_days", "30", "number")], [],
         '{"saved": false, "reason": "date_too_far", "latest_acceptable": "{{ today|add_days(30) }}"}'),
    case("Save", [], [
        setv("outcome", "copy", "outcome"),
        setv("promise_date", "copy", "promise_date"),
        setv("promised_amount", "copy", "promised_amount"),
        setv("outcome_note", "copy", "note"),
    ], '{\n  "saved": true,\n  "outcome": "{{ state.outcome }}",\n  "promise_date": "{{ state.promise_date }}",\n'
       '  "promised_amount": {{ state.promised_amount }}\n}'),
]


# ── knowledge base ───────────────────────────────────────────────────────────

FAQ = [
    ("payments", "Which channels can I use to pay my debt?",
     "You can pay from the mobile app, internet banking, ATMs, branches, or by bank transfer to our IBAN."),
    ("payments", "What happens if I pay the minimum amount?",
     "If you pay the minimum, your card stays open and no late record is created, but interest accrues on the remaining balance."),
    ("interest", "How is late interest calculated?",
     "Unpaid amounts accrue daily late interest at a monthly rate of 4.25% until the payment date."),
    ("credit_score", "Will a late payment affect my credit score?",
     "Yes. Payments more than 30 days late are reported to the credit bureau and lower your score; it recovers over time once the debt is paid."),
    ("restructuring", "Can I restructure my debt or pay in installments?",
     "Yes. Overdue card and loan debts can be restructured over 3 to 36 months. Apply at a branch, the call center or the mobile app; review takes 2 business days."),
    ("legal", "When does a debt go to legal collection?",
     "After 90 days past due the debt can be transferred to legal collection, and legal fees may be added."),
    ("card", "I lost my card, what should I do?",
     "Block your card immediately in the mobile app or call 0850 222 00 00 to cancel it. A new card arrives in 3-5 business days."),
    ("digital", "I forgot my password. How do I reset it?",
     "Use 'Forgot password' in the mobile app; you'll verify with your ID number and an SMS code."),
    ("transfers", "What are the hours for transfers?",
     "Internal transfers work 24/7. Interbank transfers run on business days 9:00-17:00; instant transfers up to 10,000 work 24/7."),
    ("card", "How can I increase my card limit?",
     "Request a limit increase in the mobile app. Cards with overdue debt aren't eligible."),
    ("digital", "Where can I see my statement?",
     "Statements are in the mobile app and internet banking; you can also have them emailed."),
    ("contact", "How do I reach customer service?",
     "Our call center at 0850 222 00 00 is open 24/7. Branches are open weekdays 9:00-17:00."),
]
KB_RECORDS = [
    {"id": f"faq-{i + 1}", "question": q, "answer": a, "category": cat, "segment": "all"}
    for i, (cat, q, a) in enumerate(FAQ)
] + [
    {"id": "corp-1", "question": "Can I restructure my business loan?",
     "answer": "Business loan restructuring goes through your corporate relationship manager; the maximum term is 24 months.",
     "category": "restructuring", "segment": "corporate"},
    {"id": "retail-1", "question": "Can I split my personal credit card debt into installments?",
     "answer": "You can split personal card debt into up to 12 installments in the mobile app; overdue debt needs a restructuring application.",
     "category": "restructuring", "segment": "retail"},
]


# ── canvas ───────────────────────────────────────────────────────────────────

def node(id, type, x, y, data):
    return {"id": id, "type": type, "position": {"x": x, "y": y}, "data": data}


def observation(id, x, y, title, variable, value, text):
    c = cond(f"state.{variable}", "is", value)
    return node(id, "observation", x, y, {
        "title": title, "mode": "expression", "match": "all",
        "conditions": [{k: v for k, v in c.items() if k != "_kind"}],
        "expression": compile_cond(c), "condition": text,
    })


NODES = [
    observation("obs_verifying", 40, -200, "Verification in progress", "kyc", "in_progress",
                "Identity verification hasn't finished yet in this conversation"),
    observation("obs_verified", 560, -200, "Identity verified", "kyc", "verified",
                "The customer's identity was verified in this conversation"),
    observation("obs_failed", 940, -200, "Verification failed", "kyc", "failed",
                "Identity verification failed in this conversation"),
    node("pol_wrong_person", "policy", 1320, -200, {"title": "Someone else answered", "weight": "high", "content":
        "If the person says they are not the customer, or a third party answers, share nothing about the customer, "
        "the debt or the reason for the call. Ask them to have the customer call the bank at 0850 222 00 00 and end the call politely."}),
    node("pol_verify", "policy", 40, 40, {"title": "Identity verification", "weight": "high", "content":
        "Every call starts with identity verification; share no account or debt details before it is done. "
        "Ask one question per message:\n"
        "1. Greet {{ state.customer_name }}, introduce yourself as the bank's collections assistant and say you'll ask a few security questions.\n"
        "2. Ask for their father's name and check it with `verify_father_name`.\n"
        "3. Ask for their birth year and check it with `verify_birth_year`.\n"
        "4. Ask for their birth place and check it with `verify_birth_place`.\n"
        "After every check, look at `questions` in the result and ask the first one still `pending`, in the order above; "
        "skip `passed` and `locked` ones. If the answer was wrong and `attempts_left` is 1, say it didn't match and ask the same question again. "
        "Never hint at or reveal the correct answer. Stop asking as soon as `verification` is `verified` or `failed`."}),
    node("pol_negotiate", "policy", 560, 40, {"title": "Debt talk and payment promise", "content":
        "The customer is verified. Follow these steps:\n"
        "1. In the same message that confirms verification, call `get_debts` without asking and summarize each product, amount, days past due and the total.\n"
        "2. Ask for payment: ideally the total, at least `minimum_to_stop_escalation`. Be empathetic and listen.\n"
        "3. If they hesitate, use one fact per message: late interest grows the debt every day; payments over 30 days late hurt the credit score; "
        "after `legal_follow_up_after_days` days legal collection and extra fees may follow. Offer partial payment, the minimum, or restructuring.\n"
        "4. Get a concrete payment date and amount between `today` and `latest_acceptable_payment_date`. Turn phrases like \"next Friday\" into a "
        "calendar date using `today` and `today_weekday`, say it back with the weekday and get confirmation. If they want a later date, name the latest acceptable one.\n"
        "5. Once they confirm, record `promise_to_pay` with `record_outcome` (promise_date as YYYY-MM-DD), repeat the date and amount and thank them.\n"
        "6. If after two or three sincere attempts there is still no date, record `no_agreement` with a short note. If they ask to be called later, "
        "record `callback_requested`. Then end politely.\n"
        "Never threaten or belittle; never invent amounts, fees or dates that aren't in the tool data. Record the result only once."}),
    node("pol_failed", "policy", 940, 40, {"title": "Verification failed", "content":
        "Identity couldn't be verified. Politely explain that for security you can't share account details or continue; "
        "they can visit a branch or call 0850 222 00 00. Record `verification_failed` with `record_outcome`. "
        "Don't mention debts, amounts or accounts, and don't restart verification."}),
    node("pol_faq", "policy", 1320, 40, {"title": "General banking questions", "content":
        "The customer may ask a general banking question at any point (payment channels, interest, credit score, restructuring, cards, passwords, transfers...). "
        "Answer briefly from the `knowledge_base` results in the context. If none covers it, say you don't have that information and suggest 0850 222 00 00. "
        "Then return to where the call was (for example the pending verification question). General questions never skip verification or unlock account details."}),
    node("tool_father", "tool", -260, 380, verify_tool("verify_father_name", "father_name", "father's name", "father_status",
                                                       "father_wrong", "Ali", "Checks the customer's father's name for identity verification.")),
    node("tool_year", "tool", 20, 380, verify_tool("verify_birth_year", "birth_year", "birth year", "year_status",
                                                   "year_wrong", "1985", "Checks the customer's birth year for identity verification.")),
    node("tool_place", "tool", 300, 380, verify_tool("verify_birth_place", "birth_place", "birth place", "place_status",
                                                     "place_wrong", "Konya", "Checks the customer's birth place for identity verification.")),
    node("tool_debts", "tool", 580, 380, {"name": "get_debts",
        "description": "Gets the verified customer's overdue debts from the collections API.", "parameters": [], "cases": [
            case("Not verified", [cond("state.kyc", "is_not", "verified")], [],
                 '{"error": "not_verified", "note": "Identity not verified; do not share debt details."}'),
            case("Debts", [], [], DEBTS)]}),
    node("tool_record", "tool", 900, 380, {"name": "record_outcome", "description": "Records the result of this collection call.",
        "parameters": [
            {"name": "outcome", "type": "string", "required": True, "source": "any",
             "description": "promise_to_pay (gave a payment date), no_agreement, verification_failed, callback_requested"},
            {"name": "promise_date", "type": "string", "required": False, "source": "any",
             "description": "Promised payment date, YYYY-MM-DD. Required for promise_to_pay."},
            {"name": "promised_amount", "type": "number", "required": False, "source": "any", "description": "Promised amount."},
            {"name": "note", "type": "string", "required": False, "source": "any",
             "description": "One-line summary of the customer's situation or reason."}],
        "cases": RECORD_CASES}),
    node("kb_bank", "knowledge", 1320, 380, {"title": "Banking FAQ", "kb_id": "bank_faq", "top_k": 3, "threshold": 0.3,
        "query": "", "filters": [{"field": "segment", "op": "in", "value": "{{ state.customer_segment }},all"}]}),
]
EDGES = [
    ("obs_verifying", "pol_verify"),
    ("pol_verify", "tool_father"), ("pol_verify", "tool_year"), ("pol_verify", "tool_place"),
    ("obs_verified", "pol_negotiate"), ("pol_negotiate", "tool_debts"), ("pol_negotiate", "tool_record"),
    ("obs_failed", "pol_failed"), ("pol_failed", "tool_record"), ("pol_faq", "kb_bank"),
]

PROJECT = {
    "name": "Debt Collection Assistant",
    "team": "Collections",
    "description": "Identity check, debt details, payment promise and result logging (example).",
    "agent": {
        "name": "Collections Assistant",
        "instructions": (
            "You are a bank's collections assistant on a phone call with {{ state.customer_name }} about overdue payments. "
            "Reply in the customer's language (English by default) and be formal. Stay calm, respectful and empathetic, "
            "but keep the goal clear: get a concrete payment date. Keep messages short like a phone call and ask one thing at a time."
        ),
    },
    "variables": VARIABLES,
    "nodes": NODES,
    "edges": [{"id": f"e-{s}-{t}", "source": s, "target": t} for s, t in EDGES],
    "knowledge_bases": [{"key": "bank_faq", "name": "Banking FAQ", "description": "Example questions and answers",
                         "records": KB_RECORDS}],
}

if __name__ == "__main__":
    OUT.write_text(json.dumps(PROJECT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}")
