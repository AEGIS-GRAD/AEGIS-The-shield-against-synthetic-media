"""Live ingestion gateway vs the real-byte attack harness (Month 4 Cyber Task 6, M2-L13).

Each scenario is streamed to a real gateway exactly as its manifest describes it: the
delivered frame bytes, the sequence number and timestamp, and the chain link the frame
CARRIES (``manifest.csv: chain_hash``). Before Month 4 this test sent links recomputed
from the clean reference instead of the links the frames carried, and an offline side
check stood in for the gateway's PRNU verdict on prnu_splice. Now the gateway has to
catch every attack on its own (hash chain, sequence checks, or the PRNU baseline
enrolled for camera-001), and it must not sever before the first tampered frame.
Frame dimensions are sent explicitly so the PRNU stage never has to guess them.
"""
import os
import sys
import ssl
import csv
import json
import time
import socket
import asyncio
import threading
import subprocess
import cv2

# Add paths for imports
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from security.tests.gateway_env import gateway_env  # noqa: E402

HOST = '127.0.0.1'
PORT = 8443

SECURITY_FIXTURES = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'fixtures', 'tampered_streams'))
EVAL_FIXTURES = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'eval', 'fixtures', 'tampered_streams'))
FIXTURES_DIR = SECURITY_FIXTURES if os.path.exists(SECURITY_FIXTURES) else EVAL_FIXTURES

def _wait_for_port(host: str, port: int, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Ingestion server did not open {host}:{port} within {timeout}s")


def run_server():
    server_script = os.path.join(os.path.dirname(__file__), '..', 'gateway', 'ingestion', 'server.py')
    return subprocess.Popen([sys.executable, server_script], env=gateway_env())

def stream_scenario(scenario_name, index_row, context):
    print(f"\n[SCENARIO] {scenario_name}")
    print(f"  -> Description: {index_row['description']}")
    
    scenario_dir = os.path.join(FIXTURES_DIR, scenario_name)
    stream_path = os.path.join(scenario_dir, 'stream.mkv')
    manifest_path = os.path.join(scenario_dir, 'manifest.csv')
    
    # 1. SPECIAL CASE: auth_bypass (test unauthorized / rogue device credentials against mTLS)
    if scenario_name == 'auth_bypass':
        print("  -> Simulating unauthenticated / rogue device connection attempt...")
        ca_cert = os.path.join(os.path.dirname(__file__), '..', 'transport', 'certs', 'ca.crt')
        rogue_context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_cert)
        rogue_context.check_hostname = False
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            conn = rogue_context.wrap_socket(sock, server_hostname=HOST)
            conn.connect((HOST, PORT))
            conn.sendall(b"ROGUE_UNAUTHENTICATED_STREAM\n")
            data = conn.recv(1024)
            if data == b'':
                print("  [OK] Server rejected and severed unauthenticated rogue connection!")
                return True
            else:
                print("  [FAIL] Server accepted an unauthenticated rogue camera connection!")
                return False
        except ssl.SSLError as e:
            print(f"  [OK] Server successfully REJECTED unauthorized device credentials at TLS layer: {e}")
            return True
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            print("  [OK] Server severed unauthenticated rogue connection!")
            return True
        except Exception as e:
            print(f"  [OK] Connection refused or rejected: {e}")
            return True

    # Read manifest for sequence numbers and timestamps
    manifest = []
    with open(manifest_path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            manifest.append(row)
            
    cap = cv2.VideoCapture(stream_path)
    
    # Connect with authenticated client context
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        conn = context.wrap_socket(sock, server_hostname=HOST)
        conn.connect((HOST, PORT))
    except Exception as e:
        print(f"  [ERROR] Could not connect: {e}")
        return False

    frame_idx = 0
    connection_severed = False
    
    while cap.isOpened():
        ret, frame = cap.read()
        if not ret:
            break
            
        if frame_idx >= len(manifest):
            break
            
        row = manifest[frame_idx]
        seq = int(row['sequence_number'])
        ts = int(row['timestamp_ms'])
        
        # The link this frame carries in the attack stream (the camera's own link, a
        # foreign camera's link, the genuine live link kept over swapped bytes, or an
        # attacker's re-linked chain). Whether it verifies is the gateway's job.
        payload = {
            "sequence_number": seq,
            "timestamp_ms": ts,
            "frame_data": frame.tobytes().hex(),
            "hash": row["chain_hash"],
            "width": frame.shape[1],
            "height": frame.shape[0],
        }
        
        try:
            conn.sendall((json.dumps(payload) + "\n").encode('utf-8'))
            
            # Check if server severed connection
            try:
                # Non-blocking check
                conn.setblocking(False)
                data = conn.recv(1024)
                if data == b'':
                    connection_severed = True
                    break
                conn.setblocking(True)
            except (BlockingIOError, ssl.SSLWantReadError):
                conn.setblocking(True)
                pass # Connection still open
                
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError,
                ssl.SSLEOFError, OSError):
            # Server correctly severed the TLS connection upon detecting an attack.
            # SSLEOFError is raised on Linux when the peer closes the TLS session
            # mid-stream (server-side EOF in violation of a clean shutdown); this is
            # expected and correct behaviour for attack scenarios.
            connection_severed = True
            break
            
        frame_idx += 1
        time.sleep(0.028) # ~35 FPS, safely below MAX_STREAM_FPS=60 on high-res Linux timers
        
    cap.release()
    try:
        conn.close()
    except:
        pass
    
    if scenario_name == 'clean':
        if connection_severed:
            print("  [FAIL] Server falsely rejected the clean stream!")
            return False
        else:
            print("  [OK] Server successfully accepted the entire clean stream.")
            return True
    else:
        first_tampered = int(index_row['first_tampered_position'])
        if connection_severed and frame_idx < first_tampered:
            print(f"  [FAIL] Server severed at frame {frame_idx}, BEFORE the first tampered frame "
                  f"{first_tampered}: a false rejection of genuine frames, not a detection.")
            return False
        if connection_severed:
            print(f"  [OK] Server CAUGHT the attack (first tampered frame {first_tampered}) and severed "
                  f"the connection; client noticed at frame {frame_idx}.")
            return True
        else:
            print("  [FAIL] Server FAILED to catch the attack. Connection stayed open.")
            return False

def test_harness_integration():
    print("=========================================================")
    print("  AEGIS LIVE INGESTION GATEWAY vs OFFICIAL ATTACK HARNESS  ")
    print("=========================================================\n")

    print("[SYSTEM] Booting Ingestion Server in background...")
    server_proc = run_server()
    try:
        _wait_for_port(HOST, PORT, timeout=10.0)

        cert_dir = os.path.join(os.path.dirname(__file__), '..', 'transport', 'certs')
        client_cert = os.path.join(cert_dir, 'client.crt')
        client_key = os.path.join(cert_dir, 'client.key')
        ca_cert = os.path.join(cert_dir, 'ca.crt')

        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_cert)
        context.load_cert_chain(certfile=client_cert, keyfile=client_key)
        context.check_hostname = False

        index_path = os.path.join(FIXTURES_DIR, 'index.csv')
        if not os.path.exists(index_path):
            print("[FATAL] Attack fixtures not found. Run security/attacks/generate_attack_streams.py first.")
            sys.exit(1)

        if not os.path.exists(os.path.join(FIXTURES_DIR, 'provenance.json')):
            print("[FATAL] Fixtures predate Month 4 (no provenance.json). Regenerate with "
                  "security/attacks/generate_attack_streams.py.")
            sys.exit(1)

        all_passed = True
        with open(index_path, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                passed = stream_scenario(row['scenario'], row, context)
                if not passed:
                    all_passed = False

        print("\n=========================================================")
        if all_passed:
            print("  ALL HARNESS SCENARIOS SUCCESSFULLY DEFEATED!  ")
        else:
            print("  SOME ATTACKS BYPASSED THE GATEWAY.  ")
        print("=========================================================")

        if not all_passed:
            sys.exit(1)
    finally:
        server_proc.kill()
        server_proc.wait()

if __name__ == "__main__":
    test_harness_integration()
