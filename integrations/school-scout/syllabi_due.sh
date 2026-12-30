#!/bin/bash
# Runs before School Scout's syllabus job; see docs/operations/study-hub-mcp.md.
# Use Study Hub's own Python packages, not the scheduler's runtime.
unset PYTHONPATH PYTHONHOME
exec "$HOME/Developer/oms-study-automation/.venv/bin/oms-hub" syllabi-due
