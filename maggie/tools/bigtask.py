"""Brain-facing tools for long background jobs (see maggie/tasks.py)."""
from .. import tasks
from ..registry import S, tool


@tool("Start a long multi-step job that runs in the background: researching several things, comparing options, "
      "gathering information from many sources, and writing it up. Use this when one quick answer won't do and "
      "the work needs several searches or steps (e.g. 'research the best 5 phones under 30000, compare them and "
      "email me a report'). Maggie keeps working even after the user walks away and tells them when it's done. "
      "For a single quick question use the normal tools instead.",
      {"goal": S("The full job in one sentence, including what the finished result should be"),
       "deliver": {"type": "string", "enum": ["report", "report_and_email_draft"],
                   "description": "report = save a report; report_and_email_draft = also prepare an email draft"}},
      ["goal"])
def start_task(goal: str, deliver: str = "report"):
    deliver = "email" if deliver == "report_and_email_draft" else "report"
    running = [t for t in tasks.active_tasks()]
    tid = tasks.add_task(goal, deliver)
    extra = f" I'm already working on {len(running)} other, so this one is queued." if running else ""
    return (f"Okay, I'll work on that in the background and let you know when it's ready.{extra} "
            "You can ask how it's going, or say cancel the task.")


@tool("Check how background tasks are going, or see recently finished ones.")
def task_status():
    active = tasks.active_tasks()
    done = tasks.recent_done(3)
    if not active and not done:
        return "No background tasks."
    return {"in_progress": active, "recently_finished":
            [{"goal": d["goal"], "status": d["status"]} for d in done]}


@tool("Read out the result of a finished background task.",
      {"which": S("A word from the task's goal, or its id. Empty = the most recent finished task.")})
def task_result(which: str = ""):
    t = tasks.find_done(which)
    if not t:
        return "No finished tasks yet."
    out = {"goal": t["goal"], "status": t["status"], "result": t["result"][:2000]}
    if len(t["result"]) > 2000:
        out["note"] = "Shortened here. To send the whole report to someone, use send_task_report."
    return out


@tool("Send the complete report of a finished background task to someone on WhatsApp. Use this whenever the user "
      "wants a task's report or summary sent, shared or forwarded ('send the report to Farhan'). It sends the whole "
      "report exactly as saved and asks the user before sending, so never retype or shorten a report into "
      "whatsapp_send yourself.",
      {"contact": S("The person's name (e.g. 'Farhan') or phone number"),
       "which": S("A word from the task's goal, or its id. Empty = the most recent finished task.")},
      ["contact"])
def send_task_report(contact: str, which: str = ""):
    t = tasks.find_done(which)
    if not t or not t["result"].strip():
        return "There's no finished report to send yet."
    if t["status"] != "done":
        return f"The task '{t['goal']}' didn't finish ({t['status']}), so there's no report to send."
    from .whatsapp import whatsapp_send

    return whatsapp_send(contact, tasks.tidy_markdown(f"# {t['goal']}\n\n{t['result']}"))


@tool("Cancel a background task.", {"which": S("A word from its goal, its id, or 'all'")}, ["which"])
def cancel_task(which: str):
    n = tasks.cancel(which)
    return f"Cancelled {n} task{'s' if n != 1 else ''}." if n else "No matching task to cancel."
