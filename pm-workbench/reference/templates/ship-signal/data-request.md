# Data request — {{release_id}}

## Fulfillment protocol

1. Agent emits this file with `status: open` — **does not** query warehouses or invent CSVs.
2. If the workspace has a data-pull skill, `/report ship-signal` hands each request to it (plan, test, run, every approval gate kept; files under `state/data-queries/DQ-###`), copies the accepted run to `data/dr-n.csv`, and sets the request `fulfilled` with the DQ id.
3. Without one, a human (or approved tool) drops exports under `outputs/releases/{{release_id}}/data/` and sets each request below to `status: fulfilled`, naming the file.
4. `/report ship-signal` resumes measuring-impact / readout only after fulfillment.

## Requests

### dr-1

- **status:** open
- **Blocks proposal:**
- **Need:** (metric, window, grain, filters)
- **Drop file as:** `data/dr-1.csv` (or note format)
- **fulfilled_file:**
- **DQ id:** (when the data-pull skill ran it)
