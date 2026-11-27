// Copyright (c) 2026 The SMIB developers
// Distributed under the MIT software license, see the accompanying
// file COPYING or http://www.opensource.org/licenses/mit-license.php.

// SMIB genesis miner. NOT a regular test: it is disabled, so normal test runs skip it. Run it on purpose with
//   GENESIS_TEXT=... GENESIS_TIME=... src/test/test_nexa --run_test=smib_genesis_tool/mine_genesis
// or, much faster, through contrib/smib-genesis/mine-genesis.sh (one process per CPU core).
//
// It builds the genesis block with chainparams.cpp's own CreateGenesisBlock() and searches nonces with its
// own MineIt(), so the result is exactly what nexad will rebuild and check (hashGenesisBlock assert).
//
// Environment:
//   GENESIS_TEXT    genesis coinbase text (required)
//   GENESIS_TIME    unix time (required)
//   GENESIS_NET     mainnet (default) | testnet: picks the coinbase output script and consensus params
//   GENESIS_BITS    compact difficulty (default: the network's genesis bits, 0x1e010000 / 0x1e0fffff)
//   NONCE_START     first nonce to try, as an integer (default 0); the nonce is 4 bytes, little-endian
//   NONCE_COUNT     how many nonces to try (default 2^32 - NONCE_START)
// Output: a line "SMIB_GENESIS FOUND nonce=<hex> hash=<hex> ..." or "SMIB_GENESIS NOTFOUND ...".

#include "chainparams.h"
#include "consensus/merkle.h"
#include "primitives/block.h"
#include "script/script.h"
#include "test/test_nexa.h"
#include "utilstrencodings.h"

#include <boost/test/unit_test.hpp>

#include <cstdio>
#include <cstdlib>
#include <string>

// Defined in chainparams.cpp (not declared in a header).
CBlock CreateGenesisBlock(const char *genesisText,
    const CScript &genesisOutputScript,
    uint32_t nTime,
    const std::vector<unsigned char> &nonce,
    uint32_t nBits,
    const CAmount &genesisReward);
bool MineIt(CBlockHeader &blockHeader, unsigned long int tries, const Consensus::Params &cparams);

static std::string Env(const char *name, const std::string &def = "")
{
    const char *v = std::getenv(name);
    return v ? std::string(v) : def;
}

BOOST_FIXTURE_TEST_SUITE(smib_genesis_tool, BasicTestingSetup)

BOOST_AUTO_TEST_CASE(mine_genesis, *boost::unit_test::disabled())
{
    const std::string text = Env("GENESIS_TEXT");
    const std::string timeStr = Env("GENESIS_TIME");
    BOOST_REQUIRE_MESSAGE(!text.empty() && !timeStr.empty(), "set GENESIS_TEXT and GENESIS_TIME");
    const std::string net = Env("GENESIS_NET", "mainnet");
    BOOST_REQUIRE_MESSAGE(net == "mainnet" || net == "testnet", "GENESIS_NET must be mainnet or testnet");

    // Same choices as chainparams.cpp: mainnet pays the (unspendable, 0) genesis output to OP_FALSE, testnet to OP_1.
    const CChainParams &params = Params(net == "mainnet" ? CBaseChainParams::NEXA : CBaseChainParams::TESTNET);
    const CScript outScript = (net == "mainnet") ? (CScript() << OP_FALSE) : (CScript() << OP_1);
    const uint32_t defaultBits = (net == "mainnet") ? 503382016 : 0x1e0fffff;
    const uint32_t bits = (uint32_t)std::stoul(Env("GENESIS_BITS", std::to_string(defaultBits)), nullptr, 0);
    const uint32_t nTime = (uint32_t)std::stoul(timeStr);
    const uint64_t start = std::stoull(Env("NONCE_START", "0"));
    const uint64_t count = std::stoull(Env("NONCE_COUNT", std::to_string((1ULL << 32) - start)));
    BOOST_REQUIRE(start < (1ULL << 32) && count > 0);

    std::vector<unsigned char> nonce(4);
    for (int i = 0; i < 4; i++)
        nonce[i] = (start >> (8 * i)) & 0xff;
    CBlock genesis = CreateGenesisBlock(text.c_str(), outScript, nTime, nonce, bits, 0);

    const bool found = MineIt(genesis, (unsigned long int)count, params.GetConsensus());
    if (found)
        std::printf("SMIB_GENESIS FOUND nonce=%s hash=%s net=%s time=%u bits=0x%08x text=\"%s\"\n",
            HexStr(genesis.nonce).c_str(), genesis.GetHash().GetHex().c_str(), net.c_str(), nTime, bits, text.c_str());
    else
        std::printf("SMIB_GENESIS NOTFOUND start=%llu count=%llu\n", (unsigned long long)start,
            (unsigned long long)count);
    std::fflush(stdout);
}

BOOST_AUTO_TEST_SUITE_END()
