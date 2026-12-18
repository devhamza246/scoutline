"""The Scoutline tour: what each popup says and which part of the page it points at (see tour.py for the step fields)."""

READY_SELECTOR = '[role="tablist"]'

SCOUTLINE_STEPS = [
    {"title": "Welcome to Scoutline",
     "body": "An agent researches each lead and drafts a sourced email. You approve every one; nothing sends without you. "
             "This 30-second tour shows where to click."},
    {"sel": '[role="tablist"]', "title": "Four stages, left to right",
     "body": "Find leads, approve drafts, read the activity log, then check the measured results."},
    {"sel": "button", "text": "Find and research leads", "tab": "Find leads", "title": "1. Find leads",
     "body": "Describe who to reach and what you offer, then click this. The sample values work as they are."},
    {"sel": ".pl", "tab": "Find leads", "optional": True, "title": "Watch the agent work",
     "body": "Progress shows here: finding companies, reading each page, drafting and checking the email."},
    {"sel": '[role="tab"]', "text": "Approval queue", "title": "2. Approve in one click",
     "body": "Each draft lists its sources, and every claim links to the page it came from. Edit, approve or reject."},
    {"sel": '[role="tab"]', "text": "Results", "title": "3. See what it cost",
     "body": "The activity log records every action. Results measure time and cost per lead and how many drafts you approved."},
    {"sel": '[data-testid="stSidebar"]', "optional": True, "title": "Rules enforced on every send",
     "body": "Approval, opt-out link, suppression list and daily caps are checked by code, not by the model. Replay this tour from the button above."},
]
