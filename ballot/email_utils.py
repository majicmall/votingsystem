from __future__ import annotations

from typing import Iterable

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core import signing
from django.utils.html import escape


def absolute_url(path: str) -> str:
    """
    Build a production-safe absolute URL.

    Uses SITE_URL when available. Otherwise falls back to Render live domain.
    """
    base_url = getattr(settings, "SITE_URL", "") or "https://atlshottestawards.onrender.com"
    return base_url.rstrip("/") + "/" + path.lstrip("/")


def clean_category_names(categories: Iterable | None = None) -> list[str]:
    """
    Normalize category objects/strings into clean display names.
    """
    names: list[str] = []

    for item in categories or []:
        if item is None:
            continue

        if isinstance(item, str):
            name = item.strip()
        else:
            name = (
                getattr(item, "name", None)
                or getattr(item, "title", None)
                or getattr(item, "category_name", None)
                or str(item)
            )
            name = str(name).strip()

        if name and name not in names:
            names.append(name)

    return names


def extract_category_names_from_object(obj) -> list[str]:
    """
    Best-effort category extractor for nominee/nomination objects.

    Supports common field names:
    - categories
    - requested_categories
    - award_categories
    - nominated_categories
    - category
    - award_category
    """
    names: list[str] = []

    possible_many_fields = [
        "categories",
        "requested_categories",
        "award_categories",
        "nominated_categories",
    ]

    possible_single_fields = [
        "category",
        "award_category",
        "primary_category",
    ]

    for field_name in possible_many_fields:
        relation = getattr(obj, field_name, None)
        if relation is None:
            continue

        try:
            values = list(relation.all())
        except Exception:
            try:
                values = list(relation)
            except Exception:
                values = []

        for name in clean_category_names(values):
            if name not in names:
                names.append(name)

    for field_name in possible_single_fields:
        value = getattr(obj, field_name, None)
        if value is None:
            continue

        for name in clean_category_names([value]):
            if name not in names:
                names.append(name)

    return names


def send_nominee_approved_email(
    *,
    to_email: str,
    nominee_name: str,
    username: str,
    login_url: str | None = None,
    dashboard_url: str | None = None,
    nominee_url: str | None = None,
    temporary_password: str | None = None,
    account_created: bool = False,
    categories: Iterable | None = None,
    password_reset_url: str | None = None,
    initial_password_setup: bool = False,
    delivery_timeout: int | None = None,
) -> None:
    """
    Send the official nominee approval email.
    """
    login_url = login_url or absolute_url("/accounts/login/")
    dashboard_url = dashboard_url or absolute_url("/association/dashboard/")
    password_reset_url = password_reset_url or absolute_url("/accounts/password-reset/")

    category_names = clean_category_names(categories)

    nominee_name_safe = escape(nominee_name or "Nominee")
    username_safe = escape(username or to_email)
    to_email_safe = escape(to_email)

    if category_names:
        category_lines_text = "\n".join(f"- {name}" for name in category_names)
        category_items_html = "\n".join(
            f"""
            <li style="margin:0 0 10px;padding:12px 14px;border-radius:12px;background:rgba(255,255,255,0.06);border:1px solid rgba(255,215,106,0.25);color:#ffffff;">
              {escape(name)}
            </li>
            """
            for name in category_names
        )
    else:
        category_lines_text = "- Category information will be updated soon."
        category_items_html = """
            <li style="margin:0 0 10px;padding:12px 14px;border-radius:12px;background:rgba(255,255,255,0.06);border:1px solid rgba(255,215,106,0.25);color:#ffffff;">
              Category information will be updated soon.
            </li>
        """

    password_block_text = ""
    password_block_html = ""

    if initial_password_setup:
        password_block_text = f"""

INITIAL ACCOUNT SETUP:

Your nominee account is ready for password setup.

Before signing in, create your personal password
using the secure link below:

{password_reset_url}

This link is temporary and can only be used
to establish your initial password.

Once your password is established, sign in
using the username provided in this letter.

Never share your password or setup link.
"""

        password_block_html = f"""
          <div style="margin:22px 0 0;padding:18px;border:1px solid rgba(255,215,106,0.45);border-radius:16px;background:rgba(255,215,106,0.08);">
            <p style="margin:0 0 8px;color:#ffd76a;font-weight:bold;">
              INITIAL ACCOUNT SETUP
            </p>
            <p style="color:#ffffff;line-height:1.6;">
              Your nominee account is ready for password setup.
              Before signing in, create your personal password
              using the secure button below.
            </p>
            <p style="margin:18px 0;">
              <a href="{escape(password_reset_url)}"
                 style="display:inline-block;padding:14px 22px;background:#ffd76a;color:#170006;border-radius:999px;text-decoration:none;font-weight:bold;">
                Create My Personal Password
              </a>
            </p>
            <p style="color:#e8d7a1;font-size:14px;line-height:1.5;">
              This temporary link is for initial password setup.
              Once your password is established, sign in using
              the username provided in this letter.
              Never share your password or setup link.
            </p>
          </div>
        """

    elif temporary_password:
        password_block_text = f"""

TEMPORARY PASSWORD:
{temporary_password}

This account was created for you automatically.

Use the temporary password above to sign in to your ATL's Hottest account.

For security, we recommend replacing it with a private password known only to you:
{password_reset_url}
"""
        password_block_html = f"""
          <div style="margin:22px 0 0;padding:18px;border:1px solid rgba(255,215,106,0.45);border-radius:16px;background:rgba(255,215,106,0.08);">
            <p style="margin:0 0 8px;color:#ffd76a;font-weight:bold;letter-spacing:1px;text-transform:uppercase;">Temporary Password</p>
            <p style="margin:0;font-size:22px;color:#ffffff;font-weight:bold;">{escape(temporary_password)}</p>
            <p style="margin:10px 0 0;color:#e8d7a1;font-size:14px;line-height:1.5;">
              Your ATL’s Hottest account was created automatically. Use this temporary password to sign in.
              For security, we recommend replacing it with a private password known only to you.
            </p>
            <p style="margin:14px 0 0;">
              <a href="{escape(password_reset_url)}" style="color:#ffd76a;font-weight:bold;text-decoration:underline;">
                Create Your Private Password
              </a>
            </p>
          </div>
        """
    else:
        password_block_text = f"""

EXISTING ACCOUNT:
An ATL's Hottest account already exists for this email address. Your nominee access has been connected to that account.

Use your existing password to sign in.

Forgot your password? Create a new one here:
{password_reset_url}
"""
        password_block_html = f"""
          <div style="margin:22px 0 0;padding:18px;border:1px solid rgba(255,215,106,0.35);border-radius:16px;background:rgba(255,255,255,0.05);">
            <p style="margin:0 0 8px;color:#ffd76a;font-weight:bold;letter-spacing:1px;text-transform:uppercase;">Existing ATL’s Hottest Account</p>
            <p style="margin:0;color:#e8e8e8;font-size:14px;line-height:1.6;">
              An account already exists for this email address. Your nominee access has been connected to that account.
              Use your existing password to sign in.
            </p>
            <p style="margin:14px 0 0;">
              <a href="{escape(password_reset_url)}" style="color:#ffd76a;font-weight:bold;text-decoration:underline;">
                Forgot Your Password? Reset It Here
              </a>
            </p>
          </div>
        """

    nominee_block_text = ""
    nominee_block_html = ""

    if nominee_url:
        nominee_block_text = f"""

Nominee profile:
{nominee_url}
"""
        nominee_block_html = f"""
          <p style="margin:18px 0 0;">
            <a href="{escape(nominee_url)}" style="display:inline-block;padding:12px 18px;border-radius:999px;border:1px solid rgba(255,215,106,0.75);color:#ffd76a;text-decoration:none;font-weight:bold;">
              View Nominee Profile
            </a>
          </p>
        """

    subject = "Congratulations — You’re Nominated for ATL’s Hottest Awards"

    if initial_password_setup:
        approval_text = (
            "Your nomination has been approved and your "
            "nominee account is ready for initial password "
            "setup. Create your personal password using "
            "the secure link provided in this letter."
        )

        approval_html = (
            "Your nomination has been approved and your "
            "<strong style='color:#ffd76a;'>"
            "nominee account is ready for initial password "
            "setup</strong>. Create your personal password "
            "using the secure button provided below."
        )

        header_status = (
            "Your nomination has been approved. "
            "Complete your initial account setup."
        )

    elif account_created:
        approval_text = (
            "Your nomination has been approved, and your ATL's Hottest nominee "
            "account has been created. You can now log in to your Association "
            "Dashboard to review your profile information, update professional "
            "details, and prepare for nominee updates."
        )
        approval_html = (
            "Your nomination has been approved, and your "
            "<strong style=\"color:#ffd76a;\">ATL’s Hottest nominee account has been created</strong>. "
            "You can now log in to your Association Dashboard to review your profile "
            "information, update professional details, and prepare for nominee updates."
        )
        header_status = "Your nomination has been approved and your nominee account has been created."
    else:
        approval_text = (
            "Your nomination in the category below has been approved and added to "
            "your existing ATL's Hottest nominee account. Use your existing account "
            "to access your Association Dashboard."
        )
        approval_html = (
            "Your nomination in the category below has been approved and added to "
            "your <strong style=\"color:#ffd76a;\">existing ATL’s Hottest nominee account</strong>. "
            "Use your existing account to access your Association Dashboard."
        )
        header_status = "Your nomination has been approved and added to your existing nominee account."

    text_body = f"""ATL's Hottest Awards

Congratulations {nominee_name}!

You are nominated for ATL's Hottest Awards.

{approval_text}

Your nominated categories:
{category_lines_text}

Login:
{login_url}

Dashboard:
{dashboard_url}

Username:
{username or to_email}
{password_block_text}
{nominee_block_text}

If you did not request this account, please contact ATL's Hottest Awards.

ATL's Hottest Awards
Official Awards • Association • Media Platform
"""

    html_body = f"""
<div style="margin:0;padding:26px;background:#050505;color:#ffffff;font-family:Georgia,'Times New Roman',serif;">
  <div style="max-width:720px;margin:0 auto;border:1px solid rgba(255,215,106,0.75);border-radius:24px;overflow:hidden;background:linear-gradient(135deg,#030303,#35050d 52%,#060606);box-shadow:0 18px 55px rgba(0,0,0,0.55);">
    
    <div style="padding:30px 28px;background:linear-gradient(135deg,#000000,#850817 58%,#000000);border-bottom:1px solid rgba(255,215,106,0.55);">
      <p style="margin:0 0 10px;color:#ffd76a;letter-spacing:3px;text-transform:uppercase;font-weight:bold;font-size:13px;">
        Official Nominee Notification
      </p>
      <h1 style="margin:0;color:#ffffff;font-size:36px;line-height:1.08;">
        Congratulations, You Are Nominated
      </h1>
      <p style="margin:12px 0 0;color:#f3ddb2;font-size:16px;line-height:1.55;">
        {header_status}
      </p>
    </div>

    <div style="padding:30px 28px;">
      <p style="margin:0 0 18px;font-size:19px;line-height:1.65;color:#ffffff;">
        Congratulations <strong style="color:#ffd76a;">{nominee_name_safe}</strong>!
      </p>

      <p style="margin:0 0 18px;font-size:17px;line-height:1.65;color:#f5f5f5;">
        You are officially nominated for <strong style="color:#ffd76a;">ATL’s Hottest Awards</strong>. 
        {approval_html}
      </p>

      <div style="margin:24px 0;padding:20px;border:1px solid rgba(255,215,106,0.48);border-radius:18px;background:rgba(255,215,106,0.075);">
        <p style="margin:0 0 12px;color:#ffd76a;font-weight:bold;letter-spacing:1px;text-transform:uppercase;">
          Your Nominated Categories
        </p>
        <ul style="list-style:none;margin:0;padding:0;">
          {category_items_html}
        </ul>
      </div>

      <div style="margin:22px 0;padding:18px;border:1px solid rgba(255,255,255,0.16);border-radius:16px;background:rgba(255,255,255,0.055);">
        <p style="margin:0 0 8px;color:#ffd76a;font-weight:bold;letter-spacing:1px;text-transform:uppercase;">Account Login</p>
        <p style="margin:0;color:#ffffff;line-height:1.7;">
          <strong>Username:</strong> {username_safe}<br>
          <strong>Email:</strong> {to_email_safe}
        </p>
        {password_block_html}
      </div>

      <div style="margin:24px 0;">
        <a href="{escape(login_url)}" style="display:inline-block;margin:0 10px 12px 0;padding:14px 22px;border-radius:999px;background:#ffd76a;color:#170006;text-decoration:none;font-weight:bold;">
          Log In
        </a>
        <a href="{escape(dashboard_url)}" style="display:inline-block;margin:0 10px 12px 0;padding:14px 22px;border-radius:999px;background:#8f0717;color:#ffffff;text-decoration:none;font-weight:bold;border:1px solid rgba(255,215,106,0.5);">
          Open Dashboard
        </a>
        {nominee_block_html}
      </div>

      <div style="margin:26px 0 0;padding:18px;border-left:4px solid #ffd76a;background:rgba(0,0,0,0.24);border-radius:12px;">
        <p style="margin:0;color:#f2e3bd;font-size:15px;line-height:1.6;">
          Your dashboard is where you can manage professional/member information, nominee updates, profile details, rewards, promos, and future association benefits.
        </p>
      </div>
    </div>

    <div style="padding:20px 28px;border-top:1px solid rgba(255,215,106,0.35);background:#080808;">
      <p style="margin:0;color:#ffd76a;font-weight:bold;">ATL’s Hottest Awards</p>
      <p style="margin:6px 0 0;color:#cfcfcf;font-size:13px;line-height:1.5;">
        Official Awards • Association • Media Platform
      </p>
    </div>

  </div>
</div>
"""

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to_email],
    )
    email.attach_alternative(html_body, "text/html")

    if delivery_timeout is None:
        # Preserve the established approval email behavior.
        email.send(fail_silently=False)
    else:
        from django.core.mail import get_connection

        email.connection = get_connection(
            timeout=delivery_timeout,
            fail_silently=False,
        )

        accepted = email.send(fail_silently=False)

        if accepted != 1:
            raise RuntimeError(
                "Nomination letter acceptance not confirmed."
            )


COMMUNICATIONS_UNSUBSCRIBE_SALT = "atls-hottest-communications-unsubscribe-v1"


def communications_unsubscribe_token(email: str) -> str:
    """
    Create a tamper-resistant token for an email-level unsubscribe link.

    The email address itself is not exposed in the public URL.
    """
    normalized_email = (email or "").strip().lower()

    if not normalized_email:
        raise ValueError("An email address is required.")

    return signing.dumps(
        {"email": normalized_email},
        salt=COMMUNICATIONS_UNSUBSCRIBE_SALT,
        compress=True,
    )


def communications_email_from_token(token: str) -> str:
    """
    Verify an unsubscribe token and return its normalized email address.

    BadSignature is intentionally allowed to propagate so callers can
    fail closed.
    """
    payload = signing.loads(
        token,
        salt=COMMUNICATIONS_UNSUBSCRIBE_SALT,
    )

    email = str(payload.get("email", "")).strip().lower()

    if not email:
        raise signing.BadSignature("Unsubscribe token has no email address.")

    return email


def communications_unsubscribe_url(email: str) -> str:
    """
    Build the public signed unsubscribe URL used by optional promotional
    communications.
    """
    token = communications_unsubscribe_token(email)

    return absolute_url(
        f"/communications/unsubscribe/{token}/"
    )
