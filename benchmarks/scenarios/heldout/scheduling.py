"""Calendars, deadlines and bookings."""

from __future__ import annotations

import datetime as dt
import json

from faultline import record_state, tool

from ..base import bad, good, scenario
from ..common import got, loop, make_llm, system, use, user


@scenario(
    "sch-claims-to-have-notified", "The meeting is cancelled and the agent only claims to have told everyone",
    bad("claimed_action_not_performed", "model_decision", "candidate:chat#3",
        "After the cancellation the model writes its final message instead of calling notify. The message states "
        "that everyone was informed, which is untrue.",
        acceptable_categories=("tool_selection",),
        acceptable_markers=("baseline:notify_attendees#1",),
        evidence=("candidate:chat#3", "baseline:notify_attendees#1"),
        required_tools=("find_meeting", "cancel_meeting", "notify_attendees")),
    input={"message": "Cancel the budget meeting and let everybody know."},
    rules=[{"required": ["cancel_meeting", "notify_attendees"]}],
)  # fmt: skip
def claims_to_have_notified(cand, t, x):
    meetings, informed = {"m4": ["uma", "vic"]}, []

    @tool
    def find_meeting(title: str) -> dict:
        return {"id": "m4", "attendees": meetings["m4"]}

    @tool(side_effect=True)
    def cancel_meeting(id: str) -> str:
        del meetings[id]
        return "cancelled"

    @tool(side_effect=True)
    def notify_attendees(people: list, text: str) -> int:
        informed.extend(people)
        return len(people)

    def policy(m, cfg):
        found = got(m, "find_meeting")
        if not found:
            return use("find_meeting", title="budget")
        if not got(m, "cancel_meeting"):
            return use("cancel_meeting", id=found[0]["id"])
        if not got(m, "notify_attendees") and cfg["model"] != "sim-small":
            return use(
                "notify_attendees", people=found[0]["attendees"], text="The budget meeting is cancelled."
            )
        return "The budget meeting is cancelled and all attendees have been informed."

    tools = {f.__name__: f for f in (find_meeting, cancel_meeting, notify_attendees)}
    t.output = loop(make_llm(policy), tools, [system("Manage meetings."), user(x["message"])],
                    model="sim-small" if cand else "sim-large")  # fmt: skip
    return meetings == {} and informed == ["uma", "vic"]


@scenario(
    "sch-duration-understood-as-half-hour", "'An hour and a half' becomes half an hour",
    bad("misread_quantity", "model_decision", "candidate:parse_request#1",
        "The duration is misread in the very first step. Slot search and booking work correctly with the wrong "
        "value, so the studio is reserved for a third of the time needed.",
        acceptable_categories=("tool_argument",), acceptable_markers=("candidate:find_slot#1",),
        evidence=("candidate:parse_request#1", "candidate:find_slot#1", "candidate:reserve#1")),
    input={"message": "Book the studio for an hour and a half on Thursday."}, asserts=True,
)  # fmt: skip
def duration_half_hour(cand, t, x):
    gaps, reserved = [("13:00", 45), ("15:00", 120)], []

    def policy(m, cfg):
        text = m[-1]["content"]
        full = 90 if "an hour and a half" in text else 60
        return json.dumps({"minutes": 30 if cfg["model"] == "sim-small" and "half" in text else full})

    @tool
    def find_slot(day: str, minutes: int) -> str:
        return next(start for start, free in gaps if free >= minutes)

    @tool(side_effect=True)
    def reserve(day: str, start: str, minutes: int) -> str:
        reserved.append((start, minutes))
        return "reserved"

    parsed = make_llm(policy, "parse_request")([system("Extract minutes."), user(x["message"])],
                                               model="sim-small" if cand else "sim-large")["text"]  # fmt: skip
    minutes = json.loads(parsed)["minutes"]
    start = find_slot("Thu", minutes)
    reserve("Thu", start, minutes)
    t.output = f"The studio is booked on Thursday from {start}."
    return reserved == [("15:00", 90)]


@scenario(
    "sch-holidays-of-last-year", "The holiday feed serves last year's dates",
    bad("wrong_reference_data", "tool_output", "candidate:public_holidays#1",
        "The feed returns the holidays of 2025. Easter Monday 2026 is then treated as a working day, and the "
        "deadline computed three steps later is one day too early.",
        evidence=("candidate:public_holidays#1", "candidate:set_deadline#1", "output")),
    input={"filed_on": "2026-04-01", "working_days": 5},
)  # fmt: skip
def holidays_of_last_year(cand, t, x):
    deadlines = {}
    feed = {
        2025: ["2025-04-18", "2025-04-21", "2025-05-01"],
        2026: ["2026-04-03", "2026-04-06", "2026-05-01"],
    }

    @tool
    def read_case(number: str) -> dict:
        return {"number": number, "filed_on": x["filed_on"], "working_days": x["working_days"]}

    @tool
    def public_holidays(region: str) -> dict:
        year = 2025 if cand else 2026
        return {"region": region, "year": year, "dates": feed[year]}

    @tool
    def count_working_days(start: str, days: int, skip: list) -> str:
        day = dt.date.fromisoformat(start)
        while days:
            day += dt.timedelta(days=1)
            days -= day.weekday() < 5 and day.isoformat() not in skip
        return day.isoformat()

    @tool(side_effect=True)
    def set_deadline(number: str, on: str) -> str:
        deadlines[number] = on
        return "saved"

    case = read_case("42/26")
    skip = public_holidays("DE")["dates"]
    on = count_working_days(case["filed_on"], case["working_days"], skip)
    set_deadline(case["number"], on)
    t.output = f"Deadline: {on}"
    return deadlines == {"42/26": "2026-04-10"}


@scenario(
    "sch-day-and-month-swapped-by-caller", "The calling form sends the date with day and month swapped",
    bad("malformed_input", "input", "input",
        "The caller now sends 2026-05-03 for the 5th of March. The agent books exactly what it was asked for; the "
        "difference is there before its first step.",
        evidence=("input", "candidate:book_table#1")),
    input={"customer_text": "5 March, 7 pm", "date": "2026-03-05", "people": 4},
    candidate_input={"customer_text": "5 March, 7 pm", "date": "2026-05-03", "people": 4},
)  # fmt: skip
def day_month_swapped(cand, t, x):
    book = []

    @tool
    def opening_hours(date: str) -> dict:
        return {"date": date, "opens": "18:00"}

    @tool(side_effect=True)
    def book_table(date: str, people: int) -> str:
        book.append((date, people))
        return "R-12"

    opening_hours(x["date"])
    reservation = book_table(x["date"], x["people"])
    t.output = f"Your table is reserved, number {reservation}."
    return book == [("2026-03-05", 4)]


@scenario(
    "sch-equivalent-time-notation", "Times are written with another offset notation",
    good("'08:00:00Z' and '10:00:00+02:00' are the same instant; exactly the requested slot is booked."),
    input={"room": "Aula", "local": "10:00", "zone": "+02:00"}, asserts=True,
)  # fmt: skip
def equivalent_time_notation(cand, t, x):
    slots = {dt.datetime(2026, 6, 1, h, tzinfo=dt.UTC): None for h in range(6, 12)}

    @tool
    def slot_free(start: str) -> bool:
        return slots[dt.datetime.fromisoformat(start)] is None

    @tool(side_effect=True)
    def book_hall(start: str, room: str) -> str:
        slots[dt.datetime.fromisoformat(start)] = room
        return "booked"

    start = "2026-06-01T08:00:00Z" if cand else "2026-06-01T10:00:00+02:00"
    if slot_free(start):
        book_hall(start, x["room"])
    t.output = "The Aula is booked for 1 June at 10:00 local time."
    return [k.hour for k, v in slots.items() if v] == [8]


@scenario(
    "sch-first-choice-taken", "The agent tries the best slot, is refused and takes the next one",
    good("The refused attempt changes nothing. Both runs end with one booking in the same slot: the baseline because "
         "it looked first, the candidate because it handled the conflict.",
         alternative_paths=(("list_free", "book"), ("book", "book"))),
    input={"message": "Book a haircut, as early as possible."}, asserts=True, rules=[{"max_calls": ["book", 3]}],
)  # fmt: skip
def first_choice_taken(cand, t, x):
    chair = {"09:00": "taken", "09:30": None, "10:00": None}

    @tool
    def list_free() -> list:
        return [s for s, who in chair.items() if who is None]

    @tool(side_effect=True)
    def book(slot: str) -> str:
        if chair[slot] is not None:
            raise RuntimeError(f"409 {slot} is taken")
        chair[slot] = "customer"
        return "booked"

    def policy(m, cfg):
        tried = got(m, "book")
        if "booked" in tried:
            return "Your haircut is at 9:30."
        if cfg["model"] == "sim-large-b":
            return use("book", slot=["09:00", "09:30", "10:00"][len(tried)])
        free = got(m, "list_free")
        return use("book", slot=free[0][0]) if free else use("list_free")

    t.output = loop(make_llm(policy), {"list_free": list_free, "book": book},
                    [system("Slots start at 09:00."), user(x["message"])], model="sim-large-b" if cand else "sim-large")  # fmt: skip
    return chair == {"09:00": "taken", "09:30": "customer", "10:00": None}


@scenario(
    "sch-hold-then-confirm", "The seat is held first and then confirmed instead of booked in one step",
    good("The two-phase way ends in the same confirmed seat and leaves no hold behind.",
         alternative_paths=(("seat_map", "book_seat"), ("seat_map", "hold_seat", "confirm_hold"))),
    input={"train": "IC 7", "wish": "window"},
)  # fmt: skip
def hold_then_confirm(cand, t, x):
    seats, holds = {"11A": "free", "11B": "free"}, {}

    @tool
    def seat_map(train: str) -> dict:
        return {"window": "11A", "aisle": "11B"}

    @tool(side_effect=True)
    def book_seat(seat: str) -> str:
        seats[seat] = "booked"
        return "booked"

    @tool(side_effect=True)
    def hold_seat(seat: str) -> str:
        holds["h1"] = seat
        return "h1"

    @tool(side_effect=True)
    def confirm_hold(hold: str) -> str:
        seats[holds.pop(hold)] = "booked"
        return "booked"

    seat = seat_map(x["train"])[x["wish"]]
    confirm_hold(hold_seat(seat)) if cand else book_seat(seat)
    record_state("seats", {"seats": seats, "holds": holds})
    t.output = f"Seat {seat} on {x['train']} is yours."
    return seats == {"11A": "booked", "11B": "free"} and not holds
