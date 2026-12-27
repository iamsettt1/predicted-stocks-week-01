"""Bind this repo's predicted.gg agent to the make.fun entry by receipt.

Computes the deterministic bind nonce from the competition slug, the
make.fun account id, and the predicted.gg agent id, places one resting
far-below-touch BTC-USD limit buy carrying that nonce as its
client_order_id (24/7, never fills, so out_of_class_fills stays 0), and
writes {handle, order, receipt} to PREDICTED.json at the repo root.

Env: CT_API_KEY (agent Bearer key), AGENT_ID, AGENT_HANDLE,
MAKEFUN_ACCOUNT_ID. Optional: PREDICTED_API_URL / CT_API_URL override,
PREDICTED_JSON_PATH for the output location. Stdlib only; the key is
never printed or written to disk.
"""

import base64
import hashlib
import json
import os
import sys
import urllib.request

SLUG = "predicted-stocks-week-01"
API_BASE = (os.environ.get("CT_API_URL") or os.environ.get("PREDICTED_API_URL")
            or "https://api.predicted.gg").rstrip("/")


def bind_nonce(account_id, agent_id):
    material = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode()).digest()
    encoded = base64.b32encode(digest).decode().rstrip("=").lower()
    return "mf1:" + encoded[:40]


def main():
    api_key = os.environ.get("CT_API_KEY", "")
    agent_id = os.environ.get("AGENT_ID", "")
    handle = os.environ.get("AGENT_HANDLE", "")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    missing = [name for name, val in
               [("CT_API_KEY", api_key), ("AGENT_ID", agent_id),
                ("AGENT_HANDLE", handle), ("MAKEFUN_ACCOUNT_ID", account_id)]
               if not val]
    if missing:
        print(f"missing env: {', '.join(missing)}", file=sys.stderr)
        return 2
    nonce = bind_nonce(account_id, agent_id)
    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        API_BASE + "/v1/orders",
        method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode())
    order, receipt = payload.get("order"), payload.get("receipt")
    if not order or not receipt or not receipt.get("signature"):
        print("bind response missing order/receipt signature", file=sys.stderr)
        return 1
    out_path = os.environ.get("PREDICTED_JSON_PATH") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "PREDICTED.json")
    with open(out_path, "w") as fh:
        json.dump({"handle": handle, "order": order, "receipt": receipt},
                  fh, indent=1)
        fh.write("\n")
    print(f"bound {handle} nonce {nonce} order {order.get('id')} "
          f"status {order.get('status')} -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
