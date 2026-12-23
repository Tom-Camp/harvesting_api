# 🍅 harvesting.food 🥒 🫐 🥦

An AI-powered garden management API. Users build a personal garden by adding plants, and Google Gemini provides tailored
advice on planting, care, and harvesting based on the user's location.

## Tech Stack

- **Python 3.14** — managed with [uv](https://docs.astral.sh/uv/)
- **FastAPI** — async web framework
- **SQLModel** — ORM (SQLAlchemy + Pydantic)
- **PostgreSQL** — database
- **Alembic** — migrations
- **Pydantic AI + Anthropic Claude** — AI tips
- **structlog** — structured logging

## Getting Started

### Prerequisites

- Docker (for Postgres)
- Python 3.14
- uv

### 1. Clone and install

```shell
git clone <repo>
cd harvest.food
uv sync
```

### 2. Configure environment

Copy the example and fill in your values:

```shell
cp .env.example .env
```

For local development, uncomment the ENVIRONMENT variable in your .env, so that you can generate
seed data. (See _6. (Optional) Seed sample data below_)

### 3. Start Postgres

```shell
docker compose up -d
```

### 4. Run migrations

```shell
uv run alembic upgrade head
```

### 5. Start the server

```shell
uv run uvicorn app.main:app --reload
```

API docs are available at [http://localhost:8000/docs](http://localhost:8000/docs) when `DOCS_ENABLED=true` is set, as it
is in `.env.example`. The setting defaults to `false`, so production doesn't serve `/docs`, `/redoc` or `/openapi.json`.

### 6. (Optional) Seed sample data

Fill the local database with sample users, gardens (one shared between two users), plants, notes, harvests,
canned care info, and pending site and garden invitations, so you don't have to register and approve users by hand:

```shell
docker compose up -d db
uv run alembic upgrade head
uv run python -m scripts.seed_dev_data
```

- To protect production, the script runs only when all three of these settings, read from `.env` or the
  environment, point to a local dev database:
  - `ENVIRONMENT=development` (the setting defaults to `production`)
  - `POSTGRES_HOST` is local (`localhost`, `127.0.0.1`, `::1` or `db`)
  - `POSTGRES_DB` ends in `_dev`, such as the `harvest_food_dev` in `.env.example`

  If your existing local database has another name, create a `_dev` database (or remove the `postgres_data`
  volume so `docker compose` creates a new one), then run the migrations against it.
- You can run it again safely. Records that already exist are skipped, seed accounts get their dev password,
  role and status back, and expired or used seed invitations are reopened. Add `--reset` to delete the seed
  users and everything they own first. Other data is not touched.
- If an account outside the seed data already uses a seed username (`admin`, `alice`, `bob`, `carol` or
  `pending`), the script stops and names that account.
- Every seed account uses the same dev-only password, which the script prints at the end of the run, along
  with the logins (`admin@example.com`, `alice@example.com`, `bob@example.com`, `carol@example.com`, and
  `pending@example.com`, which is still waiting for approval).
- The script makes no Anthropic API calls and is not included in the production Docker image.

---

## User Workflows

### 1. Create an account

```
POST /api/v1/users
```

---

### 2. Complete your profile

New accounts have `profile_complete: false`. Garden and plant endpoints return `403` until location is set.

```
PATCH /api/v1/users/me
```

```json
{ "location": "Austin, TX" }
```

Location can be as specific or general as the user prefers — city, ZIP code, region, etc. It is used to personalize AI
tips.

---

### 3. View your profile

```
GET /api/v1/users/me
```

```json
{
  "id": 1,
  "email": "user@example.com",
  "first_name": "Jane",
  "last_name": "Smith",
  "picture": "https://...",
  "location": "Austin, TX",
  "created_at": "2026-04-04T12:00:00Z"
}
```

---

### 4. Create your garden

Each user has one garden.

```
POST /api/v1/garden
```

```json
{ "name": "Backyard Garden" }
```

```
GET  /api/v1/garden
PATCH /api/v1/garden   { "name": "Front Yard" }
```

---

### 5. Manage plants

Plants are the core of the garden. Add plants to your garden and get AI advice on how to grow them. Plants
are categorized by type, which gives a general idea of their growth habits and care needs. The `plant_type` and
`species` fields are required, while `variety` is optional but help provide more specific advice.

#### Plant categories

| Category type | Main examples              | Typical lifespan            |
|---------------|----------------------------|-----------------------------|
| Herb          | Basil, thyme, mint         | Annual or perennial         |
| Vegetable     | Tomato, lettuce, carrot    | Mostly annuals              |
| Fruit         | Strawberry, apple, grape   | Mostly perennials/trees     |
| Flower        | Rose, tulip, zinnia        | Annuals or perennials       |
| Shrub         | Blueberry, hydrangea	Woody | perennial                   |
| Tree          | Apple, maple               | Long‑lived woody perennial  |
| Vine/climber  | Pole bean, cucumber, grape | Annuals or perennials       |

#### Add a plant

```
POST /api/v1/garden/plants
```

```json
{
  "plant_type": "vegetable",
  "species": "tomato",
  "variety": "roma",
  "notes": "Started from seed",
  "planted_date": "2026-04-01T00:00:00Z"
}
```

#### Add a note to a plant

```
POST /api/v1/garden/plants/{plant_id}/notes
```

```json
{ "content": "First true leaves appeared!" }
```

#### View, update, delete plants

```
GET    /api/v1/garden/plants
GET    /api/v1/garden/plants/{plant_id}
PATCH  /api/v1/garden/plants/{plant_id}
DELETE /api/v1/garden/plants/{plant_id}
```

---

### 6. Get AI care information

Request gardening advice for any plant in your garden. The `mode` query parameter selects the type of advice.

```
POST /api/v1/garden/plants/{plant_id}/care
```

The request body includes planting, care, harvesting information and any additional context needed for to raise the
plants.


Response:

```json
{
  "planting": "Plant in early spring after the last frost. Space plants 24-36 inches apart in full sun.",
  "care": "Water deeply once a week, more often in hot weather. Fertilize every 4-6 weeks with a balanced fertilizer. Watch for pests like aphids and tomato hornworms.",
  "harvesting": "Harvest when fruits are fully red and slightly soft to the touch, usually 60-85 days after planting.",
  "latin_name": "Solanum lycopersicum var. roma",
  "summary": "Roma tomatoes thrive in Austin's long growing season. Plant after mid-March and expect fruit by June."
}
```

---

## Rate limits

Requests over a limit get `429 Too Many Requests` with a `Retry-After` header (seconds). The limits are defined in
`app/rate_limit.py`.

| Endpoint                                      | Limit                                        |
|-----------------------------------------------|----------------------------------------------|
| `POST /auth/login`                            | 30/minute per IP, plus the account backoff   |
| `POST /auth/register`, `/auth/reset-password` | 20/hour per IP                               |
| `POST /auth/forgot-password`                  | 20/hour per IP and 5/hour per email          |
| `POST /gardens/{slug}/plants/{id}/care`       | 20/hour per user                             |
| `POST /gardens/{slug}/plants`                 | 60/hour per user                             |
| `POST /feedback`                              | 10/hour per user                             |
| `POST /gardens/{slug}/members/invite`         | 20/hour per user                             |
| `POST /admin/invitations`                     | 50/hour per user                             |

**Account backoff:** the fifth failed login in a row locks that email for 1 minute, and each further failure doubles
the lock, up to 15 minutes. A successful login or password reset clears it.

**Client IP:** uvicorn takes it from `X-Forwarded-For`, but only on connections from the addresses in the
`FORWARDED_ALLOW_IPS` environment variable (default `127.0.0.1`). The reverse proxy must set that header. Anything
else that calls the API for its users, such as the server-rendered UI, must forward their IP and be listed there too;
otherwise all its users share one per-IP limit.

Counts are kept in memory, so they reset on restart and assume a single uvicorn worker. Set
`RATE_LIMIT_ENABLED=false` for end-to-end tests that log in many times from one IP.

## Development

### Code quality

Git hooks run automatically on `git commit`, using [prek](https://prek.j178.dev) (a faster, drop-in
replacement for pre-commit). prek is a dev dependency pinned in `uv.lock` and reads `.pre-commit-config.yaml`.
Install the hooks once (this sets up both the `pre-commit` and the commitizen `commit-msg` hooks):

```shell
uv run prek install
```

If you previously installed hooks with pre-commit, replace them with `uv run prek install --overwrite`.

Run manually against all files (the pre-commit-hooks checks, ruff, ruff-format and mypy):

```shell
uv run prek run --all-files
```

Ruff's `S` (flake8-bandit) rules cover Bandit's checks locally; Bandit itself still runs in CI via the
Argus security scan workflow.

### Tests

```shell
uv run pytest
```

### Commits

This project uses [Conventional Commits](https://www.conventionalcommits.org/). Use `cz commit` for an interactive
prompt:

```shell
uv run cz commit
```

### Migrations

```shell
# Generate a new migration after model changes
uv run alembic revision --autogenerate -m "description"

# Apply migrations
uv run alembic upgrade head

# Rollback one revision
uv run alembic downgrade -1
```

## License

[AGPL](LICENSE) © Tom Camp
