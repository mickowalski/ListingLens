**Title**

ListingLens — an AI assistant that finds and compares apartment listings based on a buyer’s needs.

**Problem**

Apartment buyers can filter listings by budget, location, and size, but they still have to compare the results by hand. It is harder to answer questions like “Would a higher budget get me a larger apartment near a school?” or “Which of these apartments best fits my priorities, and what would I give up?” ListingLens helps buyers explore those trade-offs and see the evidence behind each recommendation.

**Inputs and outputs**

- **Buyer input.** A request in natural language describing a budget, location, requirements, and preferences, followed by refinements during the conversation.
- **Prototype data.** The *Apartment Prices in Poland* dataset from Kaggle is the sole source of listings for the MVP. The application imports the fixed monthly sales CSVs from August 2023 to June 2024 once per PostgreSQL database. The catalogue covers about 196,000 observations across 15 cities, and the first search demo focuses on Warsaw. The files include asking price, floor area, room count, floor, selected amenities, and distances to points of interest.
- **Output.** A shortlist with a side-by-side comparison, reasons for including each apartment, and any missing information that affects the decision. Results show the observation month and identify the listings as historical.

**Proposed solution**

AI agents translate the buyer’s request into structured criteria, analyse matching listings and explain the results. They use tools to search the catalogue, compare candidates, and test alternatives such as raising the budget or making parking optional. ListingLens explains what each option offers, what the buyer would give up, and what remains uncertain.

**Components**

| Component | Responsibility |
|---|---|
| Data importer and catalogue | Load the Kaggle CSVs into a local database, retaining the observation month and preserving missing values. |
| Search and analysis tools | Filter listings, calculate comparison metrics, and rerun the analysis when the buyer changes a criterion. |
| Preferences agent | Clarify priorities and prepare criteria for the buyer to confirm. |
| Analysis agent | Select search and comparison tools and pass their results to the reporting agent. |
| Reporting agent | Explain the shortlist and trade-offs supported by the results. |
| Result validation | Check that reported prices, dates, and apartment features match the data returned by the tools. |
| Evaluation and monitoring | Use Langfuse experiments with labelled conversations and tool-call traces to check whether the agent applies criteria correctly and supports its claims with data. |

**MVP scope**

- **In scope.** One end-to-end demo using the local Kaggle dataset and an existing language model. The buyer describes what they want, receives an explained shortlist, and compares it with a second scenario. For example, the assistant can show what an extra PLN 50,000 changes while keeping the buyer’s other requirements fixed.
- **Out of scope.** Live ingestion, current availability checks, rental search, automated valuation, and training a custom model. Searching current listings remains the product direction. The choice of data and how to keep it current are still open.

**Open questions**

- What data will support current listings, and how should ListingLens measure freshness and coverage?
- How should the agent compare apartments when a feature that matters to the buyer is missing?
- What does the Kaggle listing ID represent, and when can it reliably link price observations across months?
- Would a separate verification agent catch meaningful errors beyond deterministic validation?
