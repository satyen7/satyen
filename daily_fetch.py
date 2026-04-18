"""
Daily fetch script — pulls balances + transactions from all linked Plaid institutions
and sends the data to the Claude API for analysis.

Run:       python daily_fetch.py
Schedule:  crontab -e  →  0 7 * * * /path/to/venv/bin/python /path/to/daily_fetch.py

Output:    analysis_output.json
"""

import json
import os
import sys
from datetime import date, timedelta

import anthropic
import plaid
from dotenv import load_dotenv
from plaid.api import plaid_api
from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest
from plaid.model.transactions_get_request import TransactionsGetRequest
from plaid.model.transactions_get_request_options import TransactionsGetRequestOptions

load_dotenv()

PLAID_CLIENT_ID = os.environ["PLAID_CLIENT_ID"]
PLAID_SECRET = os.environ["PLAID_SECRET"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]

TOKENS_FILE = "tokens.json"
OUTPUT_FILE = "analysis_output.json"
DAYS_BACK = 30

# ---------------------------------------------------------------------------
# Plaid client (Sandbox)
# ---------------------------------------------------------------------------

_plaid_config = plaid.Configuration(
    host=plaid.Environment.Sandbox,
    api_key={
        "clientId": PLAID_CLIENT_ID,
        "secret": PLAID_SECRET,
    },
)
plaid_client = plaid_api.PlaidApi(plaid.ApiClient(_plaid_config))

# ---------------------------------------------------------------------------
# Anthropic client
# ---------------------------------------------------------------------------

anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

# ---------------------------------------------------------------------------
# Fetch helpers
# ---------------------------------------------------------------------------

ANALYSIS_SYSTEM_PROMPT = """\
You are a personal finance analyst. You receive JSON data from multiple linked \
bank/investment accounts (Plaid Sandbox) and produce a concise daily report.

Your response MUST be valid JSON with this exact top-level structure:
{
  "summary": "<1-2 sentence high-level overview>",
  "total_assets_usd": <number>,
  "balance_by_institution": [
    { "institution": "<name>", "total_balance_usd": <number>, "accounts": [...] }
  ],
  "transaction_highlights": [
    { "date": "YYYY-MM-DD", "institution": "<name>", "description": "<name>", "amount_usd": <number>, "category": [...] }
  ],
  "spending_by_category": [
    { "category": "<name>", "total_usd": <number> }
  ],
  "alerts": ["<alert string>"],
  "insights": ["<insight string>"]
}

Rules:
- Positive amounts = money leaving the account (debits). Negative = credits/refunds.
- Include the top 5 largest transactions in transaction_highlights.
- Include top 5 spending categories (debits only) in spending_by_category.
- Raise an alert for any single transaction > $500 or any account balance < $100.
- Provide 2-3 actionable insights.
- Return ONLY the JSON object, no markdown fences or extra text.\
"""


def fetch_balances(access_token: str) -> list[dict]:
    response = plaid_client.accounts_balance_get(
        AccountsBalanceGetRequest(access_token=access_token)
    )
    return [
        {
            "account_id": acct["account_id"],
            "name": acct["name"],
            "type": str(acct["type"]),
            "subtype": str(acct["subtype"]),
            "current_balance": acct["balances"]["current"],
            "available_balance": acct["balances"]["available"],
            "iso_currency_code": acct["balances"]["iso_currency_code"],
        }
        for acct in response["accounts"]
    ]


def fetch_transactions(access_token: str) -> list[dict]:
    end_date = date.today()
    start_date = end_date - timedelta(days=DAYS_BACK)

    response = plaid_client.transactions_get(
        TransactionsGetRequest(
            access_token=access_token,
            start_date=start_date,
            end_date=end_date,
            options=TransactionsGetRequestOptions(count=500),
        )
    )
    return [
        {
            "transaction_id": tx["transaction_id"],
            "date": str(tx["date"]),
            "name": tx["name"],
            "merchant_name": tx.get("merchant_name"),
            "amount": tx["amount"],
            "category": tx.get("category") or [],
            "account_id": tx["account_id"],
            "pending": tx["pending"],
        }
        for tx in response["transactions"]
    ]


# ---------------------------------------------------------------------------
# Claude analysis
# ---------------------------------------------------------------------------


def analyze_with_claude(financial_data: dict) -> dict:
    """Send financial_data to Claude claude-sonnet-4-6 and return structured analysis JSON."""
    user_content = (
        f"Today is {date.today().isoformat()}. Analyze this financial data and return "
        f"the JSON report as specified:\n\n{json.dumps(financial_data, indent=2)}"
    )

    response = anthropic_client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2048,
        system=[
            {
                "type": "text",
                "text": ANALYSIS_SYSTEM_PROMPT,
                # Cache the system prompt — it doesn't change between daily runs,
                # so subsequent calls hit the cache and cost ~90 % less for input tokens.
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": user_content}],
    )

    raw = response.content[0].text.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # If Claude returned markdown fences, strip them and retry
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            return json.loads(raw.strip())
        raise


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    if not os.path.exists(TOKENS_FILE):
        print(
            f"[error] {TOKENS_FILE} not found. "
            "Run link_flow.py first to link your institutions."
        )
        sys.exit(1)

    with open(TOKENS_FILE) as f:
        tokens: dict = json.load(f)

    if not tokens:
        print("[error] No linked institutions in tokens.json. Run link_flow.py first.")
        sys.exit(1)

    financial_data: dict = {
        "report_date": date.today().isoformat(),
        "days_covered": DAYS_BACK,
        "institutions": [],
    }

    for institution_id, token_data in tokens.items():
        name = token_data["institution_name"]
        access_token = token_data["access_token"]
        print(f"  Fetching {name}...", end=" ", flush=True)

        try:
            balances = fetch_balances(access_token)
            transactions = fetch_transactions(access_token)
            financial_data["institutions"].append(
                {
                    "institution_id": institution_id,
                    "institution_name": name,
                    "accounts": balances,
                    "transactions": transactions,
                }
            )
            print(f"{len(balances)} accounts, {len(transactions)} transactions")
        except plaid.ApiException as exc:
            print(f"PLAID ERROR — {exc.status}: {exc.body}")
            financial_data["institutions"].append(
                {
                    "institution_id": institution_id,
                    "institution_name": name,
                    "error": f"Plaid {exc.status}: {exc.body}",
                }
            )
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR — {exc}")
            financial_data["institutions"].append(
                {
                    "institution_id": institution_id,
                    "institution_name": name,
                    "error": str(exc),
                }
            )

    print("  Sending to Claude for analysis...", end=" ", flush=True)
    analysis = analyze_with_claude(financial_data)
    print("done")

    output = {
        "report_date": date.today().isoformat(),
        "raw_data": financial_data,
        "analysis": analysis,
    }

    with open(OUTPUT_FILE, "w") as f:
        json.dump(output, f, indent=2)

    print(f"\n[ok] Report saved to {OUTPUT_FILE}")
    if "summary" in analysis:
        print(f"\nSummary: {analysis['summary']}")


if __name__ == "__main__":
    main()
