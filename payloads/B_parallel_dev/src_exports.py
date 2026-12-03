"""CSV exports for the N04 demo."""

import csv
import io


def rows_to_csv(rows, columns):
    """Serialise a list of dict rows with an explicit column order."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def export_summary(summary):
    """Export a single summary row."""
    return rows_to_csv([summary], ["currency", "subtotal", "total"])
