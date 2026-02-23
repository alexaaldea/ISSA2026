import socket
import json
import sys
import time
import random

HOST = "127.0.0.1"
PORT = 65432

# -------------------------
# CAR STATE
# -------------------------
car_state = {
    "locked": True,
    "doors_closed": True,
    "lights_off": True
}

# Probability that a real-world action succeeds when user reports it as done.
# Example: user says "doors closed = yes" -> it becomes truly closed with this probability.
ACTION_SUCCESS_PROBABILITY = 0.85


def now():
    return time.strftime("%H:%M:%S")


def log(event, details=""):
    if details:
        print(f"[{now()}][CAR:{vin}] {event} | {details}")
    else:
        print(f"[{now()}][CAR:{vin}] {event}")


# -------------------------
# COMMAND HANDLERS
# -------------------------
def handle_unlock():
    car_state["locked"] = False
    # Simulate the car being unlocked: doors open, lights on
    car_state["doors_closed"] = False
    car_state["lights_off"] = False
    log("UNLOCKED", "Car is now unlocked. Doors open, lights on.")
    return {"status": "ok"}


def handle_lock():
    car_state["locked"] = True
    log("LOCKED", "Car is now locked.")
    return {"status": "ok"}


def handle_get_state():
    log("STATE_QUERIED",
        f"doors_closed={car_state['doors_closed']}, lights_off={car_state['lights_off']}")
    return {
        "doors_closed": car_state["doors_closed"],
        "lights_off": car_state["lights_off"]
    }


def handle_update_state(msg):
    update_result = {}

    if "doors_closed" in msg:
        requested = bool(msg["doors_closed"])
        if requested:
            car_state["doors_closed"] = random.random() < ACTION_SUCCESS_PROBABILITY
        else:
            car_state["doors_closed"] = False
        update_result["doors_closed"] = {
            "reported": requested,
            "actual": car_state["doors_closed"]
        }

    if "lights_off" in msg:
        requested = bool(msg["lights_off"])
        if requested:
            car_state["lights_off"] = random.random() < ACTION_SUCCESS_PROBABILITY
        else:
            car_state["lights_off"] = False
        update_result["lights_off"] = {
            "reported": requested,
            "actual": car_state["lights_off"]
        }

    log("STATE_UPDATED",
        f"doors_closed={car_state['doors_closed']}, lights_off={car_state['lights_off']}, update_result={update_result}")
    return {"status": "ok", "update_result": update_result}


def process_command(msg):
    command = msg.get("command")

    if command == "unlock":
        return handle_unlock()
    elif command == "lock":
        return handle_lock()
    elif command == "get_state":
        return handle_get_state()
    elif command == "update_state":
        return handle_update_state(msg)
    else:
        log("UNKNOWN_COMMAND", f"command={command}")
        return {"status": "error", "reason": f"Unknown command: {command}"}


# -------------------------
# MAIN
# -------------------------
if len(sys.argv) < 2:
    print("Usage: python car_client.py <VIN>")
    print("Example: python car_client.py VIN001")
    sys.exit(1)

vin = sys.argv[1]

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.connect((HOST, PORT))
    log("CONNECTED", f"addr={HOST}:{PORT}")

    # Register as a car client
    registration = {"type": "car", "vin": vin}
    s.sendall(json.dumps(registration).encode())

    # Wait for server acknowledgement
    ack_raw = s.recv(4096)
    ack = json.loads(ack_raw.decode())

    if ack.get("status") != "ok":
        log("REGISTRATION_FAILED", ack.get("reason", "Unknown error"))
        sys.exit(1)

    log("REGISTERED", ack.get("message", ""))

    # Main loop: wait for commands from the backend
    print(f"[CAR:{vin}] Waiting for commands from backend...")

    while True:
        try:
            data = s.recv(4096)
            if not data:
                log("DISCONNECTED", "Backend closed the connection")
                break

            msg = json.loads(data.decode())
            log("COMMAND_RECEIVED", f"command={msg.get('command')}")

            response = process_command(msg)

            s.sendall(json.dumps(response).encode())
            log("RESPONSE_SENT", str(response))

        except Exception as e:
            log("ERROR", str(e))
            break

    log("SHUTDOWN")