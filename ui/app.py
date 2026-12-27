"""Streamlit front end: ICP form, approval queue (the heart of the product), activity log, measured results."""
import os
import time

import httpx
import pandas as pd
import streamlit as st

import page_head
import visitor

API = os.environ.get("SCOUTLINE_API_URL", "http://localhost:8000").rstrip("/")
TOKEN = os.environ.get("SCOUTLINE_API_TOKEN", "")
SECRET = os.environ.get("SCOUTLINE_SECRET", "")
POLL_FOR_S = 60

st.set_page_config(page_title=page_head.TITLE, page_icon=os.path.join(os.path.dirname(__file__), "favicon.png"), layout="wide")

WORKSPACE = visitor.workspace(st.query_params)


def api(method: str, path: str, **kw):
    headers = {**({"X-API-Token": TOKEN} if TOKEN else {}), **visitor.headers(visitor.address(), SECRET, WORKSPACE)}
    try:
        r = httpx.request(method, f"{API}{path}", headers=headers, timeout=60, **kw)
    except httpx.HTTPError as exc:
        return None, f"The API is unavailable ({exc.__class__.__name__})."
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        return None, detail if isinstance(detail, str) else str(detail)
    return r.json(), None


from tour import run_tour, tour_button
from tour_steps import READY_SELECTOR, SCOUTLINE_STEPS
import scroll
import style

style.inject()

with st.spinner("Loading Scoutline…"):
    status, err = api("GET", "/api/status")
if err:
    st.error(err)
    st.stop()

style.masthead(("An agent researches each lead and drafts the email.", "You approve in one click. Nothing sends without you."))

with st.expander("What is this? (short version)", expanded=False):
    g1, g2, g3 = st.columns(3)
    g1.markdown("#### What it is")
    g1.write("A sales-prospecting assistant. You describe who you want to reach; an agent finds matching companies, reads their websites, "
             "and writes a short personalised email for each one, citing a fact it actually found on the page.")
    g2.markdown("#### Problem it solves")
    g2.write("Researching leads and writing each email by hand takes 10-15 minutes per lead, and bulk tools send generic spam. Scoutline "
             "does the research in seconds, refuses to quote anything it cannot verify, and never sends without your approval.")
    g3.markdown("#### How to use it")
    g3.write("1. **Find leads**: keep the sample values and click *Find and research leads* (or import a CSV).  \n"
             "2. **Approval queue**: read each draft, edit it, approve or reject.  \n"
             "3. **Activity log / Results**: see every action and how the drafts scored.")
    if status["demo_mode"]:
        st.caption("This public demo is a sandbox: sample companies and a rule-based writer, so it is free and sends nothing. "
                   "The real-model version needs an Anthropic key and is run from your own server (see the README). "
                   "Your searches and drafts are private to this page address; keep it to come back to them (the demo is cleared every few hours).")

with st.sidebar:
    tour_button()
    if status["demo_mode"]:
        st.warning("**Sandbox.** Fictional sample companies, a rule-based stand-in for the model, and a dry-run mailer: "
                   "nothing is fetched from the internet and no email is ever delivered.")
    else:
        st.success(f"Live: {status['sources']} · {status['model']} · mailer: {status['mailer']}")
        if not status["real_sending"]:
            st.info("Sending is not enabled yet: " + "; ".join(status["sending_blockers"]))
    lim = status["limits"]
    style.rules_ledger(["approval required", "business emails only", "opt-out link + postal address in every email",
                        "suppression list honoured", f"max {lim['daily_send_cap']}/day, {lim['min_send_interval_s']}s apart",
                        f"one email per company per {lim['per_company_cooldown_days']} days"])
    if status.get("can_reset", status["demo_mode"]) and st.button("Reset demo data", use_container_width=True):
        api("POST", "/api/demo/reset")
        st.rerun()

tab_find, tab_queue, tab_log, tab_results = st.tabs(["1 · Find leads", "2 · Approval queue", "3 · Activity log", "4 · Results"])

# ---------------------------------------------------------------------------------------------------------------------
with tab_find:
    with st.form("icp"):
        c1, c2 = st.columns(2)
        industry = c1.text_input("Industry", value="logistics", help="Sample industries: logistics, saas, fintech, healthtech, manufacturing, energy, insurance, hospitality…")
        titles = c2.text_input("Job titles (comma separated)", value="VP, Head")
        c3, c4, c5 = st.columns(3)
        min_size = c3.number_input("Company size from", min_value=1, value=50)
        max_size = c4.number_input("to", min_value=1, value=400)
        wanted = c5.slider("How many leads", 1, 10, 5)
        offer = st.text_area("Your offer (one or two sentences, starting with 'we help…')",
                             value="we help logistics teams cut manual dispatch work with an AI scheduling assistant", height=80)
        go = st.form_submit_button("Find and research leads", type="primary")
    if go:
        body = {"name": f"{industry} {titles}"[:70], "industry": industry, "min_size": int(min_size), "max_size": int(max_size),
                "titles": [t.strip() for t in titles.split(",") if t.strip()], "offer": offer, "wanted": wanted}
        with st.spinner("Starting the search…"):
            res, e = api("POST", "/api/icps", json=body)
        if e:
            st.error(e)
        else:
            st.session_state["icp_id"] = res["id"]
            st.session_state["poll_until"] = time.time() + POLL_FOR_S
    icp_id = st.session_state.get("icp_id")
    if icp_id:
        box = st.empty()
        with st.spinner("Researching leads: reading each company's page and drafting an email. This takes a few seconds per lead…"):
            while True:
                icp, e = api("GET", f"/api/icps/{icp_id}")
                if e:  # e.g. the sandbox was reset
                    st.session_state.pop("icp_id")
                    box.info(f"This search is no longer available ({e}). Start a new one above.")
                    break
                counts = icp["lead_counts"]
                working = counts.get("new", 0) + counts.get("researching", 0)
                box.markdown(style.pipeline_html(icp), unsafe_allow_html=True)
                if icp["status"] in ("done", "failed") and working == 0:
                    break
                if time.time() >= st.session_state.get("poll_until", 0):  # one waiting period per search, not one per click
                    st.caption("Some leads are still being worked on. Their drafts will appear in the approval queue.")
                    break
                time.sleep(1.5)
        if icp and icp.get("error"):
            st.error(icp["error"])
        leads, _ = api("GET", "/api/leads", params={"icp_id": icp_id})
        if leads:
            df = pd.DataFrame(leads)[["first_name", "last_name", "title", "company_name", "company_size", "status", "total_ms", "cost_usd", "error"]]
            df["seconds"] = (df.pop("total_ms") / 1000).round(2)
            with st.container(key="result"):
                st.dataframe(df, use_container_width=True, hide_index=True)
                st.caption("Drafted leads are waiting in the approval queue.")
            if go:  # only a search the visitor just ran; a plain rerun leaves the page where it is
                scroll.scroll_to_result()

# ---------------------------------------------------------------------------------------------------------------------
with tab_find:
    st.divider()
    st.subheader("Or import leads from a CSV")
    if not status.get("csv_import"):
        st.info("CSV import is turned off in the public sandbox, because a shared demo should never hold real people's data. "
                "Run Scoutline yourself (see the README) to import your own leads.")
    else:
        st.caption("Any export with an Email column and a Company or Website column works (Apollo, Sales Navigator, a CRM, a spreadsheet). "
                   f"Up to {status['max_csv_leads']} leads per import. Only import contacts you have a lawful basis to approach. "
                   "Personal mailboxes, duplicates, suppressed addresses and recently contacted companies are skipped and listed below.")
        template = ("First Name,Last Name,Title,Email,Company,Website,Employees,Industry\n"
                    "Jane,Doe,VP Operations,jane.doe@acme-freight.example,Acme Freight,acme-freight.example,120,logistics\n")
        st.download_button("Download a template", template, file_name="leads-template.csv", mime="text/csv")
        up = st.file_uploader("CSV file", type=["csv", "txt"], key="csv_file")
        csv_offer = st.text_area("Your offer for these leads (one or two sentences, starting with 'we help...')", height=70, key="csv_offer",
                                 value="we help logistics teams cut manual dispatch work with an AI scheduling assistant")
        if st.button("Import and research these leads", type="primary", disabled=up is None, key="csv_go"):
            try:
                text = up.getvalue().decode("utf-8-sig")
            except UnicodeDecodeError:
                text = up.getvalue().decode("latin-1")
            with st.spinner("Importing and checking every row…"):
                res, e = api("POST", "/api/leads/import", json={"name": f"CSV {up.name}"[:80], "offer": csv_offer, "csv": text})
            if e:
                st.error(e)
            else:
                st.success(f"Imported {res['imported']} lead(s) of {res['rows_in_file']} rows. They are being researched now; "
                           "drafts will appear in the approval queue.")
                st.caption("Columns recognised: " + ", ".join(f"{k} = '{v}'" for k, v in res["recognised_columns"].items()))
                if res["not_imported_over_cap"]:
                    st.warning(f"{res['not_imported_over_cap']} more valid row(s) were not imported because of the {res['cap']}-lead cap.")
                if res["rejected"]:
                    st.markdown(f"**{len(res['rejected'])} row(s) skipped:**")
                    st.dataframe(pd.DataFrame(res["rejected"]), use_container_width=True, hide_index=True)
                st.session_state["icp_id"] = res["id"]
                st.session_state["poll_until"] = time.time() + POLL_FOR_S

# ---------------------------------------------------------------------------------------------------------------------
with tab_queue:
    drafts, e = api("GET", "/api/drafts", params={"status": "pending"})
    if e:
        st.error(e)
        drafts = []
    st.subheader(f"{len(drafts)} draft{'' if len(drafts) == 1 else 's'} waiting for your decision")
    for d in drafts:
        lead, checks = d["lead"], d["checks"]
        blocked = not checks.get("passed", True)
        state = "clean" if not checks.get("flags") else ("block" if blocked else "warn")
        with st.container(key=f"draft-{state}-{d['id']}"):
            h1, h2 = st.columns([3, 2])
            h1.markdown(style.lead_head(f"{lead['first_name']} {lead['last_name']}", lead["title"],
                                        f"{lead['company_name']} · {lead['company_size'] or '?'} employees · {lead['industry']} · "
                                        f"{lead['email']} · source: {lead['source']}"), unsafe_allow_html=True)
            h2.markdown(style.verdict(state), unsafe_allow_html=True)
            left, right = st.columns([3, 2])
            with left:
                subject = st.text_input("Subject", value=d["subject"], key=f"s{d['id']}")
                body = st.text_area("Email", value=d["body"], height=260, key=f"b{d['id']}")
                st.caption("The opt-out link and postal address are appended automatically when the email is sent.")
            with right:
                st.markdown(style.facts_html(d["facts"] or []), unsafe_allow_html=True)
                for fl in checks.get("flags", []):
                    (st.error if fl["severity"] == "block" else st.warning)(fl["message"])
            a1, a2, a3, a4, a5 = st.columns([1, 1, 2, 1, 2])
            override = False
            if blocked:
                override = a5.checkbox("Override the checker", key=f"o{d['id']}")
            if a1.button("Approve", key=f"a{d['id']}", type="primary", disabled=blocked and not override):
                with st.spinner("Running the pre-send checks and recording the approval…"):
                    res, e = api("POST", f"/api/drafts/{d['id']}/approve", json={"override": override, "subject": subject, "body": body})
                if e:
                    st.error(e)
                else:
                    st.success(f"Approved. {res['send_detail']} (mailer: {res['mailer']})")
                    time.sleep(0.8)
                    st.rerun()
            if a2.button("Save edits", key=f"e{d['id']}"):
                res, e = api("POST", f"/api/drafts/{d['id']}/edit", json={"subject": subject, "body": body})
                st.error(e) if e else st.rerun()
            reason = a3.text_input("Reject reason", key=f"r{d['id']}", label_visibility="collapsed", placeholder="Reason (optional)")
            if a4.button("Reject", key=f"x{d['id']}"):
                _, e = api("POST", f"/api/drafts/{d['id']}/reject", json={"reason": reason})
                st.error(e) if e else st.rerun()
    if not drafts:
        st.info("No drafts waiting. Run a search in the first tab.")
    failed_drafts, _ = api("GET", "/api/drafts", params={"status": "failed"})
    failed_leads, _ = api("GET", "/api/leads", params={"status": "failed"})
    waiting, _ = api("GET", "/api/drafts", params={"status": "approved"})
    if waiting:
        st.subheader("Approved, waiting to be sent")
        for d in waiting:
            c1, c2 = st.columns([5, 1])
            c1.text(f"{d['lead']['company_name']}: {d['subject']}")
            if c2.button("Cancel", key=f"c{d['id']}"):
                _, e = api("POST", f"/api/drafts/{d['id']}/reject", json={"reason": "cancelled before sending"})
                st.error(e) if e else st.rerun()
    if failed_drafts or failed_leads:
        st.subheader("Needs attention")
        for kind, items in (("drafts", failed_drafts or []), ("leads", failed_leads or [])):
            for it in items:
                c1, c2 = st.columns([5, 1])
                name = it["lead"]["company_name"] if kind == "drafts" else it["company_name"]
                c1.text(f"{name}: {'sending' if kind == 'drafts' else 'research'} failed. {it.get('error') or ''}")
                if c2.button("Retry", key=f"t{kind}{it['id']}"):
                    _, e = api("POST", f"/api/{kind}/{it['id']}/retry")
                    st.error(e) if e else st.rerun()

# ---------------------------------------------------------------------------------------------------------------------
with tab_log:
    events, e = api("GET", "/api/activity", params={"limit": 200})
    if events:
        rows = [{"time": ev["at"][:19].replace("T", " "), "event": ev["kind"], "company": ev.get("company_name") or "",
                 "detail": ", ".join(f"{k}={v}" for k, v in ev["detail"].items() if k not in ("icp_id",))[:160]} for ev in events]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    else:
        st.info("Nothing yet.")
    st.caption("Every state change is logged here: this is the CRM record.")
    with st.expander("Do not contact, or forget a person"):
        c1, c2 = st.columns(2)
        who = c1.text_input("Email address or company domain to block", key="block_who").strip()
        if c1.button("Add to the do-not-contact list", key="block_go"):
            _, e = api("POST", "/api/suppressions", json={"email" if "@" in who.lstrip("@") else "domain": who, "reason": "added by hand"})
            c1.error(e) if e else c1.success(f"{who} will not be contacted. Drafts that were waiting are cancelled.")
        person = c2.text_input("Email address to forget", key="forget_email",
                               help="Deletes the lead, its research and its drafts for good, and takes the address out of this log. "
                                    "The address stays on the do-not-contact list, so a later import cannot write to it again.").strip()
        if c2.button("Delete this person's data", key="forget_go"):
            res, e = api("POST", "/api/people/forget", json={"email": person})
            c2.error(e) if e else c2.success(f"Done. {res['leads']} lead(s) deleted. The address stays on the do-not-contact list.")

# ---------------------------------------------------------------------------------------------------------------------
with tab_results:
    s, e = api("GET", "/api/stats")
    if s:
        pl, rv = s["per_lead"], s["review"]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Avg time per lead", f"{pl['avg_seconds']}s", help="Target: under 60s (research + draft, measured wall-clock)")
        c2.metric("Avg cost per lead", f"${pl['avg_cost_usd']:.4f}", help="Target: under $0.10. The sandbox uses no paid model, so this is $0.")
        rate = rv["approval_without_edits_rate"]
        c3.metric("Approved without edits", "n/a" if rate is None else f"{rate:.0%}", help="Target: 80% on a blind review of 30 drafts")
        c4.metric("Reviewed", rv["reviewed"])
        t1, t2, t3 = st.columns(3)
        for col, label, counts in ((t1, "Leads", s["leads"]), (t2, "Drafts", s["drafts"]), (t3, "Checker", s["checker"])):
            col.markdown(f"**{label}**")
            col.markdown("\n".join(f"- {k}: {v}" for k, v in counts.items()) if counts else "Nothing yet.")
        if status["demo_mode"]:
            st.caption("In the sandbox these numbers measure the pipeline, not writing quality: drafts are templates from a rule-based model.")

run_tour("scoutline", SCOUTLINE_STEPS, ready=READY_SELECTOR)
