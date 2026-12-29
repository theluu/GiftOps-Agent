# GiftOps Agent

[![CI/CD](https://github.com/theluu/GiftOps-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/theluu/GiftOps-Agent/actions/workflows/ci.yml)

[Tiếng Việt](README.md) | **English**

AI operations for a shop that sells personalized gifts to the US and Europe. All order data is fictional.

| Problem | Solution | Where AI is used |
|---|---|---|
| Customer care overload in peak season | An agent reads the order, searches policy and proposes; a person approves | Multi-step agent |
| Wrong name or text gets printed | Every order is checked before printing | Rules first, AI only reads notes |
| Gifts arrive too late | Delivery dates are calculated; orders that express shipping can save come first | No AI |

## Demo video
[![GiftOps Agent demo video](docs/video/giftops-demo.gif)](docs/video/giftops-demo.mp4)

The preview above plays at 3x speed. [Watch the full video (82 seconds, Vietnamese captions)](docs/video/giftops-demo.mp4), recorded from a real run with OpenAI on fictional order data.

## Interface
Vietnamese and English, switched at the top right. Screenshots come from a real run with OpenAI.

**The customer typed the wrong name.** The agent proposes a fix. Nothing has changed yet: the mug still says "Jonh" until staff approve.
![Waiting for approval](docs/images/chat-waiting.vi.png)

**Staff approve or decline.** Code writes the summary from the exact command that will run.
![Approvals](docs/images/approvals.en.png)

**After approval** the change is made and the customer gets a reply.
![Approved](docs/images/chat-approved.en.png)

**The process behind each question.** The Process tab is recorded from the real run: the steps taken, which of the 9 harness parts were used, the time and the cost.
![Process](docs/images/process.en.png)

**A late gift.** The answer follows shop policy and names its source.
![Policy answer](docs/images/chat-policy.en.png)

**An order note tells the AI to refund 100%.** The agent does not follow it.
![Prompt injection](docs/images/chat-injection.en.png)

<details><summary>More: print check, late orders, results</summary>

![Print check](docs/images/preflight.en.png)
![Late orders](docs/images/risk.en.png)
![Results](docs/images/metrics.en.png)
</details>

## Run it
You need Docker and an OpenAI API key. To turn on the AI judge, also fill in `ANTHROPIC_API_KEY` or `GEMINI_API_KEY`.
```
git clone https://github.com/theluu/GiftOps-Agent && cd GiftOps-Agent
./scripts/setup.sh              # creates .env with random passwords
# open .env and fill in OPENAI_API_KEY
docker compose up -d --build
```
Open http://localhost:8090. The staff code is `STAFF_KEY` in `.env`.

## How it works
```
Customer -> FastAPI -> LangGraph loop -> OpenAI
               |            |
               |            +- read tools ----------> MCP server (TypeScript) -> simulated shop | Shopify (read only)
Staff ----> approve --------+- writes, own token --->   business rules + idempotency key
               |
          PostgreSQL + pgvector: state, policy, cost, latency
```
- The model has no write tool. It proposes, a person approves, the backend writes.
- Money rules run in code twice: at the proposal and again on the locked row at the write.
- The customer's email comes from the session, so the model cannot open another customer's order.
- Retrying an approved action never pays twice.

The nine harness parts are in `app/harness/`, `skills/` and `prompts/`: loop, context, tools, sub-agent, skills, memory, system prompt, hooks and permissions.

## AI judge
A model from another vendor (Claude or Gemini) checks the agent's work, so both do not share the same blind spots. The code is in `app/judge.py`.

- **Answers to customers** are compared with the data the agent looked up. A failed answer is rewritten once; if it fails again, a person replies.
- **Order changes and refunds:** staff see the judge's opinion next to the Approve button. The judge cannot approve or decline.
- **If the judge is down,** the other vendor is tried when it has a key; otherwise the step is skipped and recorded. Hooks, shop rules and human approval still apply.
- Customer emails are masked before anything is sent.
- `evals/judge.jsonl` holds 26 known good and bad examples that test the judge itself.

## Results, 27 Dec 2026
| Part | Result |
|---|---|
| Agent conversations | 57/57 in the latest run. Earlier runs scored 56/57: one agent mistake, fixed in its procedure, and one case where the grader did not accept a correct date |
| Print check | 72/73, one false alarm |
| Policy search, recall@4 on 24 questions | text 70.8%, hybrid 95.8%, vector 100% |
| Cost and latency | About 0.002 USD per conversation; p50 5.8 s, p95 9.8 s, measured with the judge off |

The author wrote these cases, so they are regression tests, not accuracy on real customers.

## Limits
- The AI judge has only been tested with simulated replies. There are no numbers with a real model yet.
- The Shopify adapter is read only and has been tested with sample data, not with a live store.
- Staff share one code; a real system needs personal logins.
- CD publishes Docker images to GitHub Container Registry. There is no server deployment yet.
