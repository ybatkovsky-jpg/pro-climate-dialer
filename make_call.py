#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""Pro Climate Dialer — Call originate script
Usage: python3 make_call.py <phone_number> [scenario] [trunk]
  phone_number: explicitly configured authorized test number
  scenario: warm-call (default), b2c, bought
  trunk: telphin (default), novofon
"""
import os, sys, requests, re

ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

def normalize_phone(phone):
    digits = re.sub(r'[^\d]', '', phone)
    if digits.startswith('8') and len(digits) == 11:
        return '+7' + digits[1:]
    elif digits.startswith('7') and len(digits) == 11:
        return '+' + digits
    return '+' + digits if not phone.startswith('+') else phone

def originate(phone, scenario="warm-call", trunk="telphin"):
    normalized = normalize_phone(phone)
    print(f"Calling {normalized} via {trunk}, scenario={scenario}")
    
    if trunk == "telphin":
        context = "agi-outbound-ai"
        caller_id = os.getenv("CALLER_ID", "")
    elif trunk == "novofon":
        context = "novofon-outbound-ai"
        caller_id = os.getenv("CALLER_ID", "")
    else:
        print(f"Unknown trunk: {trunk}")
        return 1

    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"Local/{normalized}@{context}/n",
        "app": APP_NAME,
        "appArgs": f"{scenario},ari",
        "callerId": caller_id,
        "timeout": 30,
    }
    
    r = requests.post(url, auth=(ARI_USER, ARI_PASS), params=params)
    print(f"Status: {r.status_code}")
    if r.status_code == 200:
        data = r.json()
        print(f"Channel: {data.get('name')}")
        print(f"ID: {data.get('id')}")
    else:
        print(f"Error: {r.text}")
    return 0 if r.status_code == 200 else 1

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    phone = sys.argv[1]
    scenario = sys.argv[2] if len(sys.argv) > 2 else "warm-call"
    trunk = sys.argv[3] if len(sys.argv) > 3 else "telphin"
    sys.exit(originate(phone, scenario, trunk))
