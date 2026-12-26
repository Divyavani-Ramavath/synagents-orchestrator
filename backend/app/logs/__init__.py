"""Phase 13: central logs (Grafana Loki). READ-ONLY for the backend.

The apps push their own log lines to Loki; the backend only reads them, to
show them and to attach them to incidents as evidence. Log text is untrusted
input: it is cleaned, cut to a fixed length, shown only as plain text, and
nothing in the backend reads it to start, approve or change an action.
"""
