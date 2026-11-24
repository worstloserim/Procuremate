"""Supervisor (docs/P2P_DESIGN.md section 10): rules only, no AI.

Holds each purchase's stage, moves it forward, owns every timer (24/48 hours, 3 days, 4 days) and
calls the right agent or tool next. Plain Python state machine + the P2P worker (app/worker.py).
LangGraph never holds a purchase across days; the supervisor does. Empty in Batch P2P-0.
"""
