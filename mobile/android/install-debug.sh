#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd -- "$script_dir/../.." && pwd)"
env_file="${TARS_ENV_FILE:-$repo_root/.env}"

if [[ ! -f "$env_file" ]]; then
    printf 'Missing .env file: %s\n' "$env_file" >&2
    exit 1
fi

# This local file is user-controlled and must contain shell-compatible .env assignments.
set -a
# shellcheck disable=SC1090
source "$env_file"
set +a

for variable in TARS_REMOTE_URL TARS_API_KEY; do
    if [[ -z "${!variable:-}" ]]; then
        printf '%s must be set in %s\n' "$variable" "$env_file" >&2
        exit 1
    fi
done

gradle_version="8.9"
cache_dir="$script_dir/.gradle-wrapper"
gradle_distribution="gradle-${gradle_version}-bin.zip"
gradle_home="$cache_dir/gradle-${gradle_version}"

if [[ -n "${GRADLE_CMD:-}" ]]; then
    gradle_command=("$GRADLE_CMD")
elif [[ -x "$script_dir/gradlew" ]]; then
    gradle_command=("$script_dir/gradlew")
elif [[ -x "$gradle_home/bin/gradle" ]]; then
    gradle_command=("$gradle_home/bin/gradle")
else
    command -v curl >/dev/null || {
        printf 'curl is required to download Gradle %s.\n' "$gradle_version" >&2
        exit 1
    }
    command -v unzip >/dev/null || {
        printf 'unzip is required to install Gradle %s.\n' "$gradle_version" >&2
        exit 1
    }

    archive="$cache_dir/$gradle_distribution"
    mkdir -p "$cache_dir"
    printf 'Downloading Gradle %s for this Android project...\n' "$gradle_version"
    curl --fail --location --retry 3 --output "$archive" \
        "https://services.gradle.org/distributions/$gradle_distribution"
    unzip -q -o "$archive" -d "$cache_dir"
    rm -f "$archive"
    gradle_command=("$gradle_home/bin/gradle")
fi

# Android Gradle Plugin 8.7 requires Java 17. Keep a local JDK cache so the
# installer does not depend on the shell's Java (currently Java 8) or Android Studio.
java_version="17"
java_home="$cache_dir/jdk-${java_version}"
if [[ ! -x "$java_home/bin/java" ]]; then
    command -v curl >/dev/null || {
        printf 'curl is required to download Java %s.\n' "$java_version" >&2
        exit 1
    }
    command -v tar >/dev/null || {
        printf 'tar is required to install Java %s.\n' "$java_version" >&2
        exit 1
    }

    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64) java_architecture="aarch64" ;;
        Darwin-x86_64) java_architecture="x64" ;;
        *)
            printf 'Java %s is required. Set JAVA_HOME to a compatible JDK for %s-%s.\n' \
                "$java_version" "$(uname -s)" "$(uname -m)" >&2
            exit 1
            ;;
    esac

    java_archive="$cache_dir/temurin-${java_version}.tar.gz"
    mkdir -p "$cache_dir"
    java_staging="$(mktemp -d "$cache_dir/jdk.XXXXXX")"
    trap 'rm -rf "$java_staging" "$java_archive"' EXIT
    printf 'Downloading Java %s for this Android project...\n' "$java_version"
    curl --fail --location --retry 3 --output "$java_archive" \
        "https://api.adoptium.net/v3/binary/latest/${java_version}/ga/mac/${java_architecture}/jdk/hotspot/normal/eclipse"
    tar -xzf "$java_archive" -C "$java_staging"
    java_source_home="$(find "$java_staging" -type d -path '*/Contents/Home' -print -quit)"
    if [[ -z "$java_source_home" ]]; then
        printf 'Downloaded Java archive did not contain a JDK home.\n' >&2
        exit 1
    fi
    mv "$java_source_home" "$java_home"
    rm -rf "$java_staging" "$java_archive"
    trap - EXIT
fi
export JAVA_HOME="$java_home"

# Prefer an explicitly configured SDK, then macOS's standard Android SDK path.
android_sdk=""
for candidate in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}" "$HOME/Library/Android/sdk"; do
    if [[ -n "$candidate" && -d "$candidate" ]]; then
        android_sdk="$candidate"
        break
    fi
done
if [[ -z "$android_sdk" ]]; then
    printf 'Android SDK not found. Set ANDROID_HOME to an installed Android SDK.\n' >&2
    exit 1
fi
export ANDROID_HOME="$android_sdk"
export ANDROID_SDK_ROOT="$android_sdk"

cd "$script_dir"
"${gradle_command[@]}" \
    "-PTARS_REMOTE_URL=$TARS_REMOTE_URL" \
    "-PTARS_API_KEY=$TARS_API_KEY" \
    :app:installDebug
