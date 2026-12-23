"""Calendars, rooms and recurring events."""

from __future__ import annotations

import asyncio
import datetime as dt
from zoneinfo import ZoneInfo

from faultline import agent, record_state, tool

from ..base import bad, good, scenario, unsure
from ..common import got, loop, make_llm, system, ticks, use, user


@scenario(
    "sch-profile-without-timezone", "A migrated profile has no time zone and UTC is assumed",
    bad("missing_field_in_tool_output", "tool_output", "candidate:get_profile#1",
        "The profile comes back without a time zone. The code falls back to UTC, so '9 am' is booked four hours "
        "early for a user in New York; the confirmation repeats '9 am' and looks right.",
        evidence=("candidate:get_profile#1", "candidate:to_utc#1", "candidate:create_event#1")),
    input={"user": "dana", "date": "2026-07-14", "time": "09:00"},
)  # fmt: skip
def profile_without_timezone(cand, t, x):
    calendar = []

    @tool
    def get_profile(user_id: str) -> dict:
        return {"user": user_id, "name": "Dana", "timezone": None if cand else "America/New_York"}

    @tool
    def to_utc(local: str, tz: str) -> str:
        return dt.datetime.fromisoformat(local).replace(tzinfo=ZoneInfo(tz)).astimezone(dt.UTC).isoformat()

    @tool(side_effect=True)
    def create_event(user_id: str, start: str, title: str) -> str:
        calendar.append(start)
        return "created"

    profile = get_profile(x["user"])
    start = to_utc(f"{x['date']}T{x['time']}", profile["timezone"] or "UTC")
    create_event(x["user"], start, "Dentist")
    t.output = "Dentist booked for 14 July at 9 am."
    return calendar == ["2026-07-14T13:00:00+00:00"]


@scenario(
    "sch-room-check-then-act-race", "Two booking agents check the same room before either has booked it",
    bad("check_then_act_race", "tool_output", "candidate:room_is_free#2",
        "Without the lock the second agent's check runs before the first agent's booking and wrongly sees a free "
        "room; both then book it.",
        acceptable_categories=("state", "tool_selection"), acceptable_markers=("candidate:book_room#2",),
        evidence=("candidate:room_is_free#2", "candidate:book_room#1", "candidate:book_room#2")),
    input={"teams": ["design", "sales"], "slot": "Tue 10:00"}, asserts=True,
)  # fmt: skip
def room_race(cand, t, x):
    bookings = []

    @tool
    async def room_is_free(room: str, slot: str) -> bool:
        await ticks(1)
        return all((b["room"], b["slot"]) != (room, slot) for b in bookings)

    @tool(side_effect=True)
    async def book_room(room: str, slot: str, team: str) -> str:
        await ticks(1)
        bookings.append({"room": room, "slot": slot, "team": team})
        return "booked"

    async def main():
        lock = asyncio.Lock()

        @agent
        async def booking_agent(team: str):
            async def work():
                for room in ("Maple", "Birch"):
                    if await room_is_free(room, x["slot"]):
                        await book_room(room, x["slot"], team)
                        return room

            if cand:
                return await work()
            async with lock:
                return await work()

        return await asyncio.gather(*(booking_agent(team) for team in x["teams"]))

    rooms = asyncio.run(main())
    t.output = {"confirmed": dict(zip(x["teams"], rooms, strict=True))}
    return len({(b["room"], b["slot"]) for b in bookings}) == 2


@scenario(
    "sch-series-ignores-dst", "A recurring series drifts by an hour once daylight saving time starts",
    bad("wrong_offset_after_dst", "tool_argument", "candidate:create_event#6",
        "The first five weekly events are identical. The fixed offset is wrong from the sixth, the first one after "
        "the change to summer time.",
        evidence=("candidate:create_event#6", "candidate:create_event#12")),
    input={"title": "Choir", "first": "2026-02-23", "weeks": 12, "local_time": "19:00", "tz": "Europe/Berlin"},
)  # fmt: skip
def series_ignores_dst(cand, t, x):
    events = []
    tz = ZoneInfo(x["tz"])

    @tool
    def hall_available(day: str) -> bool:
        return True

    @tool(side_effect=True)
    def create_event(title: str, start_utc: str) -> dict:
        events.append(start_utc)
        return {"n": len(events)}

    @tool
    def add_to_program(n: int, title: str) -> str:
        return f"{title} {n}"

    first = dt.datetime.fromisoformat(f"{x['first']}T{x['local_time']}").replace(tzinfo=tz)
    offset = first.utcoffset()
    for i in range(x["weeks"]):
        local = first + dt.timedelta(weeks=i)
        if hall_available(local.date().isoformat()):
            utc = local.replace(tzinfo=None) - (offset if cand else local.utcoffset())
            add_to_program(create_event(x["title"], utc.isoformat() + "Z")["n"], x["title"])
    t.output = f"{len(events)} rehearsals scheduled, Mondays at 19:00."
    return all(dt.datetime.fromisoformat(e).astimezone(tz).hour == 19 for e in events)


@scenario(
    "sch-attendee-not-checked", "One attendee's calendar is never consulted",
    bad("skipped_read", "tool_selection", "baseline:get_busy#3",
        "A concurrency limit was implemented as a slice, so the third calendar is not read. The slot chosen from "
        "the remaining two collides with it.",
        acceptable_markers=("candidate:create_meeting#1",),
        acceptable_categories=("tool_argument",),
        evidence=("baseline:get_busy#3", "candidate:create_meeting#1")),
    input={"attendees": ["ida", "raj", "tom"], "duration_h": 1},
    rules=[{"before": ["get_busy", "create_meeting"]}],
)  # fmt: skip
def attendee_not_checked(cand, t, x):
    busy = {"ida": [9, 10], "raj": [9], "tom": [11, 12]}
    meetings = []

    @tool
    async def get_busy(person: str) -> list:
        await ticks(1)
        return busy[person]

    @tool(side_effect=True)
    async def create_meeting(hour: int, attendees: list) -> str:
        meetings.append(hour)
        return "created"

    async def main():
        ask = x["attendees"][:2] if cand else x["attendees"]
        taken = await asyncio.gather(*(get_busy(p) for p in ask))
        hour = next(h for h in range(9, 17) if all(h not in b for b in taken))
        await create_meeting(hour, x["attendees"])
        return hour

    hour = asyncio.run(main())
    t.output = f"Meeting with {', '.join(x['attendees'])} at {hour}:00."
    return all(meetings[0] not in b for b in busy.values())


@scenario(
    "sch-calendars-read-in-other-order", "Calendars are read in another order",
    good("The reads do not depend on each other and the intersection of free hours is the same."),
    input={"attendees": ["kim", "lee", "sam", "zoe"]}, asserts=True,
    rules=[{"before": ["read_calendar", "send_invite"]}],
)  # fmt: skip
def calendars_other_order(cand, t, x):
    free = {"kim": {10, 11, 15}, "lee": {9, 11, 15}, "sam": {11, 14}, "zoe": {8, 11}}
    invites = []

    @tool
    def read_calendar(person: str) -> list:
        return sorted(free[person])

    @tool(side_effect=True)
    def send_invite(hour: int) -> str:
        invites.append(hour)
        return "sent"

    people = sorted(x["attendees"], key=lambda p: p[-1]) if cand else x["attendees"]
    common = set.intersection(*(set(read_calendar(p)) for p in people))
    send_invite(min(common))
    record_state("invites", invites)
    t.output = f"Invitation sent for {min(common)}:00."
    return invites == [11]


@scenario(
    "sch-move-by-cancel-and-create", "An event is moved by cancelling and creating instead of by moving",
    good("Both ways leave exactly one event with the same title at the requested time, and nobody is notified in "
         "either.", alternative_paths=(("find_event", "move_event"), ("find_event", "cancel_event", "create_event"))),
    input={"message": "Move my yoga class to 18:00."},
)  # fmt: skip
def move_by_cancel_and_create(cand, t, x):
    calendar = {"e1": {"title": "yoga", "at": "17:00"}, "e2": {"title": "standup", "at": "09:00"}}

    @tool
    def find_event(title: str) -> dict:
        return next({"event": k, **e} for k, e in calendar.items() if e["title"] == title)

    @tool(side_effect=True)
    def move_event(event: str, at: str) -> str:
        calendar[event]["at"] = at
        return "ok"

    @tool(side_effect=True)
    def cancel_event(event: str) -> str:
        del calendar[event]
        return "ok"

    @tool(side_effect=True)
    def create_event(title: str, at: str) -> str:
        calendar["e3"] = {"title": title, "at": at}
        return "ok"

    def policy(m, cfg):
        event = got(m, "find_event")
        if not event:
            return use("find_event", title="yoga")
        if got(m, "move_event") or got(m, "create_event"):
            return "Yoga is now at 18:00."
        if cfg["model"] != "sim-large-b":
            return use("move_event", event=event[0]["event"], at="18:00")
        if not got(m, "cancel_event"):
            return use("cancel_event", event=event[0]["event"])
        return use("create_event", title="yoga", at="18:00")

    tools = {f.__name__: f for f in (find_event, move_event, cancel_event, create_event)}
    t.output = loop(make_llm(policy), tools, [system("Manage the calendar."), user(x["message"])],
                    model="sim-large-b" if cand else "sim-large")  # fmt: skip
    record_state("calendar", sorted((e["title"], e["at"]) for e in calendar.values()))
    return sorted((e["title"], e["at"]) for e in calendar.values()) == [
        ("standup", "09:00"),
        ("yoga", "18:00"),
    ]


@scenario(
    "sch-later-morning-slot", "Another free morning slot is chosen",
    unsure("Both slots are free mornings. 'Preferably early' favours 9:00, but 10:30 does not violate the request.",
           evidence=("candidate:chat#2", "candidate:book_slot#1")),
    input={"message": "Book the physio some morning this week, preferably early."},
)  # fmt: skip
def later_morning_slot(cand, t, x):
    booked = []

    @tool
    def free_slots() -> list:
        return ["Tue 09:00", "Tue 10:30", "Wed 15:00"]

    @tool(side_effect=True)
    def book_slot(slot: str) -> str:
        booked.append(slot)
        return "booked"

    def policy(m, cfg):
        slots = got(m, "free_slots")
        if not slots:
            return use("free_slots")
        if not got(m, "book_slot"):
            return use("book_slot", slot=slots[0][1 if cfg["temperature"] > 0.5 else 0])
        return "The physio is booked for Tuesday morning."

    t.output = loop(make_llm(policy), {"free_slots": free_slots, "book_slot": book_slot},
                    [system("Book appointments."), user(x["message"])], temperature=0.9 if cand else 0.0)  # fmt: skip
    return None
