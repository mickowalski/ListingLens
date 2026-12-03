# ListingLens

ListingLens is a starter repository for exploring historical apartment listings. It includes the [project proposal](docs/Proposal.md), design documents, and 19 CSV files of Polish apartment sales and rental listings in `data/archive/`.

The setup instructions and code examples below refer to the source application, NestScout.

NestScout is a command-line application for exploring historical apartment listings. Docker and the Docker Compose plugin are the only required application tools on the host.

## Setup with PostgreSQL in Compose

Copy `.env.example` to `.env`, set `DB_PASSWORD`, the model settings and `OPENAI_API_KEY`. The repository contains the fixed Kaggle sales CSVs in `data/archive/`. The directory is mounted read-only at `/app/data/archive`. The first launch imports the fixed sales snapshots into PostgreSQL in a single transaction. Subsequent launches reuse the stored catalogue.

```sh
cp .env.example .env
docker compose run --build --rm app
```

Run `docker compose run --build --rm app --init-catalogue` to initialize or reuse the catalogue without model credentials. To check the database connection independently of the model and CSVs, run `docker compose run --build --rm app --check-db`. Run `docker compose run --build --rm app --check-model` to check access to the configured OpenAI model. The latter requires network access and valid provider credentials. Only the OpenAI provider is currently implemented. PostgreSQL stores data in the named `postgres_data` volume. `docker compose down` stops and removes containers while preserving the volume. Changing the database credentials in `.env` does not update a previously initialized PostgreSQL volume.

## Existing PostgreSQL

Copy `.env.example` to `.env.local` and set `DB_HOST=host.docker.internal`, `DB_PORT`, `DB_NAME`, and `DB_USER` for the existing database. Set `DB_PASSWORD` if the server requires one, or leave it empty if the server already accepts the connection without a password. Set `DB_SSLMODE` when required. Configure PostgreSQL to listen on an address reachable from the container, allow the connection in `pg_hba.conf`, and grant the role access to the database and permission to create objects in the target schema. On Linux the Compose configuration maps `host.docker.internal` to the host gateway. Docker Desktop provides access to the host through the same hostname.

```sh
docker compose --env-file .env.local -f compose.local.yml run --build --rm app
```

Append `--check-db` to check the connection. The app-only configuration does not start PostgreSQL.

When running the CLI directly on the same host as an existing PostgreSQL server, set `DB_HOST` to `127.0.0.1` for a local TCP connection, or to the server's socket directory for a Unix socket connection. The server may apply different authentication rules to these two connection types.

## Local development

Python 3.11+ and uv are required to run the application directly on the host. Copy and complete `.env` as described above, then start PostgreSQL in Compose and install the locked dependencies.

```sh
docker compose up -d --wait db
uv sync --locked
DB_HOST=127.0.0.1 uv run --env-file .env nestscout --check-db
DB_HOST=127.0.0.1 NESTSCOUT_CSV_DIR=data/archive uv run --env-file .env nestscout --init-catalogue
DB_HOST=127.0.0.1 NESTSCOUT_CSV_DIR=data/archive uv run --env-file .env nestscout
```

PostgreSQL is exposed only on the host loopback interface. The default host port is 5432. If it is occupied, set `DB_HOST_PORT` in `.env`, restart the database service, and also set `DB_PORT` to that value for host CLI commands, for example `DB_HOST=127.0.0.1 DB_PORT=5433 uv run --env-file .env nestscout --check-db`. Compose uses port 5432 inside its network. The host can check model access with `uv run --env-file .env nestscout --check-model`.

## Historical catalogue

The importer reads exactly `apartments_pl_2023_08.csv` through `apartments_pl_2023_12.csv` and `apartments_pl_2024_01.csv` through `apartments_pl_2024_06.csv`. Rental files and additional files are ignored. The source is [Apartment Prices in Poland](https://www.kaggle.com/datasets/krzysztofjamroz/apartment-prices-in-poland), owned by Krzysztof Jamroz. Place the fixed sales files in `data/archive` if they are missing. The dataset is licensed under Apache License 2.0. A copy is provided in [data/DATASET-LICENSE-Apache-2.0.txt](data/DATASET-LICENSE-Apache-2.0.txt). The dataset owner is Krzysztof Jamroz. The user confirmed that the original package contains no NOTICE file. Retain applicable notices and identify modified files when redistributing the dataset.

Each filename supplies the observation month. The importer stores one row per month, city and source ID. Empty values become SQL `NULL`, and the amenity values `yes` and `no` become booleans. Invalid rows are rejected with counts and reasons, while duplicate identities within a month retain the first valid row. Counts are reported per city and month. The initial import and completion marker share one transaction and concurrent starts are serialized. A completed database does not need the CSVs for later launches.

Profiling of the supplied 11 files found 195,568 observations across 15 city labels, no repeated source IDs across cities, and no duplicate city/ID pairs within a month. Labels are preserved as supplied. Prices are asking prices in PLN, areas are in square metres, and distances are in kilometres, as confirmed by the user. The dataset describes `id` as the unique ID of an offer.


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

## Conversational CLI

A normal launch initializes or reuses the catalogue and starts an interactive session. Set `NESTSCOUT_MODEL_PROVIDER=openai`, `NESTSCOUT_MODEL` to an available model that supports structured responses and tool calls, and `OPENAI_API_KEY` in your environment file, along with the database settings.

Try this sequence in one session.

1. Enter `Search June 2024 in Warsaw and Kraków. My maximum price is PLN 480,000, I need at least 40 m², and I would prefer a balcony.`
2. Before confirming, enter `Change my maximum price to PLN 500,000.` Review the revised proposal.
3. Type `confirm` to run the historical search.
4. Enter `Raise the maximum price by PLN 50,000 and keep everything else the same.` Review the changes, then type `confirm` to compare with the original confirmed search.

Type `cancel` to discard the current draft or `quit` to exit. You can describe criteria and corrections in Polish, and `potwierdzam` also confirms. Each new comparison starts from the original baseline. The CLI shows counts and a short list of historical matches. The connection check requires no model credentials or CSV files.

## Deterministic search and scenarios

The `nestscout.search` module takes typed, confirmed criteria and queries an initialized PostgreSQL catalogue. It can run with only a database connection. For example, with an open psycopg `connection`, compare a PLN 500,000 budget with PLN 550,000 for apartments of at least 40 m².

```python
from dataclasses import replace
from datetime import date

from nestscout.search import Criterion, Operator, SearchCriteria, compare_scenario, search

budget = Criterion("price_pln", Operator.MAX, 500_000)
minimum_area = Criterion("square_meters", Operator.MIN, 40)
baseline = SearchCriteria(
    observation_month=date(2024, 6, 1),
    cities=("warszawa", "krakow"),
    hard_requirements=(budget, minimum_area),
    preferences=(Criterion("has_balcony", Operator.EQ, True),),
    limit=10,
)
result = search(connection, baseline)
comparison = compare_scenario(
    connection, baseline, hard_requirements=(replace(budget, value=550_000), minimum_area)
)
```

Use the first day of a month and the city labels in the catalogue table. Set `cities=None` to include all cities observed that month. The shortlist limit is 1–100. Numeric criteria use inclusive `MIN`, `MAX`, or `EQ`, with prices in PLN, areas in m², and distance fields in km. Text and amenity fields use `EQ` with a catalogue label or a boolean. Every hard requirement must match. A missing value fails that requirement.

Each satisfied preference adds one point. Equal scores sort by asking price ascending, with missing prices last, then by observation ID ascending. Each result includes catalogue fields, preference outcomes in input order (`True`, `False`, or `None` for unknown), and PLN per m² rounded to two decimals when an asking price and positive area are available.

Search reports the total number of matches before applying the shortlist limit. Scenario comparisons report the change in that total as well as additions, removals, and retained observation IDs with both ranks. Either result can be empty, and `unchanged` indicates that the total and the ordered shortlist with its evidence are identical. A recurring source listing ID in a different month represents a separate observation.

Run `uv run python -m unittest discover -s tests -v` to check the conversation with scripted model responses and no API key. Set `NESTSCOUT_TEST_DSN` to a separate empty PostgreSQL database to also exercise the importer, searches, and scenarios with synthetic fixtures. Integration tests roll back their changes.
