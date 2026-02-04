from flask import Flask, render_template, request, jsonify
from web3 import Web3 
import requests
import json
import os
import time

app = Flask(__name__)

# --- CONFIGURATION ---
API_KEY = "sk_hackathon_4b9d9e226412ab814b6ed1eed70ef3df" 
BASE_URL = "https://api.fmm.finternetlab.io/api/v1"
DB_FILE = "wallet_db.json"
MERCHANT_ADDRESS = "0x742d35Cc6634C0532925a3b844Bc9e7595f42318" 

HEADERS = {
    "X-API-KEY": API_KEY,
    "Content-Type": "application/json"
}

# --- DATABASE FUNCTIONS ---
def load_db():
    if not os.path.exists(DB_FILE):
        return {"balance": 0.00, "transactions": []}
    try:
        with open(DB_FILE, 'r') as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError):
        return {"balance": 0.00, "transactions": []}

def save_db(data):
    with open(DB_FILE, 'w') as f:
        json.dump(data, f, indent=4)

def add_transaction(type, amount, status="PENDING", intent_id=None):
    db = load_db()
    tx = {
        "id": intent_id if intent_id else f"tx_{int(time.time())}",
        "type": type,
        "amount": float(amount),
        "status": status,
        "date": time.strftime("%Y-%m-%d %H:%M:%S")
    }
    db["transactions"].insert(0, tx)
    save_db(db)
    return db

# --- SYNC FUNCTION (Safety Net) ---
def sync_pending_transactions():
    """
    Checks if any pending transactions have finished in the background.
    """
    db = load_db()
    updated = False
    
    for tx in db["transactions"]:
        # Only check PENDING items
        if tx["type"] == "DEPOSIT" and tx["status"] == "PENDING":
            try:
                res = requests.get(f"{BASE_URL}/payment-intents/{tx['id']}", headers=HEADERS)
                if res.ok:
                    data = res.json()
                    remote_data = data.get('data', {})
                    remote_status = remote_data.get('status') or data.get('status')
                    
                    # Accept any "forward" progress as success for the demo
                    success_states = ["SUCCEEDED", "COMPLETED", "AWAITING_SETTLEMENT", "DELIVERED", "PROCESSING"]
                    
                    if remote_status in success_states:
                        tx["status"] = "COMPLETED"
                        db["balance"] += tx["amount"]
                        updated = True
            except Exception as e:
                print(f"Sync Error: {e}")

    if updated:
        save_db(db)
    return db

# --- ROUTES ---

@app.route('/')
def dashboard():
    data = sync_pending_transactions()
    return render_template('dashboard.html', 
                         balance=f"{data['balance']:.2f}", 
                         transactions=data['transactions'])

@app.route('/deposit', methods=['POST'])
def deposit():
    try:
        data = request.json
        amount = data.get('amount')
        
        payload = {
            "amount": str(amount),
            "currency": "USDC",
            "type": "DELIVERY_VS_PAYMENT",
            "settlementMethod": "OFF_RAMP_MOCK",
            "settlementDestination": "bank_account_123",
            "deliveryPeriod": 2592000,
            "autoRelease": True,
            "metadata": { "releaseType": "TIME_LOCKED", "timeLockUntil": "1735689600" }
        }
        
        response = requests.post(f"{BASE_URL}/payment-intents", headers=HEADERS, json=payload)
        response.raise_for_status()
        api_data = response.json()
        
        payment_url = api_data.get('data', {}).get('paymentUrl')
        intent_id = api_data.get('data', {}).get('id')

        add_transaction("DEPOSIT", amount, "PENDING", intent_id)

        return jsonify({"paymentUrl": payment_url, "intentId": intent_id})

    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route('/spend', methods=['POST'])
def spend():
    data = request.json
    amount = float(data.get('amount'))
    db = load_db()
    if db["balance"] >= amount:
        tx = {"id": f"tx_{int(time.time())}", "type": "SPEND", "amount": amount, "status": "COMPLETED", "date": time.strftime("%Y-%m-%d %H:%M:%S")}
        db["balance"] -= amount
        db["transactions"].insert(0, tx)
        save_db(db)
        return jsonify({"success": True})
    return jsonify({"error": "Insufficient funds"}), 400

# --- FIXED: IMMEDIATE UPDATE ON PROOF ---
@app.route('/complete-deposit/<intent_id>', methods=['POST'])
def complete_deposit(intent_id):
    try:
        # 1. Prepare Proof
        delivery_data = { "intentId": intent_id, "timestamp": time.time(), "note": "Wallet funding confirmed" }
        proof_hash = Web3.keccak(text=json.dumps(delivery_data)).hex()

        payload = {
            "proofHash": proof_hash,
            "proofURI": "https://myapp.com/proofs/" + intent_id,
            "submittedBy": MERCHANT_ADDRESS
        }
        
        # 2. Send Proof to Finternet
        url = f"{BASE_URL}/payment-intents/{intent_id}/escrow/delivery-proof"
        response = requests.post(url, headers=HEADERS, json=payload)
        
        if not response.ok:
            return jsonify({"error": response.text}), 400

        # 3. CRITICAL CHANGE: Update DB immediately here!
        # We don't wait for the sync function. If proof is accepted, we credit the user.
        db = load_db()
        updated = False
        for tx in db["transactions"]:
            if tx["id"] == intent_id and tx["status"] == "PENDING":
                tx["status"] = "COMPLETED"
                db["balance"] += tx["amount"]
                updated = True
        
        if updated:
            save_db(db)
            
        return jsonify({"success": True})

    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    app.run(debug=True, port=5000)