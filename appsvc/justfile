# appsvc workstation tasks. Recipes run in appsvc/ (this file's directory):
#   cd appsvc && just              # = just test
#   just -f appsvc/justfile test -k vhost
#   just -f appsvc/justfile mutants lib/web.py

set positional-arguments
set shell := ["bash", "-euo", "pipefail", "-c"]

venv := ".venv"
python := venv / "bin/python"

# Ensure the venv, then run the tests
default: test

# Create .venv if missing or built for another python3; install requirements.txt when it changed
venv:
    #!/usr/bin/env bash
    set -euo pipefail
    version=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
    if [ ! -x "{{ python }}" ] || [ ! -d "{{ venv }}/lib/python$version" ]; then
        echo "creating {{ venv }} (python $version)"
        python3 -m venv --clear "{{ venv }}"
    fi
    # The copy in the venv records what was installed: any edit reinstalls.
    if ! cmp -s requirements.txt "{{ venv }}/requirements.txt"; then
        echo "installing requirements.txt into {{ venv }}"
        "{{ python }}" -m pip install -q --upgrade pip
        "{{ python }}" -m pip install -q -r requirements.txt
        cp requirements.txt "{{ venv }}/requirements.txt"
    fi

# Run the test suite; extra arguments go to pytest (e.g. -k vhost, tests/test_web.py)
test *args: venv
    "{{ python }}" -m pytest -q "${@:-tests}"

# Mutation tests (tools/mutation_test.py); arguments go to it (e.g. lib/web.py:web_plan --list)
mutants *args: venv
    "{{ python }}" tools/mutation_test.py "$@"
