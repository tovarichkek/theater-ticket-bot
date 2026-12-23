import csv
import re
from collections import Counter
from io import StringIO

PRICE_SUFFIX = re.compile(r" · \d[\d\s]*(?:[.,]\d{1,2})?\s*₽$")


def category_name(label: str) -> str:
    return PRICE_SUFFIX.sub("", label)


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
    writer.writerow(["Заявка", "Театр", "Спектакль", "Сеанс", "Категория", "Билетов"])
    for row in rows:
        writer.writerow([
            row["id"], spreadsheet_text(row["theater"]), spreadsheet_text(row["show"]),
            spreadsheet_text(row["performance"]), spreadsheet_text(category_name(row["category"])),
            row["quantity"],
        ])
    return data.getvalue().encode("utf-8-sig")
