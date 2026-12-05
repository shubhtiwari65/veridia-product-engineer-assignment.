# Veridia manufacturer matcher

Takes a buyer's requirement and points them to suitable manufacturers from
`data/manufacturers.csv`, with the reasons for every result.

**Python 3.10+ and nothing else.** There are no packages to install, so it runs
the same on any machine.

The design is explained in **[NOTE.md](NOTE.md)**.

![The web app showing Buyer A's results](docs/screenshot.png)

## Get a result in one minute

```bash
python -m matcher.cli serve          # then open http://127.0.0.1:8000
```

1. Type what you need in plain words, e.g. *"About 1,000 aluminium CNC parts with
   ISO 9001, within six weeks"*, and press **Fill the form from this text**. You
   can also fill the form yourself.
2. Check the form, then press **Find suppliers**.
3. Each supplier shows what it meets (✓), any warnings (!) and **Why this score?**.
   Under the matches, **Near misses** shows suppliers that fail just one
   requirement.
4. **Hold capacity** reserves a supplier's capacity for 48 hours so another buyer
   can't take it at the same time.
5. Change any field and press **Update request**. This saves a new version, and
   the old version can still be replayed.

From the terminal:

```bash
# one search
python -m matcher.cli match --material aluminium --process "CNC machining" \
    --quantity 1000 --cert "ISO 9001" --within-weeks 6 --as-of 2026-12-05

# free text
python -m matcher.cli parse "1.5k stainless sheet-metal parts, ISO9001, 6 wks" --run

# the two-buyer scenario from the brief
python -m matcher.cli scenario

# allocate suppliers across competing buyers from a JSON file (or '-' for stdin)
python -m matcher.cli allocate --buyers-file buyers.json --json

# every data problem found and what was done about it
python -m matcher.cli data-report        # writes reports/data_issues.csv

# tests
python -m unittest discover -s tests -t .        # or: pytest
```

`reports/` holds the output of these commands, so you can read the results
without running anything.

## Request fields

| field | required | meaning |
|---|---|---|
| `material` | yes | `aluminium`, `stainless steel`, … Common spellings work (`aluminum`, `SS304`). `steel` is refused as ambiguous. |
| `process` | yes | `CNC milling`, `sheet metal`, … `CNC machining` / `machined to order` means milling **or** turning. |
| `quantity` | yes | Units per order. Must fall inside the supplier's min–max order range. |
| `certifications` | no | e.g. `["ISO 9001"]`. Each one must still be **valid on the day the parts are ready**. |
| `within_weeks` / `needed_by` | no | Deadline, in weeks from `as_of` or as a date. Give one or the other. |
| `transit_weeks` | no, default 0 | Shipping time to allow. 0 means the deadline is the ready-to-ship date. |
| `as_of` | no, default today | The date the answer is computed for. It is stored with the request, so replaying it gives the same answer. |
| `min_export_years`, `destination`, `limit` | no | Optional filter, label, and number of results shown (default 10). |

## HTTP API

| method | path | what it does |
|---|---|---|
| POST | `/api/match` | One-off search; nothing is stored. |
| GET | `/api/requests` | List all open requests (latest revision each). |
| POST | `/api/requests` | Create a request (version 1) and return its matches. |
| PUT | `/api/requests/{id}` | Change a request: saves a new version and releases the old version's holds. |
| GET | `/api/requests/{id}?revision=n` | Replay any version. |
| POST | `/api/requests/{id}/holds` | `{"supplier_uid": "VM1006"}`. Returns 409 if another buyer already holds the capacity. |
| DELETE | `/api/holds/{hold_id}` | Release a hold (404 if unknown). |
| POST | `/api/allocate` | `{"buyers": [{"label", "requirement"}, …]}`: who should get which supplier when buyers compete. |
| POST | `/api/parse` | `{"text": …}`: free text to a draft requirement. |
| GET | `/api/data-issues` | The cleaning log. |
| GET | `/api/health` | Service health check, dataset version, and supplier count. |

Invalid input returns 400 with every problem listed, field by field.

## Optional: AI parsing

The free-text parser uses rules by default. To use a model instead:

```bash
cp .env.example .env      # add your key; .env is git-ignored
export $(cat .env | xargs) && python -m matcher.cli serve
```

The model only proposes a draft. That draft goes through the same validator as
the form, and the user confirms it before any search runs. If the model call
fails, the tool falls back to the rule-based parser.

## Layout

```
matcher/
  vocab.py        buyer wording -> dataset vocabulary
  data.py         load + clean the CSV, record every issue
  requirement.py  validate and normalise a request
  engine.py       hard checks, score, explanations (pure, deterministic)
  store.py        SQLite: request versions and capacity holds
  allocate.py     several buyers competing for the same suppliers
  parse.py        free text -> draft (rules, optional LLM)
  service.py      glue used by the CLI and the API
  server.py, static/index.html, cli.py
tests/            70 tests: data rules, validation, matching, timing, concurrency, API, CLI
reports/          generated outputs (data issues, example results, scenario)
```
