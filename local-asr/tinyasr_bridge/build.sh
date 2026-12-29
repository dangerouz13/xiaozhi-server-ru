#!/usr/bin/env bash
# Сборка tinyasr + C-обёртки для Python (ctypes) на Linux x86_64.
# Требуется rustup/cargo; скрипт заводит toolchain в $BASE/.cargo и $BASE/.rustup,
# если cargo ещё нет. Модели качает отдельно (см. README).
set -euo pipefail

BASE="${BASE:-/opt/xiaozhi/local-asr}"
TINYASR_COMMIT="${TINYASR_COMMIT:-c2e03f26442ab2e4b9e14c3919a85eede2f86d84}"
SRC="$BASE/tinyasr-src"
BRIDGE="$BASE/tinyasr_bridge"
OUT="$BASE/lib/libtinyasr_bridge.so"

export CARGO_HOME="${CARGO_HOME:-$BASE/.cargo}"
export RUSTUP_HOME="${RUSTUP_HOME:-$BASE/.rustup}"

if [ ! -x "$CARGO_HOME/bin/cargo" ]; then
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs |
    sh -s -- -y --profile minimal --default-toolchain stable
fi
export PATH="$CARGO_HOME/bin:$PATH"

if [ ! -d "$SRC/.git" ]; then
  git clone --filter=blob:none --no-checkout --depth 1 \
    https://github.com/dkaraush/tinyasr.git "$SRC"
  git -C "$SRC" sparse-checkout init --cone
  git -C "$SRC" sparse-checkout set src include
fi
git -C "$SRC" fetch --depth 1 origin "$TINYASR_COMMIT" || true
git -C "$SRC" checkout --detach "$TINYASR_COMMIT"

mkdir -p "$BASE/lib"
(cd "$BRIDGE" && cargo build --release)
cp "$BRIDGE/target/release/libtinyasr_bridge.so" "$OUT"
echo "OK: $OUT"
