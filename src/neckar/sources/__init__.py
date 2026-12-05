"""Data source adapters.

Every source turns what a provider publishes into the same two record types
(``Observation`` and ``ForecastValue``, see ``base.py``), always with UTC
timestamps. The rest of the pipeline never sees provider formats. A new source
(for example the jetty sensor) only needs a new adapter.
"""

from neckar.sources.base import ForecastValue, Observation, SourceResult

__all__ = ["ForecastValue", "Observation", "SourceResult"]
