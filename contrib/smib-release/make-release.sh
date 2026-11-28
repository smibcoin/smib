#!/bin/bash
# Package a SMIB release from the existing builds: Linux tarball, Windows installer + zip, SHA256SUMS, release notes.
#
#   contrib/smib-release/make-release.sh [--version smib-v1.0.0] [--out ~/smib-releases] [--sign]
#   contrib/smib-release/make-release.sh --linux-bin DIR --win-dir DIR [--version ...] [--out ...]   (GitHub CI)
#
# Uses the Linux build in this tree (src/, configured with the GUI) and the Windows build in ~/smib-win
# (after `make deploy`). It refuses if the git tree has uncommitted changes, or if either build was made from a
# commit whose compiled code (src/, configure.ac, Makefile.am, depends/, share/, build-aux/) differs from HEAD:
# the release must contain exactly the code it claims. Scripts in contrib/ may be newer (they are not compiled).
# With --linux-bin / --win-dir (both), it packages programs that CI built from this same commit instead:
# --linux-bin holds smibd smib-cli smib-tx smib-miner smib-qt, --win-dir the installer and the .exe files.
#
# Output: <out>/<version>/
#   smib-<version>-x86_64-linux-gnu.tar.gz   smibd smib-cli smib-tx smib-miner smib-qt (stripped) + README, COPYING, docs
#   smib-<version>-win64-setup.exe           the Windows installer
#   smib-<version>-win64.zip                 the same programs without an installer
#   SHA256SUMS                               checksums of the files above (+ SHA256SUMS.asc with --sign, needs gpg)
#   RELEASE-NOTES.md                         version, commit, genesis (doc/smib/genesis.md), checksums, how to verify
# Nothing is uploaded or pushed.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
ROOT=$(pwd)
WIN=${SMIB_WIN_TREE:-$HOME/smib-win}
OUT_BASE="$HOME/smib-releases"; VERSION=""; SIGN=0; LBIN=""; WDIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --linux-bin) LBIN="$2"; shift 2 ;;
    --win-dir) WDIR="$2"; shift 2 ;;
    --out) OUT_BASE="$2"; shift 2 ;;
    --sign) SIGN=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
done
die() { echo "RELEASE STOPPED: $*"; exit 1; }
OUT_BASE=$(realpath -m "$OUT_BASE")   # absolute: later steps cd elsewhere
COMPILED="src configure.ac Makefile.am depends share build-aux"

[ -z "$(git status --porcelain --untracked-files=no)" ] || die "uncommitted changes in $ROOT"
HEAD=$(git rev-parse HEAD)
VERSION=${VERSION:-$(git describe --tags --exact-match 2>/dev/null || echo "smib-$(git rev-parse --short=9 HEAD)")}
[[ "$VERSION" =~ ^[A-Za-z0-9._-]+$ ]] || die "version '$VERSION' has odd characters"

# --- which commit was each build made from? (the programs print it: "v2.2.0.1-<hash>")
build_commit() {  # $1 = program; prints the full commit hash it reports
  # The version is "v2.2.0.1-<hash>" for an untagged commit, or the tag name (e.g. "smib-v1.0.0") for a tagged one.
  local v h
  v=$("$@" -version 2>/dev/null | head -1 | awk '{print $NF}')
  if [ -n "$v" ] && git rev-parse --verify -q "refs/tags/$v^{commit}" >/dev/null; then
    git rev-parse "refs/tags/$v^{commit}"
    return
  fi
  h=$(echo "$v" | grep -oE '\-[0-9a-f]{7,40}' | head -1 | tr -d -)
  [ -n "$h" ] && git rev-parse --verify -q "$h^{commit}"
}
check_build() {  # $1 = label, rest = command
  local label=$1; shift
  if "$@" -version 2>/dev/null | head -1 | grep -q -- '-dirty'; then
    die "$label was built from uncommitted changes ('-dirty'), so its version doesn't say what it contains: run make again"
  fi
  local c; c=$(build_commit "$@") || die "$label: can't tell which commit it was built from ($*)"
  if ! git diff --quiet "$c" HEAD -- $COMPILED; then
    die "$label was built from $(git rev-parse --short "$c"), and compiled code changed since then:
$(git diff --stat "$c" HEAD -- $COMPILED | tail -3)
Rebuild it (make; for Windows: cd $WIN && git checkout --detach $HEAD && make && make deploy)."
  fi
  echo "$label: built from $(git rev-parse --short "$c"), compiled code identical to HEAD $(git rev-parse --short HEAD)"
}
if [ -n "$LBIN$WDIR" ]; then
  # CI mode: both builds were made by GitHub Actions from this very commit (same workflow run).
  [ -n "$LBIN" ] && [ -n "$WDIR" ] || die "--linux-bin and --win-dir go together"
  for p in smibd smib-cli smib-tx smib-miner smib-qt; do [ -f "$LBIN/$p" ] || die "$LBIN/$p missing"; chmod +x "$LBIN/$p"; done
  "$LBIN/smibd" -version | head -1 | grep -q -- '-dirty' && die "the CI Linux build says '-dirty'"
  SETUP=$(ls "$WDIR"/smib-*-win64-setup.exe 2>/dev/null | head -1)
  [ -n "$SETUP" ] || die "no smib-*-win64-setup.exe in $WDIR"
  for p in smibd smib-cli smib-qt smib-tx smib-miner; do [ -f "$WDIR/$p.exe" ] || die "$WDIR/$p.exe missing"; done
  echo "CI builds: Linux $("$LBIN/smibd" -version | head -1 | awk '{print $NF}'), Windows $(basename "$SETUP")"
else
for p in smibd smib-cli smib-tx smib-miner qt/smib-qt; do [ -x "src/$p" ] || die "src/$p missing: run make (with the GUI)"; done
check_build "Linux build" src/smibd
SETUP=$(ls -t "$WIN"/smib-*-win64-setup.exe 2>/dev/null | head -1)
[ -n "$SETUP" ] && [ -d "$WIN/release" ] || die "no Windows build in $WIN (make && make deploy)"
WIN_COMMIT=$(git -C "$WIN" rev-parse HEAD) || die "$WIN is not a git tree"
[ -z "$(git -C "$WIN" status --porcelain --untracked-files=no)" ] || die "the Windows tree $WIN has uncommitted changes"
git diff --quiet "$WIN_COMMIT" HEAD -- $COMPILED \
  || die "Windows tree is at $(git rev-parse --short "$WIN_COMMIT") and compiled code changed since: rebuild it"
[ "$SETUP" -nt "$WIN/src/smibd.exe" ] || die "the Windows installer is older than smibd.exe: run make deploy in $WIN"
echo "Windows build: tree at $(git rev-parse --short "$WIN_COMMIT"), compiled code identical to HEAD"
fi

case "$VERSION" in smib-*) NAME="$VERSION" ;; *) NAME="smib-$VERSION" ;; esac  # no "smib-smib-v1.0.0"
OUT="$OUT_BASE/$VERSION"
[ -e "$OUT" ] && die "$OUT already exists (remove it or choose another --version)"
mkdir -p "$OUT"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT

# --- Linux tarball
L="$STAGE/$NAME"
mkdir -p "$L/bin" "$L/share/doc/smib"
if [ -n "$LBIN" ]; then
  for p in smibd smib-cli smib-tx smib-miner smib-qt; do strip -o "$L/bin/$p" "$LBIN/$p"; done
else
  for p in smibd smib-cli smib-tx smib-miner; do strip -o "$L/bin/$p" "src/$p"; done
  strip -o "$L/bin/smib-qt" src/qt/smib-qt
fi
cp README.md COPYING "$L/"
cp doc/smib/*.md "$L/share/doc/smib/"
tar -C "$STAGE" --owner=0 --group=0 --sort=name -czf "$OUT/$NAME-x86_64-linux-gnu.tar.gz" "$NAME"

# --- Windows installer + zip
cp "$SETUP" "$OUT/$NAME-win64-setup.exe"
W="$STAGE/$NAME-win64"
mkdir -p "$W/doc"
if [ -n "$WDIR" ]; then
  # CI already stripped these (the windows job)
  for p in smibd smib-cli smib-qt smib-tx smib-miner; do cp "$WDIR/$p.exe" "$W/"; done
else
  cp "$WIN"/release/*.exe "$W/"
  x86_64-w64-mingw32-strip -o "$W/smib-tx.exe" "$WIN/src/smib-tx.exe"
  x86_64-w64-mingw32-strip -o "$W/smib-miner.exe" "$WIN/src/smib-miner.exe"
fi
cp doc/README_windows.txt "$W/readme.txt"; cp COPYING "$W/COPYING.txt"; cp doc/smib/*.md "$W/doc/"
( cd "$STAGE" && python3 - "$NAME-win64" "$OUT/$NAME-win64.zip" <<'EOF'
import os, sys, zipfile
src, dst = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
    for base, _, files in sorted(os.walk(src)):
        for f in sorted(files):
            z.write(os.path.join(base, f))
EOF
) || die "zip failed"

# --- checksums, signature
( cd "$OUT" && sha256sum smib-* > SHA256SUMS )
if [ "$SIGN" = 1 ]; then
  command -v gpg >/dev/null || die "--sign needs gpg"
  ( cd "$OUT" && gpg --armor --detach-sign --output SHA256SUMS.asc SHA256SUMS ) || die "signing failed"
fi

# --- release notes
GENESIS="(not launched yet: no mainnet genesis record in doc/smib/genesis.md)"
[ -f doc/smib/genesis.md ] && GENESIS=$(sed -n '/^| /p' doc/smib/genesis.md)
{
  echo "# SMIB $VERSION"
  echo
  echo "Built from commit \`$HEAD\` (SMIB = Nexa 2.2.0.1 with original NexaPow; see doc/smib/release-notes.md)."
  echo
  echo "## Mainnet genesis"
  echo
  echo "$GENESIS"
  echo
  echo "## Downloads and SHA-256 checksums"
  echo
  echo '```'
  cat "$OUT/SHA256SUMS"
  echo '```'
  echo
  echo "## Check your download"
  echo
  echo "- Windows (PowerShell): \`Get-FileHash .\\$NAME-win64-setup.exe -Algorithm SHA256\` must print the value above."
  echo "- Linux: put SHA256SUMS next to the files and run \`sha256sum --ignore-missing -c SHA256SUMS\`."
  [ "$SIGN" = 1 ] && echo "- Signature: \`gpg --verify SHA256SUMS.asc SHA256SUMS\` (signing key published on smibcoin.com)."
  echo "- After installing, \`smibd -version\` (or Help > About in the wallet) shows the commit."
  echo
  echo "The Windows programs are not code-signed yet, so Windows SmartScreen will warn about an unknown publisher."
} > "$OUT/RELEASE-NOTES.md"

echo
echo "Release $VERSION in $OUT:"
ls -la "$OUT" | tail -n +2 | awk '{printf "  %10s  %s\n", $5, $9}'
echo
cat "$OUT/SHA256SUMS"
echo
echo "Nothing was uploaded. Next: publish these files (e.g. GitHub Releases or the website) with RELEASE-NOTES.md."
