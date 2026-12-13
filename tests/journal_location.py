"""Where the engineering journal lives, for tests that redirect or write it (CO2-006, owner-authorized migration).
CO2-006-B moves the journal from codeos2.dashboard into codeos2.journal; until that lands it is codeos2.dashboard."""
import importlib
import importlib.util

JOURNAL = "codeos2.journal" if importlib.util.find_spec("codeos2.journal") else "codeos2.dashboard"
journal = importlib.import_module(JOURNAL)
