APP_NAME = "Streamix"
APP_DIR_NAME = "Streamix"
LISTS_DIR_NAME = "Lists"


def interest_category(score: int) -> str:
    """Категория по оценке 0–100: low, normal или high."""
    if score >= 70:
        return "high"
    if score >= 40:
        return "normal"
    return "low"


CATEGORY_LABELS = {"low": "Низкий", "normal": "Обычный", "high": "Высокий"}
