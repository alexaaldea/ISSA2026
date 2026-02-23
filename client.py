import socket
import json
import uuid

HOST = "127.0.0.1"
PORT = 65432

client_id = f"client-{uuid.uuid4().hex[:8]}"


def parse_bool_input(text):
    return text.strip().lower() in ["yes", "y", "true", "1"]


def ask_age():
    while True:
        raw = input("Age: ").strip()
        if raw.isdigit():
            return int(raw)
        print("Please enter a valid integer age.")


def ask_location():
    locations = ["City Center", "Airport", "Train Station"]
    print("Choose your location:")
    for idx, value in enumerate(locations, start=1):
        print(f"  {idx}. {value}")
    while True:
        choice = input("Location number: ").strip()
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(locations):
                return locations[index - 1]
        print("Invalid selection. Choose 1, 2, or 3.")


def print_relevant_response(response):
    payload = response.get("payload", {})
    message_id = response.get("message_id")

    if message_id == 5:
        error = payload.get("error", "Operation failed")
        print(f"Error: {error}")
        current_state = payload.get("current_state")
        if isinstance(current_state, dict):
            doors_closed = current_state.get("doors_closed")
            lights_off = current_state.get("lights_off")
            print(f"Current car state: doors_closed={doors_closed}, lights_off={lights_off}")
        actions = payload.get("actions", [])
        if actions:
            print("Recommended actions:")
            for action in actions:
                print(f"- {action}")
        return

    message = payload.get("message")
    if message:
        print(message)

    cars = payload.get("cars")
    if isinstance(cars, list):
        if not cars:
            print("No cars available near your location.")
        else:
            print("Cars available:")
            for idx, car in enumerate(cars, start=1):
                print(f"  {idx}. VIN={car.get('vin')} | Location={car.get('location')}")


def send(sock, message_id, payload):
    msg = {
        "client_id": client_id,
        "message_id": message_id,
        "payload": payload
    }
    sock.sendall(json.dumps(msg).encode())
    response_raw = sock.recv(4096)
    try:
        response = json.loads(response_raw.decode())
        print_relevant_response(response)
        return response
    except json.JSONDecodeError:
        print("Received invalid response from server.")
        return None


def login(sock, state):
    name = input("Name: ")
    license_num = input("License: ")
    age = ask_age()
    payment = input("Payment valid (yes/no): ")
    location = ask_location()

    response = send(sock, 0, {
        "name": name,
        "license": license_num,
        "age": age,
        "payment_valid": parse_bool_input(payment),
        "location": location
    })

    if response and response.get("message_id") == 4:
        state["logged_in"] = True


def query(sock, state):
    response = send(sock, 1, {})
    if not response or response.get("message_id") != 4:
        return
    cars = response.get("payload", {}).get("cars", [])
    state["last_cars"] = cars


def start_rental(sock, state):
    vin = ""

    if state["last_cars"]:
        print("Select a car from last query results or type a VIN manually.")
        for idx, car in enumerate(state["last_cars"], start=1):
            print(f"  {idx}. {car.get('vin')} ({car.get('location')})")

        selection = input("Car number or VIN: ").strip()

        if selection.isdigit():
            index = int(selection)
            if 1 <= index <= len(state["last_cars"]):
                vin = state["last_cars"][index - 1]["vin"]
            else:
                print("Invalid car number.")
                return
        else:
            vin = selection
    else:
        vin = input("VIN: ").strip()

    if not vin:
        print("VIN cannot be empty.")
        return

    response = send(sock, 2, {"vin": vin})

    if response and response.get("message_id") == 4:
        state["active_vin"] = response.get("payload", {}).get("vin")
        state["end_confirmation_pending"] = False


def end_rental(sock, state):
    payload = {}

    if state["end_confirmation_pending"]:
        print("Confirm car state before ending rental:")
        doors = input("Are doors closed? (yes/no): ")
        lights = input("Are exterior lights off? (yes/no): ")
        payload = {
            "doors_closed": parse_bool_input(doors),
            "lights_off": parse_bool_input(lights)
        }

    response = send(sock, 3, payload)

    if not response:
        return

    message_id = response.get("message_id")
    response_payload = response.get("payload", {})

    if message_id == 4:
        if response_payload.get("confirmation_required"):
            state["end_confirmation_pending"] = True
        if response_payload.get("message") == "Rental ended":
            state["active_vin"] = None
            state["end_confirmation_pending"] = False

    elif response_payload.get("error") == "No active rental":
        state["end_confirmation_pending"] = False


def print_menu(state):
    print("\n====== CarSharing App ======")
    print(f"Logged in: {'yes' if state['logged_in'] else 'no'}")
    print(f"Active rental VIN: {state['active_vin'] if state['active_vin'] else '-'}")
    print("----------------------------")
    print("1 Login")
    print("2 Query Cars")
    print("3 Start Rental")
    print("4 End Rental")
    print("5 Exit")


with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    state = {
        "logged_in": False,
        "last_cars": [],
        "active_vin": None,
        "end_confirmation_pending": False
    }

    s.connect((HOST, PORT))

    # Handshake: identify as a phone app client
    handshake = {"type": "phone", "client_id": client_id}
    s.sendall(json.dumps(handshake).encode())

    ack_raw = s.recv(4096)
    ack = json.loads(ack_raw.decode())
    if ack.get("status") != "ok":
        print(f"Failed to connect: {ack.get('reason')}")
        exit(1)

    print("Connected to server.")

    while True:
        print_menu(state)
        c = input("> ")

        if c == "1":
            login(s, state)
        elif c == "2":
            query(s, state)
        elif c == "3":
            start_rental(s, state)
        elif c == "4":
            end_rental(s, state)
        elif c == "5":
            print("Exiting client.")
            break
        else:
            print("Invalid option. Please choose 1-5.")