"""Writes command-cases.json: what the Windows command matcher does with many phrases.

The Android tests replay it, so both apps understand the same words. Run it again after
changing router.py or when.py:  .venv\\Scripts\\python.exe shared\\make_cases.py
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from molly import router, when  # noqa: E402

NOWS = ["2026-12-25T10:17:00", "2026-12-31T21:40:00", "2027-03-03T00:05:00"]
TIMES = """in 20 minutes|in an hour|in half an hour|in 2 hours and 30 minutes|in 1.5 hours|in a couple of days|in 3 days at 4pm
two weeks from now|2026-12-28|2026-12-28T17:30|on 3 January|3rd of Jan 2027 at 14:00|the 5th of march|January 3|Dec 24|sept 9 2027
25/12|3/1 at 9|31/2|tomorrow|day after tomorrow|the day after tomorrow at noon|today|tonight|tonight at 9|next week|friday|this friday 5pm
next monday at 10|by fri|on Tues at 6|next wed|at 5|at five|at 7 o'clock|5pm|5:30 p.m.|12am|12 pm|13pm|17:45|07:15|at 25:00|noon|midnight
in the morning|tomorrow morning|this evening|monday night at 8|at 8 in the evening|8:30 tomorrow|call mum at 5 about the 3 tickets
finish lab report by Friday 5pm|buy 2 apples|meet 10 people|may the force|sun cream|submit on the 1st of february, please|before 3pm tomorrow
read chapter 5|pay rent on 1/2/2027|gym at 6.30pm|week 3 notes|24 december party|every day at 9|mon|the report is due|10:30:00|in forty five minutes""".replace("\n", "|").split("|")
COMMANDS = """hey molly, add task finish lab report by Friday 5pm|add a task buy milk|create a new todo called ring the bank tomorrow|task: water plants
put eggs on my to-do list|add wash the car to my tasks for saturday|had task finish essay by monday|list my tasks|show me my open tasks|what are my tasks?
tasks|to-do list|what do I have to do|list reminders|what are my reminders|what's on today|what do i have today|brief me|agenda|what's on my plate
what do you remember|what do you know about me|show my memories|mark lab report as done|mark the task lab report done|set essay to finished
complete task essay|finish my task: essay|tick off task milk|delete task lab report|remove the task milk|cancel reminder call mum|delete the reminder to call mum
remember that my studio group meets on Tuesdays|remember: locker code is 12|remember to buy milk|remember when we met|forget about studio group|forget that code
search history for lab report|search my chats about thermo|search conversations for x y|search whatsapp for deposit|check my whatsapp messages for the code
remind me to call mum tomorrow at 7pm|remind me every weekday at 9am to check email|remind me in 20 minutes|remind me to stretch|remind me every monday to post
set a reminder for 5pm to leave|remind me daily to drink water|remind me every morning to stretch|add reminder: dentist on 3 january at 14:00|remind me
remind me at 6 that dinner is ready|help|what can you do|commands|explain entropy|can you please list my tasks|molly|could you add task call Sam|write an essay about tasks
add task|new task  buy   bread  tomorrow  |Add task “quotes” by friday|what tasks do i have to do|resume|stop|halt everything now|stop it|cancel everything|resume molly
I finished the report|what is my briefing|today's agenda|add task email Bob's boss at noon|remind me weekly on friday at 4 to submit hours""".replace("\n", "|").split("|")


def main() -> None:
    times = []
    for now in NOWS:
        at = datetime.fromisoformat(now)
        for text in TIMES:
            found = when.parse_when(text, at)
            times.append([now, text, [found.at.isoformat(), found.has_time, found.rest] if found else None])
    commands = []
    for text in COMMANDS:
        class Fixed(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(NOWS[0])
        real, when.datetime = when.datetime, Fixed
        try:
            route = router.match(text)
        finally:
            when.datetime = real
        reply = route and (route.reply if route.reply != router.HELP else "HELP")
        commands.append({"text": text, "stop": router.is_stop(text), "resume": router.is_resume(text),
                         "tool": route and route.tool, "args": route.args if route else {}, "reply": reply})
    repeats = []
    for due, repeat, after in [("2026-12-25T09:00", "daily", "2026-12-25T09:00"), ("2026-12-25T09:00", "weekdays", "2026-12-25T10:00"),
                               ("2026-12-01T18:30", "weekly", "2026-12-25T10:00"), ("2026-12-26T08:00", "weekdays", "2026-12-20T08:00"),
                               ("2025-01-01T07:00", "daily", "2026-12-25T06:59")]:
        got = when.next_occurrence(datetime.fromisoformat(due).astimezone(), repeat, datetime.fromisoformat(after).astimezone())
        repeats.append([due, repeat, after, got.replace(tzinfo=None).isoformat(timespec="minutes")])
    out = Path(__file__).with_name("command-cases.json")
    out.write_text(json.dumps({"now": NOWS[0], "times": times, "commands": commands, "repeats": repeats},
                              ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(times)} times, {len(commands)} commands, {len(repeats)} repeats")


if __name__ == "__main__":
    main()
