"""Stands in for the claude command. What it does depends on the prompt it is given."""
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]


def say(**event):
    print(json.dumps(event), flush=True)


if args[:2] == ["agents", "--json"]:
    print(os.environ.get("FAKE_LIVE", "[]"))
elif args[:2] == ["auth", "status"]:
    print(os.environ.get("FAKE_AUTH") or json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro"}))
else:
    prompt = sys.stdin.read()
    turn = Path(os.environ["FAKE_LOG"] + ".turn")
    while True:  # one at a time, because Windows can lose a line when two programs append at once
        try:
            turn.touch(exist_ok=False)
            break
        except OSError:
            time.sleep(0.01)
    with open(Path(os.environ["FAKE_LOG"]), "a", encoding="utf-8") as f:
        f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(), "key": os.environ.get("ANTHROPIC_API_KEY")}) + "\n")
    turn.unlink()
    session = args[args.index("--resume") + 1] if "--resume" in args else f"session-{os.getpid()}"
    say(type="system", subtype="init", session_id=session, cwd=os.getcwd(), apiKeySource="ANTHROPIC_API_KEY" if "paid" in prompt else "none")
    say(type="assistant", message={"content": [{"type": "text", "text": "Reading the files."}]})
    if "slow" in prompt or "paid" in prompt:
        time.sleep(30)
    if "limit" in prompt:
        say(type="rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": time.time() + 3600})
    if "crash" in prompt:
        sys.exit("something broke")
    if prompt.startswith("Review the work"):
        reviews = sum('"Review the work' in line for line in open(os.environ["FAKE_LOG"], encoding="utf-8"))
        result = "The title is missing.\nVERDICT: CHANGES NEEDED" if "picky" in prompt or reviews == 1 else "Good.\nVERDICT: APPROVED"
    else:
        result = "Built the page and checked it."
    say(type="result", subtype="success", is_error=False, result=result, session_id=session)
