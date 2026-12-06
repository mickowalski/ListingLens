# System Design Document

ListingLens imports the bundled sales CSVs into PostgreSQL. The conversational CLI lets a buyer confirm search criteria, review a shortlist and compare hypothetical changes with the confirmed search.

## Problem and current process

Apartment buyers compare listings repeatedly while refining their budget and priorities. They currently filter portals and compare promising options manually. Reconciling trade-offs and remembering why an apartment was included takes time, although the time cost has not been measured.

Rules can filter prices and calculate differences. An LLM can interpret preferences, ask for clarification, select analysis tools, and explain trade-offs. It needs structured catalogue results, validated tool arguments, checks against returned facts, and buyer confirmation of criteria before a search.

## Inputs and outputs

- **Buyer request.** Free text in Polish or English. Follow-ups can compare a one-off change or start a revision of the confirmed criteria.
- **Catalogue.** Eleven monthly sales CSVs from the Kaggle Apartment Prices in Poland dataset, covering August 2023 through June 2024, with 195,568 source observations across 15 cities. The application imports them once per PostgreSQL catalogue. The Warsaw demo uses June 2024.
- **Criteria.** One observation month, one or more covered cities or all covered cities, hard requirements, preferences, ordered sort keys, and a shortlist limit. The buyer reviews the interpreted criteria before confirming.
- **Report.** A table of source listing IDs, observation months, historical asking prices and relevant features, plus match counts and shortlist changes for comparisons. The report can include verified highlights based on those results.

## Data flow

1. On a fresh Compose volume, PostgreSQL creates the configured database. The app creates its tables, imports the sales CSVs and records completion in a single transaction. It preserves source IDs, observation months and missing values, and reuses a completed catalogue on later starts.
2. The preferences agent uses catalogue metadata to propose criteria or ask for clarification. The CLI displays the validated draft, including the month, cities, requirements, preferences, sort order and limit.
3. On confirmation, the CLI runs the search directly and stores the result as the baseline for the active session. PostgreSQL applies hard filters and counts all eligible listings. The query sorts by matched preference count when applicable, then applies the requested keys, puts nulls last, resolves ties and applies the limit.
4. On follow-ups, the analysis agent can retrieve the confirmed result, compare one or more scenarios, or route a revision back to the preferences agent. Each comparison applies validated edits to the same baseline and preserves the month, cities and limit. A revision becomes the baseline only after confirmation.
5. The CLI renders the table and computed comparisons before requesting highlights. The reporting agent returns structured notes. The application checks their listing references, criteria and comparisons against the results and fills the report text with validated values. If reporting fails, the computed output remains available.
6. A new scenario clears the active criteria, agent history and latest report. Exiting the CLI repeats the latest report when available.

## Data sources per input

| Step | Source or tool | Dependency |
|---|---|---|
| Import | Local Kaggle sales CSVs | The importer checks required files, headers and row values. |
| Criteria | Buyer messages and catalogue metadata | The model interprets intent, the application validates the criteria, and the buyer confirms them. |
| Search and scenarios | PostgreSQL catalogue and read-only tools | All queries use validated criteria for one historical snapshot. |
| Highlights | Computed results and confirmed criteria | Structured notes are checked against the corresponding result before rendering. |

Choosing sources and a refresh process for current listings is post-MVP work.

## Components and diagram

The importer stores the catalogue and its completion marker together.

```mermaid
flowchart LR
    CSV[Kaggle CSV files] -->|batch import| I[Importer]
    I -->|observations and completion marker| DB[(PostgreSQL catalogue)]
```

The CLI coordinates confirmation, search, follow-ups and reporting.

```mermaid
sequenceDiagram
    actor Buyer
    participant CLI as Conversational CLI
    participant P as Preferences agent
    participant A as Analysis agent
    participant T as Catalogue search
    participant R as Reporting agent

    Buyer->>CLI: Request in free text
    CLI->>P: Interpret the request using catalogue metadata
    P-->>CLI: Validated draft criteria or clarification
    CLI-->>Buyer: Show draft or ask clarification
    Buyer->>CLI: Confirm the draft
    CLI->>T: Search with confirmed criteria
    T-->>CLI: Match count and ranked shortlist
    CLI->>CLI: Save the result as the session baseline
    CLI-->>Buyer: Render the shortlist
    opt Report highlights
        CLI->>R: Supply computed results
        R-->>CLI: Evidence-checked structured notes
        CLI-->>Buyer: Render the highlights
    end
    Buyer->>CLI: Request a what-if comparison
    CLI->>A: Supply the request and confirmed baseline
    loop Each requested variant
        A->>T: Search with validated scenario criteria
        T-->>A: Match count and ranked shortlist
    end
    A-->>CLI: Complete the analysis with computed comparisons
    CLI-->>Buyer: Render criteria changes, counts and shortlist differences
```

The same reporting step can select highlights for comparisons. Langfuse tracing is planned for evaluation runs.

## Model and tool choices

The preferences, analysis and reporting agents use Pydantic AI with the same configured OpenAI or Ollama model. The preferences and reporting agents return typed output through tool calls. The analysis agent also has tools for retrieving the baseline and comparing a scenario. PostgreSQL handles search and ranking, and Python computes comparison differences.

Test [Meta Llama 3.1 8B](https://ollama.com/library/llama3.1) as a local candidate for the agent roles using [Ollama through Pydantic AI](https://pydantic.dev/docs/ai/models/ollama/). Compare it with the baseline model on the same Polish-language buyer conversations in Langfuse. Measure how accurately each model interprets buyer criteria, selects and calls tools, and supports conclusions with tool results. Use the same separate judge model and scoring prompt for both experiment runs.

## The stack

ListingLens uses Python for the CLI and session state, Psycopg to access PostgreSQL, and Python's CSV reader for the initial import. Docker Compose runs the application and database locally. The CLI can also run on the host against PostgreSQL. See the [setup instructions](../README.md).

## Human-in-the-loop

The buyer confirms interpreted criteria before the first search and before replacing a confirmed baseline. The preferences agent can ask about ambiguous criteria. The analysis agent can clarify whether a follow-up is hypothetical or should revise the confirmed search. The report keeps missing data visible for the buyer's review.

## Planned evaluation

Use a versioned [Langfuse dataset](https://langfuse.com/docs/evaluation/experiments/datasets) of manually labelled buyer conversations covering hard requirements, preferences, ambiguous language, missing fields, no results and follow-up changes. Run the workflow as a Langfuse experiment. Use deterministic evaluators to score confirmed criteria against the labels and compare search results and scenario calculations with independently computed catalogue queries. Record tool failures, latency, model usage and model and prompt versions with the experiment, then report case and failure counts.

Use [LLM-as-a-Judge in Langfuse](https://langfuse.com/docs/evaluation/evaluation-methods/llm-as-a-judge) to assess the final report against the confirmed criteria and tool results. Score whether the evidence supports the report's claims and whether it clearly explains trade-offs and missing information. Ask the judge to cite the claim and relevant evidence when it flags a problem. Compare its scores with human labels on a small sample and record the judge's model and prompt versions with the experiment.

## Cost estimation

Model usage depends on the number of preference, analysis and reporting calls in a session. Local PostgreSQL queries and import have no per-query service fee. Model cost is the sum across calls of input tokens multiplied by the model's input rate and output tokens multiplied by its output rate. For an illustrative run totalling 10,000 input and 2,000 output tokens at one rate, cost is `0.01 × input price per million + 0.002 × output price per million`. Model prices, token counts and tracing costs remain to be measured. CSV import is a one-time local processing cost per initialized catalogue.

## Privacy and compliance

The prototype uses property listings and buyer-provided preferences. Buyers could enter personal information in free text, so minimise retained conversation data and avoid sending unnecessary fields to the model provider. Dataset licence and reuse terms, provider retention settings and any jurisdiction requirements remain to be verified before deployment. The prototype is not designed to process medical or other sensitive regulated data.

## Infrastructure

The default Compose setup uses the `postgres_data` volume to keep the catalogue across restarts. OpenAI requires network access and credentials. Ollama requires a reachable server with the chosen model loaded. Deployment, access control and hosting location remain open for a later version.

## Tradeoffs and limitations

The prototype uses historical asking prices and does not establish current availability. The catalogue has missing values and no listing descriptions or URLs. Cross-month ID semantics require verification before treating repeated IDs as a price history. Coverage is limited to the supplied data.

The reporting agent receives detailed fields for the first ten offers in each shortlist. The CLI table can show more offers when the buyer raises the result limit.

## Open questions

- Which current listing sources and refresh process can support the eventual product?
- Can repeated offer IDs support a reliable cross-month price history for a property?
- How well do the current missing-value rules serve buyers across realistic searches?
- Which model and orchestration approach meet quality and cost needs?
- Does a separate verification agent improve results over deterministic checks?
- What are the dataset's permitted uses and redistribution conditions?
