"""HTML-оформление писем в стиле сайта (тёмный фон, золотой акцент).

Вёрстка таблицами и инлайн-стилями — так письмо одинаково выглядит в Gmail, Яндекс.Почте,
Mail.ru и Outlook. Текстовая версия письма отправляется вместе с HTML как запасная.
"""

from dataclasses import dataclass, field
from html import escape

from app.core.config import get_settings

BG = "#0d0c0a"
CARD = "#17140f"
INSET = "#211c14"
LINE = "#2e271b"
TEXT = "#f3eee2"
MUTED = "#b9ab8f"
BRAND = "#cfa74a"
BRAND_TEXT = "#1a1407"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Inter, Arial, sans-serif"

CONTACT_EMAIL = "info@online-praktikant.ru"
TELEGRAM_URL = "https://t.me/+79935231072"
CHANNEL_URL = "https://t.me/praktika_vsem"


@dataclass
class EmailContent:
    title: str
    preheader: str = ""
    greeting: str = ""
    paragraphs: list[str] = field(default_factory=list)
    code: str = ""
    details: list[tuple[str, str]] = field(default_factory=list)
    button: tuple[str, str] | None = None  # (надпись, ссылка)
    show_link: bool = False  # показать ссылку кнопки текстом — если кнопка не нажимается
    note: str = ""


def _base_url() -> str:
    return get_settings().app_base_url.rstrip("/")


def _text(value: str) -> str:
    return escape(value).replace("\n", "<br>")


def _code_html(code: str) -> str:
    return f"""
<tr><td style="padding:8px 32px 8px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
    <tr><td align="center" bgcolor="{INSET}" style="background:{INSET};border:1px solid {LINE};border-radius:14px;padding:22px 12px;">
      <div style="font-family:'SFMono-Regular',Menlo,Consolas,monospace;font-size:34px;line-height:40px;font-weight:700;letter-spacing:10px;color:{BRAND};">{escape(code)}</div>
    </td></tr>
  </table>
</td></tr>"""


def _details_html(details: list[tuple[str, str]]) -> str:
    rows = []
    for index, (key, value) in enumerate(details):
        border = "" if index == len(details) - 1 else f"border-bottom:1px solid {LINE};"
        rows.append(
            f'<tr><td valign="top" style="padding:11px 16px;{border}font:14px/20px {FONT};color:{MUTED};width:38%;">{escape(key)}</td>'
            f'<td valign="top" style="padding:11px 16px;{border}font:600 14px/20px {FONT};color:{TEXT};">{_text(value)}</td></tr>'
        )
    return f"""
<tr><td style="padding:8px 32px 8px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{INSET}" style="background:{INSET};border:1px solid {LINE};border-radius:14px;border-collapse:separate;">
    {''.join(rows)}
  </table>
</td></tr>"""


def _button_html(label: str, url: str, show_link: bool) -> str:
    link = escape(url, quote=True)
    fallback = ""
    if show_link:
        fallback = (
            f'<div style="padding-top:14px;font:12px/18px {FONT};color:{MUTED};">Если кнопка не нажимается, скопируйте ссылку в браузер:<br>'
            f'<a href="{link}" style="color:{BRAND};word-break:break-all;">{escape(url)}</a></div>'
        )
    return f"""
<tr><td align="center" style="padding:18px 32px 8px;">
  <table role="presentation" cellpadding="0" cellspacing="0" border="0">
    <tr><td align="center" bgcolor="{BRAND}" style="border-radius:999px;background:{BRAND};">
      <a href="{link}" target="_blank" style="display:inline-block;padding:14px 30px;font:600 15px/20px {FONT};color:{BRAND_TEXT};text-decoration:none;border-radius:999px;">{escape(label)} &rarr;</a>
    </td></tr>
  </table>
  {fallback}
</td></tr>"""


def render_email(content: EmailContent) -> str:
    base = _base_url()
    parts: list[str] = []
    if content.greeting:
        parts.append(f'<tr><td style="padding:0 32px 6px;font:16px/24px {FONT};color:{TEXT};">{_text(content.greeting)}</td></tr>')
    for paragraph in content.paragraphs:
        parts.append(f'<tr><td style="padding:6px 32px 10px;font:15px/24px {FONT};color:{MUTED};">{_text(paragraph)}</td></tr>')
    if content.code:
        parts.append(_code_html(content.code))
    if content.details:
        parts.append(_details_html(content.details))
    if content.button:
        parts.append(_button_html(content.button[0], content.button[1], content.show_link))
    if content.note:
        parts.append(f'<tr><td style="padding:18px 32px 0;font:13px/20px {FONT};color:{MUTED};">{_text(content.note)}</td></tr>')

    preheader = escape(content.preheader or content.title)
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="supported-color-schemes" content="dark">
<title>{escape(content.title)}</title>
</head>
<body style="margin:0;padding:0;background:{BG};" bgcolor="{BG}">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:{BG};">{preheader}&#8199;&#847;&#8199;&#847;&#8199;&#847;&#8199;&#847;</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="background:{BG};">
  <tr><td align="center" style="padding:32px 12px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:560px;">
      <tr><td align="center" style="padding:0 0 22px;">
        <a href="{base}/" target="_blank" style="text-decoration:none;">
          <img src="{base}/immages/email-logo.png" width="213" height="50" alt="Практикант Ру" style="display:block;border:0;outline:none;width:213px;height:50px;font:600 18px {FONT};color:{BRAND};">
        </a>
      </td></tr>
      <tr><td bgcolor="{CARD}" style="background:{CARD};border:1px solid {LINE};border-radius:22px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
          <tr><td style="padding:32px 32px 14px;font:700 24px/31px {FONT};color:{TEXT};">{escape(content.title)}</td></tr>
          {''.join(parts)}
          <tr><td style="height:30px;line-height:30px;font-size:0;">&nbsp;</td></tr>
        </table>
      </td></tr>
      <tr><td align="center" style="padding:24px 16px 0;font:13px/21px {FONT};color:{MUTED};">
        Практика Онлайн — сопровождение учебной и производственной практики<br>
        <a href="mailto:{CONTACT_EMAIL}" style="color:{BRAND};text-decoration:none;">{CONTACT_EMAIL}</a>
        &nbsp;·&nbsp; <a href="{TELEGRAM_URL}" style="color:{BRAND};text-decoration:none;">Telegram</a>
        &nbsp;·&nbsp; <a href="{CHANNEL_URL}" style="color:{BRAND};text-decoration:none;">Канал</a>
      </td></tr>
      <tr><td align="center" style="padding:10px 16px 0;font:12px/18px {FONT};color:#7d7360;">
        Вы получили это письмо, потому что пользуетесь сайтом online-praktikant.ru.
      </td></tr>
    </table>
  </td></tr>
</table>
</body>
</html>"""
