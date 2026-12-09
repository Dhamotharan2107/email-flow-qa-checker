#!/usr/bin/env python3
"""
email_flow.py - Pinecrest Outdoor browse abandonment emails + automatic QA.

Reads products.csv, writes 3 emails per product with subjects/preview/body,
checks every email for links, prices, numbers and claims, then saves a report
you can open in your browser.
"""

from pathlib import Path
import argparse
import csv
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup
from dotenv import load_dotenv
load_dotenv()


HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# .env file support (standard library only)
# ---------------------------------------------------------------------------
def load_env_file():
    """Load KEY=value from .env file next to this script, without external dependencies.

    - Blank lines and lines starting with # are ignored.
    - Lines starting with "export " have that prefix stripped.
    - Quotes around the value are stripped.
    - A value already set in the real environment WINS over .env.
    - An empty value does NOT override an existing environment variable.
    """
    env_path = HERE / ".env"
    if not env_path.exists():
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:]
            if "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                # Only set if not already set in environment and not empty
                if key in os.environ:
                    continue  # real environment wins
                if value == "":
                    continue  # empty value does not override
                os.environ[key] = value


load_env_file()


# ==========================================================================
# 1. SETTINGS
# Edit this section to change how everything behaves. Nothing below needs to change for that.
# ==========================================================================

# ---------------------------------------------------------------------------
# Brand
# ---------------------------------------------------------------------------
BRAND_NAME = "Pinecrest Outdoor"
SIGN_OFF = "The Pinecrest Outdoor team"

# ---------------------------------------------------------------------------
# AI models (used only when an API key is set)
# ---------------------------------------------------------------------------

GROQ_MODEL = os.environ.get("GROQ_MODEL") or "openai/gpt-oss-120b"
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-5-5"

# ---------------------------------------------------------------------------
# The 3 emails in the flow. Add, remove or reword them here.
# (The code expects exactly 3 emails. If you change the count, also update
#  the JSON shape in write_emails.py.)
# ---------------------------------------------------------------------------
EMAIL_FLOW = [
    {"number": 1, "send_after": "1-2 hours after the visit",
     "goal": "A gentle reminder of the product they looked at."},
    {"number": 2, "send_after": "24 hours after the visit",
     "goal": "Help them decide, using only the listed specs."},
    {"number": 3, "send_after": "3 days after the visit",
     "goal": "A low-pressure last note. No fake urgency."},
]

# ---------------------------------------------------------------------------
# Rules the AI writer must follow. Edit, add or delete lines freely.
# {price}, {max_subject}, {max_preview} and {sign_off} are filled in automatically.
# ---------------------------------------------------------------------------
WRITING_RULES = [
    "Use ONLY facts from the product data. Do not add specs, materials, benefits or uses that are not listed.",
    "Do not call the product waterproof, durable, lightweight, warm, premium and so on unless the description says so.",
    "If you mention a price, write exactly {price}. Never write any other dollar amount.",
    "Do not mention discounts, sales, coupons, shipping, returns, warranties, reviews, ratings, awards, stock levels or deadlines.",
    "Do not use words like best or #1.",
    "Put the product URL in the body exactly once, on its own line, as plain text. No markdown, no HTML, no placeholders.",
    "Each email needs 3 different subject lines of {max_subject} characters or fewer, one preview text of "
    "{max_preview} characters or fewer, and a plain-text body of 50 to 120 words signed '{sign_off}'.",
    "Friendly, plain, honest tone. No hype.",
]

# ---------------------------------------------------------------------------
# Format limits used by the QA "Format" check
# ---------------------------------------------------------------------------
MAX_SUBJECT_LENGTH = 60
MAX_PREVIEW_LENGTH = 90
MIN_BODY_WORDS = 30
MAX_BODY_WORDS = 200

# ---------------------------------------------------------------------------
# QA word lists
#
# BANNED_PHRASES  -> the email FAILS if it uses one of these and the product
#                    description does not use it too.
# REVIEW_PHRASES  -> the email is marked "Needs review" (a person should look).
#
# Just add a word or phrase to a list. Plurals (review/reviews) are matched
# automatically. Percentages like "20%" are always treated as discounts.
# ---------------------------------------------------------------------------
BANNED_PHRASES = {
    "Shipping or returns offer": [
        "free shipping", "free delivery", "free returns", "fast shipping", "express shipping",
        "ships free", "money back", "money-back", "shipping",
    ],
    "Discount or promotion": [
        "discount", "coupon", "promo code", "promo", "on sale", "sale price", "sale", "clearance", "deal",
    ],
    "Guarantee or warranty": ["guarantee", "warranty", "lifetime"],
    "Reviews, ratings or awards": [
        "top-rated", "top rated", "best-selling", "best selling", "bestselling", "award-winning",
        "award", "customer favorite", "review", "reviewer", "rating", "rated", "star",
    ],
    "Stock or urgency": [
        "in stock", "out of stock", "selling fast", "almost gone", "limited stock", "limited time",
        "limited supply", "last chance", "hurry", "while supplies last", "ends today", "ends soon",
        "don't miss", "act now", "today only", "this week only",
        "few left", "don't wait", "selling out", "won't last", "while they last",
    ],
    "Weather or durability claim": [
        "waterproof", "water-resistant", "water resistant", "weatherproof", "windproof", "storm-proof",
        "4-season", "four-season", "all-season", "durable", "indestructible", "rugged", "bombproof",
        "tear-resistant", "insulated", "breathable",
    ],
}

REVIEW_PHRASES = [
    "best", "#1", "number one", "ultimate", "perfect", "unbeatable", "premium", "high-quality",
    "high quality", "lightweight", "ultralight", "ultra-light", "compact", "effortless", "amazing",
    "incredible", "powerful", "reliable", "warm", "comfortable", "popular", "favorite", "must-have",
    "game-changer",
]


# ==========================================================================
# 2. LOAD PRODUCTS
# Reads the CSV. Each product becomes a simple dictionary. Bad rows are skipped with a warning.
# ==========================================================================

REQUIRED_COLUMNS = ["SKU", "Name", "Price (USD)", "Description", "URL"]


def load_products(csv_path):
    """Return (products, warnings). Raises ValueError if the columns are wrong."""
    products, warnings = [], []

    with open(csv_path, newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)

        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"The CSV is missing column(s): {', '.join(missing)}. "
                             f"Expected: {', '.join(REQUIRED_COLUMNS)}")

        for line_number, row in enumerate(reader, start=2):  # line 1 is the header
            row = {key: (value or "").strip() for key, value in row.items() if key}
            if not any(row.values()):
                continue  # blank line

            sku = row.get("SKU") or "no SKU"
            empty = [c for c in REQUIRED_COLUMNS if not row.get(c)]
            if empty:
                warnings.append(f"Row {line_number} ({sku}): empty {', '.join(empty)}. Skipped.")
                continue

            try:
                price = float(row["Price (USD)"].replace("$", "").replace(",", ""))
            except ValueError:
                warnings.append(f"Row {line_number} ({sku}): price '{row['Price (USD)']}' is not a number. Skipped.")
                continue

            if not row["URL"].startswith(("http://", "https://")):
                warnings.append(f"Row {line_number} ({sku}): URL must start with http:// or https://. Skipped.")
                continue

            products.append({
                "sku": row["SKU"],
                "name": row["Name"],
                "price": price,
                "description": row["Description"],
                "url": row["URL"],
            })

    return products, warnings

def money(amount):
    """189 -> '$189.00'"""
    return f"${amount:.2f}"


def capitalise(text):
    """'aluminum poles' -> 'Aluminum poles' (leaves the rest of the text alone)"""
    return text[:1].upper() + text[1:]


# ==========================================================================
# 3. AI HELPER
# Sends a prompt to Groq or Anthropic. To add another provider, add a branch in ask_ai().
# ==========================================================================

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"


def get_ai(preference="auto", typed_key=""):
    """Return {"provider", "key", "model"} or None when no key is available."""
    if typed_key:
        provider = "groq" if typed_key.startswith("gsk_") else "anthropic"
        return _settings_for(provider, typed_key)

    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()

    if preference in ("auto", "groq") and groq_key:
        return _settings_for("groq", groq_key)
    if preference in ("auto", "anthropic") and anthropic_key:
        return _settings_for("anthropic", anthropic_key)
    return None


def _settings_for(provider, key):
    model = GROQ_MODEL if provider == "groq" else ANTHROPIC_MODEL
    return {"provider": provider, "key": key, "model": model}


def ask_ai(ai, system_prompt, user_prompt, max_tokens=2000):
    """Send one prompt and return the AI's text answer."""
    if ai["provider"] == "groq":
        url = GROQ_URL
        headers = {
            "content-type": "application/json",
            "authorization": f"Bearer {ai['key']}",
            "user-agent": "pinecrest-email-flow/1.0",  # Groq blocks the default Python agent
        }
        body = {
            "model": ai["model"], "max_tokens": max_tokens, "temperature": 0.4,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user_prompt}],
        }
        if ai["model"].startswith("openai/gpt-oss"):
            body["reasoning_effort"] = "low"
    else:  # anthropic
        url = ANTHROPIC_URL
        headers = {"content-type": "application/json", "x-api-key": ai["key"],
                   "anthropic-version": "2023-06-01"}
        body = {
            "model": ai["model"], "max_tokens": max_tokens, "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }

    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)

    last_error = None
    for attempt in range(3):  # try up to 3 times
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="ignore")[:200]
            last_error = RuntimeError(f"HTTP {error.code}: {detail}")
            if error.code in (400, 401, 403):
                break  
            if error.code == 404:
                raise RuntimeError(
                    f"Model {ai['model']} was not found. "
                    f"The provider may have retired it. Change GROQ_MODEL "
                    f"or use --model NAME."
                )
            time.sleep(2 * (attempt + 1))
            continue
        except Exception as error:  
            # Reduced delay for faster failure feedback
            time.sleep(1 * (attempt + 1))
            continue

        if ai["provider"] == "groq":
            choice = data["choices"][0]
            text = (choice.get("message") or {}).get("content") or ""
            if not text.strip():
                raise RuntimeError(
                    "The AI returned no text (finish_reason="
                    f"{choice.get('finish_reason', 'unknown')}). Raise max_tokens and try again."
                )
            return text
        return "".join(block.get("text", "") for block in data.get("content", []))

    raise last_error


def ask_ai_for_json(ai, system_prompt, user_prompt, max_tokens=4000):
    """Like ask_ai(), but returns the answer as a Python dictionary."""
    text = ask_ai(ai, system_prompt, user_prompt, max_tokens)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("The AI did not return JSON.")
    return json.loads(text[start:end + 1])


# ==========================================================================
# 4. WRITE EMAILS
# Template wording and the AI writer. The AI follows WRITING_RULES from the settings.
# ==========================================================================

def write_emails(product, ai):
    """Return (emails, written_by, note). Uses AI if available, otherwise templates."""
    if ai:
        try:
            return ai_emails(product, ai), "ai", ""
        except Exception as error:
            note = f"The AI writer failed ({error}). Template copy was used for this product."
            return template_emails(product), "template", note
    return template_emails(product), "template", ""


# ---------------------------------------------------------------------------
# Option A: templates (edit the wording here)
# ---------------------------------------------------------------------------
def template_emails(product):
    name = product["name"]
    price = money(product["price"])
    url = product["url"]

    features = [capitalise(f.strip()) for f in re.split(r",(?!\d)", product["description"]) if f.strip()]
    bullet_list = "\n".join(f"\u2022 {feature}" for feature in features)
    sign_off = f"Happy trails,\n{SIGN_OFF}"

    email_1 = {
        "subjects": [
            f"Still thinking about the {name}?",
            f"Your {name} is waiting",
            f"Back for another look at the {name}?",
        ],
        "preview": f"{features[0]}. {price}.",
        "body": (
            f"Hi there,\n\n"
            f"You were looking at the {name} on {BRAND_NAME}. "
            f"In case you got pulled away, here's a quick recap:\n\n"
            f"{bullet_list}\n\n"
            f"Price: {price}\n\n"
            f"{url}\n\n"
            f"{sign_off}"
        ),
    }

    email_2 = {
        "subjects": [
            f"What you get with the {name}",
            f"{name}: the specs at a glance",
            f"Is the {name} right for you?",
        ],
        "preview": "The details that matter, straight from the spec sheet.",
        "body": (
            f"Hi there,\n\n"
            f"If you're comparing options for your next trip, here's what the {name} offers:\n\n"
            f"{bullet_list}\n\n"
            f"It's {price}. Take another look whenever you're ready:\n\n"
            f"{url}\n\n"
            f"{sign_off}"
        ),
    }

    email_3 = {
        "subjects": [
            f"Last look at the {name}",
            f"Still on your list: {name}",
            f"Planning your next trip? {name}",
        ],
        "preview": f"Still interested? It's {price}.",
        "body": (
            f"Hi there,\n\n"
            f"This is our last note about the {name}. If it's still on your list, "
            f"it's {price}, and the full details are on the product page:\n\n"
            f"{url}\n\n"
            f"If you've already found what you need, no worries.\n\n"
            f"{sign_off}"
        ),
    }

    return _add_flow_info([email_1, email_2, email_3])


def _add_flow_info(emails):
    """Attach the email number and send timing from EMAIL_FLOW."""
    for email, step in zip(emails, EMAIL_FLOW):
        email["number"] = step["number"]
        email["send_after"] = step["send_after"]
    return emails


# ---------------------------------------------------------------------------
# Option B: AI writer (edit the rules in py, not here)
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = (
    f"You are an email copywriter for {BRAND_NAME}, an online camping gear shop. "
    "You write browse-abandonment emails. Follow the rules exactly. Reply with JSON only."
)


def ai_emails(product, ai):
    price = money(product["price"])

    rules = "\n".join(
        f"{number}. " + rule.format(price=price, max_subject=MAX_SUBJECT_LENGTH,
                                    max_preview=MAX_PREVIEW_LENGTH, sign_off=SIGN_OFF)
        for number, rule in enumerate(WRITING_RULES, start=1)
    )
    steps = "\n".join(f"- Email {s['number']} ({s['send_after']}): {s['goal']}" for s in EMAIL_FLOW)

    prompt = f"""Write a 3-email browse-abandonment flow for this product.

PRODUCT DATA (the only source of truth)
Name: {product['name']}
Price: {price}
Description: {product['description']}
URL: {product['url']}

THE 3 EMAILS
{steps}

RULES
{rules}

Return JSON in exactly this shape:
{{"emails": [
  {{"number": 1, "subjects": ["", "", ""], "preview": "", "body": ""}},
  {{"number": 2, "subjects": ["", "", ""], "preview": "", "body": ""}},
  {{"number": 3, "subjects": ["", "", ""], "preview": "", "body": ""}}
]}}"""

    answer = ask_ai_for_json(ai, SYSTEM_PROMPT, prompt)
    raw_emails = answer.get("emails", [])
    if len(raw_emails) != len(EMAIL_FLOW):
        raise ValueError(f"expected {len(EMAIL_FLOW)} emails, got {len(raw_emails)}")

    emails = []
    for raw in raw_emails:
        emails.append({
            "subjects": [str(s).strip() for s in raw.get("subjects", []) if str(s).strip()][:3],
            "preview": str(raw.get("preview", "")).strip(),
            "body": str(raw.get("body", "")).strip(),
        })
    return _add_flow_info(emails)


# ==========================================================================
# 5. QA CHECKS
# Each check looks at ONE thing. To add a check, copy check_link() and add it to run_qa().
# ==========================================================================

# ---- Patterns used by the checks --------------------------------------------
LINK = re.compile(r"https?://[^\s)>\]\"']+")
DOLLAR_AMOUNT = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d+)?)\s*(?:dollars|usd|bucks)\b", re.I)
NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)[A-Za-z]*")  # 4.8, 10,000, 20F ...
PERCENTAGE = re.compile(r"\d+\s*%")
PLACEHOLDER = re.compile(
    r"\[[^\]]*(?:link|url|product)[^\]]*\]|\{\{[^}]*\}\}|<(?:link|url)>|\bTODO\b|\blorem\b|insert (?:link|url)", re.I)

NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
# We do not scan emails for the word "one" because "one more look" is not a spec.
NUMBER_WORD_IN_EMAIL = re.compile(r"\b(two|three|four|five|six|seven|eight|nine|ten)\b", re.I)


def _word_pattern(phrase):
    """Match a phrase as a whole word. Also matches simple plurals: review -> reviews."""
    return re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?:s|es|d)?(?!\w)", re.I)


# Turn the word lists from py into patterns once, when this file loads.
CLAIM_PATTERNS = []
for _label, _phrases in BANNED_PHRASES.items():
    for _phrase in _phrases:
        CLAIM_PATTERNS.append((_label, "fail", _word_pattern(_phrase)))
for _phrase in REVIEW_PHRASES:
    CLAIM_PATTERNS.append(("Subjective or superlative wording", "warn", _word_pattern(_phrase)))
CLAIM_PATTERNS.append(("Discount or promotion", "fail", PERCENTAGE))


def _result(name, status, summary, details=None):
    return {"name": name, "status": status, "summary": summary, "details": details or []}


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------
def check_link(product, parts):
    """Is the product link in the body, and is it the only link?"""
    problems, marks = [], []

    body_links = [link.rstrip(".,;") for link in LINK.findall(parts["Body"])]
    if product["url"] not in body_links:
        problems.append(f"The product link {product['url']} is not in the body.")

    for place, text in parts.items():
        for link in LINK.findall(text):
            link = link.rstrip(".,;")
            if link != product["url"]:
                problems.append(f"{place}: unexpected link {link}")
                marks.append(link)
        for match in PLACEHOLDER.finditer(text):
            problems.append(f'{place}: placeholder text left in the copy: "{match.group(0)}"')
            marks.append(match.group(0))

    if problems:
        return _result("Product link", "fail", "Link missing or wrong", problems), marks
    return _result("Product link", "pass", "Product link is present and correct"), marks


def check_price(product, parts):
    """Does every dollar amount match the price in the data?"""
    problems, marks = [], []
    correct_price_in_body = False

    for place, text in parts.items():
        for match in DOLLAR_AMOUNT.finditer(text):
            amount = float((match.group(1) or match.group(2)).replace(",", ""))
            if round(amount, 2) == round(product["price"], 2):
                if place == "Body":
                    correct_price_in_body = True
            else:
                problems.append(f"{place}: found {match.group(0).strip()} but the product price is {money(product['price'])}")
                marks.append(match.group(0).strip())

    if problems:
        return _result("Price matches data", "fail", "Price does not match the data", problems), marks
    if not correct_price_in_body:
        return _result("Price matches data", "warn", "Price is not shown in the body",
                       [f"The body never states the price ({money(product['price'])})."]), marks
    return _result("Price matches data", "pass", f"Every price shown is {money(product['price'])}"), marks


def _numbers_in_product(product):
    """All numbers the product data contains, as a set. Example: {3.0, 4.8, 2.0}"""
    source = f"{product['name']} {product['description']}"
    numbers = {float(m.group(1).replace(",", "")) for m in NUMBER.finditer(source)}
    for word, value in NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", source, re.I):
            numbers.add(float(value))
    return numbers


def check_numbers(product, parts):
    """Does every number in the email appear in the product name or description?"""
    allowed = _numbers_in_product(product)
    problems, marks = [], []

    for place, text in parts.items():
        text = LINK.sub(" ", text)            # ignore numbers inside links
        text = DOLLAR_AMOUNT.sub(" ", text)   # prices are handled by check_price
        text = PERCENTAGE.sub(" ", text)      # percentages are handled by check_claim_words

        for match in NUMBER.finditer(text):
            if float(match.group(1).replace(",", "")) not in allowed:
                problems.append(f'{place}: "{match.group(0)}" is not in the product description')
                marks.append(match.group(0))
        for match in NUMBER_WORD_IN_EMAIL.finditer(text):
            if float(NUMBER_WORDS[match.group(1).lower()]) not in allowed:
                problems.append(f'{place}: the number "{match.group(0)}" is not in the product description')
                marks.append(match.group(0))

    if problems:
        return _result("Numbers and specs", "fail", "Number not found in the description", problems), marks
    return _result("Numbers and specs", "pass", "Every number appears in the description"), marks


def check_claim_words(product, parts):
    """Does the email use promotional or unsupported words (see py)?"""
    product_text = f"{product['name']} {product['description']}".lower()
    found = {}  # (label, phrase) -> (severity, place, phrase), so we report each only once

    for label, severity, pattern in CLAIM_PATTERNS:
        for place, text in parts.items():
            for match in pattern.finditer(text):
                phrase = match.group(0).strip()
                if phrase.lower() in product_text:
                    continue  # the product description says this itself, so it is fine
                found.setdefault((label, phrase.lower()), (severity, place, phrase))

    if not found:
        return _result("Claim words", "pass", "No unsupported claim words found"), []

    details = [f'{place}: "{phrase}" ({label})' for (label, _), (_, place, phrase) in found.items()]
    marks = [phrase for (_, _, phrase) in found.values()]
    if any(severity == "fail" for (severity, _, _) in found.values()):
        return _result("Claim words", "fail", "Unsupported claim found", details), marks
    return _result("Claim words", "warn", "Subjective wording to review", details), marks


def check_ai_review(product, email, ai):
    """Ask an AI to list any claim the product data does not support (needs an API key)."""
    if not ai:
        return _result("AI claim review", "skip", "Skipped (no API key, or template mode)"), []

    prompt = f"""Product data (the only source of truth):
Name: {product['name']}
Price: {money(product['price'])}
Description: {product['description']}

Email copy to check:
SUBJECTS: {' | '.join(email['subjects'])}
PREVIEW: {email['preview']}
BODY:
{email['body']}

List every factual or promotional claim in the email that is NOT supported by the product data.
Ignore greetings, the sign-off and neutral calls to action. Claims include specs, benefits, uses,
materials, offers, shipping, social proof and urgency. If everything is supported, return an empty list.

JSON only: {{"unsupported_claims": [{{"claim": "exact words from the email", "reason": "one short sentence"}}]}}"""

    try:
        answer = ask_ai_for_json(ai, "You are a strict fact-checker for e-commerce email copy. Reply with JSON only.",
                                 prompt, max_tokens=2000)
    except Exception as error:
        return _result("AI claim review", "skip", "Could not run", [str(error)]), []

    claims = [c for c in answer.get("unsupported_claims", []) if str(c.get("claim", "")).strip()]
    if not claims:
        return _result("AI claim review", "pass", "AI reviewer found no unsupported claims"), []
    details = [f'"{c["claim"]}": {c.get("reason", "")}' for c in claims]
    return _result("AI claim review", "warn", "AI reviewer flagged claims for a human look", details), \
           [str(c["claim"]) for c in claims]


def check_format(product, parts, email):
    """Subject, preview and body length. Limits come from py."""
    problems = []
    subjects = email["subjects"]

    if len(subjects) != 3:
        problems.append(f"Expected 3 subject lines, found {len(subjects)}.")
    if len({s.lower() for s in subjects}) != len(subjects):
        problems.append("Two subject lines are identical.")
    for number, subject in enumerate(subjects, start=1):
        if len(subject) > MAX_SUBJECT_LENGTH:
            problems.append(f"Subject {number} is {len(subject)} characters (limit {MAX_SUBJECT_LENGTH}).")

    if not email["preview"]:
        problems.append("Preview text is empty.")
    elif len(email["preview"]) > MAX_PREVIEW_LENGTH:
        problems.append(f"Preview text is {len(email['preview'])} characters (limit {MAX_PREVIEW_LENGTH}).")

    words = len(email["body"].split())
    if words < MIN_BODY_WORDS:
        problems.append(f"Body is only {words} words (minimum {MIN_BODY_WORDS}).")
    elif words > MAX_BODY_WORDS:
        problems.append(f"Body is {words} words (maximum {MAX_BODY_WORDS}).")

    if problems:
        return _result("Format", "warn", "Format issue", problems)
    return _result("Format", "pass", "3 subjects, preview and body length are fine")


# ---------------------------------------------------------------------------
# Run all checks on one email
# ---------------------------------------------------------------------------
def run_qa(product, email, ai=None):
    """Return {"verdict": PASS | REVIEW | FAIL, "checks": [...], "marks": [...]}."""
    # Every piece of text we check, labelled so the report can say where a problem is.
    parts = {f"Subject {i}": text for i, text in enumerate(email["subjects"], start=1)}
    parts["Preview"] = email["preview"]
    parts["Body"] = email["body"]

    checks, marks = [], []
    for check in (check_link, check_price, check_numbers, check_claim_words):
        result, found_marks = check(product, parts)
        checks.append(result)
        marks += found_marks

    result, found_marks = check_ai_review(product, email, ai)
    checks.append(result)
    marks += found_marks

    # FIX 2: If AI was used but the AI claim review check was skipped,
    # change it to "warn" and set verdict to REVIEW.
    if ai and result["name"] == "AI claim review" and result["status"] == "skip":
        result["status"] = "warn"
        result["summary"] = "AI review could not run, read this email by hand"

    checks.append(check_format(product, parts, email))

    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        verdict = "FAIL"
    elif "warn" in statuses:
        verdict = "REVIEW"
    else:
        verdict = "PASS"

    return {"verdict": verdict, "checks": checks, "marks": sorted(set(marks), key=len, reverse=True)}


# ==========================================================================
# 6. REPORT
# Saves emails.json, emails_and_qa.csv and report.html (layout is in report_template.html).
# ==========================================================================

TEMPLATE_FOLDER = HERE

VERDICT_LABEL = {"PASS": "Pass", "REVIEW": "Needs review", "FAIL": "Fail"}
VERDICT_HELP = {
    "PASS": "All checks passed.",
    "REVIEW": "No hard errors, but a person should read the flagged items.",
    "FAIL": "Fix the flagged items before this email is used.",
}
CHECK_LABEL = {"pass": "Pass", "warn": "Check", "fail": "Fail", "skip": "Skipped"}
SEVERITY = {"PASS": 0, "REVIEW": 1, "FAIL": 2}


# ---------------------------------------------------------------------------
# JSON and CSV
# ---------------------------------------------------------------------------
def save_json(results, path, description):
    data = {"generated_at": _now(), "description": description, "products": []}
    for r in results:
        p = r["product"]
        data["products"].append({
            "sku": p["sku"], "name": p["name"], "price": money(p["price"]), "url": p["url"],
            "written_by": r["written_by"], "note": r["note"], "emails": r["emails"],
        })
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def save_csv(results, path):
    """One row per email. Opens in Excel / Google Sheets."""
    with open(path, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["sku", "product", "email_number", "send_after", "subject_1", "subject_2",
                         "subject_3", "preview", "body", "qa_verdict", "qa_issues", "written_by"])
        for r in results:
            for email in r["emails"]:
                subjects = (email["subjects"] + ["", "", ""])[:3]
                issues = " | ".join(f"{c['name']}: {d}" for c in email["qa"]["checks"]
                                    if c["status"] in ("fail", "warn") for d in c["details"])
                writer.writerow([r["product"]["sku"], r["product"]["name"], email["number"],
                                 email["send_after"], *subjects, email["preview"], email["body"],
                                 email["qa"]["verdict"], issues, r["written_by"]])


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------
def render_html(results, description):
    """Return the finished report page as a string."""
    counts = {"PASS": 0, "REVIEW": 0, "FAIL": 0}
    for r in results:
        r["worst"] = max((e["qa"]["verdict"] for e in r["emails"]), key=lambda v: SEVERITY[v])
        # Open the first email that has a problem; otherwise open email 1.
        r["open_number"] = next((e["number"] for e in r["emails"] if e["qa"]["verdict"] != "PASS"),
                                r["emails"][0]["number"])
        for e in r["emails"]:
            counts[e["qa"]["verdict"]] += 1

    env = Environment(loader=FileSystemLoader(TEMPLATE_FOLDER), autoescape=True)
    env.filters["money"] = money
    env.filters["mark"] = _mark
    env.filters["email_body"] = _email_body

    return env.get_template("report_template.html").render(
        results=results, counts=counts, total=sum(counts.values()), description=description,
        generated_at=_now(), has_ai_review=_ai_review_ran(results),
        verdict_label=VERDICT_LABEL, verdict_help=VERDICT_HELP, check_label=CHECK_LABEL,
    )


def save_html(results, path, description):
    Path(path).write_text(render_html(results, description), encoding="utf-8")


def _ai_review_ran(results):
    return any(c["name"] == "AI claim review" and c["status"] != "skip"
               for r in results for e in r["emails"] for c in e["qa"]["checks"])


def _now():
    return datetime.now().strftime("%d %b %Y, %H:%M")


def _highlight(safe_text, marks):
    """Wrap each flagged phrase in <mark>. `safe_text` must already be HTML-escaped."""
    marks = [m for m in marks if m]
    if not marks:
        return safe_text
    pattern = "|".join(re.escape(html.escape(m)) for m in marks)  # marks are sorted longest first
    return re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", lambda m: f"<mark>{m.group(0)}</mark>",
                  safe_text, flags=re.I)


def _mark(text, marks):
    """Template filter: show text with flagged phrases highlighted."""
    return Markup(_highlight(html.escape(text), marks))


def _email_body(text, url, marks):
    """Template filter: turn the plain-text body into paragraphs, with the link as a button."""
    paragraphs = []
    for chunk in [c for c in re.split(r"\n\s*\n", text.strip()) if c.strip()]:
        if chunk.strip() == url:
            paragraphs.append(f'<p><a class="cta" href="{html.escape(url)}">View the product</a>'
                              f'<span class="rawurl">{html.escape(url)}</span></p>')
        else:
            line = _highlight(html.escape(chunk), marks).replace("\n", "<br>")
            line = line.replace(html.escape(url), f'<a href="{html.escape(url)}">{html.escape(url)}</a>')
            paragraphs.append(f"<p>{line}</p>")
    return Markup("".join(paragraphs))


# ==========================================================================
# 7. RUN IT
# Ties the steps together. The web page (app.py) uses run_pipeline() from here too.
# ==========================================================================


# --- demo mistakes (used by --demo) ---
def plant_mistakes(results):
    """Change a few emails in place. `results` is the list built by pipeline.py."""

    # Product 1, email 1: wrong price and the product link removed.
    if len(results) >= 1:
        product = results[0]["product"]
        email = results[0]["emails"][0]
        email["body"] = email["body"].replace(money(product["price"]), "$169.00").replace(product["url"], "")
        email["planted"] = True

    # Product 2, email 2: discount, free shipping, waterproof, best-selling.
    if len(results) >= 2:
        product = results[1]["product"]
        email = results[1]["emails"][1]
        email["subjects"][0] = f"Best-selling {product['name']}: 20% off"
        email["body"] = email["body"].replace(
            "Hi there,", "Hi there,\n\nIt's fully waterproof, ships free and is 20% off this week only!", 1)
        email["planted"] = True

    # Product 3, email 3: a temperature rating that is not in the data.
    if len(results) >= 3:
        email = results[2]["emails"][2]
        email["body"] = email["body"].replace(
            "If you've already", "It will keep you warm down to 0F. If you've already", 1)
        email["planted"] = True

def run_pipeline(products, ai, demo=False):
    """Write and check emails for every product. Returns a list of results.

    Each result looks like:
        {"product": {...}, "written_by": "ai" | "template", "note": "", "emails": [ {... "qa": {...}}, ... ]}
    """
    results = []
    for product in products:
        emails, written_by, note = write_emails(product, ai)       # STEP 2
        results.append({"product": product, "written_by": written_by, "note": note, "emails": emails})

    if demo:
        plant_mistakes(results)

    add_qa(results, ai)                                            # STEP 3
    return results


def add_qa(results, ai):
    """Run the QA checks on every email and store the answer in email["qa"]."""
    for result in results:
        for email in result["emails"]:
            email["qa"] = run_qa(result["product"], email, ai)


def load_existing_emails(json_path, products):
    """Read an emails.json made earlier (or written by hand) so it can be QA-checked."""
    data = json.loads(Path(json_path).read_text(encoding="utf-8"))
    products_by_sku = {p["sku"]: p for p in products}

    results = []
    for item in data.get("products", []):
        product = products_by_sku.get(item.get("sku"))
        if not product:
            print(f"  Skipped {item.get('sku')}: it is not in the product CSV.")
            continue
        emails = []
        for position, raw in enumerate(item.get("emails", [])):
            step = EMAIL_FLOW[min(position, len(EMAIL_FLOW) - 1)]
            emails.append({
                "number": raw.get("number", position + 1),
                "send_after": raw.get("send_after", step["send_after"]),
                "subjects": raw.get("subjects", []),
                "preview": raw.get("preview", ""),
                "body": raw.get("body", ""),
            })
        results.append({"product": product, "written_by": "imported", "note": "", "emails": emails})
    return results


def describe_run(results, ai, demo=False, source_file=None):
    """One sentence for the top of the report: who wrote the emails."""
    if source_file:
        text = f"QA check of emails loaded from {source_file}"
    elif any(r["written_by"] == "ai" for r in results):
        text = f"Written by {ai['model']} on {ai['provider'].title()} and checked automatically"
    else:
        text = "Written from templates and checked automatically"
    if demo:
        text += " (demo: mistakes planted on purpose)"
    return text

def main():
    args = read_arguments()

    # ---- Step 1: products ----
    try:
        products, warnings = load_products(args.input)
    except FileNotFoundError:
        sys.exit(f"Cannot find {args.input}. Put your CSV next to run.py or use --input.")
    except ValueError as error:
        sys.exit(f"ERROR: {error}")
    for warning in warnings:
        print("WARNING:", warning)
    if args.sku:
        products = [p for p in products if p["sku"] == args.sku]
    if not products:
        sys.exit("No usable product rows found.")
    print(f"Loaded {len(products)} product(s) from {args.input}")

    # ---- AI settings (None means: use templates, no AI) ----
    ai = None if args.no_ai else get_ai(args.provider)
    if ai and args.model:
        ai["model"] = args.model
    print(f"Writer: {ai['model'] + ' on ' + ai['provider'] if ai else 'templates (no API key found)'}")

    # ---- Steps 2 and 3: write and check ----
    if args.check_only:
        results = load_existing_emails(args.check_only, products)
        add_qa(results, ai)
    else:
        results = run_pipeline(products, ai, demo=args.demo)
    description = describe_run(results, ai, args.demo, args.check_only)

    # ---- Step 4: save ----
    folder = Path(args.output)
    folder.mkdir(parents=True, exist_ok=True)
    save_json(results, folder / "emails.json", description)
    save_csv(results, folder / "emails_and_qa.csv")
    save_html(results, folder / "report.html", description)

    failed = print_summary(results)
    print(f"\nSaved to {folder}/  ->  report.html, emails.json, emails_and_qa.csv")
    if args.strict and failed:
        sys.exit(1)


def read_arguments():
    parser = argparse.ArgumentParser(description="Browse abandonment emails with automatic QA.")
    parser.add_argument("--input", default="products.csv", help="product CSV (default: products.csv)")
    parser.add_argument("--output", default="output", help="folder for the results (default: output)")
    parser.add_argument("--no-ai", action="store_true", help="use templates, never call an AI")
    parser.add_argument("--provider", choices=["auto", "groq", "anthropic"], default="auto")
    parser.add_argument("--model", help="AI model name (default is set in py)")
    parser.add_argument("--sku", help="run only this SKU")
    parser.add_argument("--demo", action="store_true", help="plant mistakes to show the QA working")
    parser.add_argument("--check-only", metavar="EMAILS_JSON", help="QA an existing emails.json")
    parser.add_argument("--strict", action="store_true", help="exit with an error code if any email fails")
    return parser.parse_args()


def print_summary(results):
    """Print a small table to the terminal. Returns how many emails failed."""
    print(f"\n{'SKU':10}{'Email 1':10}{'Email 2':10}{'Email 3':10}")
    failed = 0
    ai_requested_but_templates = True  # assume AI requested unless we see an AI-written email
    for r in results:
        verdicts = [e["qa"]["verdict"] for e in r["emails"]]
        failed += verdicts.count("FAIL")
        # Check if any email was written by AI
        if r["written_by"] == "ai":
            ai_requested_but_templates = False
        print(f"{r['product']['sku']:10}" + "".join(f"{v:10}" for v in verdicts))
        for email in r["emails"]:
            for check in email["qa"]["checks"]:
                if check["status"] in ("fail", "warn") and check.get("details"):
                    for detail in check["details"]:
                        # Print notice for any check with details
                        print(f"    email {email['number']} [{check['name']}] {detail}")
    # After the loop, print WARNING if AI was requested but all emails are templates
    # AI was requested if no product has written_by == "ai"
    # We determine this by checking if any result has written_by == "ai"
    any_ai = any(r["written_by"] == "ai" for r in results)
    if ai_requested_but_templates and any_ai:
        print("WARNING: AI was requested but every email came from templates.")
    return failed


if __name__ == "__main__":
    main()
