"""Exit-code contract (review v0.2 §3.1). The CLI turns REVIEW into OK unless --strict (ADR-058)."""

OK = 0  # requested gates passed
REVIEW = 2  # report produced, review or preview required
INPUT_FAILURE = 3  # input unreadable / conversion failed
VERIFY_FAILURE = 4  # structural or content verification failed (incl. own output failing its schema)
CANCELLED = 130  # batch stopped with Ctrl+C (FR-021), the usual code for an interrupted command
