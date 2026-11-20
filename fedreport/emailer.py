"""Optional SMTP delivery. Off unless enabled in config or via --email.
Credentials come only from environment variables - never from files:

    FEDREPORT_SMTP_HOST   e.g. smtp.example.com
    FEDREPORT_SMTP_PORT   e.g. 587 (STARTTLS) or 465 (SSL)
    FEDREPORT_SMTP_USER   login
    FEDREPORT_SMTP_PASS   password / app password
    FEDREPORT_EMAIL_FROM  sender address
    FEDREPORT_EMAIL_TO    recipients, comma-separated
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("fedreport.emailer")

REQUIRED_VARS = [
    "FEDREPORT_SMTP_HOST", "FEDREPORT_SMTP_PORT", "FEDREPORT_SMTP_USER",
    "FEDREPORT_SMTP_PASS", "FEDREPORT_EMAIL_FROM", "FEDREPORT_EMAIL_TO",
]


def send_report(html_path: Path, xlsx_path: Path, week: str) -> bool:
    missing = [v for v in REQUIRED_VARS if not os.environ.get(v)]
    if missing:
        log.warning("email enabled but env vars missing: %s", ", ".join(missing))
        return False

    host = os.environ["FEDREPORT_SMTP_HOST"]
    port = int(os.environ["FEDREPORT_SMTP_PORT"])
    msg = EmailMessage()
    msg["Subject"] = f"Federal contracts weekly — {week}"
    msg["From"] = os.environ["FEDREPORT_EMAIL_FROM"]
    msg["To"] = os.environ["FEDREPORT_EMAIL_TO"]
    msg.set_content("The federal contracts weekly report is attached as HTML.")
    msg.add_alternative(html_path.read_text(encoding="utf-8"), subtype="html")
    msg.add_attachment(
        xlsx_path.read_bytes(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=xlsx_path.name,
    )
    # verify the server's certificate and hostname on both transports;
    # smtplib's implicit context does not, which would let a MITM pose as the
    # mail server and collect the credentials + report
    ctx = ssl.create_default_context()
    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=60, context=ctx)
    else:
        smtp = smtplib.SMTP(host, port, timeout=60)
    try:
        if port != 465:
            smtp.starttls(context=ctx)
        smtp.login(os.environ["FEDREPORT_SMTP_USER"], os.environ["FEDREPORT_SMTP_PASS"])
        smtp.send_message(msg)
    finally:
        smtp.quit()
    log.info("report emailed to %s", os.environ["FEDREPORT_EMAIL_TO"])
    return True
