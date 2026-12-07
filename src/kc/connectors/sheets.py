"""Google Sheets -> {"sheets": [{"name", "columns", "rows"}]}"""

from typing import Any

MAX_ROWS_PER_SHEET = 5000  # planilhas maiores: amostra + schema (ver README/riscos)


def _coerce(v: Any) -> Any:
    """UNFORMATTED_VALUE já devolve números; aqui só tratamos texto numérico residual."""
    if isinstance(v, str):
        t = v.strip().rstrip("%")
        if "," in t:  # formato pt-BR: 1.234,56
            t = t.replace(".", "").replace(",", ".")
        try:
            return float(t)
        except ValueError:
            return v
    return v


def read_spreadsheet(sheets_api, spreadsheet_id: str) -> dict:
    meta = sheets_api.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets.properties(title,gridProperties)"
    ).execute()
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    if not titles:
        return {"sheets": []}
    ranges = [f"'{t}'!A1:ZZ{MAX_ROWS_PER_SHEET + 1}" for t in titles]
    resp = sheets_api.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id, ranges=ranges, valueRenderOption="UNFORMATTED_VALUE"
    ).execute()
    out = []
    for title, vr in zip(titles, resp.get("valueRanges", [])):
        values = vr.get("values", [])
        if not values:
            continue
        header = [str(c).strip() or f"col_{i + 1}" for i, c in enumerate(values[0])]
        rows = [[_coerce(c) for c in r] + [None] * (len(header) - len(r)) for r in values[1:]]
        out.append({"name": title, "columns": header, "rows": rows})
    return {"sheets": out}
