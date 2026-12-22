"""Qt style rules shared by both pages, including native list view popups."""
from .theme import Appearance, DIM, MONO, SECONDARY, TEXT


def stylesheet(a: Appearance) -> str:
    p, c = a.px, a.colors
    line = "1px solid rgba(255,255,255,22)"
    strong = "1px solid rgba(255,255,255,41)"
    return f"""
    QWidget {{
        font-family: 'Roboto'; font-size: {p(13)}px; color: {TEXT};
        selection-color: #09090B; selection-background-color: {c.button};
    }}
    QLabel {{ background: transparent; }}
    QFrame#header, QFrame#brand, QFrame#section {{ background: transparent; border-bottom: {line}; }}
    QFrame#options, QFrame#settingsHeader {{ background: rgba(255,255,255,5); border-bottom: {line}; }}
    QFrame#tools {{ background: transparent; border-top: {line}; }}
    QFrame#footer {{ border-top: {line}; background: rgba(0,0,0,75); }}
    QFrame#footer QLabel, QLabel#tool, QLabel#toolState, QLabel#frost, QLabel#speed {{
        font-family: '{MONO}'; font-size: {p(11)}px; color: {SECONDARY};
    }}
    QFrame#footer QLabel#speed {{ color: {c.accent}; }}
    QLabel#toolState {{ color: {DIM}; }}
    QLabel#frost {{
        color: #FBBF24; font-size: {p(10)}px; border: 1px solid rgba(245,158,11,64);
        border-radius: {p(4)}px; padding: {p(2)}px {p(6)}px; background: rgba(245,158,11,25);
    }}
    QLabel#wordmark {{
        font-family: 'Oswald'; font-size: {p(21)}px; letter-spacing: {p(2)}px; font-weight: 700;
    }}
    QLabel#eyebrow {{ font-size: {p(11)}px; letter-spacing: 1px; color: {DIM}; font-weight: 500; }}
    QLabel#hint, QLabel#description {{ color: {DIM}; font-size: {p(12)}px; }}
    QLabel#sectionTitle, QLabel#title, QLabel#emptyTitle {{ font-weight: 700; }}
    QLabel#title {{ font-size: {p(16)}px; }}
    QLabel#rowTitle {{ font-size: {p(14)}px; font-weight: 700; }}
    QLabel#emptyTitle {{ font-size: {p(15)}px; }}
    QLabel#field {{ color: {SECONDARY}; font-size: {p(12)}px; }}
    QLabel#warning {{ color: #FCA5A5; font-size: {p(12)}px; }}
    QLineEdit, QComboBox, QPushButton, QPlainTextEdit {{
        background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
            stop:0 rgba(255,255,255,23), stop:1 rgba(255,255,255,9));
        border: {strong}; border-top-color: rgba(255,255,255,69); border-radius: {p(6)}px;
        padding: 0 {p(11)}px; min-height: {p(32)}px;
    }}
    QPushButton, QComboBox {{ font-weight: 500; }}
    QLineEdit, QPlainTextEdit {{
        font-size: {p(12)}px;
        background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
            stop:0 rgba(3,4,7,124), stop:1 rgba(9,10,13,61));
        border-top-color: rgba(0,0,0,137); border-bottom-color: rgba(255,255,255,62);
    }}
    QPlainTextEdit {{ font-family: '{MONO}'; padding: {p(10)}px; }}
    QLineEdit#url {{ font-size: {p(13)}px; font-family: '{MONO}'; padding-left: {p(13)}px; }}
    QLineEdit#url, QPushButton#fetch, QPushButton#download {{ min-height: {p(36)}px; }}
    QPushButton#fetch {{ padding: 0 {p(14)}px; }}
    QFrame#options QLineEdit, QFrame#options QComboBox, QPushButton#browse, QPushButton#reset, QPushButton#rowAction {{
        min-height: {p(26)}px; font-size: {p(12)}px; padding: 0 {p(9)}px; border-radius: {p(5)}px;
    }}
    QFrame#options QComboBox, QComboBox {{ padding-right: {p(15)}px; }}
    QPushButton#browse, QPushButton#reset {{ font-size: {p(11)}px; }}
    QPushButton#reset {{ color: {SECONDARY}; background: transparent; }}
    QPushButton#reset:disabled {{ color: {DIM}; border-color: rgba(255,255,255,18); }}
    QPushButton#reset:enabled:hover {{ color: {TEXT}; background: rgba(255,255,255,20); }}
    QLineEdit:hover {{ border-color: rgba(255,255,255,85); }}
    QComboBox:hover, QPushButton:hover {{
        background: rgba(255,255,255,23); border-color: rgba(255,255,255,76);
    }}
    QLineEdit:focus, QFrame#options QLineEdit:focus, QComboBox:focus, QPushButton:focus, QPlainTextEdit:focus {{
        border-color: {c.accent};
    }}
    QPushButton:pressed {{ background: rgba(255,255,255,37); }}
    QPushButton#download, QPushButton#primary {{
        background: {c.button}; color: #09090B; border-color: {c.button}; font-weight: 700;
        padding-left: {p(16)}px; padding-right: {p(16)}px;
    }}
    QPushButton#download:hover, QPushButton#primary:hover {{ background: {c.hover}; border-color: {c.hover}; }}
    QPushButton#download:focus, QPushButton#primary:focus {{ border-color: white; }}
    QPushButton#download:disabled {{
        color: rgba(9,9,11,215); background: {c.button}; border-color: {c.button};
    }}
    QLineEdit:disabled, QComboBox:disabled, QPushButton:disabled, QPushButton#primary:disabled {{
        color: #77777E; background: rgba(255,255,255,6); border-color: rgba(255,255,255,20);
    }}
    QLabel#saved {{ color: {SECONDARY}; font-size: {p(12)}px; }}
    QPushButton#quiet, QPushButton#paste {{
        min-height: {p(22)}px; border: 1px solid transparent; color: {SECONDARY}; background: transparent;
        padding: 0 {p(6)}px; font-size: {p(11)}px; border-radius: {p(4)}px;
    }}
    QPushButton#quiet:hover, QPushButton#paste:hover {{ background: rgba(255,255,255,23); color: {TEXT}; }}
    QPushButton#quiet:focus, QPushButton#paste:focus {{ border-color: {c.accent}; }}
    QPushButton#nav {{
        border: none; border-left: 2px solid transparent; border-radius: 0; background: transparent;
        text-align: left; padding-left: {p(18)}px; padding-right: 0; color: {SECONDARY};
        min-height: {p(39)}px;
    }}
    QPushButton#nav[collapsed="true"] {{ text-align: center; padding: 0; }}
    QPushButton#nav:hover {{ background: rgba(255,255,255,13); color: {TEXT}; }}
    QPushButton#nav:checked {{ background: rgba(255,255,255,22); color: {TEXT}; border-left-color: {c.accent}; }}
    QPushButton#nav:focus {{ border-left-color: {c.accent}; color: {TEXT}; }}
    QFrame#segments {{ background: rgba(0,0,0,98); border: {strong}; border-radius: {p(6)}px; }}
    QPushButton#segment {{
        min-height: {p(22)}px; padding: 0 {p(11)}px; color: {SECONDARY}; background: transparent;
        border: 1px solid transparent; border-radius: {p(4)}px; font-size: {p(12)}px;
    }}
    QPushButton#segment:hover {{ color: {TEXT}; background: rgba(255,255,255,12); }}
    QPushButton#segment:checked {{
        background: rgba(255,255,255,33); border-top-color: rgba(255,255,255,37); color: {TEXT};
    }}
    QPushButton#segment:focus {{ border-color: {c.accent}; }}
    QComboBox::drop-down {{ width: {p(18)}px; border: none; background: transparent; }}
    QComboBox::down-arrow {{ image: none; width: 0; height: 0; }}
    QComboBox QLineEdit {{ border: none; background: transparent; min-height: 0; padding: 0; }}
    QComboBox QAbstractItemView, QListView#frostMenu {{
        background-color: #111215; color: {TEXT}; border: 1px solid #414146;
        outline: 0; selection-background-color: #393537; selection-color: white;
    }}
    QComboBox QAbstractItemView::item, QListView#frostMenu::item {{
        background-color: #111215; color: #D4D4D8; padding: {p(7)}px {p(10)}px;
    }}
    QComboBox QAbstractItemView::item:enabled:selected, QComboBox QAbstractItemView::item:enabled:hover,
    QListView#frostMenu::item:enabled:selected, QListView#frostMenu::item:enabled:hover {{
        color: white; background-color: #373537;
    }}
    QComboBox QAbstractItemView::item:disabled, QListView#frostMenu::item:disabled {{ color: #64646B; }}
    QCheckBox {{ color: {SECONDARY}; spacing: {p(6)}px; font-size: {p(12)}px; }}
    QCheckBox:hover {{ color: {TEXT}; }}
    QCheckBox::indicator {{
        border: 1px solid #75757E; width: {p(12)}px; height: {p(12)}px;
        border-radius: {p(3)}px; background: rgba(0,0,0,70);
    }}
    QCheckBox::indicator:checked {{ background: {c.accent}; border-color: {c.accent}; }}
    QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {c.accent}; }}
    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: transparent; margin: 0; width: {p(7)}px; }}
    QScrollBar::handle:vertical {{ background: rgba(255,255,255,44); border-radius: 3px; min-height: 22px; }}
    QScrollBar::handle:vertical:hover {{ background: rgba(255,255,255,73); }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QDialog {{ background: {c.window}; }}
    QFrame#toast {{
        background: #15191F; border: 1px solid rgba(245,158,11,100); border-radius: {p(6)}px;
    }}
    QLabel#notice {{ color: {TEXT}; font-size: {p(12)}px; font-weight: 500; }}
    QFrame#toast QPushButton#quiet {{ padding: 0; font-size: {p(18)}px; }}
    QToolTip {{ background: #141416; color: {TEXT}; border: 1px solid #45454A; padding: 5px; }}
    """
