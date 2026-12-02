"""Data pipeline for the Neckar water level forecast.

The package contains everything that runs on the server: database access,
schema migrations, scheduled jobs and (later) data source adapters and the
forecast job. Model training lives in ``code/`` and runs offline.
"""

__version__ = "0.1.0"
