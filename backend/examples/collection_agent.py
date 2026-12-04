""""Collection Demo" projesinin elle yazılmış Parlant 4 karşılığı.

Platform (app/builder.py) bu kodu canvas JSON'undan otomatik üretiyor; burada aynı
şeyi tek dosyada, okunabilir şekilde yazdım. Canvas'taki her kutunun karşılığı
yorumlarda var.

ÖNEMLİ: Parlant 4'te Journey yok. Eski (3.x) karşılıkları:

    Journey(title, conditions, states)   ->  numaralı adımlar içeren tek bir Policy
                                             + koşulu bir Observation'a bağlamak (depend_on)
    journey chat_state                   ->  Policy metnindeki "1. 2. 3." adımları
    journey tool_state                   ->  Policy'ye verilen tools=[...]; adımda tool adı geçer
    journey'den çıkış / dallanma          ->  ayrı Observation'lar (obs_verified / obs_failed)
                                             ve onlara bağlı ayrı Policy'ler
    Guideline(condition, action)         ->  Observation(condition) + Policy(content, dependencies=[obs])
                                             ya da koşulsuz tek Policy
    guideline.prioritize_over / exclude  ->  aynı isimle Rule üzerinde duruyor
    context variable                     ->  burada session.metadata["state"] (bizim state'imiz)

Çalıştırmak için model ayarları gerekir (bkz. app/runner.py:model_routes).
"""

import asyncio  # NOT: "from __future__ import annotations" yok, @p.tool imzayı runtime'da okuyor
import json
import unicodedata
from datetime import date, timedelta
from typing import Annotated, Optional

import parlant.sdk as p

# ─────────────────────────────────────────────────────────────────────────────
# State: Parlant'ın değil, BİZİM tuttuğumuz konuşma durumu.
# Session metadata'sında "state" anahtarı altında saklanıyor (builder.StateStore).
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_STATE = {
    "customer_name": "John Miller",
    "customer_segment": "retail",
    "kyc": "in_progress",          # in_progress / verified / failed
    "father_status": "pending",    # pending / passed / locked
    "year_status": "pending",
    "place_status": "pending",
    "father_wrong": 0, "year_wrong": 0, "place_wrong": 0,
    "passed_count": 0, "locked_count": 0,
    "outcome": "", "promise_date": "", "promised_amount": 0, "outcome_note": "",
}


async def load_state(session: p.Session) -> dict:
    return {**DEFAULT_STATE, **(await session.metadata.get("state") or {})}


async def save_state(session: p.Session, state: dict) -> None:
    await session.metadata.set("state", state)


def normalize(text: str) -> str:
    """Jinja'daki |normalize filtresi: büyük/küçük harf, ı/i, aksan farkını yok say."""
    t = str(text).replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return " ".join(t.split())


# ─────────────────────────────────────────────────────────────────────────────
# Tool'lar. Canvas'taki "mock response" listesi = aşağıdaki if/elif zinciri.
# Bu koşullar Parlant'ın değil, tool'un KENDİ kodu: Parlant sadece fonksiyonu
# çağırıp dönen JSON'u modele gösteriyor. Hangi if'in çalıştığını Parlant bilmez.
# ─────────────────────────────────────────────────────────────────────────────

def _progress(state: dict, result: str, **extra) -> dict:
    return {
        "result": result, **extra,
        "verification": state["kyc"],
        "questions": {
            "father_name": state["father_status"],
            "birth_year": state["year_status"],
            "birth_place": state["place_status"],
        },
    }


async def _verify(answer: str, correct: str, status: str, wrong: str) -> p.ToolResult:
    """Üç güvenlik sorusunun ortak mantığı (canvas'ta her tool'da 7 satır case)."""
    session = p.Session.current
    s = await load_state(session)

    # case 1: "Verification already finished"  → tekrar çağrılırsa hiçbir şey değişmez
    if s["kyc"] != "in_progress":
        return p.ToolResult(data={"result": "verification_already_finished", "verification": s["kyc"],
                                  "next_step": "Ask no more security questions."})
    # case 2: "This question is already closed"
    if s[status] != "pending":
        return p.ToolResult(data=_progress(s, f"question_already_{s[status]}"))

    if normalize(answer) == normalize(correct):
        s[status] = "passed"
        s["passed_count"] += 1
        if s["passed_count"] == 2:                      # case 3: ikinci doğru → verified
            s["kyc"] = "verified"
            await save_state(session, s)
            return p.ToolResult(data=_progress(
                s, "correct", next_step="Identity verified. Ask no more security questions; continue with the call."))
        await save_state(session, s)                    # case 4: doğru
        return p.ToolResult(data=_progress(s, "correct"))

    if s[wrong] == 1:                                   # ikinci yanlış → soru kilitlenir
        s[wrong], s[status] = 2, "locked"
        s["locked_count"] += 1
        if s["locked_count"] == 2:                      # case 5: iki soru kilitli → failed
            s["kyc"] = "failed"
            await save_state(session, s)
            return p.ToolResult(data=_progress(
                s, "wrong", attempts_left=0, next_step="Verification failed. Ask no more security questions."))
        await save_state(session, s)                    # case 6
        return p.ToolResult(data=_progress(s, "wrong", attempts_left=0))

    s[wrong] += 1                                       # case 7: bir hak kaldı
    await save_state(session, s)
    return p.ToolResult(data=_progress(s, "wrong", attempts_left=1))


@p.tool
async def verify_father_name(
    father_name: Annotated[str, p.ToolParameterOptions(
        source="customer", display_name="father's name",
        description="The father's name exactly as the customer said it.")],
) -> p.ToolResult:
    """Checks the customer's father's name for identity verification."""
    return await _verify(father_name, "Ali", "father_status", "father_wrong")


@p.tool
async def verify_birth_year(
    birth_year: Annotated[str, p.ToolParameterOptions(
        source="customer", display_name="birth year",
        description="The birth year exactly as the customer said it.")],
) -> p.ToolResult:
    """Checks the customer's birth year for identity verification."""
    return await _verify(birth_year, "1985", "year_status", "year_wrong")


@p.tool
async def verify_birth_place(
    birth_place: Annotated[str, p.ToolParameterOptions(
        source="customer", display_name="birth place",
        description="The birth place exactly as the customer said it.")],
) -> p.ToolResult:
    """Checks the customer's birth place for identity verification."""
    return await _verify(birth_place, "Konya", "place_status", "place_wrong")


@p.tool
async def get_debts() -> p.ToolResult:
    """Gets the verified customer's overdue debts from the collections API."""
    s = await load_state(p.Session.current)
    if s["kyc"] != "verified":
        return p.ToolResult(data={"error": "not_verified", "note": "Identity not verified; do not share debt details."})
    today = date.today()
    return p.ToolResult(data={
        "customer_id": "CUST-1001", "currency": "USD",
        "debts": [
            {"product": "Credit card", "account": "**** 4821", "total_debt": 1245.00,
             "minimum_payment": 320.00, "days_past_due": 47},
            {"product": "Personal loan installment", "account": "LN-778201", "total_debt": 480.00,
             "minimum_payment": 480.00, "days_past_due": 32},
        ],
        "total_overdue": 1725.00, "minimum_to_stop_escalation": 800.00,
        "late_interest_monthly_percent": 4.25, "legal_follow_up_after_days": 90,
        "today": today.isoformat(), "today_weekday": today.strftime("%A"),
        "latest_acceptable_payment_date": (today + timedelta(days=30)).isoformat(),
    })


@p.tool
async def record_outcome(
    outcome: Annotated[str, p.ToolParameterOptions(
        source="any",
        description="promise_to_pay (gave a payment date), no_agreement, verification_failed, callback_requested")],
    promise_date: Annotated[Optional[str], p.ToolParameterOptions(
        source="any", description="Promised payment date, YYYY-MM-DD. Required for promise_to_pay.")] = None,
    promised_amount: Annotated[Optional[float], p.ToolParameterOptions(
        source="any", description="Promised amount.")] = None,
    note: Annotated[Optional[str], p.ToolParameterOptions(
        source="any", description="One-line summary of the customer's situation or reason.")] = None,
) -> p.ToolResult:
    """Records the result of this collection call."""
    session = p.Session.current
    s = await load_state(session)
    today = date.today()

    if s["outcome"]:
        return p.ToolResult(data={"saved": False, "reason": "already_recorded"})
    if outcome == "verification_failed" and s["kyc"] != "failed":
        return p.ToolResult(data={"saved": False, "reason": "verification_has_not_failed"})
    if outcome != "verification_failed" and s["kyc"] != "verified":
        return p.ToolResult(data={"saved": False, "reason": "not_verified"})
    if outcome == "promise_to_pay":
        try:
            d = date.fromisoformat((promise_date or "")[:10])
        except ValueError:
            return p.ToolResult(data={"saved": False, "reason": "promise_date_missing_or_invalid",
                                      "expected_format": "YYYY-MM-DD"})
        if d < today:
            return p.ToolResult(data={"saved": False, "reason": "date_in_the_past"})
        if d > today + timedelta(days=30):
            return p.ToolResult(data={"saved": False, "reason": "date_too_far",
                                      "latest_acceptable": (today + timedelta(days=30)).isoformat()})

    s.update(outcome=outcome, promise_date=promise_date or "",
             promised_amount=promised_amount or 0, outcome_note=note or "")
    await save_state(session, s)
    return p.ToolResult(data={"saved": True, "outcome": outcome,
                              "promise_date": s["promise_date"], "promised_amount": s["promised_amount"]})


# Bu tool'lar state'e yazıyor. Canvas'taki turuncu "sets kyc / sets outcome"
# kesikli çizgilerinin backend'deki karşılığı aşağıdaki reevaluate_after(...).
STATE_TOOLS = [verify_father_name, verify_birth_year, verify_birth_place, record_outcome]


# ─────────────────────────────────────────────────────────────────────────────
# "Condition" kutuları (mode=expression) = evaluation_func'lu Observation.
# Her turn LLM'e sorulmadan, bu Python fonksiyonu çalışıp true/false döner.
# ─────────────────────────────────────────────────────────────────────────────

def state_is(var: str, value: str):
    async def check(ctx: p.RuleEvaluationContext, rule) -> p.RuleEvaluation:
        s = await load_state(ctx.session)
        ok = s.get(var) == value
        return p.RuleEvaluation(id=rule.id, is_relevant=ok, reasoning=f"state.{var} == {value!r} → {ok}")
    return check


async def session_state_retriever(ctx: p.RetrieverContext) -> p.RetrieverResult | None:
    """Agent instructions'taki {{ state.customer_name }} gibi yerleri canlı değerle doldurur
    ve tüm state'i modele bağlam olarak verir (builder.make_state_retriever)."""
    s = await load_state(ctx.session)
    return p.RetrieverResult(data={"session_state": s})


async def faq_retriever(ctx: p.RetrieverContext) -> p.RetrieverResult | None:
    """Knowledge kutusu (Banking FAQ). Platformda Qdrant'ta arar, filtre:
    segment in [state.customer_segment, 'all']. Burada sadece iskelet."""
    msg = ctx.interaction.last_customer_message
    if not msg:
        return None
    s = await load_state(ctx.session)
    hits: list[dict] = []  # = app.knowledge.search(kb, msg.content, [{"field": "segment", "op": "in", "value": f"{s['customer_segment']},all"}], 3, 0.3, target=...)
    return p.RetrieverResult(data={"knowledge_base": {"source": "Banking FAQ", "results": hits}}) if hits else None


# ─────────────────────────────────────────────────────────────────────────────
# Agent + kurallar
# ─────────────────────────────────────────────────────────────────────────────

async def build(server: p.Server) -> p.Agent:
    agent = await server.create_agent(
        id="agent",
        name="Collections Assistant",
        instructions=(
            "You are a bank's collections assistant on a phone call with the customer (name in session_state) "
            "about overdue payments. Reply in the customer's language (Turkish by default) and be formal. "
            "Stay calm, respectful and empathetic, but keep the goal clear: get a concrete payment date. "
            "Keep messages short like a phone call and ask one thing at a time."
        ),
        preamble_config=p.PreambleConfiguration.encourage(),
    )
    await agent.attach_retriever(session_state_retriever, id="session-state",
                                 title="Session state", description="Current state values of this conversation")

    # Glossary term
    await agent.create_term(name="fga", description="tüm borçlarımı yarın ödeyeceğim demek",
                            synonyms=["hemen ödüyorum"])

    # ── Condition kutuları ────────────────────────────────────────────────
    obs_verifying = await agent.create_observation(
        title="Verification in progress",
        condition="Identity verification hasn't finished yet in this conversation",
        evaluation_func=state_is("kyc", "in_progress"),
    )
    obs_verified = await agent.create_observation(
        title="Identity verified",
        condition="The customer's identity was verified in this conversation",
        evaluation_func=state_is("kyc", "verified"),
    )
    obs_failed = await agent.create_observation(
        title="Verification failed",
        condition="Identity verification failed in this conversation",
        evaluation_func=state_is("kyc", "failed"),
    )
    obs_promised = await agent.create_observation(
        title="Payment promise recorded",
        condition="The customer's payment promise was just recorded and the call is closing",
        evaluation_func=state_is("outcome", "promise_to_pay"),
    )

    # ── "Always on" kurallar (koşulsuz policy: her turn LLM matcher değerlendirir) ──
    wrong_person_reply = await agent.create_canned_response(
        template="kendisi bize 0850 222 00 00 numarasından ulaşabilir.")
    await agent.create_policy(
        title="Someone else answered", weight=p.Weight.HIGH,
        content=("If the person says they are not the customer, or a third party answers, share nothing about the "
                 "customer, the debt or the reason for the call. Ask them to have the customer call the bank at "
                 "0850 222 00 00 and end the call politely."),
        canned_responses=[wrong_person_reply],
    )

    # Eski "KYC journey"si: adımlar policy metninde, tool'lar policy'ye bağlı.
    pol_verify = await agent.create_policy(
        title="Identity verification", weight=p.Weight.HIGH,
        content=(
            "Every call starts with identity verification; share no account or debt details before it is done. "
            "Ask one question per message:\n"
            "1. Greet the customer, introduce yourself as the bank's collections assistant and say you'll ask a few security questions.\n"
            "2. Ask for their father's name and check it with `verify_father_name`.\n"
            "3. Ask for their birth year and check it with `verify_birth_year`.\n"
            "4. Ask for their birth place and check it with `verify_birth_place`.\n"
            "After every check, look at `questions` in the result and ask the first one still `pending`, in the order above; "
            "skip `passed` and `locked` ones. If the answer was wrong and `attempts_left` is 1, say it didn't match and ask "
            "the same question again. Never hint at or reveal the correct answer. "
            "Stop asking as soon as `verification` is `verified` or `failed`."
        ),
        tools=[verify_father_name, verify_birth_year, verify_birth_place],
        # "only when" kenarı. Tek başına yetmez: kural sayısı azken Parlant hepsini
        # tek turda LLM'e sorar, bağımlılığı sonradan uygular. evaluation_func ile
        # kural tamamen kodla açılıp kapanır, matcher LLM'i bu kural için hiç çalışmaz.
        dependencies=[obs_verifying],
        evaluation_func=state_is("kyc", "in_progress"),
    )

    pol_faq = await agent.create_policy(
        title="General banking questions",
        content=("The customer may ask a general banking question at any point (payment channels, interest, credit score, "
                 "restructuring, cards, passwords, transfers...). Answer briefly from the `knowledge_base` results in the "
                 "context. If none covers it, say you don't have that information and suggest 0850 222 00 00. Then return "
                 "to where the call was (for example the pending verification question). General questions never skip "
                 "verification or unlock account details."),
    )
    await pol_faq.attach_retriever(faq_retriever, id="kb-faq")

    # ── Koşula bağlı kurallar ("only when" kenarı = dependencies) ─────────
    # Eski "Negotiation journey"si; journey condition'ı = obs_verified.
    pol_negotiate = await agent.create_policy(
        title="Debt talk and payment promise",
        content=(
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
            "Never threaten or belittle; never invent amounts, fees or dates that aren't in the tool data. Record the result only once."
        ),
        tools=[get_debts, record_outcome],
        dependencies=[obs_verified],
        evaluation_func=state_is("kyc", "verified"),
    )

    pol_failed = await agent.create_policy(
        title="Verification failed",
        content=("Identity couldn't be verified. Politely explain that for security you can't share account details or "
                 "continue; they can visit a branch or call 0850 222 00 00. Record `verification_failed` with "
                 "`record_outcome`. Don't mention debts, amounts or accounts, and don't restart verification."),
        tools=[record_outcome],
        dependencies=[obs_failed],
        evaluation_func=state_is("kyc", "failed"),
    )

    closing_reply = await agent.create_canned_response(
        template=("Teşekkür ederim. {{ promise_date }} tarihinde {{ amount }} tutarındaki ödeme sözünüzü kaydettim. "
                  "Ödemenizi o gün yapmanız, gecikme faizinin daha fazla artmaması açısından önemli. İyi günler dilerim."),
        note="Use only as the closing message after the payment promise is saved. Fill in the confirmed date and amount; ask no new questions.",
    )
    pol_closing = await agent.create_policy(
        title="Closing after promise",
        content=("The payment promise is saved. Close the call in one short message: thank the customer, repeat the "
                 "confirmed date and amount, remind them that paying on that day stops late interest from growing "
                 "further, and say goodbye. Ask no new questions."),
        canned_responses=[closing_reply],
        dependencies=[obs_promised],
        evaluation_func=state_is("outcome", "promise_to_pay"),
    )fg

    # ── Turuncu kesikli kenarların backend karşılığı ──────────────────────
    # Bir tool state'i değiştirdiği AN, bu kurallar aynı turn içinde yeniden
    # değerlendirilir. Bu sayede 2. doğru cevaptan sonra, müşteri yeni mesaj
    # yazmadan pol_negotiate devreye girip get_debts çağrılabiliyor.
    # (builder.py hepsine STATE_TOOLS'un tamamını bağlıyor; burada sadece ilgili olanlar.)
    verify_tools = [verify_father_name, verify_birth_year, verify_birth_place]
    for rule in (obs_verifying, pol_verify, obs_verified, pol_negotiate, obs_failed, pol_failed):
        await rule.reevaluate_after(*verify_tools)
    for rule in (obs_promised, pol_closing):
        await rule.reevaluate_after(record_outcome)

    return agent


async def main() -> None:
    async with p.Server() as server:  # models=... için app/runner.py:model_routes'a bak
        await build(server)


if __name__ == "__main__":
    asyncio.run(main())
