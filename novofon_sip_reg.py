#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""Novofon SIP Registration Daemon v2
Periodically registers with Novofon SIP server.
Uses incrementing CSeq and fresh Call-ID per registration cycle.
"""
import socket, hashlib, re, uuid, time, logging, signal, sys, random

# Config
SIP_USER = "0121363"
SIP_PASS = ""
SIP_DOMAIN = "sip.novofon.ru"
SIP_SERVERS = ["37.139.38.224", "37.139.38.237", "37.139.38.236", "37.139.38.131"]
SIP_PORT = 5060
LOCAL_IP = "62.113.41.135"
LOCAL_PORT = 55060
REGISTER_INTERVAL = 60  # Re-register every 60s (expires=120)
ASTERISK_PORT = 5060  # Port where Asterisk listens

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger("novofon-reg")

running = True
cseq_counter = 1

def signal_handler(sig, frame):
    global running
    running = False
    log.info("Shutting down...")

signal.signal(signal.SIGTERM, signal_handler)
signal.signal(signal.SIGINT, signal_handler)

def register_with_server(server_ip):
    """Send SIP REGISTER and handle digest auth"""
    global cseq_counter
    
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(5)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", LOCAL_PORT))
    
    try:
        # Fresh identifiers for each registration cycle
        call_id = str(uuid.uuid4()) + "@" + LOCAL_IP
        tag = str(uuid.uuid4())[:20]
        branch1 = "z9hG4bK" + str(uuid.uuid4())[:20]
        cseq1 = cseq_counter
        cseq_counter += 1
        
        # Step 1: REGISTER without auth
        register_no_auth = (
            f"REGISTER sip:{SIP_DOMAIN} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {LOCAL_IP}:{LOCAL_PORT};rport;branch={branch1}\r\n"
            f"From: <sip:{SIP_USER}@{SIP_DOMAIN}>;tag={tag}\r\n"
            f"To: <sip:{SIP_USER}@{SIP_DOMAIN}>\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {cseq1} REGISTER\r\n"
            f"Contact: <sip:{SIP_USER}@{LOCAL_IP}:{ASTERISK_PORT}>\r\n"
            f"Expires: 120\r\n"
            f"Max-Forwards: 70\r\n"
            f"User-Agent: Novofon-RegDaemon/2.0\r\n"
            f"Content-Length: 0\r\n"
            f"\r\n"
        )
        
        sock.sendto(register_no_auth.encode(), (server_ip, SIP_PORT))
        data, addr = sock.recvfrom(4096)
        response = data.decode('utf-8', errors='replace')
        
        if "200 OK" in response:
            return True, "Registered (no auth needed)"
        
        if "401" not in response:
            status_line = response.split('\r\n')[0] if '\r\n' in response else response[:100]
            return False, f"Unexpected: {status_line}"
        
        # Parse 401 challenge
        auth_header = re.search(r'WWW-Authenticate:\s*Digest\s+(.+)', response, re.IGNORECASE)
        if not auth_header:
            return False, "No auth challenge in 401"
        
        auth_params = auth_header.group(1)
        realm_match = re.search(r'realm="([^"]+)"', auth_params)
        nonce_match = re.search(r'nonce="([^"]+)"', auth_params)
        
        if not realm_match or not nonce_match:
            return False, "Could not parse realm/nonce"
        
        realm = realm_match.group(1)
        nonce = nonce_match.group(1)
        
        # Calculate digest auth
        ha1 = hashlib.md5(f"{SIP_USER}:{realm}:{SIP_PASS}".encode()).hexdigest()
        ha2 = hashlib.md5(f"REGISTER:sip:{SIP_DOMAIN}".encode()).hexdigest()
        auth_response = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        
        # Step 2: REGISTER with auth (new branch, incremented CSeq)
        branch2 = "z9hG4bK" + str(uuid.uuid4())[:20]
        cseq2 = cseq_counter
        cseq_counter += 1
        
        register_with_auth = (
            f"REGISTER sip:{SIP_DOMAIN} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {LOCAL_IP}:{LOCAL_PORT};rport;branch={branch2}\r\n"
            f"From: <sip:{SIP_USER}@{SIP_DOMAIN}>;tag={tag}\r\n"
            f"To: <sip:{SIP_USER}@{SIP_DOMAIN}>\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {cseq2} REGISTER\r\n"
            f"Contact: <sip:{SIP_USER}@{LOCAL_IP}:{ASTERISK_PORT}>\r\n"
            f"Expires: 120\r\n"
            f"Max-Forwards: 70\r\n"
            f"User-Agent: Novofon-RegDaemon/2.0\r\n"
            f'Authorization: Digest username="{SIP_USER}",realm="{realm}",nonce="{nonce}",uri="sip:{SIP_DOMAIN}",response="{auth_response}"\r\n'
            f"Content-Length: 0\r\n"
            f"\r\n"
        )
        
        sock.sendto(register_with_auth.encode(), (server_ip, SIP_PORT))
        data2, addr2 = sock.recvfrom(4096)
        response2 = data2.decode('utf-8', errors='replace')
        
        if "200 OK" in response2:
            contact_match = re.search(r'Contact:.*expires=(\d+)', response2)
            expires = contact_match.group(1) if contact_match else "120"
            return True, f"Registered (expires={expires}s)"
        elif "401" in response2:
            return False, "Auth failed (wrong credentials)"
        elif "403" in response2:
            return False, "Forbidden (IP not authorized)"
        else:
            status_line = response2.split('\r\n')[0] if '\r\n' in response2 else response2[:100]
            return False, f"Unexpected: {status_line}"
            
    except socket.timeout:
        return False, f"Timeout connecting to {server_ip}"
    except Exception as e:
        return False, f"Error: {e}"
    finally:
        sock.close()

# Main loop
log.info("Novofon SIP Registration Daemon v2 starting...")
log.info(f"SIP: {SIP_USER}@{SIP_DOMAIN}, Contact: {LOCAL_IP}:{ASTERISK_PORT}, Bind: {LOCAL_PORT}")

while running:
    success_count = 0
    for server in SIP_SERVERS:
        success, msg = register_with_server(server)
        if success:
            success_count += 1
            log.info(f"OK  {server}: {msg}")
        else:
            log.warning(f"FAIL {server}: {msg}")
    
    if success_count > 0:
        log.info(f"Registered with {success_count}/{len(SIP_SERVERS)} servers")
    
    # Wait for next registration cycle
    for _ in range(REGISTER_INTERVAL):
        if not running:
            break
        time.sleep(1)

log.info("Daemon stopped.")
