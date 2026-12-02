#!/usr/bin/env bash
# =============================================================================
#  Install Messenger notifications (Pachca etc.) into Apache Superset 6.1.0
#
#  Applies unified patches to the Superset source tree and copies the new
#  notification module. Idempotent: re-running on a fully patched tree only
#  refreshes messenger.py; a PARTIALLY patched tree aborts (restore the tree
#  and re-run). Fails loudly when patches do not match (upstream drift).
#
#  Usage:
#     ./install.sh <path-to-superset-root>
# =============================================================================

set -euo pipefail

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'
info()  { echo -e "${CYAN}[i] $1${NC}"; }
ok()    { echo -e "${GREEN}[ok] $1${NC}"; }
warn()  { echo -e "${YELLOW}[!] $1${NC}"; }
error() { echo -e "${RED}[x] $1${NC}"; }

if [ "$#" -ne 1 ]; then
    error "Usage: $0 <path-to-superset-root>"
    exit 1
fi

SUPERSET_DIR="$(cd "$1" && pwd)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODELS_FILE="$SUPERSET_DIR/superset/reports/models.py"
FRONTEND_FILE="$SUPERSET_DIR/superset-frontend/src/features/alerts/AlertReportModal.tsx"

if [ ! -f "$MODELS_FILE" ] || [ ! -f "$FRONTEND_FILE" ]; then
    error "Superset 6.1.0 source tree not found at $SUPERSET_DIR"
    exit 1
fi

echo ""
echo -e "${GREEN}==============================================================${NC}"
echo -e "${GREEN}  Messenger notifications -> Apache Superset${NC}"
echo -e "${GREEN}==============================================================${NC}"
echo ""

FRONTEND_DIR="$SUPERSET_DIR/superset-frontend/src"
MISSING=()
grep -q 'MESSENGER = "Messenger"' \
    "$SUPERSET_DIR/superset/reports/models.py" || MISSING+=("01-models")
grep -q "MessengerNotification" \
    "$SUPERSET_DIR/superset/reports/notifications/__init__.py" || MISSING+=("02-notifications-init")
grep -q "Messenger channel is required" \
    "$SUPERSET_DIR/superset/reports/schemas.py" || MISSING+=("03-schemas")
grep -q "MESSENGER_CHANNELS" \
    "$SUPERSET_DIR/superset/views/base.py" || MISSING+=("04-views-base")
grep -q "MESSENGER_CHANNELS" \
    "$FRONTEND_DIR/views/types.ts" || MISSING+=("09-views-types")
grep -q "Messenger = 'Messenger'" \
    "$FRONTEND_DIR/features/alerts/types.ts" || MISSING+=("10-types")
grep -q "messenger_channel" \
    "$FRONTEND_DIR/features/alerts/components/NotificationMethod.tsx" \
    || MISSING+=("11-NotificationMethod")
grep -q "NotificationMethodOption.Messenger" \
    "$FRONTEND_DIR/features/alerts/components/RecipientIcon.tsx" \
    || MISSING+=("12-RecipientIcon")
grep -q "messengerChannels={conf" \
    "$FRONTEND_DIR/features/alerts/AlertReportModal.tsx" || MISSING+=("13-AlertReportModal")

if [ "${#MISSING[@]}" -eq 0 ]; then
    warn "All patches already applied - refreshing messenger.py only"
    cp "$SCRIPT_DIR/files/superset/reports/notifications/messenger.py" \
        "$SUPERSET_DIR/superset/reports/notifications/messenger.py"
    ok "Done"
    exit 0
fi

if [ "${#MISSING[@]}" -lt 9 ]; then
    error "Tree is PARTIALLY patched (missing: ${MISSING[*]})."
    error "Restore the pristine sources and re-run; partial resume is not supported."
    exit 1
fi

for patch_file in "$SCRIPT_DIR"/patches/*.patch; do
    info "Applying $(basename "$patch_file")"
    patch -d "$SUPERSET_DIR" -p1 --forward < "$patch_file"
done

info "Copying superset/reports/notifications/messenger.py"
cp "$SCRIPT_DIR/files/superset/reports/notifications/messenger.py" \
    "$SUPERSET_DIR/superset/reports/notifications/messenger.py"

for marker_file in "$SUPERSET_DIR/superset/views/base.py" \
    "$SUPERSET_DIR/superset/reports/schemas.py"; do
    if ! grep -q "MESSENGER" "$marker_file"; then
        error "Self-check failed: $marker_file was not patched"
        exit 1
    fi
done
