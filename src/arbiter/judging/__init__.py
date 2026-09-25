"""The judging engine. Pure functions over plain data, no database access.

Keeping the maths free of I/O means every method is unit tested directly,
the normalization proof runs the exact production code, and an organizer
can re-run any computation from an export.
"""
