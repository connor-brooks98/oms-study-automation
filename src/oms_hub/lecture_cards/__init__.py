"""Choose a lecture's Anki deck from its slides and transcript.

Claude lists the facts, a local search finds the AnKing notes closest to each one,
Claude picks notes and drafts cards for what AnKing lacks, and ``deck`` applies the
owner's limits. Nothing here writes to Anki.
"""
