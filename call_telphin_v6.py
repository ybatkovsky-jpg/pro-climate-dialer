#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""Originate outbound call directly via PJSIP endpoint (v6 approach)

Instead of Local → Dial → U(macro), we originate the PJSIP channel
directly in Stasis. This gives ARI full control of the audio path.
"""
import os
import sys, requests

ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

TELPHIN_CALLER_ID = os.getenv("TELPHIN_CALLER_ID", "")
TELPHIN_ENDPOINT = "endpoint-telphin"

def normalize_phone(phone):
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

def originate_direct(phone: str, scenario="warm-call"):
    """Originate call directly via PJSIP endpoint in Stasis.
    
    This bypasses the Local/Dial/U-macro chain and puts the PJSIP
    channel directly into Stasis for full ARI control.
    """
    normalized = normalize_phone(phone)
    
    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"PJSIP/{normalized}@{TELPHIN_ENDPOINT}",
        "app": APP_NAME,
        "appArgs": f"{scenario},outbound-callee",
        "callerId": TELPHIN_CALLER_ID,
        "timeout": 30,
    }
    
    print(f"Originating direct PJSIP call to {normalized}...")
    print(f"Endpoint: PJSIP/{normalized}@{TELPHIN_ENDPOINT}")
    print(f"Caller ID: {TELPHIN_CALLER_ID}")
    
    r = requests.post(url, auth=(ARI_USER, ARI_PASS), params=params)
    print(f"Status: {r.status_code}")
    print(f"Response: {r.text[:500]}")
    
    if r.status_code == 200:
        data = r.json()
        print(f"Channel ID: {data.get('id')}")
        print(f"Channel Name: {data.get('name')}")
        print(f"State: {data.get('state')}")
        print("\n✅ Call originated! PJSIP channel is in Stasis.")
        print("The ARI agent will handle the entire call flow.")
    else:
        print(f"\n❌ Originate failed: {r.status_code}")
        print("Trying fallback via Local channel...")
        originate_local(phone, scenario)
    
    return r.status_code


def originate_local(phone: str, scenario="warm-call"):
    """Fallback: originate via Local channel (old v4/v5 approach)."""
    normalized = normalize_phone(phone)
    
    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"Local/{normalized}@telphin-ari-v2/n",
        "app": APP_NAME,
        "appArgs": f"{scenario},routerai-check",
        "callerId": TELPHIN_CALLER_ID,
        "timeout": 30,
    }
    
    print(f"Originating Local channel call to {normalized}...")
    r = requests.post(url, auth=(ARI_USER, ARI_PASS), params=params)
    print(f"Status: {r.status_code}")
    print(f"Response: {r.text[:500]}")
    return r.status_code


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <phone_number> [scenario]")
        print(f"Example: {sys.argv[0]} <authorized-test-number>")
        print(f"         {sys.argv[0]} <authorized-test-number> b2c")
        sys.exit(1)
    
    phone = sys.argv[1]
    scenario = sys.argv[2] if len(sys.argv) > 2 else "warm-call"
    originate_direct(phone, scenario)
