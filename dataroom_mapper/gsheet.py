"""Optional export of the inventory to a Google Sheet (AAF table style).

Needs `pip install gspread` and an OAuth client file ("Desktop app" client from Google Cloud
console) whose path is set as "google_client_secret" in config.json. The first export opens a
browser window to sign in with the Google account that should own the sheet.
"""
from __future__ import annotations

from .config import Config, config_dir
from .report import FIELDS

DARK_BLUE = {"red": 0x18 / 255, "green": 0x32 / 255, "blue": 0x69 / 255}
LIGHT_BLUE = {"red": 0xD9 / 255, "green": 0xE9 / 255, "blue": 0xF9 / 255}
WHITE = {"red": 1, "green": 1, "blue": 1}


def export_sheet(cfg: Config, title: str, rows: list[dict], overview: str) -> str:
    import gspread

    secret = cfg.get("google_client_secret")
    if not secret:
        raise RuntimeError('Set "google_client_secret" in config.json to export to Google Sheets.')
    gc = gspread.oauth(credentials_filename=secret,
                       authorized_user_filename=str(config_dir() / "google_token.json"))
    sh = gc.create(f"{title} - Data room inventory")
    ws = sh.sheet1
    ws.update_title("Inventory")
    values = [FIELDS] + [[r[f] for f in FIELDS] for r in rows]
    ws.resize(rows=len(values), cols=len(FIELDS))
    ws.update(values, "A1", value_input_option="RAW")
    sid = ws.id
    border = {"style": "SOLID", "color": DARK_BLUE}
    requests = [
        {"repeatCell": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {"backgroundColor": DARK_BLUE, "textFormat": {
                "bold": True, "foregroundColor": WHITE, "fontFamily": "Calibri"}}},
            "fields": "userEnteredFormat(backgroundColor,textFormat)"}},
        {"repeatCell": {
            "range": {"sheetId": sid, "startRowIndex": 1},
            "cell": {"userEnteredFormat": {"wrapStrategy": "CLIP", "verticalAlignment": "TOP",
                                           "textFormat": {"foregroundColor": DARK_BLUE, "fontFamily": "Calibri"}}},
            "fields": "userEnteredFormat(wrapStrategy,verticalAlignment,textFormat)"}},
        {"addBanding": {"bandedRange": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": len(values),
                      "startColumnIndex": 0, "endColumnIndex": len(FIELDS)},
            "rowProperties": {"headerColor": DARK_BLUE, "firstBandColor": LIGHT_BLUE,
                              "secondBandColor": WHITE}}}},
        {"updateBorders": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": len(values),
                      "startColumnIndex": 0, "endColumnIndex": len(FIELDS)},
            "top": border, "bottom": border, "left": border, "right": border,
            "innerHorizontal": border, "innerVertical": border}},
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
        {"setBasicFilter": {"filter": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": len(values),
                                                 "startColumnIndex": 0, "endColumnIndex": len(FIELDS)}}}},
    ]
    widths = {"Path": 320, "Name": 220, "Summary": 420, "Key figures": 260, "Red flags": 220, "Viewer link": 120}
    for i, f in enumerate(FIELDS):
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
            "properties": {"pixelSize": widths.get(f, 110)}, "fields": "pixelSize"}})
    if overview:
        ov = sh.add_worksheet("Overview", rows=max(10, overview.count("\n") + 2), cols=1)
        ov.update([[line] for line in overview.splitlines()], "A1", value_input_option="RAW")
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": ov.id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": 900}, "fields": "pixelSize"}})
    sh.batch_update({"requests": requests})
    return sh.url
