#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""Originate outbound call via AMI - PJSIP enters Stasis AFTER answer."""
import os
import sys, socket, time

AMI_HOST = "127.0.0.1"
AMI_PORT = 5038
AMI_USER = "admin"
AMI_PASS = ""
def normalize_phone(phone):
    phone = phone.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if phone.startswith("+7"):
        return phone
    elif phone.startswith("8") and len(phone) == 11:
        return "+7" + phone[1:]
    return phone

def originate(phone, scenario="warm-call"):
    normalized = normalize_phone(phone)
    
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(30)
    sock.connect((AMI_HOST, AMI_PORT))
    
    # Read welcome banner
    sock.recv(1024)
    
    # Login
    sock.send(f"Action: Login\r\nUsername: {AMI_USER}\r\nSecret: {AMI_PASS}\r\nEvents: off\r\n\r\n".encode())
    time.sleep(0.5)
    resp = sock.recv(4096).decode()
    if "Accepted" not in resp:
        print(f"Login failed: {resp}")
        return
    
    # Originate: call number, when answered run Stasis app
    cmd = (
        f"Action: Originate\r\n"
        f"Channel: PJSIP/{normalized}@endpoint-telphin\r\n"
        f"Application: Stasis\r\n"
        f"Data: ai-sales-agent,{scenario},outbound-answer\r\n"
        f"Callerid: {os.getenv('CALLER_ID', '')}\r\n"
        f"Timeout: 30000\r\n"
        f"Async: true\r\n"
        f"\r\n"
    )
    sock.send(cmd.encode())
    time.sleep(1)
    resp = sock.recv(4096).decode()
    print(f"Originate: {resp.strip()}")
    
    # Logoff
    sock.send(b"Action: Logoff\r\n\r\n")
    sock.close()

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <phone_number>")
        sys.exit(1)
    originate(sys.argv[1])
