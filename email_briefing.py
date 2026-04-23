#!/usr/bin/env python3
"""
Email briefing — summarises themes from the last 12 hours of email.

Run directly or via cron (see setup_cron.sh).
Output is printed to stdout and saved under briefings/.
"""

import email
import email.header
import email.utils
import imaplib
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

# ── configuration ────────────────────────────────────────────────────────────
BRIEFINGS_DIR = Path(__file__).parent / "briefings"
MAX_BODY_CHARS = 3_000   # truncate very long email bodies
MAX_EMAILS = 150          # cap to avoid hitting context limits


# ── email helpers ─────────────────────────────────────────────────────────────

def _decode_header(raw):
    """Return a clean unicode string from an RFC 2047-encoded header value."""
    if not raw:
        return ""
    parts = []
    for chunk, charset in email.header.decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return " ".join(parts).strip()


def _body(msg):
    """Extract plain-text body, preferring text/plain over text/html."""
    if msg.is_multipart():
        for part in msg.walk():
            if (
                part.get_content_type() == "text/plain"
                and "attachment" not in str(part.get("Content-Disposition", ""))
            ):
                charset = part.get_content_charset() or "utf-8"
                try:
                    return part.get_payload(decode=True).decode(charset, errors="replace").strip()
                except Exception:
                    continue
    else:
        charset = msg.get_content_charset() or "utf-8"
        try:
            return msg.get_payload(decode=True).decode(charset, errors="replace").strip()
        except Exception:
            return str(msg.get_payload()).strip()
    return ""


def fetch_emails(hours: int = 12) -> list[dict]:
    """Connect via IMAP and return emails received in the last *hours* hours."""
    server = os.environ["IMAP_SERVER"]
    port = int(os.getenv("IMAP_PORT", "993"))
    address = os.environ["EMAIL_ADDRESS"]
    password = os.environ["EMAIL_PASSWORD"]

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    # IMAP SINCE only accepts a date — go back one extra day to be safe, then
    # filter by exact timestamp in Python.
    imap_date = (cutoff - timedelta(days=1)).strftime("%d-%b-%Y")

    log.info("Connecting to %s:%d as %s", server, port, address)
    conn = imaplib.IMAP4_SSL(server, port)
    try:
        conn.login(address, password)
        conn.select("INBOX")

        _, nums = conn.search(None, f"SINCE {imap_date}")
        candidates = nums[0].split()
        log.info("%d candidate message(s) since %s", len(candidates), imap_date)

        results = []
        for num in reversed(candidates[-MAX_EMAILS:]):
            try:
                _, data = conn.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(data[0][1])

                # Filter by exact timestamp
                raw_date = msg.get("Date", "")
                try:
                    msg_dt = email.utils.parsedate_to_datetime(raw_date)
                    if msg_dt.tzinfo is None:
                        msg_dt = msg_dt.replace(tzinfo=timezone.utc)
                    if msg_dt < cutoff:
                        continue
                except Exception:
                    pass  # unknown date → include the email

                results.append({
                    "from":    _decode_header(msg.get("From", "Unknown")),
                    "subject": _decode_header(msg.get("Subject", "(no subject)")),
                    "date":    raw_date,
                    "body":    _body(msg)[:MAX_BODY_CHARS],
                })
            except Exception as exc:
                log.warning("Skipping message %s: %s", num, exc)

        log.info("%d email(s) in the last %d hours", len(results), hours)
        return results

    finally:
        try:
            conn.close()
            conn.logout()
        except Exception:
            pass


# ── summarisation ─────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are an expert executive assistant and email analyst.
Produce a structured briefing from the emails provided, using a clean bullet-point format.

Formatting rules:
• Organise content under THEME headings (bold, all-caps) with nested sub-theme bullets.
• Be concise but complete — capture every significant topic.
• If ANY email mentions Moldova, Moldovan officials, Moldovan affairs, or issues
  pertaining to Moldova, collect ALL such items under a dedicated top-level theme
  labelled **MOLDOVA**. Place this section first if it exists.
• If no Moldova-related content is present, omit the MOLDOVA section entirely.
• List any clear action items or follow-ups under a separate **ACTION ITEMS** theme.
• Do not editorialize; report only what the emails contain.\
"""


def _format_emails(emails: list[dict]) -> str:
    blocks = []
    for i, e in enumerate(emails, 1):
        blocks.append(
            f"--- EMAIL {i} ---\n"
            f"From: {e['from']}\n"
            f"Subject: {e['subject']}\n"
            f"Date: {e['date']}\n\n"
            f"{e['body']}"
        )
    return "\n\n".join(blocks)


def summarise(emails: list[dict]) -> str:
    """Call Claude to produce the themed briefing, with prompt caching on the system prompt."""
    client = anthropic.Anthropic()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=4096,
        thinking={"type": "adaptive"},
        # The system prompt is stable across every run — cache it.
        system=[{
            "type": "text",
            "text": _SYSTEM_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }],
        messages=[{
            "role": "user",
            "content": (
                f"Briefing period: last 12 hours (generated {now})\n"
                f"Emails analysed: {len(emails)}\n\n"
                "Summarise all themes and sub-themes in bullet-point format. "
                "Flag under a distinct **MOLDOVA** theme all issues on Moldova "
                "or pertaining to Moldova.\n\n"
                + _format_emails(emails)
            ),
        }],
    )

    # Skip any thinking blocks; return the first text block.
    for block in response.content:
        if block.type == "text":
            return block.text

    return "(No summary returned)"


# ── output ────────────────────────────────────────────────────────────────────

def save(summary: str, email_count: int) -> Path:
    BRIEFINGS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    path = BRIEFINGS_DIR / f"briefing_{stamp}.txt"
    header = (
        f"EMAIL BRIEFING\n"
        f"Generated : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Emails    : {email_count}\n"
        f"{'─' * 60}\n\n"
    )
    path.write_text(header + summary, encoding="utf-8")
    return path


def main() -> None:
    missing = [v for v in ("IMAP_SERVER", "EMAIL_ADDRESS", "EMAIL_PASSWORD", "ANTHROPIC_API_KEY")
               if not os.getenv(v)]
    if missing:
        log.error("Missing environment variables: %s", ", ".join(missing))
        sys.exit(1)

    emails = fetch_emails(hours=12)
    if not emails:
        log.info("No emails in the last 12 hours — nothing to summarise.")
        return

    log.info("Sending %d email(s) to Claude for summarisation…", len(emails))
    summary = summarise(emails)

    path = save(summary, len(emails))
    log.info("Briefing saved → %s", path)

    divider = "═" * 60
    print(f"\n{divider}")
    print(f"  EMAIL BRIEFING — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  Emails analysed: {len(emails)}")
    print(divider)
    print()
    print(summary)
    print(f"\n{divider}")
    print(f"  Saved to: {path}")
    print(divider)


if __name__ == "__main__":
    main()
