import os
from dotenv import load_dotenv, find_dotenv

# .env-Datei laden. override=True: die .env gewinnt gegen Variablen, die
# schon im Terminal oder in Windows gesetzt sind (z. B. ein alter API-Schlüssel).
load_dotenv(find_dotenv(), override=True)

# API-Keys
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")

# ERPNext Zugangsdaten 
ERPNEXT_URL = os.getenv("ERPNEXT_URL")
ERPNEXT_API_KEY = os.getenv("ERPNEXT_API_KEY")
ERPNEXT_API_SECRET = os.getenv("ERPNEXT_API_SECRET")

# Datenbank-Zugangsdaten
DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "postgres")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

# Chat (language of all messages to the employee; "de" or "en")
CHAT_LANGUAGE = (os.getenv("CHAT_LANGUAGE") or "de").lower()
# Progress messages in the chat after every step ("off" or "on").
# Off: progress only in the status line, the chat stays short.
CHAT_PROGRESS = (os.getenv("CHAT_PROGRESS") or "off").lower()

# Invoices by e-mail (Mail/). Polling is off without address and app password.
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS") or ""
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD") or ""
IMAP_HOST = os.getenv("IMAP_HOST") or "imap.gmail.com"
IMAP_FOLDER = os.getenv("IMAP_FOLDER") or "INBOX"
INVOICE_POLL_SECONDS = int(os.getenv("INVOICE_POLL_SECONDS") or 30)
# Comma-separated senders whose invoices are processed (e.g. your private
# address for tests). Empty: nobody (fail closed).
INVOICE_ALLOWED_SENDERS = [
    s.strip().lower() for s in (os.getenv("INVOICE_ALLOWED_SENDERS") or "").split(",") if s.strip()
]

# All other supplier e-mails (Mail/router.py). Comma-separated senders whose
# e-mails the agent may read; empty: the same as INVOICE_ALLOWED_SENDERS.
MAIL_ALLOWED_SENDERS = [
    s.strip().lower() for s in (os.getenv("MAIL_ALLOWED_SENDERS") or "").split(",") if s.strip()
] or INVOICE_ALLOWED_SENDERS
# Autonomy level of a process that an e-mail starts (no fitting process found)
MAIL_NEW_PROCESS_LEVEL = (os.getenv("MAIL_NEW_PROCESS_LEVEL") or "L2").upper()
# Autonomy level of a process that an order of the order portal starts
PORTAL_PROCESS_LEVEL = (os.getenv("PORTAL_PROCESS_LEVEL") or MAIL_NEW_PROCESS_LEVEL).upper()
# Thinking of DeepSeek for Planner and Replanner: "on" (default) or "off".
# One call per run decides the whole plan, so quality counts more than time
# and cost there. Check once that the plan still comes back as valid JSON:
#     python -m Tests.manual.live_model_check deepseek thinking=on
# If that fails or the chat waits too long: PLANNER_THINKING=off in the .env.
PLANNER_THINKING = (os.getenv("PLANNER_THINKING") or "on").lower() == "on"
# Investigator (Agent/nodes/investigator_node.py): "on" or "off"
INVESTIGATOR = (os.getenv("INVESTIGATOR") or "on").lower()
INVESTIGATOR_MAX_STEPS = int(os.getenv("INVESTIGATOR_MAX_STEPS") or 6)
# Who the agent may SEND e-mails to (tool mail_send, always after approval).
# Comma-separated; empty: the same as MAIL_ALLOWED_SENDERS (known suppliers).
# MAIL_ALLOWED_SENDERS=* accepts e-mails from everyone (demo); the agent may
# then answer the sender of an e-mail of the same process (mail_tools.send),
# but not write to any other address. MAIL_ALLOWED_RECIPIENTS=* allows all.
MAIL_ALLOWED_RECIPIENTS = [
    s.strip().lower() for s in (os.getenv("MAIL_ALLOWED_RECIPIENTS") or "").split(",") if s.strip()
] or MAIL_ALLOWED_SENDERS
