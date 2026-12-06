# ListingLens

ListingLens is a conversational CLI for a historical catalogue of apartment listings. It imports the bundled sales data into PostgreSQL and helps buyers turn their requests into search criteria they can review and confirm. The full search and comparison workflow is described in the [proposal](docs/Proposal.md) and [system design](docs/System%20Design.md).

## Run with Docker Compose

Install Docker and the Docker Compose plugin, then configure the database and start the application.

```sh
cp .env.example .env
```

Set `DB_PASSWORD`, `LISTINGLENS_MODEL` and `OPENAI_API_KEY` in `.env`. Choose an OpenAI model available to your account that supports function calling. The example uses `LISTINGLENS_MODEL_PROVIDER=openai` and sets `DB_NAME` and `DB_USER` to `listinglens`. First launch may need network access to download container images and Python dependencies.

```sh
docker compose run --build --rm app
```

Compose starts PostgreSQL and waits for it to be ready. On a fresh database, ListingLens initializes the catalogue and reports the import result before opening the CLI. Later launches reuse the stored catalogue.

Try `Szukam mieszkania w Warszawie z czerwca 2024 do 700 000 zł. Miejsce parkingowe jest obowiązkowe, a balkon mile widziany.` The preferences agent clarifies the request and shows the draft criteria. Describe a correction, or type `confirm` to save the criteria and search the historical catalogue.

Ask to sort by one or more catalogue or report columns, each in ascending or descending order. For example, add `Posortuj od największej powierzchni, a przy remisie od najmniejszej odległości od szkoły` to the initial request or ask after confirming to compare the new order with the confirmed search. The report shows the sort order and the values used to sort.

Then ask `Porównaj dwa warianty. W pierwszym zwiększ budżet o 50 000 zł, a w drugim potraktuj parking jako opcjonalny.` The analysis agent compares each variant with the confirmed search and shows the match counts and shortlist changes. Comparisons keep the confirmed month, cities and result limit. To update the confirmed criteria, ask for a revision and confirm the new draft. Use `anuluj` or `cancel` to discard a revision.

Type `nowy scenariusz`, `new scenario` or `reset` to clear the criteria, conversation history and report and begin an independent search in the same CLI session. Type `wyjdź` or `exit` to close the active scenario and end the conversation. The CLI displays the active scenario's latest report on exit if its criteria were confirmed.

The report follows requests written in Polish or English. It shows a table of historical offers with asking prices and fields such as parking and balcony. Comparison summaries identify changes to the shortlist by price, area and number of rooms. The agent uses detailed data from the first ten offers in each shortlist to highlight points such as a lower asking price paired with a smaller area. If the reporting model fails, the table and computed comparisons are still available.

For Ollama, set `LISTINGLENS_MODEL_PROVIDER=ollama`, `LISTINGLENS_MODEL` to a pulled model that supports function calling, and `OLLAMA_BASE_URL` to the server's URL ending in `/v1`. The Compose default is `http://host.docker.internal:11434/v1` for Docker Desktop. Use a URL reachable from the container for other setups. On a direct host run, export the same model variables in the shell and use `http://localhost:11434/v1` for an Ollama server on that host.

Run `docker compose run --build --rm app --init-catalogue` to initialize or reuse the catalogue without model credentials.

PostgreSQL stores its data in the named `postgres_data` volume. `docker compose down` stops and removes the containers while preserving the volume. The PostgreSQL image uses database credentials from `.env` when initializing a new volume. Changing those values later does not modify an existing database or its credentials.

## Run tests

Start Docker and run the test suite with uv.

```sh
uv run --locked python -m unittest discover -s tests -v
```

Testcontainers starts one temporary PostgreSQL 18 container for the integration tests. Each test uses a separate database schema. Set `TEST_DATABASE_URL` to use an existing test database with permission to create schemas. The suite uses synthetic data and runs without model credentials.

Run the agent tests on their own without Docker.

```sh
uv run --locked python -m unittest discover -s tests -p 'test_*_agent.py' -v
```

## Historical catalogue

The source is [Apartment Prices in Poland](https://www.kaggle.com/datasets/krzysztofjamroz/apartment-prices-in-poland), owned by Krzysztof Jamroz. The repository includes 11 monthly sales CSV files in `data/archive`, from `apartments_pl_2023_08.csv` through `apartments_pl_2024_06.csv`. Compose mounts this directory read-only at `/app/data/archive`. The importer also expects these filenames and does not import rental files. A copy of the Apache License 2.0 is included in [data/DATASET-LICENSE-Apache-2.0.txt](data/DATASET-LICENSE-Apache-2.0.txt). Retain applicable notices and identify modified files when redistributing the dataset.

The 11 files contain 195,568 observations across 15 city labels, including 59,246 for `warszawa`. A filename supplies the observation month. The importer keeps source IDs and city names, preserves missing values as SQL `NULL`, and converts amenity values `yes` and `no` to booleans. Each observation is identified by its month, city, and source listing ID. The same source ID can recur in different months.

Invalid rows are rejected with reasons, and duplicate month, city, and ID combinations retain the first valid row. Import statistics are reported by month and city. Initialization stops if a required sales file is missing, has an invalid header, or contains no valid observations. The importer runs [`schema.sql`](src/listinglens/catalogue/schema.sql) in the same transaction as the first import and its completion marker. A failure rolls back all three operations, and a later launch can retry initialization. Concurrent starts are serialized. Once initialization succeeds, the stored catalogue is reused on subsequent starts.

Source row counts across all 11 snapshots by city label

| City | Rows |
|---|---:|
| bialystok | 2,464 |
| bydgoszcz | 9,547 |
| czestochowa | 2,657 |
| gdansk | 19,210 |
| gdynia | 8,164 |
| katowice | 5,284 |
| krakow | 29,026 |
| lodz | 15,300 |
| lublin | 5,704 |
| poznan | 7,705 |
| radom | 2,929 |
| rzeszow | 1,801 |
| szczecin | 6,331 |
| warszawa | 59,246 |
| wroclaw | 20,200 |

The source ID identifies an offer and can recur across months. An offer ID does not by itself identify a property independently of the offer. The most frequently missing fields are condition (146,307), building material (77,382), property type (42,261), floor (34,594), and build year (32,216). Elevator is missing in 9,702 rows. Each amenity column contains only `yes`, `no`, or an empty value.

The prices are historical asking prices. When preferences are set, ListingLens first ranks offers by the number of preferences they satisfy, from most to fewest. It then applies the requested sort columns in order. Any remaining ties are resolved by ascending price, city, and source listing ID, with the result limit applied after sorting. Missing values sort last for each column in either direction. Unknown fields cannot satisfy a hard requirement and receive no ranking credit. The proposal, analysis and reporting agents use Pydantic AI. Langfuse evaluation is planned for a later stage.
