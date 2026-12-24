#!/bin/bash
# Runs before School Scout's Panopto job; see docs/operations/study-hub-mcp.md.
exec "$HOME/Developer/oms-study-automation/.venv/bin/oms-hub" panopto-due \
  --calendar "$HOME/.local/libexec/oms-calendar-view/local.ics"
