"""Central theme for the ISyCode desktop GUI.

One palette, one global stylesheet. Widgets opt into roles through
objectName / dynamic properties instead of carrying inline colors, so the
whole app stays consistent and the look can change in one place.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QTableWidget

_THEME_ASSETS = (Path(__file__).parent / "assets" / "theme").as_posix()
_FONT_DIR = Path(__file__).parent / "assets" / "fonts"

# --- palette ---------------------------------------------------------------
BG = "#121315"          # window
SURFACE = "#17181b"     # panels, chat background
SURFACE_2 = "#1e2023"   # cards, inputs
SURFACE_3 = "#282a2e"   # hover, selected rows
BORDER = "#303237"
BORDER_SOFT = "#24262a"
TEXT = "#ececee"
TEXT_DIM = "#a9abb2"
TEXT_FAINT = "#8b8e96"
ACCENT = "#4cc9f0"      # ISyCode cyan: focus, links and the active tab only
ACCENT_DIM = "#1b3a46"
PRIMARY_BG = TEXT       # the one filled button per view
PRIMARY_FG = BG
OK = "#5fcf8a"
WARN = "#e8b44c"
ERR = "#ef7a7a"
USER_BUBBLE = "#26282c"
SIDEBAR = "#0e0f11"     # navigation and chat history

# Type scale: every size in the IDE is one of these five.
FONT_XS = 12   # captions, metadata, status bar
FONT_SM = 13   # secondary text, tabs, chips
FONT_MD = 14   # body (default)
FONT_LG = 16   # section and card titles
FONT_XL = 20   # page titles

UI_FONT = "Inter"
MONO = "'JetBrains Mono', 'Fira Code', 'DejaVu Sans Mono', Consolas, monospace"

# Diff colours used by ui/diff.py and the approval card.
DIFF_ADD_BG = "#1a2e21"
DIFF_ADD_FG = "#a6e3b7"
DIFF_DEL_BG = "#33201f"
DIFF_DEL_FG = "#f2b1ad"
DIFF_HDR_FG = ACCENT
DIFF_CTX_FG = TEXT_DIM

# Syntax colours for the editor highlighter.
SYN_KEYWORD = "#c792ea"
SYN_STRING = "#c3e88d"
SYN_COMMENT = "#7c818c"


STYLESHEET = f"""
* {{
    color: {TEXT};
    font-size: 14px;
}}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#chatScrollBody, QScrollArea#chatScroll {{ background: {BG}; border: none; }}
QWidget#emptyState {{ background: {BG}; }}

QToolTip {{
    background: {SURFACE_2}; color: {TEXT};
    border: 1px solid {BORDER}; padding: 4px 6px; border-radius: 4px;
}}

/* toolbar + status bar */
QToolBar {{
    background: {BG}; border: none; border-bottom: 1px solid {BORDER_SOFT};
    padding: 4px 8px; spacing: 6px;
}}
QToolBar QLabel {{ color: {TEXT_DIM}; }}
QToolBar#ideToolbar {{ padding: 8px 10px; spacing: 12px; }}
QLabel#ideBrand {{ color: {TEXT}; font-size: 16px; font-weight: 600; padding-right: 6px; }}
QFrame#ideNavigation {{ background: {SIDEBAR}; border-right: 1px solid {BORDER_SOFT}; }}
QFrame#ideNavigation QWidget, QFrame#ideNavigation QListWidget {{ background: transparent; }}
QFrame#ideNavigationSeparator {{ background: {BORDER_SOFT}; border: none; margin: 4px 6px; }}
QScrollArea#ideSectionList, QWidget#ideSectionRows {{ background: transparent; border: none; }}
QLabel#navigationSection {{ color: {TEXT_FAINT}; font-size: 12px; font-weight: 500; }}
QPushButton#ideNavigationItem {{
    text-align: left; padding: 7px 10px; background: transparent;
    color: {TEXT_DIM}; border: none; border-radius: 8px; min-height: 18px;
}}
QPushButton#ideNewConversation {{
    text-align: left; padding: 7px 10px; background: transparent; color: {TEXT};
    border: 1px solid {BORDER}; border-radius: 8px; font-weight: 500;
}}
QPushButton#ideNewConversation:hover {{ background: {SURFACE_2}; }}
QPushButton#ideNavigationItem[small="true"] {{ padding: 4px 4px 4px 11px; border-radius: 7px; min-height: 16px; font-size: 12px; }}
QFrame#sideRail {{ background: {SIDEBAR}; border-left: 1px solid {BORDER_SOFT}; }}
QToolButton#sideRailButton {{
    background: transparent; border: none; border-radius: 9px; padding: 7px 2px 6px 2px; color: {TEXT_DIM}; font-size: 11px;
}}
QToolButton#sideRailButton:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QToolButton#sideRailButton:checked {{ background: {SURFACE_3}; color: {TEXT}; font-weight: 500; }}
QToolButton#sideRailButton[busy="true"] {{ background: #2e1f57; color: #ede9fe; }}
QFrame#sidePanel {{ background: {BG}; border-left: 1px solid {BORDER_SOFT}; }}
QLabel#sideTitle {{ font-size: 14px; font-weight: 600; color: {TEXT}; }}
QLabel#sideActivity {{ color: #a78bfa; font-size: 12px; font-weight: 500; padding-left: 8px; }}
QPushButton#browserSmall {{ padding: 4px 9px; min-width: 14px; }}
QFrame#terminalRequest {{ background: #1e1836; border: 1px solid #4c3a8a; border-radius: 10px; }}
QLabel#terminalRequestTitle {{ font-weight: 600; color: {TEXT}; }}
QLineEdit[secret="true"] {{ border: 1px solid {WARN}; }}
QPushButton#ideNavigationItem:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QPushButton#ideNavigationItem:checked {{
    background: {SURFACE_3}; color: {TEXT}; font-weight: 500;
}}
QWidget#ideWorkPage, QStackedWidget#idePages {{ background: {BG}; }}
QLabel#conversationTitle {{ font-size: 14px; font-weight: 500; color: {TEXT}; }}
QWidget#modeSegment {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}
QPushButton#viewSwitch, QPushButton#modeSwitch {{ background: transparent; border: 1px solid transparent; border-radius: 8px; color: {TEXT_DIM}; min-height: 20px; padding: 4px 12px; font-size: 13px; }}
QPushButton#viewSwitch:checked, QPushButton#modeSwitch:checked {{ background: {SURFACE_3}; color: {TEXT}; font-weight: 500; border-color: {BORDER}; }}
QTabWidget#ideInspector {{ border-left: 1px solid {BORDER_SOFT}; }}
QLabel#pageTitle {{ font-size: 20px; font-weight: 600; padding: 2px 0; }}
QLabel#pageSubtitle {{ color: {TEXT_DIM}; font-size: 13px; padding-bottom: 14px; }}
QGroupBox {{ border: 1px solid {BORDER_SOFT}; border-radius: 10px; margin-top: 24px; padding: 6px 4px 4px 4px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 2px; top: 0px; padding: 0 4px 4px 4px; color: {TEXT}; font-weight: 600; font-size: 14px; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator, QAbstractItemView::indicator {{ width: 16px; height: 16px; border: 1px solid {TEXT_DIM}; border-radius: 4px; background: {SURFACE_2}; }}
QCheckBox::indicator:hover, QAbstractItemView::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked, QAbstractItemView::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url({_THEME_ASSETS}/check.svg); }}
QCheckBox::indicator:disabled, QAbstractItemView::indicator:disabled {{ border-color: {BORDER}; background: {SURFACE}; }}
QStatusBar {{ background: {BG}; border-top: 1px solid {BORDER_SOFT}; color: {TEXT_DIM}; }}
QStatusBar QLabel {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel#modeBadge {{
    border-radius: 9px; padding: 1px 10px; font-size: 12px; font-weight: 500;
}}
QLabel#modeBadge[mode="plan"] {{ background: {SURFACE_3}; color: {TEXT_DIM}; }}
QLabel#modeBadge[mode="coder"] {{ background: {SURFACE_3}; color: {TEXT}; }}
QLabel#contextMeter[level="ok"] {{ color: {TEXT_FAINT}; }}
QLabel#contextMeter[level="warn"] {{ color: {WARN}; }}
QLabel#contextMeter[level="err"] {{ color: {ERR}; }}

QToolButton#menuButton {{
    border: none; padding: 4px 8px; font-size: 16px; border-radius: 8px;
}}
QToolButton#menuButton:hover {{ background: {SURFACE_3}; }}
QToolButton#menuButton::menu-indicator {{ image: none; }}

/* menus */
QMenu {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; padding: 4px; border-radius: 8px;
}}
QMenu::item {{ padding: 6px 22px 6px 14px; border-radius: 5px; }}
QMenu::item:selected {{ background: {SURFACE_3}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}

/* inputs */
QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QComboBox, QSpinBox {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 5px 8px; selection-background-color: {ACCENT_DIM};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus {{
    border: 1px solid {ACCENT};
}}
QPushButton:focus, QToolButton:focus {{
    border: 2px solid {ACCENT};
}}
QTabBar::tab:focus {{
    border: 2px solid {ACCENT};
}}
QTreeView:focus, QListWidget:focus {{
    border: 2px solid {ACCENT};
}}
QComboBox {{
    padding-right: 26px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url({_THEME_ASSETS}/chevron-down.svg);
    width: 12px; height: 12px;
}}
QComboBox::down-arrow:hover, QComboBox::down-arrow:on {{
    image: url({_THEME_ASSETS}/chevron-down-hover.svg);
}}
QSpinBox {{ max-width: 160px; padding-right: 22px; }}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: border; width: 18px; background: {SURFACE_3}; border: none;
}}
QSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
QSpinBox::up-arrow {{ image: url({_THEME_ASSETS}/chevron-up.svg); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url({_THEME_ASSETS}/chevron-down.svg); width: 10px; height: 10px; }}
QSpinBox:disabled, QLineEdit:disabled, QComboBox:disabled {{ color: {TEXT_FAINT}; background: {SURFACE}; border-color: {BORDER_SOFT}; }}
QComboBox QAbstractItemView {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; selection-background-color: {SURFACE_3};
}}
QPlainTextEdit#monoView, QTextEdit#monoView {{
    font-family: {MONO}; font-size: 12px; background: {SURFACE};
}}

/* buttons */
QPushButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 6px 14px;
}}
QPushButton:hover {{ background: {SURFACE_3}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: {TEXT_FAINT}; background: {SURFACE}; border-color: {BORDER_SOFT}; }}
QPushButton[variant="primary"] {{
    background: {PRIMARY_BG}; color: {PRIMARY_FG}; border: 1px solid {PRIMARY_BG}; font-weight: 600;
}}
QPushButton[variant="primary"]:hover {{ background: #ffffff; border-color: #ffffff; }}
QPushButton[variant="primary"]:disabled {{ background: {SURFACE}; color: {TEXT_FAINT}; border: 1px solid {BORDER_SOFT}; font-weight: 500; }}
QPushButton[variant="danger"] {{ color: {ERR}; border-color: transparent; background: transparent; }}
QPushButton[variant="danger"]:hover {{ background: {DIFF_DEL_BG}; }}
QPushButton[variant="danger"]:disabled {{ color: {TEXT_FAINT}; border-color: {BORDER_SOFT}; }}
QPushButton[variant="approve"] {{ background: {PRIMARY_BG}; color: {PRIMARY_FG}; border: none; font-weight: 600; }}
QPushButton[variant="approve"]:hover {{ background: #ffffff; }}
QPushButton[variant="ghost"] {{
    background: transparent; border: 1px solid transparent; color: {TEXT_DIM};
    padding: 3px 10px; font-size: 13px;
}}
QPushButton[variant="ghost"]:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QPushButton#messageAction {{
    background: transparent; border: 1px solid transparent; color: {TEXT_FAINT};
    padding: 2px 8px; font-size: 12px; border-radius: 7px;
}}
QPushButton#messageAction:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QPushButton#messageAction:disabled {{ color: {TEXT_FAINT}; background: transparent; }}
QPushButton#scrollBottom {{
    background: {SURFACE_3}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 14px;
    font-size: 12px; font-weight: 500;
}}

/* chat */
QFrame#composer {{ background: {BG}; border: none; }}
QComboBox#composerCombo {{
    background: transparent; border: 1px solid transparent; border-radius: 8px;
    color: {TEXT_DIM}; padding: 3px 22px 3px 8px; font-size: 13px; min-height: 18px;
}}
QComboBox#composerCombo:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QComboBox#composerCombo:focus {{ border: 1px solid transparent; background: {SURFACE_3}; color: {TEXT}; }}
QListWidget#modelBrowser:focus {{ border: 1px solid {BORDER}; }}
QComboBox#composerCombo::drop-down {{ width: 18px; }}
QPushButton#composerChipButton {{
    background: transparent; border: 1px solid transparent; border-radius: 8px;
    color: {TEXT_FAINT}; padding: 3px 8px; font-size: 13px;
}}
QPushButton#composerChipButton:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QWidget#modeSegment QPushButton#modeSwitch {{ min-width: 40px; padding: 2px 5px; font-size: 13px; min-height: 18px; }}
QPushButton#commandSearch {{
    text-align: left; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px;
    color: {TEXT_FAINT}; padding: 5px 12px; font-size: 13px;
}}
QPushButton#commandSearch:hover {{ border-color: #4a4d53; color: {TEXT_DIM}; }}
QFrame#composerBox {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 16px;
}}
QFrame#composerBox[focused="true"] {{ border-color: #4a4d53; }}
QPlainTextEdit#promptComposer, QPlainTextEdit#promptComposer:focus {{
    background: transparent; border: none; border-radius: 0;
    padding: 4px 4px; font-size: 14px;
}}
QToolButton#composerChip {{
    background: transparent; border: 1px solid transparent; border-radius: 8px;
    color: {TEXT_DIM}; padding: 3px 8px; font-size: 13px;
}}
QToolButton#composerChip:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QToolButton#composerChip:focus {{ background: {SURFACE_3}; color: {TEXT}; }}
QToolButton#composerChip[tone="warn"] {{ color: {WARN}; }}
QLabel#effortEnd {{ color: {TEXT_FAINT}; font-size: 12px; }}
QLabel#effortName {{ color: {TEXT}; font-size: 20px; font-weight: 600; }}
QLabel#effortWord {{ color: {TEXT_FAINT}; font-family: {MONO}; font-size: 12px; }}
QLabel#effortMeaning {{ color: {TEXT_DIM}; font-size: 13px; }}
QLabel#effortSource {{ color: {TEXT_FAINT}; font-size: 12px; }}
QLabel#effortSource[tone="warn"] {{ color: {WARN}; }}
QPushButton#effortAuto {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 12px;
    color: {TEXT_DIM}; padding: 3px 12px; font-size: 13px; min-height: 18px;
}}
QPushButton#effortAuto:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QPushButton#effortAuto:focus {{ border-color: {ACCENT}; }}
QToolButton#composerChip::menu-indicator {{ image: none; width: 0; }}
QPushButton#composerIconButton {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 15px;
    padding: 0; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px;
}}
QPushButton#composerIconButton:hover {{ background: {SURFACE_3}; }}
QPushButton#composerSend {{
    background: {PRIMARY_BG}; border: none; border-radius: 15px; padding: 0;
    min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px;
}}
QPushButton#composerSend:hover {{ background: #ffffff; }}
QPushButton#composerSend:disabled {{ background: {SURFACE_3}; }}
QPushButton#composerSend[stop="true"] {{ background: {SURFACE_3}; border: 1px solid {BORDER}; }}
QLabel#composerStatus {{ color: {TEXT_FAINT}; font-size: 12px; }}
QFrame#composerNotice {{ background: transparent; border: 1px solid {BORDER}; border-radius: 10px; }}
QLabel#composerNoticeText {{ color: {TEXT_DIM}; font-size: 13px; border: none; }}
QLabel#composerStatus[state="ready"] {{ color: {TEXT_FAINT}; }}
QLabel#composerStatus[state="working"] {{ color: {TEXT_DIM}; }}
QLabel#composerStatus[state="error"] {{ color: {ERR}; }}
QLabel#composerStats, QLabel#composerHint {{ color: {TEXT_FAINT}; font-size: 12px; }}

QTextBrowser#userBubble {{
    background: {USER_BUBBLE}; border: none; border-radius: 16px; padding: 6px 12px;
}}
QFrame#assistantBubble {{
    background: transparent; border: none;
}}
QTextBrowser#assistantBody {{ background: transparent; border: none; padding: 0; }}
QLabel#bubbleAuthor {{ color: {TEXT_DIM}; font-weight: 500; font-size: 13px; }}
QLabel#bubbleAuthorUser {{ color: {TEXT_DIM}; font-weight: 600; font-size: 12px; }}
QLabel#systemMessage {{ color: {TEXT_FAINT}; font-size: 12px; padding: 2px 6px; }}

QFrame#toolCard {{
    background: transparent; border: 1px solid {BORDER_SOFT}; border-left: 2px solid {BORDER};
    border-radius: 10px;
}}
QFrame#toolCard[state="ok"] {{ border-left-color: {OK}; }}
QFrame#toolCard[state="fail"] {{ border-left-color: {ERR}; }}
QFrame#toolCard[state="running"] {{ border-left-color: {TEXT_DIM}; }}
QLabel#toolTitle {{ font-family: {MONO}; font-size: 12px; font-weight: 600; }}
QLabel#toolArgs {{ font-family: {MONO}; font-size: 12px; color: {TEXT_DIM}; }}
QLabel#toolStatus {{ font-size: 12px; color: {TEXT_DIM}; }}

QFrame#approvalCard {{
    background: {BG}; border: 1px solid {BORDER}; border-radius: 12px;
}}
QFrame#approvalCard[decision="approved"] {{ border-color: #2c4a36; }}
QFrame#approvalCard[decision="rejected"] {{ border-color: #4d2c2c; }}
QLabel#approvalTitle {{ color: {TEXT}; font-weight: 500; font-size: 14px; }}
QLabel#approvalStats {{ font-family: {MONO}; font-size: 12px; }}
QLabel#approvalTarget {{ color: {TEXT_FAINT}; font-size: 13px; }}
QLabel#approvalBadge {{ color: {TEXT_FAINT}; font-size: 12px; font-weight: 400; }}
QFrame#approvalCard[decision="approved"] QLabel#approvalBadge {{ color: {OK}; }}
QFrame#approvalCard[decision="rejected"] QLabel#approvalBadge {{ color: {ERR}; }}
QTextBrowser#approvalDiff {{ background: {SURFACE}; font-family: {MONO}; font-size: 12px; }}

/* empty state */
QWidget#emptyState QLabel#emptyTitle {{
    color: {TEXT}; font-size: 20px; font-weight: 500;
}}
QWidget#emptyState QPushButton#suggestionChip {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 14px;
    color: {TEXT_DIM}; padding: 5px 12px; font-size: 13px;
}}
QWidget#emptyState QPushButton#suggestionChip:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QWidget#emptyState QLabel#emptySubtitle {{ color: {TEXT_DIM}; font-size: 13px; }}
QWidget#emptyState QLabel#emptyKeys {{ color: {TEXT_FAINT}; font-size: 12px; }}

/* workspace + trees + tables */
QWidget#workspacePanel {{ background: {BG}; }}
QLabel#sectionTitle {{
    color: {TEXT_FAINT}; font-size: 12px; font-weight: 500;
}}
QFrame#editorReloadBanner {{
    background: #2a2412; border: 1px solid #6b5517; border-radius: 6px; padding: 4px 8px;
}}
QLabel#editorReloadLabel {{ color: {WARN}; font-size: 12px; font-weight: 600; }}
QFrame#editorFindBar {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 6px;
}}
QLabel#editorFindStatus, QLabel#editorMessage {{ color: {TEXT_FAINT}; font-size: 12px; }}
QLabel#editorEmptyState {{
    background: {SURFACE}; border: 1px solid {BORDER_SOFT}; border-radius: 6px;
}}
QLabel#gitLabel {{ color: {TEXT_FAINT}; font-size: 12px; }}
QTreeView, QListWidget, QTreeWidget, QTableWidget {{
    background: {BG}; border: none; outline: none; alternate-background-color: {SURFACE};
}}
QTreeView::item, QListWidget::item, QTreeWidget::item {{ padding: 3px 4px; border-radius: 4px; }}
QTreeView::item:hover, QListWidget::item:hover, QTreeWidget::item:hover {{ background: {SURFACE_2}; }}
QTreeView::item:selected, QListWidget::item:selected, QTreeWidget::item:selected {{
    background: {SURFACE_3}; color: {TEXT};
}}
QHeaderView::section {{
    background: {SURFACE}; color: {TEXT_DIM}; border: none;
    border-bottom: 1px solid {BORDER}; padding: 6px 10px; font-size: 12px; font-weight: 600;
}}
QTableWidget {{ gridline-color: {BORDER_SOFT}; }}

/* GitHub */
QFrame#ghCard {{ background: {SURFACE}; border: 1px solid {BORDER_SOFT}; border-radius: 12px; }}
QFrame#ghWelcome {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 16px; }}
QScrollArea#ghScroll, QScrollArea#ghScroll > QWidget > QWidget {{ background: transparent; }}
QLabel#ghCardTitle, QLabel#githubSectionTitle {{ font-size: 16px; font-weight: 600; }}
QLabel#ghHello {{ font-size: 20px; font-weight: 600; }}
QLabel#repoTitle {{ font-size: 20px; font-weight: 600; }}
QLabel#repoDescription {{ color: {TEXT_DIM}; font-size: 14px; }}
QLabel#repoMetadata {{ color: {TEXT_FAINT}; font-size: 12px; }}
QLabel#ghFact {{ color: {TEXT_DIM}; font-size: 13px; }}
QLabel#ghError {{ color: {ERR}; font-size: 13px; }}
QLabel#ghNotice {{ color: {TEXT_DIM}; font-size: 13px; }}
QLabel#ghNotice[state="success"] {{ color: {OK}; }}
QLabel#ghNotice[state="error"] {{ color: {ERR}; }}
QLabel#ghPill {{ background: {SURFACE_3}; color: {TEXT_DIM}; border-radius: 9px; padding: 2px 9px; font-size: 12px; font-weight: 500; }}
QLabel#ghPill[tone="ok"] {{ background: {DIFF_ADD_BG}; color: {OK}; }}
QLabel#ghPill[tone="err"] {{ background: {DIFF_DEL_BG}; color: {ERR}; }}
QLabel#ghPill[tone="warn"] {{ background: #2e2716; color: {WARN}; }}
QLabel#ghPill[tone="run"] {{ background: {ACCENT_DIM}; color: {ACCENT}; }}
QLabel#ghPill[tone="merged"] {{ background: #2a2338; color: #b48cf2; }}
QPushButton#githubAccount {{ background: transparent; border: 1px solid {BORDER}; border-radius: 12px; padding: 4px 12px; color: {TEXT_DIM}; font-size: 13px; }}
QPushButton#githubAccount:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QPushButton#githubAccount[verified="true"] {{ color: {TEXT}; }}
QPushButton#ghHome {{ text-align: left; padding: 7px 10px; background: transparent; border: none; border-radius: 8px; color: {TEXT_DIM}; }}
QPushButton#ghHome:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QPushButton#ghHome:checked {{ background: {SURFACE_3}; color: {TEXT}; font-weight: 500; }}
QPushButton#ghChip {{ background: transparent; border: 1px solid {BORDER}; border-radius: 10px; padding: 3px 8px; font-size: 12px; color: {TEXT_DIM}; }}
QPushButton#ghChip:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QPushButton#ghChip:checked {{ background: {SURFACE_3}; border-color: {SURFACE_3}; color: {TEXT}; font-weight: 500; }}
QListWidget#ghRows {{ background: transparent; border: none; outline: none; }}
QListWidget#ghRows:focus {{ border: none; }}
QListWidget#ghFolders {{ background: {BG}; border: 1px solid {BORDER_SOFT}; border-radius: 8px; padding: 4px; }}
QTabWidget#ghTabs::pane {{ background: transparent; border: none; border-top: 1px solid {BORDER_SOFT}; }}
QTextBrowser#ghProse {{ background: transparent; border: none; padding: 8px 4px; }}

/* drawer tabs */
QTabWidget::pane {{ border: none; border-top: 1px solid {BORDER_SOFT}; background: {SURFACE}; }}
QTabBar::tab {{
    background: transparent; color: {TEXT_DIM}; padding: 9px 16px; margin-right: 2px;
    border: none; border-bottom: 2px solid transparent; font-size: 13px; font-weight: 500;
}}
QTabBar::tab:hover {{ color: {TEXT}; background: transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom-color: {ACCENT}; font-weight: 500; background: transparent; }}
QTabBar::close-button {{
    image: url({_THEME_ASSETS}/close.svg); subcontrol-position: right; border-radius: 4px; margin: 2px;
}}
QTabBar::close-button:hover {{ image: url({_THEME_ASSETS}/close-hover.svg); background: {SURFACE_3}; }}
QTabBar QToolButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER_SOFT}; border-radius: 3px;
    color: {TEXT_DIM};
}}
QTabBar QToolButton:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QPushButton#drawerToggle {{
    border: none; background: transparent; color: {TEXT_DIM}; padding: 0; border-radius: 4px;
}}
QPushButton#drawerToggle:hover {{ background: {SURFACE_3}; color: {TEXT}; }}

QLabel#hostShellBanner {{
    background: #2a2412; color: {WARN}; border: 1px solid #6b5517;
    border-radius: 6px; padding: 8px 10px; font-size: 13px;
}}

/* splitters + scrollbars */
QSplitter::handle {{ background: {BORDER_SOFT}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {TEXT_FAINT}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* command palette */
QDialog#commandPalette {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 10px; }}
QDialog#commandPalette QLineEdit {{ font-size: 14px; padding: 8px 10px; }}
QListWidget#conversationList {{ background: transparent; border: none; }}
QListWidget#conversationList::item {{ padding: 6px 10px; border-radius: 8px; color: {TEXT_DIM}; }}
QListWidget#conversationList::item:selected {{ background: {SURFACE_3}; color: {TEXT}; }}
QListWidget#conversationList::item:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QScrollArea#conversationList {{ background: transparent; border: none; }}
QPushButton#repoBranchHeader {{ background: transparent; border: none; color: {TEXT}; font-weight: 600; text-align: left; padding: 5px 6px; border-radius: 8px; }}
QPushButton#repoBranchHeader:hover {{ background: {SURFACE_2}; }}
QFrame#conversationBranch {{ background: transparent; border-radius: 8px; }}
QFrame#conversationBranch:hover {{ background: {SURFACE_2}; }}
QFrame#conversationBranchActive {{ background: {SURFACE_3}; border-radius: 8px; }}
QPushButton#conversationBranchTitle {{ background: transparent; border: none; color: {TEXT_DIM}; text-align: left; padding: 4px 2px; }}
QFrame#conversationBranchActive QPushButton#conversationBranchTitle {{ color: {TEXT}; }}
QPushButton#conversationPrChip {{ background: {ACCENT_DIM}; border: 1px solid {BORDER}; color: {ACCENT}; border-radius: 8px; padding: 1px 6px; font-size: {FONT_XS}px; }}
QPushButton#conversationPrChip:disabled {{ color: {TEXT_FAINT}; background: {SURFACE_2}; }}
QDialog#commandPalette QListWidget {{ background: {SURFACE_2}; }}
QListWidget#composerSuggestions {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 10px; padding: 4px; outline: none; }}
QListWidget#composerSuggestions::item {{ padding: 6px 9px; border-radius: 7px; color: {TEXT_DIM}; font-size: 13px; }}
QListWidget#composerSuggestions::item:selected {{ background: {SURFACE_3}; color: {TEXT}; }}
QListWidget#composerSuggestions::item:hover {{ background: {SURFACE_3}; color: {TEXT}; }}

/* ChatGPT-style sidebar & vertical navigation */
QWidget#chatgptSidebar {{
    background: {BG};
    border-right: 1px solid {BORDER_SOFT};
}}
QListWidget#chatgptNavList {{
    background: transparent;
    border: none;
    outline: none;
    padding: 2px;
}}
QListWidget#chatgptNavList::item {{
    color: {TEXT_DIM};
    border-radius: 6px;
    padding: 7px 10px;
    margin-bottom: 2px;
    font-size: 13px;
    font-weight: 500;
}}
QListWidget#chatgptNavList::item:hover {{
    color: {TEXT};
    background: {SURFACE_2};
}}
QListWidget#chatgptNavList::item:selected {{
    color: {TEXT};
    background: {SURFACE_3};
    font-weight: 600;
}}

/* Shared roles: widgets opt in with theme.set_role(widget, role, tone) */
*[role="muted"] {{ color: {TEXT_FAINT}; font-size: 12px; border: none; }}
*[role="secondary"] {{ color: {TEXT_DIM}; font-size: 13px; border: none; }}
*[role="sectionLabel"] {{ color: {TEXT_FAINT}; font-size: 12px; font-weight: 500; }}
*[role="pageTitle"] {{ color: {TEXT}; font-size: 20px; font-weight: 600; }}
*[role="cardTitle"] {{ color: {TEXT}; font-size: 16px; font-weight: 600; }}
QPlainTextEdit[role="mono"], QTextEdit[role="mono"], QTextBrowser[role="mono"], QLineEdit[role="mono"] {{
    font-family: {MONO}; font-size: 12px;
}}
QLabel[role="pill"], QPushButton[role="pill"] {{
    padding: 3px 10px; border-radius: 10px; font-size: 12px; font-weight: 500;
    background: {SURFACE_3}; color: {TEXT_DIM}; border: 1px solid transparent;
}}
QPushButton[role="pill"]:hover {{ border-color: {BORDER}; color: {TEXT}; }}
*[role="pill"][tone="info"] {{ color: {TEXT}; }}
*[role="pill"][tone="ok"] {{ background: {DIFF_ADD_BG}; color: {OK}; }}
*[role="pill"][tone="err"] {{ background: {DIFF_DEL_BG}; color: {ERR}; }}
*[role="pill"][tone="warn"] {{ background: #2e2716; color: {WARN}; }}
*[role="warningBanner"] {{
    padding: 8px 10px; border-radius: 8px; background: #2a2416; border: 1px solid #5c4a1e;
    color: {WARN}; font-size: 13px;
}}
QFrame[role="attachmentChip"] {{ background: {SURFACE_3}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame[role="attachmentChip"] QLabel {{ border: none; background: transparent; }}
QPushButton[role="removeButton"] {{
    border: none; color: {TEXT_FAINT}; font-weight: 600; background: transparent; padding: 0;
}}
QPushButton[role="removeButton"]:hover {{ color: {ERR}; }}
QPushButton[role="disclosure"] {{
    text-align: left; padding: 3px 8px; color: {TEXT_FAINT}; font-size: 12px;
    background: transparent; border: none;
}}
QPushButton[role="disclosure"]:hover {{ color: {TEXT}; }}
QFrame[role="popover"] {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame[role="popover"] QLabel {{ border: none; background: transparent; }}
QFrame[role="graphCanvas"], QGraphicsView[role="graphCanvas"] {{
    background: {BG}; border: 1px solid {BORDER_SOFT}; border-radius: 8px;
}}

/* Panel help / info button */
QPushButton#helpButton {{
    background: {SURFACE_2};
    color: {TEXT_DIM};
    border: 1px solid {BORDER};
    border-radius: 11px;
    font-size: 12px;
    font-weight: 600;
    min-width: 22px;
    max-width: 22px;
    min-height: 22px;
    max-height: 22px;
    padding: 0;
}}
QPushButton#helpButton:hover {{
    background: {SURFACE_3};
    color: {TEXT};
    border-color: {BORDER};
}}

/* Status panel cards */
QFrame#statusCard {{
    background: {SURFACE_2};
    border: 1px solid {BORDER_SOFT};
    border-radius: 8px;
    padding: 10px;
}}
QLabel#statusCardTitle {{
    font-size: 12px;
    font-weight: 500;
    color: {TEXT_FAINT};
}}
QLabel#statusCardValue {{
    font-size: 14px;
    font-weight: 600;
    color: {TEXT};
}}

/* Proveedores y modelos: tarjetas, banner de estado y pruebas en paralelo */
QPushButton[variant="accent"] {{
    border: 1px solid {ACCENT}; color: {ACCENT}; background: {ACCENT_DIM};
    font-weight: 600;
}}
QPushButton[variant="accent"]:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QPushButton[variant="accent"]:disabled {{
    color: {TEXT_FAINT}; background: {SURFACE}; border-color: {BORDER_SOFT};
}}
QFrame#providerSideCard, QFrame#providerMainCard {{
    background: {SURFACE}; border: 1px solid {BORDER_SOFT}; border-radius: 14px;
}}
QListWidget#providerCatalog, QListWidget#providerProfiles,
QListWidget#providerProbeResults, QListWidget#modelBrowser {{
    background: {SURFACE_2}; border: 1px solid {BORDER_SOFT};
    border-radius: 10px; padding: 4px;
}}
QListWidget#providerCatalog::item, QListWidget#providerProfiles::item,
QListWidget#providerProbeResults::item, QListWidget#modelBrowser::item {{
    padding: 6px 8px; border-radius: 8px; color: {TEXT_DIM};
}}
QListWidget#providerCatalog::item:selected, QListWidget#providerProfiles::item:selected,
QListWidget#providerProbeResults::item:selected, QListWidget#modelBrowser::item:selected {{
    background: {SURFACE_3}; color: {TEXT};
    border-left: 3px solid {ACCENT};
}}
QFrame#providerStatusBanner {{
    background: {SURFACE_2}; border: 1px solid {BORDER_SOFT};
    border-left: 4px solid {TEXT_FAINT}; border-radius: 12px;
}}
QFrame#providerStatusBanner[state="ok"] {{
    background: {DIFF_ADD_BG}; border-color: #2c4a36; border-left-color: {OK};
}}
QFrame#providerStatusBanner[state="error"] {{
    background: {DIFF_DEL_BG}; border-color: #4d2c2c; border-left-color: {ERR};
}}
QFrame#providerStatusBanner[state="warn"] {{
    background: #2a2416; border-color: #5c4a1e; border-left-color: {WARN};
}}
QFrame#providerStatusBanner[state="info"] {{
    background: {ACCENT_DIM}; border-color: {BORDER}; border-left-color: {ACCENT};
}}
QLabel#providerStatusTitle {{ font-size: 14px; font-weight: 600; color: {TEXT}; }}
QLabel#providerConnectionStatus {{ color: {TEXT_DIM}; font-size: 13px; }}
QFrame#providerProbeCard {{
    background: {SURFACE_2}; border: 1px solid {BORDER_SOFT}; border-radius: 12px;
}}
QProgressBar {{
    background: {SURFACE}; border: 1px solid {BORDER_SOFT}; border-radius: 8px;
    text-align: center; color: {TEXT}; font-size: 12px; min-height: 18px;
}}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 7px; }}
"""

# Inline CSS for rich-text documents (QTextBrowser does not read QSS).
DOCUMENT_CSS = f"""
body {{ color: {TEXT}; font-size: 14px; line-height: 1.45; }}
a {{ color: {ACCENT}; text-decoration: none; }}
h1 {{ font-size: 20px; margin: 14px 0 6px 0; }}
h2 {{ font-size: 17px; margin: 12px 0 5px 0; }}
h3 {{ font-size: 15px; margin: 10px 0 4px 0; }}
h4, h5, h6 {{ font-size: 14px; margin: 8px 0 4px 0; color: {TEXT_DIM}; }}
p {{ margin: 0 0 7px 0; }}
ul, ol {{ margin: 2px 0 8px 0; }}
li {{ margin: 0 0 3px 0; }}
hr {{ border: none; border-top: 1px solid {BORDER_SOFT}; margin: 10px 0; }}
pre {{
    background: {BG}; color: {TEXT}; padding: 10px; border: 1px solid {BORDER_SOFT};
    font-family: {MONO}; font-size: 13px; white-space: pre-wrap; margin: 0 0 8px 0;
}}
.codeHead {{ text-align: right; margin: 6px 0 2px 0; font-size: 11px; }}
code {{ font-family: {MONO}; font-size: 13px; background: {SURFACE_2}; color: {TEXT}; }}
pre code {{ background: transparent; }}
table {{ border-collapse: collapse; margin: 4px 0 10px 0; }}
th, td {{ border: 1px solid {BORDER}; padding: 5px 9px; }}
th {{ background: {SURFACE}; font-weight: 600; }}
blockquote {{
    color: {TEXT_DIM}; border-left: 3px solid {ACCENT_DIM};
    padding-left: 10px; margin: 4px 0 8px 0;
}}
strong {{ color: {TEXT}; }}
"""


def set_role(widget, role: str, tone: str | None = None) -> None:
    """Give a widget a shared look from the stylesheet (role) and an optional state colour (tone)."""
    widget.setStyleSheet("")
    widget.setProperty("role", role)
    widget.setProperty("tone", tone or "")
    repolish(widget)


def repolish(widget) -> None:
    """Re-apply the stylesheet after changing a dynamic property."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class DataTable(QTableWidget):
    """A table that says what goes in it while it is empty, instead of a blank box."""

    empty_text = ""

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.empty_text and not self.rowCount():
            painter = QPainter(self.viewport())
            painter.setPen(QColor(TEXT_DIM))
            painter.drawText(self.viewport().rect().adjusted(24, 12, -24, -12),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text)
            painter.end()


def data_table(rows: int, columns: int, empty: str = "") -> QTableWidget:
    """A table without Qt's numeric row header: rows already carry their own identity."""
    table = DataTable(rows, columns)
    table.verticalHeader().setVisible(False)
    table.empty_text = empty
    return table


_FONTS_LOADED: list[str] | None = None


def load_bundled_fonts() -> list[str]:
    """Register the bundled Inter and JetBrains Mono so every OS renders the same letters."""
    global _FONTS_LOADED
    if _FONTS_LOADED is None:
        families: list[str] = []
        for path in sorted(_FONT_DIR.glob("*.[ot]tf")):
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id >= 0:
                families.extend(QFontDatabase.applicationFontFamilies(font_id))
        _FONTS_LOADED = sorted(set(families))
    return list(_FONTS_LOADED)


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(SURFACE_2))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(SURFACE))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(SURFACE_2))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT_DIM))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(SURFACE_2))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_FAINT))
    palette.setColor(QPalette.ColorRole.Link, QColor(ACCENT))
    app.setPalette(palette)
    load_bundled_fonts()
    font = QFont(UI_FONT)
    font.setPixelSize(FONT_MD)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    # A style sheet brings back the fonts of the desktop, so it goes first. GNOME and KDE set their own
    # font for some classes, and those win over the one of the application.
    app.setStyleSheet(STYLESHEET)
    app.setFont(font)
    for name in ("QLabel", "QAbstractButton", "QPushButton", "QToolButton", "QCheckBox", "QRadioButton", "QAbstractItemView",
                 "QListView", "QTreeView", "QHeaderView", "QMenu", "QMenuBar", "QMessageBox", "QStatusBar",
                 "QTabBar", "QTipLabel", "QDockWidgetTitle", "QMdiSubWindowTitleBar", "QTitleBar"):
        app.setFont(font, name)
