# Pre-review agent (LangGraph)

An extension of [The AI Congress](../README.md), written on a separate branch to practise LangGraph. It is not
part of the thesis as submitted, the Flask app does not call it and it is not in production.

## What it does

A graph takes a manuscript already split into sections and:

1. evaluates and summarises every section in parallel, with the app's five criteria and four levels;
2. pauses for a human decision if any section is rated `Must be improved`;
3. writes the report. The human decision is only noted in its last line: nothing is sent or blocked either way.

A second graph lets a reviewer ask about the manuscript through three read-only tools: `listar_secciones`,
`leer_seccion` and `ver_evaluacion`. Summaries can go through the app's `GptHandler`, which this branch also
fixes (braces in prompts, chunking, current models). Code comments, report and demo output are in Spanish.

## The graph

```mermaid
flowchart TD
    s([Start]) --> prepare[Prepare sections]
    prepare -. "Send, one per section" .-> evaluate[Evaluate section]
    prepare -. "Send, one per section" .-> summarise[Summarise section]
    evaluate --> consolidate[Consolidate]
    summarise --> consolidate
    consolidate -. "some section Must be improved" .-> human[Human review]
    consolidate -. "otherwise" .-> report[Write report]
    human -- "Command(resume=...)" --> report
    report --> e([End])
```

## Why LangGraph and not a loop

A loop with a thread pool can run the sections in parallel too. It would not give these for free:

- **Pause and resume.** `interrupt` saves the state; `Command(resume=...)` continues with a validated answer.
- **Partial retry.** `invoke(None, config)` repeats a failed evaluation and keeps the finished ones (rarely, one
  that ended at the same instant as the failure is repeated too).

## Run it

The agent is on the `feat/agente-langgraph` branch, not on `Master`. It needs Python 3.12 and its own environment
(it uses LangChain 1.x and the app pins 0.3.9). Clone that branch and run everything from its root:

```bash
git clone --branch feat/agente-langgraph https://github.com/OUABSL/CongresoAI.git
cd CongresoAI
```

Windows (PowerShell; in Git Bash, write the paths with forward slashes):

```powershell
py -3.12 -m venv .venv-agente
.venv-agente\Scripts\python -m pip install -r requirements-agente.txt
.venv-agente\Scripts\python demo.py
```

Linux or macOS (not tried on macOS; Ubuntu 24.04 needs the `python3.12-venv` package):

```bash
python3.12 -m venv .venv-agente
.venv-agente/bin/python -m pip install -r requirements-agente.txt
.venv-agente/bin/python demo.py
```

The demo needs no API key. It reviews an [invented manuscript](ejemplos.py) (there is no option to load yours),
approves the pause itself and asks one question. Without `--llm` no real model is involved: the evaluation is a
few rules (length and known typos), the summary is the first sentence and the assistant follows a script.
Options go after `demo.py`; `--tfg` and `--llm` exclude each other.

| Option | Effect |
|---|---|
| `--tfg` | Summaries go through the app's `GptHandler` (token counting, chunking) with a simulated model. |
| `--llm` | OpenAI's `gpt-6-luna` evaluates, summarises and answers. Needs `OPENAI_API_KEY` in the environment, costs money and sends the text to OpenAI. Not tried against the real API. |
| `--otel` | Sends traces, metrics and logs over OTLP/HTTP to `localhost:4318` (or `OTEL_EXPORTER_OTLP_ENDPOINT`). `--otel consola` prints them instead. With nothing listening, the run finishes and warns that the export failed. The `on_interrupt` and `on_resume` warnings and the `GraphInterrupt` error span come from the pause. Not tried with Grafana. |

## Test it

Run `.venv-agente\Scripts\python -m pytest -q` (Linux/macOS: `.venv-agente/bin/python -m pytest -q`). No API key needed.

## Decisions

- Evaluator and summariser sit behind small interfaces, so the graph runs and is tested without a paid model.
- The LLM evaluator returns a Pydantic object: the route is decided from its fields, not by searching text.
- The evaluator gets the manuscript as data in the user message, with its delimiters neutralised. This does not
  rule out prompt injection, and nobody is asked unless a section is flagged.
- A failed summary does not stop the run: the report says `(resumen no disponible)`.
- Telemetry uses OpenTelemetry. Prompts and responses are not captured unless `TRACELOOP_TRACE_CONTENT=true`.

## Limits

- Tests use simulated models. Quality with a real model has not been measured.
- The checkpointer is in memory: a pending pause is lost when the process ends.
- With a shared checkpointer, the graph and the assistant must not share a `thread_id`: the pause would be lost.
- The summary uses the app's prompt, which puts the title and section name in the system message. Through this
  prompt, an author could influence their own summary, not the graph's route or the assistant's tools.
- `--tfg` and `--llm` download the `tiktoken` table the first time, so that run needs internet access.
- With capture off, the trace still holds the section names (in the pause) and exception messages.
  If the model refuses to evaluate, the message includes its refusal, which could quote the manuscript.
- Configure logging before telemetry. Importing `GptHandler` already configures it, at `INFO` level.
- `--llm` sends `store=False`, which does not mean OpenAI keeps nothing: by default it retains
  abuse monitoring logs for up to 30 days ([your data](https://developers.openai.com/api/docs/guides/your-data)).
