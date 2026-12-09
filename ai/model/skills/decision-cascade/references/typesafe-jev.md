# Worked example: TypeSafe Jev with a Kimi K3 fallback

Source: Mr. Buzzoni, "How to Cut Your Agent Bill by 90% With Jev Engineering and Kimi K3",
<https://x.com/Mr_Buzzoni/status/2104783226833186920>, posted 2026-09-29, read 2026-12-09.
Every figure below is a vendor or promotional claim from that thread. None was verified. Check
<https://docs.typesafe.ai/api> before relying on a number or an API detail.

## What Jev is (as claimed)

A non-generative decision model from TypeSafe AI (out of stealth 2026-09-15). You send state and
typed questions; it returns answers with probabilities. Trained for calibration: answers given 90%
should be right about 90% of the time on your data.

| Type   | Returns                                          | Rules                    |
| ------ | ------------------------------------------------ | ------------------------ |
| Choice | choice, probability per option, confidence       | up to 255 options        |
| Score  | score (can fall between levels) and distribution | 2 to 10 ordered levels   |
| Noul   | probability of yes                               | 0.5 means it cannot tell |

- Endpoint `POST https://api.typesafe.ai/v1/systemone`; Python SDK `typesafe-sdk`, `client.system_one(state=..., questions=...)`.
- Pin `jev-1.13.0`; `jev-latest` moves.
- Limits: state plus questions about 64K tokens, text only, 1,200 requests and 250,000 tokens per second.
- Claimed speed and price: 70 to 500 ms, $0.042 per million input tokens, output free.
- Claimed fan-out gain: 13 questions over one 53,777-character document, 12.2x cheaper and 10x faster as one call than as thirteen.
- Claimed weak spots (jev-1.13 "jaggedness" page): literal reading, counting, dates, context rot, trusting the state, no explanations or images, multi-hop chains.

## Example routing code shape

```python
THRESHOLD = 0.95  # fraud screen setting in the source; tune per action
a = jev.system_one(state={"email": email},
                   questions={"category": Choice(instructions="What does the sender of `email` want?",
                                                 criteria=CRITERIA)}).answers["category"]
if a.confidence >= THRESHOLD and a.choice != "other":
    return a.choice                      # classifier answers
k = ask_stronger_model(email, guess=a.choice)   # JSON: category, reason, sure
return k["category"] if k["sure"] else ("review", a.choice, k["category"])  # human sees both
```

`CRITERIA` is a dict of option name to a one-line situation, with an `other` exit.

## Claimed results (unverified)

- Fraud screen, 100 emails: all classified in 1.42 s; the 31 under 95% confidence went to Kimi K3; 96 of 100 right in 16 s for about $0.07.
- 10,000 emails a month, 10% escalated: frontier model $300, Kimi K3 alone $90, cascade $9.42.
- 1,018 papers sorted into 24 topics for $0.08, against $3.99 to summarize them with an LLM.

## Integrations named in the source

LangChain `langchain-typesafe` (`ModelRouterMiddleware`, `AutoModeMiddleware` for tool-call risk
checks); Pydantic AI `pydantic-ai-slim[typesafe]` (output type becomes questions, `FallbackModel`
hands unsure answers to an LLM); Vercel AI SDK `@ai-sdk/typesafe-ai`.
