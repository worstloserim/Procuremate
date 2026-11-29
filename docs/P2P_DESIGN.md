FinanceFlow P2P: Design draft v0.2
Nov 18, 2026 · @Raj
1. What we are building
FinanceFlow P2P is an AI agent that runs each company purchase as a ticket, from request to payment, with people approving every money decision. An employee asks the bot for an item or a repair; the bot gives an estimated cost, checks the project and task code and the project budget, raises an RT ticket and gets the approval of the partner who owns the project. It then collects at least 3 vendor quotes by Outlook email, and a finance support agent finalises the vendor. The bot sends the PO, tracks delivery, matches the invoice, and a linked finance ticket tracks the payment.
Goals
• Cut manual chasing: vendor emails, reminders and follow-ups are sent by the bot.
• Spend only within approved project budgets.
• Pay only what was ordered and received (three-way match).
• Keep a full record of who approved what, and when.
In scope: goods (items in the client's catalogue) and repair services.
Out of scope for now: the bot paying vendors itself, bank integration, vendor self-service portal, contracts and tenders (RFP), inventory and warehouse management.
Built on FinanceFlow AI: it reuses login and roles, the finance policy Q&A, the human support queue, guardrails and monitoring that already exist.
2. Who does what
People make every decision that commits money; the bot prepares, sends, reminds and records. Every employee has a reporting manager and a reporting partner; the partner is the top of the hierarchy and owns the projects.
Role
Who
Does
Never does
Requester
Any employee
Asks for an item or repair; gives project code and task code; confirms delivery and item condition
Approves own request; picks the vendor
Reporting manager
The requester's manager
Kept in CC on every user-facing update (customer note) of the ticket
Approves (information only)
Reporting partner
Top of the requester's hierarchy; owns the projects
Approves the purchase on a project they own (as the project owner, whoever the requester reports to), by email or in the Approvals tab; approves their own purchases on their own project (self-approval, marked in the audit trail); sees all their projects with project and task codes; approves again if the final cost is more than 10% above the estimate; arranges money if the project budget is short
—
Finance support agent
Finance team member; logs in as Admin → Finance agent
Owns assigned P2P tickets; is in CC on vendor emails; finalises the vendor; resolves mismatches; gets delivery confirmation when the user is silent; pays the vendor
Approves own purchase requests
Data admin
Finance team (with HR data); logs in as Admin → Data admin
Maintains hierarchy, projects, task codes, budgets, vendors, items, and policy documents (knowledge admin)
Approves purchases
Vendor
External supplier
Sends quotes, PO acknowledgement, delivery date, delivery confirmation and invoice by email
Sees other vendors' emails or quotes
Bot
FinanceFlow P2P agent
Estimates cost, checks codes and budget, raises and updates tickets, emails, reads quotes and invoices, compares, matches
Approves, selects or pays anything on its own
Auditor
Internal audit or compliance; logs in as Admin → Auditor
Reads and exports the audit trail (section 13)
Changes any data or record
Procurement team
Procurement staff; logs in as Admin → Procurement
Works procurement tickets: finds vendors for items that have none, updates the ticket with an expected date, adds vendors and item mappings
Finalises quotes or approves purchases
3. Setup data from the client
HR and the finance team load this data on the Data admin pages and keep it current; the bot cannot run a purchase without it.
Data
Fields
Notes
Hierarchy
Employee, email, reporting manager, reporting partner
From HR; finance keeps it current. Managers also have a reporting partner; partners are the top and have none. Stored only in Identity; P2P reads it through the Identity API
Projects
Project code, name, reporting partner (owner), status (active/closed), budget, spent, committed
Available budget = budget − spent − committed (open POs). Stored as a budgets table with one row per project (amount, spent, committed); the data admin edits only the amount, which may not go below spent + committed. The owner must be an active user with the partner role, checked through Identity (GET /internal/partners for the list, GET /internal/users/{id}/hierarchy before saving)
Tasks
Task code, project code, name, status (active/closed)
A task code is valid only under its own project
Items catalogue
Item code, name, description, unit, category, type (goods or repair service), status (active/inactive; items are made inactive, never deleted)
Bot matches the requester's words to this list
Vendors
Vendor code, name, contact person, quote email, accounts email, phone, GSTIN, PAN, address, payment terms (days), status (active/inactive), rating
Bank details only in the secure finance system, never in chat or email. Vendor code (V0001, V0002 …) is made from a database sequence when left blank. GSTIN is unique when given; PAN is not unique. In a CSV upload, a row with no vendor code and no GSTIN whose name matches an existing vendor (ignoring case and extra spaces) is an error: give its vendor code. In the form, the same case is refused as a possible duplicate ("Vendor V0003 already exists", inactive vendors included) until the user confirms with Create anyway; the audit event of that new vendor names the existing vendor code (confirmed_duplicate_of)
Vendor–item mapping
Vendor, item, latest price, usual lead time (days), warranty (services), status (active/inactive; never deleted)
Latest prices give the estimate; lead time answers "how long will it take"
Delivery and penalty terms
Penalty per day late (% of PO value), maximum penalty (% of PO value), grace days
Printed in every PO. One company default plus optional per-vendor overrides: a vendor with an active override gets its own terms, every other vendor gets the default (owner decision, 24 Nov). The per-day penalty may not be greater than the maximum. Overrides are made inactive, never deleted; the default is always active
Finance agents
Agent, active/away, P2P skill
Used for ticket assignment by load. P2P stores only the Identity user id; the agent must be an active user with the finance_support_agent role, checked through Identity (GET /internal/finance-agents for the list, GET /internal/users/{id}/hierarchy before saving or making active again)
Company details
Legal name, GSTIN, billing and delivery addresses, PO number format
Used on POs. The first delivery address is the default. Each delivery address may have a city (optional, owner decision 27 Nov); an RFQ shows vendors only that city. PO number format parts: {YYYY}, {YY}, {MM}, {FY} (Indian financial year April–March, e.g. 2026-27) and {SEQ:n} (required once); default PO/{FY}/{SEQ:5} → PO/2026-27/00001
Mailbox
One shared Outlook mailbox for P2P
All vendor emails go out from and come back to it. The address is kept on the Data admin page; the mail simulator stays until MAIL_MODE=graph is built
4. End-to-end flow
A purchase moves through 12 stages and pauses at 4 human checkpoints: partner approval, agent finalisation, user delivery confirmation, and agent payment.
Read left to right, top row then bottom row. Every stage writes a work note on the ticket; only the user-facing ones also write a customer note and email the requester (section 5).
Stage 1. Request and estimate. The requester tells the bot what is needed, for example "I need an iPhone". The bot fills in item, quantity, need-by date and delivery location (default: the company's first delivery address; the requester can change the delivery address at any step until the RT ticket is raised, after that finance support updates it on the ticket), matches the item to the catalogue (each word of the requester's words, or its singular, must match; requests may be in English, Hindi or Hinglish), warns when the need-by date is earlier than the shortest usual lead time of the item's vendors (the requester may keep the date). Owner decisions, 25 Nov:
- **Weekday dates.** "this Friday", "iss Friday", "Friday tak" and "by Friday" mean the coming Friday, and today counts. "next Friday" and "agle Friday" mean the Friday of the next calendar week (Monday to Sunday), so on a Friday "next Monday" is the coming Monday. The extraction prompt gets the same dates from code, and when a message has a weekday phrase the fixed rule wins, so the model and the code never disagree.
- **Delivery verdict.** A delivery-date question ("will it arrive by X?", "30 tk mil jayega?") is answered first with a verdict against the vendors' usual lead time, from min to max days:
  - need-by < today + min: "... is too soon: usual delivery is 5 to 7 days.", then the warning with Keep and Later.
  - today + min <= need-by < today + max: "... might be tight: usual delivery is 5 to 7 days.", then the normal next step with no warning.
  - need-by >= today + max: "... should work: usual delivery is 5 to 7 days."
  - If the item is not known yet, the bot says the delivery time is known once the item is clear.

The bot then looks up the latest prices of its active mapped vendors. It replies with an estimated cost: the highest latest price × quantity, with the range from the lowest to the highest price, prices excluding GST (for example "about ₹80,000 (vendor prices give ₹72,000 to ₹80,000). Prices exclude GST.") (owner decision, 24 Nov). It asks for the project code and task code, explaining that the amount will be charged to that project and needs the approval of the partner who owns it. A requester who has no reporting partner and is not a partner is refused: "No reporting partner is set for you; please ask the data admin."
Stage 2. Project and task check. The bot checks that the project exists and is active, that the task exists and is active under that project, and that the project's owner is still an active partner (checked through Identity). The project does not have to belong to the requester's reporting partner: the approver is always the partner who owns the project (owner correction, 24 Nov). If something is wrong, it says exactly which one: the project code or the task code. If the requester insists the code is right, the bot offers to connect them with finance support through the existing escalation; otherwise the requester brings a correct code.
Stage 3. Budget check. Available budget = budget − spent − committed. If it covers the estimate, the flow goes on. If not, the request goes on hold: the bot emails the partner that the project is short by the exact amount and asks for help with funds, and tells finance support to connect with the partner. No RT ticket is raised while the request is on hold; the requester is told it is on hold without budget figures, and giving the codes again after funds are arranged checks the budget again. The budget is checked again when the requester confirms (stage 4). With no vendor (below) there is no estimate yet, so this check runs later against the final quote.
Stage 4. Raise the RT ticket. The bot shows the partner who owns the project (the approver, who need not be the requester's reporting partner) and asks whether to send the approval request. When the requester confirms, the bot raises an RT ticket (for example RT0000001) in the requester's name with the project and task codes the requester gave, status Awaiting partner approval. The requester gets a customer note and email with the ticket number.
Stage 5. Partner approval. The requester may be an employee or a manager; the approval always goes to the partner who owns the project, who need not be the requester's reporting partner (owner correction, 24 Nov). If the requester is that partner, they approve their own request the same way, and the audit trail marks it as a self-approval. The partner gets one email only, reporting manager in CC, with the ticket number, requester details, item, estimated cost, project code and task code; the same request appears in the partner's Approvals tab. Approved → the ticket moves to In progress and a linked finance tracking ticket opens; the finance support agent was already assigned by load when the RT ticket was raised (section 5; owner decision, 24 Nov). Rejected → customer note with the reason, and the ticket closes. No answer → every day for 3 days the requester gets a customer note: "Your partner has not approved yet; please ask them to approve, otherwise this ticket closes on day 3." On day 3 the ticket closes without approval; no human steps in. Owner decisions, 25 Nov: there is no self-approval threshold, so a partner approves any amount on their own project in the Approvals tab, marked self_approval (the finance-head question in section 14 stays open). On approval the RT ticket moves to In progress and the linked finance tracking ticket opens (built in P4.1, 29 Nov; tickets approved before P4.1 get it at the first match, no backfill). At the moment of approval P2P asks Identity again whether the approver is still an active partner who owns the project. If not, the exception route applies: the approval is refused, the assigned agent gets a work note (the data admin must fix the project owner), the requester gets a customer note that the approval is on hold because the project owner must be fixed, and the timers keep running. Pausing the timers and re-sending to the new owner is an open item. Reminders run on day 1 and day 2; the close runs on day 3.
Stage 6. Request for quotation. The bot emails each mapped vendor separately, at least 3, with the assigned agent in CC, asking for the latest quotation within 24 hours. The bot reads replies and attached PDFs and extracts price, GST, total, delivery time, validity and payment terms; missing fields are asked from the vendor. After 24 hours, if any vendor has not replied, the bot emails the agent: these quotes arrived, can we go ahead with them? Owner decisions, 27 Nov (Batch P2.1):
- **When.** The RFQ goes out in the same transaction as the partner's approval of a catalogue request. One rfqs row per ticket and round, one rfq_vendors row per vendor (sent, replied, no_reply, declined, not_sent).
- **Fewer than 3 vendors.** The RFQ goes to the active mapped vendors there are. It is marked below the minimum (MIN_QUOTES, default 3), and the agent gets a work note and an email: add vendors in Data admin, or go ahead with fewer (section 6). No procurement ticket is raised.
- **Vendor email.** The RFQ goes to the vendor's quote email only. The greeting is the contact person, or "<vendor name> team". A vendor without a quote email gets no email: its row is not_sent (no_quote_email), the work note names it, and it counts against the minimum of 3.
- **Hours.** Calendar hours divided by TIME_SCALE. At 18 hours, vendors with no reply get "quote due in 6 hours" (section 7), agent in CC. At 24 hours the agent gets the email and a work note.
- **Delivery location.** Vendors see only the delivery city. The city is taken from the matching company delivery address (Data admin > Company, optional city). A typed address, or an address with no city, shows "Delivery location: shared with the purchase order". The full address never goes into an RFQ, a log or an event.
- **Customer note.** The requester gets one customer note for the approval and the RFQ: "Your request … is approved by …; we have asked vendors for quotes."
- The RFQ emails are fixed templates for now. Section 9 allows AI drafting later, through the provider.

Owner decisions, 27 Nov (Batch P2.2, reading replies):
- **Inbound (simulator).** Until Outlook is connected, finance agents and procurement add a vendor reply on the Mail simulator page: the RFQ reference "RTxxxxxxx / Vxxxx", the From address, the email text and/or one PDF. It is stored as an inbound email_messages row linked to the ticket, the RFQ vendor row and the vendor. An unknown reference, a vendor that was not asked, or a closed RFQ or ticket is refused with a clear message (audited as p2p.vendor_reply_refused). The same request id again returns the saved reply.
- **Sender (section 12).** For a company domain the From domain must match the vendor's quote email; for public mail domains (gmail.com, yahoo.com, outlook.com, hotmail.com, rediffmail.com and similar, setting PUBLIC_MAIL_DOMAINS) the whole address must be the quote email.
- **Where the model runs.** The quote reader (Procurement agent) builds the prompt in P2P and calls Chat's service-only POST /internal/llm/json, so the provider stays the only place that calls a model (one fallback chain, one token log; heavy model). Limits: X-Service-Key only, step allow-list (only p2p_quote_read), maximum size (LLM_JSON_MAX_CHARS), the answer must be one JSON object; the gateway blocks it and docker_smoke.ps1 checks the 404.
- **Untrusted text.** The vendor text goes to the model only inside data tags with a fixed instruction never to follow it; the output must parse into the quote fields (one retry). If the input guard blocks it (for example "ignore previous instructions"), no model is called: the quote is needs review with the flag instruction_text_found, and the vendor gets no missing-fields email.
- **Checks in code.** A number counts as read only if it appears in the vendor's text (the confidence of section 9). Numbers must be positive (GST and delivery days may be 0), GST must be in GST_ALLOWED_RATES (default 0, 5, 18, 40; another rate is needs review, never rejected), total = unit price × quantity × (1 + GST) within 1% or ₹500, whichever is lower, the vendor must quote the requested quantity, and only INR can be compared. A failed check marks the field needs review; a value is never fixed silently. Validity not stated: 15 days (section 14), source default, not asked. Currency not stated: INR, source default.
- **Quote record.** One quote per reply (status complete, incomplete, declined or needs review), each field with its value, source (model, agent or default) and check. A later reply supersedes the earlier one, which is kept. rfq_vendors.status becomes replied or declined. No decision trace for reading (the traces start at the recommendation and finalisation); the outbox event p2p.quote_read carries the per-field checks.
- **Missing fields.** One email per reply to the vendor, agent in CC, asking only for the missing fields; the quote stays incomplete. Not sent when the model could not see the whole reply (blocked, cut, unreadable or scanned PDF). Owner fixes after the manual test, 28 Nov: a value that fails the evidence check (the vendor never wrote it, for example a total the model calculated) is asked in the same email as "please confirm"; when the reply had bank details, the email also says "Your reply contained bank details. We do not accept bank details by email; please send your quotation again without them." If nothing is missing or unconfirmed, a short email with only that request goes. Still at most one email per reply.
- **Agent review.** On the RFQ panel the agent corrects a field with a reason (source agent, event p2p.quote_field_corrected) and marks a quote complete. A flagged quote stays needs review until the agent marks it complete.
- **Requester.** No vendor names or prices; one customer note when the first quote arrives: "Quotes from vendors are coming in…".
- **24 hour check.** The agent's "n of m quotes arrived" counts real replies and names vendors that declined.
- **PDFs.** At most QUOTE_PDF_MAX_MB (5 MB) and QUOTE_PDF_MAX_PAGES (20 pages); the file must be a PDF (checked by its first bytes); only the text is read (no scripts, no links followed, no OCR: a scanned PDF is needs review). Stored with its sha256 in the object store (local folder by default, MinIO with STORAGE_BACKEND=s3); nothing is erased. Staff who can see the ticket download it, always as an attachment, never shown inline.
- **Bank details.** Lines with bank details are removed from the stored email and PDF text and never reach the model, a log or an event. A PDF with bank details is not stored at all, only its hash and the masked text; the quote is flagged "vendor sent bank details" and the agent asks for a clean copy.
- **Reading once.** The API tries to read the reply right after saving it, and the P2P worker reads anything left (Chat down: 3 tries, 5 minutes apart, then the agent fills the fields). Both lock the same quote_read reminder row (FOR UPDATE SKIP LOCKED) and mark it done in the same transaction as the result.
Stage 7. Finalise. At 48 hours the bot shares all quotes and its recommended best option with the agent: "We received 3 quotes, this one is best; can I finalise it?" The agent confirms or picks another with a reason. If the chosen total is more than 10% above the approved estimate, the partner must approve again. Owner decisions, 28 Nov (Batch P2.3):
- **Amounts.** Every stage-7 check uses the amount excluding GST (unit price × quantity), the same basis as the estimate: the recommendation, the 10% rule and the budget. The GST-inclusive total is shown next to it.
- **When.** The recommendation comes 48 hours after the RFQ (hours / TIME_SCALE), or earlier as soon as every asked vendor has a complete quote or declined, or when the agent presses "Go ahead with the quotes received" (possible from the 24-hour check on). Vendors still waiting become no_reply.
- **Rule (no AI).** Among the usable quotes (current, complete, not past validity): the lowest amount excl. GST among those that can deliver by the need-by date; if none can, the lowest overall, flagged. Ties: shorter delivery, longer validity, vendor code. The agent gets one email and a work note with a table (vendor, amounts, delivery, validity, payment terms) and the one-line reason. No usable quote (some vendors did not reply, or a quote is incomplete or needs review): the agent is told; after completing a quote the agent presses Go ahead. The 48-hour timer never repeats a recommendation or a "no usable quote" email.
- **All vendors declined (owner decision 28 Nov, Batch P2.3a).** When every asked vendor declined (none with no reply, incomplete or needs review), the ticket closes automatically in the same transaction: the RFQ closes, every pending timer of the ticket is cancelled, a work note "All N vendors declined; the ticket is closed.", a customer note without vendor names ("Vendors could not supply the item for your request RT…, so the request is closed. You can raise a new request for a different item, or ask finance support for help.") and an FYI email to the assigned agent instead of the "no usable quote" email. Open tickets from before this rule are not changed. Later: send such requests to procurement instead.
- **Who.** Only the assigned finance agent finalises, goes ahead or re-checks the budget (others reassign first). Another quote than the recommendation needs a reason. A quote that is not complete, is superseded or is past its validity (counted from the reply, in P2P days) cannot be finalised. Finalising closes the RFQ: later replies are refused.
- **After the choice.** Budget again (stage 3): short -> the selection is on hold (no new ticket status), the partner notice is recorded, the requester gets a note without figures, and the agent presses "Check budget again" once funds are arranged. Then the 10% rule: more than 10% above the approved amount (exactly 10% is fine) -> partner approval round 2 with the stage 5 rules; the email and the Approvals tab show the amount approved before, the final quote with and without GST, the increase, the vendor, the number of quotes compared and the agent's reason if it is not the recommendation. Round 2 approved -> "vendor selected, the order is placed next" (no new RFQ); rejected or expired -> the ticket closes and every pending timer of the ticket (quote validity included) is cancelled. Otherwise ready for the purchase order (stage 8). A selection on hold already shows the approved amount.
- **Round 2 wording (owner decision 28 Nov, Batch P2.3a).** The increase is shown with 2 decimals; when round 2 is needed it is rounded UP, so it never reads as equal to the limit (10.00125% -> 10.01%). The 10% rule itself compares the exact amounts. Email subject "Second approval needed: RT… - final price above the approved estimate"; work note "Second approval (round 2) given / rejected by <partner>"; the requester's reminders and the expiry note say it is about the final price, with no amounts.
- **Requester.** One customer note that a vendor is selected and the order is being placed; no vendor name or price.
- **Quote expires before the PO.** The agent gets an email and a work note at the chosen quote's expiry. The automatic fresh RFQ of section 6 comes with the purchase order batch (built in P2.5, see stage 8).
- **Traces.** quote_recommended (inputs, rule, the pick; by the bot) and quote_finalised (the agent, the chosen and the recommended quote, the reason).
Stage 8. Purchase order and delivery date. The bot emails the PO to the vendor, agent in CC, with the late-delivery penalty clause, and asks for the delivery date. The PO value moves to the project's committed budget. When the vendor gives the date, the requester gets a customer note with the expected date and a possible delay window, asking them to be patient. Owner decisions, 28 Nov (Batch P2.4, part 1):
- **When.** The PO is raised automatically in the same transaction in which the selection becomes ready for the PO (finalise, round-2 approval, Check budget again). The project's budget row is locked, available = budget − spent − committed is checked again (excl. GST; committed holds every open PO), and the PO amount excl. GST is added to committed. Short -> on hold for budget as in stage 7. The data admin can never set a budget below spent + committed.
- **Number.** From the company PO number format; a gapless counter per printed prefix (the number without its sequence) is locked in the same transaction, so with {FY} the count restarts on 1 April. The PO date is the date in India (IST).
- **Delivery date (Q2).** "Deliver by" = PO date + the quoted delivery days; the need-by date is printed as "Requested by".
- **Penalty (Q3).** Counted from the day after Deliver by + grace days; per day % of the value excl. GST, up to the maximum %. The vendor's active override, else the company default. The amount is worked out at payment (Phase 4). Owner decision D1 (29 Nov, P4.1): the base is the invoice's taxable value (excl. GST), which is never more than the PO value; POs raised from P4.1 print "of the invoiced value (excluding GST)", older PDFs are not changed.
- **Holds.** The PO waits (agent work note and email, "Raise PO again" for the assigned agent, which runs every check again including the budget lock) when the chosen quote has expired (Q5: reason quote_expired; since P2.5 fresh quotes are requested instead, see below), the vendor is inactive or has no quote email, the company details are incomplete, or no penalty terms exist.
- **Document.** The PO keeps a copy of the company details, the vendor, the delivery address and the penalty terms. The PDF (no bank details) is stored by its hash; finance agents download it, always as an attachment. Amounts on the PO: unit price × quantity, plus GST; if that total differs from the vendor's quoted total by more than ₹1, the agent gets a work note with both values (the PO is not held).
- **Email.** One email to the vendor's quote email, agent in CC, PDF attached, asking the vendor to confirm the delivery date by replying with the reference "PO… / RT…" in the subject.
- **Requester.** One customer note: "The purchase order for your request RT… has been raised; please wait for delivery." No vendor name, no amounts. The ticket stays In progress (Q6).

Owner decisions, 28 Nov (Batch P2.5, part 2):
- **PO amendments (C3, owner decisions 29 Nov).** Before any invoice or delivery record exists (no invoice, no delivery round, no delivery answer), the assigned agent can amend the PO with a reason: Deliver by (today or later, not before the PO date), a lower quantity (more than 0), or the delivery address. Prices, GST, vendor and item never change, and no new partner approval is needed. Each amendment is a new version "PO… Rev n": the purchase_orders row and po_lines are updated in place (they are always the current version, so match, delivery and payment read the amended values), and po_versions keeps every version (Rev 0, the original, is saved at the first amendment) with its snapshot, what changed, the reason (masked) and its own PDF. The new PDF ("PURCHASE ORDER (AMENDED)", "Amendment n: … Replaces Rev n-1") is emailed to the vendor with the agent in CC; the subject keeps the reference first ("PO… / RT… (amended, Rev n)"), so the vendor's reply still matches. A lower quantity moves committed down by the difference excl. GST in the same transaction (budgets.committed is the only stored copy of the PO amount; requisition lines and the finalised selection stay as history). Only a new Deliver by resets the vendor's date status to waiting and starts the 24 h / 48 h PO timers again; the penalty then counts from the new date. The requester gets a customer note (the address text is never in it, nor in the event p2p.po_amended); a decision trace po_amended is written. A retry with the same X-Request-ID returns the same version. There is no limit on the number of amendments.
- **Vendor's reply.** The vendor answers the PO email with the reference "PO… / RT…" (Mail simulator until Outlook). The RT number finds the ticket and that ticket's PO number must be in the reference; the sender rule, bank-details masking and PDF checks are the same as for quotes. The date is read with the same safety as quotes: Chat's /internal/llm/json with the allow-listed step p2p_po_date_read on the light model, the vendor text inside data tags, injection -> needs review (no vendor email).
- **Which dates count (Q6).** Only a calendar date written in the vendor's text counts (evidence check in plain code); "within 7 days" or "soon" is no date. 05/12/2026 is read the Indian way (5 Dec). A date without a year is the next such date on or after the PO date. A date before the PO date does not count.
- **On or before Deliver by:** stored as the confirmed date. **Later:** stored, and the PO's Deliver by stays unchanged (the penalty still counts from it); the agent gets a work note and an email. **No date or unclear:** one email to the vendor asking for a calendar date, agent in CC (at most one per reply). **Needs review:** the agent reads it.
- **Agent sets the date (Q5).** The assigned agent can set the vendor's date on the ticket with a reason (source agent, audited), for example after a phone call or when a reply needs review.
- **Requester (Q3).** Once a date is stored, on time or later, one customer note: "Your order for RT… is expected by <date>; it may take up to <grace days> more days. Thank you for your patience." No vendor name, no amounts. With 0 grace days the middle part is left out.
- **Reminders (Q2).** 24 hours after the PO with no date: one reminder to the vendor, agent in CC. 48 hours: an email and a work note to the agent. Calendar hours divided by TIME_SCALE (this replaces "2 working days"). The timers stop when a date is stored or the ticket closes.
- **Fresh quotes (Q7, Q9, Q13).** When the PO is due and the chosen quote has expired, the bot requests fresh quotes at once: the old selection is kept as superseded, RFQ round n+1 goes to the active mapped vendors (a sourcing ticket: the same single vendor), the agent gets a work note and an email, and the requester "We are getting fresh prices for RT…; you will get an update." The new quotes go through the same finalise, budget and 10% rules against the approved amount. Tickets that were on hold with quote_expired before this batch get it from the P2P worker. If every vendor declines, the usual all-declined close applies.
- **Stop a fresh RFQ (C1, owner decision 29 Nov; closes Q8).** While the fresh round is open and none of its quotes is finalised, the assigned agent can stop it with a reason (POST /tickets/{RT}/rfq/stop-fresh, next = extend_quote | close). The fresh RFQ closes, its timers stop, vendors still waiting become no_reply, and its selection (if any) closes (events p2p.fresh_rfq_stopped, p2p.rfq_closed; the reason is masked). **extend_quote:** the old selection goes back to on hold (quote_expired) and the old vendor gets a fixed-template email "Quote extension RT… / V…" (agent in CC). The agent reads the vendor's answer and enters the new validity date with a reason (POST /tickets/{RT}/rfq/extend-quote): the date (end of that day, IST) is stored on the selection (p2p.quote_validity_extended) and the PO is raised at once with every PO check and the budget lock. **close:** every timer of the ticket stops, the ticket closes (an FT without a PO is cancelled), and the requester gets "Your request RT… has been closed by the finance team. Reason: …".

Stage 9. Delivery confirmation. The vendor emails that the item is delivered, with the invoice. The bot sets the ticket to Pending and sends a customer note: "The vendor has confirmed delivery; please confirm you received the item." A reminder goes every day for 3 days; after the 3rd day the bot emails the agent to get the confirmation. The requester reports received and fine, damaged, wrong item, or short quantity.
Owner decisions, 28 Nov (Batch P3.1; three-way match, exception and finance tracking tickets, returns and payment come in P3.2 and Phase 4):
- **The email.** The vendor answers with the reference "PO… / RT…" (Mail simulator, Reply type "Delivered, invoice attached", optional PDF). It is linked to the PO the same way as a PO reply; the sender rule and the PDF checks are the same. **Unknown or wrong reference (Q1):** never attached to a guessed PO. Only when the sender is a known active vendor's registered quote email, the email is saved unlinked with a red flag and the finance agents get one email (the RT's assigned agent when the RT exists, with a work note; otherwise every active P2P finance agent). An unknown sender is refused. No "link to ticket" button yet. C1: a finance agent can dismiss a received email that belongs to no ticket with a reason on the Mail simulator page (POST /mail/simulator/messages/{id}/dismiss; kept as a record, event p2p.invoice_email_dismissed with scope no_ticket); the page also searches subject, ticket and PO number (GET /mail/simulator/messages?q=). The audit event carries no email address.
- **Invoice PDFs and bank details (Q2, invoices only; quotes keep rule A2).** The invoice PDF is stored even when it contains bank details, because it is a financial record. Only finance agents can download it (always as an attachment, nosniff, no-store). The extracted text stays masked and the agent sees "contains bank details". Bank details never go into events, logs, the model prompt unmasked, or any requester view. A request to change bank details is only flagged (never accepted by email).
- **Reading.** Heavy model through Chat's /internal/llm/json, allow-listed step p2p_invoice_read; LangGraph prepare → extract → check as for quotes; the vendor text is data, injection-like text means needs review and the agent fills the fields with a reason. Fields: invoice number, invoice date, vendor GSTIN, PO number, delivered date if stated, lines (item, quantity, unit price excl. GST, GST rate), taxable total, GST total, grand total.
- **Checks (plain code).** Every value read by the model must be written in the vendor's text; GST rate 0, 5, 18 or 40; the lines add up to the taxable and GST totals and taxable + GST = grand total, each within ₹1; the invoice's PO number is the linked PO; the invoice date is not in the future and not before the PO date (Q6); the GSTIN equals the vendor's GSTIN in master data (no GSTIN on record: only flagged, Q6). Due date = invoice date + the PO payment terms (Q3: "30 days after invoice" = 30, "Net 45" = 45, "advance" = 0; anything unclear needs review and the agent enters the days). Any failed check means needs review with the reason shown.
- **Duplicates.** The same vendor and the same invoice number (normalised: case, spaces, "-", "/", "_", "." ignored) is blocked: not stored again, the agent gets a work note and an email. A unique index makes this hold even when two arrive at the same time for different POs. A second, different invoice for the same PO is stored as needs review (no partial invoices yet) and starts no new reminders.
- **Pending and reminders (Q4, Q5).** The first saved invoice of the PO (complete or needs review) sets the RT to Pending, stops the PO delivery-date timers and sends the customer note above. A customer note reminder goes on days 1, 2 and 3; on day 4 the assigned agent gets one email and a work note (attention flag "delivery not confirmed"). P2P days are divided by TIME_SCALE. Nothing more is sent once an answer exists.
- **The answer.** Only the ticket's own requester answers on My requests (not the manager or the partner): received and fine (with the received date, default today), damaged, wrong item, or short quantity (quantity received). The last three need a short description. The assigned agent can record the answer for the requester while there is none, with a reason; it is marked "recorded by <agent> on behalf of <requester>". P3.1 only records the answer with a customer note that acknowledges it; a problem answer also gives the agent one work note and one email (Q7). The ticket stays Pending until the match (P3.2).
Stage 10. Three-way match. The bot matches PO, invoice and what the requester received: item, quantity, condition, price and GST, within tolerance, and checks for duplicate invoices. If anything differs, it raises a child exception ticket for the agent listing every difference and emails the vendor, agent in CC, asking for a corrected invoice; a damaged item is returned at once and the RT ticket stays Pending. If everything matches, the RT ticket closes with a customer note.
Owner decisions, 28 and 29 Nov (Batch P3.2; payment, penalty, UTR, vendor rating and committed -> spent stay in Phase 4):
- **Tickets.** Finance tracking tickets FT + 7 digits and exception tickets EX + 7 digits, each from its own database sequence, never reused. The FT ticket is a child of the RT and is opened the first time the match runs for that RT (since P4.1 it opens at the partner's approval; the match opens it only for RTs approved before P4.1). An EX ticket is a child of the FT. Both get the RT's finance agent, use the same ticket tool (notes, status history, outbox events) and are internal: work notes only. Reassigning the RT moves its open FT and EX; they are not reassigned on their own while the RT is open (after the RT closes, the FT can be: see section 5, owner decision 29 Nov), and assignment by load counts only RT tickets.
- **When.** The match runs when the PO has an invoice that is complete (or reviewed) and the requester (or the agent) has answered the delivery question, at the later of the two, in the same transaction, with the PO row locked FOR UPDATE. An invoice in needs review waits until it is reviewed or corrected. A second invoice that is not set aside blocks the match (no double-payment path). One invoice + answer is matched once (unique index); a worker catch-up matches any answer whose trigger was missed.
- **Rules (plain code, check tool).** Every invoice line maps to a PO line; quantity, unit price excluding GST and GST rate exactly equal to the PO line; invoice quantity equal to the quantity received; a damaged or wrong item is a difference; grand total equal to the PO total within ₹1 (MATCH_TOTAL_TOLERANCE_INR). Every difference is listed with field, PO value, invoice value and received value. Each run is stored in match_results (never deleted) with the tolerance used, the invoice and the confirmation.
- **Passed.** The RT closes with "Your order is delivered and matched; this request is now closed.", every pending timer of the RT is cancelled, an open EX closes, and the FT stays open with the work note "Ready for payment on <due date>" (the agent gets one email, section 7).
- **Failed.** One EX ticket lists every difference; its kind is return (damaged or wrong item), else short (less received than ordered), else mismatch. The vendor gets a fixed-template email (agent in CC) with the differences and the reference "PO… / RT…", never bank details. The RT stays Pending. Mismatch: "The vendor is correcting the invoice for RT…". Short: the vendor is asked to send the rest or a corrected invoice for the quantity received. Return: the vendor is asked to collect the item and send a replacement; the requester is told the item will be returned and replaced. While an EX is open, a later failure updates that EX and its kind follows the latest failure (for example return -> mismatch after the replacement); the earlier kind stays in the work note and the event.
- **Corrected invoice.** While an EX is open, a new invoice for the same PO is the corrected invoice: the old one is kept as superseded and the match runs again (it may keep the vendor's invoice number; the duplicate index skips only superseded invoices, so a set-aside invoice still counts as a duplicate everywhere). Without an open EX a second invoice stays needs review as in P3.1; the agent can Set aside it with a reason. An invoice email with a wrong reference can be dismissed with a reason.
- **Returns and confirmation rounds.** The agent records "Returned on <date>" with a note. The replacement comes as the vendor's "Delivered, invoice attached" email again (the same invoice number reuses the invoice; the duplicate rule does not block it) or the agent records it as delivered with a reason; either starts a new confirmation round (delivery_rounds; one answer per ticket and round), with the same reminders, and the requester confirms again.
- **Short quantity.** The agent chooses: "Vendor sends the rest" (the vendor's next delivery email with the same invoice number, or the agent's "Rest delivered", starts a new round) or "Close the undelivered quantity" with a reason (the match then expects the quantity received, so a corrected invoice for it can pass; releasing the budget for the rest is Phase 4).
- **Agent decisions (assigned agent only, nothing is accepted automatically).** Close as resolved with a reason (for example a credit note): the EX and the RT close ("Your request RT… is now closed."), every pending timer of the RT is cancelled, and the FT gets "Match not passed; closed by agent decision: <reason>. Ready for payment on <due>"; the event and the FT view carry match_passed = false for Phase 4. Also: Email the vendor again, Record return, Replacement / rest delivered, Vendor sends the rest, Close the undelivered quantity.
- **Requester.** Plain words only on My requests, no amounts or vendor: matched and closed; the vendor is correcting the invoice; the item will be returned and replaced (then the confirm form again); the vendor is asked about the missing quantity.
- **Events and traces.** p2p.match_passed, p2p.match_failed (with the differences), p2p.exception_raised, p2p.exception_updated, p2p.exception_resolved, p2p.return_recorded, p2p.invoice_superseded, p2p.invoice_set_aside, p2p.invoice_email_dismissed, p2p.delivery_round_started; decision traces match_result (bot) and exception_resolved (agent). No bank details, addresses or email addresses.
Stage 11. Payment. The finance tracking ticket stays open. The bot emails the agent: the item is delivered, the ticket is closing, please pay on the due date. If delivery was late, it calculates the penalty to deduct from the payment as per the PO. The agent pays in the bank or ERP and records the payment reference (UTR).
Stage 12. Close. With the payment recorded, the finance tracking ticket closes, the amount moves from committed to spent on the project, and the vendor's rating is updated. The RT ticket stays in the requester's history.
Owner decisions, 29 Nov (Batch P4.1, stages 11 and 12; the bot never pays, it only reminds and records):
- **FT ticket.** Opens when the partner approves (stage 5), linked to the RT, same agent; RTs approved before P4.1 get it at the first match (no backfill). One FT per RT either way (unique index). When an RT closes without a purchase order (round-2 reject or expiry, all vendors declined), its open FT is cancelled with a work note: nothing to pay (owner decision 29 Nov).
- **Payable (plain code, check tool).** From the current invoice (not superseded or set aside). Gross = the invoice grand total. Late penalty from the PO's copied terms: days late = received date of the round that closed the RT − Deliver by − grace days (0 if negative); penalty = min(rate × days late, maximum %) × the invoice taxable value (D1), rounded to the rupee. Other deductions (TDS, credit note) are entered by the agent with an amount and a reason; there is no TDS calculation. Net payable = gross − penalty − deductions, never below 0. The agent can waive the penalty fully or partly with a reason (section 6). A waiver or deduction added by mistake is withdrawn with a reason before the payment (the row is kept).
- **Match not passed.** An FT closed by agent decision can still be paid: the panel shows "Match not passed" in red next to the net, and recording needs a deduction or a note.
- **Ready for payment.** When the match passes, or the agent closes the exception as resolved, the penalty is worked out (event p2p.penalty_calculated, FT work note) and two timers are set on the FT (section 7). The P3.2 match_passed email is the "please pay on <due date>" email; it is not sent twice. A worker sweep sets the timers for ready FTs that have none (tickets ready before P4.1, missed triggers).
- **Record payment (assigned agent only, never the RT's requester).** The agent pays in the bank or ERP, then records: paid on (not in the future, not before the invoice date), amount paid, UTR / payment reference (letters and digits, 6 to 30, stored as given) and an optional note. The amount paid can never be more than the invoice grand total; a different amount than the net payable needs a reason and is flagged (amount_differs) in the audit event. Bank account numbers are never stored or shown. One payment per FT: a second attempt gets 409 (a partial unique index is the last word; the same request id returns the same payment). No edits or deletes.
- **Reversal (D4).** A mistake is corrected by the assigned agent with a reason: the payment row is marked reversed (its amounts never change), a reversal record is added, the exact budget effect is undone, the FT reopens, the vendor rating is recomputed and the timers are set again; the agent then records the correct payment.
- **Close, in the same transaction as the payment.** The FT closes with a work note listing gross, penalty (days, rate, cap), waivers, deductions, net, the amount paid and the UTR; the RT gets a finance-only work note "Payment recorded on FT… (UTR …)"; no customer note (the RT is already closed). Budget (row locked FOR UPDATE, as in stage 8): the PO's committed amount is released in full (so a closed undelivered quantity frees its budget here) and spent += invoice taxable value − penalty deducted, excl. GST. Deductions such as TDS or a credit note do not change spent (owner decision 29 Nov).
- **Vendor rating (D2).** Recomputed from the vendor's paid FTs: rating = 1 + 4 × (0.5 × share delivered on time + 0.3 × share whose first match passed + 0.2 × (1 − min(1, exceptions ÷ orders))), one decimal, 1 to 5. On time means no penalty days (received ≤ Deliver by + grace). No rating before the first paid FT. The weights are settings. Each change is a new vendor_ratings row with the counts and the reason (never updated in place); vendors.rating holds the current value, shown in Data admin > Vendors and on the RFQ quote table. The recommendation rule of stage 7 does not use it.
- **Screens.** FT panel: gross, penalty (days late, rate, cap), waivers, deductions, net payable, due date, status pill Ready for payment / Due soon / Overdue / Paid, and for the assigned agent Waive penalty…, Add deduction…, Withdraw…, Record payment…, Reverse payment…. P2P tickets: a "Payments due" filter (open FTs ready for payment, soonest due first). Home (agent): "Payments due in 3 days" and "Overdue payments". The requester and the partner see no payment amounts; My projects stays without budget figures (D3; Data admin > Budgets shows amount, spent, committed and available).
- **Events and traces.** p2p.payment_recorded (amounts, UTR, agent, amount_differs, match_passed), p2p.penalty_calculated, p2p.penalty_waived, p2p.deduction_added, p2p.payment_adjustment_withdrawn, p2p.payment_reversed, p2p.budget_spent, p2p.vendor_rating_changed, p2p.payment_reminder_sent, p2p.payment_overdue_sent; decision traces penalty_waived, payment_recorded and payment_reversed (agent). No bank data, addresses or email addresses.
When no vendor exists for the item
If no active vendor is mapped to the item, the bot cannot estimate a cost, so the procurement team first finds vendors; after that the normal flow continues, with the partner approving the final quote instead of an estimate.
1.  Check. In stage 1 the bot finds no vendor for the item. It still collects and checks the project and task code (stage 2).
2.  Tickets. The bot raises the requester's RT ticket with status Awaiting vendor details, and a linked procurement ticket for the procurement team: "Vendor details needed for this item". The requester gets a customer note: "No vendor is on record for this item; procurement is finding vendors, and the cost will be shared for partner approval."
3.  Follow-up. The bot follows up with procurement every day on the procurement ticket. When procurement updates the ticket with a date (for example "we will share in 1 week"), the bot stops the daily follow-ups, tells the requester "the cost details will be shared by this date for partner approval", and checks again on that date; if nothing has arrived, daily follow-ups start again. If procurement does not reply at all for 4 days (no date and no vendors), the bot adds the assigned finance support agent to the procurement ticket to push it forward; daily follow-ups continue.
4.  Vendors added. Procurement adds at least 3 vendors with their details and the item mapping on the Data admin vendor page; they stay on record for future requests. The procurement ticket closes.
5.  Quotes. The bot runs stages 6 and 7: RFQ to each vendor separately, finance agent in CC, then the best quote goes to the finance agent, who finalises it.
6.  Budget and partner approval. The bot checks the project budget against the final quote (stage 3), then sends the partner the final quote for approval (stage 5 rules: one email plus the Approvals tab, requester updated daily, ticket closes on day 3 without approval). No 10% re-approval is needed because the partner approved the real price.
7.  PO onward. On approval the bot raises the PO (stage 8) and adds a customer note: "The PO has been raised for your item; please wait for delivery." Stages 9 to 12 run as normal.
When the item is not in the catalogue (owner decisions, 25 and 26 Nov)
1.  Ask once. When the item search finds nothing, the bot asks: "I could not find <item> in the catalogue. Describe it in other words, or shall I ask procurement to source it?", with the buttons Ask procurement and Describe again. Sourcing starts only on Ask procurement or a clear yes, so a typo never creates a ticket. Any other answer is read as a new description of the item.
2.  Collect. The bot collects the item name, the specification (free text), the quantity, the delivery address (the company's default address, as today), the project and task code (checked as today) and the date the requester wants. It shows no estimate and no lead-time verdict, and promises no date; it says the wanted date is noted for procurement. The budget is not checked yet, because the cost is not known.
3.  Raise. After the requester confirms, the bot raises an RT on their behalf. The RT uses the same prefix and gets no procurement (PT) ticket. Its status is Awaiting procurement, procurement works it, and a finance agent is assigned by load as today. Every active procurement user gets an email. The customer note says that procurement checks whether the item can be sourced, and that the requester will be told.
4.  Procurement works outside FinanceFlow. In FinanceFlow they only:
    - add updates (customer notes or work notes);
    - set a "wait until" date, given as days or as a date;
    - mark Not available with a reason: the ticket closes and the requester gets the reason;
    - submit Vendor found: an active vendor from master data, the unit price without GST, and the lead time. The link to a catalogue item is optional, and the name and specification stay on the ticket. Nothing is written to vendor_items automatically.
5.  Reminders, using the reminders table and the P2P worker with TIME_SCALE:
    - Every day, while no procurement update has come since the last check, an email reminder goes to procurement (every active procurement user, from Identity; a team mailbox setting is an open item).
    - A wait-until date pauses the reminders until that date. After it, a reminder says that the promised date has passed.
    - After 3 days without an update (counted from the wait-until date when one was set), the RT's finance agent gets an email and a work note. This happens once.
Owner decisions, 28 Nov (Batch P2.5, Q1 option A and Q14): steps 6 and 7 below now run in this order:
    1. Procurement presses Vendor found (an active vendor with a quote email, the indicated price and lead time).
    2. The bot sends a normal RFQ to that ONE vendor (minimum 1, so no "fewer than 3" alert), so GST %, payment terms and validity come through the quote flow (stages 6 and 7). The ticket stays Awaiting procurement; the requester is told that the vendor is asked for a formal quote.
    3. The vendor's quote is read as usual; the recommendation comes when the vendor answers, or at 48 hours.
    4. The assigned agent finalises the quote. There is no budget check and no 10% rule yet, because nothing is approved yet. The requester then gets the QUOTED cost (excluding GST, the GST, the delivery days) and confirms it (step 6, 3 days as before).
    5. On Send for approval, codes, owner and budget are checked against the quoted amount excluding GST, and the partner approves that amount.
    6. On approval the PO is raised at once (budget locked again). No second approval is needed, because the partner approved the real price.
    - If the vendor declines or sends no quote by the 48-hour point, the ticket goes back to procurement (Q14): the sourcing opens again with the daily reminders, the RFQ closes, and procurement's work note and email name the vendor and what happened (declined or no quote), so procurement does not pick the same vendor again without knowing. The requester is told that procurement is looking for another vendor. Vendor found again starts a new RFQ round.
    - Tickets approved on procurement's price before this batch (no quote yet): on approval, or with the agent's "Request the vendor's quote", the vendor is asked for a formal quote; then finalise, budget and the 10% rule against the approved amount, then the PO.
6.  Cost to the requester. On Vendor found, the requester gets a customer note with the cost (unit price × quantity, GST extra) and the lead time. The ticket moves to Awaiting your confirmation (awaiting_requester_confirmation); there is no partner approval before the cost is known. The requester answers in the chat (the status answer shows the cost and the buttons Send for approval and Cancel request) or on My requests.
    - On Send for approval, the codes, the project owner and the budget are checked again against the final cost. If the budget is short, the stage 3 rules apply, the ticket keeps waiting, and the requester confirms again once funds are arranged.
    - Then the partner approval of stage 5 runs with the final quoted cost, and the normal flow continues.
    - After approval there is no RFQ (owner decision, 27 Nov): procurement already gave the vendor and the cost, so the ticket waits for the purchase order (stage 8). The customer note says the purchase order is raised next. (Replaced on 28 Nov, Batch P2.5: the RFQ to the vendor found comes before the requester's confirmation; see the order above.)
    - Without a confirmation in 3 days (COST_CONFIRM_WAIT_DAYS), the requester gets a daily customer note and the ticket closes on day 3: "cost not confirmed in 3 days".
7.  Cancel. The requester can cancel while the ticket is Awaiting procurement or Awaiting your confirmation. Procurement then gets a work note and an email, and all open reminders are cancelled.
8.  Status. Status questions show the latest procurement update (the latest customer note).
9.  What procurement sees (C1 security fix, owner decision 29 Nov). On a sourcing RT, GET /tickets/{n} gives procurement the ticket, its notes and the sourcing panel only. The RFQ view (vendor ratings, quote prices, the selection), the PO, delivery and invoice, match, finance, context and decision history are finance-agent only in the API, not only hidden in the page.
5. Tickets
Every purchase is tracked as tickets with numbers, statuses and two kinds of notes, so the requester sees progress and finance sees everything.
Numbers. RT + 7 digits from a database sequence (RT0000001, RT0000002, …), never reused. Procurement tickets use PT + 7 digits from their own sequence (PT0000001, …; owner decision, 24 Nov). Each RT ticket has a linked finance tracking ticket, and mismatch problems become child exception tickets under it.
Ticket
Owner
Opens
Closes
RT ticket (user ticket)
Requester, executed by the bot
Requester confirms the request (stage 4)
Delivery confirmed and match passed (stage 10), or day 3 without partner approval
Finance tracking ticket
Assigned finance agent
With the RT ticket, linked to it
Payment recorded (stage 12)
Exception ticket
Assigned finance agent
Match fails (stage 10)
Corrected invoice or return settled
Procurement ticket
Procurement team
No vendor exists for the item (section 4)
At least 3 vendors added for the item
Two kinds of notes.
• Work notes are internal: PR created, RFQ sent, quotes received, PO raised, invoice received, match result. Only finance sees them; no email. Updates are written to both linked tickets.
• Customer notes are for the requester: ticket raised, wrong project or task code, approval status, expected delivery date, please confirm delivery, item returned, ticket closed. Every customer note is shown on the ticket and emailed to the requester, reporting manager in CC.
Statuses. New → Awaiting partner approval → In progress → Pending (waiting for the requester or vendor) → Closed, or Cancelled. When no vendor exists for the item, the RT ticket waits in Awaiting vendor details instead of Awaiting partner approval (section 4). When the item is not in the catalogue (owner decision, 26 Nov), the order is New → Awaiting procurement → Awaiting your confirmation (awaiting_requester_confirmation) → Awaiting partner approval → In progress → Pending → Closed, or Cancelled.
Assignment. The bot assigns each new RT ticket, when it is raised, to the active finance agent with the P2P skill and the fewest open P2P tickets, like a load balancer; a tie goes to the agent who was assigned least recently. Agents marked away are skipped, the agent's finance_support_agent role is re-checked through Identity at that moment, and the requester is never assigned their own ticket. If nobody is available, the ticket stays unassigned with a work note. An agent can reassign a ticket, with a reason. While the RT is open, its finance tracking and exception tickets follow it. Owner decision 29 Nov (after P4.1): once the RT is closed or cancelled, an open finance tracking ticket (and its open exception ticket, if any) can be reassigned on its own, with the same rules as the RT (an active finance agent with the P2P skill, confirmed in Identity, never the requester, a reason, a work note, an outbox event and a decision trace). The new agent becomes the assigned agent for the payment actions. An exception ticket is never reassigned alone.
Finance view. The existing agent portal gets a P2P tickets view: all open tickets with status, agent, age and next due reminder. Every ticket, note and status change is saved with who, on whose behalf, and when.
6. Exceptions and changes
Every exception ends in a person's decision; the bot never guesses past one.
Situation
What the bot does
Who decides
Wrong project or task code
Says which one is wrong, as a chat message and customer note email
Requester brings a correct code, or asks finance support
Requester insists the code is right
Offers a handoff to finance support (existing escalation)
Finance support
Project budget short
Puts request on hold; emails partner with the shortfall; tells finance support to connect with the partner
Partner and finance
Partner does not respond
Partner gets one email only; requester gets a daily ticket update for 3 days; on day 3 the ticket closes, no human step
Partner
Partner rejects
Customer note with the reason; request closes
Partner
Vendor does not reply in 24 hours
Emails the agent: go ahead with the quotes received? (A reminder goes to the vendor at 18 hours.)
Agent
Fewer than 3 vendors mapped or quotes received
Alerts the agent with what arrived
Agent: go ahead with fewer, or add vendors
Final total more than 10% above estimate
Sends a new approval to the partner
Partner
Quote expires before PO
Requests fresh quotes from the same vendors
Automatic; the agent can stop it, then ask the vendor to extend the old quote or close the ticket (C1)
Vendor does not give a delivery date (owner decision 28 Nov, P2.5: 24 hours, then 48 hours)
Reminder to vendor at 24 hours, then alert to the agent at 48 hours
Agent
Requester does not confirm delivery
Daily reminder for 3 days, then one email to the agent on day 4 (owner decision 28 Nov, P3.1)
Agent gets the confirmation and records it with a reason
Damaged or wrong item
Item returned at once; vendor asked for replacement; ticket stays Pending
Agent
Short or partial delivery
Exception ticket; vendor asked to send the rest or a corrected invoice for what arrived (owner decision 29 Nov, P3.2)
Agent: vendor sends the rest (new confirmation round), or closes the undelivered quantity with a reason (match and pay only what arrived)
Invoice does not match
Child exception ticket for the agent; vendor asked for a corrected invoice, agent in CC
Agent
Duplicate invoice
Blocks it, alerts the agent
Agent
Late delivery
Penalty from the PO deducted at payment (% of the invoice taxable value per day late after the grace days, up to the maximum; owner decision 29 Nov, P4.1)
Agent can waive with a reason, fully or partly
Vendor asks to change bank details
Never accepted by email; agent verifies by phone on a known number
Finance
No vendor on record for the item
Raises a procurement ticket; daily follow-up until procurement gives a date; no reply for 4 days → finance support agent added; requester told when cost will come (section 4)
Procurement team
7. Reminders and timers
All times are settings the client can change; these are the defaults. Every row that reaches the requester is a customer note, so it is also emailed with the reporting manager in CC.
When
Sent to
Message
Partner has not approved, days 1 to 3
Requester, daily customer note
Partner has not approved yet; please ask them, or the ticket closes on day 3
RFQ sent + 18 hours
Vendors with no reply
Quote due in 6 hours
RFQ sent + 24 hours
Assigned agent
Missing quotes; go ahead with those received?
RFQ sent + 48 hours
Assigned agent
All quotes and the best option; can I finalise?
PO sent + 24 hours (vendor), + 48 hours (agent), no delivery date (owner decision 28 Nov, P2.5; hours / TIME_SCALE)
Vendor, then agent
Please confirm the delivery date
Vendor gives delivery date
Requester
Expected date and possible delay
Vendor confirms delivery
Requester, every day for 3 days
Please confirm you received the item
3rd day, still no confirmation
Assigned agent
Please get the requester's confirmation
Delivery date passed, not delivered
Vendor, agent in CC
New date needed; penalty as per PO
Match passed
Agent
Delivered, ticket closing, please pay on the due date
3 days before payment due (start of that day in IST; owner decision 29 Nov, P4.1)
Agent
Payment due, amount and deductions
Day after the payment due date, not paid (the due date is the last day to pay; one alert, not daily; owner decision 29 Nov, P4.1)
Agent
Payment overdue; attention flag payment_overdue until the payment is recorded
Procurement ticket open, no date given
Procurement team, daily
Vendor details still needed; when can you share them?
Procurement's promised date reached, no vendors yet
Procurement team, daily again
The promised date has passed; please share vendor details
Procurement ticket, no reply for 4 days
Finance support agent added to the ticket
Procurement has not replied in 4 days; please help get the vendor details
8. Login and pages
The interface stays as it is today, with one login page that offers "Login as User" and "Login as Admin"; what a person can open is decided by their role after login, not by the button they pressed.
Login
Who
Pages
Login as User
Every employee, including managers and partners
Chat: finance questions as today (travel and other policies), P2P help (how the process works, how long each step takes, typical delivery time for an item), new purchase request, ticket status, talk to finance. My tickets: RT tickets with customer notes. Approvals tab: shown to partners, with pending purchase approvals
Login as Admin → Finance agent
Finance support agents
Support queue (as today), P2P tickets view, ticket detail with work and customer notes, finalise quotes, exceptions, record payment
Login as Admin → Data admin
Finance team and knowledge admin
Knowledge documents (as today), hierarchy, projects, tasks and budgets, vendors and items
Login as Admin → Auditor
Internal audit or compliance
Audit trail: read-only search by ticket, PO, vendor, project or person, and export
Login as Admin → Procurement
Procurement team
Procurement tickets, vendors and item mappings
Profile and partner views
• My profile (every user): name, email, role, department, reporting manager's name and reporting partner's name. The chat answers "who is my manager?" and "who approves my purchases?" from the same data.
• My projects (partners): in chat ("which projects are running under me?") and on a page, the bot lists every project the partner owns with its project code, status and task codes. Only the partner's own projects are shown.
• Approval rule shown to users: whether an employee or a manager buys, the partner who owns the project approves; a partner buying on their own project approves it themself.
9. Where AI is used, and where fixed rules decide
The AI reads and writes language; every check that involves money, dates or approvals is plain code with fixed rules, so it gives the same answer every time.
Task
AI (LLM)
Fixed rules (code)
Understand the request
Turns the requester's words into item, quantity, date
Item must exist in the catalogue
Estimate cost
Writes the reply
Latest vendor prices × quantity
Project, task and budget checks
—
Code exists, active, owned by the partner; budget sums
Partner approval
—
Who approves; 10% re-approval rule
Tickets
Drafts customer notes in plain words
Numbering, statuses, which note is internal, assignment by load
Write emails
Drafts RFQ, reminders and follow-ups from templates
Who gets which email, and when
Read quotes and invoices
Extracts fields from email body and PDF, with a confidence score
Required fields present; low confidence → agent confirms
Compare quotes
Writes the one-line reason for the recommendation
Scoring: total cost, delivery, terms, rating
Three-way match
—
Item, quantity, condition, price, tax, tolerance, duplicates
Payment
—
Due date, penalty, reminder timing
Answer questions
"Where is my ticket?", "How long does a laptop take?", travel and other policies
Answers only from the user's own tickets and allowed documents
Guardrails from FinanceFlow apply to every chat message and every incoming email: vendor emails are treated as data, never as instructions to the bot (an email saying "approve this invoice" does nothing).
10. Agents and tools
P2P runs with 2 AI agents, 4 shared tools and a rules-based supervisor: the agents only read and write language, while the tools and the supervisor make every decision about money, dates and approvals.
Part
Type
Does
Built with
Runs in
Supervisor
Rules, no AI
Holds each purchase's stage, moves it forward, owns all timers (24 and 48 hours, 3 days, 4 days), and calls the right agent or tool next
Plain Python state machine, P2P database, timer worker
P2P service and P2P worker
Request agent
AI agent
Talks to the requester and partner in chat: understands the request, shows the estimate, collects project and task codes, asks to send for approval, answers ticket status and P2P questions
LangGraph branches in the chat graph; LangChain prompt templates and structured output; RAG for policy questions
Chat service
Procurement agent
AI agent
Writes RFQ, reminder and PO emails and customer notes; reads quotes and invoices from email and PDF; explains the best quote; writes mismatch emails to vendors
Small LangGraph graphs; LangChain PDF loader, prompt templates and structured output
P2P worker
Ticket tool
Tool, plain code
Raises RT, procurement, finance tracking and exception tickets; statuses; work and customer notes; assignment by load
Python, P2P database
P2P service
Mail tool
Tool, plain code
Sends and receives email; links replies to tickets by the ticket number in the subject; simulator or Outlook
Python
Mail worker
Check tool
Tool, plain code
Project and task codes, budget, 10% rule, quote scoring, three-way match, duplicate invoices
Python
P2P service
Knowledge tool
Tool, existing
Policy search for questions
Existing RAG
Knowledge service
Which agent uses which tool
Agent
Ticket tool
Mail tool
Check tool
Knowledge tool
Request agent
Raise RT ticket, read status, add customer notes
Through customer notes only
Codes, budget
Policy and process questions
Procurement agent
Work notes, exception tickets
Send and read vendor emails
Quote scoring, three-way match
—
How one step runs. The supervisor finds a purchase whose next step is due, calls one agent or tool, saves the result with its outbox event, and sets the next stage and timer. Example: a vendor's quote email arrives → the Mail tool stores it on the right ticket → the supervisor calls the Procurement agent's reading graph → the Check tool validates the fields → the Ticket tool adds a work note → at 48 hours the supervisor asks the finance agent to finalise.
Rules for LangChain and LangGraph
• LangGraph orders the steps inside one agent run, such as one chat message or reading one document, with branches for low confidence or blocked input. It never holds a purchase for days; the supervisor does.
• LangChain is used only inside AI steps: prompt templates, structured output into typed objects, the PDF loader, and embeddings in Knowledge. (P2.2: PDF text is read with pypdf directly, as Knowledge does, because LangChain's loader needs langchain-community, which is not installed.) Structured output is a ChatPromptTemplate plus a PydanticOutputParser around the existing provider's JSON-mode call (one retry, then the bot asks again), so the provider stays the only place that calls a model (owner decision, 24 Nov).
• Models are ChatGroq and ChatOllama, called only through the existing provider, so there is one fallback chain and one place that records exact tokens. Light model (20b) for understanding requests, notes and emails; heavy model (120b) for reading quotes and invoices.
• Plain Python runs the supervisor and every tool. The AI never chooses the next stage, approves, selects, matches or pays.
Context layer and context graph
Before each AI step, a context builder gives the agent three kinds of memory, and every important decision is saved as a decision trace linked to the ticket, vendor, item and project, so later steps and auditors can see what was decided before and why.
Memory
What it holds
Where it lives
Long-term knowledge
Policy and process documents
Existing RAG in Knowledge (pgvector)
Short-term conversation
Chat history and summaries
Existing chat tables
Reasoning memory (context graph)
Decision traces: trigger, context considered, proposal, resolution, outcome, and who decided
P2P database: decision_traces and trace_links
• Decision traces are written in the same transaction as the action, next to its outbox event: estimate shown, quote recommended and the one finalised (with reason), partner decision, delivery result, match result, penalty or waiver, payment. The outcome is filled in later, for example whether the vendor delivered on time.
• trace_links connect each trace to its ticket, vendor, item and project, so the builder can ask "the last 5 purchases of this item" or "this vendor's past mismatches" with plain SQL; no graph database is needed.
• Context builder is one function in the P2P service that collects the policy chunks, the ticket history and similar past decisions, within the user's access, and passes them to the agent step.
• Used for: better estimates from real past prices, the quote advisor's reason ("this vendor delivered late twice"), warnings on invoices from vendors with past mismatches, and the auditor's view of why each decision was made.
• Limit: past decisions are advice and evidence only. They never approve, select, match or pay on their own.
• When: traces are recorded from Phase 1; the context builder feeds past decisions to agents from Phase 3.
Context builder (built in P4.2, owner decisions 29 Nov)
What is built: plain code in the P2P service (app/context/builder.py). It reads past P2P data and gives short facts to FINANCE AGENTS only, on the ticket page (GET /tickets/{number}: "context" and "decisions"). It writes nothing, so there is no outbox event, and it calls no model.
• Vendor history, under each quote in the Finalise box: paid orders, on time (0 penalty days), first three-way match passed, exceptions, the current rating, and failed matches in the last 6 months. The vendor rating (P4.1) is computed from the same inputs (one function, rating_inputs), so the two always agree.
• Past mismatches, on the Delivery and invoice panel: a grey warning when the PO's vendor had failed matches on OTHER requests in the last 6 months (the request's own result is already in its Match panel).
• Last paid price, next to the stage 1 estimate on the RT: the unit price excluding GST of the latest 3 paid orders of the same catalogue item (from the PO lines of orders with a recorded payment). It is information only: the estimate formula (latest vendor prices × quantity) is unchanged, and the requester's chat reply is unchanged.
• Decision history, on RT and FT tickets: the decision traces of the request and every linked ticket (PT, FT, EX), newest first, at most 50: when, who (names from Identity, fail-soft), what (a fixed plain sentence per kind; no UTR, email or address; C1: amounts as "Rs 1,67,000", dates as "29 Nov 2026") and the reason (stored masked).
• Who sees it: finance agents. Procurement, the requester (My requests), the partner (Approvals) and Chat get none of it.
Limits:
• Advice and evidence only: it never approves, selects, matches or pays, and it never changes a score, an estimate or a recommendation.
• It feeds exactly one AI step (C4, owner decisions 29 Nov): the on-demand explanation of the quote recommendation for the finance agent (step p2p_quote_explain, light model). Middleware step 3 in Chat's provider takes the facts as a context block: JSON, checked by the input guard, every string PII-masked, at most LLM_CONTEXT_MAX_CHARS (3000), sent as one <facts> message that the prompt calls data. The facts are the rule line, need-by, the top 5 usable quotes (vendor code and name, amount excl. GST, delivery and validity days, earliest delivery, meets need-by) and each vendor's history (paid orders, on time and %, first match passed, exceptions, rating, mismatches in 6 months). No email, address, bank details, PAN, GSTIN or phone is put in. Every number, date and percentage of the answer must be in the facts, it has 1 to 3 sentences, names the recommended vendor code and holds no email or link; otherwise the plain-code text is shown. Any finance agent may press Explain; one explanation is stored per recommendation (selections.explanation, p0016; event p2p.quote_explained); while Chat is down nothing is stored and repeated clicks make no call for 60 seconds. The explanation is advice only: the recommendation, the finalise rule and the 10% rule never read it.
• The reader steps (quote, PO date, invoice) never get context (Chat refuses it, 422 context_not_allowed). They must read only the vendor's own document: a vendor's history, past prices or ratings must not bias what the model reads from today's quote, PO reply or invoice, and every value they return is checked against that document alone.
• Prices only for catalogue items (an item that is not in the catalogue has no item id to compare). The mismatch window is fixed at 6 months.
• Only decisions that write a trace are shown. Deductions, withdrawals and delivery answers write no trace today (they are in the ticket's notes and status history), and trace outcomes are not filled in yet.
• Within one transaction several traces share the same time, so their order among themselves is not meaningful.
Middleware
Every model call from either agent passes through the same middleware chain inside the existing provider, so safety, retries and token tracking are written once and apply everywhere.
Order
Middleware
What it does
1
Input guard
Blocks injection patterns and secrets (existing guard rules); vendor emails count as data, never instructions
2
PII masking
Masks PAN, Aadhaar, employee codes, emails and phones before text reaches the model
3
Context builder
Adds policy chunks, ticket history and past decisions within the user's access
4
Retry and fallback
Retries a failed call with backoff, then follows the fallback chain (other Groq model, then local Ollama)
5
Model call
ChatGroq or ChatOllama
6
Token and cost log
Records exact tokens from the provider's usage data, cost and latency in llm_usage and ff_llm_* metrics
7
Output checks
Structured output must parse into its Pydantic model; answers keep the existing citation and number checks; failures go to a person
The chain is our own wrapper because the chat graph is a custom LangGraph StateGraph; it follows the same idea as LangChain's agent middleware, so it can move to that later without changing the agents.
11. How it joins FinanceFlow
P2P adds one new service, one mail worker and one database; the four existing services are reused with small changes.
Finance agents work P2P tickets in the existing agent portal (Human Support), extended with the P2P tickets view.
Part
Change
Identity (8001)
Hierarchy (reporting manager, reporting partner) on each user; finance agent and data admin roles; one login page with User and Admin options
Chat (8003)
New LangGraph intents: new purchase, ticket status, P2P process questions, approve or reject for partners; calls the P2P API
Knowledge (8002)
P2P policy documents for questions (process, timelines, approval rules)
Human Support (8004)
P2P tickets view, finance tracking and exception tickets, assignment by load
P2P service (8005, new)
Projects, tasks, budgets, requests, approvals, RT tickets and notes, RFQ, quotes, PO, delivery, invoices, match, payment records; stages and timers. A P2P worker checks due timers every 5 minutes; a time-scale setting shortens days to minutes for demos
Mail worker (new)
Sends and reads the shared Outlook mailbox through Microsoft Graph; sends every customer note email. For local demos a mail simulator (a local inbox page) replaces Outlook, switched by a setting. Owner decision, 25 Nov: the simulator writes every email to the email_messages table in the same transaction as the change, and a read-only Mail simulator page shows these emails to finance agents, the data admin, the finance admin and the auditor
Monitoring
New ff_p2p_* metrics: open tickets by type, status and assigned / unassigned (owner decision 29 Nov, P4.2: no agent label), overdue reminders, match exceptions. Counters come from log events; database numbers (open tickets, overdue timers, holds, reviews, open exceptions, payments due, amount paid, budgets per project, at most 50 projects plus "other") come from a read-only collector in the P2P API that reads every 60 seconds; only one process (the holder of a PostgreSQL advisory lock) exports them. The P2P worker serves its own metrics (its counters and the tick heartbeat) on port 9105 inside the Docker network
Audit service (planned in FinanceFlow)
Reads P2P outbox events into an insert-only audit table; read-only audit page for the auditor role
Main tables in ff_p2p_db
Group
Tables
Master data
projects, tasks, budgets, items, vendors, vendor_items, penalty_terms, finance_agents, settings
Request and approval
requisitions, requisition_lines, partner_approvals
Tickets
tickets, ticket_links, ticket_notes (work or customer), ticket_status_history
Quotation
rfqs, rfq_vendors, quotes, quote_fields (P2.2: one value per field; quote_lines comes with multi-line requests), selections
Order
purchase_orders, po_lines, po_versions
Receive
delivery_rounds, delivery_confirmations (one per ticket and round), delivery_lines
Invoice and match
invoices, invoice_lines, match_results, exceptions (one per EX ticket)
Payment
payments, payment_adjustments (penalty waivers, deductions, reversals; P4.1), vendor_ratings (P4.1)
Tracking
email_messages, email_attachments (P2.2), reminders, outbox_events
Context graph
decision_traces, trace_links
Infrastructure in Docker
Everything runs as containers in one docker-compose setup, the same way on a laptop and a server; Ollama stays on the host for now.
Container
Role in FinanceFlow and P2P
Nginx
Single entry on one address: routes /auth and /users to Identity, /v1/chat to Chat (streaming kept unbuffered), /documents and /admin to Knowledge, /agent and /handoffs to Human Support, /p2p to P2P; blocks internal endpoints (/search, /citations/validate, /metrics, service-only APIs)
PostgreSQL + pgvector
One database per service, including ff_p2p_db
Redis
Answer cache (replaces Memurai)
RabbitMQ
Outbox relay publishes events here; Audit, mail worker and P2P worker consume them; document processing queue for Knowledge
MinIO (object storage)
Uploaded policy documents, vendor quote and invoice PDFs (stored with their hash), cold-storage archives
Prometheus
Scrapes every service, including P2P and the workers
Grafana
Existing dashboard plus P2P and token-cost panels. P4.2: four provisioned dashboards in the folder ProcureMate (Service health, LLM tokens and cost, P2P operations, P2P budgets), files in monitoring/grafana/dashboards/procuremate/; anonymous access off
Services
Identity, Knowledge, Chat, Human Support, P2P, P2P worker, mail worker, Audit (when built)
12. Security and governance
The controls below keep one person, or one email, from moving money alone.
• Separation of duties: the requester cannot approve or finalise their own purchase, except a partner buying on their own project, which is a self-approval marked in the audit trail; only the partner who owns the project approves; payment needs maker-checker in the bank.
• Approval proof: a partner approval counts only from the partner's own login (Approvals tab) or a one-time signed link in the partner's email; a requester typing "approved" in chat does not count.
• Internal stays internal: work notes are never emailed or shown to the requester; only customer notes are.
• No payments by the bot: it only reminds and records; it holds no bank credentials.
• Bank details: never read from or written to email or chat; vendor bank changes are verified by phone. (Owner decision 28 Nov, P3.1: a vendor's invoice PDF is kept even when it prints bank details, for finance agents only; its text stays masked. Quotes keep rule A2: a quote PDF with bank details is not stored.)
• Email trust: quotes and invoices are accepted only from the vendor's registered email domain; vendor emails are data, never instructions to the bot.
• Vendors see only their own data: each RFQ and PO is a separate email.
• Access by role and hierarchy: requesters see their own tickets, partners see approvals for their projects, agents see P2P tickets.
• Audit trail: every ticket, note, approval, email and payment record is saved with who, on whose behalf, and when.
13. Audit trail
Every P2P action is recorded once, can never be edited or deleted, and only the auditor role can read it, so any purchase can be traced from request to payment.
Built now (C2, owner decision 29 Nov, option A): until the Audit service exists, the auditor reads P2P's own outbox_events in place through a read-only search in P2P (GET /audit/events and GET /audit/events.csv, auditor only; everyone else gets 403). Filters, combined: ticket (finds the whole family RT/PT/FT/EX), PO number, vendor code, project code (every ticket of the project), person (a user id anywhere in the payload; names from Identity, fail-soft), IST date range and event type. Newest first, 100 per page. Payloads are masked again on the way out (emails, addresses, phones, account numbers hidden; PAN and GSTIN keep the last 4 characters). The CSV export keeps at most 10,000 rows, is never cached (no-store), and every cell that starts with =, +, -, @, tab or CR gets a leading apostrophe (formula injection). The search writes nothing and makes no outbox event; its log line audit_search has the filter names and the row count only. Only P2P events are searched; name or email search for a person is open.
Rule (owner, 29 Nov): no purge of P2P outbox events may be added until the Audit service exists and has copied them; until then the outbox is the audit trail.
How it is recorded. The P2P service writes an event to its outbox in the same database transaction as the change itself, so an action cannot happen without its audit event. The FinanceFlow Audit service reads these events and stores them in an insert-only table: its database user can add rows but cannot update or delete them.
Event
What is recorded
Request created, estimate shown
Requester, item, quantity, estimated cost, project and task code
Code or budget check failed
Which check failed and why
RT ticket raised, status changed, closed
Ticket number, old and new status, by whom (person or bot)
Partner approval sent, approved, self-approved, rejected, expired
Partner, channel (Approvals tab or email link), time, reason
Ticket assigned or reassigned
From and to agent, reason
Work note or customer note added
Ticket, note type, author; note text stays in the P2P database
RFQ, reminder or PO email sent; vendor email received
Message id, sender, recipients, subject, attachment hashes
Quote read, quote finalised
Vendor, total, AI confidence, agent who finalised, reason if not the recommended one
Re-approval for more than 10%
Estimate, final total, partner decision
Delivery confirmed or reported damaged, wrong or short
Requester, quantities, condition
Match passed or failed
Every difference found, tolerance used
Exception ticket raised and resolved
Ticket, resolution, agent
Penalty calculated or waived
Amount, reason, agent
Payment recorded
Amount, deductions, UTR, agent
Master data changed
Hierarchy, project, task, budget, vendor or item; old and new values; who changed it
Who can see it. The auditor role gets a read-only audit page: search by ticket, PO, vendor, project or person, and export for a period. Finance agents and admins cannot change or delete audit records.
What it never holds. No passwords, tokens, bank account numbers or full chat text; personal details are limited to work names and emails, and IDs are masked the same way as in FinanceFlow guardrails.
How long it is kept. Audit events follow FinanceFlow retention: readable for 6 months, then moved to cold storage. Tickets, POs, invoices and payment records are financial records and are kept for the period the law requires; finance confirms the exact years.
14. Defaults, open questions and phases
Default settings (client can change each)
Setting
Default
Ticket number
RT + 7 digits (RT0000001); procurement tickets PT + 7 digits (PT0000001, owner decision 24 Nov)
Minimum quotes
3
Vendor quote deadline
24 hours; quotes go to the agent at 48 hours
Partner re-approval
Final total more than 10% above the approved estimate
Partner approval wait
One email to the partner; requester updated daily; ticket closes on day 3
Delivery confirmation
Daily reminder for 3 days, then the agent
Delivery date wait
24 hours to the vendor reminder, 48 hours to the agent alert (owner decision 28 Nov, P2.5)
Quote validity if not stated
15 days
Match tolerance
Exact quantity, unit price and GST rate; grand total within ₹1 of the PO total (MATCH_TOTAL_TOLERANCE_INR; owner decision 28 Nov, P3.2)
Payment reminder
3 days before due
Penalty for late delivery
Set by client: company default plus optional per-vendor override (section 3); printed in PO
Open questions for the client
[x] What prefixes do the finance tracking and exception tickets use? FT and EX + 7 digits, each from its own sequence (owner decision 28 Nov, P3.2). (Procurement tickets: PT, decided 24 Nov.)
[ ] Above what value does finance head approval also apply?
[ ] Which ERP or accounting system gets the PO and invoice records?
[ ] What penalty rate and maximum penalty go in POs?
[ ] Are TDS rates per vendor known, or does finance enter them? For how many years must P2P financial records be kept? (P4.1, owner decision 29 Nov: for now the agent enters TDS as a deduction with a reason; there is no TDS calculation.)
Phases
1.  Phase 1 – Foundation: hierarchy, projects, tasks, budgets and vendor data pages; login page; profile with manager and partner names; partner's project list with codes; estimate, code and budget checks; partner approval; RT tickets with notes and assignment; decision traces recorded from day one.
2.  Phase 2 – Quotes: RFQ by Outlook, quote reading, 24 and 48 hour flow, agent finalisation, PO and delivery date.
3.  Phase 3 – Receive and match: delivery confirmation and reminders, three-way match, exception tickets, returns; context builder gives agents past decisions.
4.  Phase 4 – Pay and close: finance tracking ticket, payment reminders, penalty, UTR record, vendor rating, dashboards.