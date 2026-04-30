from __future__ import annotations

import mimetypes
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid

from .config import Config
from .render import RenderResult


def build_message(result: RenderResult, *, cfg: Config) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = result.subject
    msg["From"] = cfg.gmail_user
    msg["To"] = cfg.email_to

    plain = (
        "This is the HTML edition of Exoplanet Daily. "
        "View it in an HTML-capable email client.\n\n"
        f"Subject: {result.subject}"
    )
    msg.set_content(plain)

    # Replace cid placeholders in HTML with real Message-ID style cids and add
    # corresponding related parts.
    html = result.html
    cid_map: dict[str, str] = {}
    for img in result.images:
        new_cid = make_msgid(domain="newsletter.local")[1:-1]  # strip <>
        cid_map[img.cid] = new_cid
        html = html.replace(f"cid:{img.cid}", f"cid:{new_cid}")

    msg.add_alternative(html, subtype="html")

    html_part = msg.get_payload()[-1]
    for img in result.images:
        ctype, _ = mimetypes.guess_type(str(img.path))
        if not ctype or not ctype.startswith("image/"):
            ctype = "image/png"
        maintype, subtype = ctype.split("/", 1)
        with open(img.path, "rb") as f:
            data = f.read()
        html_part.add_related(
            data,
            maintype=maintype,
            subtype=subtype,
            cid=f"<{cid_map[img.cid]}>",
            filename=img.path.name,
        )

    return msg


def send(result: RenderResult, *, cfg: Config) -> None:
    cfg.require_email()
    msg = build_message(result, cfg=cfg)
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=60) as s:
        s.ehlo()
        s.starttls()
        s.login(cfg.gmail_user, cfg.gmail_app_password)
        s.send_message(msg)
