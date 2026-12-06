"""Read saved tracker values with bounded, hardened OOXML parsing."""

import csv
import posixpath
import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from defusedxml import ElementTree

MAX_XML_BYTES = 10 * 1024 * 1024


def read_xml(archive, member):
    if archive.getinfo(member).file_size > MAX_XML_BYTES:
        raise ValueError("Tracker XML member exceeds 10 MiB.")
    with archive.open(member) as stream:
        data = stream.read(MAX_XML_BYTES + 1)
    if len(data) > MAX_XML_BYTES:
        raise ValueError("Tracker XML member exceeds 10 MiB.")
    return ElementTree.fromstring(data, forbid_dtd=True)


def workbook_rows(path, export_fields, human_fields):
    try:
        return saved_rows(path, export_fields, human_fields)
    except (zipfile.BadZipFile, ElementTree.ParseError) as error:
        raise ValueError("Invalid spreadsheet XML or ZIP archive.") from error


def saved_rows(path, export_fields, human_fields):
    """Read saved OOXML values only. Does not launch Excel or execute formulas."""
    if Path(path).suffix.lower() == ".csv":
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    with zipfile.ZipFile(path) as archive:
        workbook = read_xml(archive, "xl/workbook.xml")
        relationships = read_xml(archive, "xl/_rels/workbook.xml.rels")
        targets = {item.attrib["Id"]: item.attrib["Target"] for item in relationships}
        selected = next((sheet for sheet in workbook.findall("s:sheets/s:sheet", ns) if sheet.attrib["name"].lower() in {"opportunities", "applications"}), None)
        if selected is None:
            raise ValueError("Tracker needs an Opportunities or Applications worksheet")
        target = targets[selected.attrib[rel_ns]]
        sheet_path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared_root = read_xml(archive, "xl/sharedStrings.xml")
            shared = ["".join(item.itertext()) for item in shared_root.findall("s:si", ns)]
        rows = []
        for row in read_xml(archive, sheet_path).findall("s:sheetData/s:row", ns):
            cells = {}
            for cell in row.findall("s:c", ns):
                column = re.sub(r"\d", "", cell.attrib.get("r", ""))
                value_node = cell.find("s:v", ns)
                value = value_node.text if value_node is not None else ""
                if cell.attrib.get("t") == "s":
                    value = shared[int(value)] if value else ""
                elif cell.attrib.get("t") == "inlineStr":
                    inline = cell.find("s:is", ns)
                    value = "".join(inline.itertext()) if inline is not None else ""
                cells[column] = value or ""
            rows.append(cells)
        headers = None
        result = []
        aliases = {re.sub(r"[^a-z0-9]", "", key): key for key in export_fields}
        aliases.update({"id": "job_id", "datefound": "first_found", "applicationdate": "date_applied", "followupdate": "followup_due"})
        workbook_props = workbook.find("s:workbookPr", ns)
        epoch = datetime(1904, 1, 1) if workbook_props is not None and workbook_props.attrib.get("date1904") in {"1", "true"} else datetime(1899, 12, 30)
        for cells in rows:
            mapped = {column: aliases.get(re.sub(r"[^a-z0-9]", "", value.lower())) for column, value in cells.items()}
            if "job_id" in mapped.values() and ("company" in mapped.values() or "title" in mapped.values()):
                headers = mapped
                continue
            if headers is None:
                continue
            data = {headers[col]: value for col, value in cells.items() if headers.get(col)}
            if not data.get("job_id", "").startswith("job_"):
                continue
            for key in ("date_applied", "followup_due"):
                if data.get(key) and re.fullmatch(r"\d+(\.\d+)?", str(data[key])):
                    data[key] = (epoch + timedelta(days=float(data[key]))).date().isoformat()
            # Present but blank editable fields deliberately clear a previous input.
            for key in human_fields:
                if key in headers.values():
                    data.setdefault(key, "")
            result.append(data)
        if headers is None:
            raise ValueError("Tracker header containing Job ID and Company/Title was not found")
        return result
