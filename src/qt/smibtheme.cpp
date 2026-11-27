// Copyright (c) 2026 The SMIB developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#include "smibtheme.h"

#include <QApplication>
#include <QColor>
#include <QImage>
#include <QPalette>
#include <QPixmap>
#include <QRegularExpression>
#include <QStyle>
#include <QStyleFactory>

#include <utility>

namespace
{
bool g_active = false;
QString g_origStyle;

// Website colours (website/style.css)
const char *BG = "#0F1E38";
const char *BG2 = "#142849";
const char *PANEL = "#18305A";
const char *NAVY = "#1F3A6B";
const char *NAVY2 = "#2C5395";
const char *GOLD = "#C9A227";
const char *GOLD_SOFT = "#E3C866";
const char *TEXT = "#E8ECF4";
const char *MUTED = "#A9B6CE";
const char *BAR = "#0A1528"; // toolbar / status bar, a shade darker than the page
const char *DISABLED = "#6F7E9C";

QPalette MakePalette()
{
    QPalette p;
    p.setColor(QPalette::Window, QColor(BG));
    p.setColor(QPalette::WindowText, QColor(TEXT));
    p.setColor(QPalette::Base, QColor(BG2));
    p.setColor(QPalette::AlternateBase, QColor(PANEL));
    p.setColor(QPalette::ToolTipBase, QColor(PANEL));
    p.setColor(QPalette::ToolTipText, QColor(TEXT));
    p.setColor(QPalette::Text, QColor(TEXT));
    p.setColor(QPalette::Button, QColor(NAVY));
    p.setColor(QPalette::ButtonText, QColor(TEXT));
    p.setColor(QPalette::BrightText, QColor("#FFFFFF"));
    p.setColor(QPalette::Highlight, QColor(GOLD));
    p.setColor(QPalette::HighlightedText, QColor("#1A1A1A"));
    p.setColor(QPalette::Link, QColor(GOLD_SOFT));
    p.setColor(QPalette::LinkVisited, QColor(GOLD));
    p.setColor(QPalette::Light, QColor(NAVY2));
    p.setColor(QPalette::Midlight, QColor(NAVY));
    p.setColor(QPalette::Mid, QColor(PANEL));
    p.setColor(QPalette::Dark, QColor(BAR));
    p.setColor(QPalette::Shadow, QColor("#050B16"));
#if QT_VERSION >= 0x050C00
    p.setColor(QPalette::PlaceholderText, QColor(DISABLED));
#endif
    for (QPalette::ColorRole r : {QPalette::WindowText, QPalette::Text, QPalette::ButtonText})
        p.setColor(QPalette::Disabled, r, QColor(DISABLED));
    p.setColor(QPalette::Disabled, QPalette::Base, QColor("#12223F"));
    return p;
}

QString MakeStyleSheet()
{
    QString s = R"(
QToolTip { background: PANEL; color: TEXT; border: 1px solid GOLD; padding: 4px; }

QMenuBar { background: BAR; color: TEXT; }
QMenuBar::item { background: transparent; padding: 4px 10px; }
QMenuBar::item:selected { background: NAVY; color: GOLD_SOFT; }
QMenu { background: BG2; color: TEXT; border: 1px solid NAVY2; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 22px; }
QMenu::item:selected { background: NAVY; color: GOLD_SOFT; }
QMenu::item:disabled { color: DISABLED; }
QMenu::separator { height: 1px; background: NAVY2; margin: 4px 8px; }

QToolBar { background: BAR; border: none; border-bottom: 2px solid GOLD; padding: 5px; spacing: 2px; }
QToolBar QToolButton { color: MUTED; background: transparent; border: 1px solid transparent; border-radius: 6px;
                       padding: 6px 8px; font-weight: 600; }
QToolBar QToolButton:hover { background: PANEL; color: TEXT; }
QToolBar QToolButton:checked { background: NAVY; color: GOLD_SOFT; border-color: GOLD; }

QStatusBar { background: BAR; color: MUTED; border-top: 1px solid NAVY; }

QPushButton { background: NAVY; color: TEXT; border: 1px solid NAVY2; border-radius: 6px; padding: 6px 14px; }
QPushButton:hover { background: NAVY2; border-color: GOLD; }
QPushButton:pressed { background: PANEL; }
QPushButton:disabled { background: BG2; color: DISABLED; border-color: NAVY; }
QPushButton:default { background: GOLD; color: #1A1A1A; border-color: GOLD; font-weight: 600; }
QPushButton:default:hover { background: GOLD_SOFT; }
QPushButton:default:disabled { background: NAVY; color: DISABLED; border-color: NAVY; }
QPushButton:flat { background: transparent; border: none; padding: 2px; }
QToolButton { color: TEXT; }

QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox {
    background: BG2; border: 1px solid NAVY2; border-radius: 5px; padding: 3px 6px;
    selection-background-color: GOLD; selection-color: #1A1A1A; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QDateTimeEdit:focus, QComboBox:focus { border-color: GOLD; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { color: DISABLED; background: #12223F; }
QLineEdit:read-only { background: BG; }
QComboBox QAbstractItemView { background: BG2; color: TEXT; border: 1px solid NAVY2;
    selection-background-color: NAVY; selection-color: GOLD_SOFT; }

QTableView, QTreeView, QListView, QTableWidget, QTreeWidget {
    background: BG2; alternate-background-color: PANEL; color: TEXT; gridline-color: NAVY;
    border: 1px solid NAVY; border-radius: 6px; selection-background-color: NAVY2; selection-color: #FFFFFF; }
QHeaderView { background: NAVY; }
QHeaderView::section { background: NAVY; color: GOLD_SOFT; border: none; border-right: 1px solid BG2;
    padding: 6px 8px; font-weight: 600; }
QTableCornerButton::section { background: NAVY; border: none; }

QTabWidget::pane { border: 1px solid NAVY; border-radius: 6px; top: -1px; }
QTabBar::tab { background: BG2; color: MUTED; padding: 7px 16px; border: 1px solid NAVY; border-bottom: none;
    border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 2px; }
QTabBar::tab:selected { background: NAVY; color: GOLD_SOFT; }
QTabBar::tab:hover { color: TEXT; }

QGroupBox { border: 1px solid NAVY2; border-radius: 8px; margin-top: 14px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: GOLD_SOFT; }

QProgressBar { background: BG2; border: 1px solid NAVY2; border-radius: 6px; text-align: center; color: #FFFFFF;
    font-weight: 600; }
QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 NAVY2, stop:1 GOLD); border-radius: 5px; }

QScrollBar:vertical { background: BG; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: NAVY2; min-height: 24px; border-radius: 4px; margin: 2px; }
QScrollBar:horizontal { background: BG; height: 12px; margin: 0; }
QScrollBar::handle:horizontal { background: NAVY2; min-width: 24px; border-radius: 4px; margin: 2px; }
QScrollBar::handle:hover { background: GOLD; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

QSplitter::handle { background: NAVY; }

QCheckBox::indicator, QRadioButton::indicator { width: 14px; height: 14px; border: 1px solid MUTED; background: BG2; }
QCheckBox::indicator { border-radius: 3px; }
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: GOLD; }
QCheckBox::indicator:checked, QRadioButton::indicator:checked { background: GOLD; border-color: GOLD_SOFT; }
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: NAVY2; background: BG; }
QCheckBox::indicator:checked:disabled, QRadioButton::indicator:checked:disabled { background: NAVY2; }

/* Overview page: website-style cards with a gold top edge */
QFrame#frame, QFrame#frame_2 { background: BG2; border: 1px solid NAVY; border-top: 3px solid GOLD; border-radius: 10px; }
QLabel#label_5, QLabel#label_4 { color: GOLD_SOFT; font-family: Georgia; font-size: 14pt; }
QLabel#labelBalance, QLabel#labelTotal { color: GOLD_SOFT; font-size: 14pt; font-weight: 700; }
QLabel#labelBalanceText, QLabel#labelPendingText, QLabel#labelImmatureText, QLabel#labelTotalText,
QLabel#labelWatchonly, QLabel#labelSpendable { color: MUTED; }
QPushButton#labelWalletStatus, QPushButton#labelTransactionsStatus { background: transparent; border: none; }
QListView#listTransactions { background: transparent; border: none; }
)";
    const std::pair<const char *, const char *> names[] = {{"GOLD_SOFT", GOLD_SOFT}, {"DISABLED", DISABLED},
        {"NAVY2", NAVY2}, {"PANEL", PANEL}, {"MUTED", MUTED}, {"NAVY", NAVY}, {"GOLD", GOLD}, {"TEXT", TEXT},
        {"BAR", BAR}, {"BG2", BG2}, {"BG", BG}};
    // Longer names first (GOLD_SOFT before GOLD, NAVY2 before NAVY, BG2 before BG), whole words only.
    for (const auto &n : names)
        s.replace(QRegularExpression(QString("\\b%1\\b").arg(n.first)), n.second);
    return s;
}
} // namespace

namespace SmibTheme
{
void Apply(QApplication &app, bool enable)
{
    if (enable == g_active)
        return;
    if (enable)
    {
        g_origStyle = app.style()->objectName();
        // Fusion draws with the palette on every platform (the native Windows style ignores it).
        app.setStyle(QStyleFactory::create("Fusion"));
        app.setPalette(MakePalette());
        app.setStyleSheet(MakeStyleSheet());
    }
    else
    {
        app.setStyleSheet(QString());
        QStyle *orig = QStyleFactory::create(g_origStyle);
        if (orig)
            app.setStyle(orig);
        app.setPalette(app.style()->standardPalette());
    }
    g_active = enable;
}

bool Active() { return g_active; }

QIcon GoldIcon(const QString &path)
{
    QImage img = QImage(path).convertToFormat(QImage::Format_ARGB32);
    const QColor gold(GOLD);
    for (int y = 0; y < img.height(); ++y)
        for (int x = 0; x < img.width(); ++x)
            img.setPixel(x, y, qRgba(gold.red(), gold.green(), gold.blue(), qAlpha(img.pixel(x, y))));
    const QPixmap pm = QPixmap::fromImage(img);
    QIcon icon;
    icon.addPixmap(pm, QIcon::Normal);
    icon.addPixmap(pm, QIcon::Disabled);
    return icon;
}
QString ErrorColor() { return g_active ? "#FF7B7B" : "#800000"; }
QString OkColor() { return g_active ? "#6FCF97" : "green"; }
QString AccentColor() { return g_active ? GOLD_SOFT : "#006060"; }
} // namespace SmibTheme
