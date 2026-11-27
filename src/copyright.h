// Copyright (c) 2024-2025 The Bitcoin Unlimited developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

#ifndef NEXA_COPYRIGHT_H
#define NEXA_COPYRIGHT_H

#include "utilstrencodings.h"
#include "utiltranslate.h"

std::string LicenseInfo()
{
    // SMIB: where to find the project and report problems (shown in -help/-version and the wallet's About box)
    return FormatParagraph("SMIB: https://smibcoin.com") + "\n" +
           FormatParagraph("Bug reports: bugs@smibcoin.com   Security problems (please report privately): "
                           "security@smibcoin.com") +
           "\n\n" +
           FormatParagraph(strprintf(_("Copyright (C) 2015-%i The Bitcoin Unlimited Developers"), COPYRIGHT_YEAR)) +
           "\n\n" +
           FormatParagraph(strprintf(_("Portions Copyright (C) 2009-%i The Bitcoin Core Developers"), COPYRIGHT_YEAR)) +
           "\n\n" +
           FormatParagraph(strprintf(_("Portions Copyright (C) 2014-%i The Bitcoin XT Developers"), COPYRIGHT_YEAR)) +
           "\n\n" + "\n" + FormatParagraph(_("This is experimental software.")) + "\n" + "\n" +
           FormatParagraph(_("Distributed under the MIT software license, see the accompanying file COPYING or "
                             "<http://www.opensource.org/licenses/mit-license.php>.")) +
           "\n";
}

#endif
