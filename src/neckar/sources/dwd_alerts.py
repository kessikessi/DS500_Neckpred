"""Official weather warnings of the Deutscher Wetterdienst (DWD).

Source: the CAP files on DWD open data, municipality level, all languages in
one archive (https://opendata.dwd.de/weather/alerts/cap/COMMUNEUNION_DWD_STAT/,
file ``..._LATEST_..._COMMUNEUNION_MUL.zip``, about 2 MB, updated every few
minutes). The archive holds one XML file per active warning. Each file has one
``<info>`` block per language (German, English, ...) and lists the warn cells
it applies to.

Only warnings for the configured warn cells are kept
(``NECKAR_DWD_WARNCELLS``, default Stadt Tuebingen and Kirchentellinsfurt).
The cell ids come from the DWD list ``cap_warncellids_csv.csv``.

The parsing follows the open-source ``dwdparse`` package used by Bright Sky.
"""

from __future__ import annotations

import io
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from neckar.sources.base import SourceResult, http_get

URL = ("https://opendata.dwd.de/weather/alerts/cap/COMMUNEUNION_DWD_STAT/"
       "Z_CAP_C_EDZW_LATEST_PVW_STATUS_PREMIUMDWD_COMMUNEUNION_MUL.zip")
NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
DEFAULT_WARNCELLS = (808416041, 808416022)  # Stadt Tuebingen, Gemeinde Kirchentellinsfurt

TEXT_FIELDS = ("event", "headline", "description", "instruction")


@dataclass
class Alert:
    alert_id: str
    warn_cell_id: int
    status: str | None
    severity: str | None
    urgency: str | None
    certainty: str | None
    response_type: str | None
    event_code: int | None
    effective: datetime | None
    onset: datetime | None
    expires: datetime | None
    texts: dict[str, str | None]  # event_de, event_en, headline_de, ...


def warncells() -> tuple[int, ...]:
    raw = os.environ.get("NECKAR_DWD_WARNCELLS", "").strip()
    if not raw:
        return DEFAULT_WARNCELLS
    return tuple(int(x) for x in raw.replace(";", ",").split(",") if x.strip())


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value.astimezone(timezone.utc)


def _token(text: str | None) -> str | None:
    return text.strip().lower() if text else None


def parse_cap(xml: bytes, cells: set[int]) -> list[Alert]:
    """One CAP file -> one Alert per matching warn cell (empty if none matches)."""
    root = ET.fromstring(xml)
    identifier = root.findtext("cap:identifier", namespaces=NS) or ""
    alert_id = identifier.rsplit(".", 1)[0] if identifier.count(".") > 1 else identifier
    status = _token(root.findtext("cap:status", namespaces=NS))
    texts: dict[str, str | None] = {f"{f}_{lang}": None for f in TEXT_FIELDS for lang in ("de", "en")}
    meta: dict = {}
    empty_meta = dict.fromkeys(("severity", "urgency", "certainty", "response_type", "event_code",
                                "effective", "onset", "expires"))
    matched: set[int] = set()
    for info in root.findall("cap:info", NS):
        lang = (info.findtext("cap:language", namespaces=NS) or "").split("-")[0].lower()
        if lang in ("de", "en"):
            for f in TEXT_FIELDS:
                value = info.findtext(f"cap:{f}", namespaces=NS)
                texts[f"{f}_{lang}"] = value.strip() if value else None
        if not meta:
            code = None
            for ec in info.findall("cap:eventCode", NS):
                if ec.findtext("cap:valueName", namespaces=NS) == "II":
                    code = int(ec.findtext("cap:value", namespaces=NS))
            meta = {
                "severity": _token(info.findtext("cap:severity", namespaces=NS)),
                "urgency": _token(info.findtext("cap:urgency", namespaces=NS)),
                "certainty": _token(info.findtext("cap:certainty", namespaces=NS)),
                "response_type": _token(info.findtext("cap:responseType", namespaces=NS)),
                "event_code": code,
                "effective": _time(info.findtext("cap:effective", namespaces=NS)),
                "onset": _time(info.findtext("cap:onset", namespaces=NS)),
                "expires": _time(info.findtext("cap:expires", namespaces=NS)),
            }
        for gc in info.findall("cap:area/cap:geocode", NS):
            if gc.findtext("cap:valueName", namespaces=NS) == "WARNCELLID":
                cell = int(gc.findtext("cap:value", namespaces=NS))
                if cell in cells:
                    matched.add(cell)
    return [Alert(alert_id, cell, status, texts=dict(texts), **(meta or empty_meta)) for cell in sorted(matched)]


def parse_archive(data: bytes, cells: set[int]) -> list[Alert]:
    alerts: list[Alert] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            if name.lower().endswith(".xml"):
                alerts.extend(parse_cap(zf.read(name), cells))
    return [a for a in alerts if a.status in (None, "actual")]


def fetch() -> SourceResult:
    cells = warncells()
    alerts = parse_archive(http_get(URL, timeout=60.0).content, set(cells))
    result = SourceResult(alerts=alerts, alert_cells=cells)
    result.notes.append(f"{len(alerts)} warning(s) for warn cells {', '.join(map(str, cells))}")
    return result
