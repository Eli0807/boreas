#!/bin/sh
# Install: sudo ./install.sh      For packaging: DESTDIR=... ./install.sh --files-only
# A package also sets BOREAS_PACKAGED=<name> to switch the in-app update off:
# the package manager updates Boreas.
set -e
# sudo can keep a private user umask (077): every file installed here must stay world-readable
umask 022
D="${DESTDIR:-}"
SRC="$(cd "$(dirname "$0")" && pwd)"

# Fail before modifying files when root is required.
if [ -z "$D" ] && [ "$(id -u)" != 0 ]; then
    echo "Run as root: sudo ./install.sh" >&2
    exit 1
fi
# A copy a package owns is updated by the package manager only: installing over it from here
# would take files the package owns and clear the mark that keeps the in-app update off.
# Only a package build (--files-only into DESTDIR) may replace it.
# DESTDIR=/ is this machine too, so only the slashes are left out of the check.
if [ -f "$D/usr/lib/boreas/packaged" ] && { [ "$1" != "--files-only" ] || [ -z "$(printf %s "$D" | tr -d /)" ]; }; then
    echo "Boreas is installed as a package ($(cat "$D/usr/lib/boreas/packaged")). Update it with your" \
        "package manager, or remove the package before installing from source." >&2
    exit 1
fi
# DESTDIR stages files for a package. Without --files-only the steps after the copy (language
# file, masking, service restart) would run against this machine while the files went elsewhere.
if [ -n "$D" ] && [ "$1" != "--files-only" ]; then
    echo "DESTDIR is for packaging and needs --files-only: DESTDIR=... ./install.sh --files-only" >&2
    exit 1
fi

# The version being replaced, read before its files go (empty on a fresh install): boreas-setup
# takes over the masks of a version that kept no record of them, before anything is replaced,
# so a run stopped halfway and started again does not lose them.
previous=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$D/usr/lib/boreas/boreas/__init__.py" 2>/dev/null || true)
# Also for --files-only on this machine (tools/install-reviewed.sh): the old copy's files are replaced here too.
if [ -z "$D" ]; then
    sh "$SRC/data/boreas-setup" adopt --previous="$previous"
fi
# clear the code folder so modules left over from an older version do not linger
rm -rf "$D/usr/lib/boreas/boreas"
install -d "$D/usr/lib/boreas/boreas/gui"
install -m644 "$SRC"/boreas/*.py "$D/usr/lib/boreas/boreas/"
install -m644 "$SRC"/boreas/gui/*.py "$D/usr/lib/boreas/boreas/gui/"
install -Dm755 "$SRC/data/bin/boreas" "$D/usr/bin/boreas"
install -Dm755 "$SRC/data/bin/boreasd" "$D/usr/bin/boreasd"
install -Dm755 "$SRC/data/bin/boreasctl" "$D/usr/bin/boreasctl"
install -Dm755 "$SRC/data/boreas-setup" "$D/usr/bin/boreas-setup"
# the root side of the in-app update (pkexec starts it); root's file, next to root's code
install -m755 "$SRC/data/boreas-update" "$D/usr/lib/boreas/boreas-update"
# Present only in a copy a package owns; a copy installed by this script updates itself.
rm -f "$D/usr/lib/boreas/packaged"
if [ "$1" = "--files-only" ] && [ -n "${BOREAS_PACKAGED:-}" ]; then
    printf '%s\n' "$BOREAS_PACKAGED" > "$D/usr/lib/boreas/packaged"
fi
install -Dm644 "$SRC/data/boreasd.service" "$D/usr/lib/systemd/system/boreasd.service"
install -Dm755 "$SRC/data/boreas.sleep" "$D/usr/lib/systemd/system-sleep/boreas"
install -Dm644 "$SRC/data/boreas.desktop" "$D/usr/share/applications/boreas.desktop"
install -Dm644 "$SRC/data/boreas.svg" "$D/usr/share/icons/hicolor/scalable/apps/boreas.svg"
# simple icon for small sizes (title bar, tray): the curves are unreadable at 16-24 px
for s in 16 22 24; do
    install -Dm644 "$SRC/data/boreas-small.svg" "$D/usr/share/icons/hicolor/${s}x${s}/apps/boreas.svg"
done

install -Dm644 "$SRC/THIRD_PARTY_NOTICES.md" "$D/usr/share/doc/boreas/THIRD_PARTY_NOTICES.md"

# Files left by the retired built-in GPU helper go on a live install, also the reviewed one
# (tools/install-reviewed.sh runs --files-only without DESTDIR, and DESTDIR=/ is this machine too);
# never in a package stage.
if [ -z "$(printf %s "$D" | tr -d /)" ]; then
    rm -f /usr/lib/boreas/boreas-gpu-engine /usr/lib/boreas/boreas-gpu-engine.sha256 \
          /usr/share/doc/boreas/LICENSE.cardwire
    if [ -e /etc/boreas/boreas-gpu-engine ] || [ -L /etc/boreas/boreas-gpu-engine ]; then
        echo "/etc/boreas/boreas-gpu-engine is no longer used; the file was kept."
    fi
    # Copies of a changed helper that an older installer kept aside for the admin
    if [ -d /etc/boreas/preserved-gpu-engines ]; then
        echo "/etc/boreas/preserved-gpu-engines is no longer used; the folder was kept."
    fi
fi

[ "$1" = "--files-only" ] && exit 0

if [ "$(id -u)" != 0 ]; then
    echo "Run as root: sudo ./install.sh" >&2
    exit 1
fi

# UI language: asked (Enter = English or the previous choice). Without asking: sudo BOREAS_LANG=tr ./install.sh
CONF=/etc/xdg/boreas/boreas.conf
CODES="en tr es fr pt ru de zh hi ja ar"
cur=$(sed -n 's/^language=//p' "$CONF" 2>/dev/null || true)
lang="${BOREAS_LANG:-}"
if [ -z "$lang" ] && [ -t 0 ]; then
    echo "Interface language:"
    # two columns: Latin/Cyrillic on the left (fixed width), CJK/Devanagari on the right; Arabic alone at the bottom,
    # kept left-to-right by the LRM (U+200E) at the start so the terminal does not reverse the line
    cat <<'EOF'
   1) English                6) Русский
   2) Türkçe                 7) Deutsch
   3) Español                8) 简体中文
   4) Français               9) हिन्दी
   5) Português (Brasil)    10) 日本語
‎  11) العربية
EOF
    printf "Choose 1-11 [%s]: " "${cur:-en}"
    read -r ans || ans=""
    case "$ans" in
        ''|*[!0-9]*) lang="" ;;
        *) lang=$(echo "$CODES" | cut -d' ' -f"$ans" 2>/dev/null || true) ;;
    esac
fi
lang="${lang:-${cur:-en}}"
case " $CODES " in *" $lang "*) ;; *) echo "Unknown language '$lang', using English"; lang=en ;; esac
install -d /etc/xdg/boreas
printf '[General]\nlanguage=%s\n' "$lang" > "$CONF"
# every user's GUI reads the language: a file kept from an older run under umask 077 is opened up too
chmod 644 "$CONF"
echo "Language: $lang (each user can change it from the globe button in the window)"

# The install command for a missing package: $1 is its name on Arch/CachyOS, $2 on Fedora
pkg_hint() {
    if command -v dnf >/dev/null 2>&1; then
        echo "Fedora: sudo dnf install $2"
    else
        echo "Arch/CachyOS: sudo pacman -S $1"
    fi
}

# UI dependencies (the service only needs python3)
if ! python3 -I -c "import PySide6" 2>/dev/null; then
    echo "Warning: the UI needs PySide6 ($(pkg_hint pyside6 python3-pyside6))"
elif ! python3 -I -c "import PySide6.QtSvg" 2>/dev/null; then
    echo "Warning: the UI needs QtSvg ($(pkg_hint qt6-svg qt6-qtsvg))"
fi
[ -d /usr/lib/qt6/plugins/platforms ] && ! ls /usr/lib/qt6/plugins/platforms/*wayland* >/dev/null 2>&1 &&
    echo "Warning: qt6-wayland is recommended for a sharp UI on Wayland ($(pkg_hint qt6-wayland qt6-qtwayland))"
case "$lang" in
    zh|ja) fl="$lang"; pkg=noto-fonts-cjk; fedora_pkg=google-noto-sans-cjk-fonts ;;
    hi) fl="$lang"; pkg=noto-fonts; fedora_pkg=google-noto-sans-devanagari-fonts ;;
    ar) fl="$lang"; pkg=noto-fonts; fedora_pkg=google-noto-sans-arabic-fonts ;;
    *) fl="" ;;
esac
if [ -n "$fl" ] && command -v fc-list >/dev/null && [ -z "$(fc-list :lang="$fl" 2>/dev/null | head -n1)" ]; then
    echo "Warning: no font found for '$lang' ($(pkg_hint "$pkg" "$fedora_pkg"))"
fi

# Optional: the CPU's own temperature ceiling through the boreas_smu kernel module (smu/, DKMS).
# BOREAS_SMU=1 switches it on, BOREAS_SMU=0 off; /etc/boreas/smu and smu-off keep the choice across
# installs and the in-app update (which has no environment). Without a choice, every CPU family the
# module knows defaults on. A failed build or unsupported CPU is only a warning: power-feedback stays.
SMU_PKG=boreas-smu
SMU_VER=1
# modinfo defaults to the running kernel. Its DKMS path or an installed DKMS entry
# for this kernel establishes ownership; without dkms, the source directory does too.
smu_foreign=""
smu_module=$(modinfo -n boreas_smu </dev/null 2>/dev/null || true)
case "$smu_module" in
    /*/updates/dkms/*) ;; # DKMS's file remains ours even after dkms itself was removed
    /*)
        smu_foreign="$smu_module"
        if command -v dkms >/dev/null 2>&1; then
            smu_kernel=$(uname -r)
            smu_dkms_status=$(dkms status -m "$SMU_PKG" -v "$SMU_VER" -k "$smu_kernel" </dev/null 2>/dev/null || true)
            while IFS= read -r smu_entry; do
                case "$smu_entry" in
                    "$SMU_PKG/$SMU_VER, $smu_kernel, "*": installed"*) smu_foreign="" ;;
                esac
            done <<EOF
$smu_dkms_status
EOF
        elif [ -d "/usr/src/$SMU_PKG-$SMU_VER" ]; then
            smu_foreign=""
        fi
        ;;
esac
smu_off() {
    rm -f /etc/modules-load.d/boreas-smu.conf
    modprobe -r boreas_smu 2>/dev/null || true
    if command -v dkms >/dev/null 2>&1; then
        dkms remove "$SMU_PKG/$SMU_VER" --all </dev/null >/dev/null 2>&1 || true
    fi
    if [ -z "$smu_foreign" ]; then
        rm -rf "/usr/src/$SMU_PKG-$SMU_VER"
    fi
}
# The running service gives the CPU its default ceiling back when it stops; it must do that while the
# module and the opt-in are still here (boreas-setup enable starts it again below; a switched-off
# Boreas the user started by hand is started again through --was-running).
was_running=""
if systemctl is-active --quiet boreasd.service 2>/dev/null; then
    was_running="--was-running"
fi
systemctl stop boreasd.service 2>/dev/null || true
# from $SRC: python -m puts the current directory first on sys.path, so a boreas/ folder where the
# installer was started cannot stand in for these sources. A failure keeps the saved choice and the
# install goes on, so boreasd is started again below.
(cd "$SRC" && python3 -m boreas.ryzen install-choice) ||
    echo "Warning: the CPU temperature ceiling choice could not be saved; keeping the one in /etc/boreas"
if [ -f /etc/boreas/smu ]; then
    smu_secure_boot=""
    if command -v mokutil >/dev/null 2>&1; then
        case "$(mokutil --sb-state </dev/null 2>/dev/null || true)" in
            *"SecureBoot enabled"*)
                smu_secure_boot=1
                ;;
        esac
    else
        smu_secure_boot_efivar=/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c
        smu_secure_boot_byte=$(od -An -t u1 "$smu_secure_boot_efivar" 2>/dev/null |
            awk 'NF {byte=$NF} END {print byte}')
        [ "$smu_secure_boot_byte" != 1 ] || smu_secure_boot=1
    fi
    if [ -n "$smu_secure_boot" ]; then
        echo "Secure Boot is on: boreas_smu loads only if it is signed with a key enrolled in MOK. See docs/cpu-smu.md#secure-boot."
    fi
    smu_built=""
    if [ -z "$smu_foreign" ]; then
        smu_off  # a rebuild from these sources, also after an update of the module
    fi
    if [ -n "$smu_foreign" ]; then
        : # use the other package's module without unloading or rebuilding it
    elif ! command -v dkms >/dev/null 2>&1; then
        echo "Warning: the CPU temperature ceiling needs dkms and the kernel headers" \
            "($(pkg_hint "dkms linux-headers" "dkms kernel-devel")); using power-feedback; BOREAS_SMU=0 switches it off"
    else
        install -d "/usr/src/$SMU_PKG-$SMU_VER"
        install -m644 "$SRC/smu/boreas_smu.c" "$SRC/smu/Makefile" "$SRC/smu/dkms.conf" "/usr/src/$SMU_PKG-$SMU_VER/"
        if smu_log=$(mktemp 2>/dev/null); then
            trap 'rm -f "$smu_log"' 0
        else
            smu_log=/dev/null
        fi
        smu_added=""
        if dkms add "$SMU_PKG/$SMU_VER" </dev/null >"$smu_log" 2>&1; then
            smu_added=1
            # every installed kernel with headers, not only the running one
            for k in /usr/lib/modules/*; do
                [ -d "$k/build" ] || continue
                kv=${k##*/}
                echo "Building boreas_smu for kernel $kv (this can take a few minutes)"
                if dkms install "$SMU_PKG/$SMU_VER" -k "$kv" </dev/null >"$smu_log" 2>&1; then
                    smu_built="$smu_built $kv"
                else
                    echo "Warning: the CPU temperature ceiling module did not build for kernel $kv" \
                        "(see /var/lib/dkms/$SMU_PKG/$SMU_VER/build/make.log)"
                    if [ "$smu_log" != /dev/null ]; then
                        tail -n 15 "$smu_log" | sed 's/^/    /'
                    fi
                fi
            done
        fi
        if [ -z "$smu_built" ]; then
            echo "Warning: the CPU temperature ceiling module could not be built; using power-feedback"
            if [ -z "$smu_added" ] && [ "$smu_log" != /dev/null ]; then
                tail -n 15 "$smu_log" | sed 's/^/    /'
            fi
        fi
        if [ "$smu_log" != /dev/null ]; then
            rm -f "$smu_log"
        fi
        trap - 0
    fi
    if [ -n "$smu_foreign" ] || [ -n "$smu_built" ]; then
        printf 'boreas_smu\n' > /etc/modules-load.d/boreas-smu.conf
        if smu_modprobe_error=$(modprobe boreas_smu 2>&1 >/dev/null); then
            if [ -n "$smu_foreign" ]; then
                echo "CPU temperature ceiling: using boreas_smu installed by another package ($smu_foreign)"
            else
                echo "CPU temperature ceiling: on (kernel module boreas_smu)"
            fi
        else
            # Only a key rejection warrants keeping the boot entry for enrollment and reboot.
            smu_key_rejected=""
            if [ -n "$smu_secure_boot" ]; then
                case "$(printf '%s' "$smu_modprobe_error" | LC_ALL=C tr '[:upper:]' '[:lower:]')" in
                    *"key was rejected"*|*"required key not available"*) smu_key_rejected=1 ;;
                esac
            fi
            if [ -n "$smu_key_rejected" ]; then
                echo "Warning: boreas_smu did not load; using power-feedback. Secure Boot may be rejecting the module until its key is enrolled." \
                    "After enrolling it (mokutil) and rebooting, it loads by itself."
            else
                if [ -n "$smu_foreign" ]; then
                    rm -f /etc/modules-load.d/boreas-smu.conf
                else
                    case " $smu_built " in
                        *" $(uname -r) "*) rm -f /etc/modules-load.d/boreas-smu.conf ;;
                    esac
                fi
                echo "Warning: boreas_smu did not load (unsupported CPU or BIOS, see: journalctl -k -g boreas_smu);" \
                    "using power-feedback"
            fi
        fi
    fi
else
    smu_off
fi

# hand the hardware to Boreas: masks asusd / supergfxd / power-profiles-daemon (undo: uninstall.sh)
# and starts boreasd, unless the user switched Boreas off with boreas-setup disable
/usr/bin/boreas-setup enable --keep-off $was_running
echo "Installed. UI: boreas   CLI: boreasctl status"
