#!/bin/bash
# Legacy ARI service switch is disabled; do not activate a second dialer.
echo 'Legacy ARI switching disabled; use the configured middleware ESL route' >&2
exit 2
