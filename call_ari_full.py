#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""Originate outbound call via ARI (full ARI control)
Both channels enter Stasis - ARI can play audio on any channel."""
import os
import sys, requests, time, json

ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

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

def originate_ari(phone, caller_id=os.getenv("CALLER_ID", ""), scenario="warm-call"):
    """Originate call fully via ARI - both channels in Stasis"""
    normalized = normalize_phone(phone)
    
    # Step 1: Create outgoing channel via ARI
    # The channel starts in Stasis immediately
    url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels"
    params = {
        "endpoint": f"PJSIP/{normalized}@endpoint-telphin",
        "app": APP_NAME,
        "appArgs": f"{scenario},outbound-caller",
        "callerId": caller_id,
        "timeout": 30,
    }
    
    print(f"Creating outgoing channel to {normalized}...")
    r = requests.post(url, auth=(ARI_USER, ARI_PASS), params=params)
    print(f"Status: {r.status_code}")
    
    if r.status_code == 200:
        data = r.json()
        channel_id = data.get("id")
        channel_name = data.get("name")
        print(f"Channel ID: {channel_id}")
        print(f"Channel Name: {channel_name}")
        print(f"State: {data.get('state')}")
        return r.status_code, data
    else:
        print(f"Error: {r.text}")
        return r.status_code, None

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <phone_number> [scenario]")
        sys.exit(1)
    phone = sys.argv[1]
    scenario = sys.argv[2] if len(sys.argv) >= 3 else "warm-call"
    originate_ari(phone, scenario=scenario)
