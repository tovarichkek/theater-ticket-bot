import re

PRICE_SUFFIX = re.compile(r" · \d[\d\s]*(?:[.,]\d{1,2})?\s*₽$")


def category_name(label: str) -> str:
    return PRICE_SUFFIX.sub("", label)


def category_key(label: str) -> str:
    return category_name(label).strip().casefold()
