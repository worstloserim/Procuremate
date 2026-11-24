"""AI agents run by P2P (docs/P2P_DESIGN.md section 10).

The Procurement agent lives here (runs in the P2P worker): writes RFQ, reminder and PO emails and
customer notes, reads quotes and invoices, explains the best quote. The Request agent lives in the
Chat graph, not here. Agents only read and write language; every model call goes through Chat's
provider middleware chain. They never approve, select, match or pay. Empty in Batch P2P-0.
"""
