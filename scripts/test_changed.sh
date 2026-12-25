#!/usr/bin/env bash
# Runs the test files that a change touches; tests/test_<x>.py covers lens_<x>.py.
# A changed file without a test of its own runs the whole suite.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
mods=()
while IFS= read -r f; do
    case "$f" in
        tests/test_*.py) [[ -e "$f" ]] && mods+=("$(basename "${f%.py}")") ;;
        *.py)
            name=$(basename "${f%.py}")
            if [[ -e "tests/test_${name#lens_}.py" ]]; then
                mods+=("test_${name#lens_}")
            else
                exec python3 -m unittest discover -s tests
            fi
            ;;
    esac
done < <({ git diff --name-only HEAD; git ls-files --others --exclude-standard; } | sort -u)
if [[ ${#mods[@]} -eq 0 ]]; then
    echo "no python changes: nothing to test"
    exit 0
fi
mapfile -t mods < <(printf '%s\n' "${mods[@]}" | sort -u)
cd tests && exec python3 -m unittest "${mods[@]}"
