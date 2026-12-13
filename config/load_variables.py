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
