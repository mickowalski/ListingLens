# System Design Document

The current stage initializes a PostgreSQL catalogue from the bundled sales CSVs and opens a CLI with a welcome message and import status. The conversational search workflow described below is planned for the MVP.

## Problem and current process

Apartment buyers compare listings repeatedly while refining their budget and priorities. They currently filter portals and compare promising options manually. Reconciling trade-offs and remembering why an apartment was included takes time, although the time cost has not been measured.

Rules can filter prices and calculate differences. An LLM can interpret preferences, ask for clarification, select analysis tools, and explain trade-offs. It needs structured catalogue results, validated tool arguments, checks against returned facts, and buyer confirmation of criteria before a search.

## Inputs and outputs

- **Buyer request:** free text entered in a conversational command-line interface, one message at a time. Follow-up messages can change saved criteria.
- **Prototype catalogue:** 11 monthly sales CSV files from the Kaggle Apartment Prices in Poland dataset, August 2023 to June 2024, containing 195,568 observations across 15 cities. Import is a local batch operation. The first search demo focuses on Warsaw.
- **Criteria:** structured JSON containing the observation month, location, hard requirements and preferences. Correctness means it reflects the buyer's confirmed intent and contains valid values.
- **Shortlist and scenario comparison:** a buyer-facing table and explanation with listing IDs, source month, prices, matching features and missing information. Correctness means every displayed value matches the catalogue, all hard filters are applied, and explanations are supported by tool results. The buyer can verify the criteria and results.

## Data flow

1. Start PostgreSQL with Docker Compose and create the configured database on a fresh volume. The application imports the sales CSVs into the local catalogue in one transaction, preserving listing IDs, observation month and missing values. A completed catalogue is reused on subsequent starts.
2. The buyer submits a request. The preferences agent proposes structured criteria and asks for clarification where needed.
3. The buyer confirms the criteria. The application stores them for the session.
4. The analysis agent calls search and comparison tools. The application validates arguments and runs deterministic queries and calculations.
5. The reporting agent produces a shortlist and explanations from the returned records. Deterministic validation checks factual fields and flags unsupported claims.
6. A follow-up changes the session criteria or requests a scenario. The agents coordinate a new analysis and explain the differences.

## Data sources per input

| Step | Source or tool | Dependency |
|---|---|---|
| Import | Local Kaggle sales CSVs | File schema, field meanings and reuse terms need verification. |
| Criteria | Buyer messages and session state | Model interprets intent and buyer confirms it. |
| Search and scenarios | Local catalogue and read-only search tools | Results are limited to the selected historical snapshot. |
| Explanation | Tool results and confirmed criteria | Unsupported claims must be rejected or flagged. |

Sources and retrieval for current listings are still to be determined. The prototype does not depend on live scraping.

## Components and diagram

The catalogue is prepared before a search:

```mermaid
flowchart LR
    CSV[Kaggle CSV files] -->|batch import| I[Importer]
    I -->|listing observations| DB[(PostgreSQL catalogue)]
```

During a planned search, the orchestrator coordinates the agents and retains session state:

```mermaid
sequenceDiagram
    actor Buyer
    participant CLI as Conversational CLI
    participant O as Orchestrator
    participant P as Preferences agent
    participant A as Analysis agent
    participant T as Search and comparison tools
    participant DB as PostgreSQL catalogue
    participant R as Reporting agent
    participant V as Result validator

    Buyer->>CLI: Request in free text
    CLI->>O: Message and session state
    O->>P: Interpret request
    P-->>O: Proposed criteria JSON
    O-->>CLI: Criteria for confirmation
    CLI-->>Buyer: Show criteria or ask clarification
    Buyer->>CLI: Confirm or refine
    CLI->>O: Confirmed criteria JSON
    O->>A: Analyse criteria
    A->>T: Tool arguments JSON
    T->>DB: Read-only SQL query
    DB-->>T: Listing observations
    T-->>A: Records and calculations JSON
    A-->>O: Analysis and evidence JSON
    O->>R: Prepare report
    R-->>O: Draft report and evidence IDs
    O->>V: Check report against tool results
    V-->>O: Validated report or flags
    O-->>CLI: Report and validation flags
    CLI-->>Buyer: Shortlist and explanation
```

Langfuse is planned to capture agent and tool traces for evaluation runs throughout the flow.

The preferences agent interprets the buyer's needs, distinguishes requirements from preferences and asks clarifying questions. The analysis agent selects tools and passes results to the reporting agent, which explains the shortlist and trade-offs. An orchestrator coordinates these agents and session state. The importer, database, search tools and validation rules are deterministic. Agent decisions and generated explanations are non-deterministic. The CLI collects confirmation and presents results. Monitoring records execution for evaluation.

## Model and tool choices

Use existing language models through an API for the preferences, analysis and reporting agents, with tool calling for the analysis agent. The exact models are undecided and may be shared across roles. Start evaluation with a strong model, then compare a smaller or cheaper model on the same test conversations. No live model run for this proposed workflow has been validated yet. Search and arithmetic remain application tools.

The planned Pydantic AI integration will select the provider and model in one place. The CLI and experiment runner can then use the same interface. Keep provider setup in one place so the developer can switch between OpenAI and local Ollama without changing agent logic, prompts, output schemas or tools. Choose the evaluation judge independently of the agent model.

Test [Meta Llama 3.1 8B](https://ollama.com/library/llama3.1) as a local candidate for the agent roles using [Ollama through Pydantic AI](https://pydantic.dev/docs/ai/models/ollama/). Compare it with the baseline model on the same Polish-language buyer conversations in Langfuse. Measure how accurately each model interprets buyer criteria, selects and calls tools, and supports conclusions with tool results. Use the same separate judge model and scoring prompt for both experiment runs.

## The stack

ListingLens uses Python for its CLI and PostgreSQL for its historical catalogue. The initial import uses Python's CSV reader and Psycopg. Pydantic AI is planned to request structured criteria and tool calls, with session state and buyer confirmation handled in Python. Consider [LlamaIndex](https://developers.llamaindex.ai/python/framework/) if a later version needs to retrieve information from listing descriptions, PDFs or other documents.

## Human-in-the-loop

The buyer reviews and confirms interpreted requirements before the search. If a preference is ambiguous, the agent asks before applying a consequential constraint. The buyer reviews the shortlist and missing information before making a decision. A developer reviews evaluation traces and flagged unsupported claims during development.

## Evaluation

Use a versioned [Langfuse dataset](https://langfuse.com/docs/evaluation/experiments/datasets) of manually labelled buyer conversations covering hard requirements, preferences, ambiguous language, missing fields, no results and follow-up changes. Run the workflow as a Langfuse experiment. Use deterministic evaluators to score confirmed criteria against the labels and compare search results and scenario calculations with independently computed catalogue queries. Record tool failures, latency, model usage and model and prompt versions with the experiment, then report case and failure counts.

Use [LLM-as-a-Judge in Langfuse](https://langfuse.com/docs/evaluation/evaluation-methods/llm-as-a-judge) to assess the final report against the confirmed criteria and tool results. Score whether the evidence supports the report's claims and whether it clearly explains trade-offs and missing information. Ask the judge to cite the claim and relevant evidence when it flags a problem. Compare its scores with human labels on a small sample and record the judge's model and prompt versions with the experiment.

## Cost estimation

A run comprises calls to the preferences, analysis and reporting agents, any clarification, tool calls and a final explanation. Local PostgreSQL queries and import have no per-query service fee. Model cost is the sum across agent calls of input tokens multiplied by the model's input rate and output tokens multiplied by its output rate. For an illustrative run totalling 10,000 input and 2,000 output tokens at one rate, cost is `0.01 × input price per million + 0.002 × output price per million`. Model prices, token counts and tracing costs remain to be measured. CSV import is a one-time local processing cost per initialized catalogue.

## Privacy and compliance

The prototype uses property listings and buyer-provided preferences. Buyers could enter personal information in free text, so minimise retained conversation data and avoid sending unnecessary fields to the model provider. Dataset licence and reuse terms, provider retention settings and any jurisdiction requirements remain to be verified before deployment. The prototype is not designed to process medical or other sensitive regulated data.

## Infrastructure

Run the catalogue and application locally with Docker Compose. PostgreSQL uses a named volume so the initialized catalogue persists across container restarts. A hosted model API for the planned conversational workflow requires network access and credentials. Deployment, access control and hosting location remain open for a later version.

## Tradeoffs and limitations

The prototype uses historical asking prices and does not establish current availability. The catalogue has missing values and no listing descriptions or URLs. Cross-month ID semantics require verification before treating repeated IDs as a price history. Coverage is limited to the supplied data.

For preference interpretation, a fixed form is the non-LLM alternative. An LLM is proposed to support conversational refinements. For tool selection and explanation, fixed workflows and templates are alternatives. An LLM is proposed to handle varied questions and explain trade-offs. Both choices require evaluation against deterministic results.

## Open questions

- Which current listing sources and refresh process can support the eventual product?
- What do listing IDs, distance units and negative amenity values mean in the dataset?
- How should missing features affect rankings and eligibility?
- Which model and orchestration approach meet quality and cost needs?
- Does a separate verification agent improve results over deterministic checks?
- What are the dataset's permitted uses and redistribution conditions?
