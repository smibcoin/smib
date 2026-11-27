// Copyright (c) 2026 The SMIB developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#ifndef SMIB_QT_SMIBTHEME_H
#define SMIB_QT_SMIBTHEME_H

#include <QIcon>
#include <QString>

class QApplication;

/** The SMIB look: the website's navy and gold (website/style.css), on every platform.
 *  On by default; -smibtheme=0 keeps the operating system's own look. */
namespace SmibTheme
{
/** Turn the theme on or off. Call before any window is created (off restores the platform style). */
void Apply(QApplication &app, bool enable);
/** Whether the theme is on (for the few places that pick their own text colours). */
bool Active();
/** The image at `path` tinted gold (also for the disabled state, so a disabled button doesn't grey it). */
QIcon GoldIcon(const QString &path);

/** Text colours that stay readable on the navy background when the theme is on, and are the
 *  original colours when it is off. */
QString ErrorColor(); // was #800000
QString OkColor(); // was green
QString AccentColor(); // was #006060 (console)
} // namespace SmibTheme

#endif // SMIB_QT_SMIBTHEME_H
