#!/usr/bin/env python3
"""Push a sub-20 5K training session to Garmin Connect (and optionally your watch).

Setup (once):
    pip install "garminconnect[workout]"

Run:
    python garmin/sub20_5k.py --email you@example.com                 # create the workout
    python garmin/sub20_5k.py --email you@example.com --date 2026-11-06 --push
    python garmin/sub20_5k.py --list                                   # show the sessions available
    python garmin/sub20_5k.py --session tempo --email you@example.com  # pick a different session
    python garmin/sub20_5k.py --dry-run                                # print the JSON, no login

Password: prompted at the terminal, or set GARMIN_PASSWORD. After the first login,
tokens are cached in ~/.garminconnect so later runs need no password or MFA code.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys

from garminconnect.workout import (
    PaceTarget,
    RunningWorkout,
    WorkoutSegment,
    create_cooldown_step,
    create_recovery_step,
    create_repeat_group,
    create_targeted_distance_interval_step,
    create_warmup_step,
    pace_to_mps,
)

RUNNING = {"sportTypeId": 1, "sportTypeKey": "running"}
TOKENSTORE = "~/.garminconnect"


def pace(fast: str, slow: str) -> PaceTarget:
    """Pace window given as 'm:ss' per km. Garmin wants m/s, slower pace = lower limit."""
    fm, fs = (int(x) for x in fast.split(":"))
    sm, ss = (int(x) for x in slow.split(":"))
    return PaceTarget(lower_limit=pace_to_mps(sm, ss, "km"), upper_limit=pace_to_mps(fm, fs, "km"))


# Pace windows for a 19:45-19:59 5K (goal pace 4:00/km = 6:26/mi).
GOAL = pace("3:55", "4:03")       # race pace reps
VO2 = pace("3:45", "3:55")        # 400m / 800m reps
THRESHOLD = pace("4:10", "4:20")  # tempo / cruise intervals
EASY = pace("5:15", "6:15")       # warm-up, cool-down, easy days


def build(session: str) -> RunningWorkout:
    order = 1
    steps = []

    def nxt() -> int:
        nonlocal order
        order += 1
        return order

    if session == "race-pace":
        # The key sub-20 session: 5 x 1000m at goal pace, 90s jog. 5K of work at race pace.
        name = "Sub-20 5K | 5 x 1000m @ 4:00/km"
        group_order = nxt()
        steps = [
            create_warmup_step(900, order - 1),
            create_repeat_group(
                5,
                [
                    create_targeted_distance_interval_step(1000, nxt(), GOAL),
                    create_recovery_step(90, nxt()),
                ],
                group_order,
                skip_last_rest_step=True,
            ),
            create_cooldown_step(600, nxt()),
        ]
        est = 900 + 5 * 240 + 4 * 90 + 600
        desc = ("Hit 3:55-4:03 per rep. Rep 1 feels easy, rep 4 is the test. "
                "When all 5 land under 4:00 with 90s rest, you are ready to race sub-20.")

    elif session == "tempo":
        # Threshold: 20 min continuous at 4:10-4:20/km.
        name = "Sub-20 5K | 20 min tempo @ 4:15/km"
        steps = [
            create_warmup_step(900, order),
            create_targeted_distance_interval_step(4800, nxt(), THRESHOLD),
            create_cooldown_step(600, nxt()),
        ]
        est = 900 + 20 * 60 + 600
        desc = "Comfortably hard. You could say a short sentence, not hold a conversation."

    elif session == "400s":
        # Speed: 12 x 400m at 3:45-3:55/km, 200m jog.
        name = "Sub-20 5K | 12 x 400m @ 3:50/km"
        group_order = nxt()
        steps = [
            create_warmup_step(900, order - 1),
            create_repeat_group(
                12,
                [
                    create_targeted_distance_interval_step(400, nxt(), VO2),
                    create_targeted_distance_interval_step(200, nxt(), EASY),
                ],
                group_order,
                skip_last_rest_step=True,
            ),
            create_cooldown_step(600, nxt()),
        ]
        est = 900 + 12 * 92 + 11 * 70 + 600
        desc = "Target 92-94s per 400m. Smooth and relaxed, not a sprint."

    elif session == "long":
        # Aerobic base: 60 min easy with a 10 min pickup at threshold.
        name = "Sub-20 5K | 60 min long run + 10 min pickup"
        steps = [
            create_targeted_distance_interval_step(8000, order, EASY),
            create_targeted_distance_interval_step(2400, nxt(), THRESHOLD),
            create_targeted_distance_interval_step(2000, nxt(), EASY),
        ]
        est = 60 * 60
        desc = "Easy means easy: 5:15-6:15/km. Pickup at 4:10-4:20/km, then jog it home."

    else:
        raise SystemExit(f"Unknown session '{session}'. Use --list.")

    return RunningWorkout(
        workoutName=name,
        sportType=RUNNING,
        estimatedDurationInSecs=est,
        description=desc,
        workoutSegments=[WorkoutSegment(segmentOrder=1, sportType=RUNNING, workoutSteps=steps)],
    )


SESSIONS = {
    "race-pace": "5 x 1000m @ goal pace, 90s jog  (the key session, do this one first)",
    "tempo": "20 min continuous @ 4:15/km",
    "400s": "12 x 400m @ 3:50/km, 200m jog",
    "long": "60 min easy + 10 min threshold pickup",
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", default="race-pace", choices=SESSIONS.keys())
    ap.add_argument("--email", default=os.getenv("GARMIN_EMAIL"))
    ap.add_argument("--date", help="YYYY-MM-DD to put it on your Garmin calendar")
    ap.add_argument("--push", action="store_true", help="send it to your last-used watch")
    ap.add_argument("--list", action="store_true", help="list available sessions and exit")
    ap.add_argument("--dry-run", action="store_true", help="print the workout JSON, no login")
    args = ap.parse_args()

    if args.list:
        for k, v in SESSIONS.items():
            print(f"{k:10s} {v}")
        return

    workout = build(args.session)

    if args.dry_run:
        print(json.dumps(workout.to_dict(), indent=2))
        return

    from garminconnect import Garmin

    password = os.getenv("GARMIN_PASSWORD")
    tokens_exist = os.path.isdir(os.path.expanduser(TOKENSTORE))
    if not tokens_exist:
        if not args.email:
            sys.exit("Need --email (or GARMIN_EMAIL) for the first login.")
        password = password or getpass.getpass("Garmin password: ")

    api = Garmin(args.email, password)
    api.login(tokenstore=TOKENSTORE)

    created = api.upload_running_workout(workout)
    wid = created["workoutId"]
    print(f"Created: {workout.workoutName}  (workoutId={wid})")
    print(f"  https://connect.garmin.com/modern/workout/{wid}")

    if args.date:
        api.schedule_workout(wid, args.date)
        print(f"Scheduled for {args.date}")

    if args.push:
        api.push_workout_to_device(wid)
        print("Pushed to your last-used device. Sync the watch and it will show under Training > Workouts.")


if __name__ == "__main__":
    main()
