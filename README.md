# Pinecrest Outdoor: browse abandonment emails with automatic QA

Reads `products.csv`, writes 3 emails per product (3 subject lines, preview text, body), then checks
every email for wrong links, wrong prices, and claims the product data does not support.

## Files (only 5)
| File | What it is |
|---|---|
| `email_flow.py` | **All the logic.** Split into 7 numbered sections, each with a banner comment |
| `report_template.html` | The look of the report (HTML, CSS and JS in one file) |
| `app.py` | Optional web page (upload a CSV, click Run) |
| `products.csv` | Your input |
| `requirements.txt` | Just Flask |

## Run it
```
pip install -r requirements.txt
python email_flow.py                          # writes output/report.html, open it in a browser
python email_flow.py --demo --output output_demo   # plants mistakes to show the QA catching them
python app.py                                 # web page at http://127.0.0.1:5000
```
Needs Python 3.9 or newer.

## Turn on the AI writer (free with Groq)
1. Copy `.env_example` to `.env`: `copy .env_example .env` (Windows) or `cp .env_example .env` (Mac/Linux).
2. Paste your Groq key into the `GROQ_API_KEY=` line in `.env`.
3. Run `python email_flow.py` again.

The key is read from `.env` on startup. For quick tests without creating a file, you can also set `GROQ_API_KEY` as a system environment variable – it will take priority over the `.env` file. Never share your key or put it in a screen recording.

With a key, an AI model writes the emails and a second AI pass reviews each one.
Without a key the templates are used, so it always runs. `ANTHROPIC_API_KEY` also works.

## How `email_flow.py` is organised
1. **SETTINGS**: the only part you normally edit
2. **LOAD PRODUCTS**: read the CSV
3. **AI HELPER**: talks to Groq / Anthropic
4. **WRITE EMAILS**: templates and the AI writer
5. **QA CHECKS**: one small function per check
6. **REPORT**: saves JSON, CSV, HTML
7. **RUN IT**: runs the steps, plus the command line

## Common changes
| I want to... | Go to |
|---|---|
| Ban or flag another word | `BANNED_PHRASES` or `REVIEW_PHRASES` in section 1 |
| Change length limits | `MAX_SUBJECT_LENGTH`, `MAX_PREVIEW_LENGTH` in section 1 |
| Change the AI model | `GROQ_MODEL` in section 1 (or `--model NAME`) |
| Change how the AI writes | `WRITING_RULES` in section 1 |
| Change email timings | `EMAIL_FLOW` in section 1 |
| Change the template wording | `template_emails()` in section 4 |
| Add a QA check | Copy `check_link()` in section 5, then add it to the list in `run_qa()` |
| Change report colours | Top of `report_template.html` (`:root` variables) |

## Options
```
--input new.csv      use another product list
--sku PC-102         one product only
--no-ai              never call an AI
--check-only output/emails.json   QA emails written somewhere else
--strict             exit with an error if any email fails (good for automation)
```
CSV columns must be exactly: `SKU, Name, Price (USD), Description, URL`.

## What the QA checks
1. **Product link**: present in the body, correct, no other links or placeholders
2. **Price**: every dollar amount equals the price in the CSV
3. **Numbers and specs**: every number appears in the product name or description
4. **Claim words**: shipping, discounts, guarantees, reviews, urgency, waterproof and so on
5. **AI claim review**: a second AI pass for other unsupported claims (needs a key)
6. **Format**: 3 different subjects, subject, preview and body length

Verdicts: **Fail** (fix it), **Needs review** (a person should read it), **Pass**.

## Known limits
Claim and number checks match words and numbers. A made-up claim in new wording can slip past them,
which is why the AI review exists and why a person reads anything marked Needs review.
