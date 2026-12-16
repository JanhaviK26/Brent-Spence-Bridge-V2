# Brent Spence Bridge Monitoring

A website for bridge strain and temperature data, with two internal tools: anomaly detection with autoencoders, and **Bridgebot**, a chatbot that answers from the thesis and the saved results.

## Pages

| Who sees them | Pages |
|---|---|
| Everyone | Home, About, Resources, Monitor, Contact Us |
| Only when the server runs with `INTERNAL_PAGES=1` | Data Analysis, Bridgebot |

The server decides, not the browser: without that setting it also answers "not found" for the internal pages' data. `start_local.sh` turns it on. Docker leaves it off, so the public site never shows or serves them.

## Data (not in this repository)

Copy these in after cloning:

| Files | Used by |
|---|---|
| `data/CR1000XESeries_*.csv` (six files), `data/endpier1/`, `data/endpier4/` | Monitor, Data Analysis, Bridgebot |
| `results/model_comparison_windows.csv`, `results/construction_log.csv` | Bridgebot |
| The thesis PDF, anywhere | Building Bridgebot's index |

Monitor's files are listed in `backend/etl/pier_data_paths.py` and Data Analysis's in `backend/etl/data_paths.py`. There is no database.

End Pier 1 shows U.S. Grant Bridge readings and End Pier 4 shows Ironton-Russell Bridge (B27) readings. The pages say so.

## Set up

Needs Node 20+, Python 3.9+ for the website and Python 3.11+ for Bridgebot.

```bash
npm ci
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
```

For Bridgebot, install [Ollama](https://ollama.com), then:

```bash
ollama pull llama3.2:3b && ollama pull qwen2.5:7b && ollama pull nomic-embed-text
cd thesis_rag
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
THESIS_PDF=/path/to/thesis.pdf .venv/bin/python ingest.py
.venv/bin/python -c "from search import search; search('strain gauge')"
```

The last line downloads the small reranking model once. After that Bridgebot works offline.

## Run

```bash
./start_local.sh
```

Opens the site on http://localhost:3000, with Flask on port 5001 and Bridgebot on 8770. Ctrl+C stops all of it. To see what the public sees, run `INTERNAL_PAGES=0 ./start_local.sh`.

## API

nginx and the development server put these under `/api/`:

| Route | Purpose |
|---|---|
| `GET /health` | Health check for Docker |
| `GET /site-config` | Whether to show the internal pages |
| `GET /plot-data` | Readings for one Monitor location |
| `GET /export-filtered-data` | Monitor readings as CSV |
| `GET /analysis-files` (internal) | Datasets for Data Analysis |
| `GET /dataaaa-analysis` (internal) | Trains and scores a model on one dataset, one job at a time |
| `POST /chatbot/ask` (internal) | Sends a question to Bridgebot |

## How Bridgebot works

1. `llama3.2:3b` fills in a fixed plan: which lookups, sensor and dates.
2. Code runs the lookups and writes every sentence about sensors, dates, risk and construction.
3. `qwen2.5:7b` writes an answer only when thesis passages are involved.

Change the models with `AGENT_MODEL` (planning) and `WRITER_MODEL` (writing). Each question is logged with its time, tokens, lookups and errors in `thesis_rag/agent/run_log.jsonl`.

### Why this design

| Design | Original 25 questions | Right tools, 70 questions | 24 new questions (marked by hand) | Typical / slow answer |
|---|---|---|---|---|
| Tool loop, 3B | 16 | 58 | 15 | 5.0 s / 11 s |
| Tool loop, 7B | 20 | 59 | 20 | 15.8 s / 58 s |
| **Plan with 3B, write with 7B** | **25** | **69** | **22** | **1.8 s / 21 s** |
| Plan with 3B, write with 3B | not run | same planner | 24 | 2.3 s / 16 s |

Times are the median and 95th percentile on the 24 new questions. The design was tuned on the first two sets, so the 24 new questions are the fair comparison. They are few: the 7B and 3B writers are too close to separate. The 7B was chosen on eight development thesis questions (8 right, 3B 5 right) before the new questions were scored. The evaluation scripts are not in this repository.

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest tests
```

The tests use made-up readings, so they need no data files, and a fake model, so they need no Ollama. They cover every API route, training of both autoencoders, and Bridgebot's lookups and wording. They do not cover the React pages, the thesis search, or how well the language models answer.

On every push and pull request, GitHub Actions (`.github/workflows/ci.yml`) runs these tests, builds the site, builds and starts the Docker stack, and checks that the public site answers and the internal pages stay hidden. It does not deploy.

## Deploy

`./restart_services.sh` builds the site and starts Flask and nginx in Docker. nginx serves it on `127.0.0.1:3001`, and Apache sends the public site there.

## Layout

| Path | Contents |
|---|---|
| `src/` | React pages |
| `backend/app.py` | The API |
| `backend/model/` | Feedforward and LSTM autoencoders |
| `backend/etl/` | Finding the CSVs and naming their columns |
| `thesis_rag/` | Bridgebot: `bridgebot_server.py` (service), `agent/` (planning, lookups, wording), `search.py`, `ingest.py` |
| `tests/` | Automated tests |
| `docker-compose.yml`, `Dockerfile.backend`, `nginx.conf` | Deployment |
