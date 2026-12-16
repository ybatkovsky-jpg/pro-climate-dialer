#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""Originate outbound call via Telphin through ARI Stasis app"""
import os
import sys, requests

ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

def normalize_phone(phone):
    """Normalize phone to +7XXXXXXXXXX format"""
    phone = phone.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if phone.startswith("+7"):
        return phone
    elif phone.startswith("8") and len(phone) == 11:
        return "+7" + phone[1:]
    elif phone.startswith("7") and len(phone) == 11:
        return "+7" + phone[1:]
    elif phone.startswith("9") and len(phone) == 10:
        return "+7" + phone
    return phone

def originate(phone: str, caller_id=os.getenv("CALLER_ID", "")):
    """Originate call via Telphin trunk with ARI Stasis"""
    # Normalize the number for the dialplan
    raw_phone = phone.strip()
    normalized = normalize_phone(raw_phone)
    
    # Use the raw phone for dialplan (telphin-ari-v2 handles both formats)
    # Use +7 format for the Local channel extension
    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"Local/{normalized}@telphin-ari-v2/n",
        "app": APP_NAME,
        "appArgs": "warm-call,routerai-check",
        "callerId": caller_id,
        "timeout": 30,
    }
    r = requests.post(url, auth=(ARI_USER, ARI_PASS), params=params)
    print(f"Status: {r.status_code}")
    print(f"Response: {r.text}")
    if r.status_code == 200:
        data = r.json()
        print(f"Channel ID: {data.get('id')}")
        print(f"State: {data.get('state')}")
    return r.status_code

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <phone_number>")
        print(f"Example: {sys.argv[0]} <authorized-test-number>")
        sys.exit(1)
    originate(sys.argv[1])

