import socket
import json
import threading
import time

HOST = "127.0.0.1"
PORT = 65432

# -------------------------
# STATE
# -------------------------
users = {}                          # client_id -> user payload
active_rentals = {}                 # client_id -> vin
rentals_history = {}                # client_id -> rental info
pending_end_rental_confirmation = set()
queried_clients = set()             # client_ids that have queried at least once

car_connections = {}                # vin -> { "conn": conn, "lock": threading.Lock() }
car_connections_lock = threading.Lock()

lock = threading.Lock()


def unregister_car_connection(vin, conn=None):
    with car_connections_lock:
        entry = car_connections.get(vin)
        if entry is None:
            return

        if conn is not None and entry.get("conn") is not conn:
            return

        old_conn = entry.get("conn")
        del car_connections[vin]

    try:
        if old_conn:
            old_conn.close()
    except Exception:
        pass

    log("CAR_DISCONNECTED", f"vin={vin}")


def now():
    return time.strftime("%H:%M:%S")


def log(event, details=""):
    if details:
        print(f"[{now()}][SERVER] {event} | {details}")
    else:
        print(f"[{now()}][SERVER] {event}")

# -------------------------
# LOAD DATABASE
# -------------------------
with open("cars.json", "r") as f:
    data = json.load(f)

cars = {}
for car in data["cars"]:
    cars[car["vin"]] = {
        "location": car["location"],
        "available": car["available"]
    }

# Clean slate on startup: mark all cars available since active_rentals is in-memory only
for vin in cars:
    cars[vin]["available"] = True


def save_cars():
    output = {"cars": []}
    for vin, c in cars.items():
        output["cars"].append({
            "vin": vin,
            "location": c["location"],
            "available": c["available"]
        })
    with open("cars.json", "w") as f:
        json.dump(output, f, indent=4)


save_cars()

# -------------------------
# CAR COMMUNICATION HELPERS
# -------------------------
def send_to_car(vin, command, params=None):
    """
    Send a command to a connected car and wait for its response.
    Returns the response dict, or None if the car is not connected or times out.
    """
    with car_connections_lock:
        entry = car_connections.get(vin)

    if entry is None:
        log("CAR_COMMAND_FAILED", f"vin={vin}, reason=Car not connected")
        return None

    msg = {"command": command}
    if params:
        msg.update(params)

    try:
        with entry["lock"]:  # one command at a time per car
            entry["conn"].sendall(json.dumps(msg).encode())
            raw = entry["conn"].recv(4096)
            if not raw:
                unregister_car_connection(vin, entry["conn"])
                return None
            return json.loads(raw.decode())
    except Exception as e:
        log("CAR_COMMAND_ERROR", f"vin={vin}, command={command}, error={e}")
        unregister_car_connection(vin, entry["conn"])
        return None


# -------------------------
# PROTOCOL RESPONSE (to phone app)
# -------------------------
def send_response(conn, client_id, message_id, payload):
    response = {
        "client_id": client_id,
        "message_id": message_id,
        "timestamp": time.time(),
        "payload": payload
    }
    log("SEND", f"client_id={client_id}, message_id={message_id}, payload={payload}")
    conn.sendall(json.dumps(response).encode())


# -------------------------
# LOGIN
# message_id = 0
# -------------------------
def handle_login(conn, msg):
    client_id = msg["client_id"]
    payload = msg["payload"]

    required = ["name", "license", "age", "payment_valid", "location"]
    for r in required:
        if r not in payload:
            log("LOGIN_DENIED", f"client_id={client_id}, reason=Missing {r}")
            send_response(conn, client_id, 5, {"error": f"Missing {r}"})
            return

    if payload["age"] < 18:
        log("LOGIN_DENIED", f"client_id={client_id}, reason=User under 18")
        send_response(conn, client_id, 5, {"error": "User under 18"})
        return

    if not payload["payment_valid"]:
        log("LOGIN_DENIED", f"client_id={client_id}, reason=Payment invalid")
        send_response(conn, client_id, 5, {"error": "Payment invalid"})
        return

    users[client_id] = payload
    queried_clients.discard(client_id)
    log("LOGIN_APPROVED", f"client_id={client_id}, location={payload.get('location')}")
    send_response(conn, client_id, 4, {"message": "Login successful"})


# -------------------------
# QUERY AVAILABLE CARS
# message_id = 1
# -------------------------
def handle_query(conn, msg):
    client_id = msg["client_id"]

    if client_id not in users:
        log("QUERY_DENIED", f"client_id={client_id}, reason=Login required")
        send_response(conn, client_id, 5, {"error": "Login required"})
        return

    user_location = users[client_id]["location"]
    available = []

    # Only show cars that are available AND have a connected car client
    with car_connections_lock:
        connected_vins = set(car_connections.keys())

    for vin, c in cars.items():
        if c["available"] and c["location"] == user_location and vin in connected_vins:
            available.append({"vin": vin, "location": c["location"]})

    queried_clients.add(client_id)
    send_response(conn, client_id, 4, {"cars": available})
    log("QUERY_APPROVED", f"client_id={client_id}, found={len(available)}")


# -------------------------
# START RENTAL
# message_id = 2
# -------------------------
def handle_start_rental(conn, msg):
    client_id = msg["client_id"]
    vin = msg["payload"].get("vin")

    if client_id not in users:
        log("START_DENIED", f"client_id={client_id}, reason=Login first")
        send_response(conn, client_id, 5, {"error": "Login first"})
        return

    if client_id not in queried_clients:
        log("START_DENIED", f"client_id={client_id}, reason=Must query cars first")
        send_response(conn, client_id, 5, {"error": "Must query available cars before starting a rental"})
        return

    if vin not in cars:
        log("START_DENIED", f"client_id={client_id}, vin={vin}, reason=Invalid VIN")
        send_response(conn, client_id, 5, {"error": "Invalid VIN"})
        return

    with lock:
        if client_id in active_rentals:
            log("START_DENIED", f"client_id={client_id}, reason=User already renting")
            send_response(conn, client_id, 5, {"error": "User already renting"})
            return

        if not cars[vin]["available"]:
            log("START_DENIED", f"client_id={client_id}, vin={vin}, reason=Car already rented")
            send_response(conn, client_id, 5, {"error": "Car already rented"})
            return

        user_location = users[client_id]["location"]
        car_location = cars[vin]["location"]
        if car_location != user_location:
            log("START_DENIED", f"client_id={client_id}, vin={vin}, reason=Location mismatch")
            send_response(conn, client_id, 5, {
                "error": f"Car is at '{car_location}', but your location is '{user_location}'"
            })
            return

        # Check car is connected
        with car_connections_lock:
            car_connected = vin in car_connections
        if not car_connected:
            log("START_DENIED", f"client_id={client_id}, vin={vin}, reason=Car not connected to server")
            send_response(conn, client_id, 5, {"error": "Car is not currently connected to the server"})
            return

        # Command the car to unlock
        response = send_to_car(vin, "unlock")
        if not response or response.get("status") != "ok":
            log("START_DENIED", f"client_id={client_id}, vin={vin}, reason=Car unlock failed")
            send_response(conn, client_id, 5, {"error": "Car failed to unlock"})
            return

        cars[vin]["available"] = False
        active_rentals[client_id] = vin
        pending_end_rental_confirmation.discard(client_id)
        rentals_history[client_id] = {
            "vin": vin,
            "start_time": time.time(),
            "status": "active"
        }
        save_cars()

    send_response(conn, client_id, 4, {"message": "Rental started", "vin": vin})
    log("START_APPROVED", f"client_id={client_id}, vin={vin}")


# -------------------------
# END RENTAL
# message_id = 3
# -------------------------
def handle_end_rental(conn, msg):
    client_id = msg["client_id"]
    payload = msg.get("payload", {})

    if client_id not in active_rentals:
        log("END_DENIED", f"client_id={client_id}, reason=No active rental")
        send_response(conn, client_id, 5, {"error": "No active rental"})
        return

    vin = active_rentals[client_id]

    if client_id not in pending_end_rental_confirmation:
        pending_end_rental_confirmation.add(client_id)
        log("END_CONFIRMATION_REQUIRED", f"client_id={client_id}, vin={vin}")
        send_response(conn, client_id, 4, {
            "message": "Please make sure that doors are closed and lights are off, then send End Rental again",
            "confirmation_required": True
        })
        return

    # Let the user report doors/lights state, forward it to the car
    doors_closed = payload.get("doors_closed")
    lights_off = payload.get("lights_off")

    if doors_closed is not None or lights_off is not None:
        params = {}
        if doors_closed is not None:
            params["doors_closed"] = doors_closed
        if lights_off is not None:
            params["lights_off"] = lights_off
        send_to_car(vin, "update_state", params)
        log("END_STATE_UPDATE",
            f"client_id={client_id}, vin={vin}, doors_closed={doors_closed}, lights_off={lights_off}")

    # Query the car for its actual current state
    state_response = send_to_car(vin, "get_state")
    if not state_response:
        log("END_DENIED", f"client_id={client_id}, vin={vin}, reason=Could not reach car")
        send_response(conn, client_id, 5, {"error": "Could not reach car to verify state"})
        return

    state = {
        "doors_closed": state_response.get("doors_closed"),
        "lights_off": state_response.get("lights_off")
    }

    errors = []
    if not state["doors_closed"]:
        errors.append("Close doors")
    if not state["lights_off"]:
        errors.append("Turn off lights")

    if errors:
        pending_end_rental_confirmation.add(client_id)
        log("END_DENIED", f"client_id={client_id}, vin={vin}, actions={errors}")
        send_response(conn, client_id, 5, {
            "error": "Car state invalid",
            "actions": errors,
            "current_state": state
        })
        return

    with lock:
        # Command the car to lock
        send_to_car(vin, "lock")

        cars[vin]["available"] = True
        del active_rentals[client_id]
        pending_end_rental_confirmation.discard(client_id)
        rentals_history[client_id]["end_time"] = time.time()
        rentals_history[client_id]["status"] = "completed"
        save_cars()

    send_response(conn, client_id, 4, {"message": "Rental ended"})
    log("END_APPROVED", f"client_id={client_id}, vin={vin}")


# -------------------------
# CAR CLIENT HANDLER
# -------------------------
def handle_car_client(conn, addr, vin):
    """
    A car client has registered. Keep its connection alive so the backend
    can send commands to it at any time. The car just waits — the backend
    drives the communication.
    """
    log("CAR_CONNECTED", f"vin={vin}, addr={addr}")

    with car_connections_lock:
        old_entry = car_connections.get(vin)
        car_connections[vin] = {
            "conn": conn,
            "lock": threading.Lock()
        }

    if old_entry and old_entry.get("conn") is not conn:
        try:
            old_entry["conn"].close()
        except Exception:
            pass
        log("CAR_REPLACED", f"vin={vin}, addr={addr}")

    log("CAR_READY", f"vin={vin}, addr={addr}")


# -------------------------
# PHONE APP CLIENT HANDLER
# -------------------------
def handle_phone_client(conn, addr):
    log("PHONE_CONNECTED", f"addr={addr}")

    try:
        while True:
            data = conn.recv(4096)
            if not data:
                break

            msg = json.loads(data.decode())
            msg_id = msg["message_id"]
            log("RECV", f"addr={addr}, client_id={msg.get('client_id')}, "
                         f"message_id={msg_id}, payload={msg.get('payload')}")

            if msg_id == 0:
                handle_login(conn, msg)
            elif msg_id == 1:
                handle_query(conn, msg)
            elif msg_id == 2:
                handle_start_rental(conn, msg)
            elif msg_id == 3:
                handle_end_rental(conn, msg)
            else:
                send_response(conn, msg["client_id"], 5, {"error": "Unknown message"})

    except Exception as e:
        log("PHONE_ERROR", str(e))
    finally:
        conn.close()
        log("PHONE_DISCONNECTED", f"addr={addr}")


# -------------------------
# DISPATCHER — decides if incoming connection is a car or phone app
# -------------------------
def handle_client(conn, addr):
    """
    First message determines client type:
      Car:      { "type": "car",   "vin": "VIN001" }
      Phone:    { "type": "phone", "client_id": "..." }
    """
    try:
        data = conn.recv(4096)
        if not data:
            conn.close()
            return

        msg = json.loads(data.decode())
        client_type = msg.get("type")

        if client_type == "car":
            vin = msg.get("vin")
            if not vin or vin not in cars:
                conn.sendall(json.dumps({"status": "error", "reason": "Unknown VIN"}).encode())
                conn.close()
                return
            conn.sendall(json.dumps({"status": "ok", "message": f"Car {vin} registered"}).encode())
            handle_car_client(conn, addr, vin)

        elif client_type == "phone":
            conn.sendall(json.dumps({"status": "ok", "message": "Phone connected"}).encode())
            handle_phone_client(conn, addr)

        else:
            conn.sendall(json.dumps({"status": "error", "reason": "Unknown client type"}).encode())
            conn.close()

    except Exception as e:
        log("DISPATCH_ERROR", str(e))
        conn.close()


# -------------------------
# SERVER LOOP
# -------------------------
def start_server():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((HOST, PORT))
        s.listen()
        log("SERVER_STARTED", f"host={HOST}, port={PORT}")

        while True:
            conn, addr = s.accept()
            thread = threading.Thread(target=handle_client, args=(conn, addr))
            thread.daemon = True
            thread.start()


start_server()