"""Темы оформления. Все цвета интерфейса задаются только здесь.

Цвета идут через палитру (так Fusion сам рисует стрелки и ползунки), форма — через QSS.
"""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).resolve().parents[1] / "assets"

# Есть в Windows 10 и новее, поддерживает кириллицу; запасные — на всякий случай.
FONT_FAMILIES = ["Bahnschrift", "Segoe UI"]


@dataclass(frozen=True)
class Theme:
    title: str
    window: str     # фон окна
    sidebar: str    # боковая панель
    surface: str    # карточки
    field: str      # поля ввода и списки
    button: str
    border: str
    text: str
    muted: str      # пояснения
    accent: str     # главные кнопки и выделение
    on_accent: str  # текст на accent
    second: str     # индикаторы и крупные цифры
    on_second: str


THEMES = {
    "classic": Theme(
        "Классическая", "#000000", "#0f0f0f", "#000000", "#000000", "#191919", "#424242",
        "#ffffff", "#aaaaaa", "#ffffff", "#000000", "#ffffff", "#000000",
    ),
    "cyberpunk": Theme(
        "Киберпанк", "#171717", "#101010", "#1f2a25", "#121212", "#365447", "#365447",
        "#ecfffb", "#9fbdb3", "#00f5d4", "#171717", "#00f5d4", "#171717",
    ),
    "vibe": Theme(
        "Кайф", "#24104f", "#1b0b3d", "#32195f", "#1d0c43", "#442677", "#4f2f86",
        "#fff4ec", "#c8b4e6", "#ff4d6d", "#24104f", "#ffb627", "#24104f",
    ),
    "violet": Theme(
        "Фиолетово", "#000000", "#0a0612", "#120c20", "#080510", "#241843", "#33215e",
        "#f4f0ff", "#a89cc8", "#7027ff", "#ffffff", "#ffffff", "#000000",
    ),
    "grunge": Theme(
        "Грязнулька", "#f5f0dc", "#171717", "#fffbea", "#fffdf2", "#e6dfc4", "#171717",
        "#171717", "#5c584a", "#f0442e", "#171717", "#c22f1c", "#ffffff",
    ),
    "volleyball": Theme(
        "Волейбол", "#cad3e6", "#1c4bbc", "#e7ecf6", "#f7f9fd", "#b4c1dc", "#8fa2cb",
        "#0f1f45", "#43517a", "#1c4bbc", "#ffffff", "#82be3b", "#0f1f45",
    ),
    "mono": Theme(
        "Черно-белая", "#ffffff", "#f0f0f0", "#ffffff", "#ffffff", "#e6e6e6", "#bdbdbd",
        "#000000", "#555555", "#000000", "#ffffff", "#000000", "#ffffff",
    ),
}
DEFAULT_THEME = "classic"


def luminance(color: str) -> float:
    channels = []
    for part in (color[1:3], color[3:5], color[5:7]):
        value = int(part, 16) / 255
        channels.append(value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(first: str, second: str) -> float:
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def readable_on(background: str, *candidates: str) -> str:
    return max(candidates, key=lambda color: contrast(color, background))


def chevron(way: str, name: str) -> str:
    """Путь к стрелке нужного цвета в виде, понятном QSS."""
    return (ASSETS / f"chevron_{way}_{name}.png").as_posix()


def nav_colors(name: str) -> tuple[str, str]:
    """(цвет пунктов боковой панели, цвет выбранного пункта)."""
    t = THEMES.get(name, THEMES[DEFAULT_THEME])
    return readable_on(t.sidebar, t.text, "#ffffff", "#171717"), t.on_accent


def stylesheet(name: str) -> str:
    t = THEMES[name]
    down, up = chevron("down", name), chevron("up", name)
    check = (ASSETS / f"check_{name}.png").as_posix()
    sidebar_text = readable_on(t.sidebar, t.text, "#ffffff", "#171717")
    value = t.second if contrast(t.second, t.surface) >= 3 else t.text
    # Полоска лежит поверх выделенного пункта и не должна с ним сливаться.
    indicator = t.second if contrast(t.second, t.accent) >= 1.5 else t.on_accent
    return f"""
QLabel#title {{ font-size: 19pt; font-weight: 600; }}
QLabel#muted {{ color: {t.muted}; }}
QLabel#value {{ font-size: 17pt; font-weight: 600; color: {value}; }}
QFrame#card {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 3px; }}
QListWidget#nav {{ background: {t.sidebar}; color: {sidebar_text}; border: none;
    padding: 8px; outline: none; }}
QListWidget#nav::item {{ padding: 10px 14px; border-radius: 2px; margin-bottom: 2px; }}
QListWidget#nav::item:selected {{ background: {t.accent}; color: {t.on_accent}; }}
QListWidget#nav::item:hover:!selected {{ border: 1px solid {t.muted}; }}
QWidget#navIndicator {{ background: {indicator}; }}
QWidget#brand {{ background: {t.sidebar}; }}
QLabel#brandName {{ color: {sidebar_text}; font-size: 14pt; font-weight: 600; }}
QLabel#heading {{ font-size: 12pt; font-weight: 600; }}
QLabel#number {{ font-size: 14pt; font-weight: 600; }}
QLabel#empty {{ color: {t.muted}; background: transparent; }}
QWidget#versionBox {{ background: {t.sidebar}; }}
QLabel#versionText {{ color: {sidebar_text}; font-weight: 600; }}
QLabel#versionState {{ color: {sidebar_text}; font-size: 9pt; }}
QPushButton#update {{ background: {t.second}; border-color: {t.second}; color: {t.on_second}; }}
QPushButton#update:hover {{ border-color: {sidebar_text}; }}
QPushButton {{ background: {t.button}; color: {t.text}; border: 1px solid {t.button};
    border-radius: 2px; padding: 6px 15px; }}
QPushButton:hover {{ border-color: {t.accent}; }}
QPushButton#primary {{ background: {t.accent}; border-color: {t.accent}; color: {t.on_accent}; }}
QPushButton#primary:hover {{ border-color: {t.text}; }}
QPushButton:disabled {{ background: transparent; border-color: {t.border}; color: {t.muted}; }}
QPushButton[rating] {{ padding: 3px 10px; }}
QPushButton[rating="yes"] {{ background: #1f7a49; border-color: #1f7a49; color: #ffffff; }}
QPushButton[rating="no"] {{ background: #a33340; border-color: #a33340; color: #ffffff; }}
QLineEdit {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 2px;
    padding: 5px; }}
QLineEdit:focus {{ border-color: {t.accent}; }}
QComboBox, QSpinBox, QDoubleSpinBox {{ background: {t.field}; color: {t.text};
    border: 1px solid {t.border}; border-radius: 2px; padding: 5px 9px; min-height: 18px; }}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: {t.muted}; }}
QComboBox:focus, QComboBox:on, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {t.accent}; }}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {t.muted};
    background: transparent; }}
QComboBox {{ combobox-popup: 0; padding-right: 28px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
    width: 26px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("{down}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {t.surface}; color: {t.text};
    border: 1px solid {t.border}; padding: 3px; outline: none;
    selection-background-color: {t.accent}; selection-color: {t.on_accent}; }}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 0 8px; border: none; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 26px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::down-button {{ subcontrol-origin: border; width: 22px; border: none;
    background: transparent; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::down-button:hover {{ background: {t.button}; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{up}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{down}"); width: 10px;
    height: 10px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; border: none; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; border: none; }}
QScrollBar::handle {{ background: {t.border}; border-radius: 2px; margin: 2px; }}
QScrollBar::handle:vertical {{ min-height: 32px; }}
QScrollBar::handle:horizontal {{ min-width: 32px; }}
QScrollBar::handle:hover, QScrollBar::handle:pressed {{ background: {t.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSlider:horizontal {{ min-height: 20px; background: transparent; }}
QSlider::groove:horizontal {{ height: 4px; background: {t.border}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {t.accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 10px; margin: -6px 0; background: {t.text};
    border: none; border-radius: 2px; }}
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:pressed {{ background: {t.accent}; }}
QSlider::sub-page:horizontal:disabled, QSlider::handle:horizontal:disabled {{
    background: {t.muted}; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 14px; height: 14px; background: {t.field};
    border: 1px solid {t.muted}; border-radius: 2px; }}
QCheckBox::indicator:hover {{ border-color: {t.accent}; }}
QCheckBox::indicator:checked {{ background: {t.accent}; border-color: {t.accent};
    image: url("{check}"); }}
QCheckBox::indicator:disabled {{ background: transparent; border-color: {t.border}; }}
QCheckBox::indicator:checked:disabled {{ background: {t.muted}; border-color: {t.muted}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {t.border}; }}
QTabWidget > QStackedWidget > QWidget {{ background: {t.surface}; }}
QTabBar::tab {{ background: transparent; color: {t.muted}; padding: 7px 18px; }}
QTabBar::tab:selected {{ color: {t.text}; border-bottom: 2px solid {t.second}; }}
QTableWidget, QTreeWidget {{ border: 1px solid {t.border}; border-radius: 2px;
    gridline-color: {t.border}; }}
QHeaderView::section {{ background: {t.surface}; color: {t.text}; border: none;
    border-bottom: 1px solid {t.border}; padding: 6px; }}
QProgressBar {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 2px;
    text-align: center; color: {t.text}; min-height: 16px; }}
QProgressBar::chunk {{ background: {t.button}; border-radius: 1px; }}
QListWidget#clips {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 2px;
    outline: none; }}
QListWidget#clips::item {{ background: {t.surface}; border: 2px solid {t.surface};
    border-radius: 3px; }}
QListWidget#clips::item:hover {{ border-color: {t.muted}; }}
QListWidget#clips::item:selected {{ background: {t.surface}; border-color: {t.accent}; }}
QLabel#tag {{ background: {t.field}; border: 1px solid {t.border}; border-radius: 2px;
    padding: 0 3px; font-size: 8pt; color: {t.muted}; }}
QLabel#thumb {{ background: {t.field}; color: {t.muted}; }}
QLabel#badge {{ padding: 2px 8px; border-radius: 2px; font-weight: 600; }}
QLabel#badge[level="high"] {{ background: #1f7a49; color: #ffffff; }}
QLabel#badge[level="normal"] {{ background: #e0a526; color: #171717; }}
QLabel#badge[level="low"] {{ background: #5d6068; color: #ffffff; }}
QLabel#badge[level="warning"] {{ background: #e0a526; color: #171717; }}
QLabel#badge[level="failed"] {{ background: #a33340; color: #ffffff; }}
"""


def phone_css() -> str:
    """Цвета страницы для телефона: две темы, те же, что «Классическая» и «Черно-белая»."""
    blocks = []
    for selector, name in ((":root", "classic"), (':root[data-theme="mono"]', "mono")):
        t = THEMES[name]
        values = "".join(f"--{key.replace('_', '-')}: {value}; "
                         for key, value in vars(t).items() if key != "title")
        blocks.append(f"{selector} {{ {values}}}")
    marks = {"yes": "#1f7a49", "no": "#a33340", "high": "#1f7a49", "normal": "#e0a526",
             "low": "#5d6068"}
    blocks.append(":root { " + "".join(f"--{k}: {v}; " for k, v in marks.items()) + "}")
    return "\n".join(blocks)


def palette(theme: Theme) -> QPalette:
    t = theme
    result = QPalette()
    roles = {
        "Window": t.window, "WindowText": t.text, "Base": t.field, "AlternateBase": t.surface,
        "Text": t.text, "Button": t.button, "ButtonText": t.text, "ToolTipBase": t.surface,
        "ToolTipText": t.text, "PlaceholderText": t.muted, "Highlight": t.accent,
        "HighlightedText": t.on_accent,
    }
    for role, color in roles.items():
        result.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in ("WindowText", "Text", "ButtonText"):
        result.setColor(
            QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor(t.muted)
        )
    return result


def apply_theme(app: QApplication, name: str = DEFAULT_THEME) -> None:
    """Можно вызывать повторно: тема меняется без перезапуска."""
    name = name if name in THEMES else DEFAULT_THEME
    theme = THEMES[name]
    app.setStyle("Fusion")
    app.setPalette(palette(theme))
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSize(10)
    # С подгонкой под пиксели при масштабе 125 % часть букв выходит жирнее других.
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    app.setStyleSheet(stylesheet(name))
