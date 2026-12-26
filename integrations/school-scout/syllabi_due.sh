#!/bin/bash
# Runs before School Scout's syllabus job; see docs/operations/study-hub-mcp.md.
exec "$HOME/Developer/oms-study-automation/.venv/bin/oms-hub" syllabi-due
