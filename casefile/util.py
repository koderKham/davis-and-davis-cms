from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from flask import current_app, request


class FormError(ValueError):
    """A problem the user can fix; the message is shown on the form."""


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_now():
    return datetime.now(ZoneInfo(current_app.config["TIMEZONE"]))


def today():
    return local_now().date()


def to_local(stamp):
    parsed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return parsed.astimezone(ZoneInfo(current_app.config["TIMEZONE"]))


def field(name, label=None, required=False, limit=500):
    value = request.form.get(name, "").strip()
    if required and not value:
        raise FormError(f"{label or name} is required.")
    if len(value) > limit:
        raise FormError(f"{label or name} is too long (limit {limit} characters).")
    return value


def choice(name, label, allowed):
    value = request.form.get(name, "")
    if value not in allowed:
        raise FormError(f"Choose a valid {label.lower()}.")
    return value


def date_field(name, label, required=False):
    value = field(name, label, required)
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise FormError(f"{label} is not a valid date.")
    if not 1900 <= parsed.year <= 2200:
        raise FormError(f"{label} has an unlikely year.")
    return parsed.isoformat()


def time_field(name, label):
    value = field(name, label)
    if value:
        try:
            datetime.strptime(value, "%H:%M")
        except ValueError:
            raise FormError(f"{label} is not a valid time.")
    return value


def _decimal(value, label):
    try:
        number = Decimal(value.replace(",", "").replace("$", ""))
    except InvalidOperation:
        raise FormError(f"{label} is not a number.")
    if not number.is_finite() or number < 0 or number > 100_000_000:
        raise FormError(f"{label} is out of range.")
    return number


def money_field(name, label, required=False):
    """Dollars typed by the user, returned as whole cents (or None when blank)."""
    value = field(name, label, required)
    if not value:
        return None
    return int((_decimal(value, label) * 100).quantize(Decimal(1), ROUND_HALF_UP))


def hours_field(name, label):
    hundredths = int((_decimal(field(name, label, True), label) * 100).quantize(Decimal(1), ROUND_HALF_UP))
    if not 0 < hundredths <= 2400:
        raise FormError(f"{label} must be more than 0 and no more than 24.")
    return hundredths


def line_amount(hundredths, rate_cents):
    return int((Decimal(hundredths) * rate_cents / 100).quantize(Decimal(1), ROUND_HALF_UP))


def fmt_money(cents):
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) // 100:,}.{abs(cents) % 100:02d}"


def fmt_hours(hundredths):
    return f"{hundredths / 100:,.2f}"


def fmt_date(iso):
    if not iso:
        return ""
    d = date.fromisoformat(str(iso)[:10])
    return f"{d:%b} {d.day}, {d.year}"


def fmt_time(value):
    if not value:
        return ""
    t = datetime.strptime(value, "%H:%M")
    return f"{t.hour % 12 or 12}:{t:%M} {t:%p}"


def fmt_stamp(stamp):
    if not stamp:
        return ""
    d = to_local(stamp)
    return f"{d:%b} {d.day}, {d.year}, {d.hour % 12 or 12}:{d:%M} {d:%p}"


def fmt_size(size):
    return f"{size / 1048576:.1f} MB" if size >= 1048576 else f"{max(1, round(size / 1024))} KB"
