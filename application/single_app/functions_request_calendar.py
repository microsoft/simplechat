# functions_request_calendar.py
"""The calendar facts a planner is given about the moment a request was made.

Turning "this week", "Monday" or "yesterday" into dates needs today's weekday and the bounds of
the week in the user's own time zone. A planner given only a UTC timestamp counted them out
itself and got them wrong in a real run: on Friday 4 December 2026 it took "this week" to start
on "Monday, December 1, 2026", which was a Tuesday, and searched the mail from there. From
0.261.560 the facts are computed here and handed to the planner as data.

Standard library only, so the planner's context stays cheap to build and to load in tests.
"""

from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REQUEST_CALENDAR_DEFAULT_TIME_ZONE = 'UTC'
# Fixed English names, so the facts never depend on the server's locale.
WEEKDAY_NAMES = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
# The weeks named around today. A week runs Monday to Sunday (ISO 8601).
REQUEST_CALENDAR_WEEKS = (('previous', -1), ('current', 0), ('next', 1))


def request_calendar(time_zone, now):
    """Today's date and weekday, and the dates of three weeks around it, in the user's zone.

    ``time_zone`` is the turn's validated IANA name, or None when the request did not carry
    one; ``now`` is an aware datetime. Returns, for example, for 15:45 UTC on 4 December 2026
    in America/New_York::

        {'time_zone': 'America/New_York', 'now': '2026-12-04T10:45-05:00',
         'today': {'date': '2026-12-04', 'weekday': 'Friday'},
         'weeks': {'previous': {'Monday': '2026-11-23', ..., 'Sunday': '2026-11-29'},
                   'current': {'Monday': '2026-11-30', ..., 'Sunday': '2026-12-06'},
                   'next': {'Monday': '2026-12-07', ..., 'Sunday': '2026-12-13'}}}

    ``time_zone`` names the zone the dates were computed in, so it is UTC whenever the turn
    has no zone the server can load. Never raises for a zone name: loading one that names a
    folder of zones ("America") or is too long for a file name raises an OSError on Windows.
    """
    zone_name = time_zone if isinstance(time_zone, str) and time_zone else REQUEST_CALENDAR_DEFAULT_TIME_ZONE
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        zone_name = REQUEST_CALENDAR_DEFAULT_TIME_ZONE
        zone = ZoneInfo(zone_name)
    local = now.astimezone(zone)
    today = local.date()
    monday = today - timedelta(days=today.weekday())
    return {
        'time_zone': zone_name,
        'now': local.isoformat(timespec='minutes'),
        'today': {'date': today.isoformat(), 'weekday': WEEKDAY_NAMES[today.weekday()]},
        'weeks': {
            name: {
                weekday: (monday + timedelta(weeks=offset, days=index)).isoformat()
                for index, weekday in enumerate(WEEKDAY_NAMES)
            }
            for name, offset in REQUEST_CALENDAR_WEEKS
        },
    }
