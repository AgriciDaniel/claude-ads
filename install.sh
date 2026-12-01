#!/usr/bin/env bash
set -euo pipefail
# Paid Ads (Claude Ads) Installer Wrapper (pre-trust git/Python bootstrap).
# Prefer `/plugin install paid-ads --marketplace agricidaniel/claude-ads` or a
# tagged release archive verified with SHA256SUMS (checksummed, not signed).
# --source=git clones default branch HEAD (unpinned, not a verified release).
# --source=git --ref=<ref> checks out a validated ref detached via --end-of-options;
# a git ref is not a checksum-verified release and is not signed.

REPO_URL="https://github.com/AgriciDaniel/claude-ads"
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
TEMP_DIR=""
cleanup() { [ -n "$TEMP_DIR" ] && rm -rf -- "$TEMP_DIR"; return 0; }
trap cleanup EXIT

print_help() {
    cat <<'EOF'
Paid Ads (Claude Ads) Installer
Usage: bash install.sh [--target=<host>] [--skill-dir=<path>] [--agent-dir=<path>]
                       [--source=<auto|local|git>] [--ref=<tag|branch|commit>]
                       [--repo-dir=<path>] [--no-deps] [--deps-only] [--dry-run]
Targets: claude (default), codex, cursor, windsurf, gemini, goose, agents
Examples:
  bash install.sh --source=local
  bash install.sh --deps-only
  bash install.sh --source=git --ref=v3.0.0
EOF
}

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
default_agent_dir() {
    case "$1" in
        claude) printf '%s' "${HOME}/.claude/agents" ;;
        codex) printf '%s' "${HOME}/.codex/agents" ;;
        cursor) printf '%s' "${HOME}/.cursor/agents" ;;
        windsurf) printf '%s' "${HOME}/.windsurf/agents" ;;
        gemini) printf '%s' "${HOME}/.gemini/agents" ;;
        goose) printf '%s' "${HOME}/.config/goose/agents" ;;
        agents) printf '%s' "${HOME}/.agents/agents" ;;
    esac
}
validate_git_ref() {
    local r="$1" LC_ALL=C
    [ -n "$r" ] && [ "${#r}" -le 100 ] || return 1
    case "$r" in *[!A-Za-z0-9._/-]*|-*|.*|/*|*..*|*//*|*/) return 1 ;; esac
}
resolve_git_ref() {
    local repo="$1" ref="$2" c sha
    for c in "${ref}^{commit}" "refs/remotes/origin/${ref}^{commit}"; do
        sha=$(git -C "$repo" rev-parse --verify --quiet --end-of-options "$c" 2>/dev/null) || continue
        case "$sha" in ""|*[!0-9a-f]*) continue ;; esac
        case "${#sha}" in 40|64) printf '%s' "$sha"; return 0 ;; esac
    done
    return 1
}

probe_python() {
    "$1" -c 'import platform,sys
import glob
s=platform.system().lower(); m=platform.machine().lower(); ln,lv=platform.libc_ver(); mv=platform.mac_ver()[0]
if s=="linux" and not ln and ("musl" in (getattr(sys.implementation,"_multiarch","") or "") or glob.glob("/lib/ld-musl-*")): ln="musl"
def p(v):
    try: return tuple(int(x) for x in v.split(".")[:2])
    except ValueError: return (0,0)
ok=(s=="linux" and ln=="glibc" and p(lv)>=(2,28)) or (s=="darwin" and p(mv)>=(11,0))
st=("supported" if sys.version_info.releaselevel=="final" else "prerelease") if ok else "unsupported"
print("|".join((sys.implementation.name,f"{sys.version_info.major}.{sys.version_info.minor}",s,m,ln or "none",lv or mv or "none",st)))' 2>/dev/null || return 1
}

# Distro-accurate install guidance. CLAUDE_ADS_OS_RELEASE only changes this text
# (tests point it at a fixture); it never affects what gets installed.
python_install_hint() {
    local os_id="" os_ver="" key value hint
    if [ "$(uname -s 2>/dev/null)" = "Darwin" ]; then
        hint="On macOS: brew install python@3.12, or use the python.org installer."
    else
        if [ -r "${CLAUDE_ADS_OS_RELEASE:-/etc/os-release}" ]; then
            while IFS='=' read -r key value; do
                value=${value#\"}; value=${value%\"}
                case "$key" in ID) os_id="$value" ;; VERSION_ID) os_ver="$value" ;; esac
            done < "${CLAUDE_ADS_OS_RELEASE:-/etc/os-release}"
        fi
        case "${os_id}:${os_ver}" in
            ubuntu:2[0-3].*|ubuntu:1*)
                hint="Ubuntu ${os_ver} has no final CPython 3.11 to 3.13 in its own archive (its python3.11 is a 3.11.0 release candidate). Run uv python install 3.12, or add the deadsnakes PPA and run sudo apt install python3.12 python3.12-venv." ;;
            ubuntu:*)
                hint="On Ubuntu ${os_ver}: sudo apt install python3.12 python3.12-venv (use python3.13 where your release ships it)." ;;
            debian:12)
                hint="On Debian 12: sudo apt install python3 python3-venv (Debian 12 ships CPython 3.11, which is supported)." ;;
            debian:1[3-9])
                hint="On Debian ${os_ver}: sudo apt install python3 python3-venv." ;;
            fedora:*|rhel:*|centos:*|rocky:*|almalinux:*)
                hint="On ${os_id}: sudo dnf install python3.12 (or python3.13)." ;;
            arch:*)
                hint="On Arch: uv python install 3.12 (the system python is usually newer than 3.13)." ;;
            *)
                hint="Use your package manager, uv python install 3.12, or the python.org installer." ;;
        esac
    fi
    printf '%s' "Install CPython 3.11, 3.12, or 3.13. ${hint} Then re-run, or set CLAUDE_ADS_PYTHON=/path/to/python3.12. To install the skills without the managed Python runtime, re-run with --no-deps."
}

discovery_error() {
    # $1 = probe info of the most relevant interpreter, $2 = its path.
    local info="$1" path="$2" ver sys_name machine libc libc_ver
    IFS="|" read -r _ ver sys_name machine libc libc_ver _ <<< "$info" || true
    case "$info" in
        "")
            echo "Error: No working Python 3 interpreter was found, and managed dependencies need CPython 3.11, 3.12, or 3.13. On macOS, /usr/bin/python3 is only a stub until the Xcode Command Line Tools are installed. $(python_install_hint)" >&2 ;;
        *\|prerelease)
            echo "Error: Python ${ver} at ${path} is a pre-release build, and managed dependencies need a final CPython 3.11, 3.12, or 3.13 release. $(python_install_hint)" >&2 ;;
        *\|linux\|*\|musl\|*)
            echo "Error: This Linux uses musl libc (for example Alpine); managed dependencies require glibc >=2.28, so musl Linux is unsupported. Re-run with --no-deps to install the skills without the managed Python runtime." >&2 ;;
        *\|darwin\|x86_64\|*|*\|darwin\|i386\|*)
            echo "Error: Managed Python dependencies are not published for Intel (x86_64) Macs; only Apple silicon (arm64) is supported. Re-run with --no-deps to install the skills without the managed Python runtime." >&2 ;;
        cpython\|3.1[123]\|linux\|*\|glibc\|*\|unsupported)
            echo "Error: Managed dependencies require glibc >=2.28 (found ${libc} ${libc_ver} on ${sys_name}/${machine} via ${path}). Re-run with --no-deps, or use a newer Linux distribution." >&2 ;;
        cpython\|3.1[123]\|darwin\|*\|unsupported)
            echo "Error: Managed dependencies require macOS 11 or newer. Re-run with --no-deps." >&2 ;;
        cpython\|3.1[123]\|*)
            echo "Error: No verified dependency lock target for ${info}. Re-run with --no-deps; moving-range fallback is disabled." >&2 ;;
        *)
            echo "Error: Found Python ${ver} at ${path}, but managed dependencies need CPython 3.11, 3.12, or 3.13 (no verified dependency lock target for ${info}). $(python_install_hint)" >&2 ;;
    esac
}

discover_python() {
    local need_managed="$1" cand resolved info first_info="" first_path="" best_info="" best_path="" fallback_py="" uv_py
    local -a candidates=()
    if [ -n "${CLAUDE_ADS_PYTHON:-}" ]; then
        candidates+=("$CLAUDE_ADS_PYTHON")
    else
        candidates+=(python3.13 python3.12 python3.11)
        if command -v uv >/dev/null 2>&1; then
            for v in 3.13 3.12 3.11; do
                if uv_py=$(uv python find --system --no-project "$v" 2>/dev/null) && [ -n "$uv_py" ]; then
                    candidates+=("$uv_py")
                fi
            done
        fi
        candidates+=(python3)
    fi
    for cand in "${candidates[@]}"; do
        resolved=$(command -v "$cand" 2>/dev/null) || continue
        # Probing the macOS /usr/bin/python3 stub without the Command Line Tools
        # opens a GUI install prompt, so skip it unless the tools are present.
        if [ "$resolved" = "/usr/bin/python3" ] && [ "$(uname -s 2>/dev/null)" = "Darwin" ] && ! xcode-select -p >/dev/null 2>&1; then
            continue
        fi
        info=$(probe_python "$resolved") || continue
        [ -n "$first_info" ] || { first_info="$info"; first_path="$resolved"; }
        case "$info" in cpython\|3.1[123]\|*) [ -n "$best_info" ] || { best_info="$info"; best_path="$resolved"; } ;; esac
        case "$info" in
            *\|windows\|*)
                [ "$need_managed" = "1" ] && { echo "Error: install.sh does not manage Windows Python dependencies. Use install.ps1 -Source local." >&2; return 2; } ;;
            cpython\|3.1[123]\|linux\|x86_64\|glibc\|*\|supported|cpython\|3.1[123]\|linux\|aarch64\|glibc\|*\|supported|\
            cpython\|3.1[123]\|linux\|arm64\|glibc\|*\|supported|cpython\|3.1[123]\|darwin\|arm64\|*\|*\|supported)
                SELECTED_PYTHON="$resolved"; return 0 ;;
        esac
        if [ -z "$fallback_py" ]; then
            case "$info" in *\|3.9\|*|*\|3.1[0-9]\|*) fallback_py="$resolved" ;; esac
        fi
    done
    [ "$need_managed" = "0" ] && { SELECTED_PYTHON="$fallback_py"; return 0; }
    if [ -n "$best_info" ]; then
        discovery_error "$best_info" "$best_path"
    else
        discovery_error "$first_info" "$first_path"
    fi
    return 1
}

assert_no_symlink_under_root() {
    local root="$1" target="$2" cur="$2"
    while [ "$cur" != "$root" ] && [ "$cur" != "/" ] && [ "$cur" != "." ]; do
        if [ -L "$cur" ]; then
            echo "Error: Refusing symlinked install path in --no-deps fallback: ${cur}" >&2
            return 1
        fi
        if [ "$cur" != "$target" ] && [ -e "$cur" ] && [ ! -d "$cur" ]; then
            echo "Error: Install path parent is not a directory in --no-deps fallback: ${cur}" >&2
            return 1
        fi
        cur=$(dirname -- "$cur")
    done
    if [ -L "$root" ]; then
        echo "Error: Refusing symlinked install root in --no-deps fallback: ${root}" >&2
        return 1
    fi
    if [ -e "$root" ] && [ ! -d "$root" ]; then
        echo "Error: Install root is not a directory in --no-deps fallback: ${root}" >&2
        return 1
    fi
    return 0
}

main() {
    local TARGET="claude" SKILL_DIR_OVERRIDE="" AGENT_DIR_OVERRIDE="" SOURCE_MODE="auto"
    local REPO_DIR="" GIT_REF="" GIT_REF_SET=0 PINNED_SHA="" NO_DEPS=0 DEPS_ONLY=0 DRY_RUN=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --target=*) TARGET="${1#*=}" ;;
            --target) shift; [ $# -eq 0 ] && { echo "Error: --target requires a value" >&2; exit 1; }; TARGET="$1" ;;
            --skill-dir=*) SKILL_DIR_OVERRIDE="${1#*=}" ;;
            --skill-dir) shift; [ $# -eq 0 ] && { echo "Error: --skill-dir requires a value" >&2; exit 1; }; SKILL_DIR_OVERRIDE="$1" ;;
            --agent-dir=*) AGENT_DIR_OVERRIDE="${1#*=}" ;;
            --agent-dir) shift; [ $# -eq 0 ] && { echo "Error: --agent-dir requires a value" >&2; exit 1; }; AGENT_DIR_OVERRIDE="$1" ;;
            --source=*) SOURCE_MODE="${1#*=}" ;;
            --source) shift; [ $# -eq 0 ] && { echo "Error: --source requires a value" >&2; exit 1; }; SOURCE_MODE="$1" ;;
            --ref=*) GIT_REF="${1#*=}"; GIT_REF_SET=1 ;;
            --ref) shift; [ $# -eq 0 ] && { echo "Error: --ref requires a value" >&2; exit 1; }; GIT_REF="$1"; GIT_REF_SET=1 ;;
            --repo-dir=*) REPO_DIR="${1#*=}"; SOURCE_MODE="local" ;;
            --repo-dir) shift; [ $# -eq 0 ] && { echo "Error: --repo-dir requires a value" >&2; exit 1; }; REPO_DIR="$1"; SOURCE_MODE="local" ;;
            --no-deps) NO_DEPS=1 ;;
            --deps-only) DEPS_ONLY=1 ;;
            --dry-run) DRY_RUN=1 ;;
            --help|-h) print_help; exit 0 ;;
            *) echo "Error: Unknown argument: $1" >&2; exit 1 ;;
        esac
        shift
    done

    [ "$NO_DEPS" = "1" ] && [ "$DEPS_ONLY" = "1" ] && { echo "Error: --no-deps and --deps-only cannot be combined." >&2; exit 1; }
    [ "$GIT_REF_SET" = "1" ] && { validate_git_ref "$GIT_REF" || { echo "Error: Invalid --ref" >&2; exit 1; }; }
    case "$TARGET" in claude|codex|cursor|windsurf|gemini|goose|agents) ;; *) echo "Error: Unknown target: $TARGET" >&2; exit 1 ;; esac
    if path_uses_unsupported_tilde "$SKILL_DIR_OVERRIDE" || path_uses_unsupported_tilde "$AGENT_DIR_OVERRIDE" || path_uses_unsupported_tilde "$REPO_DIR"; then
        echo "Error: Unsupported ~user path. Use an absolute path or a path starting with ~/" >&2; exit 1
    fi
    SKILL_DIR_OVERRIDE=$(expand_home_path "$SKILL_DIR_OVERRIDE")
    AGENT_DIR_OVERRIDE=$(expand_home_path "$AGENT_DIR_OVERRIDE")
    REPO_DIR=$(expand_home_path "$REPO_DIR")
    [ -z "$SKILL_DIR_OVERRIDE" ] || validate_install_path "$SKILL_DIR_OVERRIDE" || { echo "Error: Invalid --skill-dir" >&2; exit 1; }
    [ -z "$AGENT_DIR_OVERRIDE" ] || validate_install_path "$AGENT_DIR_OVERRIDE" || { echo "Error: Invalid --agent-dir" >&2; exit 1; }

    local SOURCE_DIR=""
    case "$SOURCE_MODE" in
        auto) if [ -f "${SCRIPT_DIR}/plugins/paid-ads/skills/ads/SKILL.md" ] || [ -f "${SCRIPT_DIR}/ads/SKILL.md" ]; then SOURCE_MODE="local"; SOURCE_DIR="$SCRIPT_DIR"; else SOURCE_MODE="git"; fi ;;
        local) SOURCE_DIR="${REPO_DIR:-$SCRIPT_DIR}" ;;
        git) ;;
        *) echo "Error: Invalid --source: ${SOURCE_MODE}" >&2; exit 1 ;;
    esac
    [ "$GIT_REF_SET" = "1" ] && [ "$SOURCE_MODE" != "git" ] && { echo "Error: --ref is only valid with --source=git (resolved source: ${SOURCE_MODE})." >&2; exit 1; }

    local NEED_MANAGED=0 SELECTED_PYTHON=""
    [ "$NO_DEPS" = "0" ] && { [ "$DEPS_ONLY" = "1" ] || [ "$TARGET" = "claude" ] || [ "$TARGET" = "codex" ]; } && NEED_MANAGED=1
    discover_python "$NEED_MANAGED" || exit 1

    if [ "$SOURCE_MODE" = "local" ]; then
        validate_install_path "$SOURCE_DIR" || { echo "Error: Invalid local repository path" >&2; exit 1; }
        SOURCE_DIR=$(CDPATH='' cd -- "$SOURCE_DIR" 2>/dev/null && pwd -P) || { echo "Error: Local repository does not exist: ${SOURCE_DIR}" >&2; exit 1; }
    else
        command -v git >/dev/null 2>&1 || { echo "Error: Git is required for --source=git." >&2; exit 1; }
        TEMP_DIR=$(mktemp -d)
        TEMP_DIR=$(cd "$TEMP_DIR" && pwd -P) || { echo "Error: Cannot resolve temporary directory" >&2; exit 1; }
        if [ -n "$GIT_REF" ]; then
            echo "Downloading Paid Ads with Git (pinned to git ref ${GIT_REF}; a git ref is not a checksum-verified release)..."
            git clone --no-checkout "$REPO_URL" "${TEMP_DIR}/claude-ads" || { echo "Error: Could not download Paid Ads from ${REPO_URL}. Check your internet connection or proxy, or download a release ZIP and run its install.sh --source=local." >&2; echo "Nothing was installed." >&2; exit 1; }
            PINNED_SHA=$(resolve_git_ref "${TEMP_DIR}/claude-ads" "$GIT_REF") || { echo "Error: Git ref does not resolve to a commit: ${GIT_REF}" >&2; echo "Nothing was installed." >&2; exit 1; }
            git -c advice.detachedHead=false -C "${TEMP_DIR}/claude-ads" checkout --detach --end-of-options "$PINNED_SHA" -- || { echo "Error: Could not check out ${GIT_REF}. Nothing was installed." >&2; exit 1; }
            [ "$(git -C "${TEMP_DIR}/claude-ads" rev-parse --verify HEAD 2>/dev/null)" = "$PINNED_SHA" ] || { echo "Error: Checked-out commit mismatch for ${GIT_REF}. Nothing was installed." >&2; exit 1; }
            echo "Pinned git ref: ${GIT_REF}"
            echo "Resolved commit: ${PINNED_SHA}"
            echo "This is a git ref, not a checksum-verified release, and it is not signed."
        else
            echo "Downloading Paid Ads with Git (default branch HEAD, unpinned, not a verified release)..."
            git clone --depth 1 "$REPO_URL" "${TEMP_DIR}/claude-ads" || { echo "Error: Could not download Paid Ads from ${REPO_URL}. Check your internet connection or proxy, or download a release ZIP and run its install.sh --source=local." >&2; echo "Nothing was installed." >&2; exit 1; }
        fi
        SOURCE_DIR="${TEMP_DIR}/claude-ads"
    fi

    local MANAGE_SCRIPT="${SOURCE_DIR}/plugins/paid-ads/scripts/manage_install.py"
    [ -f "$MANAGE_SCRIPT" ] || MANAGE_SCRIPT="${SCRIPT_DIR}/plugins/paid-ads/scripts/manage_install.py"
    if [ -n "$SELECTED_PYTHON" ] && [ -f "$MANAGE_SCRIPT" ]; then
        local -a py_args=("--target=${TARGET}" "--source-dir=${SOURCE_DIR}" "--python=${SELECTED_PYTHON}")
        [ -n "$SKILL_DIR_OVERRIDE" ] && py_args+=("--skill-dir=${SKILL_DIR_OVERRIDE}")
        [ -n "$AGENT_DIR_OVERRIDE" ] && py_args+=("--agent-dir=${AGENT_DIR_OVERRIDE}")
        [ "$NO_DEPS" = "1" ] && py_args+=("--no-deps")
        [ "$DEPS_ONLY" = "1" ] && py_args+=("--deps-only")
        [ "$DRY_RUN" = "1" ] && py_args+=("--dry-run")
        "$SELECTED_PYTHON" "$MANAGE_SCRIPT" "${py_args[@]}"
        return $?
    fi

    if [ "$NO_DEPS" != "1" ]; then
        if [ -z "$SELECTED_PYTHON" ]; then
            echo "Error: Python 3.9+ is required to run manage_install.py." >&2
        else
            echo "Error: manage_install.py not found in ${SOURCE_DIR} or ${SCRIPT_DIR}." >&2
        fi
        exit 1
    fi
    local PLUGIN_ROOT="${SOURCE_DIR}/plugins/paid-ads"
    [ -d "${PLUGIN_ROOT}/skills/ads" ] || PLUGIN_ROOT="$SOURCE_DIR"
    local SKILL_BASE="${SKILL_DIR_OVERRIDE:-$(default_skill_base "$TARGET")}"
    local AGENT_DIR="${AGENT_DIR_OVERRIDE:-$(default_agent_dir "$TARGET")}"
    local link_root real_root
    for link_root in "$SKILL_BASE" "$AGENT_DIR"; do
        [ -L "$link_root" ] || continue
        real_root=$(CDPATH='' cd -P -- "$link_root" 2>/dev/null && pwd) || real_root="(missing target)"
        echo "Error: Refusing symlinked install root in --no-deps fallback: ${link_root} -> ${real_root}. Without Python the installer cannot verify the link, so re-run with --skill-dir/--agent-dir set to the real directory, or install Python 3.9+ so the managed installer can check it." >&2
        exit 1
    done
    if { [ -e "$SKILL_BASE" ] && [ ! -d "$SKILL_BASE" ]; } || { [ -e "$AGENT_DIR" ] && [ ! -d "$AGENT_DIR" ]; }; then
        echo "Error: Install root is not a directory in --no-deps fallback." >&2; exit 1
    fi
    if [ -e "${SKILL_BASE}/.paid-ads-${TARGET}.manifest.json" ] || [ -e "${SKILL_BASE}/.claude-ads-${TARGET}.manifest.json" ] || [ -e "${SKILL_BASE}/.claude-ads-${TARGET}.manifest" ]; then
        echo "Error: Python 3.9+ is required to verify existing ownership manifest before upgrading." >&2; exit 1
    fi
    local src rel dest
    while IFS= read -r -d '' src; do
        if [ -L "$src" ]; then
            echo "Error: Refusing symlinked source file in --no-deps fallback: ${src}" >&2; exit 1
        fi
        rel="${src#"${PLUGIN_ROOT}/skills/"}"
        dest="${SKILL_BASE}/${rel}"
        assert_no_symlink_under_root "$SKILL_BASE" "$dest" || exit 1
        if [ -e "$dest" ] || [ -L "$dest" ]; then
            echo "Error: Refusing to overwrite unowned file: ${dest}" >&2; exit 1
        fi
    done < <(find "${PLUGIN_ROOT}/skills" -type f -print0)
    if [ -d "${PLUGIN_ROOT}/agents" ]; then
        for src in "${PLUGIN_ROOT}/agents/"*.md; do
            [ -e "$src" ] || continue
            if [ -L "$src" ]; then
                echo "Error: Refusing symlinked source file in --no-deps fallback: ${src}" >&2; exit 1
            fi
            dest="${AGENT_DIR}/$(basename -- "$src")"
            assert_no_symlink_under_root "$AGENT_DIR" "$dest" || exit 1
            if [ -e "$dest" ] || [ -L "$dest" ]; then
                echo "Error: Refusing to overwrite unowned file: ${dest}" >&2; exit 1
            fi
        done
    fi
    if [ "$DRY_RUN" = "1" ]; then
        echo "[dry-run] Would install Paid Ads portable skills to ${SKILL_BASE} and ${AGENT_DIR} (--no-deps fallback)."
        return 0
    fi
    mkdir -p -- "${SKILL_BASE}/ads" "${AGENT_DIR}"
    while IFS= read -r -d '' src; do
        rel="${src#"${PLUGIN_ROOT}/skills/"}"
        dest="${SKILL_BASE}/${rel}"
        assert_no_symlink_under_root "$SKILL_BASE" "$dest" || exit 1
        mkdir -p -- "$(dirname -- "$dest")"
        cp -- "$src" "$dest"
    done < <(find "${PLUGIN_ROOT}/skills" -type f -print0)
    if [ -d "${PLUGIN_ROOT}/agents" ]; then
        for src in "${PLUGIN_ROOT}/agents/"*.md; do
            [ -e "$src" ] || continue
            dest="${AGENT_DIR}/$(basename -- "$src")"
            assert_no_symlink_under_root "$AGENT_DIR" "$dest" || exit 1
            cp -- "$src" "$dest"
        done
    fi
    echo "Warning: Installed without Python (--no-deps fallback); no ownership manifest was written. Remove files manually before upgrading or uninstalling." >&2
    echo "Paid Ads portable skills installed without Python (--no-deps fallback)."
}

main "$@"
