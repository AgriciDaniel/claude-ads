#!/usr/bin/env bash
set -euo pipefail
# Paid Ads (Claude Ads) Uninstaller Wrapper.
# Removes only paths recorded in .paid-ads-<target>.manifest.json or legacy manifests.

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

validate_install_path() {
    local p="$1"
    [ -z "$p" ] && return 1
    case "$p" in -*|*[\;\&\|\$\(\)\<\>\`\\]*|..|../*|*/..|*/../*|//*|\\\\*|*$'\n'*|*$'\r'*|*$'\t'*) return 1 ;; esac
}
expand_home_path() { case "$1" in \~) printf '%s' "$HOME" ;; \~/*) printf '%s' "${HOME}/${1#\~/}" ;; *) printf '%s' "$1" ;; esac; }
path_uses_unsupported_tilde() { case "$1" in \~|\~/*) return 1 ;; \~*) return 0 ;; *) return 1 ;; esac; }

default_skill_base() {
    case "$1" in
        claude) printf '%s' "${HOME}/.claude/skills" ;;
        codex) printf '%s' "${HOME}/.codex/skills" ;;
        cursor) printf '%s' "${HOME}/.cursor/skills" ;;
        windsurf) printf '%s' "${HOME}/.windsurf/skills" ;;
        gemini) printf '%s' "${HOME}/.gemini/skills" ;;
        goose) printf '%s' "${HOME}/.config/goose/skills" ;;
        agents) printf '%s' "${HOME}/.agents/skills" ;;
    esac
}

find_python() {
    local c r
    local -a candidates=()
    if [ -n "${CLAUDE_ADS_PYTHON:-}" ]; then
        candidates+=("$CLAUDE_ADS_PYTHON")
    else
        candidates+=(python3.13 python3.12 python3.11 python3)
    fi
    for c in "${candidates[@]}"; do
        [ -n "$c" ] || continue
        r=$(command -v "$c" 2>/dev/null) || continue
        "$r" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null && { printf '%s' "$r"; return 0; }
    done
    return 1
}

main() {
    local TARGET="claude" SKILL_DIR_OVERRIDE="" AGENT_DIR_OVERRIDE="" DRY_RUN=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --target=*) TARGET="${1#*=}" ;;
            --target) shift; [ $# -eq 0 ] && { echo "Error: --target requires a value" >&2; exit 1; }; TARGET="$1" ;;
            --skill-dir=*) SKILL_DIR_OVERRIDE="${1#*=}" ;;
            --skill-dir) shift; [ $# -eq 0 ] && { echo "Error: --skill-dir requires a value" >&2; exit 1; }; SKILL_DIR_OVERRIDE="$1" ;;
            --agent-dir=*) AGENT_DIR_OVERRIDE="${1#*=}" ;;
            --agent-dir) shift; [ $# -eq 0 ] && { echo "Error: --agent-dir requires a value" >&2; exit 1; }; AGENT_DIR_OVERRIDE="$1" ;;
            --dry-run) DRY_RUN=1 ;;
            --help|-h) echo "Usage: bash uninstall.sh [--target=<host>] [--skill-dir=<path>] [--agent-dir=<path>] [--dry-run]"; exit 0 ;;
            *) echo "Error: Unknown argument: $1" >&2; exit 1 ;;
        esac
        shift
    done

    case "$TARGET" in claude|codex|cursor|windsurf|gemini|goose|agents) ;; *) echo "Error: Unknown target: $TARGET" >&2; exit 1 ;; esac
    if path_uses_unsupported_tilde "$SKILL_DIR_OVERRIDE" || path_uses_unsupported_tilde "$AGENT_DIR_OVERRIDE"; then
        echo "Error: Unsupported ~user path. Use an absolute path or a path starting with ~/" >&2; exit 1
    fi
    SKILL_DIR_OVERRIDE=$(expand_home_path "$SKILL_DIR_OVERRIDE")
    AGENT_DIR_OVERRIDE=$(expand_home_path "$AGENT_DIR_OVERRIDE")
    [ -z "$SKILL_DIR_OVERRIDE" ] || validate_install_path "$SKILL_DIR_OVERRIDE" || { echo "Error: Invalid --skill-dir" >&2; exit 1; }
    [ -z "$AGENT_DIR_OVERRIDE" ] || validate_install_path "$AGENT_DIR_OVERRIDE" || { echo "Error: Invalid --agent-dir" >&2; exit 1; }

    local SKILL_BASE="${SKILL_DIR_OVERRIDE:-$(default_skill_base "$TARGET")}"
    local MANAGE_SCRIPT="${SCRIPT_DIR}/plugins/paid-ads/scripts/manage_install.py"
    [ -f "$MANAGE_SCRIPT" ] || MANAGE_SCRIPT="${SKILL_BASE}/ads/scripts/manage_install.py"

    local PYTHON_BIN=""
    if ! PYTHON_BIN=$(find_python); then
        echo "Error: Python 3.9+ is required to run manage_install.py for safe manifest-verified uninstall." >&2
        exit 1
    fi
    if [ ! -f "$MANAGE_SCRIPT" ]; then
        echo "Error: manage_install.py not found; Python 3.9+ and manage_install.py are required for safe manifest-verified uninstall." >&2
        exit 1
    fi

    local -a py_args=("--uninstall" "--target=${TARGET}")
    [ -n "$SKILL_DIR_OVERRIDE" ] && py_args+=("--skill-dir=${SKILL_DIR_OVERRIDE}")
    [ -n "$AGENT_DIR_OVERRIDE" ] && py_args+=("--agent-dir=${AGENT_DIR_OVERRIDE}")
    [ "$DRY_RUN" = "1" ] && py_args+=("--dry-run")
    "$PYTHON_BIN" "$MANAGE_SCRIPT" "${py_args[@]}"
    return $?
}

main "$@"
