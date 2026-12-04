# Agent Studio

A no-code platform where teams build Parlant agents by dragging boxes onto a canvas.

- **frontend/**: Vite + React + React Flow. Building blocks on the left, canvas in the middle, test chat on the right.
- **backend/**: FastAPI + Parlant. Stores projects, runs each project in its own Parlant server and relays the chat.
- **Qdrant**: knowledge bases (`agent-platform-qdrant` container, data in `qdrant-data/`).

## Setup on a new machine (Windows)

Needs Python 3.12–3.14, Node.js 20.19+ / 22.12+ and Docker Desktop (running).

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1   # once: venv, requirements, npm ci, Qdrant container
powershell -ExecutionPolicy Bypass -File .\run.ps1     # every time; Ctrl+C stops
```

Not in git: model keys (enter them again in ⚙ Models), `qdrant-data/` (re-import knowledge bases) and the request log.

`backend/requirements.txt` is generated from `uv.lock`; after changing dependencies run
`uv export --project backend --frozen --no-hashes --no-dev --no-emit-project -o backend/requirements.txt`.

## Running by hand

```powershell
docker start agent-platform-qdrant
cd backend; .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
cd frontend; npm run dev        # http://localhost:5173
```

Model keys are entered per project in ⚙ Models; `OPENROUTER_API_KEY` in `backend/.env` is not used by agents.

## Models (⚙ Models in the header)

Per project, four roles map onto Parlant's model routes: **Reply** (`react`), **Rule matching** (`matching.*`, plus a
**ranking model** on `matching.rank[capability=decision]`, e.g. jev), **Other engine tasks** (`review.*`, `compaction`,
`indexing`) and **Embeddings** (`embedding.*`, also used for knowledge-base search). There are no defaults: every model
(and, for OpenRouter, every key) must be filled in or the test chat can't start. Each role picks a provider:

- **OpenRouter**: model and key required.
- **OpenAI-compatible**: vLLM, Ollama, LM Studio, OpenAI… Enter the server address (vLLM: `http://localhost:8000/v1`)
  and the model name it serves. The reply role uses the OpenAI **Responses API** (`/v1/responses`), so the server must
  support it (recent vLLM does). Embedding vector size is detected automatically if left empty.

Keys are per role, stored in `backend/data/secrets/<project>.json` (gitignored), passed to the project's process
through an environment variable, and never returned to the browser. **Reasoning** (Off / Low / Medium / High) is
shown only for models that support it, per OpenRouter's public model list, and must then be chosen; "Off" is Parlant's
`minimal` (off where the model allows, otherwise its lowest level). Decision and embedding models have none. Less
reasoning = the first word appears sooner. With rule matching on vLLM there is no ranking model (no Decisions endpoint). Changing the embedding model requires re-importing
knowledge bases.

## Building blocks

The agent itself (name, personality, general instructions) is in **Agent settings** at the top left.
It applies to the whole conversation, so it isn't a box: every rule belongs to it.

| Box | What it does |
|---|---|
| Rule | What to do in a situation; can be a numbered step-by-step flow |
| Condition | Switches connected rules on only while true: exact state checks, or the AI judges the conversation |
| Tool | Inputs in Parlant's format + mock responses checked top to bottom, each with conditions and state updates |
| Knowledge | Searches a Qdrant knowledge base: number of results, min. similarity, payload filters |
| Example reply | A sample message whose wording and tone the agent imitates (not pasted verbatim) |
| Fixed reply | Sent word for word, no AI: as the opening message, or as the whole answer when a connected rule applies. With a state-check condition no model is called at all; with an AI-judged rule only matching runs |
| Glossary term | Company words the agent must understand; always applies |

Each box shows at the bottom where it applies ("Always considered", "Active only when …", "Not connected").

Connection meaning comes from the box types: rule–tool (**uses**), condition–rule (**only when**),
rule→rule (**after**), rule–knowledge (**looks up**), rule–example reply (**example**), rule–fixed reply (**replies**).
Knowledge or example replies not connected to a rule apply to every message.

Hover a box or a connection and press × to delete it.

Dashed lines are drawn automatically and can't be deleted; they show links that exist anyway:
the **agent** → every rule with no condition (**always on**), unconnected knowledge / example replies, glossary terms;
a **tool** → a condition, when the tool changes a state value the condition checks (**sets kyc**).

## Test chat

- **State** sits in a panel beside the chat and updates live; changed values glow. ✎ there adds or edits variables.
- Replies stream in as they are written (a cursor shows while the text is still coming).
- Under every reply, **⏱ steps** shows when the first word existed, and lists what the engine ran and how long each took: LLM calls (rule matching,
  writing the reply, reviews; with the model), embeddings, knowledge searches, tool calls. Recorded by
  `backend/app/timing.py` from Parlant's tracer into `data/runtime/<project>/trace.jsonl`.

## Tests (🧪 Tests in the header)

Scenarios are written once and re-run after every change (prompt, rule, tool…): **▶ Run all** runs them against the
saved flow and shows what passed, with the full transcript. Each scenario has:

- **The customer**: either *an LLM plays the customer* from a step-by-step description ("give the father's name wrong
  once, then the right birth year, promise to pay on Friday"), or *fixed messages* sent one per agent reply.
- **Suggestions**: when a scenario fails or errors, the judge model reads the project's JSON with the transcript and
  says why it didn't work and what to change. Nothing is edited automatically.
- **Starting state**: values that differ from the defaults (e.g. `customer_name`).
- **What should happen**: expectations in plain words, graded by an LLM judge against the transcript (with tool calls and
  state changes), and exact checks on the final state (`father_wrong` equals 1, `promise_date` is not empty).

⚙ Tester model picks the tester / judge model (OpenRouter or OpenAI-compatible); the key falls back to the Reply key.
Stored in `backend/data/tests/<project>.json`; the last 30 runs in `<project>.runs.json`. Up to 3 scenarios run at once.

## API (🔌 API in the header)

`POST /api/v1/agents/<project>/chat` with `{"conversation_id", "message", "trace_id", "state"}`: no `conversation_id`
starts a conversation (with `state` overrides; without a message the agent greets first), otherwise continues it. The call
waits for the agent's answer and returns `messages`, `tool_calls`, `state`, `state_changes`. `trace_id` can also come as
an `X-Trace-Id` header. `GET /api/v1/agents/<project>/conversations/<id>` returns the history. The page has examples
(curl, PowerShell, Python, JS) and a console to try it. Set `PUBLIC_BASE_URL` if the backend is reached at another address.

With `"stream": true` the same call answers with Server-Sent Events, so a tool's *Message while it runs* arrives while
the turn is still going: `start` (`conversation_id`, `trace_id`, `request_id`), then `message` (`type`: `wait` or
`reply`, `text`) and `tool` (`tool`, `arguments`, `result`) as they happen, and finally `done` (the same body as the
normal response) or `error` (`status`, `detail`; the HTTP status is already 200 by then). Messages arrive whole, not
word by word.

**APIs your tools need** (same page) turns the mock tools into the contract their real APIs must meet, from the saved
flow: `GET /api/projects/<project>/tool-api?format=yaml|json|md` downloads OpenAPI 3.1 (YAML / JSON) or a Markdown
hand-over. Each tool is `POST /tools/<name>`; its inputs are the request body, every mock case is a named response
example (rendered with sample values chosen to satisfy the case's conditions, state updates applied), and the response
schema is inferred from those examples (review types and enums). `x-agent-state` / "Conversation state" lists which
state values the mock reads and changes: the real API needs that context as input or owns that logic itself.
Built by `backend/app/tool_spec.py`.

## Requests (📜 Requests in the header)

Every API and test request is logged in `backend/data/requests.db` (SQLite). Filter by trace id, conversation id, text,
date range, source and result; click a row to see its whole conversation turn by turn: the rules the engine used and why,
tool calls with arguments and results, state changes, the reply, and the timing of every step.

## Conditions, state updates and Jinja

Conditions and state updates are built from rows (`input birth_year` `matches` `1985`). The UI turns them
into Jinja when saving; "Show as Jinja" displays the result and "Write as Jinja instead" lets you type it.

Available in all text: `{{ state.x }}`, `{{ args.x }}` (inside a tool), `{{ today }}`, `{{ today_weekday }}`, `{{ now }}`,
`{{ last_message }}` (knowledge search). Filters: `normalize` (case and accent insensitive), `digits`, `add_days(n)`,
`to_date`, `tojson`. Variables in rule and agent text are filled with live values during the conversation.

The collection template is generated by `backend/scripts/make_collection_template.py`.

## Knowledge base file format

JSON (a list or `{"records": [...]}`) or CSV (header row, `,` or `;`):
`question` and `answer` are required, `id` is optional; every other field becomes a filterable payload field.
Filter operators: is, is not, is one of (comma list), is not one of, >, ≥, <, ≤. A filter whose value comes out empty is skipped.
