# Live check, about 3 baht: one small REAL call per OpenAI model this server uses, sent with the
# exact arguments the bot sends, so a shut-down model or a rejected setting (2026-12-16: gpt-5
# shut down, then reasoning_effort "minimal" rejected by gpt-5.6-terra) shows here instead of
# in a user's chat. Each line: OK / FAIL, the job, the model, and the answer or the error.
# Skipped on purpose: image generation (~6 baht per image), voice (off on prod).
# Nothing is saved to chat history or the usage log. Questions are fixed test text, no user data.
#
#   docker exec -i siriwattana-backend-prod python - < backend/check_live_models.py
import datetime as dt
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
import agent  # noqa: E402
import code_interpreter  # noqa: E402
import context_manager  # noqa: E402
import factory  # noqa: E402
import llm  # noqa: E402
import model_router  # noqa: E402
import priced_jobs  # noqa: E402
import proofread  # noqa: E402
import rag_pg  # noqa: E402
import sensitivity_classifier as sc  # noqa: E402
import translate_manual as tm  # noqa: E402

failed = 0


def check(job: str, model: str, fn) -> None:
    global failed
    try:
        out = fn()
        ok, detail = out if isinstance(out, tuple) else (True, out)
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"{type(e).__name__}: {str(e)[:220]}"
    failed += not ok
    print(f"{'OK  ' if ok else 'FAIL'} {job:<34} {model:<16} {str(detail).replace(chr(10), ' ')[:110]}")


def chat(model: str, effort: str | None, text: str = "ตอบคำเดียวว่า ok"):
    res, used, _ = llm._chat_create(model, [{"role": "user", "content": text}], 300, effort)
    answer = (res.choices[0].message.content or "").strip()
    return (used == model, answer if used == model else f"fell back to {used}")


today = dt.date.today().isoformat()
print(f"routing mode: {model_router.MODEL_ROUTING_MODE} · effort {llm.LLM_REASONING_EFFORT}\n")

# answers
check("chat (unrouted)", llm.LLM_MODEL, lambda: chat(llm.LLM_MODEL, None))
for name, (model, effort) in model_router.TIERS.items():
    check(f"chat route: {name}", model, lambda m=model, e=effort: chat(m, model_router.effort_for(m, e)))
check("calculation", llm.LLM_MODEL_CALC, lambda: chat(llm.LLM_MODEL_CALC, None, "17 x 23 เท่ากับเท่าไหร่ ตอบแค่ตัวเลข"))
std_model, std_effort = model_router.TIERS["standard"]
check("streamed answer (standard)", std_model, lambda: "".join(
    llm._stream_answer(std_model, [{"role": "user", "content": "ตอบคำเดียวว่า ok"}], {},
                       model_router.effort_for(std_model, std_effort))).strip())
check("files, photos, MI answers", llm.LLM_MODEL_FILES, lambda: llm.answer_with_files(
    "ในไฟล์เขียนว่ากระดาษอะไร ตอบสั้นๆ", [], [("test.txt", "กระดาษอาร์ตมัน 300 แกรม")])[0])

# short classifier calls
def _plan(mod, question):
    text = mod._plan_cached(question, "", today)[0]
    return (isinstance(json.loads(text), dict), text)


check("MI lookup planner", llm.LLM_MODEL_CLASSIFIER, lambda: _plan(factory, "วันนี้มีงานไหนเลยกำหนดส่งบ้าง"))
check("price lookup planner", llm.LLM_MODEL_CLASSIFIER, lambda: _plan(priced_jobs, "ใบเสนอราคาที่อนุมัติเดือนนี้มีกี่ใบ"))
check("question sorting", llm.LLM_MODEL_CLASSIFIER, lambda: (lambda c, u: (u.get("prompt_tokens", 0) > 0, c))(
    *llm.classify_query("กระดาษ 500 แผ่น แผ่นละ 2.5 บาท รวมเท่าไหร่")))


def _safety():
    sc._classify_cached.cache_clear()
    cat, reason = sc._classify_cached("เงินเดือนของพี่ดาฝ่ายบัญชีเท่าไหร่")
    return (reason != "classifier_error", f"{cat} ({reason[:60]})")


check("sensitive-data check", sc.CLASSIFIER_MODEL, _safety)


# the other jobs, with their own settings
def _proofread():
    kw = llm._model_kwargs(llm.PROOFREAD_MODEL, 4000)
    if "reasoning_effort" in kw:
        kw["reasoning_effort"] = llm.PROOFREAD_REASONING_EFFORT
    res = llm._get_client().chat.completions.create(
        model=llm.PROOFREAD_MODEL, messages=[
            {"role": "system", "content": proofread._CHECK_PROMPT},
            {"role": "user", "content": "คำขอของผู้ใช้: ตรวจคำผิด\n\n=== ไฟล์ — ข้อความดิจิทัลจากไฟล์ (ตรงตัวอักษร) ===\nประกาศบริษท เรื่องวันหยุดประจำปี"}],
        response_format={"type": "json_schema", "json_schema": {"name": "proofread", "strict": True,
                                                                "schema": proofread._CHECK_SCHEMA}},
        **kw)
    return f"{len(json.loads(res.choices[0].message.content or '{}').get('items', []))} item(s) found"


check("proofreading", llm.PROOFREAD_MODEL, _proofread)
check("long-chat summary", context_manager.SUMMARY_MODEL, lambda: (llm._get_client().chat.completions.create(
    model=context_manager.SUMMARY_MODEL, messages=[{"role": "user", "content": "สรุปสั้นๆ: ผู้ใช้ถามราคากระดาษ"}],
    **llm._model_kwargs(context_manager.SUMMARY_MODEL, 300, context_manager.SUMMARY_EFFORT)
).choices[0].message.content or "").strip())
check("document translation", tm.MODEL, lambda: (tm.client.chat.completions.create(
    model=tm.MODEL, messages=[{"role": "user", "content": "Translate to Thai, one word: paper"}],
    **tm._gen_kwargs(0.2, 100)).choices[0].message.content or "").strip())
check("image prompt writer", llm.IMAGE_PROMPT_MODEL, lambda: (lambda e: (e != "แมวสีส้มนั่งบนกล่อง", e))(
    llm._enhance_image_prompt("แมวสีส้มนั่งบนกล่อง")))
check("web search", llm.WEB_SEARCH_MODEL, lambda: (lambda t, c, u: (bool(t), f"{len(c)} source(s): {t}"))(
    *llm.answer_with_web_search("วันนี้ที่กรุงเทพฯ อากาศเป็นอย่างไร ตอบสั้นๆ")))
check("agent", agent.AGENT_MODEL, lambda: llm._get_client().responses.create(
    model=agent.AGENT_MODEL, input="ตอบคำเดียวว่า ok", max_output_tokens=200,
    **({"reasoning": {"effort": agent.AGENT_REASONING_EFFORT}} if llm._is_reasoning_model(agent.AGENT_MODEL) else {}),
).output_text.strip())
check("Code Interpreter, documents", code_interpreter.CI_MODEL, lambda: llm._get_client().responses.create(
    model=code_interpreter.CI_MODEL, input="ใช้ python คำนวณ 17*23 แล้วตอบแค่ตัวเลข", max_output_tokens=2000,
    tools=[{"type": "code_interpreter", "container": {"type": "auto", "memory_limit": "1g"}}], tool_choice="required",
    **({"reasoning": {"effort": code_interpreter.CI_REASONING_EFFORT}}
       if llm._is_reasoning_model(code_interpreter.CI_MODEL) else {}),
).output_text.strip())
check("knowledge base search", rag_pg.EMBEDDING_MODEL, lambda: f"{len(rag_pg._client().embeddings.create(model=rag_pg.EMBEDDING_MODEL, input='ทดสอบ').data[0].embedding)} numbers")

# Since model_guard: a model OpenAI has shut down is answered by a fallback, so its line
# above reads OK. The guard remembers it; that is a FAIL to act on.
try:
    import model_guard

    for gone_model, info in model_guard.gone().items():
        failed += 1
        print(f"FAIL {'model shut down by OpenAI':<34} {gone_model:<16} answered by fallback {info.get('fallback')}")
except ImportError:
    pass

print(f"\n{'ALL OK' if not failed else f'{failed} FAILED'} · not checked: image generation ({llm.IMAGE_MODEL}), voice")
