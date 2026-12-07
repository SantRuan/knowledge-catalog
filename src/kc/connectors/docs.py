"""Google Docs -> {"sections": [{"heading", "text"}]} (seções quebradas por HEADING_*)"""


def _paragraph_text(p: dict) -> str:
    return "".join(e.get("textRun", {}).get("content", "") for e in p.get("elements", []))


def read_document(docs_api, document_id: str) -> dict:
    doc = docs_api.documents().get(documentId=document_id).execute()
    sections: list[dict] = []
    current = {"heading": doc.get("title", ""), "text": ""}
    for el in doc.get("body", {}).get("content", []):
        if "paragraph" in el:
            p = el["paragraph"]
            style = p.get("paragraphStyle", {}).get("namedStyleType", "")
            text = _paragraph_text(p)
            if style.startswith("HEADING") or style == "TITLE":
                if current["text"].strip():
                    sections.append(current)
                current = {"heading": text.strip(), "text": ""}
            else:
                current["text"] += text
        elif "table" in el:
            for row in el["table"].get("tableRows", []):
                cells = []
                for cell in row.get("tableCells", []):
                    cells.append(
                        " ".join(_paragraph_text(c["paragraph"]).strip() for c in cell.get("content", []) if "paragraph" in c)
                    )
                current["text"] += " | ".join(cells) + "\n"
    if current["text"].strip():
        sections.append(current)
    return {"sections": sections}
