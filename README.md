# Varnholt demo: one fix, two plants

A clickable demo, built with Claude Code, for a manufacturing AI proposal. **Varnholt, its plants, people, jobs and figures are all invented.** Nothing here comes from a real company.

## What it is

A technician finishes a repair and talks it through. An AI model (Anthropic's Claude, through its API, the application programming interface) asks one follow-up question, then drafts a short fix note: the symptom, what to check first, and the fix. Strict checks in `live/serve.py` throw out any answer that adds a part, number or claim the technician didn't say. The fix then reaches a second plant.

What visitors type is sent to Anthropic. Please don't type anything personal.

## What to try

1. Press **Next** to go from Monday to Friday.
2. At the technician's phone, edit a line of what they say, then press **Done talking**.

## If the AI doesn't answer

A daily or total limit has been reached, or the AI is down. The page then shows the prepared fix and says so. Nothing is broken.

## What's here

| File | What it does |
|---|---|
| `prototype-live.html` | The page, already built, with its data inside it |
| `1-into-the-phone.mp4`, `2-germany-to-poland.mp4`, `3-the-repair.mp4` | The three short films the page plays |
| `flow.json` | The words, scenes, settings and figures; the server reads it |
| `live/serve.py` | The web server, the one model call, and the checks on what comes in and what comes out |
| `live/prompt.txt`, `live/card-prompt.txt` | The two instructions the model gets (the second is for the fix note) |
| `live/public.py`, `live/config.public.json` | The hosted copy's settings and limits |
| `requirements.txt`, `render.yaml` | What the host installs and how it runs it |
| `README.md` | This file |

## How spending is limited

Every call writes a "reserve" line to a log on the host's disk before it starts, priced at deliberately high assumed rates, and a "done" line after. A call that would pass a limit isn't made; the visitor sees the prepared answer.

- **GBP 8 in all** (`cap_gbp`), counted at the high assumed prices.
- **150 AI calls a day**, for everyone together (`day_calls`).
- **30 AI calls a day for each visitor** (`visitor_calls`), told apart by internet address.
- **32 connections at once** (`max_connections`); the rest are told it is busy.
- **An off switch:** the AI answers only while the setting `LIVE` is `on`. Anything else turns it off.
- **No key, no AI:** without `ANTHROPIC_API_KEY` the page works with the prepared answers only.
- **A missing or damaged log stops all calls,** because what was spent before is then unknown.
- **An emptied log restarts the count.** That is why the Anthropic workspace also has its own monthly limit, which is the real backstop, since the count above uses assumed prices.

The log keeps no typed words and no addresses: only a time, a visitor mark scrambled with a secret and the day (so it changes daily), tokens, cost and the result.

## Running it

Python 3.9. Run `pip install -r requirements.txt`, set `SITE_NAME`, `DATA_DIR` (an existing folder), `PORT`, `LIVE=on` and `ANTHROPIC_API_KEY`, then run `python -B live/public.py`. On Render, `render.yaml` sets this up, and the key goes only into Render's secret store.
