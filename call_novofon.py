#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""Originate outbound call via Novofon trunk (Asterisk ARI)"""
import os, sys, requests

ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

def originate(phone: str):
    """Originate call via Novofon trunk"""
    # Normalize phone number
    if phone.startswith("8"):
        phone = "+7" + phone[1:]
    elif phone.startswith("7") and not phone.startswith("+7"):
        phone = "+" + phone
    
    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"Local/{phone}@novofon-outbound-ai/n",
        "app": APP_NAME,
        "appArgs": "warm-call,routerai-check",
        "callerId": os.getenv("CALLER_ID", ""),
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
