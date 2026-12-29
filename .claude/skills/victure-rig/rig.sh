#!/bin/sh
# build a throwaway home assistant that loads the victure integration, and
# start it beside a go2rtc, as a real install runs.
set -eu
RIG=${RIG:-/tmp/ha-victure}
SKILL=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$SKILL/../../.." && pwd)
BIN=$RIG/venv/bin
GO2RTC=1.9.14

mkdir -p "$RIG/config/custom_components"

[ -x "$BIN/hass" ] || {
  echo "building the home assistant environment in $RIG/venv"
  uv venv --quiet "$RIG/venv"
  uv pip install --quiet --python "$BIN/python" homeassistant
}

[ -x "$BIN/go2rtc" ] || {
  if [ -n "${GO2RTC_BIN:-}" ]; then
    cp "$GO2RTC_BIN" "$BIN/go2rtc"
  else
    case "$(uname -sm)" in
    "Darwin arm64") build=mac_arm64.zip ;;
    "Darwin x86_64") build=mac_amd64.zip ;;
    "Linux aarch64") build=linux_arm64 ;;
    *) build=linux_amd64 ;;
    esac
    url=https://github.com/AlexxIT/go2rtc/releases/download/v$GO2RTC/go2rtc_$build
    case "$build" in
    *.zip)
      curl -fsSL -o "$RIG/go2rtc.zip" "$url"
      unzip -qo "$RIG/go2rtc.zip" -d "$BIN" && rm "$RIG/go2rtc.zip"
      ;;
    *) curl -fsSL -o "$BIN/go2rtc" "$url" ;;
    esac
  fi
  chmod +x "$BIN/go2rtc"
}

ln -sfn "$REPO/custom_components/victure" "$RIG/config/custom_components/victure"
cp "$SKILL/go2rtc.yaml" "$RIG/go2rtc.yaml"
[ -f "$RIG/config/configuration.yaml" ] || cat >"$RIG/config/configuration.yaml" <<'YAML'
default_config:

http:
  server_host: 127.0.0.1

logger:
  default: warning
  logs:
    custom_components.victure: debug
    homeassistant.components.go2rtc: debug

go2rtc:
  url: http://127.0.0.1:1984
YAML

pkill -f "$BIN/" 2>/dev/null || true
"$BIN/go2rtc" -config "$RIG/go2rtc.yaml" >"$RIG/go2rtc.log" 2>&1 &
VICTURE_GLOBAL=http://127.0.0.1:8199 PATH="$BIN:/opt/homebrew/bin:$PATH" \
  "$BIN/hass" -c "$RIG/config" --log-file "$RIG/ha.log" >"$RIG/stdout.log" 2>&1 &

printf 'starting home assistant'
tries=0
until curl -fsS -o /dev/null http://127.0.0.1:8123/ 2>/dev/null; do
  tries=$((tries + 1))
  [ "$tries" -lt 150 ] || { echo " did not start: see $RIG"; exit 1; }
  printf .
  sleep 2
done
echo " up on http://127.0.0.1:8123"
