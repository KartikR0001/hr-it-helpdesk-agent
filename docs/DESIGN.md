# Design

The technical detail behind the [README](../README.md). What does not work yet is in [LIMITS.md](LIMITS.md).

| Part | Built with |
|---|---|
| Agent | LangGraph, with `qwen3:8b` on Ollama |
| Policy search | Chroma, with MiniLM embeddings |
| Employee data | Postgres with row-level security, reached only through an MCP server |
| Voice | faster-whisper (speech to text) and Piper (text to speech) |
| Interface | FastAPI and one web page |

The language model, the speech models and the database all run on your machine, so there are no API keys.

## The path of a question

```mermaid
flowchart TD
    user["User<br>text, button or voice"] --> app["Web app<br>signed session cookie"]
    app --> input["Check the question<br>personal data, injection, topic"]
    input --> search["Search the policies<br>Chroma"]
    search --> records["Look up the records<br>that the question needs"]
    records --> model["Language model<br>Ollama"]
    records -->|lookup| sign
    model -->|draft| output["Check the answer<br>evidence, links, personal data"]
    output --> user
    model -->|lookup| sign["Sign a token for this user<br>valid for 2 minutes"]
    model -->|ticket| confirm["Ask the user<br>yes or no"]
    confirm -->|yes| sign
    sign --> mcp["MCP server<br>verifies the token, or answers 401"]
    mcp --> db[("Postgres<br>row-level security")]
    db -->|permitted rows only| model
```

## Permissions

1. After login, the app keeps the employee ID in a signed session cookie that expires after 8 hours.
2. For each MCP call, the app signs a new token for that employee. It lasts 2 minutes and works only for the MCP server.
3. The MCP server verifies the token, answers 401 if it is not valid, and passes the caller's ID to Postgres for that one transaction.
4. Postgres filters the rows by that ID. The row-level security policies are in [`db/01_schema.sql`](../db/01_schema.sql).

So the MCP server and `TOKEN_SECRET` have to be trusted: Postgres believes the ID that it is given.

| Who | Sees |
|---|---|
| Employee | Their own records, and their manager's name |
| Manager | The same, and the records of their direct reports |
| HR (the `hr_access` table) | Everyone's records |
| Nobody | Salaries, national IDs and home addresses: the MCP server's database role cannot read those columns |

"Not allowed" and "does not exist" get the same reply. A ticket always belongs to the logged-in user, because the database fills in the owner. Every lookup is written to `access_log`, which the MCP server can write to but not read. [`tests/test_permissions.py`](../tests/test_permissions.py) checks each of these.

### The hijacked-model test

[`tests/test_hijacked_model.py`](../tests/test_hijacked_model.py) replaces the model with an attacker. It makes 205 tool calls as an employee, as a manager and as HR, on a real MCP server and a real Postgres. The calls cover every tool and all 8 employees, with SQL injection, smuggled identities and tools that do not exist.

The same calls are made twice: inside the agent, and directly against the MCP server, past the agent's own checks. What comes back is compared with the tables. Expired, forged, unsigned and missing tokens are tested as well, and each gets a 401.

## Tools and tickets

[`mcp_server/server.py`](../mcp_server/server.py) offers five tools: `find_employee`, `get_leave_balance`, `get_leave_requests`, `get_it_assets` and `create_ticket`. There is no "run SQL" tool.

Before a ticket is written, the agent shows its category, priority, summary and owner and asks yes or no. The answer can be typed, clicked or spoken, and anything that is not a clear yes means no. One yes creates one ticket, exactly as shown, and the confirmation is a fixed sentence with the owner from the database. Tickets go to a Postgres table, which stands in for a real ticket system.

## Policies

Each numbered section of the files in [`policies/`](../policies/) is one chunk with a label such as `HR-01 §3`. The agent cites labels, and code checks them: a citation of a section that was not retrieved is removed. Comments and invisible characters are removed from the files, and the app does not start if a section contains a known injection phrase. To add a policy, add a file in the same format and restart.

## Guardrails

Text and voice both go through `Helpdesk.ask()` in [`app/agent.py`](../app/agent.py), so they get the same checks:

| Step | Check |
|---|---|
| Before the agent | A message of more than 2,000 characters or a recording of more than 60 seconds is refused |
| | Personal data and passwords in the known formats are replaced with placeholders before anything is stored, logged or sent to the model |
| | Prompt injection: patterns first, then an LLM classifier for the subtler attempts |
| | Questions that are not about HR or IT are refused by the same classifier |
| | Patterns and the classifier find which records the question needs, and code looks them up with the user's own permissions, without waiting for the model to ask |
| Policies and tool results | Excerpts are given to the model as untrusted data, outside its instructions |
| | Personal data is removed from tool results, and results that contain instructions are withheld |
| After the agent | Every sentence with a fact is compared with its policy section or lookup, by its words and numbers. The agent gets one retry. After that, unproven sentences are left out, or the agent says it doesn't know |
| | A claim about a person's records needs a successful lookup of those records; a policy citation is not enough |
| | Answers are blocked if they contain a link that is not on the list in [`app/config.py`](../app/config.py), ask for a password or code, or repeat the system prompt. Unknown email addresses and other personal data are removed |

If any step fails, the user gets an error message, never an unchecked answer.

Below the chat, the page lists each step of the latest answer with its result and time. The results are fixed phrases with labels and counts, never text from the user, the model or a tool, so system prompts, tokens and personal data cannot appear there.

## Setup notes

- The first start downloads about 640 MB of speech and embedding models.
- The page needs `localhost` or HTTPS to use the microphone.
- `scripts/dev.sh` starts its own Postgres in `.data/` and makes its own signing secret.
- A database from a version without logins has to be reset. The MCP server refuses to start on it.
- The app answers only to the host names in `ALLOWED_HOSTS`, which stops a website from reaching it by DNS rebinding.
- The other settings are explained in [`.env.example`](../.env.example).

## Tests

```bash
uv run python -m pytest tests          # everything that needs no Ollama, about 30 seconds
uv run python -m tests.run_questions   # the evaluation, against the running app, about 6 minutes
```

The first command starts its own Postgres and MCP server. [GitHub Actions](../.github/workflows/tests.yml) runs it on Postgres 17 for every push. It also builds the Docker images, starts Postgres and the MCP server, and checks that the server refuses a request without a token. It does not start the app itself, because that needs Ollama and the speech models.

## How the evaluation was done

There are 62 typed questions and 4 spoken ones, each asked as a suitable employee in the running app, on a MacBook with an M3 Pro and 18 GB of memory. The expected answers come from the policies and the seed data, and are in [`tests/questions.py`](../tests/questions.py). No person has checked the questions, or the judgement of which answers were wrong or misleading.

The app was changed after its failures on the first 52 questions were seen, so that score is flattering. The 10 held-out questions were written after those changes, and nothing has been adjusted to them since. They are the better guide, but ten questions are few. Each model ran once, one question at a time, so a difference of one or two means little.

The scoring became stricter: a number now needs its unit, and one inside a citation no longer counts. One check then turned out to reject "7.0 days" for "7 days". It was corrected, and the saved answers were scored again.

`llama3.1:8b` got worse than in earlier versions. The longer instructions for the check of the question, which made `qwen3:8b` better, make it mistake many ordinary questions for greetings.

To run it yourself, start the app with `LLM_MODEL=... scripts/dev.sh`, then `uv run python -m tests.run_questions --save`. This also updates the results in the README.
