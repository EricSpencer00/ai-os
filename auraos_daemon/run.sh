#!/usr/bin/env bash
# Start the AuraOS daemon, creating its virtual environment on first use
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/auraos.sh" daemon
