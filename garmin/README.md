# Sub-20 5K on Garmin

Goal pace: **4:00/km (6:26/mi)**. Sub-20 is 19:59, so race at 3:58/km to leave a buffer.

## Push a session to Garmin Connect (2 commands)

```bash
pip install "garminconnect[workout]"
python garmin/sub20_5k.py --email you@example.com --date 2026-11-06 --push
```

Password is prompted once. Tokens cache in `~/.garminconnect`, so later runs are one line.
`--push` sends it to your last-synced watch. Sync, then Training > Workouts > start.

Other sessions: `--session tempo`, `--session 400s`, `--session long`. `--list` shows them.

## The key session: 5 x 1000m

| Step | Target |
|---|---|
| Warm up | 15 min easy |
| 5 x 1000m | 3:55 to 4:03 per km |
| Jog between reps | 90 s |
| Cool down | 10 min easy |

The watch will beep you in and out of the pace window. When all five reps are under 4:00 with 90 s rest, you are ready to race it.

## Week template (3 quality days is too many, this is 2)

| Day | Session |
|---|---|
| Mon | Rest or 30 min easy |
| Tue | Quality: alternate `race-pace` and `400s` each week |
| Wed | 40 min easy |
| Thu | `tempo` (20 min at 4:10 to 4:20/km) |
| Fri | Rest |
| Sat | `long` (60 min easy, 10 min pickup) |
| Sun | 30 to 40 min easy |

## Pace cheat sheet

| Effort | per km | per mile |
|---|---|---|
| Easy | 5:15 to 6:15 | 8:27 to 10:03 |
| Threshold (tempo) | 4:10 to 4:20 | 6:42 to 6:58 |
| Goal race pace | 4:00 | 6:26 |
| 400 m reps | 3:45 to 3:55 | 6:02 to 6:18 |

## Before you commit to the plan

Run a 5K time trial or check your Garmin race predictor. The gap tells you the timeline:

- 20:30 to 21:00 now: 4 to 6 weeks of this plan.
- 21:00 to 22:30: 8 to 12 weeks.
- Over 23:00: build easy mileage to 30 km a week first, then start the quality sessions.
