#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""Originate outbound AI call via ARI — works with Telphin and Novofon"""
import os
import sys, requests, re

ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

def normalize_phone(phone):
    """Normalize phone to +7XXXXXXXXXX format"""
    # Remove all non-digits except leading +
    digits = re.sub(r'[^\d]', '', phone)
    if digits.startswith('8') and len(digits) == 11:
        return '+7' + digits[1:]
    elif digits.startswith('7') and len(digits) == 11:
        return '+7' + digits[1:]
    elif digits.startswith('7') and len(digits) == 10:
        return '+7' + digits[1:]
    return '+' + digits if not phone.startswith('+') else phone

def originate(phone: str, trunk: str = "telphin", caller_id: str = None):
    """Originate a call to phone number
    
    trunk: 'telphin' or 'novofon'
    """
    normalized = normalize_phone(phone)
    print(f"Normalized: {phone} -> {normalized}")
    
    if trunk == "telphin":
        context = "outbound-ai-ari"
        if not caller_id:
            caller_id = os.getenv("CALLER_ID", "")
        endpoint_name = "endpoint-telphin"
    elif trunk == "novofon":
        context = "novofon-outbound-ari"
        if not caller_id:
            caller_id = os.getenv("CALLER_ID", "")
        endpoint_name = "endpoint-novofon"
    else:
        print(f"Unknown trunk: {trunk}")
        return 1

    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"Local/{normalized}@{context}/n",
        "app": APP_NAME,
        "appArgs": "warm-call,ari",
        "callerId": caller_id,
        "timeout": 30,
    }
    
    print(f"Context: {context}, CallerID: {caller_id}, Trunk: {endpoint_name}")
    print(f"Endpoint: Local/{normalized}@{context}/n")
    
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
        print(f"Usage: {sys.argv[0]} <phone_number> [telphin|novofon]")
        print(f"Example: {sys.argv[0]} <authorized-test-number> telphin")
        print(f"Example: {sys.argv[0]} <authorized-test-number> novofon")
        sys.exit(1)
    
    phone = sys.argv[1]
    trunk = sys.argv[2] if len(sys.argv) > 2 else "telphin"
    status = originate(phone, trunk)
    sys.exit(0 if status == 200 else 1)

