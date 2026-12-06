# ListingLens

ListingLens is a conversational CLI for historical apartment sales listings across 15 Polish cities. It imports the bundled sales data into PostgreSQL, turns buyer requests into criteria for confirmation, and shows a ranked shortlist and what-if comparisons. See the [architecture overview](docs/ARCHITECTURE.md) for how the workflow is implemented.

## Run with Docker Compose

Install Docker and the Docker Compose plugin, then configure the database and start the application.

```sh
cp .env.example .env
```

Set `DB_PASSWORD`, `LISTINGLENS_MODEL` and `OPENAI_API_KEY` in `.env`. Choose an OpenAI model available to your account that supports function calling. The example uses `LISTINGLENS_MODEL_PROVIDER=openai` and sets `DB_NAME` and `DB_USER` to `listinglens`. First launch may need network access to download container images and Python dependencies.

```sh
docker compose run --build --rm app
```

Compose starts PostgreSQL and waits for it to be ready. The first successful launch prints `Import complete` and the import counts before opening the CLI. Later launches print `Catalogue ready` and reuse the stored catalogue.

Run `docker compose run --build --rm app --init-catalogue` to initialize or reuse the catalogue without model credentials.

PostgreSQL stores its data in the named `postgres_data` volume. `docker compose down` stops and removes the containers while preserving the volume. The PostgreSQL image uses database credentials from `.env` when initializing a new volume. An existing database retains its current credentials when `.env` changes.

## Try the Warsaw demo

1. Enter `I'm looking for an apartment in Warsaw from the June 2024 snapshot for up to PLN 700,000. Parking is required and a balcony is preferred.` The draft shows the month, cities, requirements, preferences, sort order and result limit. Correct the draft if needed, then type `confirm` to search.
2. Try `Compare two scenarios. In the first, raise the budget by PLN 50,000. In the second, make parking optional.` Each variant is compared independently with the confirmed search and keeps its month, cities and result limit. The report shows the criteria edits, difference in match counts, and shortlist additions or removals. It also indicates when the same offers appear in a different order.
3. Try `Sort by largest floor area first, then by shortest distance to a school.` You can also include ordered sort keys in the initial request. The report shows the sort order and includes the relevant columns.

To update the confirmed search for the rest of the session, ask for a revision and confirm the new draft. Use `cancel` to discard a revision. Type `new scenario` or `reset` to clear the criteria, conversation history and report. On `exit`, the CLI repeats the active scenario's latest report if one is available.

The report uses Polish or English based on the conversation. You can also ask for either language explicitly. The table shows historical asking prices, area, rooms, and fields relevant to the criteria. A missing amenity value is labelled separately from an explicit `no`. The reporting agent selects highlights from computed results and detailed data for the first ten offers in each shortlist. The table and comparisons are available even if the explanation step fails.

## Use Ollama

Set `LISTINGLENS_MODEL_PROVIDER=ollama`, `LISTINGLENS_MODEL` to a pulled model that supports function calling, and `OLLAMA_BASE_URL` to the server's URL ending in `/v1`. The Compose default is `http://host.docker.internal:11434/v1` for Docker Desktop. Use a URL reachable from the container for other setups. For the host CLI, use `http://localhost:11434/v1` if the server runs locally. Set `OLLAMA_API_KEY` if your endpoint requires it.

## Run the CLI on the host

Install Python 3.13 or newer and uv. From the repository root, copy `.env.example` to `.env` and configure the database password and model as described above. If you want Compose to run PostgreSQL, publish its port on the loopback interface and wait for the service to be ready.

```sh
docker compose -f compose.yaml -f - up --wait db <<'YAML'
services:
  db:
    ports:
      - "127.0.0.1:5432:5432"
YAML
```

Start the CLI from the repository root. You can append `--init-catalogue` to initialize the database without model credentials.

```sh
DB_HOST=127.0.0.1 DB_PORT=5432 uv run --locked --env-file .env listinglens
```

For a PostgreSQL instance you manage, set `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` and `DB_PASSWORD` in `.env`, then run `uv run --locked --env-file .env listinglens`. Set `DB_SSLMODE` if the server requires a specific TLS mode. Use a role with `CONNECT` on the database and `USAGE` and `CREATE` on the schema where it will own the catalogue tables. The CSV directory defaults to `data/archive` and can be set with `LISTINGLENS_CSV_DIR`.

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

The prices are historical asking prices. When preferences are set, ListingLens first ranks offers by the number of preferences they satisfy, from most to fewest. It then applies the requested sort columns in order and adds ascending price if price is absent. City and source listing ID break any remaining ties. The result limit is applied after sorting. Missing values sort last for each column in either direction, fail hard requirements, and receive no preference credit.
