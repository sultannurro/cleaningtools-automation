"""
push_keywords_to_turso.py — One-time script to push account_keyword_lookup 
data from local CSV to Turso cloud database via HTTP API.

Run this once after creating the Turso database to migrate keyword data.
Usage: python push_keywords_to_turso.py
"""

import csv
import json
import os
import urllib.request
import urllib.error

# --- Config (reads from .streamlit/secrets.toml or hardcoded) ---
def _load_secrets():
    secrets_path = os.path.join(os.path.dirname(__file__), ".streamlit", "secrets.toml")
    url, token = "", ""
    try:
        with open(secrets_path, "r") as f:
            for line in f:
                line = line.strip()
                if line.startswith("TURSO_DATABASE_URL"):
                    url = line.split("=", 1)[1].strip().strip('"').strip("'")
                elif line.startswith("TURSO_AUTH_TOKEN"):
                    token = line.split("=", 1)[1].strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return url, token


def _turso_http_url(libsql_url: str) -> str:
    """Convert libsql:// URL to https:// for HTTP API."""
    return libsql_url.replace("libsql://", "https://")


def _execute_turso(http_url: str, token: str, sql: str, args=None):
    """Execute a single SQL statement via Turso HTTP API."""
    payload = {
        "requests": [
            {"type": "execute", "stmt": {"sql": sql, "args": args or []}},
            {"type": "close"}
        ]
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{http_url}/v2/pipeline",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        print(f"HTTP Error {e.code}: {e.read().decode()}")
        raise


def main():
    url, token = _load_secrets()
    if not url or not token:
        print("ERROR: Turso credentials not found. Check .streamlit/secrets.toml")
        return

    http_url = _turso_http_url(url)
    print(f"Turso URL: {http_url}")

    # 1. Create the table
    print("Creating account_keyword_lookup table...")
    _execute_turso(http_url, token, """
        CREATE TABLE IF NOT EXISTS account_keyword_lookup (
            keyword TEXT,
            account_id INTEGER,
            description TEXT,
            UNIQUE(keyword)
        )
    """)
    print("  ✅ Table ready")

    # 2. Read CSV
    csv_path = os.path.join(os.path.dirname(__file__), "data", "alias", "account_keyword_lookup.csv")
    if not os.path.exists(csv_path):
        print(f"ERROR: CSV not found at {csv_path}")
        return

    rows = []
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            kw = row.get("keyword", "").strip().lower()
            aid = row.get("account_id", "").strip()
            desc = row.get("description", "").strip()
            if kw and aid:
                try:
                    rows.append((kw, int(float(aid)), desc))
                except ValueError:
                    continue

    print(f"Found {len(rows)} keywords in CSV")

    # 3. Insert in batches (Turso HTTP API has limits per request)
    batch_size = 20
    inserted = 0
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        requests = []
        for kw, aid, desc in batch:
            requests.append({
                "type": "execute",
                "stmt": {
                    "sql": "INSERT OR IGNORE INTO account_keyword_lookup (keyword, account_id, description) VALUES (?, ?, ?)",
                    "args": [
                        {"type": "text", "value": kw},
                        {"type": "integer", "value": str(aid)},
                        {"type": "text", "value": desc},
                    ]
                }
            })
        requests.append({"type": "close"})

        payload = json.dumps({"requests": requests}).encode("utf-8")
        req = urllib.request.Request(
            f"{http_url}/v2/pipeline",
            data=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req) as resp:
                result = json.loads(resp.read().decode())
                inserted += len(batch)
        except urllib.error.HTTPError as e:
            print(f"  ❌ Batch error: {e.read().decode()}")

    print(f"  ✅ Inserted {inserted} keywords into Turso")

    # 4. Verify
    result = _execute_turso(http_url, token, "SELECT COUNT(*) FROM account_keyword_lookup")
    try:
        count = result["results"][0]["response"]["result"]["rows"][0][0]["value"]
        print(f"  ✅ Verification: {count} rows in account_keyword_lookup")
    except (KeyError, IndexError):
        print(f"  ⚠️  Could not verify count. Raw result: {result}")

    # Also verify other tables exist
    for table in ["master_account_standard", "store_alias_lookup", "product_alias_lookup", "master_product_standard"]:
        result = _execute_turso(http_url, token, f"SELECT COUNT(*) FROM {table}")
        try:
            count = result["results"][0]["response"]["result"]["rows"][0][0]["value"]
            print(f"  ✅ {table}: {count} rows")
        except (KeyError, IndexError):
            print(f"  ⚠️  {table}: could not read")

    print("\n🎉 Done! Keyword data is now in Turso cloud.")


if __name__ == "__main__":
    main()
