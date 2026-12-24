import csv
from collections import Counter
from datetime import datetime
from html import escape
from io import StringIO

from catalog import category_name
from event_info import MOSCOW
from ui import attendee_lines


def category_summary(rows) -> str:
    ticket_counts = Counter()
    application_counts = Counter()
    for row in rows:
        category = category_name(row["category"])
        ticket_counts[category] += row["tickets"]
        application_counts[category] += row["applications"]
    categories = sorted(ticket_counts, key=str.casefold)
    lines = [f"Всего билетов — {sum(ticket_counts.values())}."]
    limit = 20
    lines.extend(
        f"{category} — {ticket_counts[category]} бил. ({application_counts[category]} заяв.)"
        for category in categories[:limit]
    )
    if len(categories) > limit:
        lines.append("Остальные категории есть в CSV.")
    return "\n".join(lines)


def spreadsheet_text(value: str) -> str:
    if value.lstrip()[:1] in {"=", "+", "-", "@"} or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def approved_csv(rows) -> bytes:
    data = StringIO(newline="")
    writer = csv.writer(data, delimiter=";")
    writer.writerow(["Заявка", "Театр", "Спектакль", "Сеанс", "Категория", "Билетов", "ФИО и группы"])
    for row in rows:
        writer.writerow([
            row["id"], spreadsheet_text(row["theater"]), spreadsheet_text(row["show"]),
            spreadsheet_text(row["performance"]), spreadsheet_text(category_name(row["category"])),
            row["quantity"], spreadsheet_text("\n".join(attendee_lines(row))),
        ])
    return data.getvalue().encode("utf-8-sig")


def session_key(row) -> tuple[str, str, str]:
    return row["theater"], row["show"], row["performance"]


def session_heading(key: tuple[str, str, str]) -> str:
    return " · ".join(key)


def session_totals(rows) -> dict[tuple[str, str, str], Counter]:
    events = {}
    for row in rows:
        key = session_key(row)
        events.setdefault(key, Counter())[category_name(row["category"])] += row["quantity"]
    return events


def report_counts(events) -> tuple[int, int]:
    return len(events), sum(sum(categories.values()) for categories in events.values())


def report_timestamp() -> str:
    return datetime.now(MOSCOW).strftime("%d.%m.%Y %H:%M МСК")


def report_attendees(row) -> list[str]:
    return [
        f"Заявка #{row['id']} · {category_name(row['category'])} · {row['quantity']} бил.",
        *(attendee_lines(row) or ["ФИО и группы не указаны в старой заявке."]),
    ]


def report_messages(events, rows) -> list[str]:
    if not events:
        return ["Актуальных одобренных заявок пока нет."]
    count, tickets = report_counts(events)
    lines = [
        "Сводка по одобренным заявкам", f"Сеансов — {count} · Билетов — {tickets}",
        f"Сформировано {report_timestamp()}",
    ]
    attendees = {}
    for row in rows:
        attendees.setdefault(session_key(row), []).append(report_attendees(row))
    for key, categories in events.items():
        lines.extend(("", f"<b>{escape(session_heading(key), quote=False)}</b>"))
        lines.extend(f"{escape(category, quote=False)} — {quantity}" for category, quantity in sorted(categories.items()))
        for application in attendees[key]:
            lines.extend(("", *(escape(line, quote=False) for line in application)))
    messages = []
    text = ""
    for line in lines:
        if len((text + line).encode("utf-16-le")) >= 7000:
            messages.append(text.rstrip())
            text = "Сводка по одобренным заявкам · продолжение\n"
        text += f"{line}\n"
    messages.append(text.rstrip())
    return messages
