# List the recipes
default:
    @just --list

# Start the dashboard, allowing this machine's tailnet name if there is one (Ctrl+C stops it)
dash port="8790":
    #!/usr/bin/env bash
    if [[ -z ${CARSHOP_ALLOWED_HOSTS+set} ]]; then
        # Empty when tailscale is missing or has no name for this machine: local use still works.
        export CARSHOP_ALLOWED_HOSTS="$(tailscale status --json 2>/dev/null |
            python -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null)"
    fi
    exec python -m carshop dash --port {{quote(port)}}
