# Architecture

This document describes the planned ListingLens MVP. The application runs as a conversational CLI backed by a historical PostgreSQL catalogue.

## Features

- Describe apartment requirements and preferences in a conversational command-line interface.
- Review and confirm interpreted criteria before searching historical Warsaw listings.
- Compare a shortlist by price, area and other available features, with missing information and observation dates shown.
- Change a criterion in conversation and compare the resulting scenario with the original search.

## System design

See [System Design.md](System%20Design.md).

## Areas for improvement

- The prototype data is historical and does not establish current availability.
- Some fields are missing, and listing ID semantics need verification before building cross-month price histories.
- The dataset's reuse terms and field definitions require verification.
- Agent quality, result validation, latency and cost need evaluation on representative conversations.
- The usefulness of a separate verification agent remains to be tested.

## Product development plan

1. Import and validate the Warsaw sales data and implement catalogue search and comparison tools.
2. Build the conversational CLI, agent orchestration and buyer confirmation flow.
3. Add result validation and use Langfuse to evaluate end-to-end conversations, including missing data and changed criteria.
4. Assess sources for current listings and decide how to measure freshness and coverage.

