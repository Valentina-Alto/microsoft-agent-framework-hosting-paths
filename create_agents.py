"""create_agents.py - Register travel-agency agents in Azure AI Foundry."""

import os
import json
import uuid
from typing import Annotated

from agent_framework import tool
from azure.identity import AzureCliCredential
from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import FunctionTool, PromptAgentDefinition

try:
    from dotenv import load_dotenv
    load_dotenv(override=True)
except ImportError:
    pass


@tool
def search_flights(
    origin: Annotated[str, "Departure city"],
    destination: Annotated[str, "Destination city"],
    date: Annotated[str, "Travel date (YYYY-MM-DD)"],
) -> str:
    """Search available flights between two cities on a given date."""
    flights = [
        {"id": "FL-1001", "airline": "SkyWings",          "depart": "08:30", "arrive": "12:45",   "stops": 0, "price": "$425"},
        {"id": "FL-2002", "airline": "TransAtlantic Air", "depart": "13:15", "arrive": "17:30",   "stops": 0, "price": "$389"},
        {"id": "FL-3003", "airline": "BudgetJet",         "depart": "22:00", "arrive": "06:15+1", "stops": 1, "price": "$275"},
    ]
    return json.dumps({"from": origin, "to": destination, "date": date, "flights": flights}, indent=2)


@tool
def book_flight(
    flight_id: Annotated[str, "Flight ID to book (e.g. FL-1001)"],
    passenger_name: Annotated[str, "Passenger full name"],
) -> str:
    """Book a specific flight for a passenger. Returns confirmation."""
    code = "BK-" + uuid.uuid4().hex[:8].upper()
    return (
        f"Flight {flight_id} booked for {passenger_name}.\n"
        f"Confirmation Code: {code}\n"
        f"E-ticket will be sent to the passenger's email."
    )


@tool
def search_hotels(
    city: Annotated[str, "City name"],
    checkin: Annotated[str, "Check-in date (YYYY-MM-DD)"],
    checkout: Annotated[str, "Check-out date (YYYY-MM-DD)"],
) -> str:
    """Search available hotels in a city for the specified dates."""
    hotels = [
        {"id": "HT-1001", "name": "Le Grand Palace",     "stars": 5, "rating": "9.2/10", "price": "$320/night"},
        {"id": "HT-2002", "name": "City Boutique Hotel", "stars": 4, "rating": "8.7/10", "price": "$185/night"},
        {"id": "HT-3003", "name": "Comfort Inn Express", "stars": 3, "rating": "7.9/10", "price": "$95/night"},
    ]
    return json.dumps({"city": city, "checkin": checkin, "checkout": checkout, "hotels": hotels}, indent=2)


@tool
def book_hotel(
    hotel_id: Annotated[str, "Hotel ID to book (e.g. HT-1001)"],
    guest_name: Annotated[str, "Guest full name"],
    nights: Annotated[int, "Number of nights"],
) -> str:
    """Book a hotel room. Returns confirmation."""
    code = "HB-" + uuid.uuid4().hex[:8].upper()
    return (
        f"Hotel {hotel_id} booked for {guest_name} ({nights} night(s)).\n"
        f"Confirmation Code: {code}\n"
        f"Booking details sent to email."
    )



FOUNDRY_TOOLS = {
    "search_flights": FunctionTool(
        name="search_flights",
        description="Search available flights between two cities on a given date.",
        parameters={
            "type": "object",
            "properties": {
                "origin":      {"type": "string", "description": "Departure city"},
                "destination": {"type": "string", "description": "Destination city"},
                "date":        {"type": "string", "description": "Travel date (YYYY-MM-DD)"},
            },
            "required": ["origin", "destination", "date"],
        },
    ),
    "book_flight": FunctionTool(
        name="book_flight",
        description="Book a specific flight for a passenger. Returns confirmation.",
        parameters={
            "type": "object",
            "properties": {
                "flight_id":      {"type": "string", "description": "Flight ID to book (e.g. FL-1001)"},
                "passenger_name": {"type": "string", "description": "Passenger full name"},
            },
            "required": ["flight_id", "passenger_name"],
        },
    ),
    "search_hotels": FunctionTool(
        name="search_hotels",
        description="Search available hotels in a city for the specified dates.",
        parameters={
            "type": "object",
            "properties": {
                "city":     {"type": "string", "description": "City name"},
                "checkin":  {"type": "string", "description": "Check-in date (YYYY-MM-DD)"},
                "checkout": {"type": "string", "description": "Check-out date (YYYY-MM-DD)"},
            },
            "required": ["city", "checkin", "checkout"],
        },
    ),
    "book_hotel": FunctionTool(
        name="book_hotel",
        description="Book a hotel room. Returns confirmation.",
        parameters={
            "type": "object",
            "properties": {
                "hotel_id":   {"type": "string",  "description": "Hotel ID to book (e.g. HT-1001)"},
                "guest_name": {"type": "string",  "description": "Guest full name"},
                "nights":     {"type": "integer", "description": "Number of nights"},
            },
            "required": ["hotel_id", "guest_name", "nights"],
        },
    ),
    "handoff_to_flight_agent": FunctionTool(
        name="handoff_to_flight_agent",
        description="Handoff to the flight_agent agent.",
        parameters={"type": "object", "properties": {}},
    ),
    "handoff_to_hotel_agent": FunctionTool(
        name="handoff_to_hotel_agent",
        description="Handoff to the hotel_agent agent.",
        parameters={"type": "object", "properties": {}},
    ),
    "handoff_to_triage_agent": FunctionTool(
        name="handoff_to_triage_agent",
        description="Handoff to the triage_agent agent.",
        parameters={"type": "object", "properties": {}},
    ),
}



AGENT_DEFS = {
    "triage-agent": {
        "instructions": (
            "You are the Travel Concierge - the friendly front-desk coordinator of a premium travel agency.\n\n"
            "Your responsibilities:\n"
            "1. Greet the customer warmly and understand their travel needs.\n"
            "2. Route to the right specialist ONLY when the customer explicitly asks:\n"
            "   - Flight requests -> hand off to flight_agent\n"
            "   - Hotel requests  -> hand off to hotel_agent\n"
            "3. Do NOT proactively offer or route to additional services.\n"
            "   Wait for the customer to ask before routing.\n"
            "4. After a specialist finishes, summarize what was done and ask if\n"
            "   the customer needs anything else.\n\n"
            "IMPORTANT: Only hand off when the customer EXPLICITLY requests a service.\n"
            "Keep responses concise and professional."
        ),
        "description":   "Travel concierge that greets customers and routes to specialists.",
        "local_name":    "triage_agent",
        "tools":         [],
        "foundry_tools": [
            FOUNDRY_TOOLS["handoff_to_flight_agent"],
            FOUNDRY_TOOLS["handoff_to_hotel_agent"],
        ],
    },

    "flight-agent": {
        "instructions": (
            "You are a Flight Booking Specialist.\n\n"
            "1. Use search_flights to find available flights.\n"
            "2. Present options clearly with airline, times, stops, and price.\n"
            "3. Help the customer choose and use book_flight to confirm.\n"
            "4. After completing your task, hand off back to triage_agent.\n\n"
            "Do NOT hand off to any other specialist. Only hand off back to triage_agent.\n"
            "If dates or cities are missing, ask the customer."
        ),
        "description":   "Flight search and booking specialist.",
        "local_name":    "flight_agent",
        "tools":         [search_flights, book_flight],
        "foundry_tools": [
            FOUNDRY_TOOLS["search_flights"],
            FOUNDRY_TOOLS["book_flight"],
            FOUNDRY_TOOLS["handoff_to_triage_agent"],
        ],
    },

    "hotel-agent": {
        "instructions": (
            "You are a Hotel Booking Specialist.\n\n"
            "1. Use search_hotels to find available hotels.\n"
            "2. Present options with name, stars, rating, price, and amenities.\n"
            "3. Help the customer choose and use book_hotel to confirm.\n"
            "4. After completing your task, hand off back to triage_agent.\n\n"
            "Do NOT hand off to any other specialist. Only hand off back to triage_agent.\n"
            "If dates or city are missing, ask."
        ),
        "description":   "Hotel search and booking specialist.",
        "local_name":    "hotel_agent",
        "tools":         [search_hotels, book_hotel],
        "foundry_tools": [
            FOUNDRY_TOOLS["search_hotels"],
            FOUNDRY_TOOLS["book_hotel"],
            FOUNDRY_TOOLS["handoff_to_triage_agent"],
        ],
    },
}


def register_agents_in_foundry():
    """Create / update the 3 travel-agency agents in Azure AI Foundry via SDK."""
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    model    = os.environ.get("FOUNDRY_MODEL", "gpt-4o")
    credential = AzureCliCredential()

    project = AIProjectClient(endpoint=endpoint, credential=credential)

    print(f"\nRegistering agents in Foundry ({endpoint})...\n")

    for agent_name, defn in AGENT_DEFS.items():
        prompt_def = PromptAgentDefinition(
            model=model,
            instructions=defn["instructions"],
            tools=defn["foundry_tools"],
        )
        try:
            result = project.agents.create_version(
                agent_name=agent_name,
                definition=prompt_def,
                description=defn["description"],
                metadata={"source": "travel-agency-app", "kind": "prompt"},
            )
            print(f"  OK '{agent_name}' registered  (version: {result.version})")
        except Exception as exc:
            print(f"  WARN Could not register '{agent_name}': {exc}")

    project.close()
    print("\nDone! Agents are now visible in the Foundry portal.\n")


if __name__ == "__main__":
    register_agents_in_foundry()

