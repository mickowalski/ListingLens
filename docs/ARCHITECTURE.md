# Architecture

ListingLens is a conversational CLI backed by a fixed catalogue of historical apartment sales in 15 Polish cities. PostgreSQL stores the catalogue across runs. The CLI keeps the buyer's draft, confirmed search, and latest report for the active session.

## Features

- Describe a search in Polish or English and confirm the draft before searching one observation month across one or more covered cities.
- Filter by mandatory requirements and rank by optional preferences followed by the buyer's ordered sort keys.
- Compare multiple what-if variants with the same confirmed search. A revision of the confirmed search requires a new confirmation.
- View shortlist tables, counts and differences computed from the catalogue, with optional model-selected highlights validated against those results.

## System design

The importer validates and loads the bundled sales CSVs in one transaction on first use. The preferences agent proposes typed criteria. The CLI queries PostgreSQL directly on confirmation. The analysis agent uses read-only tools for follow-ups against the confirmed search. The CLI renders the results, then the reporting agent selects highlights that the application checks against the computed data. All three agents use Pydantic AI and the configured OpenAI or Ollama model.

See [System Design.md](System%20Design.md) for the workflows and [README.md](../README.md) for setup and the Warsaw demo.

## Limitations

- The catalogue contains historical asking prices. Current availability and transaction prices are unknown.
- Some listing fields are missing. Repeated source IDs across months need further verification before they can support price histories for individual properties.
- Agent quality, latency and cost on representative buyer conversations remain to be measured.

## Next steps

Use the planned Langfuse evaluation to measure criteria interpretation, tool calls and report grounding across representative conversations. Longer-term work includes assessing sources of current listings and measuring freshness and coverage. See the [development plan](../development%20plan.md).

