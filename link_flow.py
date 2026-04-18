"""
Plaid Link Flow — Flask app to connect Fidelity, Schwab, and Chase accounts.

Run:  python link_flow.py
Then open http://localhost:5000 and click "Link a Bank Account".

Sandbox credentials:
  username: user_good   password: pass_good   (or user_custom, pass_custom)
"""

import os
import json
from flask import Flask, request, jsonify, render_template
import plaid
from plaid.api import plaid_api
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.products import Products
from plaid.model.country_code import CountryCode
from plaid.model.item_public_token_exchange_request import ItemPublicTokenExchangeRequest
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

PLAID_CLIENT_ID = os.environ["PLAID_CLIENT_ID"]
PLAID_SECRET = os.environ["PLAID_SECRET"]
TOKENS_FILE = "tokens.json"

configuration = plaid.Configuration(
    host=plaid.Environment.Sandbox,
    api_key={
        "clientId": PLAID_CLIENT_ID,
        "secret": PLAID_SECRET,
    },
)
api_client = plaid.ApiClient(configuration)
plaid_client = plaid_api.PlaidApi(api_client)


def load_tokens() -> dict:
    if os.path.exists(TOKENS_FILE):
        with open(TOKENS_FILE) as f:
            return json.load(f)
    return {}


def save_tokens(tokens: dict) -> None:
    with open(TOKENS_FILE, "w") as f:
        json.dump(tokens, f, indent=2)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/create_link_token", methods=["POST"])
def create_link_token():
    link_request = LinkTokenCreateRequest(
        user=LinkTokenCreateRequestUser(client_user_id="sandbox-user-1"),
        client_name="Plaid Banking Integration",
        products=[Products("transactions"), Products("auth")],
        country_codes=[CountryCode("US")],
        language="en",
    )
    response = plaid_client.link_token_create(link_request)
    return jsonify({"link_token": response["link_token"]})


@app.route("/api/exchange_token", methods=["POST"])
def exchange_token():
    data = request.get_json()
    public_token = data["public_token"]
    institution = data.get("institution", {})
    institution_name = institution.get("name", "Unknown")
    institution_id = institution.get("institution_id", "unknown")

    exchange_request = ItemPublicTokenExchangeRequest(public_token=public_token)
    response = plaid_client.item_public_token_exchange(exchange_request)

    tokens = load_tokens()
    tokens[institution_id] = {
        "access_token": response["access_token"],
        "item_id": response["item_id"],
        "institution_name": institution_name,
        "institution_id": institution_id,
    }
    save_tokens(tokens)

    return jsonify({"status": "success", "institution": institution_name})


@app.route("/api/linked_institutions", methods=["GET"])
def linked_institutions():
    tokens = load_tokens()
    return jsonify(
        [{"name": v["institution_name"], "id": k} for k, v in tokens.items()]
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000)
